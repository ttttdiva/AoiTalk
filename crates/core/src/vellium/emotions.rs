//! Vellium 49be0c0, server/modules/characterEngine/emotions.ts.
//! Inputs use the validated characterEngine wire shapes. Frozen paths in
//! event contexts are JSON arrays corresponding to the TypeScript Set.
use serde_json::{Value, json};
use std::f64::consts::LN_2;

pub const MAX_EVENT_DELTA: f64 = 0.4;
pub const MAX_EVENT_TOTAL: f64 = 0.9;
const TENSION_HALF_LIFE: f64 = 60.0;
const MOOD_HALF_LIFE: f64 = 60.0;

// Key, resting value, half-life in story messages. Order controls both
// floating-point accumulation and the tie break for salient emotions.
pub(super) const AXES: [(&str, f64, f64); 18] = [
    ("valence", 0.1, 30.0),
    ("arousal", 0.35, 8.0),
    ("dominance", 0.0, 25.0),
    ("energy", 0.6, 40.0),
    ("stress", 0.2, 30.0),
    ("happiness", 0.3, 20.0),
    ("sadness", 0.05, 40.0),
    ("anger", 0.03, 12.0),
    ("fear", 0.03, 10.0),
    ("anxiety", 0.1, 24.0),
    ("affection", 0.2, 80.0),
    ("jealousy", 0.02, 30.0),
    ("embarrassment", 0.02, 6.0),
    ("excitement", 0.15, 10.0),
    ("frustration", 0.05, 16.0),
    ("loneliness", 0.1, 60.0),
    ("curiosity", 0.35, 14.0),
    ("boredom", 0.1, 12.0),
];

fn negative(key: &str) -> bool {
    matches!(
        key,
        "sadness"
            | "anger"
            | "fear"
            | "anxiety"
            | "jealousy"
            | "embarrassment"
            | "frustration"
            | "loneliness"
            | "boredom"
    )
}

fn cross(key: &str) -> &'static [(&'static str, f64)] {
    match key {
        "happiness" => &[
            ("valence", 0.5),
            ("arousal", 0.1),
            ("dominance", 0.1),
            ("stress", -0.2),
            ("energy", 0.1),
        ],
        "sadness" => &[
            ("valence", -0.5),
            ("arousal", -0.1),
            ("dominance", -0.1),
            ("energy", -0.2),
        ],
        "anger" => &[
            ("valence", -0.3),
            ("arousal", 0.4),
            ("dominance", 0.3),
            ("stress", 0.2),
        ],
        "fear" => &[
            ("valence", -0.4),
            ("arousal", 0.4),
            ("dominance", -0.4),
            ("stress", 0.3),
        ],
        "anxiety" => &[
            ("valence", -0.3),
            ("arousal", 0.3),
            ("dominance", -0.2),
            ("stress", 0.4),
        ],
        "affection" => &[("valence", 0.3), ("stress", -0.1)],
        "jealousy" => &[("valence", -0.3), ("arousal", 0.2)],
        "embarrassment" => &[
            ("valence", -0.2),
            ("arousal", 0.2),
            ("dominance", -0.3),
            ("stress", 0.1),
        ],
        "excitement" => &[("valence", 0.3), ("arousal", 0.5), ("energy", 0.2)],
        "frustration" => &[("valence", -0.3), ("arousal", 0.2), ("stress", 0.3)],
        "loneliness" => &[("valence", -0.4)],
        "curiosity" => &[("valence", 0.1), ("arousal", 0.1)],
        "boredom" => &[("valence", -0.1), ("arousal", -0.3), ("energy", -0.2)],
        _ => &[],
    }
}

fn number(object: &Value, key: &str) -> f64 {
    object[key].as_f64().unwrap_or(0.0)
}

pub fn emotion_range(key: &str) -> (f64, f64) {
    if matches!(key, "valence" | "dominance") {
        (-1.0, 1.0)
    } else {
        (0.0, 1.0)
    }
}

