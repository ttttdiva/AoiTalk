//! Overlay accepted AoiTalk observation edits on the current speaker's Vellium replay.
//! The caller projects visible turns first. Never infer attendance from a change.
use super::analysis::entity_key;
use super::apply::{content_hash, new_id};
use super::emotions::AXES;
use super::personality::{CE_RELATIONSHIP_DIMENSIONS, CE_TRAITS};
use super::retrieval::{normalize, strings, text};
use super::settings::finite_number;
use crate::character::{Analysis, Change, Emotion, Scope, Status, Turn};
use serde_json::{Value, json};
use std::collections::HashSet;

fn rows(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}

struct Overlay<'a> {
    turn: &'a Turn,
    analysis: &'a Analysis,
    position: i64,
    evidence: usize,
}

impl Overlay<'_> {
    fn base(&self, table: &str, index: usize) -> Value {
        let turn = self.turn;
        let scope = &turn.scope;
        let character = &self.analysis.character_id;
        // branch_id is a digest of the *entire* active timeline. The identity
        // of an existing edit must survive an append to that timeline.
        let params = json!({"idSeed":json!(["manual",scope.owner_id,turn.revision]).to_string(),"chatId":scope.conversation_id});
        let id = new_id(&params, character, table, &turn.message_id, index);
        // A classic Turn has story minutes but no wall-clock creation time.
        json!({"id":id,"characterId":character,"chatId":scope.conversation_id,"branchId":scope.branch_id,
            "anchorMessageId":turn.message_id,"position":self.position,"createdAt":null,
            "origin":"manual","sourceRevision":turn.revision})
    }

    fn memory(
        &self,
        index: usize,
        kind: Value,
        content: &str,
        importance: f64,
        confidence: f64,
    ) -> Value {
        let mut row = self.base("memories", index);
        let fields = json!({"type":kind,"status":"active","content":content,"contentHash":content_hash(content),
            "importance":importance,"confidence":confidence,"emotionalImpact":0.0,"entities":[],"tags":[],
            "sceneLabel":"","sourceMemoryIds":[],"sourceMessageIds":[self.turn.message_id],"contradicts":[],
            "pinned":self.analysis.pinned,"resolved":false,"recallCount":0,"lastRecalledAt":null,
            "consolidatedInto":null,"updatedAt":null});
        extend(&mut row, fields);
        row
    }

    fn event(&self, index: usize, kind: &str, target: &str, payload: Value) -> Value {
        let mut row = self.base("events", index);
        let token = format!("manual:{}", text(&row["id"]));
        extend(
            &mut row,
            json!({"kind":kind,"target":target,"payload":payload,"reverted":false,
            "reason":"","importance":1.0,"idempotencyKey":token}),
        );
        row
    }

    fn change(
        &self,
        data: &Value,
        index: usize,
        change: &Change,
        name: &str,
    ) -> Option<(&'static str, Value)> {
        let percent = |n: u8| f64::from(n) / 100.0;
        let delta_map = |key: Value, delta: i8| json!({(text(&key)):f64::from(delta)/100.0});
        Some(match change {
            Change::Memory {
                category,
                text,
                importance,
                confidence,
            } => (
                "memories",
                self.memory(
                    index,
                    json!(category),
                    text,
                    percent(*importance),
                    percent(*confidence),
                ),
            ),
            Change::Reflection { text } if self.evidence > 0 => (
                "memories",
                self.memory(index, json!("reflective"), text, 0.8, 1.0),
            ),
            Change::Belief {
                basis,
                text,
                confidence,
            } => {
                let mut row = self.base("beliefs", index);
                extend(
                    &mut row,
                    json!({"statement":text,"kind":basis,"confidence":percent(*confidence),
                    "subject":"","source":"","entities":[],"truth":"unknown","status":"active","updatedAt":null}),
                );
                ("beliefs", row)
            }
            Change::Goal {
                id,
                text,
                completed,
            } => {
                let status = if *completed { "completed" } else { "active" };
                // An explicit native ID denotes an existing goal. Record its status
                // as an event, leaving the underlying goal and history intact.
                if rows(&data["goals"])
                    .iter()
                    .any(|g| g["id"] == id.as_str() && g["origin"] != "manual")
                {
                    (
                        "events",
                        self.event(
                            index,
                            "goal",
                            id,
                            json!({"status":status,"priorityDelta":0,"progressDelta":0}),
                        ),
                    )
                } else {
                    let mut row = self.base("goals", index);
                    extend(
                        &mut row,
                        json!({"manualGoalId":id,"title":text,"description":"","kind":"intention",
                        "horizon":"short","priority":0.5,"completionCriteria":"","status":status,"updatedAt":null}),
                    );
                    ("goals", row)
                }
            }
            Change::Emotion { emotion, delta } => {
                let key = if *emotion == Emotion::Joy {
                    json!("happiness")
                } else {
                    json!(emotion)
                };
                ("events",self.event(index,"emotion","",json!({"deltas":delta_map(key,*delta),"intensity":1.0,"tags":[],"source":""})))
            }
            Change::Relationship {
                target,
                attitude,
                delta,
            } => {
                let ctx = json!({"userName":"User","participants":{(normalize(name)):self.analysis.character_id}});
                let (key, label) = entity_key(target, &ctx)?;
                if key == format!("char:{}", self.analysis.character_id) {
                    return None;
                }
                (
                    "events",
                    self.event(
                        index,
                        "relationship",
                        &key,
                        json!({"target":key,"name":label,
                    "deltas":delta_map(json!(attitude),*delta),"interpretation":""}),
                    ),
                )
            }
            Change::Development { trait_name, delta } if self.evidence >= 2 => (
                "events",
                self.event(
                    index,
                    "trait",
                    "",
                    json!({"deltas":delta_map(json!(trait_name),*delta),
                    "evidence":self.evidence,"rate":1.0}),
                ),
            ),
            Change::Development { .. } | Change::Reflection { .. } => return None,
        })
    }
}

