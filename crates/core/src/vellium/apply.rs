//! Vellium 49be0c0 characterEngine/apply.ts and repository.ts projections.
//! The transaction owner supplies one authorized branch/character's visible
//! base rows with current positions, and checks message freshness before save.
use super::retrieval::{jaccard, normalize, number, text, token_set};
use chrono::{DateTime, SecondsFormat, Utc};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

fn rows(value: &Value) -> &[Value] {
    value.as_array().map(Vec::as_slice).unwrap_or_default()
}

fn position(row: &Value) -> i64 {
    row["position"].as_i64().unwrap_or_default()
}

fn project(state: &Value, table: &str, kind: &str, upto: i64) -> Vec<Value> {
    let mut events: Vec<_> = rows(&state["events"])
        .iter()
        .filter(|e| e["kind"] == kind && e["reverted"] != true && position(e) <= upto)
        .collect();
    events.sort_by_key(|e| (position(e), e["seq"].as_i64().unwrap_or_default()));
    let mut grouped: HashMap<&str, Vec<&Value>> = HashMap::new();
    for event in events {
        grouped
            .entry(text(&event["target"]))
            .or_default()
            .push(event);
    }
    let mut bases: Vec<_> = rows(&state[table])
        .iter()
        .filter(|v| position(v) <= upto)
        .collect();
    bases.sort_by(|a, b| {
        position(a)
            .cmp(&position(b))
            .then_with(|| text(&a["createdAt"]).cmp(text(&b["createdAt"])))
    });
    bases
        .into_iter()
        .map(|base| {
            let mut item = base.clone();
            let mut history = vec![];
            let mut contradictions = vec![];
            let mut confidence = number(&base["confidence"]);
            let mut priority = number(&base["priority"]);
            let mut progress: f64 = 0.;
            if kind == "belief" && base["status"] != "retracted" {
                item["status"] = json!("active");
            }
            for event in grouped.get(text(&base["id"])).into_iter().flatten() {
                let p = &event["payload"];
                let mut entry =
                    json!({"eventId":event["id"],"note":event["reason"],"at":event["createdAt"]});
                if kind == "belief" {
                    let delta = number(&p["delta"]);
                    confidence = (confidence + delta).clamp(0., 1.);
                    entry["delta"] = json!(delta);
                    if p["statement"].is_string() {
                        entry["statement"] = p["statement"].clone();
                    }
                    if !text(&p["statement"]).is_empty() {
                        item["statement"] = p["statement"].clone();
                    }
                    if p["retract"] == true {
                        item["status"] = json!("retracted");
                    }
                    if delta < 0. && !text(&p["evidence"]).is_empty() {
                        contradictions.push(&p["evidence"]);
                    }
                } else {
                    priority = (priority + number(&p["priorityDelta"])).clamp(0., 1.);
                    progress = (progress + number(&p["progressDelta"])).clamp(0., 1.);
                    if p["status"].is_string() {
                        entry["status"] = p["status"].clone();
                    }
                    if !text(&p["status"]).is_empty() {
                        item["status"] = p["status"].clone();
                    }
                    if item["status"] == "completed" {
                        progress = 1.;
                    }
                }
                history.push(entry);
            }
            if kind == "belief" {
                item["baseConfidence"] = base["confidence"].clone();
                item["confidence"] = json!(confidence);
                if confidence <= 0.05 {
                    item["status"] = json!("retracted");
                }
                item["contradictions"] = json!(contradictions);
            } else {
                item["priority"] = json!(priority);
                item["progress"] = json!(progress);
            }
            item["history"] = json!(history);
            item
        })
        .collect()
}

pub fn list_beliefs(state: &Value, upto_position: i64) -> Vec<Value> {
    project(state, "beliefs", "belief", upto_position)
}
pub fn list_goals(state: &Value, upto_position: i64) -> Vec<Value> {
    project(state, "goals", "goal", upto_position)
}

