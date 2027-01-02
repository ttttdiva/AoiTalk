//! Vellium 49be0c0 providerHttp, providerSession and requestTimeout.
//! No network or executor dependency. Scope is owned by the request, never thread-local.
//! The caller supplies cancellable wait and send futures and advances the deadline.
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, net::Ipv4Addr, sync::LazyLock};
use url::Url;
use uuid::Uuid;

pub const VELLIUM_USER_AGENT: &str = "Vellium/2.1.1";
pub const DEFAULT_RETRY_DELAYS_MS: &[u64] = &[0, 500, 1500, 3000, 5000];
pub const DEFAULT_RETRY_STATUSES: &[u16] = &[502, 503, 504];
pub type Headers = BTreeMap<String, String>;

#[derive(Clone)]
pub struct ProviderSession(String);

impl ProviderSession {
    pub fn scoped(key: &str) -> Self {
        let hash = Sha256::digest(format!("vellium:{key}").as_bytes());
        Self(
            hash[..16]
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect(),
        )
    }

    pub fn apply(&self, url: &str, headers: &mut Headers) {
        if is_open_code_go_url(url) {
            set_default(headers, "user-agent", VELLIUM_USER_AGENT);
            set_default(headers, "x-opencode-session", &self.0);
        }
    }
}

impl Default for ProviderSession {
    fn default() -> Self {
        static PROCESS: LazyLock<ProviderSession> =
            LazyLock::new(|| ProviderSession::scoped(&Uuid::new_v4().to_string()));
        PROCESS.clone()
    }
}

fn set_default(headers: &mut Headers, key: &str, value: &str) {
    if !headers.keys().any(|name| name.eq_ignore_ascii_case(key)) {
        headers.insert(key.to_owned(), value.to_owned());
    }
}

pub fn is_open_code_go_url(raw: &str) -> bool {
    Url::parse(raw).is_ok_and(|url| {
        url.host_str() == Some("opencode.ai")
            && (url.path() == "/inference/go" || url.path().starts_with("/inference/go/"))
    })
}

fn private_endpoint(raw: &str) -> bool {
    let Ok(url) = Url::parse(raw) else {
        return false;
    };
    let host = url.host_str().unwrap_or_default();
    if matches!(host, "localhost" | "[::1]") || host.ends_with(".local") {
        return true;
    }
    host.parse::<Ipv4Addr>().is_ok_and(|ip| {
        ip.is_loopback() || ip.is_private() || matches!(ip.octets(), [100, 64..=127, _, _])
    })
}

fn endpoint(raw: &str) -> String {
    let Ok(mut url) = Url::parse(raw) else {
        return "(invalid endpoint)".to_owned();
    };
    if !matches!(url.scheme(), "http" | "https") {
        return "(invalid endpoint)".to_owned();
    }
    let _ = url.set_username("");
    let _ = url.set_password(None);
    url.set_query(None);
    url.set_fragment(None);
    url.to_string()
}

#[derive(Default, Debug, Clone)]
pub struct NetworkFailure {
    pub message: String,
    pub code: String,
    pub cause_message: String,
    pub cause_code: String,
    pub syscall: String,
    pub address: String,
    pub port: Option<u16>,
    pub aborted: bool,
}

impl NetworkFailure {
    fn code(&self) -> &str {
        match self.cause_code.trim() {
            "" => self.code.trim(),
            value => value,
        }
    }

    pub fn can_retry(&self, url: &str) -> bool {
        if self.aborted {
            return false;
        }
        match self.code() {
            "EAI_AGAIN"
            | "ECONNREFUSED"
            | "EHOSTDOWN"
            | "EHOSTUNREACH"
            | "ENETDOWN"
            | "ENETUNREACH"
            | "ENOTFOUND"
            | "UND_ERR_CONNECT_TIMEOUT" => true,
            "ECONNRESET" | "EPIPE" | "UND_ERR_SOCKET" => private_endpoint(url),
            _ => false,
        }
    }