fn extend(row: &mut Value, fields: Value) {
    if let (Some(out), Value::Object(fields)) = (row.as_object_mut(), fields) {
        out.extend(fields);
    }
}

/// Called in visible timeline order after batch replay. Each invocation uses
/// only the current revision and only records of this character and session.
pub fn apply_manual(
    data: &mut Value,
    turn: &Turn,
    name: &str,
    scope: &Scope,
    character_id: &str,
    position: i64,
) {
    if &turn.scope != scope
        || turn.status != Status::Accepted
        || !turn.present.iter().any(|id| id == character_id)
    {
        return;
    }
    let mut matching = turn
        .analyses
        .iter()
        .filter(|a| a.character_id == character_id && a.source_revision == turn.revision);
    let Some(analysis) = matching.next() else {
        return;
    };
    if analysis.forgotten || matching.next().is_some() {
        return;
    }
    let belongs =
        |row: &Value| row["characterId"] == character_id && row["chatId"] == scope.conversation_id;
    if analysis.pinned
        && let Some(memories) = data["memories"].as_array_mut()
    {
        for memory in memories {
            if belongs(memory)
                && (memory["anchorMessageId"] == turn.message_id
                    || rows(&memory["sourceMessageIds"])
                        .iter()
                        .any(|v| v == turn.message_id.as_str()))
            {
                memory["pinned"] = true.into();
            }
        }
    }
    if analysis.changes.is_empty() {
        return;
    }
    // Count distinct earlier, visible memory sources, not raw history length.
    let evidence = analysis
        .depends_on
        .iter()
        .filter(|source| {
            rows(&data["memories"]).iter().any(|row| {
                belongs(row)
                    && row["anchorMessageId"] == source.message_id
                    && row["position"].as_i64().is_some_and(|p| p < position)
                    && row["confidence"].as_f64().is_some_and(|n| n > 0.0)
                    && (row["sourceRevision"].is_null() || row["sourceRevision"] == source.revision)
            })
        })
        .map(|src| src.message_id.as_str())
        .collect::<HashSet<_>>()
        .len();
    let overlay = Overlay {
        turn,
        analysis,
        position,
        evidence,
    };
    let mut seq = rows(&data["events"])
        .iter()
        .filter_map(|e| e["seq"].as_u64())
        .max()
        .unwrap_or_default();
    for (index, change) in analysis.changes.iter().enumerate() {
        let Some((table, mut row)) = overlay.change(data, index, change, name) else {
            continue;
        };
        let Some(items) = data[table].as_array_mut() else {
            continue;
        };
        if items.iter().any(|existing| existing["id"] == row["id"]) {
            continue;
        }
        if table == "events" {
            seq += 1;
            row["seq"] = json!(seq);
        }
        if table == "goals" {
            // Classic goal IDs are stable across edits and distinct from native IDs.
            if let Some(previous) = items.iter_mut().find(|g| {
                belongs(g) && g["origin"] == "manual" && g["manualGoalId"] == row["manualGoalId"]
            }) {
                *previous = row;
                continue;
            }
        }
        items.push(row);
    }
}

