//! Offline OpenAI-compatible subset of Vellium 49be0c0 openAiStream,
//! providerMessages and unifiedGeneration. No credentials, network or routing.
use super::tooling::prepare_provider_messages;
use regex::Regex;
use serde_json::{Map, Value};
use std::sync::LazyLock;

fn standalone(line: &str) -> bool {
    let Some(raw) = line.trim().strip_prefix("data:") else {
        return false;
    };
    let data = raw.trim_start();
    data == "[DONE]" || serde_json::from_str::<Value>(data).is_ok()
}

/// The caller prepends the remainder to the next decoded chunk. Flush on EOF.
pub fn consume_sse_event_blocks(buffer: &str, flush: bool) -> (Vec<String>, String) {
    let normalized = buffer.replace("\r\n", "\n");
    let mut lines = normalized.split('\n');
    let pending = if flush { None } else { lines.next_back() };
    let mut events = Vec::new();
    let mut current = Vec::new();
    for line in lines {
        if line.is_empty() {
            if !current.is_empty() {
                events.push(current.join("\n"));
                current.clear();
            }
        } else if current.is_empty() && standalone(line) {
            events.push(line.to_owned());
        } else {
            current.push(line);
        }
    }
    if let Some(tail) = pending {
        current.push(tail);
    } else if !current.is_empty() {
        events.push(current.join("\n"));
        current.clear();
    }
    (events, current.join("\n"))
}

pub fn sse_event_type(block: &str) -> String {
    block
        .lines()
        .find_map(|l| l.trim().strip_prefix("event:"))
        .unwrap_or("message")
        .trim()
        .to_lowercase()
}

pub fn sse_event_data(block: &str) -> String {
    block
        .lines()
        .filter_map(|l| l.trim().strip_prefix("data:"))
        .map(str::trim_start)
        .collect::<Vec<_>>()
        .join("\n")
        .trim()
        .to_owned()
}

pub fn stream_error_message(parsed: &Value) -> &str {
    let e = &parsed["error"];
    [
        e,
        &e["message"],
        &e["detail"],
        &e["error"],
        &e["description"],
        &parsed["message"],
    ]
    .into_iter()
    .filter_map(Value::as_str)
    .map(str::trim)
    .find(|s| !s.is_empty())
    .unwrap_or_default()
}

fn flatten_part(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Array(a) => a.iter().map(flatten_part).collect(),
        Value::Object(_) => {
            if let Some(s) = [
                "text",
                "content",
                "value",
                "delta",
                "output_text",
                "output_text_delta",
            ]
            .iter()
            .filter_map(|k| v[*k].as_str())
            .find(|s| !s.is_empty())
            {
                return s.to_owned();
            }
            ["message", "part", "item"]
                .iter()
                .map(|k| flatten_part(&v[*k]))
                .find(|s| !s.is_empty())
                .unwrap_or_default()
        }
        _ => String::new(),
    }
}

pub fn stream_text_delta(parsed: &Value) -> String {
    let choice = &parsed["choices"][0];
    let delta = &choice["delta"];
    [
        &delta["content"],
        &delta["text"],
        &delta["output_text"],
        &delta["output_text_delta"],
        &delta["message"],
        &choice["message"]["content"],
        &choice["message"],
        &choice["text"],
        &parsed["delta"],
        &parsed["output_text"],
    ]
    .into_iter()
    .map(flatten_part)
    .find(|s| !s.is_empty())
    .unwrap_or_default()
}

/// Protocol compatibility only. This is not an authorization or routing decision.
pub fn is_official_openai_chat_endpoint(base: &str) -> bool {
    let Some((scheme, rest)) = base.trim().split_once("://") else {
        return false;
    };
    if !scheme.eq_ignore_ascii_case("https") && !scheme.eq_ignore_ascii_case("http") {
        return false;
    }
    let authority = rest.split(['/', '?', '#', '\\']).next().unwrap_or_default();
    let host = authority.rsplit('@').next().unwrap_or_default();
    let hostname = match host.split_once(':') {
        Some((h, p)) if p.is_empty() || p.parse::<u16>().is_ok() => h,
        Some(_) => return false,
        None => host,
    };
    hostname.eq_ignore_ascii_case("api.openai.com")
}

pub fn prepare_compatible_messages(base: &str, mut messages: Vec<Value>) -> Vec<Value> {
    prepare_provider_messages(&mut messages, is_official_openai_chat_endpoint(base));
    messages
}

pub struct Response {
    pub status: u16,
    pub body: String,
}

fn schema_rejected(response: &Response) -> bool {
    static PATTERN: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"(?i)response[_ -]?format|json[_ -]?schema|structured[ _-]?(?:output|response)|(?:schema|grammar).*(?:unsupported|invalid|reject|compil|not support)|(?:unsupported|invalid|reject|not support).*(?:schema|grammar)"
    ).unwrap_or_else(|_|unreachable!())
    });
    matches!(response.status, 400 | 422 | 500 | 501) && PATTERN.is_match(&response.body)
}

fn visible_content(value: &Value) -> String {
    let raw = match value {
        Value::Array(parts) => parts
            .iter()
            .filter(|p| p["type"] == "text")
            .filter_map(|p| p["text"].as_str())
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("\n")
            .trim()
            .to_owned(),
        Value::String(s) => s.clone(),
        _ => String::new(),
    };
    let mut remaining = raw.as_str();
    let mut visible = String::new();
    while let Some((before, note)) = remaining.split_once("<think>") {
        visible.push_str(before);
        let Some((_, after)) = note.split_once("</think>") else {
            return visible;
        };
        remaining = after;
    }
    visible.push_str(remaining);
    visible
}

/// The host supplies the already normalized model, messages, sampling and cache
/// fields. The schema is the only field this layer may change on a retry.
/// Successful model text is returned without attempting to validate it as JSON.
pub fn generate_openai_text(
    mut payload: Map<String, Value>,
    response_format: Option<Value>,
    allow_unstructured_fallback: bool,
    mut send: impl FnMut(&[u8]) -> Result<Response, String>,
) -> Result<String, String> {
    if payload.contains_key("response_format") {
        return Err("Supply response_format separately".into());
    }
    if let Some(format) = response_format {
        payload.insert("response_format".into(), format);
    }
    let request = |body: &Map<String, Value>| serde_json::to_vec(body).map_err(|e| e.to_string());
    let mut response = send(&request(&payload)?)?;
    if allow_unstructured_fallback
        && payload.contains_key("response_format")
        && schema_rejected(&response)
    {
        payload.remove("response_format");
        response = send(&request(&payload)?)?;
    }
    if !(200..300).contains(&response.status) {
        return Err(if response.body.is_empty() {
            format!("OpenAI-compatible request failed ({})", response.status)
        } else {
            response.body
        });
    }
    let parsed: Value = serde_json::from_str(&response.body).unwrap_or_default();
    Ok(visible_content(&parsed["choices"][0]["message"]["content"]))
}