pub fn clamp_emotion(key: &str, value: f64) -> f64 {
    let (lo, hi) = emotion_range(key);
    if value.is_finite() {
        value.clamp(lo, hi)
    } else {
        0.0
    }
}

pub fn derive_baseline(traits: &Value, overrides: &Value) -> Value {
    let n = number(traits, "neuroticism") - 0.5;
    let e = number(traits, "extraversion") - 0.5;
    let a = number(traits, "agreeableness") - 0.5;
    let o = number(traits, "openness") - 0.5;
    let mut base = json!({});
    for (key, rest, _) in AXES {
        let shift = match key {
            "anxiety" => n * 0.24,
            "stress" => n * 0.2,
            "sadness" => n * 0.06,
            "valence" => e * 0.14 - n * 0.16,
            "happiness" => e * 0.16,
            "excitement" => e * 0.14,
            "energy" => e * 0.16,
            "loneliness" => -e * 0.08,
            "affection" => a * 0.16,
            "anger" => -a * 0.03,
            "curiosity" => o * 0.3,
            "boredom" => -o * 0.08,
            _ => 0.0,
        };
        base[key] = clamp_emotion(key, overrides[key].as_f64().unwrap_or(rest + shift)).into();
    }
    base
}

pub fn derive_sensitivity(traits: &Value, overrides: &Value) -> Value {
    let mut out = json!({});
    for (key, _, _) in AXES {
        let mut value = if negative(key) {
            0.7 + number(traits, "neuroticism") * 0.6
        } else {
            1.0
        };
        value *= match key {
            "anger" | "frustration" => 1.3 - number(traits, "agreeableness") * 0.6,
            "happiness" | "excitement" => 0.8 + number(traits, "extraversion") * 0.4,
            "loneliness" => 0.7 + number(traits, "extraversion") * 0.6,
            "curiosity" => 0.7 + number(traits, "openness") * 0.6,
            "affection" => 0.8 + number(traits, "agreeableness") * 0.4,
            _ => 1.0,
        };
        if let Some(multiplier) = overrides[key].as_f64() {
            value *= multiplier.clamp(0.2, 2.5);
        }
        out[key] = value.clamp(0.15, 3.0).into();
    }
    out
}

pub fn initial_emotion_state(baseline: &Value) -> Value {
    json!({"values": baseline,"baseline": baseline,"tension":0.0,"mood":baseline["valence"]})
}

pub fn decay_emotions(state: &Value, dt: f64, frozen: &[String]) -> Value {
    let mut next = state.clone();
    if !dt.is_finite() || dt <= 0.0 {
        return next;
    }
    // Match the reference exponential independently of the platform C runtime.
    let decay = |half_life: f64| libm::exp(-LN_2 * dt / half_life);
    let tension = number(state, "tension") * decay(TENSION_HALF_LIFE);
    let values = &mut next["values"];
    for (key, _, half_life) in AXES {
        if frozen
            .iter()
            .any(|path| path.strip_prefix("emotion.") == Some(key))
        {
            continue;
        }
        let mut target = number(&state["baseline"], key);
        if key == "stress" {
            target += tension * 0.25;
        }
        if key == "anxiety" {
            target += tension * 0.15;
        }
        target = clamp_emotion(key, target);
        values[key] = clamp_emotion(
            key,
            target + (number(values, key) - target) * decay(half_life),
        )
        .into();
    }
    let mood = number(state, "mood");
    let valence = number(values, "valence");
    next["mood"] = (mood + (valence - mood) * (1.0 - decay(MOOD_HALF_LIFE))).into();
    next["tension"] = tension.into();
    next
}