/// Vellium pipeline.ts discards frozen deltas before committing analysis.
/// Unfreezing must not resurrect changes that were ignored at acceptance.
pub fn filter_frozen_analysis(analysis: &mut Value, frozen: &Value) {
    let keys: HashSet<_> = strings(frozen).collect();
    if keys.is_empty() {
        return;
    }
    for character in analysis
        .get_mut("characters")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
    {
        for table in ["emotions", "relationships"] {
            for event in character
                .get_mut(table)
                .and_then(Value::as_array_mut)
                .into_iter()
                .flatten()
            {
                let prefix = if table == "emotions" {
                    "emotion.".to_owned()
                } else {
                    format!("relationship.{}.", text(&event["targetKey"]))
                };
                if let Some(deltas) = event.get_mut("deltas").and_then(Value::as_object_mut) {
                    deltas.retain(|key, _| !keys.contains(format!("{prefix}{key}").as_str()));
                }
            }
        }
    }
}

fn emotion_key(key: &str) -> bool {
    AXES.iter().any(|(name, _, _)| *name == key)
}

fn values(raw: &Value, accept: impl Fn(&str) -> bool) -> Value {
    let mut result = json!({});
    for (key, value) in raw.as_object().into_iter().flatten() {
        if accept(key)
            && let Some(n) = finite_number(value)
        {
            result[key] = json!(n);
        }
    }
    result
}

fn valid_key(path: &str) -> bool {
    let mut parts = path.split('.');
    match (parts.next(), parts.next(), parts.next(), parts.next()) {
        (Some("emotion"), Some(key), None, None) => emotion_key(key),
        (Some("trait"), Some(key), None, None) => CE_TRAITS.contains(&key),
        (Some("relationship"), Some(target), Some(key), None) => {
            !target.is_empty() && CE_RELATIONSHIP_DIMENSIONS.contains(&key)
        }
        _ => false,
    }
}

fn short_name(value: &str) -> String {
    String::from_utf16_lossy(&value.encode_utf16().take(80).collect::<Vec<_>>())
}

struct Edit<'a> {
    scope: &'a Scope,
    character: &'a str,
    accepted: &'a [&'a str],
    operation: &'a Value,
}

