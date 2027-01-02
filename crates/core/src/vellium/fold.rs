//! Vellium 49be0c0 characterEngine/stateFold.ts. The repository boundary
//! resolves scoped visibility before folding accepted story positions.
//! Decay beyond the last event is never cached.
use super::{
    emotions as e, personality as p,
    settings::{finite_number, js_string, trim_js},
};
use crate::character::Scope;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashMap;

const SNAPSHOT_SETTLE_WINDOW: i64 = 12;
const SNAPSHOT_MIN_EVENTS: usize = 25;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FoldState {
    emotions: Value,
    // Preserve first encounter order even across a JSONB snapshot round trip.
    relationships: Vec<p::RelationshipRecord>,
    pressure: p::TraitVector,
    notes: Vec<Value>,
    pub position: i64,
    event_count: u64,
}

struct Context<'a> {
    emotions: bool,
    relationships: bool,
    development: bool,
    emotion_ctx: Value,
    rel: p::RelationshipContext,
    frozen: Vec<String>,
    locked: Vec<&'a str>,
    max_drift: f64,
    messages_per_hour: f64,
}

fn strings(value: &Value) -> impl Iterator<Item = &str> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
}

fn first_text(values: &[&Value]) -> String {
    for &value in values {
        match value {
            Value::Null | Value::Bool(false) => continue,
            Value::String(s) if s.is_empty() => continue,
            Value::Number(n) if n.as_f64() == Some(0.0) => continue,
            _ => return js_string(value),
        }
    }
    String::new()
}

impl<'a> Context<'a> {
    fn new(options: &'a Value) -> Self {
        let profile = &options["profile"];
        let engine = &options["engine"];
        let source = if options["subsystems"].is_null() {
            &engine["subsystems"]
        } else {
            &options["subsystems"]
        };
        let enabled = |key: &str| {
            engine["enabled"] == true && source[key] == true && engine["subsystems"][key] == true
        };
        let frozen: Vec<_> = strings(&options["frozen"]).map(str::to_owned).collect();
        Self {
            emotions: enabled("emotions"),
            relationships: enabled("relationships"),
            development: enabled("development"),
            emotion_ctx: json!({
                "sensitivity":e::derive_sensitivity(&profile["traits"], &profile["sensitivity"]),
                "globalSensitivity":engine["emotionSensitivity"],
                "inertia":profile["inertia"],
                "thinSkin":profile["thinSkin"],
                "frozen":frozen,
            }),
            rel: p::RelationshipContext {
                traits: p::normalize_traits(&profile["traits"], p::DEFAULT_TRAITS),
                forgiveness: profile["forgiveness"].as_f64().unwrap_or(0.5),
                thin_skin: profile["thinSkin"].as_f64().unwrap_or(0.5),
                frozen: frozen.iter().cloned().collect(),
            },
            frozen,
            locked: strings(&profile["lockedTraits"]).collect(),
            max_drift: engine["maxTraitDrift"]
                .as_f64()
                .unwrap_or(p::MAX_TRAIT_DRIFT),
            messages_per_hour: engine["messagesPerStoryHour"].as_f64().unwrap_or(4.0),
        }
    }

    fn initial(&self, id: &str, options: &Value) -> Value {
        FoldState::fresh(&options["profile"]).project(id, &options["name"], self, "full")
    }

    fn enabled(&self) -> bool {
        self.emotions || self.relationships || self.development
    }

    fn accepts(&self, kind: &str) -> bool {
        match kind {
            "time" => self.emotions || self.relationships,
            "emotion" | "manual_emotion" => self.emotions,
            "relationship" | "manual_relationship" => self.relationships,
            "trait" | "manual_trait" | "trait_note" => self.development,
            _ => false,
        }
    }
}

impl FoldState {
    fn fresh(profile: &Value) -> Self {
        Self {
            emotions: e::initial_emotion_state(&e::derive_baseline(
                &profile["traits"],
                &profile["baseline"],
            )),
            relationships: Vec::new(),
            pressure: p::zero_traits(),
            notes: Vec::new(),
            position: 0,
            event_count: 0,
        }
    }

