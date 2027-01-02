//! Backend child environment (`start_native.launch_environment`).
//!
//! `scripts/start_native.py` keeps the same function for
//! `scripts/restart_aoitalk.py`'s in-process native build; keep both in step.

use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::path::Path;

use super::Failure;
use super::dotenv;
use super::paths::{lexists, plain, same_path};

/// Process environment with Windows (upper-case) keys, as `os.environ`.
pub type Env = BTreeMap<String, OsString>;

/// `build_native_runtime.WEB_ENV`.
pub const WEB_ENV: [&str; 3] = ["BROWSER_TITLE", "BROWSER_ICON", "BROWSER_BRANDING_ORIGINS"];

/// The public profile selectors read from `.env` when the process lacks them.
pub const PROFILE_SELECTORS: [&str; 2] = ["AOITALK_PROFILE", "AIVTUBER_ENV"];

/// Overrides an untrusted caller might leave in the environment.
const REMOVED: [&str; 10] = [
    "AOITALK_NATIVE_LIBRARY",
    "AOITALK_NATIVE_STATIC_DIR",
    "AOITALK_NATIVE_GENERATION",
    "AOITALK_NATIVE_PROFILE",
    "AOITALK_NATIVE_WEB_ADDR",
    "AOITALK_UPSTREAM",
    "APP_STATIC_DIR",
    "APP_ADDR",
    "PYTHONPATH",
    "PYTHONHOME",
];

/// `os.environ` of this process: keys upper-cased, drive variables skipped.
pub fn from_os(vars: impl IntoIterator<Item = (OsString, OsString)>) -> Env {
    vars.into_iter()
        .filter_map(|(key, value)| {
            let key = key.to_string_lossy().to_uppercase();
            (!key.is_empty() && !key.starts_with('=')).then_some((key, value))
        })
        .collect()
}

fn text<'a>(env: &'a Env, key: &str) -> Option<&'a str> {
    env.get(key).and_then(|v| v.to_str())
}

fn present(env: &Env, key: &str) -> bool {
    env.get(key).is_some_and(|v| !v.is_empty())
}

pub fn launch_environment(
    root: &Path,
    supplied: &Env,
    backend: i64,
    frontend: i64,
) -> Result<Env, Failure> {
    let ports = 1..=65535;
    if backend == frontend || !ports.contains(&backend) || !ports.contains(&frontend) {
        return Err(Failure::check(
            "Gateway と Supervisor のポートが一致しません。",
        ));
    }
    if text(supplied, "AOITALK_PUBLIC_BASE_PATH") != Some("/at")
        || text(supplied, "AOITALK_NEXT_PORT") != Some(frontend.to_string().as_str())
    {
        return Err(Failure::check(
            "Gateway の公開パスと Web 接続先を確認してください。",
        ));
    }
    if !WEB_ENV
        .iter()
        .all(|name| present(supplied, &format!("AOITALK_{name}")))
    {
        return Err(Failure::check("ブラウザーの公開設定が揃っていません。"));
    }
    for selector in ["GATEWAY_AOITALK_ROOT", "GATEWAY_AOITALK_WORKING_DIRECTORY"] {
        if let Some(value) = supplied.get(selector).filter(|v| !v.is_empty())
            && !same_path(Path::new(value), root)
        {
            return Err(Failure::check("登録された別の配備先を上書きできません。"));
        }
    }
    let mut env = supplied.clone();
    // Match setup and main.py before accepting a generation: never prepare
    // personal assets for an Enterprise installation. No secret from the
    // application file enters the launcher's process environment.
    let dotenv = root.join(".env");
    if lexists(&dotenv) {
        plain(&dotenv, false)?;
        let raw = std::fs::read(&dotenv)?;
        let content = String::from_utf8(raw).map_err(|_| Failure::other("UnicodeDecodeError"))?;
        let values = dotenv::values(&content);
        for key in PROFILE_SELECTORS {
            if env.contains_key(key) {
                continue;
            }
            if let Some(Some(value)) = values.get(key) {
                if value.contains("${") {
                    return Err(Failure::check("プロファイルには展開済みの値が必要です。"));
                }
                env.insert(key.to_string(), OsString::from(value));
            }
        }
    }
    for key in REMOVED {
        env.remove(key);
    }
    let backend = backend.to_string();
    let frontend = frontend.to_string();
    let fixed: [(&str, &str); 16] = [
        ("AOITALK_SUPERVISED_STARTUP", "true"),
        // Preserve local audio in the unified Windows profile.
        ("AOITALK_HEADLESS", "false"),
        ("AOITALK_WEB_AUTO_OPEN", "false"),
        ("WEB_AUTO_OPEN", "false"),
        ("AOITALK_SKIP_CADDY", "true"),
        ("SKIP_CADDY", "true"),
        ("AOITALK_WEB_HOST", "127.0.0.1"),
        ("WEB_HOST", "127.0.0.1"),
        ("AOITALK_WEB_PORT", &backend),
        ("WEB_PORT", &backend),
        ("AOITALK_NEXT_HOST", "127.0.0.1"),
        ("NEXT_HOST", "127.0.0.1"),
        ("NEXT_PORT", &frontend),
        ("BASE_PATH", "/at"),
        ("PYTHONUNBUFFERED", "1"),
        ("PYTHONIOENCODING", "utf-8"),
    ];
    for (key, value) in fixed {
        env.insert(key.to_string(), OsStr::new(value).to_os_string());
    }
    Ok(env)
}