impl Edit<'_> {
    /// Old batches keep the branch digest at acceptance. Only the authorized
    /// projection is passed here. An anchored row must still be in its prefix.
    fn visible(&self, row: &Value) -> bool {
        if row["chatId"] != self.scope.conversation_id || row["characterId"] != self.character {
            return false;
        }
        match &row["anchorMessageId"] {
            Value::String(id) => self.accepted.contains(&id.as_str()),
            Value::Null => row["branchId"] == self.scope.branch_id,
            _ => false,
        }
    }

    fn insert(
        &self,
        data: &mut Value,
        kind: &str,
        target: &str,
        name: &str,
        values: Value,
        pin: bool,
    ) {
        if values.as_object().is_none_or(|v| v.is_empty()) {
            return;
        }
        // Derive IDs from stable owner-operation identity. The active timeline
        // digest changes when a new turn arrives and is not part of this seed.
        let seed = json!({"chatId":self.scope.conversation_id,
            "idSeed":json!(["control",self.scope.owner_id,self.operation["id"],pin]).to_string()});
        let id = new_id(&seed, self.character, kind, target, 0);
        let Some(events) = data["events"].as_array_mut() else {
            return;
        };
        if events.iter().any(|e| e["id"] == id) {
            return;
        }
        let seq = events
            .iter()
            .filter_map(|e| e["seq"].as_u64())
            .max()
            .unwrap_or_default()
            + 1;
        let mut payload = json!({"values":values});
        if !target.is_empty() {
            payload["target"] = json!(target);
            payload["name"] = json!(if name.is_empty() {
                target.to_owned()
            } else {
                short_name(name)
            });
        }
        events.push(json!({
            "id":id,"seq":seq,"idempotencyKey":format!("manual:{id}"),
            "chatId":self.scope.conversation_id,"branchId":self.scope.branch_id,
            "characterId":self.character,"kind":kind,"target":target,"payload":payload,
            "anchorMessageId":null,"position":self.accepted.len(),"reverted":false,
            "origin":"manual","createdAt":self.operation["createdAt"],"importance":0.5,
            "reason":if pin&&kind=="manual_trait"{"Frozen trait"}else{"Manual edit"}
        }));
    }

    fn set_frozen(&self, data: &mut Value, options: &mut Value) {
        let next: Vec<_> = strings(&self.operation["frozen"])
            .filter(|s| valid_key(s))
            .take(80)
            .collect();
        let previous: HashSet<_> = strings(&options["frozen"]).collect();
        let added: Vec<_> = next
            .iter()
            .copied()
            .filter(|key| !previous.contains(key))
            .collect();
        if !added.is_empty() {
            // Capture under the *previous* mask. Stable relationships, not the
            // transient effective vector, become the new manual baseline.
            let state = super::runtime::replay_state(
                self.scope,
                self.character,
                options,
                self.accepted,
                data,
            );
            let mut emotions = json!({});
            let mut traits = json!({});
            let mut targets = Vec::new();
            for key in added {
                if let Some(axis) = key.strip_prefix("emotion.") {
                    emotions[axis] = state["emotions"]["values"][axis].clone();
                } else if let Some(axis) = key.strip_prefix("trait.") {
                    traits[axis] = state["development"]["effective"][axis].clone();
                } else if let Some(target) = key.split('.').nth(1)
                    && !targets.contains(&target)
                {
                    targets.push(target);
                }
            }
            self.insert(data, "manual_emotion", "", "", emotions, true);
            self.insert(data, "manual_trait", "", "", traits, true);
            for target in targets {
                if let Some(rel) = rows(&state["relationships"])
                    .iter()
                    .find(|rel| rel["target"] == target)
                {
                    self.insert(
                        data,
                        "manual_relationship",
                        target,
                        text(&rel["targetName"]),
                        rel["stable"].clone(),
                        true,
                    );
                }
            }
        }
        options["frozen"] = json!(next);
    }

    fn remove(&self, data: &mut Value, table: &str, select: impl Fn(&Value) -> bool) {
        let mut deleted = HashSet::new();
        if let Some(items) = data[table].as_array_mut() {
            items.retain(|row| {
                if self.visible(row) && select(row) {
                    deleted.insert(text(&row["id"]).to_owned());
                    false
                } else {
                    true
                }
            });
        }
        let kind = match table {
            "beliefs" => "belief",
            "goals" => "goal",
            _ => return,
        };
        if !deleted.is_empty()
            && let Some(events) = data["events"].as_array_mut()
        {
            events.retain(|event| {
                event["kind"] != kind
                    || !deleted.contains(text(&event["target"]))
                    || !self.visible(event)
            });
        }
    }

    /// service.ts updateMemoryForInspector / updateBelief / updateGoal: patch one visible
    /// row with the original normalization. A manual belief confidence, statement or
    /// status and a manual goal status or priority revert the row's earlier events.
    fn update(&self, data: &mut Value, table: &str, id: &str, fields: &Value) {
        let field = |key: &str| fields.get(key);
        let clamp = |key: &str, lo: f64, hi: f64, fallback: f64| {
            field(key).map(|v| finite_number(v).map_or(fallback, |n| n.clamp(lo, hi)))
        };
        let clip = |s: &str, n: usize| {
            String::from_utf16_lossy(&s.encode_utf16().take(n).collect::<Vec<_>>())
        };
        let trimmed = |key: &str, n: usize| {
            field(key)
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(|s| clip(s, n))
        };
        let plain = |key: &str, n: usize| field(key).and_then(Value::as_str).map(|s| clip(s, n));
        let one_of = |key: &str, allowed: &[&str]| {
            field(key)
                .and_then(Value::as_str)
                .filter(|s| allowed.contains(s))
                .map(str::to_owned)
        };
        let list = |key: &str| {
            field(key).map(|raw| {
                json!(
                    rows(raw)
                        .iter()
                        .map(|item| match item {
                            Value::String(s) => clip(s.trim(), 60),
                            other => clip(other.to_string().trim(), 60),
                        })
                        .filter(|s| !s.is_empty())
                        .take(8)
                        .collect::<Vec<_>>()
                )
            })
        };
        let Some(row) = data[table].as_array_mut().and_then(|items| {
            items
                .iter_mut()
                .find(|row| row["id"] == id && self.visible(row))
        }) else {
            return;
        };
        let mut set = |key: &str, value: Option<Value>| {
            if let Some(value) = value {
                row[key] = value;
            }
        };
        let mut revert = false;
        match table {
            "memories" => {
                if let Some(content) = trimmed("content", 600) {
                    set("contentHash", Some(json!(content_hash(&content))));
                    set("content", Some(json!(content)));
                }
                set(
                    "type",
                    one_of(
                        "type",
                        &[
                            "episodic",
                            "semantic",
                            "social",
                            "emotional",
                            "reflective",
                            "prospective",
                        ],
                    )
                    .map(Value::from),
                );
                // A non-numeric value keeps the current one (clamp's fallback is current.*).
                let keep = |key: &str, lo: f64, hi: f64| {
                    field(key)
                        .and_then(finite_number)
                        .map(|n| json!(n.clamp(lo, hi)))
                };
                set("importance", keep("importance", 0.0, 1.0));
                set("emotionalImpact", keep("emotionalImpact", -1.0, 1.0));
                set("confidence", keep("confidence", 0.0, 1.0));
                set("tags", list("tags"));
                set("entities", list("entities"));
                set(
                    "pinned",
                    field("pinned").filter(|v| v.is_boolean()).cloned(),
                );
                set(
                    "status",
                    one_of("status", &["active", "archived"]).map(Value::from),
                );
                set(
                    "resolved",
                    field("resolved").filter(|v| v.is_boolean()).cloned(),
                );
            }
            "beliefs" => {
                let statement = trimmed("statement", 400);
                let confidence = clamp("confidence", 0.05, 1.0, 0.7);
                let status = one_of("status", &["active", "retracted"]);
                revert = statement.is_some() || confidence.is_some() || status.is_some();
                set("statement", statement.map(Value::from));
                set("subject", plain("subject", 80).map(Value::from));
                set(
                    "kind",
                    one_of(
                        "kind",
                        &[
                            "world_fact",
                            "observed",
                            "hearsay",
                            "assumption",
                            "suspicion",
                            "secret",
                        ],
                    )
                    .map(Value::from),
                );
                set("confidence", confidence.map(Value::from));
                set(
                    "truth",
                    one_of("truth", &["unknown", "true", "false"]).map(Value::from),
                );
                set("source", plain("source", 60).map(Value::from));
                set("status", status.map(Value::from));
            }
            _ => {
                let priority = clamp("priority", 0.0, 1.0, 0.5);
                let status = one_of(
                    "status",
                    &["active", "completed", "abandoned", "blocked", "dormant"],
                );
                revert = priority.is_some() || status.is_some();
                set("title", trimmed("title", 200).map(Value::from));
                set("description", plain("description", 400).map(Value::from));
                set(
                    "kind",
                    one_of(
                        "kind",
                        &[
                            "desire",
                            "intention",
                            "promise",
                            "hidden_motive",
                            "inner_conflict",
                            "unfinished_business",
                        ],
                    )
                    .map(Value::from),
                );
                set(
                    "horizon",
                    one_of("horizon", &["long", "short"]).map(Value::from),
                );
                set("priority", priority.map(Value::from));
                set(
                    "completionCriteria",
                    plain("completionCriteria", 300).map(Value::from),
                );
                set("status", status.map(Value::from));
            }
        }
        set("updatedAt", Some(self.operation["createdAt"].clone()));
        let kind = match table {
            "beliefs" => "belief",
            "goals" => "goal",
            _ => return,
        };
        if revert && let Some(events) = data["events"].as_array_mut() {
            for event in events {
                if event["kind"] == kind && event["target"] == id && self.visible(event) {
                    event["reverted"] = json!(true);
                }
            }
        }
    }

    fn reset(&self, data: &mut Value, subsystem: &str) -> Result<(), String> {
        let kinds: &[&str] = match subsystem {
            "emotions" => &["emotion", "manual_emotion"],
            "relationships" => &["relationship", "manual_relationship"],
            "development" => &["trait", "trait_note", "manual_trait"],
            "memory" | "reflection" => {
                self.remove(data, "memories", |m| {
                    let status = text(&m["status"]);
                    if subsystem == "reflection" {
                        m["type"] == "reflective"
                            && matches!(status, "active" | "contested" | "archived")
                    } else {
                        matches!(status, "active" | "contested" | "archived" | "consolidated")
                    }
                });
                return Ok(());
            }
            "beliefs" | "goals" => {
                self.remove(data, subsystem, |_| true);
                return Ok(());
            }
            _ => return Err("invalid reset subsystem".into()),
        };
        if let Some(events) = data["events"].as_array_mut() {
            for event in events {
                if self.visible(event) && kinds.contains(&text(&event["kind"])) {
                    event["reverted"] = json!(true);
                }
            }
        }
        Ok(())
    }
}

