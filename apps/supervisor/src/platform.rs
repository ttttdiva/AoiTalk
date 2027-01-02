//! Live [`Platform`] implementation and hidden helper commands.

use std::ffi::OsString;
use std::io;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use chrono::{DateTime, Utc};
use serde_json::Value;

use crate::config::{SupervisorConfig, Svc, powershell_file};
use crate::job::{LineSink, OwnedProcess, SpawnSpec};
use crate::process::{HIDDEN, HIDDEN_GROUP};
use crate::status::{as_pid, read_json, request_path, status_path, truthy, wall_time, write_json};
use crate::supervisor::{GracefulStop, ManagedChild, Platform, Target};
use crate::{console, http, log, tcp_owner};

/// Environment given to every supervised child.
pub const CHILD_ENV: [(&str, &str); 3] = [
    ("AOITALK_UNIFIED_CONSOLE", "1"),
    ("PYTHONUNBUFFERED", "1"),
    ("PYTHONIOENCODING", "utf-8"),
];

/// Paths of one checkout.
#[derive(Debug, Clone)]
pub struct Layout {
    pub root: PathBuf,
    pub config_path: PathBuf,
    pub state_dir: PathBuf,
    /// The supervisor executable used for `--child` bootstraps.
    pub exe: PathBuf,
}

impl Layout {
    pub fn python(&self) -> PathBuf {
        self.root.join("venv\\Scripts\\python.exe")
    }

    pub fn plugin_status(&self) -> PathBuf {
        self.root.join("logs\\aoitalk_plugin\\status.json")
    }

    /// `--child` bootstrap for a service.
    pub fn child_spec(&self, svc: Svc, smoke: bool) -> SpawnSpec {
        let mut args: Vec<OsString> = vec![
            "--child".into(),
            svc.as_str().into(),
            "--config".into(),
            self.config_path.clone().into(),
            "--root".into(),
            self.root.clone().into(),
        ];
        if smoke {
            args.push("--smoke-child".into());
        }
        SpawnSpec {
            name: svc.as_str().to_string(),
            program: self.exe.clone(),
            args,
            cwd: Some(self.root.clone()),
            env: CHILD_ENV
                .iter()
                .map(|(k, v)| (OsString::from(k), OsString::from(v)))
                .collect(),
        }
    }
}

/// Run a hidden helper; `Ok(None)` when it was killed after `timeout`.
pub fn run_hidden(
    program: &Path,
    args: &[OsString],
    cwd: &Path,
    flags: u32,
    timeout: Duration,
) -> io::Result<Option<i64>> {
    let mut child = Command::new(program)
        .args(args)
        .current_dir(cwd)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(flags)
        .spawn()?;
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(
                status.code().map(|c| i64::from(c as u32)).unwrap_or(-1),
            ));
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Ok(None);
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

fn split(command: &[String]) -> (PathBuf, Vec<OsString>) {
    let program = PathBuf::from(command.first().cloned().unwrap_or_default());
    let args = command.iter().skip(1).map(OsString::from).collect();
    (program, args)
}

/// Plugin readiness from `logs/aoitalk_plugin/status.json` (fresh within
/// -5..90 s, ready and healthy, written by a launcher this job owns).
pub fn plugin_ready(
    status: Option<&Value>,
    now: DateTime<Utc>,
    owns: impl Fn(u32) -> bool,
) -> bool {
    let Some(status) = status else {
        return false;
    };
    let Some(checked) = status
        .get("checked_at")
        .and_then(Value::as_str)
        .and_then(|text| DateTime::parse_from_rfc3339(text).ok())
    else {
        return false;
    };
    let age = (now - checked.with_timezone(&Utc)).num_milliseconds() as f64 / 1000.0;
    (-5.0..=90.0).contains(&age)
        && status.get("state").and_then(Value::as_str) == Some("ready")
        && truthy(status.get("healthy"))
        && truthy(status.get("ready"))
        && as_pid(status.get("launcher_pid")).is_some_and(owns)
}

