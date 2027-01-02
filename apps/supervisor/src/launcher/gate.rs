//! The 58/85 backup start gate (`start_native.backup_start_gate`).
//!
//! The launcher keeps one exclusive (share mode 0) handle of
//! `85_CaddyGateway/runtime/state/aoitalk-backup-start-gate/operation.lock`
//! across validation and spawn, and enters only while no live backup lease
//! (`aoitalk-backup-lease/request.json`) exists. A lease that cannot be read
//! is trusted for the same 65 second grace as a live one.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read};
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde_json::Value;
use windows_sys::Win32::Storage::FileSystem::{
    FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_OPEN_REPARSE_POINT,
    FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE,
};

use super::Failure;
use super::paths::plain;

pub const GATE: &str = "aoitalk-backup-start-gate";
pub const LEASE: &str = "aoitalk-backup-lease";
pub const GRACE_SECONDS: f64 = 65.0;
pub const LEASE_LIMIT: u64 = 16 * 1024;

/// Wall clock, monotonic clock and sleep, replaceable in tests.
pub trait Clock {
    /// Seconds since the Unix epoch.
    fn time(&self) -> f64;
    fn monotonic(&self) -> f64;
    fn sleep(&self, seconds: f64);
}

/// Exactly the directory that 85's `Invoke-AoiTalkBackupStartGate` owns.
pub fn gate_path(gateway: &Path) -> Result<PathBuf, Failure> {
    plain(gateway, true)?;
    let mut path = gateway.to_path_buf();
    for name in ["runtime", "state", GATE] {
        path.push(name);
        match fs::create_dir(&path) {
            Ok(()) => {}
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e.into()),
        }
        plain(&path, true)?;
    }
    Ok(path.join("operation.lock"))
}

/// `start_native._open`: the exclusive gate handle, or a shared read of the
/// heartbeat that still lets 58 replace a complete JSON file atomically.
pub fn open(path: &Path, lock: bool) -> Result<File, Failure> {
    let mut options = OpenOptions::new();
    if lock {
        options.read(true).write(true).create(true).share_mode(0);
    } else {
        options
            .read(true)
            .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE);
    }
    options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    let file = options.open(path)?;
    let attributes = file.metadata()?.file_attributes();
    if attributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY) != 0 {
        return Err(Failure::check("起動ゲートに不正なファイルがあります。"));
    }
    Ok(file)
}