// retrievalMemoryCandidates(scope, [], 256, upto) uses four overlapping
// windows of floor(256/5) rows. Exact matches include all visible statuses.
pub(super) fn candidates(memories: &[Value], upto: i64) -> HashSet<usize> {
    let mut indices: Vec<_> = memories
        .iter()
        .enumerate()
        .filter(|(_, m)| {
            position(m) <= upto && matches!(text(&m["status"]), "active" | "contested")
        })
        .map(|(i, _)| i)
        .collect();
    let mut selected = HashSet::new();
    let prospective = |m: &Value| m["resolved"] != true && m["type"] == "prospective";
    for order in 0..4 {
        indices.sort_by(|&i, &j| {
            let (a, b) = (&memories[i], &memories[j]);
            let importance = number(&b["importance"]).total_cmp(&number(&a["importance"]));
            match order {
                0 => (b["pinned"] == true)
                    .cmp(&(a["pinned"] == true))
                    .then(importance),
                1 => prospective(b).cmp(&prospective(a)).then(importance),
                2 => importance.then(position(a).cmp(&position(b))),
                _ => position(b).cmp(&position(a)),
            }
            .then_with(|| text(&a["id"]).cmp(text(&b["id"])))
        });
        selected.extend(indices.iter().take(256 / 5).copied());
    }
    selected
}

pub(super) fn content_hash(content: &str) -> String {
    Sha256::digest(normalize(content))
        .iter()
        .fold(String::with_capacity(64), |mut s, b| {
            use std::fmt::Write;
            let _ = write!(s, "{b:02x}");
            s
        })
}

pub(super) fn new_id(
    p: &Value,
    character: &str,
    table: &str,
    anchor: &str,
    index: usize,
) -> String {
    if let Some(seed) = p["idSeed"].as_str() {
        let name = json!([
            seed,
            p["chatId"],
            p["branchId"],
            character,
            table,
            anchor,
            index
        ]);
        let digest = Sha256::digest(name.to_string());
        let mut bytes = [0; 16];
        bytes.copy_from_slice(&digest[..16]);
        bytes[6] = (bytes[6] & 0x0f) | 0x80;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        Uuid::from_bytes(bytes).to_string()
    } else {
        Uuid::new_v4().to_string()
    }
}

struct Batch<'a> {
    params: &'a Value,
    character: &'a str,
    now: String,
    pending: HashMap<&'a str, i64>,
    keys: HashSet<String>,
    seq: u64,
    events: Vec<Value>,
}