/// Probe a readiness target on its configured port.
pub fn probe(config: &SupervisorConfig, target: Target) -> bool {
    match target {
        Target::Service(Svc::Backend) => {
            http::probe_json(config.backend_port, "/api/health", |d| {
                d.get("status").and_then(Value::as_str) == Some("ok") && truthy(d.get("boot_id"))
            })
        }
        Target::Frontend => http::probe_meaningful(config.frontend_port, "/at/login"),
        Target::Service(Svc::Gemini) => http::probe_json(
            config.gemini_port,
            "/.well-known/oauth-protected-resource/gemini-mcp/mcp",
            |d| match d.get("resource") {
                None => false,
                Some(Value::String(resource)) => resource.ends_with("/gemini-mcp/mcp"),
                Some(_) => false,
            },
        ),
        Target::Service(Svc::Worker) => {
            http::probe_json(config.worker_port, "/aoitalk-worker/health", |d| {
                d.get("service").and_then(Value::as_str) == Some("aoitalk-worker-gateway")
                    && d.get("ready") == Some(&Value::Bool(true))
            })
        }
        Target::Service(Svc::SearXNG) => http::probe_ok(config.searxng_port, "/healthz"),
        Target::Service(Svc::Plugin) => false,
    }
}

impl ManagedChild for OwnedProcess {
    fn pid(&self) -> u32 {
        OwnedProcess::pid(self)
    }
    fn poll(&mut self) -> Option<i64> {
        OwnedProcess::poll(self)
    }
    fn owns_pid(&self, pid: u32) -> bool {
        OwnedProcess::owns_pid(self, pid)
    }
    fn close(&mut self) {
        OwnedProcess::close(self);
    }
    fn wait_exit(
        &mut self,
        timeout: Duration,
        interrupted: &mut dyn FnMut() -> bool,
    ) -> Option<i64> {
        self.wait_timeout(timeout, interrupted)
    }
}

/// The real Windows platform.
pub struct LivePlatform {
    pub layout: Layout,
    pub config: SupervisorConfig,
    start: Instant,
    sink: LineSink,
}

impl LivePlatform {
    pub fn new(layout: Layout, config: SupervisorConfig) -> Self {
        Self {
            layout,
            config,
            start: Instant::now(),
            sink: Arc::new(|name: &str, line: &str| log::note(name, line)),
        }
    }
}

impl Platform for LivePlatform {
    type Child = OwnedProcess;

    fn monotonic(&self) -> f64 {
        // Offset so "next_start = 0" is always in the past, like time.monotonic().
        1_000.0 + self.start.elapsed().as_secs_f64()
    }

    fn wall_time(&self) -> f64 {
        wall_time()
    }

    fn tcp_open(&self, port: u16) -> bool {
        tcp_owner::tcp_open(port)
    }

    fn launch(&self, svc: Svc) -> Result<OwnedProcess> {
        OwnedProcess::spawn(self.layout.child_spec(svc, false), Arc::clone(&self.sink))
    }

    fn listener_owned(&self, port: u16, child: &OwnedProcess) -> bool {
        tcp_owner::listener_owned(port, |pid| child.owns_pid(pid))
    }

    fn ready(&self, target: Target, child: Option<&OwnedProcess>) -> bool {
        if target == Target::Service(Svc::Plugin) {
            let status = read_json(&self.layout.plugin_status());
            return child.is_some_and(|child| {
                let now = DateTime::<Utc>::from(std::time::SystemTime::now());
                plugin_ready(status.as_ref(), now, |pid| child.owns_pid(pid))
            });
        }
        probe(&self.config, target)
    }

    fn read_request(&self) -> Option<Value> {
        read_json(&request_path(&self.layout.state_dir))
    }

    fn write_status(&self, status: &Value) -> io::Result<()> {
        write_json(&status_path(&self.layout.state_dir), status)
    }

    fn note(&self, name: &str, message: &str) {
        log::note(name, message);
    }

    fn new_epoch(&self) -> String {
        crate::status::new_hex_id()
    }

    fn set_title(&self) {
        console::set_title();
    }

    fn interrupted(&self) -> bool {
        console::take_interrupt()
    }

