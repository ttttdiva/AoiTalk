//! Internal managed Chromium executor. Never expose raw worker messages to an HTTP client.
//! The authenticated caller owns authorization, privacy checks and charging for every judgment.
use std::{
    env,
    fs::{self, File, TryLockError},
    future::Future,
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use thiserror::Error;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::{ChildStdin, ChildStdout, Command},
    sync::Notify,
    time::timeout,
};
use url::Url;
use uuid::Uuid;

const FRAME_LIMIT: u64 = 131_072;

mod recovery;
pub use recovery::ProfileBarrier;

impl ProfileBarrier {
    pub fn acquire(data: &std::path::Path, owner: Uuid) -> std::io::Result<Self> {
        if owner.is_nil() || !data.is_absolute() {
            return Err(std::io::ErrorKind::InvalidInput.into());
        }
        Self::lock_pair(data, &owner.to_string())
    }
}

#[derive(Debug, Error)]
pub enum BrowserError {
    #[error("専用ブラウザの実行条件を満たしていません")]
    Invalid,
    #[error("同じ利用者の専用ブラウザを使用中です")]
    Busy,
    #[error("ブラウザの判断が許可されませんでした")]
    Denied,
    #[error("操作期限を超過しました。実行結果を照合してください")]
    Timeout,
    #[error("専用ブラウザとの通信に失敗しました。実行結果を照合してください")]
    Worker,
    #[error("専用ブラウザの終了を確認できません")]
    ExitUnknown,
    #[error("専用ブラウザの処理に失敗しました ({phase:?}, {cause:?})")]
    Diagnostic {
        phase: WorkerPhase,
        cause: WorkerCause,
        confirmed: bool,
    },
}

// Only these wire values may cross into diagnostics. stderr may contain
// credentials, profile paths and page content and is deliberately discarded.
#[derive(Debug, Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum WorkerPhase {
    Bootstrap,
    Validate,
    Dependencies,
    Connect,
    Context,
    Launch,
    Confine,
    Page,
    Navigate,
    Close,
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum WorkerCause {
    Timeout,
    MissingModule,
    Access,
    MissingFile,
    Failed,
    Protocol,
    WaitTimeout,
    WaitFailed,
}

#[derive(Default)]
struct WorkerTrace {
    phase: Option<WorkerPhase>,
    failure: Option<WorkerCause>,
    attempted: bool,
    closing: bool,
    result: bool,
    frame: Vec<u8>,
}

impl WorkerTrace {
    async fn next(&mut self, reader: &mut BufReader<ChildStdout>) -> Result<Event, BrowserError> {
        // read_until preserves a partial frame across cooperative stop.
        let remaining = FRAME_LIMIT.saturating_sub(self.frame.len() as u64);
        reader
            .take(remaining)
            .read_until(b'\n', &mut self.frame)
            .await?;
        if self.frame.last() != Some(&b'\n') {
            return Err(BrowserError::Worker);
        }
        let event = serde_json::from_slice(&self.frame).map_err(|_| BrowserError::Worker)?;
        self.frame.clear();
        match &event {
            Event::Phase { phase } => {
                self.closing |= *phase == WorkerPhase::Close;
                self.observe(*phase);
            }
            Event::Failure { phase, cause } => {
                self.observe(*phase);
                self.failure = Some(*cause);
            }
            Event::Result { result } => {
                self.result = self.closing
                    || (self.phase == Some(WorkerPhase::Connect)
                        && result.status == "cdp_connect_failed");
            }
            Event::Ask { .. } | Event::Authorize { .. } => self.attempted = true,
        }
        Ok(event)
    }

    fn observe(&mut self, phase: WorkerPhase) {
        self.phase = Some(phase);
        self.attempted |= !matches!(
            phase,
            WorkerPhase::Bootstrap | WorkerPhase::Validate | WorkerPhase::Dependencies
        );
    }

    fn error(&self, cause: Option<WorkerCause>, confirmed: bool) -> BrowserError {
        BrowserError::Diagnostic {
            phase: self.phase.unwrap_or(WorkerPhase::Bootstrap),
            cause: cause.or(self.failure).unwrap_or(WorkerCause::Protocol),
            confirmed,
        }
    }

