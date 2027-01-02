//! `OwnedProcess`: a child that cannot execute before its Job Object owns it.
//!
//! The child is created with `CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP |
//! CREATE_NO_WINDOW`, assigned to a fresh kill-on-close Job Object and only
//! then resumed. stdout and stderr share one pipe whose lines are forwarded
//! to the log; `[Frontend] ` prefixed lines are attributed to Frontend.

use std::ffi::OsString;
use std::io::{BufRead, BufReader};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use anyhow::{Context, Result};

use crate::console::decode_line;
use crate::process::{HIDDEN_GROUP, JobObject, SUSPENDED, resume_process};

/// Receives `(name, line)` for every forwarded output line.
pub type LineSink = Arc<dyn Fn(&str, &str) + Send + Sync>;

/// What to start.
#[derive(Debug, Clone)]
pub struct SpawnSpec {
    pub name: String,
    pub program: PathBuf,
    pub args: Vec<OsString>,
    pub cwd: Option<PathBuf>,
    pub env: Vec<(OsString, OsString)>,
}

/// Exit code as reported by `GetExitCodeProcess` (unsigned, like Python).
fn exit_code(status: std::process::ExitStatus) -> i64 {
    status.code().map(|c| i64::from(c as u32)).unwrap_or(-1)
}

/// Split `[Frontend] ` lines out of the Backend stream.
pub fn route_line<'a>(name: &'a str, line: &'a str) -> (&'a str, &'a str) {
    match line.strip_prefix("[Frontend] ") {
        Some(rest) => ("Frontend", rest),
        None => (name, line),
    }
}

/// A supervised child enrolled in its own Job Object.
pub struct OwnedProcess {
    name: String,
    job: Option<JobObject>,
    child: Child,
    exit: Option<i64>,
    reader_done: Option<Receiver<()>>,
    sink: LineSink,
}

impl std::fmt::Debug for OwnedProcess {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("OwnedProcess")
            .field("name", &self.name)
            .field("pid", &self.child.id())
            .field("exit", &self.exit)
            .finish()
    }
}