    fn graceful_backend_stop(&self) -> GracefulStop {
        // Authenticated shutdown needs the plugin session helper (Python).
        let args: Vec<OsString> = vec![
            self.layout
                .root
                .join("scripts\\windows_supervisor.py")
                .into(),
            "--graceful-backend-stop".into(),
        ];
        match run_hidden(
            &self.layout.python(),
            &args,
            &self.layout.root,
            HIDDEN_GROUP,
            Duration::from_secs(25),
        ) {
            Ok(Some(0)) => GracefulStop::Accepted,
            Ok(Some(_)) => GracefulStop::Refused,
            Ok(None) | Err(_) => GracefulStop::Unavailable,
        }
    }

    fn stop_plugin(&self) -> Result<i64> {
        let script = self
            .layout
            .root
            .join("plugins\\AoiTalk_Plugin\\scripts\\plugin_launch_control.ps1");
        let mut command = powershell_file(&script.to_string_lossy());
        command.extend(["-Mode".to_string(), "Stop".to_string()]);
        let (program, args) = split(&command);
        run_hidden(
            &program,
            &args,
            &self.layout.root,
            HIDDEN,
            Duration::from_secs(40),
        )
        .context("plugin stop command could not start")?
        .context("plugin stop command timed out")
    }

    fn sleep(&self, duration: Duration) {
        std::thread::sleep(duration);
    }
}

/// `--child`: runs inside the job, after the supervisor resumed it.
pub fn child_main(layout: &Layout, svc: Svc, smoke: bool) -> Result<i64> {
    if smoke {
        use std::io::Write;
        let mut out = io::stdout().lock();
        writeln!(out, "supervisor smoke: child gate opened")?;
        out.flush()?;
        return Ok(0);
    }
    let config = SupervisorConfig::load(&layout.config_path, &layout.root)?;
    if svc == Svc::Backend {
        let gate = layout.root.join("scripts\\windows_startup_gate.py");
        let code = run_inherit(
            &layout.python(),
            &[gate.into(), "--prepare-only".into()],
            &layout.root,
        )?;
        if code != 0 {
            return Ok(code);
        }
    }
    // The running supervisor starts a fresh bootstrap for each generation;
    // resolve the installed command only after the job owns this process.
    let (program, args) = split(&config.command_for(svc, &layout.root));
    run_inherit(&program, &args, &layout.root)
}

