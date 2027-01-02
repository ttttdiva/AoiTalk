//! Pure Vellium 49be0c0 ports from server/services/{llamaCppApi,apiParamPolicy,
//! localInference,promptCache,runtimeTuning}. No network or process access.
use super::prompt::scene_number;
use serde_json::{Value, json};
use url::Url;

fn finite(value: &Value) -> Option<f64> {
    match value {
        Value::Null => Some(0.),
        Value::Bool(b) => Some(u8::from(*b) as f64),
        _ => scene_number(value),
    }
}

fn number(n: f64) -> Value {
    if n.fract() == 0. && n.abs() <= 9_007_199_254_740_991. {
        json!(n as i64)
    } else {
        json!(n)
    }
}

fn bounded(value: &Value, max: usize) -> String {
    let text = match value {
        Value::Null => return String::new(),
        Value::String(s) => s.clone(),
        _ => value.to_string(),
    };
    String::from_utf16_lossy(&text.trim().encode_utf16().take(max).collect::<Vec<_>>())
}

fn strings(value: &Value, max_chars: usize, count: usize) -> Vec<String> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .map(|v| bounded(v, max_chars))
        .filter(|s| !s.is_empty())
        .take(count)
        .collect()
}

pub fn normalize_llama_cpp_server_base_url(raw: &str) -> &str {
    let base = raw.trim().trim_end_matches('/');
    if base
        .as_bytes()
        .last_chunk::<3>()
        .is_some_and(|suffix| suffix.eq_ignore_ascii_case(b"/v1"))
    {
        base[..base.len() - 3].trim_end_matches('/')
    } else {
        base
    }
}

fn router_model(row: &Value) -> Option<Value> {
    let id = bounded(&row["id"], 512);
    if id.is_empty() {
        return None;
    }
    let status = &row["status"];
    let raw = bounded(&status["value"], 32).to_ascii_lowercase();
    let state = match raw.as_str() {
        s @ ("loaded" | "loading" | "sleeping" | "unloaded") => s,
        _ => "unknown",
    };
    let mut model = json!({"id":id,"state":state,"args":strings(&status["args"],512,64),
        "failed":status["failed"]==true});
    let path = bounded(&row["path"], 4096);
    if !path.is_empty() {
        model["path"] = json!(path);
    }
    if let Some(code) = status.get("exit_code").and_then(finite) {
        model["exitCode"] = number(code);
    }
    Some(model)
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.),
        Value::String(s) => !s.is_empty(),
        _ => true,
    }
}

/// Input contains the four already collected responses. The caller supplies
/// the observation timestamp in ISO 8601 for deterministic replay.
pub fn build_llama_cpp_endpoint_status(input: &Value, checked_at: &str) -> Value {
    let health = &input["health"];
    let body = &health["body"];
    let message = [&body["error"]["message"], &body["message"], &body["status"]]
        .into_iter()
        .find(|s| !s.is_null())
        .map(|s| bounded(s, 512).to_ascii_lowercase())
        .unwrap_or_default();
    let props = &input["props"]["body"];
    let defaults = &props["default_generation_settings"];
    let params = &defaults["params"];
    let slots = input["slots"]["body"]
        .as_array()
        .into_iter()
        .flatten()
        .take(256);
    let models: Vec<_> = input["models"]["body"]["data"]
        .as_array()
        .into_iter()
        .flatten()
        .take(128)
        .filter_map(router_model)
        .collect();
    let native_health = (health["status"] == 200 && message == "ok")
        || (health["status"] == 503 && message.contains("loading model"));
    let native_props = [defaults, &props["model_path"], &props["chat_template"]]
        .into_iter()
        .any(truthy);
    let native_models = models
        .iter()
        .any(|m| m["state"] != "unknown" || m["args"].as_array().is_some_and(|a| !a.is_empty()));
    let detected = native_health || native_props || native_models;
    let unauthorized = ["props", "slots", "models"]
        .iter()
        .any(|key| matches!(input[*key]["status"].as_i64(), Some(401 | 403)));
    let state = if health.is_null() && input["props"].is_null() && input["models"].is_null() {
        "unreachable"
    } else if unauthorized && !native_props && !native_models {
        "unauthorized"
    } else if models.iter().any(|m| m["state"] == "loading")
        || health["status"] == 503 && message.contains("loading")
    {
        "loading"
    } else if !models.is_empty()
        && models
            .iter()
            .all(|m| m["state"] == "sleeping" || m["state"] == "unloaded")
    {
        "sleeping"
    } else if detected && health["status"] == 200 {
        "ready"
    } else {
        "not-detected"
    };
    let mut sampler = json!({});
    for (source, target) in [
        ("temperature", "temperature"),
        ("top_p", "topP"),
        ("top_k", "topK"),
        ("min_p", "minP"),
        ("repeat_penalty", "repeatPenalty"),
        ("max_tokens", "maxTokens"),
    ] {
        let source = if source == "max_tokens" && params[source].is_null() {
            "n_predict"
        } else {
            source
        };
        if let Some(n) = params.get(source).and_then(finite) {
            sampler[target] = number(n);
        }
    }
    let mut out = json!({"detected":detected,"state":state,"baseUrl":input["baseUrl"],
        "modalities":strings(&props["modalities"],64,16),"slotCount":slots.clone().count(),
        "busySlots":slots.filter(|s|s["is_processing"]==true).count(),"samplerDefaults":sampler,
        "models":models,"supportsModelControl":native_models,"checkedAt":checked_at});
    let path = bounded(&props["model_path"], 4096);
    if !path.is_empty() {
        out["modelPath"] = json!(path);
    } else if let Some(path) = models
        .iter()
        .find(|m| m["state"] == "loaded")
        .and_then(|m| m.get("path"))
    {
        out["modelPath"] = path.clone();
    }
    let template = bounded(&props["chat_template"], 4096);
    if !template.is_empty() {
        out["chatTemplate"] = json!(template);
    }
    if let Some(n) = defaults.get("n_ctx").and_then(finite) {
        out["contextSize"] = number(n);
    }
    match state {
        "unreachable" => {
            out["error"] = if truthy(&input["requestError"]) {
                json!(bounded(&input["requestError"], 1024))
            } else {
                json!("llama.cpp endpoint is unreachable")
            }
        }
        "unauthorized" => {
            out["error"] = json!("llama.cpp management endpoints require a valid API key")
        }
        _ if !detected => {
            out["error"] = json!(
                "The endpoint is OpenAI-compatible, but native llama.cpp endpoints were not detected"
            )
        }
        _ => {}
    }
    out
}

