//! `aoitalk-supervisor` command line (the flags of the former
//! `scripts/windows_supervisor.py`).
//!
//! ```text
//! aoitalk-supervisor [--root DIR] [--config FILE]            run the supervisor
//!   --is-configured     exit 0 when settings for this checkout are installed
//!   --check-config      validate settings and every service script
//!   --request-backend [--wait-backend-exit]
//!                       ask the running (or scheduled) supervisor to start Backend
//!   --smoke-test        job assignment, process gate and stdout forwarding
//!   --child NAME [--smoke-child]   internal bootstrap inside the Job Object
//! ```
//!
//! `--graceful-backend-stop` stays in `scripts/windows_supervisor.py`
//! because it needs the plugin's authenticated management session.

use std::ffi::OsString;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow, bail};
use serde_json::Value;

use crate::config::{SupervisorConfig, Svc};
use crate::file_lock::FileLock;
use crate::job::OwnedProcess;
use crate::platform::{Layout, LivePlatform, child_main, run_hidden};
use crate::process::{HIDDEN, current_creation_time, process_creation_time, process_image};
use crate::status::{
    as_float, as_pid, backend_request, default_state_dir, new_hex_id, read_json, request_path,
    status_path, truthy, wall_time, write_json,
};
use crate::supervisor::Supervisor;
use crate::{console, log};

/// Executable file name checked when deciding whether a supervisor is alive.
pub const SUPERVISOR_EXE: &str = "aoitalk-supervisor.exe";

/// Image of a supervisor generation still run by the former Python
/// `scripts/windows_supervisor.py` (started before the switch to this
/// binary). Its `status.json` has the same shape; the pid and creation time
/// still identify the writer. Remove once no such generation can be running.
pub const LEGACY_SUPERVISOR_EXE: &str = "python.exe";

fn is_supervisor_image(name: &str) -> bool {
    name.eq_ignore_ascii_case(SUPERVISOR_EXE) || name.eq_ignore_ascii_case(LEGACY_SUPERVISOR_EXE)
}

#[derive(Debug, Default, PartialEq, Eq)]
pub struct Args {
    pub root: Option<PathBuf>,
    pub config: Option<PathBuf>,
    pub state_dir: Option<PathBuf>,
    pub request_backend: bool,
    pub wait_backend_exit: bool,
    pub check_config: bool,
    pub is_configured: bool,
    pub smoke_test: bool,
    pub child: Option<Svc>,
    pub smoke_child: bool,
}

pub fn parse(args: impl IntoIterator<Item = OsString>) -> Result<Args> {
    let mut parsed = Args::default();
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        let text = arg.to_string_lossy().into_owned();
        let mut value = |flag: &str| {
            args.next()
                .ok_or_else(|| anyhow!("{flag} requires a value"))
        };
        match text.as_str() {
            "--root" => parsed.root = Some(value("--root")?.into()),
            "--config" => parsed.config = Some(value("--config")?.into()),
            "--state-dir" => parsed.state_dir = Some(value("--state-dir")?.into()),
            "--child" => {
                let name = value("--child")?;
                let name = name.to_string_lossy();
                parsed.child =
                    Some(Svc::parse(&name).ok_or_else(|| anyhow!("invalid --child {name}"))?);
            }
            "--request-backend" => parsed.request_backend = true,
            "--wait-backend-exit" => parsed.wait_backend_exit = true,
            "--check-config" => parsed.check_config = true,
            "--is-configured" => parsed.is_configured = true,
            "--smoke-test" => parsed.smoke_test = true,
            "--smoke-child" => parsed.smoke_child = true,
            "--graceful-backend-stop" => {
                bail!("--graceful-backend-stop is provided by scripts/windows_supervisor.py")
            }
            other => bail!("unknown argument: {other}"),
        }
    }
    Ok(parsed)
}

/// The checkout containing the running executable.
pub fn discover_root() -> Result<PathBuf> {
    let exe = std::env::current_exe().context("current_exe failed")?;
    exe.ancestors()
        .skip(1)
        .find(|dir| {
            dir.join("main.py").is_file() && dir.join("scripts\\start_aoitalk_native.ps1").is_file()
        })
        .map(Path::to_path_buf)
        .ok_or_else(|| {
            anyhow!(
                "AoiTalk checkout not found above {}; pass --root",
                exe.display()
            )
        })
}

fn layout(args: &Args) -> Result<Layout> {
    let root = match &args.root {
        Some(root) => root.clone(),
        None => discover_root()?,
    };
    let root = root
        .canonicalize()
        .with_context(|| format!("invalid root {}", root.display()))?;
    let root = PathBuf::from(
        root.to_string_lossy()
            .strip_prefix(r"\\?\")
            .map(str::to_string)
            .unwrap_or_else(|| root.to_string_lossy().into_owned()),
    );
    let state_dir = args
        .state_dir
        .clone()
        .unwrap_or_else(|| default_state_dir(&root));
    let config_path = args
        .config
        .clone()
        .unwrap_or_else(|| state_dir.join("settings.json"));
    let exe = std::env::current_exe().context("current_exe failed")?;
    Ok(Layout {
        root,
        config_path,
        state_dir,
        exe,
    })
}

fn out(message: &str) {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "{message}");
}