fn relationship_modifier(key: &str, delta: f64, relationship: &Value) -> f64 {
    if relationship.is_null() {
        return 1.0;
    }
    let r = |name: &str| number(relationship, name);
    if delta < 0.0 {
        return if key == "affection" {
            (1.0 - r("trust") * 0.4 - r("loyalty") * 0.2).max(0.3)
        } else {
            1.0
        };
    }
    match key {
        "anger" => (1.0 + r("resentment") * 0.6 + r("rivalry") * 0.3
            - r("affection") * 0.3
            - r("trust") * 0.2)
            .max(0.3),
        "sadness" => 1.0 + r("attachment") * 0.6 + r("affection") * 0.2,
        "fear" => 1.0 + r("fear") * 0.6 + r("suspicion") * 0.2,
        "anxiety" => 1.0 + r("suspicion") * 0.3 + r("attachment") * 0.2,
        "jealousy" => 1.0 + r("attachment") * 0.5 + r("attraction") * 0.4,
        "affection" => {
            (0.5 + r("trust") * 0.4 + r("affection") * 0.4 - r("resentment") * 0.4).max(0.25)
        }
        "happiness" => 1.0 + r("affection") * 0.3,
        "embarrassment" => 1.0 + r("attraction") * 0.4 + r("respect") * 0.2,
        _ => 1.0,
    }
}

pub fn apply_emotion_event(state: &Value, event: &Value, ctx: &Value) -> Value {
    let frozen = |key: &str| {
        ctx["frozen"].as_array().is_some_and(|paths| {
            paths
                .iter()
                .any(|path| path.as_str().and_then(|s| s.strip_prefix("emotion.")) == Some(key))
        })
    };
    let intensity = number(event, "intensity").clamp(0.0, 1.0);
    let light_hearted = event["tags"].as_array().is_some_and(|tags| {
        tags.iter().filter_map(Value::as_str).any(|tag| {
            matches!(
                tag.to_lowercase().as_str(),
                "teasing" | "joke" | "insult" | "criticism"
            )
        })
    });
    let deltas = &event["deltas"];
    let mut proposed = Vec::new();
    let mut tension = number(state, "tension");
    for (key, _, _) in AXES {
        let raw = number(deltas, key);
        if raw == 0.0 || frozen(key) {
            continue;
        }
        let d = raw.clamp(-1.0, 1.0);
        let mut eff = d * intensity;
        eff *= ctx["sensitivity"][key].as_f64().unwrap_or(1.0) * number(ctx, "globalSensitivity");
        eff *= relationship_modifier(key, d, &ctx["relationship"]);
        if d > 0.0 && negative(key) {
            eff *= 1.0 + tension * 0.5;
        }
        if light_hearted
            && d > 0.0
            && matches!(key, "anger" | "sadness" | "embarrassment" | "frustration")
        {
            eff *= 0.4 + number(ctx, "thinSkin").clamp(0.0, 1.0) * 1.2;
        }
        proposed.push((key, eff.clamp(-MAX_EVENT_DELTA, MAX_EVENT_DELTA)));
    }
    let total: f64 = proposed.iter().map(|(_, v)| v.abs()).sum();
    let scale = if total > MAX_EVENT_TOTAL {
        MAX_EVENT_TOTAL / total
    } else {
        1.0
    } * (1.0 - number(ctx, "inertia").clamp(0.0, 1.0) * 0.6);
    let mut next = state.clone();
    let values = &mut next["values"];
    let mut applied = json!({});
    for (key, raw_eff) in proposed {
        let eff = raw_eff * scale;
        let (lo, hi) = emotion_range(key);
        let before = number(values, key);
        let room = if eff > 0.0 {
            (hi - before) / (hi - lo)
        } else {
            (before - lo) / (hi - lo)
        };
        let after = clamp_emotion(key, before + eff * (0.35 + 0.65 * room));
        values[key] = after.into();
        let change = after - before;
        applied[key] = change.into();
        for &(dimension, weight) in cross(key) {
            // An explicit zero delta also suppresses spillover.
            if frozen(dimension) || deltas.get(dimension).is_some() {
                continue;
            }
            values[dimension] =
                clamp_emotion(dimension, number(values, dimension) + change * weight).into();
        }
        if change > 0.0 {
            match key {
                "anger" | "fear" | "anxiety" | "frustration" => tension += change * 0.5,
                "happiness" | "affection" => tension -= change * 0.3,
                _ => {}
            }
        }
    }
    next["tension"] = tension.clamp(0.0, 1.0).into();
    let mut result = json!({});
    result["state"] = next;
    result["applied"] = applied;
    result
}