/// Replay the owner's ordered controls at the accepted tail, including zero.
/// Call after existing observations at this position and before the next batch.
/// The host owns authorization, invalidation and the transaction for the log.
pub fn apply_controls(
    data: &mut Value,
    scope: &Scope,
    character_id: &str,
    options: &mut Value,
    accepted: &[&str],
    controls: &Value,
) -> Result<(), String> {
    for operation in rows(controls)
        .iter()
        .filter(|op| op["position"].as_u64() == Some(accepted.len() as u64))
    {
        if text(&operation["id"]).trim().is_empty() {
            return Err("missing control id".into());
        }
        let edit = Edit {
            scope,
            character: character_id,
            accepted,
            operation,
        };
        if let Some(remove) = operation.get("remove").filter(|v| !v.is_null()) {
            let table = text(&remove["table"]);
            let id = text(&remove["id"]);
            if !matches!(table, "memories" | "beliefs" | "goals") || id.is_empty() {
                return Err("invalid removal".into());
            }
            edit.remove(data, table, |row| row["id"] == id);
        }
        if let Some(update) = operation.get("update").filter(|v| !v.is_null()) {
            let table = text(&update["table"]);
            let id = text(&update["id"]);
            if !matches!(table, "memories" | "beliefs" | "goals") || id.is_empty() {
                return Err("invalid update".into());
            }
            edit.update(data, table, id, &update["fields"]);
        }
        if let Some(reset) = operation["reset"].as_str() {
            edit.reset(data, reset)?;
        }
        edit.insert(
            data,
            "manual_emotion",
            "",
            "",
            values(&operation["emotions"], emotion_key),
            false,
        );
        let rel = &operation["relationship"];
        let target = short_name(text(&rel["target"]).trim());
        if !target.is_empty() {
            edit.insert(
                data,
                "manual_relationship",
                &target,
                text(&rel["name"]),
                values(&rel["values"], |key| {
                    CE_RELATIONSHIP_DIMENSIONS.contains(&key)
                }),
                false,
            );
        }
        edit.insert(
            data,
            "manual_trait",
            "",
            "",
            values(&operation["traits"], |key| CE_TRAITS.contains(&key)),
            false,
        );
        if operation["frozen"].is_array() {
            edit.set_frozen(data, options);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::character::{Attitude, Basis, Category, Source, Trait};

    fn turn(id: &str, changes: Vec<Change>) -> Turn {
        Turn {
            scope: Scope {
                owner_id: "owner".into(),
                conversation_id: "chat".into(),
                branch_id: "a".into(),
            },
            message_id: id.into(),
            revision: 1,
            minute: 0,
            status: Status::Accepted,
            present: vec!["c".into()],
            analyses: vec![Analysis {
                character_id: "c".into(),
                source_revision: 1,
                depends_on: vec![],
                pinned: false,
                forgotten: false,
                changes,
            }],
        }
    }
    fn data() -> Value {
        json!({"memories":[{"characterId":"c","chatId":"chat","id":"native","sourceMessageIds":["m1","m2"],"anchorMessageId":"m2","origin":"analysis","pinned":false}],
            "events":[{"id":"event","seq":7}],"beliefs":[],"goals":[],"done":["m2"]})
    }
    fn replay(data: &mut Value, t: &Turn, position: i64) {
        apply_manual(data, t, "Alice", &t.scope, "c", position);
    }
    fn memory() -> Change {
        Change::Memory {
            category: Category::Semantic,
            text: "Blue book".into(),
            importance: 85,
            confidence: 90,
        }
    }

    #[test]
    fn manual_edits_overlay_native_rows_and_replay_once() {
        let mut t = turn(
            "m1",
            vec![
                memory(),
                Change::Emotion {
                    emotion: Emotion::Joy,
                    delta: 15,
                },
                Change::Relationship {
                    target: "User".into(),
                    attitude: Attitude::Trust,
                    delta: -20,
                },
                Change::Belief {
                    basis: Basis::Secret,
                    text: "In the drawer".into(),
                    confidence: 70,
                },
                Change::Goal {
                    id: "return".into(),
                    text: "Return book".into(),
                    completed: false,
                },
            ],
        );
        t.analyses[0].pinned = true;
        let mut state = data();
        replay(&mut state, &t, 1);
        let once = state.clone();
        replay(&mut state, &t, 1);
        assert_eq!(state, once);
        assert_eq!(state["done"], json!(["m2"]));
        assert_eq!(state["memories"][0]["id"], "native");
        assert_eq!(state["memories"][0]["pinned"], true);
        assert_eq!(state["memories"][1]["pinned"], true);
        assert_eq!(state["memories"][1]["importance"], 0.85);
        assert_eq!(state["events"][1]["seq"], 8);
        assert_eq!(state["events"][1]["payload"]["deltas"]["happiness"], 0.15);
        assert_eq!(state["events"][2]["target"], "user");
        assert_eq!(state["events"][2]["payload"]["deltas"]["trust"], -0.2);
        assert_eq!(state["beliefs"][0]["kind"], "secret");
        assert_eq!(state["goals"][0]["title"], "Return book");
        t.scope.branch_id = "longer-timeline".into();
        t.analyses[0].pinned = false;
        let mut extended = data();
        replay(&mut extended, &t, 1);
        assert_eq!(extended["memories"][1]["id"], state["memories"][1]["id"]);
        assert_eq!(extended["memories"][0]["pinned"], false);
        assert_eq!(extended["memories"][1]["pinned"], false);
    }

    #[test]
    fn forgotten_stale_foreign_and_absent_changes_are_inert() {
        let mut t = turn("m1", vec![memory()]);
        t.analyses[0].pinned = true;
        let mut state = data();
        t.analyses[0].forgotten = true;
        replay(&mut state, &t, 1);
        t.analyses[0].forgotten = false;
        t.revision = 2;
        replay(&mut state, &t, 1);
        t.revision = 1;
        let mut scope = t.scope.clone();
        scope.owner_id = "foreign".into();
        apply_manual(&mut state, &t, "Alice", &scope, "c", 1);
        t.present.clear();
        replay(&mut state, &t, 1);
        assert_eq!(state, data());
    }

    #[test]
    fn development_and_reflection_need_distinct_visible_evidence() {
        let mut state = data();
        let mut t = turn(
            "m3",
            vec![
                Change::Development {
                    trait_name: Trait::Openness,
                    delta: 4,
                },
                Change::Reflection {
                    text: "A lesson".into(),
                },
            ],
        );
        t.analyses[0].depends_on = ["m1", "m2"]
            .map(|id| Source {
                message_id: id.into(),
                revision: 1,
            })
            .to_vec();
        replay(&mut state, &t, 3);
        assert_eq!(state, data());
        replay(&mut state, &turn("m1", vec![memory()]), 1);
        replay(&mut state, &turn("m2", vec![memory()]), 2);
        replay(&mut state, &t, 3);
        assert_eq!(state["events"][1]["payload"]["evidence"], 2);
        assert_eq!(state["events"][1]["payload"]["deltas"]["openness"], 0.04);
        assert_eq!(state["memories"][3]["type"], "reflective");
    }
}
