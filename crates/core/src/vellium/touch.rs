//! Front-screen touches by the owner, replayed as the speaker's first-hand experience.
//! The host stores only what happened (part, reaction, count) among the owner's controls.
//! Memory, relationship and emotion deltas are derived here on every replay.
use super::apply::{content_hash, new_id};
use crate::character::Scope;
use serde_json::{Map, Value, json};

type Deltas = &'static [(&'static str, f64)];

/// Longest memory content, the same limit as an edited memory.
const CONTENT_LIMIT: usize = 600;
const GUARDED: [&str; 2] = ["chest", "hip"];
const PARTS: [(&str, &str, Deltas, Deltas); 8] = [
    (
        "head",
        "頭",
        &[("happiness", 0.10), ("affection", 0.08), ("valence", 0.08)],
        &[("affection", 0.03), ("comfort", 0.03)],
    ),
    (
        "cheek",
        "頬",
        &[
            ("happiness", 0.06),
            ("embarrassment", 0.08),
            ("affection", 0.05),
        ],
        &[("affection", 0.03), ("comfort", 0.02)],
    ),
    (
        "horn",
        "角",
        &[
            ("excitement", 0.06),
            ("curiosity", 0.08),
            ("embarrassment", 0.03),
        ],
        &[("trust", 0.02), ("comfort", 0.02)],
    ),
    (
        "hand",
        "手",
        &[("affection", 0.10), ("happiness", 0.08), ("valence", 0.06)],
        &[("trust", 0.03), ("affection", 0.03), ("comfort", 0.03)],
    ),
    (
        "sleeve",
        "袖",
        &[("curiosity", 0.08), ("happiness", 0.05)],
        &[("affection", 0.01), ("comfort", 0.02)],
    ),
    (
        "lock",
        "髪",
        &[
            ("happiness", 0.06),
            ("affection", 0.05),
            ("curiosity", 0.03),
        ],
        &[("affection", 0.02), ("comfort", 0.02)],
    ),
    ("chest", "胸元", &[], &[]),
    ("hip", "腰まわり", &[], &[]),
];

fn reaction(name: &str) -> Option<(&'static str, Deltas, Deltas)> {
    match name {
        // Part-specific deltas; see PARTS.
        "accept" => Some(("うれしく受け入れた", &[], &[])),
        "rough" => Some((
            "少し乱暴で驚いた",
            &[
                ("stress", 0.10),
                ("frustration", 0.08),
                ("anxiety", 0.04),
                ("valence", -0.06),
            ],
            &[("trust", -0.02), ("comfort", -0.04)],
        )),
        "guard" => Some((
            "恥ずかしくて止めた",
            &[("embarrassment", 0.20), ("stress", 0.08), ("anxiety", 0.05)],
            &[("trust", -0.02), ("comfort", -0.03)],
        )),
        "avoid" => Some((
            "何度も続いたので休ませてもらった",
            &[
                ("frustration", 0.12),
                ("stress", 0.10),
                ("anger", 0.04),
                ("valence", -0.08),
            ],
            &[
                ("affection", -0.02),
                ("comfort", -0.05),
                ("resentment", 0.02),
            ],
        )),
        _ => None,
    }
}

fn scaled(deltas: Deltas, scale: f64) -> Value {
    Value::Object(
        deltas
            .iter()
            .map(|(key, value)| ((*key).to_owned(), json!(value * scale)))
            .collect::<Map<_, _>>(),
    )
}

/// The owner's controls and touches of this position in their stored order.
pub fn apply_controls(
    data: &mut Value,
    scope: &Scope,
    character_id: &str,
    options: &mut Value,
    accepted: &[&str],
    controls: &Value,
) -> Result<(), String> {
    for operation in controls
        .as_array()
        .into_iter()
        .flatten()
        .filter(|op| op["position"].as_u64() == Some(accepted.len() as u64))
    {
        if operation["touch"].is_object() {
            apply_touch(
                data,
                scope,
                character_id,
                options,
                accepted.len(),
                operation,
            );
        } else {
            super::manual::apply_controls(
                data,
                scope,
                character_id,
                options,
                accepted,
                &json!([operation]),
            )?;
        }
    }
    Ok(())
}

