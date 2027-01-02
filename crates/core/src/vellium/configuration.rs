//! Pure configuration boundaries from Vellium 49be0c0 (secretFields,
//! secretMigration, settingsRow). Key custody, authentication, storage and
//! recovery permissions belong to the host. This module never opens files.
use super::settings::{js_string, trim_js};
use regex::Regex;
use serde_json::{Value, json};
use std::sync::LazyLock;

const ENDPOINTS: [&str; 5] = ["models", "voices", "test", "chat", "tts"];

pub fn is_sensitive_secret_name(name: &str) -> bool {
    name.to_uppercase()
        .split(|c: char| !c.is_ascii_alphanumeric())
        .any(|token| {
            matches!(
                token,
                "AUTH"
                    | "AUTHORIZATION"
                    | "BEARER"
                    | "COOKIE"
                    | "CREDENTIAL"
                    | "CREDENTIALS"
                    | "DSN"
                    | "KEY"
                    | "APIKEY"
                    | "PASS"
                    | "PASSPHRASE"
                    | "PASSWD"
                    | "PASSWORD"
                    | "PAT"
                    | "PRIVATE"
                    | "SECRET"
                    | "SESSION"
                    | "SIGNATURE"
                    | "TOKEN"
            ) || ["APIKEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD"]
                .iter()
                .any(|suffix| token.ends_with(*suffix))
        })
}

pub(super) fn mask(value: &str) -> String {
    let units: Vec<_> = value.encode_utf16().collect();
    if units.len() <= 8 {
        return "********".into();
    }
    format!(
        "{}***{}",
        String::from_utf16_lossy(&units[..4]),
        String::from_utf16_lossy(&units[units.len() - 4..])
    )
}

pub fn mask_url_credentials(url: &str) -> String {
    static AUTHORITY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^([a-z][a-z0-9+.-]*://)([^/?#@\s]*)@")
            .unwrap_or_else(|e| panic!("invalid URL pattern: {e}"))
    });
    AUTHORITY
        .replace(url, |captures: &regex::Captures<'_>| {
            let info = &captures[2];
            let safe = if let Some((user, _)) = info.split_once(':') {
                format!("{user}:****")
            } else if info.is_empty() {
                String::new()
            } else {
                mask(info)
            };
            format!("{}{safe}@", &captures[1])
        })
        .into_owned()
}