impl Batch<'_> {
    fn base(&self, table: &str, anchor: &str, index: usize) -> Value {
        let p = self.params;
        let id = new_id(p, self.character, table, anchor, index);
        json!({"id":id,"characterId":self.character,"chatId":p["chatId"],"branchId":p["branchId"],
            "anchorMessageId":anchor,"position":self.pending[anchor],"createdAt":self.now})
    }

    fn event(
        &mut self,
        item: &Value,
        suffix: &str,
        kind: &str,
        target: &str,
        payload: Value,
        reason: &str,
    ) -> bool {
        let anchor = text(&item["anchorMessageId"]);
        if !self.pending.contains_key(anchor) {
            return false;
        }
        let key = format!("{anchor}:{}:{suffix}", self.character);
        if !self.keys.insert(key.clone()) {
            return false;
        }
        let mut row = self.base(suffix, anchor, 0);
        self.seq += 1;
        let mut units = 0;
        let reason: String = reason
            .chars()
            .take_while(|c| {
                units += c.len_utf16();
                units <= 400
            })
            .collect();
        row["seq"] = json!(self.seq);
        row["reverted"] = json!(false);
        row["idempotencyKey"] = json!(key);
        row["kind"] = json!(kind);
        row["target"] = json!(target);
        row["payload"] = payload;
        row["reason"] = json!(reason);
        row["importance"] = json!(number(&item["importance"]));
        self.events.push(row);
        true
    }

    fn updates(&mut self, c: &Value, table: &str) {
        for (i, item) in rows(&c[table]).iter().enumerate() {
            let deltas = &item["deltas"];
            if matches!(table, "emotions" | "relationships")
                && deltas.as_object().is_none_or(|d| d.is_empty())
            {
                continue;
            }
            match table {
                "emotions" => {
                    self.event(item,&format!("emotion:{i}"),"emotion","",
                        json!({"deltas":deltas,"intensity":item["intensity"],"tags":item["tags"],"source":item["causeKey"]}),text(&item["reason"]));
                }
                "relationships" => {
                    let target = text(&item["targetKey"]);
                    self.event(item,&format!("rel:{target}:{i}"),"relationship",target,
                        json!({"target":target,"name":item["targetName"],"deltas":deltas,"interpretation":item["interpretation"]}),text(&item["interpretation"]));
                }
                "beliefUpdates" => {
                    let target = text(&item["beliefId"]);
                    let mut payload = json!({"delta":item["delta"],"evidence":item["evidence"],"retract":item["retract"]});
                    if item["statement"].is_string() {
                        payload["statement"] = item["statement"].clone();
                    }
                    let evidence = text(&item["evidence"]);
                    self.event(
                        item,
                        &format!("belief:{target}:{i}"),
                        "belief",
                        target,
                        payload,
                        if evidence.is_empty() {
                            "New evidence"
                        } else {
                            evidence
                        },
                    );
                }
                "goalUpdates" => {
                    let target = text(&item["goalId"]);
                    let mut payload = json!({"priorityDelta":item["priorityDelta"],"progressDelta":item["progressDelta"]});
                    if item["status"].is_string() {
                        payload["status"] = item["status"].clone();
                    }
                    self.event(
                        item,
                        &format!("goal:{target}:{i}"),
                        "goal",
                        target,
                        payload,
                        text(&item["note"]),
                    );
                }
                _ => unreachable!(),
            }
        }
    }
    fn insert(&self, table: &str, item: &Value, index: usize) -> Value {
        let mut row = self.base(table, text(&item["anchorMessageId"]), index);
        row["updatedAt"] = json!(self.now);
        row["status"] = json!("active");
        let fields: &[&str] = match table {
            "memories" => {
                row["origin"] = json!("analysis");
                row["contentHash"] = json!(content_hash(text(&item["content"])));
                row["sceneLabel"] = json!(text(&self.params["analysis"]["scene"]));
                row["sourceMemoryIds"] = json!([]);
                row["pinned"] = json!(false);
                row["resolved"] = json!(false);
                row["recallCount"] = json!(0);
                row["lastRecalledAt"] = Value::Null;
                row["consolidatedInto"] = Value::Null;
                &[
                    "type",
                    "content",
                    "importance",
                    "emotionalImpact",
                    "confidence",
                    "entities",
                    "tags",
                    "sourceMessageIds",
                    "contradicts",
                ]
            }
            "beliefs" => {
                row["truth"] = json!("unknown");
                &[
                    "subject",
                    "statement",
                    "kind",
                    "confidence",
                    "source",
                    "entities",
                ]
            }
            "goals" => &[
                "title",
                "description",
                "kind",
                "horizon",
                "priority",
                "completionCriteria",
            ],
            _ => unreachable!(),
        };
        for &field in fields {
            row[field] = item[field].clone();
        }
        row
    }
}

fn timestamp(now: &Value) -> Result<String, String> {
    if let Some(iso) = now.as_str() {
        return Ok(iso.to_owned());
    }
    let date = if let Some(ms) = now.as_i64() {
        DateTime::<Utc>::from_timestamp_millis(ms).ok_or("invalid date")?
    } else {
        let elapsed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_err(|err| err.to_string())?;
        DateTime::<Utc>::from_timestamp(elapsed.as_secs() as i64, elapsed.subsec_nanos())
            .ok_or("invalid clock")?
    };
    Ok(date.to_rfc3339_opts(SecondsFormat::Millis, true))
}

#[derive(Default, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct Counts {
    memories: usize,
    events: usize,
    beliefs: usize,
    goals: usize,
    duplicates_skipped: usize,
    max_importance: f64,
}

