//! Vellium 49be0c0: shared/characterEngineSettings.ts and the pure profile
//! normalization in server/modules/characterEngine/config.ts.
use super::emotions::AXES;
use super::personality::{DEFAULT_TRAITS, normalize_traits};
use serde_json::{Value, json};

/// config.ts modeCadence, after the session override has been resolved.
#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ModeCadence {
    pub analysis_every_turns: u64,
    pub reflection_every_messages: u64,
    pub pre_analysis: bool,
    pub full_schema: bool,
    pub llm_consolidation: bool,
}

pub fn mode_cadence(engine: &Value) -> ModeCadence {
    let mode = &engine["mode"];
    let (turns, messages) = match mode.as_str() {
        Some("lightweight") => (4, 0),
        Some("advanced") => (1, 20),
        _ => (2, 40),
    };
    let interval = |key: &str, default| engine[key].as_u64().filter(|n| *n > 0).unwrap_or(default);
    ModeCadence {
        analysis_every_turns: interval("analysisEveryTurns", turns),
        reflection_every_messages: interval("reflectionEveryMessages", messages),
        pre_analysis: mode == "advanced",
        full_schema: mode != "lightweight",
        llm_consolidation: mode != "lightweight",
    }
}

pub(super) const SUBSYSTEMS: [&str; 8] = [
    "personality",
    "memory",
    "emotions",
    "relationships",
    "beliefs",
    "goals",
    "reflection",
    "development",
];

fn subsystems(raw: &Value, include_defaults: bool) -> Value {
    let mut flags = json!({});
    for key in SUBSYSTEMS {
        if let Some(flag) = raw[key].as_bool() {
            flags[key] = flag.into();
        } else if include_defaults {
            flags[key] = (key != "development").into();
        }
    }
    flags
}

pub(super) fn trim_js(text: &str) -> &str {
    text.trim_matches(|c: char| c == '\u{feff}' || (c.is_whitespace() && c != '\u{85}'))
}

pub(super) fn js_string(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        Value::Array(items) => items.iter().map(js_string).collect::<Vec<_>>().join(","),
        Value::Object(_) => "[object Object]".into(),
        Value::Number(n) => {
            let x = n.as_f64().unwrap_or_default();
            if x == 0.0 {
                "0".into()
            } else if x.abs() >= 1e21 {
                format!("{x:e}").replace('e', "e+")
            } else if x.abs() < 1e-6 {
                format!("{x:e}")
            } else {
                x.to_string()
            }
        }
        Value::Bool(flag) => flag.to_string(),
    }
}

// Number(raw) also accepts whitespace, booleans and singleton arrays.
// Callers handle null and empty strings differently for each field family.
pub(super) fn finite_number(raw: &Value) -> Option<f64> {
    let value = match raw {
        Value::Null => 0.0,
        Value::Bool(flag) => u8::from(*flag) as f64,
        Value::Number(n) => n.as_f64()?,
        Value::Object(_) => return None,
        Value::String(_) | Value::Array(_) => {
            let text = js_string(raw);
            let s = trim_js(&text);
            if s.is_empty() {
                return Some(0.0);
            }
            let radix = match s.as_bytes() {
                [b'0', b'b' | b'B', ..] => Some(2),
                [b'0', b'o' | b'O', ..] => Some(8),
                [b'0', b'x' | b'X', ..] => Some(16),
                _ => None,
            };
            if let Some(radix) = radix {
                if s.len() == 2 {
                    return None;
                }
                s[2..].chars().try_fold(0.0, |acc, c| {
                    Some(acc * f64::from(radix) + f64::from(c.to_digit(radix)?))
                })?
            } else {
                s.parse().ok()?
            }
        }
    };
    value.is_finite().then_some(value)
}

fn setting_number(raw: &Value, default: f64, min: f64, max: f64) -> f64 {
    if raw.is_null() || raw == "" {
        return default;
    }
    finite_number(raw).map_or(default, |value| value.clamp(min, max))
}