fn present_header(name: &str, value: &str) -> String {
    static PLACEHOLDERS: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)\{\{[^{}]*\}\}|\b(bearer|basic|token)\b")
            .unwrap_or_else(|e| panic!("invalid header pattern: {e}"))
    });
    if is_sensitive_secret_name(name) && !trim_js(&PLACEHOLDERS.replace_all(value, "")).is_empty() {
        mask(value)
    } else {
        value.to_owned()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Operation {
    Seal,
    Open,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
#[error("Protected configuration value unavailable")]
pub struct ProtectedValueError;

/// Slot components are separate to avoid aliasing IDs or header names containing
/// separators. The caller additionally binds them to its authorized owner.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Slot<'a> {
    ProviderKey(&'a str),
    Proxy(&'a str),
    Speech(&'a str),
    Environment(&'a str),
    Header {
        adapter: &'a str,
        endpoint: &'a str,
        name: &'a str,
    },
}

/// Implemented by the host's existing field protection service. No keys,
/// filesystem paths or sensitive error details enter this API.
pub trait FieldProtection {
    fn transform(
        &mut self,
        op: Operation,
        slot: Slot<'_>,
        value: &str,
    ) -> Result<String, ProtectedValueError>;
}

fn envelope(s: &str) -> bool {
    s.starts_with("enc:v1:") || s.starts_with("vlt1:")
}

pub fn open_stored(
    service: &mut impl FieldProtection,
    slot: Slot<'_>,
    stored: Option<&str>,
) -> Result<String, ProtectedValueError> {
    let value = stored.unwrap_or_default();
    if !envelope(value) {
        return Ok(value.into());
    }
    service.transform(Operation::Open, slot, value)
}

fn protect(
    service: &mut impl FieldProtection,
    slot: Slot<'_>,
    value: &str,
) -> Result<String, ProtectedValueError> {
    if value.is_empty() || envelope(value) {
        return Ok(value.into());
    }
    let protected = service.transform(Operation::Seal, slot, value)?;
    if !envelope(&protected) {
        return Err(ProtectedValueError);
    }
    Ok(protected)
}

/// Resolve an opaque client echo using only the already-authorized field.
pub fn resolve_client_echo(
    service: &mut impl FieldProtection,
    slot: Slot<'_>,
    incoming: &str,
    previous: &str,
) -> Result<String, ProtectedValueError> {
    if !envelope(incoming) {
        return Ok(incoming.into());
    }
    if incoming != previous {
        return Ok(String::new());
    }
    open_stored(service, slot, Some(previous))
}

/// Only a same-slot echo may retain a stored ciphertext. The incoming value
/// cannot select a different stored field through an envelope of its own.
fn update(
    service: &mut impl FieldProtection,
    slot: Slot<'_>,
    incoming: &str,
    previous: &str,
    limit: usize,
    present: impl Fn(&str) -> String,
) -> Result<Option<String>, ProtectedValueError> {
    let incoming = trim_js(incoming);
    if incoming.is_empty() {
        return Ok(None);
    }
    if !previous.is_empty() && incoming == previous {
        return protect(service, slot, previous).map(Some);
    }
    if envelope(incoming) {
        return Ok(None);
    }
    let old = open_stored(service, slot, Some(previous))?;
    if !old.is_empty() && incoming == present(&old) {
        return protect(service, slot, previous).map(Some);
    }
    let value = String::from_utf16_lossy(&incoming.encode_utf16().take(limit).collect::<Vec<_>>());
    protect(service, slot, &value).map(Some)
}

pub fn update_proxy(
    service: &mut impl FieldProtection,
    provider: &str,
    incoming: &str,
    previous: Option<&str>,
) -> Result<Option<String>, ProtectedValueError> {
    update(
        service,
        Slot::Proxy(provider),
        incoming,
        previous.unwrap_or_default(),
        2048,
        mask_url_credentials,
    )
}

pub fn present_proxy(
    service: &mut impl FieldProtection,
    provider: &str,
    stored: Option<&str>,
) -> Result<Option<String>, ProtectedValueError> {
    let value = open_stored(service, Slot::Proxy(provider), stored)?;
    Ok((!value.is_empty()).then(|| mask_url_credentials(&value)))
}

/// Return only the requested endpoint's headers. Never serialize a full
/// provider record or settings payload into a client-facing response.
pub fn present_headers(
    service: &mut impl FieldProtection,
    adapter: &str,
    endpoint: &str,
    headers: &Value,
) -> Result<Value, ProtectedValueError> {
    if !ENDPOINTS.contains(&endpoint) || adapter.is_empty() {
        return Err(ProtectedValueError);
    }
    let mut result = json!({});
    for (name, v) in headers.as_object().into_iter().flatten() {
        let slot = Slot::Header {
            adapter,
            endpoint,
            name,
        };
        let plain = open_stored(service, slot, v.as_str())?;
        result[name] = present_header(name, &plain).into();
    }
    Ok(result)
}

pub fn update_headers(
    service: &mut impl FieldProtection,
    adapter: &str,
    endpoint: &str,
    incoming: &Value,
    stored_adapters: &Value,
) -> Result<Value, ProtectedValueError> {
    if !ENDPOINTS.contains(&endpoint) || adapter.is_empty() {
        return Err(ProtectedValueError);
    }
    let mut matching = stored_adapters
        .as_array()
        .into_iter()
        .flatten()
        .filter(|row| row["id"] == adapter);
    let stored = matching.next().unwrap_or(&Value::Null);
    if matching.next().is_some() {
        return Err(ProtectedValueError);
    }
    let previous = &stored[endpoint]["headersTemplate"];
    let mut result = json!({});
    for (name, value) in incoming.as_object().into_iter().flatten() {
        let slot = Slot::Header {
            adapter,
            endpoint,
            name,
        };
        if let Some(s) = update(
            service,
            slot,
            value.as_str().unwrap_or_default(),
            previous[name].as_str().unwrap_or_default(),
            500,
            |plain| present_header(name, plain),
        )? {
            result[name] = s.into();
        }
    }
    Ok(result)
}

fn env_text(v: &Value) -> String {
    if let Some(obj) = v.as_object() {
        return obj
            .iter()
            .filter(|(k, _)| !trim_js(k).is_empty())
            .map(|(k, v)| format!("{}={}", trim_js(k), js_string(v)))
            .collect::<Vec<_>>()
            .join("\n");
    }
    js_string(v)
}

/// Visit storage fields on a private copy. A failed transform exposes no
/// partially updated payload. None means no write is necessary.
pub fn transform_settings(
    settings: &Value,
    mut transform: impl FnMut(Slot<'_>, &str) -> Result<Option<String>, ProtectedValueError>,
) -> Result<Option<Value>, ProtectedValueError> {
    let mut result = settings.clone();
    let mut visit = |value: &mut Value, slot: Slot<'_>| -> Result<(), ProtectedValueError> {
        if let Some(s) = value.as_str()
            && !s.is_empty()
            && let Some(next) = transform(slot, s)?
        {
            *value = next.into();
        }
        Ok(())
    };
    for key in ["ttsApiKey", "sttApiKey"] {
        if let Some(value) = result.get_mut(key) {
            visit(value, Slot::Speech(key))?;
        }
    }
    for server in result
        .get_mut("mcpServers")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
    {
        let id = js_string(&server["id"]);
        if let Some(env) = server.get_mut("env") {
            if env.is_object() {
                *env = env_text(env).into();
            }
            visit(env, Slot::Environment(&id))?;
        }
    }
    for adapter in result
        .get_mut("customEndpointAdapters")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
    {
        let id = js_string(&adapter["id"]);
        for endpoint in ENDPOINTS {
            if let Some(headers) = adapter
                .get_mut(endpoint)
                .and_then(|e| e.get_mut("headersTemplate"))
                .and_then(Value::as_object_mut)
            {
                for (name, value) in headers {
                    visit(
                        value,
                        Slot::Header {
                            adapter: &id,
                            endpoint,
                            name,
                        },
                    )?;
                }
            }
        }
    }
    Ok((result != *settings).then_some(result))
}

/// Plan a single host transaction over a synthetic {providers,settings} snapshot.
pub fn migrate_legacy(
    service: &mut impl FieldProtection,
    snapshot: &Value,
) -> Result<Option<Value>, ProtectedValueError> {
    let mut next = snapshot.clone();
    for row in next
        .get_mut("providers")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
    {
        let id = js_string(&row["id"]);
        for (key, slot) in [
            ("api_key_cipher", Slot::ProviderKey(&id)),
            ("proxy_url", Slot::Proxy(&id)),
        ] {
            if let Some(value) = row.get_mut(key)
                && let Some(s) = value.as_str()
            {
                *value = protect(service, slot, s)?.into();
            }
        }
    }
    if let Some(settings) = transform_settings(&next["settings"], |slot, s| {
        protect(service, slot, s).map(Some)
    })? {
        next["settings"] = settings;
    }
    Ok((next != *snapshot).then_some(next))
}

/// Plan the replacement only after the host confirms durable owner-only
/// preservation. Invalid payloads are never logged or returned to the UI.
pub fn settings_replacement(
    raw: Option<&str>,
    defaults: &Value,
    legacy_prompts: &[&str],
    preserve: impl FnOnce(&str) -> bool,
) -> Option<Value> {
    if !defaults.is_object() {
        return None;
    }
    let Some(raw) = raw else {
        return Some(defaults.clone());
    };
    let Some(mut settings) = serde_json::from_str::<Value>(raw)
        .ok()
        .filter(Value::is_object)
    else {
        if !preserve(raw) {
            return None;
        }
        let mut reset = defaults.clone();
        reset["onboardingCompleted"] = true.into();
        return Some(reset);
    };
    let mut changed = false;
    if !settings["onboardingCompleted"].is_boolean() {
        settings["onboardingCompleted"] = true.into();
        changed = true;
    }
    if settings["defaultSystemPrompt"]
        .as_str()
        .is_none_or(|s| legacy_prompts.contains(&s))
        && defaults["defaultSystemPrompt"].is_string()
    {
        settings["defaultSystemPrompt"] = defaults["defaultSystemPrompt"].clone();
        changed = true;
    }
    if !settings["pureChatSystemPrompt"].is_string() {
        let prompt = settings["promptStack"]
            .as_array()
            .into_iter()
            .flatten()
            .find(|block| block["kind"] == "system")
            .and_then(|b| b["content"].as_str())
            .map(trim_js)
            .filter(|s| !s.is_empty())
            .map(Value::from)
            .unwrap_or_else(|| defaults["pureChatSystemPrompt"].clone());
        if prompt.is_string() {
            settings["pureChatSystemPrompt"] = prompt;
            changed = true;
        }
    }
    changed.then_some(settings)
}