    fn decay(&mut self, dt: f64, ctx: &Context<'_>) {
        if !dt.is_finite() || dt <= 0.0 {
            return;
        }
        if ctx.relationships {
            for record in &mut self.relationships {
                *record = p::decay_relationship(record, dt, &ctx.rel);
            }
        }
        if ctx.emotions {
            self.emotions = e::decay_emotions(&self.emotions, dt, &ctx.frozen);
        }
    }

    fn apply(&mut self, kind: &str, event: &Value, ctx: &Context<'_>) {
        let payload = &event["payload"];
        match kind {
            "emotion" => {
                let mut context = ctx.emotion_ctx.clone();
                let source = payload["source"].as_str().unwrap_or_default();
                context["relationship"] = json!(
                    self.relationships
                        .iter()
                        .find(|r| r.target == source)
                        .map(p::effective_relationship)
                );
                let intensity = if payload["intensity"].is_null() {
                    0.5
                } else {
                    finite_number(&payload["intensity"]).unwrap_or_default()
                };
                let tags: Vec<_> = payload["tags"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .map(js_string)
                    .collect();
                let input = json!({"intensity":intensity,"tags":tags,"deltas":payload["deltas"]});
                self.emotions =
                    e::apply_emotion_event(&self.emotions, &input, &context)["state"].take();
            }
            "manual_emotion" => {
                self.emotions = e::set_emotion_values(&self.emotions, &payload["values"])
            }
            "relationship" | "manual_relationship" => {
                let target = first_text(&[&event["target"], &payload["target"]]);
                let target = trim_js(&target);
                if target.is_empty() {
                    return;
                }
                let index = self
                    .relationships
                    .iter()
                    .position(|r| r.target == target)
                    .unwrap_or_else(|| {
                        self.relationships
                            .push(p::new_relationship(target, target, &Value::Null));
                        self.relationships.len() - 1
                    });
                let record = &mut self.relationships[index];
                let name = first_text(&[&payload["name"]]);
                if !name.is_empty() {
                    record.name = name;
                }
                *record = if kind == "manual_relationship" {
                    p::set_relationship_values(record, &payload["values"])
                } else {
                    let importance = event["importance"]
                        .as_f64()
                        .filter(|v| *v != 0.0)
                        .or_else(|| finite_number(&payload["importance"]).filter(|v| *v != 0.0))
                        .unwrap_or(0.5);
                    let interpretation =
                        first_text(&[&payload["interpretation"], &event["reason"]]);
                    p::apply_relationship_event(
                        record,
                        &payload["deltas"],
                        importance,
                        &interpretation,
                        &ctx.rel,
                    )
                };
            }
            "manual_trait" => {
                for &key in p::CE_TRAITS {
                    if ctx.locked.contains(&key) {
                        continue;
                    }
                    if let Some(value) = payload["values"][key].as_f64() {
                        self.pressure.set(
                            key,
                            (value - ctx.rel.traits.get(key)).clamp(-ctx.max_drift, ctx.max_drift),
                        );
                    }
                }
            }
            "trait" => {
                if payload["evidence"]
                    .as_f64()
                    .is_none_or(|n| n < p::MIN_TRAIT_EVIDENCE as f64)
                {
                    return;
                }
                let mut locked = ctx.locked.clone();
                locked.extend(ctx.frozen.iter().filter_map(|s| s.strip_prefix("trait.")));
                let rate = payload["rate"].as_f64().unwrap_or(1.0).clamp(0.0, 2.0);
                self.pressure = p::accumulate_trait_pressure(
                    self.pressure,
                    &payload["deltas"],
                    &locked,
                    rate,
                    ctx.max_drift,
                );
            }
            "trait_note" => {
                let text = first_text(&[&payload["note"], &event["reason"]]);
                let note =
                    String::from_utf16_lossy(&text.encode_utf16().take(300).collect::<Vec<_>>());
                self.notes
                    .push(json!({"eventId":event["id"],"note":note,"at":event["createdAt"]}));
                self.notes.drain(..self.notes.len().saturating_sub(20));
            }
            "time" => {
                let minutes = payload["minutes"]
                    .as_f64()
                    .unwrap_or_default()
                    .clamp(0.0, 60.0 * 24.0 * 365.0);
                self.decay(minutes / 60.0 * ctx.messages_per_hour, ctx);
            }
            _ => {}
        }
    }

    fn project(mut self, id: &str, name: &Value, ctx: &Context<'_>, origin: &str) -> Value {
        // Object.values enumerates canonical JS array indices before other keys.
        self.relationships.sort_by_key(|r| {
            r.target
                .parse::<u32>()
                .ok()
                .filter(|n| n.to_string() == r.target)
                .unwrap_or(u32::MAX)
        });
        let relationships: Vec<_> = self
            .relationships
            .iter()
            .map(|r| {
                json!({
                    "target":r.target,"targetName":r.name,"stable":r.stable,"momentary":r.momentary,
                    "effective":p::effective_relationship(r),"interactions":r.interactions,
                    "lastInterpretation":r.last_interpretation
                })
            })
            .collect();
        let drift = p::trait_drift(self.pressure, &ctx.locked, ctx.max_drift);
        for note in &mut self.notes {
            note["reverted"] = false.into();
        }
        json!({
            "characterId":id,"name":name,"emotions":self.emotions,"relationships":relationships,
            "development":{"base":ctx.rel.traits,"drift":drift,"effective":p::effective_traits(ctx.rel.traits,drift),
                "pressure":self.pressure,"notes":self.notes},
            "moodSummary":e::describe_emotion_state(&self.emotions),"eventCount":self.event_count,"computedFrom":origin
        })
    }
}

/// Owner and branch come from an authorized projection. The speaker is part
/// of every query, even when the repository stores several speakers together.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FoldScope<'a> {
    pub branch: &'a Scope,
    pub character_id: &'a str,
}