/// Apply a partial settings object to Vellium's defaults.
pub fn normalize_settings(raw: &Value) -> Value {
    let mut out = json!({});
    for key in [
        "enabled",
        "enableForNewChats",
        "runInLightRp",
        "consolidationEnabled",
        "realTimeDecay",
    ] {
        out[key] = raw[key]
            .as_bool()
            .unwrap_or(key == "consolidationEnabled")
            .into();
    }
    out["mode"] = raw["mode"]
        .as_str()
        .filter(|v| matches!(*v, "lightweight" | "balanced" | "advanced"))
        .unwrap_or("balanced")
        .into();
    // All integral fields have a nonnegative lower bound, so round() and
    // Math.round() agree at the half-way boundary.
    for (key, default, min, max) in [
        ("analysisEveryTurns", 0, 0, 20),
        ("reflectionEveryMessages", 0, 0, 500),
        ("memoryCapacity", 400, 40, 20000),
        ("recencyHalfLifeMessages", 120, 10, 100000),
        ("contextTokenBudget", 700, 120, 4000),
        ("retrievalTopK", 6, 1, 20),
        ("consolidationMinAgeMessages", 24, 0, 100000),
        ("preAnalysisTimeoutMs", 8000, 1000, 60000),
        ("analysisMaxTokens", 1400, 256, 8000),
    ] {
        out[key] = (setting_number(&raw[key], default.into(), min.into(), max.into()).round()
            as u32)
            .into();
    }
    for (key, default, min, max) in [
        ("minMemoryImportance", 0.3, 0.0, 0.95),
        ("forgettingRate", 0.5, 0.0, 1.0),
        ("emotionSensitivity", 1.0, 0.25, 2.0),
        ("developmentRate", 1.0, 0.0, 2.0),
        ("maxTraitDrift", 0.25, 0.0, 0.5),
        ("messagesPerStoryHour", 4.0, 0.0, 60.0),
        ("analysisTemperature", 0.2, 0.0, 1.5),
    ] {
        out[key] = setting_number(&raw[key], default, min, max).into();
    }
    for (key, default) in [
        ("semantic", 0.4),
        ("lexical", 0.1),
        ("importance", 0.2),
        ("recency", 0.1),
        ("emotional", 0.1),
        ("entity", 0.1),
        ("scene", 0.05),
        ("unresolved", 0.1),
    ] {
        out["weights"][key] = setting_number(&raw["weights"][key], default, 0.0, 2.0).into();
    }
    out["subsystems"] = subsystems(&raw["subsystems"], true);
    out
}

fn string_list(raw: &Value, max: usize, max_length: usize) -> Vec<String> {
    let mut out = Vec::new();
    for item in raw.as_array().into_iter().flatten() {
        let text = js_string(item);
        // JS slices UTF-16 code units. Rust replaces a split surrogate with U+FFFD.
        let units: Vec<_> = trim_js(&text).encode_utf16().take(max_length).collect();
        let value = String::from_utf16_lossy(&units);
        if !value.is_empty() && !out.contains(&value) {
            out.push(value);
        }
        if out.len() >= max {
            break;
        }
    }
    out
}

fn emotion_map(raw: &Value, lo: f64, hi: f64) -> Value {
    let mut out = json!({});
    for (key, _, _) in AXES {
        if let Some(value) = raw.get(key).and_then(finite_number) {
            out[key] = value.clamp(lo, hi).into();
        }
    }
    out
}

fn fraction(raw: &Value, default: f64) -> f64 {
    if raw.is_null() {
        return default;
    }
    finite_number(raw).map_or(default, |x| x.clamp(0.0, 1.0))
}