    // Called only AFTER wait and, on Windows, observed empty membership.
    fn confirmed(&self, exit: Option<i32>, owned_profile_empty: bool) -> bool {
        match exit {
            Some(0) => self.result && self.failure.is_none(),
            Some(73) => self.closing && self.failure.is_some(),
            Some(74) => self.failure.is_some() && !self.attempted,
            // An attempted launch/close failed. This proves process cessation,
            // never a successful close or action. No such inference for CDP.
            Some(1) => owned_profile_empty && self.attempted && self.failure.is_some(),
            _ => false,
        }
    }
}

impl From<std::io::Error> for BrowserError {
    fn from(_: std::io::Error) -> Self {
        Self::Worker
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BrowserTask {
    pub goal: String,
    pub start_url: String,
    pub max_steps: u16,
    pub max_seconds: u16,
    pub allow_search: bool,
    pub login_only: bool,
    pub completion_url: String,
    /// Opt-in loopback CDP endpoint (e.g. an isolated Moltskin profile
    /// handed off by the Home MCP Gateway). Absent means the managed
    /// persistent Chromium profile, which stays the default. The worker
    /// re-validates the endpoint before connecting.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cdp_endpoint: Option<String>,
}

#[derive(Deserialize, Serialize)]
pub struct BrowserResult {
    /// Upstream judgment, not independent verification of the business outcome.
    pub status: String,
    pub actions: u32,
    pub failed_actions: u32,
    pub usage: Usage,
    pub elapsed_ms: u64,
    pub degraded: bool,
    pub url_matched: bool,
    /// Untrusted page content. Never include this in tracing or usage records.
    pub text: Option<String>,
}

#[derive(Deserialize, Serialize)]
pub struct Usage {
    pub jev_calls: u32,
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub est_cost_usd: f64,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum Event {
    Phase {
        phase: WorkerPhase,
    },
    Failure {
        phase: WorkerPhase,
        cause: WorkerCause,
    },
    Ask {
        id: u32,
        input: Value,
    },
    Authorize {
        id: u32,
        input: Value,
    },
    Result {
        result: BrowserResult,
    },
}

pub struct ManagedBrowser {
    worker: PathBuf,
    profiles: PathBuf,
    origin: String,
    home: PathBuf,
}

fn physical_dir(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    meta.is_dir() && !meta.is_symlink()
}

// Mirror setup_native.py. HOME_ROOT is already resolved by runtime_paths.
// Never search ancestors of the worker, the profile or the process cwd.
fn managed_cache(home: &Path) -> Result<PathBuf, BrowserError> {
    if !home.is_absolute() || !physical_dir(&home.symlink_metadata()?) {
        return Err(BrowserError::Invalid);
    }
    let home = home.canonicalize()?;
    #[cfg(windows)]
    let owner = browser_job::owner_sid(&home)?;
    #[cfg(unix)]
    use std::os::unix::fs::MetadataExt;
    #[cfg(unix)]
    let owner = home.metadata()?.uid();

    let cache = home.join("cache");
    let browsers = cache.join("managed-browser");
    for path in [&cache, &browsers] {
        let meta = match path.symlink_metadata() {
            Ok(meta) => meta,
            // Keep the expected path even on an incomplete installation. The
            // worker reports dependencies/missing_file before attempting launch.
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => break,
            Err(e) => return Err(e.into()),
        };
        if !physical_dir(&meta) || path.canonicalize()? != *path {
            return Err(BrowserError::Invalid);
        }
        #[cfg(windows)]
        if browser_job::owner_sid(path)? != owner {
            return Err(BrowserError::Invalid);
        }
        #[cfg(unix)]
        if meta.uid() != owner {
            return Err(BrowserError::Invalid);
        }
    }
    Ok(browsers)
}

impl ManagedBrowser {
    /// All parameters are trusted deployment or authorization data.
    /// Never infer the permitted origin from the goal or the requested URL.
    pub fn new(
        worker: PathBuf,
        profiles: PathBuf,
        origin: String,
        home: PathBuf,
    ) -> Result<Self, BrowserError> {
        if !worker.is_absolute()
            || !profiles.is_absolute()
            || !worker.is_file()
            || !profiles.is_dir()
            || profiles.symlink_metadata()?.is_symlink()
        {
            return Err(BrowserError::Invalid);
        }
        validate_url(&origin, &origin)?;
        Ok(Self {
            worker,
            profiles: profiles.canonicalize()?,
            origin,
            home,
        })
    }

    fn lease(&self, owner: Uuid) -> Result<(File, PathBuf), BrowserError> {
        if owner.is_nil() {
            return Err(BrowserError::Invalid);
        }
        let path = self.profiles.join(owner.to_string());
        fs::create_dir_all(&path)?;
        if path.symlink_metadata()?.is_symlink() || path.canonicalize()? != path {
            return Err(BrowserError::Invalid);
        }
        let lock = File::options()
            .create(true)
            .truncate(false)
            .write(true)
            .open(path.join(".aoitalk.lock"))?;
        lock.try_lock().map_err(|error| match error {
            TryLockError::WouldBlock => BrowserError::Busy,
            TryLockError::Error(_) => BrowserError::Worker,
        })?;
        Ok((lock, path))
    }

    /// The callback receives the untrusted JevTransportInput without its signal.
    /// Return an authorized JevTransportReply, or Denied. No retry on ambiguity.
    pub async fn run<F, Fut>(
        &self,
        owner: Uuid,
        task: BrowserTask,
        stop: &Notify,
        mut judge: F,
    ) -> Result<BrowserResult, BrowserError>
    where
        F: FnMut(Value) -> Fut,
        Fut: Future<Output = Result<Value, BrowserError>>,
    {
        validate_url(&task.start_url, &self.origin)?;
        if !task.completion_url.is_empty() {
            validate_url(&task.completion_url, &self.origin)?;
        }
        if task.goal.trim().is_empty()
            || task.goal.len() > 8_192
            || !(1..=100).contains(&task.max_steps)
            || !(1..=600).contains(&task.max_seconds)
        {
            return Err(BrowserError::Invalid);
        }
        let (_lock, profile) = self.lease(owner)?;
        let mut command = Command::new("node");
        command.env_clear();
        for key in [
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "PROGRAMDATA",
            "TEMP",
            "TMP",
            "TMPDIR",
            "USERPROFILE",
            "HOME",
            "LOCALAPPDATA",
        ] {
            if let Some(value) = env::var_os(key) {
                command.env(key, value);
            }
        }
        const BROWSERS: &str = "PLAYWRIGHT_BROWSERS_PATH";
        if let Some(explicit) = env::var_os(BROWSERS).filter(|p| !p.is_empty()) {
            command.env(BROWSERS, explicit);
        } else if task.cdp_endpoint.is_none() {
            command.env(BROWSERS, managed_cache(&self.home)?);
            command.env("AOITALK_MANAGED_CACHE", "1");
        }
        #[cfg(windows)]
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        let mut child = command
            .arg(&self.worker)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let mut input = child.stdin.take().ok_or(BrowserError::ExitUnknown)?;
        let mut reader = BufReader::new(child.stdout.take().ok_or(BrowserError::ExitUnknown)?);
        // The trusted worker cannot launch/connect before receiving its first
        // line. Bind the exact process handle before sending any profile data.
        #[cfg(windows)]
        let job = match browser_job::WorkerJob::attach(&child) {
            Ok(job) => job,
            Err(_) => {
                drop(input);
                child.wait().await.map_err(|_| BrowserError::ExitUnknown)?;
                return Err(BrowserError::Worker);
            }
        };
        let deadline = Duration::from_secs(u64::from(task.max_seconds) + 25);
        let mut trace = WorkerTrace::default();
        let exchange = async {
            let mut initial = json!({"profile":profile, "origin":self.origin, "task":task});
            if let Some(endpoint) = initial["task"]["cdp_endpoint"].as_str() {
                let endpoint = endpoint.to_string();
                initial["cdp_endpoint"] = Value::String(endpoint);
            }
            send(&mut input, initial).await?;
            let mut serial = 0;
            let mut judgments = 0u32;
            loop {
                match trace.next(&mut reader).await? {
                    Event::Phase { .. } => {}
                    Event::Failure { .. } => return Err(BrowserError::Worker),
                    Event::Ask { id, input: request } => {
                        serial += 1;
                        judgments += 1;
                        if task.login_only
                            || id != serial
                            || judgments > 2 * u32::from(task.max_steps)
                        {
                            return Err(BrowserError::Worker);
                        }
                        let answer = judge(request).await?;
                        send(&mut input, json!({"id":id, "answer":answer})).await?;
                    }
                    Event::Authorize { id, input: request } => {
                        serial += 1;
                        if id != serial
                            || request.get("kind").and_then(Value::as_str) != Some("network")
                        {
                            return Err(BrowserError::Worker);
                        }
                        let answer = judge(request).await?;
                        send(&mut input, json!({"id":id, "answer":answer})).await?;
                    }
                    Event::Result { result } => return Ok(result),
                }
            }
        };
        let result = tokio::select! {
            biased;
            _ = stop.notified() => Err(BrowserError::Denied),
            reply = timeout(deadline, exchange) => reply.unwrap_or(Err(BrowserError::Timeout)),
        };
        drop(input);
        // Never authorize another request. Keep reading while Node flushes
        // its terminal frame; waiting first can deadlock on a full stdout pipe.
        let (status, slow) = {
            let observe = async {
                while !trace.result && trace.failure.is_none() {
                    if trace.next(&mut reader).await.is_err() {
                        break;
                    }
                }
                let mut sink = tokio::io::sink();
                let (status, _) =
                    tokio::join!(child.wait(), tokio::io::copy(&mut reader, &mut sink));
                let status = status?;
                #[cfg(windows)]
                while !job.empty()? {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
                Ok::<_, std::io::Error>(status)
            };
            // The caller's independent deadline can expire, but the original
            // shielded awaiter retains this lock and can still persist late proof.
            tokio::pin!(observe);
            match timeout(Duration::from_secs(5), &mut observe).await {
                Ok(status) => (status, false),
                Err(_) => (observe.await, true),
            }
        };
        let status = status.map_err(|_| trace.error(Some(WorkerCause::WaitFailed), false))?;
        let confirmed =
            trace.confirmed(status.code(), cfg!(windows) && task.cdp_endpoint.is_none());
        if slow {
            return Err(trace.error(Some(WorkerCause::WaitTimeout), confirmed));
        }
        if !confirmed {
            return Err(trace.error(None, false));
        }
        if status.success() || matches!(result, Err(BrowserError::Denied | BrowserError::Timeout)) {
            return result;
        }
        Err(trace.error(None, true))
    }
}

fn validate_url(value: &str, origin: &str) -> Result<(), BrowserError> {
    let url = Url::parse(value).map_err(|_| BrowserError::Invalid)?;
    if value.len() > 8192
        || !url.username().is_empty()
        || url.password().is_some()
        || url.origin().ascii_serialization() != origin
        || !(url.scheme() == "https"
            || (url.scheme() == "http" && url.host_str() == Some("127.0.0.1")))
    {
        return Err(BrowserError::Invalid);
    }
    Ok(())
}

async fn send(to: &mut ChildStdin, message: Value) -> Result<(), BrowserError> {
    let mut bytes = serde_json::to_vec(&message).map_err(|_| BrowserError::Worker)?;
    if bytes.len() >= FRAME_LIMIT as usize {
        return Err(BrowserError::Worker);
    }
    bytes.push(b'\n');
    to.write_all(&bytes).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failure_needs_correlated_non_dispatch_or_close() {
        let mut trace = WorkerTrace::default();
        assert!(!trace.confirmed(Some(74), true));
        trace.observe(WorkerPhase::Dependencies);
        trace.failure = Some(WorkerCause::MissingModule);
        assert!(trace.confirmed(Some(74), false));
        assert!(!trace.confirmed(Some(1), true));
        trace.observe(WorkerPhase::Launch);
        trace.observe(WorkerPhase::Validate);
        assert!(!trace.confirmed(Some(74), true));
        assert!(!trace.confirmed(Some(73), true));
        assert!(!trace.confirmed(Some(1), false));
        assert!(trace.confirmed(Some(1), true));
        trace.closing = true;
        assert!(trace.confirmed(Some(73), false));
        assert!(!trace.confirmed(None, true));
        assert!(!trace.confirmed(Some(0), true));
        assert!(
            serde_json::from_str::<Event>(
                r#"{"type":"failure","phase":"launch","cause":"arbitrary"}"#
            )
            .is_err()
        );
    }

    #[test]
    fn task_without_cdp_endpoint_stays_on_managed_profile() {
        let legacy = r#"{"goal":"read","start_url":"https://example.test/","max_steps":1,"max_seconds":10,"allow_search":false,"login_only":false,"completion_url":""}"#;
        let task: BrowserTask = serde_json::from_str(legacy).expect("legacy payload");
        assert_eq!(task.cdp_endpoint, None);
        let handed_off = r#"{"goal":"read","start_url":"https://example.test/","max_steps":1,"max_seconds":10,"allow_search":false,"login_only":false,"completion_url":"","cdp_endpoint":"ws://127.0.0.1:9333/devtools/browser/abc"}"#;
        let task: BrowserTask = serde_json::from_str(handed_off).expect("cdp payload");
        assert_eq!(
            task.cdp_endpoint.as_deref(),
            Some("ws://127.0.0.1:9333/devtools/browser/abc")
        );
    }

    #[test]
    fn scope_is_exact_and_rejects_embedded_credentials() {
        let origin = "https://example.test";
        assert!(validate_url("https://example.test/search?q=foo", origin).is_ok());
        for url in [
            "https://example.test:444",
            "https://user:password@example.test",
            "https://example.test.other",
            "file:///private",
            "http://example.test",
        ] {
            assert!(validate_url(url, origin).is_err());
        }
        assert!(validate_url("http://example.test", "http://example.test").is_err());
    }
    #[tokio::test]
    #[ignore = "Requires installed pnpm package, managed Chromium, and an isolated AOITALK_BROWSER_QA_ROOT"]
    async fn chromium_round_trip() -> anyhow::Result<()> {
        use tokio::net::TcpListener;
        let server = TcpListener::bind("127.0.0.1:0").await?;
        let origin = format!("http://{}", server.local_addr()?);
        let listener = tokio::spawn(async move {
            loop {
                let Ok((mut client, _)) = server.accept().await else {
                    break;
                };
                tokio::spawn(async move {
                    let mut req = [0; 2048];
                    let _ = client.read(&mut req).await;
                    let _ = client.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<p>Ready</p>").await;
                });
            }
        });
        let parent = PathBuf::from(env::var("AOITALK_BROWSER_QA_ROOT")?).canonicalize()?;
        let profiles = parent.join(format!("jev-{}", Uuid::new_v4()));
        fs::create_dir(&profiles)?;
        let worker = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../browser/worker.mjs");
        let owner = Uuid::new_v4();
        let home = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .canonicalize()?;
        let engine = ManagedBrowser::new(worker, profiles.clone(), origin.clone(), home)?;
        let (lock, _) = engine.lease(owner)?;
        assert!(matches!(engine.lease(owner), Err(BrowserError::Busy)));
        drop(lock);
        let task = || BrowserTask {
            goal: "Read the status".into(),
            start_url: origin.clone(),
            max_steps: 1,
            max_seconds: 10,
            allow_search: false,
            login_only: false,
            completion_url: String::new(),
            cdp_endpoint: None,
        };
        let response = engine
            .run(owner, task(), &Notify::new(), |request| async move {
                if request["kind"] == "network" {
                    return Ok(json!({"address":"127.0.0.1"}));
                }
                let choices = request["questions"]["action"]["criteria"]
                    .as_object()
                    .ok_or(BrowserError::Denied)?;
                let probabilities: serde_json::Map<_, _> = choices
                    .keys()
                    .map(|choice| (choice.clone(), json!(u8::from(choice == "done"))))
                    .collect();
                Ok(json!({
                    "answers": {
                        "action": {"type":"choice", "choice":"done", "probabilities":probabilities},
                        "goal_done": {"type":"noul", "noul": 1}, "stuck": {"type":"noul", "noul":0}
                    },
                    "usage": {"input_tokens":1, "output_tokens":1}, "model":"local-fixture"
                }))
            })
            .await;
        let denial = engine
            .run(owner, task(), &Notify::new(), |_| async {
                Err(BrowserError::Denied)
            })
            .await;
        listener.abort();
        fs::remove_dir_all(profiles)?;
        let response = response?;
        assert_eq!(response.text.as_deref(), Some("Ready"));
        assert_eq!(response.status, "done");
        assert_eq!(response.usage.jev_calls, 1);
        assert!(matches!(denial, Err(BrowserError::Denied)));
        Ok(())
    }
}