fn run_inherit(program: &Path, args: &[OsString], cwd: &Path) -> Result<i64> {
    let status = Command::new(program)
        .args(args)
        .current_dir(cwd)
        .stdin(Stdio::null())
        .creation_flags(HIDDEN)
        .status()
        .with_context(|| format!("failed to start {}", program.display()))?;
    Ok(status.code().map(|c| i64::from(c as u32)).unwrap_or(-1))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::http::tests::serve;
    use serde_json::json;

    fn config_with(port: u16) -> SupervisorConfig {
        SupervisorConfig {
            schema: 1,
            root: "C:\\".into(),
            backend_port: port,
            frontend_port: port,
            gemini_port: port,
            worker_port: port,
            searxng_port: port,
            gateway_root: "C:\\G".into(),
            gemini_state_root: "C:\\S".into(),
            public_origin: "https://example.com".into(),
            task_name: "AoiTalk".into(),
        }
    }

    fn ok_json(body: &str) -> Vec<u8> {
        format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        )
        .into_bytes()
    }

    fn probe_body(target: Target, body: &str) -> (bool, String) {
        let (port, server) = serve(ok_json(body));
        let result = probe(&config_with(port), target);
        (result, server.join().unwrap())
    }

    #[test]
    fn readiness_contracts_per_service() {
        let backend = Target::Service(Svc::Backend);
        let (ok, request) = probe_body(backend, r#"{"status":"ok","boot_id":"b"}"#);
        assert!(ok && request.starts_with("GET /api/health "));
        assert!(!probe_body(backend, r#"{"status":"ok","boot_id":""}"#).0);
        assert!(!probe_body(backend, r#"{"status":"starting","boot_id":"b"}"#).0);
        assert!(!probe_body(backend, r#"["ok"]"#).0);

        let gemini = Target::Service(Svc::Gemini);
        let (ok, request) = probe_body(gemini, r#"{"resource":"https://x/gemini-mcp/mcp"}"#);
        assert!(ok && request.contains("/.well-known/oauth-protected-resource/gemini-mcp/mcp"));
        assert!(!probe_body(gemini, r#"{"resource":5}"#).0);

        let worker = Target::Service(Svc::Worker);
        assert!(
            probe_body(
                worker,
                r#"{"service":"aoitalk-worker-gateway","ready":true}"#
            )
            .0
        );
        assert!(!probe_body(worker, r#"{"service":"aoitalk-worker-gateway","ready":1}"#).0);

        let (ok, request) = probe_body(Target::Service(Svc::SearXNG), "anything");
        assert!(ok && request.starts_with("GET /healthz "));
        let (ok, request) = probe_body(Target::Frontend, "<html/>");
        assert!(ok && request.starts_with("GET /at/login "));
    }

    #[test]
    fn plugin_readiness_requires_fresh_owned_ready_status() {
        let now: DateTime<Utc> = "2026-12-19T00:00:00Z".parse().unwrap();
        let status = |checked: &str, pid: Value| {
            json!({"checked_at": checked, "state": "ready", "healthy": true,
                   "ready": true, "launcher_pid": pid})
        };
        let owns = |pid: u32| pid == 42;
        assert!(plugin_ready(
            Some(&status("2026-12-19T08:59:30+09:00", json!(42))),
            now,
            owns
        ));
        assert!(plugin_ready(
            Some(&status("2026-12-19T00:00:04.1234567Z", json!("42"))),
            now,
            owns
        ));
        assert!(!plugin_ready(
            Some(&status("2026-12-18T23:58:00Z", json!(42))),
            now,
            owns
        ));
        assert!(!plugin_ready(
            Some(&status("2026-12-19T00:00:06Z", json!(42))),
            now,
            owns
        ));
        assert!(!plugin_ready(
            Some(&status("2026-12-19T00:00:00Z", json!(7))),
            now,
            owns
        ));
        assert!(!plugin_ready(
            Some(&status("not a date", json!(42))),
            now,
            owns
        ));
        let mut unhealthy = status("2026-12-19T00:00:00Z", json!(42));
        unhealthy["healthy"] = json!(false);
        assert!(!plugin_ready(Some(&unhealthy), now, owns));
        assert!(!plugin_ready(None, now, owns));
    }

    #[test]
    fn child_spec_bootstraps_through_supervisor_exe() {
        let layout = Layout {
            root: "D:\\Root".into(),
            config_path: "C:\\S\\settings.json".into(),
            state_dir: "C:\\S".into(),
            exe: "D:\\Root\\target\\release\\aoitalk-supervisor.exe".into(),
        };
        let spec = layout.child_spec(Svc::Worker, true);
        assert_eq!(spec.program, layout.exe);
        assert_eq!(
            spec.args,
            [
                "--child",
                "Worker",
                "--config",
                "C:\\S\\settings.json",
                "--root",
                "D:\\Root",
                "--smoke-child"
            ]
            .map(OsString::from)
        );
        assert!(
            spec.env
                .contains(&("AOITALK_UNIFIED_CONSOLE".into(), "1".into()))
        );
        assert_eq!(spec.cwd.as_deref(), Some(Path::new("D:\\Root")));
    }

    #[test]
    fn run_hidden_reports_exit_and_timeout() {
        let cmd = PathBuf::from("cmd.exe");
        let cwd = std::env::current_dir().unwrap();
        let code = run_hidden(
            &cmd,
            &["/c".into(), "exit 3".into()],
            &cwd,
            HIDDEN,
            Duration::from_secs(10),
        );
        assert_eq!(code.unwrap(), Some(3));
        let started = Instant::now();
        let code = run_hidden(
            Path::new("ping.exe"),
            &["-n".into(), "30".into(), "127.0.0.1".into()],
            &cwd,
            HIDDEN,
            Duration::from_millis(300),
        );
        assert_eq!(code.unwrap(), None);
        assert!(started.elapsed() < Duration::from_secs(5));
    }
}