fn apply_touch(
    data: &mut Value,
    scope: &Scope,
    character_id: &str,
    options: &Value,
    position: usize,
    operation: &Value,
) {
    let touch = &operation["touch"];
    let Some(&(part, label, accepted_emotions, accepted_relationship)) =
        PARTS.iter().find(|entry| touch["part"] == entry.0)
    else {
        return;
    };
    let requested = touch["reaction"].as_str().unwrap_or_default();
    // A guarded part is never recorded as welcome, whatever the client says.
    let name = if requested == "accept" && GUARDED.contains(&part) {
        "guard"
    } else {
        requested
    };
    let Some((feeling, mut emotions, mut relationship)) = reaction(name) else {
        return;
    };
    let Some(operation_id) = operation["id"].as_str().filter(|s| !s.is_empty()) else {
        return;
    };
    let welcome = name == "accept";
    if welcome {
        emotions = accepted_emotions;
        relationship = accepted_relationship;
    }
    let count = touch["count"].as_u64().unwrap_or(1).clamp(1, 999);
    // Repeating the same touch has a diminishing, bounded effect.
    let scale = match count {
        1 => 0.5,
        2 => 0.75,
        _ => 1.0,
    };
    let importance = if welcome { 0.35 } else { 0.55 };
    let seed = |kind: &str, key: &str| {
        json!({"chatId":scope.conversation_id,
            "idSeed":json!([kind,scope.owner_id,key]).to_string()})
    };
    let flags = &options["subsystems"];
    if let Some(events) = data["events"].as_array_mut() {
        let mut seq = events
            .iter()
            .filter_map(|e| e["seq"].as_u64())
            .max()
            .unwrap_or_default();
        for (flag, kind, target, payload) in [
            (
                "emotions",
                "emotion",
                "",
                json!({"deltas":scaled(emotions, 1.0),"intensity":scale,"tags":["touch"],"source":"user"}),
            ),
            (
                "relationships",
                "relationship",
                "user",
                json!({"target":"user","name":"User","deltas":scaled(relationship, scale),"interpretation":""}),
            ),
        ] {
            let id = new_id(&seed("touch", operation_id), character_id, kind, target, 0);
            if flags[flag] != true || events.iter().any(|e| e["id"] == id) {
                continue;
            }
            seq += 1;
            events.push(json!({
                "id":id,"seq":seq,"idempotencyKey":format!("touch:{id}"),
                "chatId":scope.conversation_id,"branchId":scope.branch_id,
                "characterId":character_id,"kind":kind,"target":target,"payload":payload,
                "anchorMessageId":null,"position":position,"reverted":false,
                "origin":"manual","createdAt":operation["createdAt"],"importance":0.3,
                "reason":"Front touch"
            }));
        }
    }
    if flags["memory"] != true {
        return;
    }
    let Some(memories) = data["memories"].as_array_mut() else {
        return;
    };
    // One memory per point of the conversation collects every touch made there.
    let id = new_id(
        &seed("touch-memory", &position.to_string()),
        character_id,
        "memories",
        "",
        0,
    );
    let phrase = format!("{label}に触れられた（{count}回、{feeling}）");
    let impact = if welcome { 0.3 } else { -0.3 };
    if let Some(row) = memories.iter_mut().find(|row| row["id"] == id) {
        let content = format!("{}、{phrase}", row["content"].as_str().unwrap_or_default());
        if content.chars().count() > CONTENT_LIMIT {
            return;
        }
        row["contentHash"] = json!(content_hash(&content));
        row["content"] = json!(content);
        if row["importance"].as_f64().is_some_and(|n| n < importance) {
            row["importance"] = json!(importance);
            row["emotionalImpact"] = json!(impact);
        }
        return;
    }
    let content = format!("ユーザーとの触れ合い: {phrase}");
    memories.push(json!({
        "id":id,"characterId":character_id,"chatId":scope.conversation_id,"branchId":scope.branch_id,
        "anchorMessageId":null,"position":position,"createdAt":operation["createdAt"],
        "origin":"manual","sourceRevision":null,"type":"episodic","status":"active",
        "contentHash":content_hash(&content),"content":content,
        "importance":importance,"confidence":1.0,"emotionalImpact":impact,
        "entities":["User"],"tags":["touch"],"sceneLabel":"","sourceMemoryIds":[],
        "sourceMessageIds":[],"contradicts":[],"pinned":false,"resolved":false,
        "recallCount":0,"lastRecalledAt":null,"consolidatedInto":null,"updatedAt":null
    }));
}

#[cfg(test)]
mod tests {
    use super::super::{fold::fold_replay, settings};
    use super::*;

    fn scope() -> Scope {
        Scope {
            owner_id: "owner".into(),
            conversation_id: "chat".into(),
            branch_id: "branch".into(),
        }
    }