    pub fn describe(&self) -> String {
        let message = if self.message.is_empty() {
            "Unknown network error"
        } else {
            self.message.as_str()
        };
        let mut parts = vec![message];
        if !self.cause_message.is_empty() {
            for value in [self.code(), self.cause_message.as_str()] {
                if !value.is_empty() && !parts.contains(&value) {
                    parts.push(value);
                }
            }
        } else {
            let target = match (self.address.trim(), self.port) {
                ("", Some(port)) => port.to_string(),
                (address, Some(port)) => format!("{address}:{port}"),
                (address, None) => address.to_owned(),
            };
            let details = [self.code(), self.syscall.trim(), &target]
                .into_iter()
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(" ");
            if !details.is_empty() {
                return format!("{message}: {details}");
            }
        }
        parts.join(": ")
    }
}

pub struct ProviderRequest<'a> {
    pub url: &'a str,
    pub method: &'a str,
    pub headers: Headers,
    pub cache: &'a str,
    pub delays_ms: &'a [u64],
    pub retry_statuses: &'a [u16],
    pub session: ProviderSession,
}

impl<'a> ProviderRequest<'a> {
    pub fn new(url: &'a str) -> Self {
        Self {
            url,
            method: "GET",
            headers: Headers::new(),
            cache: "no-store",
            delays_ms: DEFAULT_RETRY_DELAYS_MS,
            retry_statuses: DEFAULT_RETRY_STATUSES,
            session: ProviderSession::default(),
        }
    }

    /// The response handle must release unread bodies on drop. Returning Err
    /// from wait or setting aborted on a send failure cancels all future retries.
    pub async fn fetch<T, W, S>(
        mut self,
        mut wait: impl FnMut(u64) -> W,
        mut send: impl FnMut(&Self) -> S,
    ) -> Result<(u16, T), String>
    where
        W: Future<Output = Result<(), String>>,
        S: Future<Output = Result<(u16, T), NetworkFailure>>,
    {
        self.session.apply(self.url, &mut self.headers);
        set_default(&mut self.headers, "connection", "close");
        set_default(&mut self.headers, "cache-control", "no-cache");
        let delays = if self.delays_ms.is_empty() {
            DEFAULT_RETRY_DELAYS_MS
        } else {
            self.delays_ms
        };
        let mut delays = delays.iter().peekable();
        while let Some(&delay) = delays.next() {
            wait(delay).await?;
            let more = delays.peek().is_some();
            match send(&self).await {
                Ok((status, _)) if more && self.retry_statuses.contains(&status) => continue,
                Ok(result) => return Ok(result),
                Err(error) if error.aborted => return Err(error.message),
                Err(error) if more && error.can_retry(self.url) => continue,
                Err(error) => {
                    return Err(format!(
                        "Provider request failed: {} {} ({})",
                        self.method.to_uppercase(),
                        endpoint(self.url),
                        error.describe()
                    ));
                }
            }
        }
        unreachable!("default retry schedule is non-empty")
    }
}

/// Clock-independent state, driven by elapsed monotonic milliseconds.
pub struct RequestTimeout {
    delay_ms: Option<u64>,
    label: String,
    reason: Option<String>,
}

impl RequestTimeout {
    pub fn new(seconds: f64, label: &str) -> Self {
        let millis = (seconds * 1000.0).floor() as u64;
        Self {
            delay_ms: (millis > 0).then_some(millis),
            label: label.to_owned(),
            reason: None,
        }
    }
    pub fn delay_ms(&self) -> Option<u64> {
        self.delay_ms
    }
    pub fn poll(&mut self, elapsed_ms: u64) -> Option<&str> {
        if let Some(ms) = self.delay_ms
            && elapsed_ms >= ms
        {
            self.reason = Some(format!("{} timed out after {}s", self.label, ms / 1000));
            self.dispose();
        }
        self.reason.as_deref()
    }
    pub fn dispose(&mut self) {
        self.delay_ms = None;
    }
}
