//! `aoitalk-launcher`: spawn one verified Windows backend while holding the
//! 58/85 launch barrier (formerly `scripts/start_native.py`).
//!
//! ```text
//! aoitalk-launcher --root DIR --revision SHA --python EXE --backend-port N --frontend-port N [--verify-only]
//! ```
//!
//! Only the two public profile selectors are read from `.env`. The launcher
//! does not import the application, open its database, build assets or
//! restart services. Order of a launch:
//!
//! 1. validate the environment (no lock is taken for a wrong owner or
//!    presentation);
//! 2. enter the backup start gate of `85_CaddyGateway`, then the generation
//!    selection lock (`switch.lock`), in the same order as the restart operator;
//! 3. verify the selected generation for the `--python` interpreter
//!    (`verifier`, the Rust form of `build_native_runtime.resolve_runtime`);
//! 4. create `main.py` with the verified pair, release BOTH locks, wait for it
//!    and return its exit code (42 belongs to the supervisor).
//!
//! `scripts/start_native.py` stays as the entry used by
//! `scripts/start_aoitalk_native.ps1` (it checks the venv interpreter and
//! forwards here) and keeps `backup_start_gate` / `launch_environment` for
//! `scripts/restart_aoitalk.py`.

pub mod dotenv;
pub mod env;
pub mod gate;
pub mod paths;
pub mod runtime;
pub mod verifier;

#[cfg(test)]
mod tests;

use std::ffi::OsString;
use std::io::{self, Write};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use self::env::Env;
use self::gate::Clock;
use self::runtime::Selected;
use crate::process::HIDDEN;

/// Why a launch did not happen. Messages never include request content,
/// environment values or the raw lease.
#[derive(Debug)]
pub enum Failure {
    /// Fixed operator-safe reason (Python `LaunchError` / `BuildError`).
    Check(String),
    /// An OS error; only its kind is shown.
    Io(io::Error),
    /// Any other failure; only its kind is shown.
    Other(String),
}

impl Failure {
    pub fn check(message: &str) -> Self {
        Self::Check(message.to_string())
    }

    pub fn other(kind: &str) -> Self {
        Self::Other(kind.to_string())
    }

    /// The single stderr line of `start_native.main`.
    pub fn message(&self) -> String {
        match self {
            Self::Check(reason) => format!("起動前の照合に失敗しました。{reason}"),
            Self::Io(error) => format!("起動を完了できませんでした。{}", io_kind(error)),
            Self::Other(kind) => format!("起動を完了できませんでした。{kind}"),
        }
    }
}

impl From<io::Error> for Failure {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

/// Python's exception class for an OS error.
fn io_kind(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        io::ErrorKind::AlreadyExists => "FileExistsError",
        _ => "OSError",
    }
}

/// One launch request.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Request {
    pub root: PathBuf,
    pub revision: String,
    /// The interpreter whose ABI the generation must match; it runs `main.py`.
    pub python: PathBuf,
    pub backend: i64,
    pub frontend: i64,
    pub verify_only: bool,
}

/// A created backend.
pub trait Running {
    fn pid(&self) -> u32;
    fn wait(self: Box<Self>) -> Result<i64, Failure>;
}

/// Effects of a launch, replaceable in tests.
pub trait Host {
    fn clock(&self) -> &dyn Clock;
    fn verify(&mut self, request: &Request, env: &Env) -> Result<Selected, Failure>;
    fn spawn(
        &mut self,
        request: &Request,
        main: &Path,
        env: &Env,
    ) -> Result<Box<dyn Running>, Failure>;
    fn say(&mut self, line: &str);
}

/// Verify and check that the generation belongs to this checkout's store.
fn verified(
    host: &mut dyn Host,
    request: &Request,
    env: &Env,
) -> Result<(Selected, PathBuf), Failure> {
    let store = runtime::store(&request.root);
    let selected = host.verify(request, env)?;
    selected.check(&store)?;
    let main = request
        .root
        .join(".local/runtime")
        .join(&selected.revision)
        .join("main.py");
    paths::plain(&main, false)?;
    Ok((selected, main))
}

/// Ask start_native.py to resolve a new launcher if the selection changed
/// while it waited at the backup barrier.
pub const RESELECT_LAUNCHER: i64 = 75;