/// The store must validate a cached prefix against the scope, current config
/// and visible event fingerprint before returning it. A fresh replay has none.
pub trait FoldRepository {
    fn accepted_tail(&mut self, scope: FoldScope<'_>) -> i64;
    fn validated_snapshot(
        &mut self,
        scope: FoldScope<'_>,
        options: &Value,
        upto: i64,
    ) -> Option<FoldState>;
    fn visible_events(&mut self, scope: FoldScope<'_>, after: Option<i64>, upto: i64)
    -> Vec<Value>;
    fn put_snapshot(&mut self, scope: FoldScope<'_>, options: &Value, state: FoldState);
}

fn limit_tail(options: &Value, tail: i64) -> i64 {
    options["uptoPosition"]
        .as_i64()
        .map_or(tail, |n| tail.min(n.max(0)))
}

/// Query only after both master and subsystem gates. For historical analysis
/// the repository itself sees the bounded prefix, not just the numerical fold.
pub fn fold_from_repository(
    scope: FoldScope<'_>,
    options: &Value,
    repository: &mut impl FoldRepository,
) -> Value {
    let ctx = Context::new(options);
    if !ctx.enabled() {
        return ctx.initial(scope.character_id, options);
    }
    let tail = limit_tail(options, repository.accepted_tail(scope));
    let snapshot = repository
        .validated_snapshot(scope, options, tail)
        .filter(|s| s.position <= tail);
    let events = repository.visible_events(scope, snapshot.as_ref().map(|s| s.position), tail);
    let (state, captured) = fold_events(scope.character_id, options, &events, tail, snapshot, &ctx);
    if let Some(prefix) = captured {
        repository.put_snapshot(scope, options, prefix);
    }
    state
}

/// Runtime events are reconstructed from accepted observations, not loaded
/// from a trusted prefix cache. The caller owns persistence of the new prefix.
struct Replay<'a> {
    accepted: &'a [&'a str],
    events: &'a [Value],
    captured: Option<FoldState>,
}

impl FoldRepository for Replay<'_> {
    fn accepted_tail(&mut self, _scope: FoldScope<'_>) -> i64 {
        // The projection has already resolved attendance for this speaker.
        self.accepted.len() as i64
    }
    fn validated_snapshot(
        &mut self,
        _scope: FoldScope<'_>,
        _options: &Value,
        _upto: i64,
    ) -> Option<FoldState> {
        // A projection replay always starts from the source ledger, never
        // from a separately cached display projection.
        None
    }
    fn visible_events(
        &mut self,
        scope: FoldScope<'_>,
        after: Option<i64>,
        upto: i64,
    ) -> Vec<Value> {
        // As in repository.ts EVENT_SELECT, an anchor's current accepted
        // position takes priority over the position recorded at analysis time.
        let positions: HashMap<_, _> = self
            .accepted
            .iter()
            .take(upto as usize)
            .enumerate()
            .map(|(index, id)| (*id, index as i64 + 1))
            .collect();
        let mut rows: Vec<_> = self
            .events
            .iter()
            .filter_map(|event| {
                if event["chatId"] != scope.branch.conversation_id
                    || event["branchId"] != scope.branch.branch_id
                    || event["characterId"] != scope.character_id
                    || event["reverted"] == true
                    || event["reverted"] == 1
                {
                    return None;
                }
                let position = match &event["anchorMessageId"] {
                    Value::Null => event["position"].as_i64()?,
                    Value::String(id) => *positions.get(id.as_str())?,
                    _ => return None,
                };
                if position > upto || after.is_some_and(|n| position <= n) {
                    return None;
                }
                let mut row = event.clone();
                row["position"] = json!(position);
                Some(row)
            })
            .collect();
        rows.sort_by_key(|v| (v["position"].as_i64(), v["seq"].as_i64()));
        rows
    }
    fn put_snapshot(&mut self, _scope: FoldScope<'_>, _options: &Value, state: FoldState) {
        self.captured = Some(state);
    }
}