pub fn set_emotion_values(state: &Value, values: &Value) -> Value {
    let mut next = state.clone();
    for (key, _, _) in AXES {
        if let Some(value) = values[key].as_f64() {
            next["values"][key] = clamp_emotion(key, value).into();
        }
    }
    next
}

pub fn color_with_memories(state: &Value, impacts: &Value) -> Value {
    let mut next = state.clone();
    let mut weight_sum = 0.0;
    let mut weighted = 0.0;
    for item in impacts.as_array().into_iter().flatten() {
        if let (Some(impact), Some(weight)) = (item["impact"].as_f64(), item["weight"].as_f64())
            && weight > 0.0
        {
            weight_sum += weight;
            weighted += impact.clamp(-1.0, 1.0) * weight;
        }
    }
    if weight_sum == 0.0 {
        return next;
    }
    let shift = weighted / weight_sum;
    let values = &mut next["values"];
    values["valence"] = clamp_emotion("valence", number(values, "valence") + shift * 0.12).into();
    let (key, delta) = if shift < 0.0 {
        ("sadness", -shift * 0.06)
    } else {
        ("happiness", shift * 0.05)
    };
    values[key] = clamp_emotion(key, number(values, key) + delta).into();
    next
}

struct Salient {
    key: &'static str,
    value: f64,
    elevation: f64,
}

fn ranked(state: &Value, limit: usize) -> Vec<Salient> {
    let mut items = Vec::new();
    for &(key, _, _) in &AXES[5..] {
        let value = number(&state["values"], key);
        let elevation = value - number(&state["baseline"], key);
        if value >= 0.3 && (elevation >= 0.1 || value >= 0.55) {
            items.push(Salient {
                key,
                value,
                elevation,
            });
        }
    }
    items.sort_by(|a, b| (b.value + b.elevation).total_cmp(&(a.value + a.elevation)));
    items.truncate(limit);
    items
}

pub fn salient_emotions(state: &Value, limit: usize) -> Value {
    Value::Array(
        ranked(state, limit)
            .into_iter()
            .map(|item| json!({"key":item.key,"value":item.value,"elevation":item.elevation}))
            .collect(),
    )
}

fn phrase(item: &Salient) -> String {
    let strength = if item.value >= 0.75 {
        "intense"
    } else if item.value >= 0.55 {
        "strong"
    } else if item.value >= 0.35 {
        "noticeable"
    } else {
        "faint"
    };
    let word = match item.key {
        "anxiety" => "unease",
        "affection" => "warmth",
        key => key,
    };
    format!("{strength} {word}")
}

pub fn describe_emotion_state(state: &Value) -> String {
    let salient = ranked(state, 4);
    let v = &state["values"];
    let valence = number(v, "valence");
    let mood = number(state, "mood");
    let mut description = if salient.is_empty() {
        if valence > 0.25 {
            "settled and in good spirits"
        } else if valence < -0.2 {
            "quietly low"
        } else {
            "fairly even-keeled"
        }
        .to_owned()
    } else {
        let phrases = salient.iter().map(phrase).collect::<Vec<_>>().join(", ");
        if salient.iter().any(|item| negative(item.key))
            && salient.iter().any(|item| !negative(item.key))
        {
            format!("mixed feelings: {phrases} at the same time")
        } else {
            phrases
        }
    };
    if number(v, "energy") < 0.3 {
        description.push_str("; tired");
    } else if number(v, "energy") > 0.8 {
        description.push_str("; full of energy");
    }
    if number(v, "stress") > 0.6 {
        description.push_str("; under strain");
    }
    if number(state, "tension") > 0.45 {
        description.push_str("; carrying unresolved tension");
    }
    if mood < -0.25 && valence > mood + 0.2 {
        description.push_str("; though the underlying mood lately has been low");
    } else if mood > 0.35 && valence < mood - 0.25 {
        description.push_str("; against a generally good mood lately");
    }
    description
}