    fn options(subsystems: Value) -> Value {
        json!({"profile":settings::normalize_profile("c", &json!({}), None),
            "engine":settings::normalize_settings(&json!({"enabled":true})),
            "subsystems":subsystems,"name":"Alice","frozen":[]})
    }

    fn all() -> Value {
        json!({"emotions":true,"relationships":true,"memory":true})
    }

    fn empty() -> Value {
        json!({"events":[],"memories":[],"goals":[],"beliefs":[],"done":[]})
    }

    fn touch(id: &str, part: &str, reaction: &str, count: u64) -> Value {
        json!({"id":id,"position":0,"createdAt":"2026-12-22T00:00:00.000Z",
            "touch":{"part":part,"reaction":reaction,"count":count}})
    }

    fn replay(controls: Value, subsystems: Value) -> Result<(Value, Value), String> {
        let mut data = empty();
        let mut options = options(subsystems);
        apply_controls(&mut data, &scope(), "c", &mut options, &[], &controls)?;
        let events = data["events"].as_array().cloned().unwrap_or_default();
        let state = fold_replay(&scope(), "c", &options, &[], &events).0;
        Ok((data, state))
    }

    fn value(state: &Value, key: &str) -> f64 {
        state["emotions"]["values"][key]
            .as_f64()
            .unwrap_or_default()
    }

    #[test]
    fn touches_become_memory_relationship_and_emotion() -> Result<(), String> {
        let (_, before) = replay(json!([]), all())?;
        let controls = json!([
            touch("a", "head", "accept", 3),
            touch("b", "hand", "accept", 1)
        ]);
        let (data, state) = replay(controls, all())?;
        assert!(value(&state, "affection") > value(&before, "affection"));
        assert_eq!(state["relationships"][0]["target"], "user");
        assert!(
            state["relationships"][0]["effective"]["comfort"]
                .as_f64()
                .is_some_and(|n| n > 0.3)
        );
        assert_eq!(data["memories"].as_array().map(Vec::len), Some(1));
        assert_eq!(
            data["memories"][0]["content"],
            "ユーザーとの触れ合い: 頭に触れられた（3回、うれしく受け入れた）、手に触れられた（1回、うれしく受け入れた）"
        );
        assert_eq!(data["events"].as_array().map(Vec::len), Some(4));
        Ok(())
    }

    #[test]
    fn repeats_are_bounded_and_replay_is_idempotent() -> Result<(), String> {
        let (_, three) = replay(json!([touch("a", "head", "accept", 3)]), all())?;
        let (_, many) = replay(json!([touch("a", "head", "accept", 500)]), all())?;
        assert_eq!(three["emotions"], many["emotions"]);
        assert_eq!(three["relationships"], many["relationships"]);
        let same = touch("a", "head", "accept", 3);
        let (data, _) = replay(json!([same, same]), all())?;
        assert_eq!(data["events"].as_array().map(Vec::len), Some(2));
        Ok(())
    }

    #[test]
    fn guarded_parts_are_never_welcome_and_gates_apply() -> Result<(), String> {
        let (_, before) = replay(json!([]), all())?;
        let (data, state) = replay(json!([touch("a", "chest", "accept", 1)]), all())?;
        assert!(value(&state, "embarrassment") > value(&before, "embarrassment"));
        assert!(
            state["relationships"][0]["effective"]["comfort"]
                .as_f64()
                .is_some_and(|n| n < 0.3)
        );
        assert!(
            data["memories"][0]["content"]
                .as_str()
                .is_some_and(|s| s.contains("恥ずかしくて止めた"))
        );
        let gated = json!({"emotions":true,"relationships":false,"memory":false});
        let (data, _) = replay(json!([touch("a", "head", "avoid", 4)]), gated)?;
        assert_eq!(data["events"].as_array().map(Vec::len), Some(1));
        assert_eq!(data["memories"], json!([]));
        let (data, _) = replay(
            json!([
                touch("a", "tail", "accept", 1),
                touch("b", "head", "love", 1)
            ]),
            all(),
        )?;
        assert_eq!(data, empty());
        Ok(())
    }

    #[test]
    fn owner_reset_after_a_touch_removes_its_effects() -> Result<(), String> {
        let (_, before) = replay(json!([]), all())?;
        let controls = json!([
            touch("a", "hand", "accept", 2),
            {"id":"r","position":0,"reset":"memory"},
            {"id":"s","position":0,"reset":"emotions"}
        ]);
        let (data, state) = replay(controls, all())?;
        assert_eq!(data["memories"], json!([]));
        assert_eq!(state["emotions"], before["emotions"]);
        Ok(())
    }
}
