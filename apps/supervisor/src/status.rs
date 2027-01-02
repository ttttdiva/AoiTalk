//! `status.json` / `start-backend.json` in the supervisor state directory.
//!
//! The document shapes are the contract shared with
//! `scripts/windows_supervisor.py` (`--request-backend`, `--wait-backend-exit`)
//! and the 85 wake path:
//!
//! ```json
//! {"schema": 1, "pid": 1234, "created": 1766000000.12, "updated": 1766000002.0,
//!  "request": "hex-or-null",
//!  "services": {"Backend": {"state": "ready", "desired": true, "epoch": "hex",
//!                           "pid": 5678, "last_exit": null}, ...,
//!               "Frontend": {"state": "ready", "desired": true}}}
//! ```

use std::io;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

pub use crate::config::read_json_value as read_json;

/// Supervisor state directory: `%LOCALAPPDATA%\AoiTalk\supervisor`, or
/// `<root>\AoiTalk\supervisor` when `LOCALAPPDATA` is not set.
pub fn default_state_dir(root: &Path) -> PathBuf {
    std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| root.to_path_buf())
        .join("AoiTalk")
        .join("supervisor")
}

pub fn status_path(state: &Path) -> PathBuf {
    state.join("status.json")
}

pub fn request_path(state: &Path) -> PathBuf {
    state.join("start-backend.json")
}

/// Wall clock as Unix seconds.
pub fn wall_time() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// 32 lowercase hex digits, the same shape as Python's `uuid4().hex`.
pub fn new_hex_id() -> String {
    uuid::Uuid::new_v4().simple().to_string()
}

/// Write JSON atomically: unique temp file, then replace (retrying briefly
/// while a reader holds the target open).
pub fn write_json(path: &Path, data: &Value) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let name = path
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let temp = path.with_file_name(format!("{name}.{}.tmp", new_hex_id()));
    let result = (|| {
        std::fs::write(&temp, serde_json::to_vec(data)?)?;
        let mut attempt = 0;
        loop {
            match std::fs::rename(&temp, path) {
                Ok(()) => return Ok(()),
                Err(error) if error.kind() == io::ErrorKind::PermissionDenied && attempt < 4 => {
                    attempt += 1;
                    std::thread::sleep(Duration::from_millis(50));
                }
                Err(error) => return Err(error),
            }
        }
    })();
    let _ = std::fs::remove_file(&temp);
    result
}

/// Body of `start-backend.json`.
pub fn backend_request(id: &str, created: f64) -> Value {
    json!({"id": id, "created": created})
}

/// Python `float(value)` for the subset that can appear in JSON.
pub fn as_float(value: &Value) -> Option<f64> {
    match value {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

/// Python truthiness of a JSON value.
pub fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

/// `int(value)` for a PID field.
pub fn as_pid(value: Option<&Value>) -> Option<u32> {
    match value? {
        Value::Number(n) => n
            .as_u64()
            .or_else(|| n.as_f64().filter(|f| *f >= 0.0).map(|f| f.trunc() as u64))
            .and_then(|v| u32::try_from(v).ok()),
        Value::String(s) => s.trim().parse().ok(),
        Value::Bool(b) => Some(u32::from(*b)),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn write_json_replaces_atomically_without_leftovers() {
        let dir = tempdir().unwrap();
        let path = status_path(dir.path());
        write_json(&path, &json!({"a": 1})).unwrap();
        write_json(&path, &json!({"a": "二"})).unwrap();
        assert_eq!(read_json(&path), Some(json!({"a": "二"})));
        let names: Vec<_> = std::fs::read_dir(dir.path()).unwrap().collect();
        assert_eq!(names.len(), 1, "temp files left behind");
    }

    #[test]
    fn read_json_tolerates_bom_and_rejects_garbage() {
        let dir = tempdir().unwrap();
        let path = request_path(dir.path());
        std::fs::write(&path, "\u{feff}{\"id\": \"x\", \"created\": 1.5}").unwrap();
        assert_eq!(read_json(&path), Some(backend_request("x", 1.5)));
        std::fs::write(&path, "{not json").unwrap();
        assert_eq!(read_json(&path), None);
        assert_eq!(read_json(&dir.path().join("missing.json")), None);
    }

    #[test]
    fn python_coercions() {
        assert_eq!(as_float(&json!(3)), Some(3.0));
        assert_eq!(as_float(&json!("2.5")), Some(2.5));
        assert_eq!(as_float(&json!(true)), Some(1.0));
        assert_eq!(as_float(&json!(null)), None);
        assert_eq!(as_float(&json!([1])), None);
        assert!(truthy(Some(&json!("x"))));
        assert!(!truthy(Some(&json!(""))));
        assert!(!truthy(Some(&json!(0))));
        assert!(!truthy(None));
        assert_eq!(as_pid(Some(&json!(42))), Some(42));
        assert_eq!(as_pid(Some(&json!("42"))), Some(42));
        assert_eq!(as_pid(Some(&json!(-1))), None);
        assert_eq!(new_hex_id().len(), 32);
    }
}