fn stops(value: &Value, limit: usize) -> Value {
    Value::Array(
        value
            .as_array()
            .into_iter()
            .flatten()
            .filter(|v| truthy(v))
            .map(|v| bounded(v, usize::MAX))
            .filter(|s| !s.is_empty())
            .take(limit)
            .map(Value::String)
            .collect(),
    )
}

pub fn build_llama_cpp_sampling_payload(options: &Value) -> Value {
    let policy = &options["apiParamPolicy"]["llamaCpp"];
    let config = &options["samplerConfig"];
    let mut out = json!({});
    if policy["sendSampler"] == false {
        return out;
    }
    let read = |key: &str, default: f64| config.get(key).and_then(finite).unwrap_or(default);
    let mut set = |flag: &str, wire: &str, value: f64| {
        if policy[flag] != false {
            out[wire] = number(value);
        }
    };
    set("temperature", "temperature", read("temperature", 0.9));
    set(
        "dynatempRange",
        "dynatemp_range",
        read("llamaCppDynatempRange", 0.).max(0.),
    );
    set(
        "dynatempExponent",
        "dynatemp_exponent",
        read("llamaCppDynatempExponent", 1.).max(0.),
    );
    set("topP", "top_p", read("topP", 1.).clamp(0., 1.));
    set("topK", "top_k", read("topK", 40.).floor().max(0.));
    set("minP", "min_p", read("minP", 0.05).clamp(0., 1.));
    set("topNSigma", "top_n_sigma", read("llamaCppTopNSigma", -1.));
    set(
        "xtcProbability",
        "xtc_probability",
        read("llamaCppXtcProbability", 0.).clamp(0., 1.),
    );
    set(
        "xtcThreshold",
        "xtc_threshold",
        read("llamaCppXtcThreshold", 0.1).clamp(0., 1.),
    );
    set("typical", "typical_p", read("typical", 1.).clamp(0., 1.));
    set(
        "repeatPenalty",
        "repeat_penalty",
        read("repetitionPenalty", 1.1).max(0.),
    );
    set(
        "repeatLastN",
        "repeat_last_n",
        read("llamaCppRepeatLastN", 64.).floor(),
    );
    set(
        "presencePenalty",
        "presence_penalty",
        read("presencePenalty", 0.),
    );
    set(
        "frequencyPenalty",
        "frequency_penalty",
        read("frequencyPenalty", 0.),
    );
    set(
        "dryMultiplier",
        "dry_multiplier",
        read("llamaCppDryMultiplier", 0.).max(0.),
    );
    set("dryBase", "dry_base", read("llamaCppDryBase", 1.75).max(0.));
    set(
        "dryAllowedLength",
        "dry_allowed_length",
        read("llamaCppDryAllowedLength", 2.).floor().max(0.),
    );
    set(
        "dryPenaltyLastN",
        "dry_penalty_last_n",
        read("llamaCppDryPenaltyLastN", 64.).floor(),
    );
    set(
        "mirostat",
        "mirostat",
        read("llamaCppMirostat", 0.).floor().clamp(0., 2.),
    );
    set(
        "mirostatTau",
        "mirostat_tau",
        read("llamaCppMirostatTau", 5.).max(0.),
    );
    set(
        "mirostatEta",
        "mirostat_eta",
        read("llamaCppMirostatEta", 0.1).max(0.),
    );
    set("seed", "seed", read("llamaCppSeed", -1.).floor());
    set(
        "minKeep",
        "min_keep",
        read("llamaCppMinKeep", 0.).floor().max(0.),
    );
    set(
        "maxTokens",
        "max_tokens",
        read("maxTokens", 2048.).floor().max(1.),
    );
    if policy["drySequenceBreakers"] != false {
        out["dry_sequence_breakers"] = stops(&config["llamaCppDrySequenceBreakers"], 16);
    }
    if policy["stop"] != false {
        let stop = stops(&config["stop"], 32);
        if stop[0] != Value::Null {
            out["stop"] = stop;
        }
    }
    for (flag, key, wire) in [
        ("ignoreEos", "llamaCppIgnoreEos", "ignore_eos"),
        (
            "reasoningControl",
            "llamaCppReasoningControl",
            "reasoning_control",
        ),
    ] {
        if policy[flag] != false {
            out[wire] = json!(config[key] == true);
        }
    }
    for (flag, key, wire, default) in [
        (
            "reasoningEffort",
            "llamaCppReasoningEffort",
            "reasoning_effort",
            "default",
        ),
        (
            "reasoningFormat",
            "llamaCppReasoningFormat",
            "reasoning_format",
            "auto",
        ),
        (
            "thinkingMode",
            "llamaCppThinkingMode",
            "chat_template_kwargs",
            "auto",
        ),
    ] {
        if policy[flag] != false
            && let Some(s) = config[key]
                .as_str()
                .filter(|s| !s.is_empty() && *s != default)
        {
            out[wire] = if flag == "thinkingMode" {
                json!({"enable_thinking":s=="on"})
            } else {
                json!(s)
            };
        }
    }
    out
}