fn memories(
    batch: &Batch<'_>,
    state: &Value,
    c: &Value,
    upto: i64,
    counts: &mut Counts,
) -> Vec<Value> {
    let mut incoming: Vec<_> = rows(&c["memories"])
        .iter()
        .enumerate()
        .filter(|(_, m)| batch.pending.contains_key(text(&m["anchorMessageId"])))
        .collect();
    if incoming.is_empty() {
        return vec![];
    }
    incoming.sort_by_key(|(_, m)| batch.pending[text(&m["anchorMessageId"])]);
    let existing = rows(&state["memories"]);
    let mut words: Vec<_> = candidates(existing, upto)
        .into_iter()
        .map(|i| {
            let m = &existing[i];
            (
                position(m),
                text(&m["type"]),
                token_set(text(&m["content"])),
            )
        })
        .collect();
    let mut exact = HashMap::new();
    for m in existing {
        let normalized = normalize(text(&m["content"]));
        let min = exact.entry(normalized).or_insert(position(m));
        *min = (*min).min(position(m));
    }
    let mut created = vec![];
    for (i, m) in incoming {
        let pos = batch.pending[text(&m["anchorMessageId"])];
        let content = text(&m["content"]);
        let normalized = normalize(content);
        let kind = text(&m["type"]);
        let tokens = token_set(content);
        if exact.get(&normalized).is_some_and(|&at| at <= pos)
            || words
                .iter()
                .any(|(at, ty, set)| *at <= pos && *ty == kind && jaccard(set, &tokens) >= 0.75)
        {
            counts.duplicates_skipped += 1;
            continue;
        }
        exact.insert(normalized, pos);
        words.push((pos, kind, tokens));
        created.push(batch.insert("memories", m, i));
        counts.max_importance = counts.max_importance.max(number(&m["importance"]));
    }
    counts.memories = created.len();
    created
}