fn err(message: &str) {
    let mut stderr = std::io::stderr().lock();
    let _ = writeln!(stderr, "{message}");
}

/// Entry point; returns the process exit code.
pub fn run(args: impl IntoIterator<Item = OsString>) -> i32 {
    match dispatch(args) {
        Ok(code) => code,
        Err(error) => {
            err(&format!("aoitalk-supervisor: {error:#}"));
            1
        }
    }
}

fn dispatch(args: impl IntoIterator<Item = OsString>) -> Result<i32> {
    let args = match parse(args) {
        Ok(args) => args,
        Err(error) => {
            err(&format!("aoitalk-supervisor: {error:#}"));
            return Ok(2);
        }
    };
    let layout = layout(&args)?;
    if let Some(svc) = args.child {
        // Preserve the full 32-bit exit code of the wrapped command.
        return Ok(child_main(&layout, svc, args.smoke_child)? as u32 as i32);
    }
    if args.is_configured {
        return Ok(i32::from(
            SupervisorConfig::load(&layout.config_path, &layout.root).is_err(),
        ));
    }
    if args.request_backend {
        return request_backend(&layout, args.wait_backend_exit);
    }
    log::configure(&layout.root).context("log directory unavailable")?;
    if args.smoke_test {
        return smoke_test(&layout);
    }
    let config = SupervisorConfig::load(&layout.config_path, &layout.root)?;
    if args.check_config {
        for svc in Svc::ALL {
            let command = config.command_for(svc, &layout.root);
            let script = command
                .iter()
                .position(|a| a == "-File")
                .and_then(|i| command.get(i + 1));
            let present = Path::new(&command[0]).is_file()
                && script.is_some_and(|script| Path::new(script).is_file());
            if !present {
                bail!("missing command for {}", svc.as_str());
            }
        }
        log::note("Supervisor", "Configuration OK");
        return Ok(0);
    }
    run_supervisor(layout, config)
}

fn run_supervisor(layout: Layout, config: SupervisorConfig) -> Result<i32> {
    std::fs::create_dir_all(&layout.state_dir)?;
    let lock_path = layout.state_dir.join("supervisor.lock");
    {
        // Same 1-byte region the Python supervisor locked with msvcrt.
        let file = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&lock_path)?;
        if file.metadata()?.len() == 0 {
            (&file).write_all(b"0")?;
        }
    }
    let Some(_lock) = FileLock::try_lock(&lock_path)? else {
        log::note(
            "Supervisor",
            "Already running; no duplicate supervisor started",
        );
        return Ok(0);
    };
    console::install_ctrl_handler();
    let platform = LivePlatform::new(layout, config.clone());
    Supervisor::new(platform, config, current_creation_time()).run();
    Ok(0)
}

fn smoke_test(layout: &Layout) -> Result<i32> {
    let seen = Arc::new(Mutex::new(Vec::<String>::new()));
    let seen_by_sink = Arc::clone(&seen);
    let sink = Arc::new(move |name: &str, line: &str| {
        if let Ok(mut lines) = seen_by_sink.lock() {
            lines.push(line.to_string());
        }
        log::note(name, line);
    });
    let mut child = OwnedProcess::spawn(layout.child_spec(Svc::Worker, true), sink)?;
    let code = child.wait_timeout(Duration::from_secs(10), || false);
    child.close();
    let forwarded = seen
        .lock()
        .map(|lines| {
            lines
                .iter()
                .any(|l| l == "supervisor smoke: child gate opened")
        })
        .unwrap_or(false);
    if code != Some(0) || !forwarded {
        log::note(
            "Supervisor",
            &format!("Smoke test failed (exit={code:?}, forwarded={forwarded})"),
        );
        return Ok(1);
    }
    log::note(
        "Supervisor",
        "Smoke test passed (job assignment, process gate, stdout forwarding)",
    );
    Ok(0)
}

/// Whether `status.json` was written by a live supervisor process.
pub fn supervisor_alive(status: Option<&Value>) -> bool {
    let Some(status @ Value::Object(_)) = status else {
        return false;
    };
    let (Some(pid), Some(created)) = (
        as_pid(status.get("pid")),
        status.get("created").and_then(as_float),
    ) else {
        return false;
    };
    let same_start = process_creation_time(pid).is_some_and(|t| (t - created).abs() < 0.01);
    same_start
        && process_image(pid)
            .and_then(|image| image.file_name().map(|n| n.to_string_lossy().into_owned()))
            .is_some_and(|name| is_supervisor_image(&name))
}