pub fn build_local_whisper_args(
    model: &str,
    input: &str,
    output_prefix: &str,
    language: Option<&str>,
) -> Vec<String> {
    let language = language.unwrap_or_default().trim().to_ascii_lowercase();
    let mode =
        if (2..=3).contains(&language.len()) && language.bytes().all(|b| b.is_ascii_lowercase()) {
            &language
        } else {
            "auto"
        };
    [
        "--model",
        model,
        "--file",
        input,
        "--language",
        mode,
        "--output-txt",
        "--output-file",
        output_prefix,
        "--no-timestamps",
    ]
    .into_iter()
    .map(str::to_owned)
    .collect()
}

pub fn prompt_cache_payload(base_url: &str, model_id: &str, key: Option<&str>) -> Value {
    let Some(key) = key.filter(|key| !key.is_empty()) else {
        return json!({});
    };
    let Ok(url) = Url::parse(base_url) else {
        return json!({});
    };
    match url.host_str() {
        Some("openrouter.ai") if model_id.to_ascii_lowercase().starts_with("anthropic/") => {
            json!({"session_id":key,"cache_control":{"type":"ephemeral"}})
        }
        Some("openrouter.ai") => json!({"session_id":key}),
        Some("api.openai.com") => json!({"prompt_cache_key":key}),
        _ => json!({}),
    }
}

pub fn generation_usage(value: &Value) -> Option<Value> {
    if !value.is_object() && !value.is_array() {
        return None;
    }
    let details = &value["prompt_tokens_details"];
    let completion = &value["completion_tokens_details"];
    let count = |v: &Value| number(finite(v).unwrap_or_default().max(0.));
    let cached = details
        .get("cached_tokens")
        .filter(|v| !v.is_null())
        .unwrap_or(&value["prompt_cache_hit_tokens"]);
    let mut usage = json!({
        "cachedTokensReported":details.get("cached_tokens").is_some()||value.get("prompt_cache_hit_tokens").is_some(),
        "inputTokens":count(&value["prompt_tokens"]),"cachedTokens":count(cached)
    });
    for (source, key, target) in [
        (value, "completion_tokens", "outputTokens"),
        (completion, "reasoning_tokens", "reasoningTokens"),
        (details, "cache_write_tokens", "cacheWriteTokens"),
    ] {
        if let Some(v) = source.get(key) {
            usage[target] = count(v);
        }
    }
    Some(usage)
}

pub fn normalize_runtime_tuning_settings(raw: &Value) -> Value {
    let mut out = json!({});
    for (key, default, min, max) in [
        ("contextMaxMessages", 0, 0, 1000),
        ("reasoningMaxChars", 12000, 1000, 100000),
        ("endpointDiscoveryTimeoutSeconds", 30, 5, 300),
        ("speechTranscriptionTimeoutSeconds", 180, 15, 1800),
        ("translationTimeoutSeconds", 120, 5, 600),
        ("translationMaxTokens", 2048, 64, 32768),
        ("compressionMaxTokens", 1024, 128, 32768),
        ("compressionFallbackMessages", 8, 1, 100),
        ("autoConversationDelayMs", 500, 0, 10000),
        ("autoConversationDefaultTurns", 5, 1, 50),
    ] {
        out[key] = number(
            raw.get(key)
                .and_then(finite)
                .unwrap_or(default as f64)
                .floor()
                .clamp(min as f64, max as f64),
        );
    }
    for (key, default) in [
        ("translationTemperature", 0.2),
        ("compressionTemperature", 0.3),
    ] {
        out[key] = number(
            raw.get(key)
                .and_then(finite)
                .unwrap_or(default)
                .clamp(0., 2.),
        );
    }
    out
}