/// Both slices must belong to the same authorized transcript projection.
/// Rebind validated historical batches to this branch before calling.
pub fn fold_replay(
    scope: &Scope,
    character_id: &str,
    options: &Value,
    accepted: &[&str],
    events: &[Value],
) -> (Value, Option<FoldState>) {
    let mut replay = Replay {
        accepted,
        events,
        captured: None,
    };
    let state = fold_from_repository(
        FoldScope {
            branch: scope,
            character_id,
        },
        options,
        &mut replay,
    );
    (state, replay.captured)
}

/// Options contain a normalized profile and engine. Supply only a validated
/// prefix. The second result is an optional new prefix for the snapshot store.
pub fn compute_character_state(
    character_id: &str,
    options: &Value,
    events: &[Value],
    tail_position: i64,
    snapshot: Option<FoldState>,
) -> (Value, Option<FoldState>) {
    let ctx = Context::new(options);
    if !ctx.enabled() {
        return (ctx.initial(character_id, options), None);
    }
    let tail = limit_tail(options, tail_position);
    fold_events(
        character_id,
        options,
        events,
        tail,
        snapshot.filter(|s| s.position <= tail),
        &ctx,
    )
}

fn fold_events(
    character_id: &str,
    options: &Value,
    events: &[Value],
    tail: i64,
    snapshot: Option<FoldState>,
    ctx: &Context<'_>,
) -> (Value, Option<FoldState>) {
    let fresh = || FoldState::fresh(&options["profile"]);
    let can_capture = options["uptoPosition"].as_i64().is_none();
    let settle = tail.saturating_sub(SNAPSHOT_SETTLE_WINDOW);

    let after = snapshot.as_ref().map(|s| s.position);
    let origin = if after.is_some() { "snapshot" } else { "full" };
    let mut state = snapshot.unwrap_or_else(fresh);
    let mut captured = None;
    let mut since = 0;
    for event in events {
        let kind = event["kind"].as_str().unwrap_or_default();
        let Some(position) = event["position"].as_i64() else {
            continue;
        };
        if position > tail
            || after.is_some_and(|p| position <= p)
            || event["reverted"] == true
            || !ctx.accepts(kind)
        {
            continue;
        }
        if can_capture && captured.is_none() && position > settle && since >= SNAPSHOT_MIN_EVENTS {
            captured = Some(state.clone());
        }
        state.decay(position.saturating_sub(state.position) as f64, ctx);
        state.apply(kind, event, ctx);
        state.position = state.position.max(position);
        state.event_count += 1;
        since += 1;
    }
    if can_capture && captured.is_none() && since >= SNAPSHOT_MIN_EVENTS && state.position <= settle
    {
        captured = Some(state.clone());
    }
    state.decay(tail.saturating_sub(state.position) as f64, ctx);
    if let Some(hours) = options["realTimeHours"].as_f64().filter(|n| *n > 0.0) {
        state.decay(hours * ctx.messages_per_hour, ctx);
    }
    (
        state.project(character_id, &options["name"], ctx, origin),
        captured.filter(|s| s.position > 0),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::vellium::settings::{normalize_profile, normalize_settings};

    fn options() -> Value {
        json!({
            "profile":normalize_profile("a",&json!({"lockedTraits":["agreeableness"]}),None),
            "engine":normalize_settings(&json!({"enabled":true,"subsystems":{"development":true}})),
            "name":"A","frozen":["trait.openness"]
        })
    }

    #[test]
    fn refold_replaces_edited_deleted_and_forked_history() {
        let options = options();
        let fold = |events: &[Value]| compute_character_state("a", &options, events, 1, None).0;
        let mut events = vec![
            json!({"kind":"manual_emotion","position":1,"payload":{"values":{"anger":0.9}}}),
            json!({"kind":"manual_relationship","position":1,"target":" B ","payload":{"values":{"trust":0.7}}}),
        ];
        let original = fold(&events);
        let mut fork = events.clone();
        events[0]["payload"]["values"]["anger"] = json!(0.2);
        events.pop();
        let edited = fold(&events);
        assert_eq!(edited["emotions"]["values"]["anger"], 0.2);
        assert_eq!(edited["relationships"], json!([]));
        fork[0]["reverted"] = true.into();
        let branch = fold(&fork);
        assert_eq!(branch["eventCount"], 1);
        assert_eq!(branch["relationships"][0]["target"], "B");
        assert_eq!(branch["emotions"], fold(&[])["emotions"]);
        assert_eq!(original["emotions"]["values"]["anger"], 0.9);
    }

    #[test]
    fn manual_and_automatic_trait_rules_and_history_cutoff() {
        let mut options = options();
        options["uptoPosition"] = json!(2);
        let events = [
            json!({"kind":"manual_trait","position":1,"payload":{"values":{"openness":0.625,"agreeableness":0.1}}}),
            json!({"kind":"trait","position":1,"payload":{"deltas":{"neuroticism":0.1},"evidence":"2"}}),
            json!({"kind":"trait","position":2,"payload":{"deltas":{"openness":-0.1,"agreeableness":0.2,"neuroticism":0.1},"evidence":2,"rate":3}}),
            json!({"kind":"trait_note","position":3,"reason":"future"}),
        ];
        let (state, _) = compute_character_state("a", &options, &events, 10, None);
        assert_eq!(state["eventCount"], 3);
        let pressure = &state["development"]["pressure"];
        assert_eq!(pressure["openness"], 0.125);
        assert_eq!(pressure["agreeableness"], 0.0);
        assert_eq!(pressure["neuroticism"], 0.1);
        assert_eq!(state["development"]["notes"], json!([]));
    }

    #[test]
    fn prefix_replay_matches_full_before_tail_and_real_time_decay() -> serde_json::Result<()> {
        let mut options = options();
        options["realTimeHours"] = json!(0.25);
        let mut events: Vec<_> = (1..=25).map(|i| json!({
            "kind":"trait_note","position":i,"id":i.to_string(),"createdAt":"now","reason":"note"
        })).collect();
        events.extend([
            json!({"kind":"manual_emotion","position":25,"payload":{"values":{"anger":0.9}}}),
            json!({"kind":"relationship","position":25,"target":"B","payload":{"deltas":{"trust":0.2}}}),
            json!({"kind":"emotion","position":29,"payload":{"source":"B","deltas":{"anger":0.1}}}),
            json!({"kind":"time","position":29,"payload":{"minutes":30}}),
        ]);
        let (mut full, prefix) = compute_character_state("a", &options, &events, 40, None);
        assert_eq!(prefix.as_ref().map(|p| p.position), Some(25));
        assert_eq!(full["development"]["notes"][0]["eventId"], "6");
        let restored = serde_json::from_value(serde_json::to_value(prefix)?)?;
        let (resumed, _) = compute_character_state("a", &options, &events, 40, restored);
        full["computedFrom"] = json!("snapshot");
        assert_eq!(resumed, full);
        options["uptoPosition"] = json!(40);
        assert!(
            compute_character_state("a", &options, &events, 40, None)
                .1
                .is_none()
        );
        Ok(())
    }
}