/// `start_native.launch`.
pub fn launch(request: &Request, supplied: &Env, host: &mut dyn Host) -> Result<i64, Failure> {
    let root = request.root.as_path();
    paths::plain(root, true)?;
    let mut env = env::launch_environment(root, supplied, request.backend, request.frontend)?;
    if request.verify_only {
        let (selected, _) = verified(host, request, &env)?;
        if selected.revision != request.revision {
            return Ok(RESELECT_LAUNCHER);
        }
        host.say(&format!(
            "起動候補の整合性を確認しました。世代 {}",
            selected.generation
        ));
        return Ok(0);
    }
    if env.get("AOITALK_UNIFIED_CONSOLE").and_then(|v| v.to_str()) != Some("1") {
        return Err(Failure::check(
            "Windows Supervisor の Backend 子プロセスから起動してください。",
        ));
    }
    paths::plain(&request.python, false)?;
    let gateway = root
        .parent()
        .ok_or_else(|| Failure::check("起動パスを確認できません。"))?
        .join("85_CaddyGateway");
    paths::safe(root, false)?;
    // 58 publishes its lease through this same gateway barrier. Take the
    // generation lock second, in the same order as the restart operator.
    let barrier = gate::backup_start_gate(&gateway, host.clock())?;
    let selection = runtime::switch_guard(&runtime::store(root))?;
    let (selected, main) = verified(host, request, &env)?;
    if selected.revision != request.revision {
        return Ok(RESELECT_LAUNCHER);
    }
    for (key, value) in [
        (
            "AOITALK_NATIVE_GENERATION",
            OsString::from(&selected.generation),
        ),
        (
            "AOITALK_NATIVE_LIBRARY",
            selected.library.clone().into_os_string(),
        ),
        (
            "AOITALK_NATIVE_STATIC_DIR",
            selected.static_dir.clone().into_os_string(),
        ),
        (
            "AOITALK_NATIVE_WEB_ADDR",
            OsString::from(format!("127.0.0.1:{}", request.frontend)),
        ),
    ] {
        env.insert(key.to_string(), value);
    }
    let child = host.spawn(request, &main, &env)?;
    // Release BOTH locks before waiting. A backup needs to be able to drain
    // this running process, and process exit 42 belongs to the supervisor.
    drop(selection);
    drop(barrier);
    host.say(&format!(
        "実行世代 {} を起動しました。PID {}",
        selected.generation,
        child.pid()
    ));
    child.wait()
}

/// Real clock.
#[derive(Debug)]
pub struct SystemClock {
    start: Instant,
}

impl Default for SystemClock {
    fn default() -> Self {
        Self {
            start: Instant::now(),
        }
    }
}

impl Clock for SystemClock {
    fn time(&self) -> f64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    }

    fn monotonic(&self) -> f64 {
        self.start.elapsed().as_secs_f64()
    }

    fn sleep(&self, seconds: f64) {
        std::thread::sleep(std::time::Duration::from_secs_f64(seconds.max(0.0)));
    }
}

struct LiveChild(Child);

impl Running for LiveChild {
    fn pid(&self) -> u32 {
        self.0.id()
    }

    fn wait(mut self: Box<Self>) -> Result<i64, Failure> {
        let status = self.0.wait()?;
        Ok(status.code().map(|c| i64::from(c as u32)).unwrap_or(1))
    }
}

/// The Rust verifier, `main.py` and stdout.
#[derive(Debug, Default)]
pub struct LiveHost {
    clock: SystemClock,
}

impl Host for LiveHost {
    fn clock(&self) -> &dyn Clock {
        &self.clock
    }

    fn verify(&mut self, request: &Request, env: &Env) -> Result<Selected, Failure> {
        verifier::verify_launch(&request.python, &request.root, env)
    }

    fn spawn(
        &mut self,
        request: &Request,
        main: &Path,
        env: &Env,
    ) -> Result<Box<dyn Running>, Failure> {
        let child = Command::new(&request.python)
            .arg("-B")
            .arg(main)
            .current_dir(&request.root)
            .env_clear()
            .envs(env)
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit())
            .creation_flags(HIDDEN)
            .spawn()?;
        Ok(Box::new(LiveChild(child)))
    }

    fn say(&mut self, line: &str) {
        let mut out = io::stdout().lock();
        let _ = writeln!(out, "{line}");
        let _ = out.flush();
    }
}

const USAGE: &str = "usage: aoitalk-launcher --root DIR --revision SHA --python EXE --backend-port N --frontend-port N [--verify-only]";

/// Parse the command line; `Err` is a usage error.
pub fn parse_args(args: impl IntoIterator<Item = OsString>) -> Result<Request, String> {
    let mut root = None;
    let mut revision = None;
    let mut python = None;
    let mut backend = None;
    let mut frontend = None;
    let mut verify_only = false;
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        let flag = arg.to_string_lossy().into_owned();
        if flag == "--verify-only" {
            verify_only = true;
            continue;
        }
        let value = args
            .next()
            .ok_or_else(|| format!("{flag} には値が必要です。"))?;
        let port = || {
            value
                .to_str()
                .and_then(|v| v.trim().parse::<i64>().ok())
                .ok_or_else(|| format!("{flag} には整数を指定してください。"))
        };
        match flag.as_str() {
            "--root" => root = Some(PathBuf::from(&value)),
            "--revision" => revision = value.to_str().map(str::to_owned),
            "--python" => python = Some(PathBuf::from(&value)),
            "--backend-port" => backend = Some(port()?),
            "--frontend-port" => frontend = Some(port()?),
            _ => return Err(format!("不明な引数です。{flag}")),
        }
    }
    Ok(Request {
        root: root.ok_or("--root が必要です。")?,
        revision: revision.ok_or("--revision が必要です。")?,
        python: python.ok_or("--python が必要です。")?,
        backend: backend.ok_or("--backend-port が必要です。")?,
        frontend: frontend.ok_or("--frontend-port が必要です。")?,
        verify_only,
    })
}

/// Binary entry point; returns the process exit code.
pub fn run(args: impl IntoIterator<Item = OsString>) -> i32 {
    let request = match parse_args(args) {
        Ok(request) => request,
        Err(message) => {
            let _ = writeln!(io::stderr(), "{USAGE}\n{message}");
            return 2;
        }
    };
    let supplied = env::from_os(std::env::vars_os());
    match launch(&request, &supplied, &mut LiveHost::default()) {
        Ok(code) => code as i32,
        Err(failure) => {
            let _ = writeln!(io::stderr(), "{}", failure.message());
            1
        }
    }
}