fn backend_status(status: Option<&Value>) -> (bool, Option<String>) {
    let entry = status
        .and_then(|s| s.get("services"))
        .and_then(|s| s.get("Backend"));
    let desired = truthy(entry.and_then(|e| e.get("desired")));
    let epoch = entry
        .and_then(|e| e.get("epoch"))
        .and_then(Value::as_str)
        .filter(|e| !e.is_empty())
        .map(str::to_string);
    (desired, epoch)
}

/// Ask the supervisor to start Backend; optionally wait until that Backend
/// generation exits (the 85 wake path keeps its launcher alive meanwhile).
pub fn request_backend(layout: &Layout, wait_for_exit: bool) -> Result<i32> {
    let config = SupervisorConfig::load(&layout.config_path, &layout.root)?;
    let status_file = status_path(&layout.state_dir);
    write_json(
        &request_path(&layout.state_dir),
        &backend_request(&new_hex_id(), wall_time()),
    )?;
    if !supervisor_alive(read_json(&status_file).as_ref()) {
        let args: Vec<OsString> =
            vec!["/Run".into(), "/TN".into(), config.task_name.clone().into()];
        let code = run_hidden(
            Path::new("schtasks.exe"),
            &args,
            &layout.root,
            HIDDEN,
            Duration::from_secs(15),
        )?;
        if code != Some(0) {
            err("Unable to start registered AoiTalk supervisor task");
            return Ok(1);
        }
    }
    if !wait_for_exit {
        out("AoiTalk start requested; the supervisor owns its console.");
        return Ok(0);
    }
    // Never launch a second backend here; only follow the supervisor's epoch.
    let deadline = Instant::now() + Duration::from_secs(1500);
    let mut epoch = None;
    while Instant::now() < deadline {
        let status = read_json(&status_file);
        if supervisor_alive(status.as_ref())
            && let (true, Some(current)) = backend_status(status.as_ref())
        {
            epoch = Some(current);
            break;
        }
        std::thread::sleep(Duration::from_secs(1));
    }
    let Some(epoch) = epoch else {
        return Ok(1);
    };
    loop {
        let status = read_json(&status_file);
        if !supervisor_alive(status.as_ref())
            || backend_status(status.as_ref()).1.as_deref() != Some(epoch.as_str())
        {
            return Ok(0);
        }
        std::thread::sleep(Duration::from_secs(2));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn args(list: &[&str]) -> Result<Args> {
        parse(list.iter().map(OsString::from))
    }

    #[test]
    fn parses_python_compatible_flags() {
        let parsed = args(&[
            "--request-backend",
            "--wait-backend-exit",
            "--config",
            "C:\\s.json",
        ])
        .unwrap();
        assert!(parsed.request_backend && parsed.wait_backend_exit);
        assert_eq!(parsed.config, Some(PathBuf::from("C:\\s.json")));
        let parsed = args(&["--child", "Backend", "--smoke-child", "--root", "D:\\R"]).unwrap();
        assert_eq!(parsed.child, Some(Svc::Backend));
        assert!(parsed.smoke_child);
        assert!(args(&["--child", "Frontend"]).is_err());
        assert!(args(&["--config"]).is_err());
        assert!(args(&["--bogus"]).is_err());
        assert!(args(&["--graceful-backend-stop"]).is_err());
        assert_eq!(args(&[]).unwrap(), Args::default());
    }

    #[test]
    fn supervisor_alive_checks_identity() {
        assert!(!supervisor_alive(None));
        assert!(!supervisor_alive(Some(&json!([]))));
        let me = std::process::id();
        let created = current_creation_time();
        // The test binary is not aoitalk-supervisor.exe.
        assert!(!supervisor_alive(Some(
            &json!({"pid": me, "created": created})
        )));
        assert!(!supervisor_alive(Some(
            &json!({"pid": me, "created": created - 5.0})
        )));
        assert!(!supervisor_alive(Some(&json!({"pid": me}))));
    }

    #[test]
    fn supervisor_images_include_the_running_python_generation() {
        assert!(is_supervisor_image("aoitalk-supervisor.exe"));
        assert!(is_supervisor_image("AoiTalk-Supervisor.EXE"));
        assert!(is_supervisor_image("python.exe"));
        assert!(!is_supervisor_image("pythonw.exe"));
        assert!(!is_supervisor_image("aoitalk-launcher.exe"));
        assert!(!is_supervisor_image("cmd.exe"));
    }

    #[test]
    fn backend_status_reads_desired_and_epoch() {
        let status = json!({"services": {"Backend": {"desired": true, "epoch": "e1"}}});
        assert_eq!(backend_status(Some(&status)), (true, Some("e1".into())));
        let status = json!({"services": {"Backend": {"desired": false, "epoch": null}}});
        assert_eq!(backend_status(Some(&status)), (false, None));
        assert_eq!(backend_status(None), (false, None));
    }
}