/// Apply normalized output atomically. `done` contains accepted message IDs.
/// `idSeed` optionally makes generated IDs repeatable for durable replay.
pub fn commit_analysis(state: &mut Value, params: &Value) -> Result<Value, String> {
    let mut counts = Counts::default();
    for table in ["events", "memories", "beliefs", "goals", "done"] {
        if !state[table].is_array() {
            return Err(format!("invalid state: {table}"));
        }
    }
    let analysis = &params["analysis"];
    let messages = params["messages"].as_array().ok_or("invalid messages")?;
    let characters = analysis["characters"]
        .as_array()
        .ok_or("invalid analysis")?;
    let [id] = rows(&params["analyzedCharacterIds"]) else {
        return Err("expected one character".into());
    };
    let character = id
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("invalid character")?;
    if characters.len() > 1
        || characters.iter().any(|c| c["characterId"] != character)
        || params["isCurrent"] == false
    {
        return Err("stale or mismatched analysis".into());
    }
    let done: HashSet<_> = rows(&state["done"]).iter().map(text).collect();
    let mut pending = HashMap::new();
    let mut completed = vec![];
    for m in messages {
        let id = m["id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("invalid message id")?;
        let pos = m["position"].as_i64().ok_or("invalid message position")?;
        if !done.contains(id) && pending.insert(id, pos).is_none() {
            completed.push(json!(id));
        }
    }
    if pending.is_empty() {
        return Ok(json!(counts));
    }
    let events = rows(&state["events"]);
    let mut batch = Batch {
        params,
        character,
        now: timestamp(&params["now"])?,
        pending,
        keys: events
            .iter()
            .map(|e| text(&e["idempotencyKey"]).to_owned())
            .collect(),
        seq: events
            .iter()
            .filter_map(|e| e["seq"].as_u64())
            .max()
            .unwrap_or_default(),
        events: vec![],
    };
    let before = messages.first().map_or(0, position);
    let last = messages.last().ok_or("missing message")?;
    let mut created_memories = vec![];
    let mut created_beliefs = vec![];
    let mut created_goals = vec![];
    if let Some(c) = characters.first().filter(|c| c["perceived"] == true) {
        created_memories = memories(&batch, state, c, position(last), &mut counts);
        batch.updates(c, "emotions");
        batch.updates(c, "relationships");
        let mut beliefs: Vec<_> = list_beliefs(state, before)
            .into_iter()
            .filter(|b| b["status"] == "active")
            .map(|b| {
                (
                    token_set(text(&b["statement"])),
                    b["id"].clone(),
                    b["anchorMessageId"].clone(),
                )
            })
            .collect();
        for (i, b) in rows(&c["beliefs"]).iter().enumerate() {
            if !batch.pending.contains_key(text(&b["anchorMessageId"])) {
                continue;
            }
            let words = token_set(text(&b["statement"]));
            if let Some((_, target, anchor)) = beliefs
                .iter()
                .find(|(prior, _, _)| jaccard(prior, &words) >= 0.7)
            {
                if anchor == &b["anchorMessageId"] {
                    counts.duplicates_skipped += 1;
                } else {
                    let target = text(target);
                    batch.event(
                        b,
                        &format!("belief-confirm:{target}"),
                        "belief",
                        target,
                        json!({"delta":0.08,"evidence":"confirmed again"}),
                        "Confirmed again",
                    );
                }
                continue;
            }
            let row = batch.insert("beliefs", b, i);
            beliefs.push((words, row["id"].clone(), row["anchorMessageId"].clone()));
            created_beliefs.push(row);
        }
        batch.updates(c, "beliefUpdates");
        let mut goals: Vec<_> = list_goals(state, before)
            .into_iter()
            .filter(|g| g["status"] == "active")
            .map(|g| token_set(text(&g["title"])))
            .collect();
        for (i, g) in rows(&c["goals"]).iter().enumerate() {
            if !batch.pending.contains_key(text(&g["anchorMessageId"])) {
                continue;
            }
            let words = token_set(text(&g["title"]));
            if goals.iter().any(|prior| jaccard(prior, &words) >= 0.6) {
                counts.duplicates_skipped += 1;
                continue;
            }
            goals.push(words);
            created_goals.push(batch.insert("goals", g, i));
        }
        batch.updates(c, "goalUpdates");
    }
    counts.beliefs = created_beliefs.len();
    counts.goals = created_goals.len();
    counts.events = batch.events.len();
    // Time advances even for absent characters and is excluded from the event count.
    let minutes = number(&analysis["storyMinutes"]);
    if minutes > 0. {
        let suffix = format!("time:{}", &content_hash(&minutes.to_string())[..12]);
        batch.event(
            &json!({"anchorMessageId":last["id"]}),
            &suffix,
            "time",
            "",
            json!({"minutes":analysis["storyMinutes"]}),
            "Story time passed",
        );
    }
    for (table, items) in [
        ("memories", created_memories),
        ("events", batch.events),
        ("beliefs", created_beliefs),
        ("goals", created_goals),
        ("done", completed),
    ] {
        if let Some(array) = state[table].as_array_mut() {
            array.extend(items);
        }
    }
    Ok(json!(counts))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn empty() -> Value {
        json!({"events":[],"memories":[],"beliefs":[],"goals":[],"done":[]})
    }

    fn params() -> Value {
        json!({
            "chatId":"chat","branchId":"branch","analyzedCharacterIds":["c"],
            "messages":[{"id":"a","position":1},{"id":"b","position":2}],
            "idSeed":"test","now":0,
            "analysis":{"characters":[{"characterId":"c","perceived":true}],"scene":"home","storyMinutes":0}
        })
    }

    #[test]
    fn overlapping_batches_and_retry_preserve_event_identity() -> Result<(), String> {
        let mut state = empty();
        let mut p = params();
        let emotion = |id: &str| json!({"anchorMessageId":id,"deltas":{"happiness":0.2},"intensity":0.5,"tags":[],"causeKey":"user"});
        p["analysis"]["characters"][0]["emotions"] = json!([emotion("b")]);
        assert_eq!(commit_analysis(&mut state, &p)?["events"], 1);
        p["messages"] = json!([{"id":"a","position":1},{"id":"b","position":2},{"id":"c","position":3},{"id":"d","position":4}]);
        p["analysis"]["characters"][0]["emotions"] = json!([emotion("d"), emotion("b")]);
        assert_eq!(commit_analysis(&mut state, &p)?["events"], 1);
        assert_eq!(state["events"][0]["idempotencyKey"], "b:c:emotion:0");
        assert_eq!(state["events"][1]["idempotencyKey"], "d:c:emotion:0");
        let accepted = state.clone();
        assert_eq!(commit_analysis(&mut state, &p)?["events"], 0);
        assert_eq!(state, accepted);
        state["done"] = json!(["a", "b", "c"]);
        assert_eq!(commit_analysis(&mut state, &p)?["events"], 0);
        assert_eq!(state, accepted);
        Ok(())
    }

    #[test]
    fn time_advances_for_absent_character_without_counting_an_event() -> Result<(), String> {
        let mut state = empty();
        let mut p = params();
        p["analysis"]["storyMinutes"] = json!(10.0);
        p["analysis"]["characters"][0]["perceived"] = json!(false);
        p["analysis"]["characters"][0]["goals"] = json!([{"anchorMessageId":"a","title":"unseen"}]);
        assert_eq!(commit_analysis(&mut state, &p)?["events"], 0);
        assert_eq!(state["goals"], json!([]));
        assert_eq!(
            state["events"][0]["idempotencyKey"],
            "b:c:time:4a44dc153642"
        );
        assert_eq!(state["events"][0]["createdAt"], "1970-01-01T00:00:00.000Z");
        let mut replay = empty();
        commit_analysis(&mut replay, &p)?;
        assert_eq!(state, replay);
        p["analysis"]["characters"][0]["characterId"] = json!("x");
        assert!(commit_analysis(&mut state, &p).is_err());
        assert_eq!(state, replay);
        Ok(())
    }

    #[test]
    fn exact_and_approximate_dedup_respect_type_position_and_status() -> Result<(), String> {
        let mut state = empty();
        state["memories"] = json!([
            {"id":"old","position":0,"status":"archived","content":"  Old  NAME  "},
            {"id":"future","position":3,"status":"active","content":"hidden gold key"}
        ]);
        let mut p = params();
        let memory = |id: &str, s: &str, kind: &str, importance: f64| json!({"type":kind,"content":s,"importance":importance,"anchorMessageId":id});
        p["analysis"]["characters"][0]["memories"] = json!([
            memory("b", "hidden gold key today", "semantic", 0.9),
            memory("a", "hidden gold key", "semantic", 0.6),
            memory("b", "hidden gold key today", "social", 0.7),
            memory("a", "old name", "social", 1.0),
            memory("b", "HIDDEN GOLD KEY", "social", 1.0)
        ]);
        let counts = commit_analysis(&mut state, &p)?;
        assert_eq!(counts["memories"], 2);
        assert_eq!(counts["duplicatesSkipped"], 3);
        assert_eq!(counts["maxImportance"], 0.7);
        assert_eq!(state["memories"][2]["sceneLabel"], "home");
        assert_eq!(state["memories"][2]["anchorMessageId"], "a");
        Ok(())
    }

    #[test]
    fn repeated_claims_reinforce_once_and_updates_fold_without_mutating_bases() -> Result<(), String>
    {
        let mut state = empty();
        state["beliefs"] = json!([{"id":"old","confidence":0.6,"status":"active","position":0,"statement":"sky turns green"}]);
        state["goals"] = json!([{"id":"g","position":0,"priority":0.5,"status":"active","title":"escape castle"}]);
        let mut p = params();
        let c = &mut p["analysis"]["characters"][0];
        let belief = |id: &str| json!({"anchorMessageId":id,"statement":"rain falls tonight","confidence":0.5});
        c["beliefs"] = json!([belief("a"), belief("a"), belief("b"), belief("b")]);
        c["beliefUpdates"] = json!([{"anchorMessageId":"b","beliefId":"old","delta":-0.6,"statement":"sky turns blue","evidence":"observed","retract":false}]);
        c["goals"] = json!([{"anchorMessageId":"a","title":"escape castle today"}]);
        c["goalUpdates"] = json!([{"anchorMessageId":"b","goalId":"g","priorityDelta":0.9,"progressDelta":0.1,"status":"completed","note":"safe"}]);
        c["relationships"] = json!([{"anchorMessageId":"a","deltas":{}},{"anchorMessageId":"b","targetKey":"user","deltas":{"trust":0.2},"interpretation":"kind"}]);
        let counts = commit_analysis(&mut state, &p)?;
        assert_eq!(counts["beliefs"], 1);
        assert_eq!(counts["events"], 4);
        assert_eq!(counts["duplicatesSkipped"], 2);
        assert_eq!(state["events"][0]["idempotencyKey"], "b:c:rel:user:1");
        assert_eq!(list_beliefs(&state, 1)[0]["status"], "active");
        let beliefs = list_beliefs(&state, 2);
        assert_eq!(beliefs[0]["status"], "retracted");
        assert_eq!(beliefs[0]["contradictions"], json!(["observed"]));
        assert_eq!(beliefs[0]["statement"], "sky turns blue");
        assert_eq!(beliefs[1]["history"][0]["delta"], 0.08);
        assert_eq!(state["beliefs"][0]["statement"], "sky turns green");
        let goals = list_goals(&state, 2);
        assert_eq!(goals[0]["priority"], 1.0);
        assert_eq!(goals[0]["progress"], 1.0);
        state["events"][3]["reverted"] = json!(true);
        assert_eq!(list_goals(&state, 2)[0]["status"], "active");
        Ok(())
    }
}