impl OwnedProcess {
    pub fn spawn(spec: SpawnSpec, sink: LineSink) -> Result<Self> {
        let job = JobObject::new().context("CreateJobObject failed")?;
        let (reader, writer) = std::io::pipe().context("pipe creation failed")?;
        let stderr = writer.try_clone().context("pipe duplication failed")?;
        let mut command = Command::new(&spec.program);
        command
            .args(&spec.args)
            .envs(spec.env.iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::null())
            .stdout(writer)
            .stderr(stderr)
            .creation_flags(HIDDEN_GROUP | SUSPENDED);
        if let Some(cwd) = &spec.cwd {
            command.current_dir(cwd);
        }
        let mut child = command
            .spawn()
            .with_context(|| format!("spawn failed: {}", spec.program.display()))?;
        // Release our copies of the write ends so EOF follows the last writer.
        drop(command);
        let gate = job
            .assign(&child)
            .context("AssignProcessToJobObject failed")
            .and_then(|()| resume_process(child.id()).context("ResumeThread failed"));
        if let Err(error) = gate {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error);
        }
        let (done_tx, done_rx) = channel();
        let thread_sink = Arc::clone(&sink);
        let name = spec.name.clone();
        std::thread::Builder::new()
            .name(format!("logs-{name}"))
            .spawn(move || {
                let mut reader = BufReader::new(reader);
                let mut raw = Vec::new();
                loop {
                    raw.clear();
                    match reader.read_until(b'\n', &mut raw) {
                        Ok(0) | Err(_) => break,
                        Ok(_) => {
                            let line = decode_line(&raw);
                            let line = line.trim_end_matches(['\r', '\n']);
                            if !line.is_empty() {
                                let (target, text) = route_line(&name, line);
                                thread_sink(target, text);
                            }
                        }
                    }
                }
                let _ = done_tx.send(());
            })
            .context("log reader thread failed")?;
        Ok(Self {
            name: spec.name,
            job: Some(job),
            child,
            exit: None,
            reader_done: Some(done_rx),
            sink,
        })
    }

    pub fn pid(&self) -> u32 {
        self.child.id()
    }

    /// Exit code once the direct child has exited.
    pub fn poll(&mut self) -> Option<i64> {
        if self.exit.is_none()
            && let Ok(Some(status)) = self.child.try_wait()
        {
            self.exit = Some(exit_code(status));
        }
        self.exit
    }

    /// Wait up to `timeout` for the direct child to exit.
    pub fn wait_timeout(
        &mut self,
        timeout: Duration,
        mut interrupted: impl FnMut() -> bool,
    ) -> Option<i64> {
        let deadline = Instant::now() + timeout;
        loop {
            if let Some(code) = self.poll() {
                return Some(code);
            }
            if Instant::now() >= deadline || interrupted() {
                return None;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    /// Whether `pid` belongs to this child's Job Object.
    pub fn owns_pid(&self, pid: u32) -> bool {
        self.job.as_ref().is_some_and(|job| job.contains_pid(pid))
    }

    /// Close the job handle (killing enrolled descendants, not shared brokers
    /// that broke away explicitly) and reap the child.
    pub fn close(&mut self) {
        self.job = None;
        if self
            .wait_timeout(Duration::from_secs(5), || false)
            .is_none()
        {
            (self.sink)(
                &self.name,
                "owned process did not exit within 5s of job close",
            );
        }
        if let Some(done) = self.reader_done.take() {
            let _ = done.recv_timeout(Duration::from_secs(1));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    type Lines = Arc<Mutex<Vec<(String, String)>>>;

    fn collecting() -> (LineSink, Lines) {
        let lines = Arc::new(Mutex::new(Vec::new()));
        let clone = Arc::clone(&lines);
        let sink: LineSink = Arc::new(move |name: &str, line: &str| {
            clone
                .lock()
                .unwrap()
                .push((name.to_string(), line.to_string()));
        });
        (sink, lines)
    }

    fn cmd(name: &str, script: &str) -> SpawnSpec {
        SpawnSpec {
            name: name.to_string(),
            program: PathBuf::from("cmd.exe"),
            args: vec!["/d".into(), "/c".into(), script.into()],
            cwd: None,
            env: vec![("AOITALK_SUPERVISOR_TEST".into(), "on".into())],
        }
    }

    #[test]
    fn forwards_stdout_and_stderr_and_reports_exit() {
        let (sink, lines) = collecting();
        let mut child = OwnedProcess::spawn(
            cmd(
                "Backend",
                "echo hello %AOITALK_SUPERVISOR_TEST%& echo [Frontend] ready& echo oops 1>&2& exit 7",
            ),
            sink,
        )
        .unwrap();
        assert_eq!(
            child.wait_timeout(Duration::from_secs(10), || false),
            Some(7)
        );
        child.close();
        let lines = lines.lock().unwrap().clone();
        assert!(
            lines.contains(&("Backend".into(), "hello on".into())),
            "{lines:?}"
        );
        assert!(
            lines.contains(&("Frontend".into(), "ready".into())),
            "{lines:?}"
        );
        assert!(
            lines.contains(&("Backend".into(), "oops ".into())),
            "{lines:?}"
        );
    }

    #[test]
    fn owns_its_tree_and_close_kills_it() {
        let (sink, _) = collecting();
        let mut child =
            OwnedProcess::spawn(cmd("Worker", "ping -n 60 127.0.0.1 >nul"), sink).unwrap();
        assert!(child.owns_pid(child.pid()));
        assert!(!child.owns_pid(std::process::id()));
        assert_eq!(child.poll(), None);
        let started = Instant::now();
        child.close();
        assert!(child.poll().is_some());
        assert!(started.elapsed() < Duration::from_secs(5));
        assert!(!child.owns_pid(child.pid()));
    }

    #[test]
    fn spawn_failure_is_reported() {
        let (sink, _) = collecting();
        let mut spec = cmd("Worker", "exit 0");
        spec.program = PathBuf::from("Z:\\definitely-missing\\nothing.exe");
        assert!(OwnedProcess::spawn(spec, sink).is_err());
    }

    #[test]
    fn frontend_prefix_routing() {
        assert_eq!(route_line("Backend", "[Frontend] x"), ("Frontend", "x"));
        assert_eq!(
            route_line("Backend", "[Frontend]x"),
            ("Backend", "[Frontend]x")
        );
    }
}