#[cfg(test)]
mod tests {
    use super::*;

    fn close(actual: &Value, expected: f64) {
        assert!(
            (actual.as_f64().unwrap_or(f64::NAN) - expected).abs() < 1e-12,
            "{actual} != {expected}"
        );
    }

    fn neutral() -> Value {
        let traits =
            json!({"neuroticism":0.5,"extraversion":0.5,"agreeableness":0.5,"openness":0.5});
        initial_emotion_state(&derive_baseline(&traits, &json!({})))
    }

    #[test]
    fn joke_caps_then_scales_and_decays_in_story_messages() {
        let traits =
            json!({"neuroticism":0.9,"extraversion":0.2,"agreeableness":0.1,"openness":0.8});
        let state = initial_emotion_state(&derive_baseline(&traits, &json!({})));
        let event = json!({"deltas":{"anger":0.8,"sadness":0.4,"happiness":0.6,"affection":-0.2,"energy":0},"intensity":0.8,"tags":["Joke"]});
        let ctx = json!({"sensitivity":derive_sensitivity(&traits,&json!({})),"globalSensitivity":1,"inertia":0.25,"thinSkin":0.9,"frozen":["emotion.dominance"]});
        let result = apply_emotion_event(&state, &event, &ctx);
        close(&result["applied"]["anger"], 0.2230562050359712);
        close(&result["applied"]["happiness"], 0.1917544964028777);
        close(&result["state"]["tension"], 0.054001753597122296);
        close(&result["state"]["values"]["energy"], 0.552);
        close(&result["state"]["values"]["dominance"], 0.0);
        let later = decay_emotions(&result["state"], 12.0, &["emotion.dominance".into()]);
        close(&later["values"]["anger"], 0.1535281025179856);
        assert_eq!(decay_emotions(&later, f64::NAN, &[]), later);
    }

    #[test]
    fn trust_slows_affection_loss_and_frozen_keys_do_not_count() {
        let state = neutral();
        let ctx = json!({"globalSensitivity":1,"sensitivity":{},"inertia":0,"thinSkin":0.5,"relationship":{"trust":1,"loyalty":1},"frozen":["emotion.anger"]});
        let event = json!({"deltas":{"affection":-0.2,"anger":1},"intensity":1});
        let result = apply_emotion_event(&state, &event, &ctx);
        close(&result["applied"]["affection"], -0.0384);
        assert!(result["applied"].get("anger").is_none());
        close(&result["state"]["values"]["valence"], 0.08848);
    }

    #[test]
    fn decay_uses_decayed_tension_and_frozen_valence_for_mood() {
        let mut state = set_emotion_values(&neutral(), &json!({"valence":-2,"stress":0.8}));
        state["tension"] = json!(0.8);
        let next = decay_emotions(&state, 60.0, &["emotion.valence".into()]);
        close(&next["tension"], 0.4);
        close(&next["mood"], -0.45);
        close(&next["values"]["stress"], 0.425);
    }

    #[test]
    fn memories_are_transient_and_salience_ties_follow_emotion_order() {
        let state = neutral();
        let colored = color_with_memories(
            &state,
            &json!([{"impact":-2,"weight":3},{"impact":1,"weight":1},{"impact":1,"weight":-1}]),
        );
        close(&colored["values"]["valence"], 0.04);
        close(&colored["values"]["sadness"], 0.08);
        close(&state["values"]["sadness"], 0.05);
        let edited = set_emotion_values(
            &state,
            &json!({"fear":0.75,"anger":0.75,"affection":0.55,"energy":-1,"stress":2}),
        );
        assert_eq!(salient_emotions(&edited, 1)[0]["key"], "anger");
        assert_eq!(
            describe_emotion_state(&edited),
            "mixed feelings: intense anger, intense fear, strong warmth at the same time; tired; under strain"
        );
    }
}