/// `str(lease.get(key, ""))` for the values Python can render as an owner id.
fn owner_text(lease: &serde_json::Map<String, Value>, key: &str) -> Option<String> {
    match lease.get(key) {
        None => Some(String::new()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(Value::Number(n)) if n.is_i64() || n.is_u64() => Some(n.to_string()),
        _ => None,
    }
}

fn is_owner(text: Option<String>) -> bool {
    text.is_some_and(|t| t.len() == 36 && t.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-'))
}

fn timestamp(value: Option<&Value>) -> Option<f64> {
    match value {
        Some(Value::Number(n)) => n.as_f64().filter(|v| v.is_finite()),
        _ => None,
    }
}

/// `start_native._active`: whether `raw` is a live lease of this service.
/// `None` means the lease is unreadable (Python raised `ValueError`).
pub fn active(raw: &[u8], now: f64) -> Option<bool> {
    let text = std::str::from_utf8(raw).ok()?;
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let Value::Object(lease) = serde_json::from_str::<Value>(text).ok()? else {
        return None;
    };
    let schema = match lease.get("schema_version") {
        Some(Value::Number(n)) => n.as_f64() == Some(1.0),
        // Python compares `True == 1`.
        Some(Value::Bool(b)) => *b,
        _ => false,
    };
    if !schema
        || lease.get("service") != Some(&Value::String("at".into()))
        || !is_owner(owner_text(&lease, "owner"))
        || !is_owner(owner_text(&lease, "generation"))
    {
        return Some(false);
    }
    let heartbeat = timestamp(lease.get("heartbeat_at"))?;
    let expiry = timestamp(lease.get("expires_at"))?;
    Some(
        now < expiry
            && expiry <= now + GRACE_SECONDS
            && now - 60.0 <= heartbeat
            && heartbeat <= now + 5.0,
    )
}

/// Outcome of a lease read that did not decide the gate.
#[derive(Debug)]
pub enum LeaseRead {
    /// Fail the launch (a link or an invalid gate file).
    Abort(Failure),
    /// Present but not readable now; fall back to its modification time.
    Unreadable,
}

fn not_found(error: &io::Error) -> bool {
    error.kind() == io::ErrorKind::NotFound || matches!(error.raw_os_error(), Some(2 | 3))
}

/// `start_native._read_lease`.
pub fn read_lease(path: &Path, now: f64) -> Result<bool, LeaseRead> {
    let parent = path.parent().unwrap_or(path);
    match plain(parent, true) {
        Ok(()) => {}
        Err(Failure::Io(e)) if not_found(&e) => return Ok(false),
        Err(Failure::Io(_)) => return Err(LeaseRead::Unreadable),
        Err(other) => return Err(LeaseRead::Abort(other)),
    }
    let file = match open(path, false) {
        Ok(file) => file,
        Err(Failure::Io(e)) if not_found(&e) => return Ok(false),
        Err(Failure::Io(_)) => return Err(LeaseRead::Unreadable),
        Err(other) => return Err(LeaseRead::Abort(other)),
    };
    let size = file.metadata().map_err(|_| LeaseRead::Unreadable)?.len();
    if !(1..=LEASE_LIMIT).contains(&size) {
        return Err(LeaseRead::Unreadable);
    }
    let mut raw = Vec::new();
    file.take(LEASE_LIMIT + 1)
        .read_to_end(&mut raw)
        .map_err(|_| LeaseRead::Unreadable)?;
    if raw.len() as u64 > LEASE_LIMIT {
        return Err(LeaseRead::Unreadable);
    }
    active(&raw, now).ok_or(LeaseRead::Unreadable)
}

/// Seconds since the epoch at which `path` was last modified.
fn modified(path: &Path) -> io::Result<f64> {
    let time = fs::metadata(path)?.modified()?;
    Ok(time
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0))
}

/// The held gate; dropping it closes the exclusive handle.
#[derive(Debug)]
pub struct BackupStartGate {
    _lock: File,
}

/// Same OS file barrier, heartbeat and stale-file grace as 85 and 58. The
/// launcher waits for a running backup without a deadline.
pub fn backup_start_gate(gateway: &Path, clock: &dyn Clock) -> Result<BackupStartGate, Failure> {
    let lock_path = gate_path(gateway)?;
    let state = lock_path
        .parent()
        .and_then(Path::parent)
        .ok_or_else(|| Failure::check("起動ゲートの場所を確認できません。"))?;
    let request = state.join(LEASE).join("request.json");
    let mut unreadable_since: Option<f64> = None;
    loop {
        let lock = match open(&lock_path, true) {
            Ok(file) => file,
            Err(Failure::Io(e)) if matches!(e.raw_os_error(), Some(32 | 33)) => {
                // Sharing or lock violation: 85 or 58 holds the gate.
                clock.sleep(0.1);
                continue;
            }
            Err(other) => return Err(other),
        };
        let blocked = match read_lease(&request, clock.time()) {
            Ok(blocked) => {
                unreadable_since = None;
                blocked
            }
            Err(LeaseRead::Abort(failure)) => return Err(failure),
            Err(LeaseRead::Unreadable) => {
                // Never discard a fresh lease just because its writer had it open.
                let age = match plain(&request, false) {
                    Ok(()) => modified(&request).ok().map(|m| clock.time() - m),
                    Err(Failure::Io(_)) => None,
                    Err(other) => return Err(other),
                };
                match age {
                    Some(age) => {
                        unreadable_since = None;
                        age <= GRACE_SECONDS
                    }
                    None => {
                        let since = *unreadable_since.get_or_insert_with(|| clock.monotonic());
                        clock.monotonic() - since < GRACE_SECONDS
                    }
                }
            }
        };
        if !blocked {
            return Ok(BackupStartGate { _lock: lock });
        }
        drop(lock);
        clock.sleep(0.25);
    }
}