pub fn normalize_profile(character_id: &str, raw: &Value, updated_at: Option<&str>) -> Value {
    let traits = json!(normalize_traits(&raw["traits"], DEFAULT_TRAITS));
    let mut locked = string_list(&raw["lockedTraits"], 40, 120);
    locked.retain(|key| traits.get(key.as_str()).is_some());
    json!({
        "characterId":character_id,
        "enabled":raw["enabled"]!=false,
        "subsystems":subsystems(&raw["subsystems"],false),
        "traits":traits,
        "lockedTraits":locked,
        "values":string_list(&raw["values"],12,160),
        "baseline":emotion_map(&raw["baseline"],-1.0,1.0),
        "sensitivity":emotion_map(&raw["sensitivity"],0.2,2.5),
        "inertia":fraction(&raw["inertia"],0.35),
        "forgiveness":fraction(&raw["forgiveness"],0.5),
        "thinSkin":fraction(&raw["thinSkin"],0.5),
        "updatedAt":updated_at
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_normalize_each_field_independently() {
        let normalized = normalize_settings(&json!({
            "enabled":"true","mode":"ADVANCED","analysisEveryTurns":" 3.5 ",
            "memoryCapacity":-1,"analysisMaxTokens":"9000","reflectionEveryMessages":"0x20",
            "retrievalTopK":"","analysisTemperature":null,"maxTraitDrift":1,
            "weights":{"semantic":"1.7","importance":"bad","recency":3,"other":1},
            "subsystems":{"memory":"false","beliefs":false,"extra":true}
        }));
        assert_eq!(normalized["enabled"], false);
        assert_eq!(normalized["mode"], "balanced");
        assert_eq!(normalized["analysisEveryTurns"], 4);
        assert_eq!(normalized["memoryCapacity"], 40);
        assert_eq!(normalized["analysisMaxTokens"], 8000);
        assert_eq!(normalized["reflectionEveryMessages"], 32);
        assert_eq!(normalized["retrievalTopK"], 6);
        assert_eq!(normalized["analysisTemperature"], 0.2);
        assert_eq!(normalized["maxTraitDrift"], 0.5);
        assert_eq!(normalized["weights"]["semantic"], 1.7);
        assert_eq!(normalized["weights"]["importance"], 0.2);
        assert_eq!(normalized["weights"]["recency"], 2.0);
        assert!(normalized["weights"].get("other").is_none());
        assert_eq!(normalized["subsystems"]["memory"], true);
        assert_eq!(normalized["subsystems"]["beliefs"], false);
        assert_eq!(normalized["subsystems"]["development"], false);
        assert!(normalized["subsystems"].get("extra").is_none());
        assert_eq!(normalize_settings(&normalized), normalized);
    }

    #[test]
    fn profile_keeps_only_explicit_overrides_and_uses_caller_identity() {
        let profile = normalize_profile(
            "a",
            &json!({
                "characterId":"b","updatedAt":"old","enabled":0,
                "subsystems":{"emotions":false,"memory":"true","other":true},
                "lockedTraits":[" openness ","other","openness","neuroticism"],
                "values":[" 好奇心 ","好奇心",null,"",3,true],
                "baseline":{"sadness":-2,"anger":null,"other":1,"stress":"bad"},
                "sensitivity":{"fear":"","anger":"9"},
                "inertia":"","forgiveness":null,"thinSkin":true
            }),
            Some("now"),
        );
        assert_eq!(profile["characterId"], "a");
        assert_eq!(profile["updatedAt"], "now");
        assert_eq!(profile["enabled"], true);
        assert_eq!(profile["subsystems"], json!({"emotions":false}));
        assert_eq!(profile["lockedTraits"], json!(["openness", "neuroticism"]));
        assert_eq!(profile["values"], json!(["好奇心", "3", "true"]));
        assert_eq!(profile["baseline"], json!({"sadness":-1.0,"anger":0.0}));
        assert_eq!(profile["sensitivity"], json!({"fear":0.2,"anger":2.5}));
        assert_eq!(profile["inertia"], 0.0);
        assert_eq!(profile["forgiveness"], 0.5);
        assert_eq!(profile["thinSkin"], 1.0);
    }

    #[test]
    fn profile_truncates_before_deduplication_and_filters_after_limit() {
        let mut locked: Vec<_> = (0..40).map(|i| i.to_string()).collect();
        locked.push("openness".into());
        let prefix = "🌱".repeat(80);
        let values: Vec<_> = (0..15).map(|i| format!("{prefix}{i}")).collect();
        let profile = normalize_profile("c", &json!({"lockedTraits":locked,"values":values}), None);
        assert_eq!(profile["lockedTraits"], json!([]));
        assert_eq!(profile["values"], json!([prefix]));
        assert!(profile["updatedAt"].is_null());
    }
}
