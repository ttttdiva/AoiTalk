//! `build_native_runtime._public_settings`: only the presentation contract
//! (profile, base path, port, branding) is read from the environment.

use std::collections::BTreeSet;

use serde_json::{Map, Value, json};

use super::Rejection;
use super::text::strip;
use super::url::{Split, urlsplit};
use crate::launcher::env::{Env, WEB_ENV};

/// The public settings of one launch, as recorded in a manifest.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Settings {
    pub profile: String,
    pub base_path: String,
    pub port: u16,
    /// `(key, value)` in `WEB_ENV` order.
    pub branding: Vec<(String, String)>,
}

impl Settings {
    /// The dict `_public_settings` returns.
    pub fn to_value(&self) -> Value {
        let branding: Map<String, Value> = self
            .branding
            .iter()
            .map(|(k, v)| (k.clone(), Value::String(v.clone())))
            .collect();
        json!({
            "profile": self.profile,
            "base_path": self.base_path,
            "port": self.port,
            "branding": branding,
        })
    }
}

fn malformed(name: &str) -> Rejection {
    Rejection::Build(format!("公開設定の形式が不正です。{name}"))
}

fn setting(env: &Env, name: &str, alias: &str, default: &str) -> Result<String, Rejection> {
    let mut raw = Vec::new();
    for key in [format!("AOITALK_{name}"), alias.to_string()] {
        if let Some(value) = env.get(&key) {
            raw.push(value.to_str().ok_or_else(|| malformed(name))?);
        }
    }
    if raw.iter().any(|v| v.contains(['\r', '\n', '\0'])) {
        return Err(malformed(name));
    }
    let values: BTreeSet<&str> = raw.iter().map(|v| strip(v)).collect();
    if values.len() > 1 {
        return Err(Rejection::Build(format!("公開設定が一致しません。{name}")));
    }
    let value = values.into_iter().next().unwrap_or(default);
    if value.chars().count() > 4096 {
        return Err(malformed(name));
    }
    Ok(value.to_string())
}

const VALUE_ERROR: &str = "ValueError";

fn split(url: &str) -> Result<Split, Rejection> {
    urlsplit(url).map_err(|_| Rejection::Caught(VALUE_ERROR.to_string()))
}

fn check_branding(icon: &str, origins: &str) -> Result<(), Rejection> {
    let mut allowed = Vec::new();
    for item in origins.split(',') {
        let url = split(item)?;
        if !matches!(url.scheme.as_str(), "https" | "http")
            || !url.has_hostname()
            || url.username().is_some()
            || url.password().is_some()
            || !url.query.is_empty()
            || !url.fragment.is_empty()
            || !matches!(url.path.as_str(), "" | "/")
            || item.chars().any(|c| super::text::isspace(c) || c == '\\')
        {
            return Err(Rejection::Build(
                "公開 origin に資格情報・パス・クエリを含めることはできません。".to_string(),
            ));
        }
        url.port()
            .map_err(|_| Rejection::Caught(VALUE_ERROR.to_string()))?;
        allowed.push((url.scheme, url.netloc));
    }
    let url = split(icon)?;
    if !allowed
        .iter()
        .any(|(scheme, netloc)| *scheme == url.scheme && *netloc == url.netloc)
        || !url.path.starts_with('/')
        || !url.query.is_empty()
        || !url.fragment.is_empty()
        || icon.contains('\\')
        || url.path.split('/').any(|segment| segment == "..")
    {
        return Err(Rejection::Build(
            "アイコンは公開 origin の固定 URL で指定してください。".to_string(),
        ));
    }
    Ok(())
}

/// `_public_settings(environ)`.
pub fn public_settings(env: &Env) -> Result<Settings, Rejection> {
    let enterprise = ["AOITALK_PROFILE", "AIVTUBER_ENV"].iter().any(|name| {
        env.get(*name)
            .and_then(|v| v.to_str())
            .is_some_and(|v| strip(v).to_lowercase() == "enterprise")
    });
    let profile = if enterprise { "enterprise" } else { "personal" };
    let base = setting(env, "PUBLIC_BASE_PATH", "NEXT_PUBLIC_BASE_PATH", "/at")?;
    let base = base.strip_suffix('/').unwrap_or(&base).to_string();
    if !matches!(base.as_str(), "" | "/at") {
        return Err(Rejection::Build("Web の公開パスが不正です。".to_string()));
    }
    let port = setting(env, "NEXT_PORT", "NEXT_PORT", "3002")?;
    let port = (1..=5)
        .contains(&port.len())
        .then_some(&port)
        .filter(|p| p.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|p| p.parse::<u32>().ok())
        .filter(|p| (1..=65535).contains(p))
        .ok_or_else(|| Rejection::Build("Web のポートが不正です。".to_string()))?;
    let mut branding = Vec::new();
    for key in WEB_ENV {
        branding.push((
            key.to_string(),
            setting(env, key, &format!("NEXT_PUBLIC_{key}"), "")?,
        ));
    }
    let (title, icon, origins) = (&branding[0].1, &branding[1].1, &branding[2].1);
    if branding.iter().any(|(_, v)| !v.is_empty()) {
        if branding.iter().any(|(_, v)| v.is_empty()) || title.chars().count() > 256 {
            return Err(Rejection::Build(
                "サイト名・アイコン・公開 origin を一式指定してください。".to_string(),
            ));
        }
        check_branding(icon, origins)?;
    }
    Ok(Settings {
        profile: profile.to_string(),
        base_path: base,
        port: port as u16,
        branding,
    })
}
