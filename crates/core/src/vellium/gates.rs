//! Vellium 49be0c0 characterEngine/{config,pipeline,repository}.ts and
//! services/rag.ts. MIT, Copyright (c) 2026 prplx. See LICENSE.
//! Authorization and storage remain with the host. No global state.
use super::{
    attendance::was_present,
    lifecycle::{AbortSignal, Lifecycle, Work, WorkKind, WorkScope},
    retrieval::text,
    settings::{js_string, trim_js},
};
use crate::character::Scope;
use serde_json::{Value, json};
use std::collections::{BTreeSet, HashSet};
use std::ops::Bound::{Excluded, Unbounded};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Gate {
    pub active: bool,
    /// The mode at write time determines story eligibility. Turning the engine
    /// off is distinct: accepted RP history can be explicitly backfilled.
    pub turn_eligible: bool,
    pub paused_for: Option<&'static str>,
    pub run_in_light_rp: bool,
    pub mode: String,
    pub subsystems: Value,
    pub has_context: bool,
    pub can_analyze: bool,
}

fn absent(session: &Value) -> Vec<String> {
    let mut ids = Vec::new();
    for raw in session["absentCharacterIds"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|v| !v.is_null())
    {
        let id = String::from_utf16_lossy(
            &trim_js(&js_string(raw))
                .encode_utf16()
                .take(80)
                .collect::<Vec<_>>(),
        );
        if !id.is_empty() && !ids.contains(&id) {
            ids.push(id);
        }
        if ids.len() == 40 {
            break;
        }
    }
    ids
}

/// Pass the normalized engine and profile. Session overrides only restrict
/// enabled subsystems. An unknown session is disabled, as in getSession().
pub fn resolve(engine: &Value, profile: &Value, session: &Value, chat_mode: &str) -> Gate {
    let run_in_light_rp = session["lightRp"]
        .as_bool()
        .unwrap_or(engine["runInLightRp"] == true);
    let paused_for = match chat_mode {
        "pure_chat" => Some("pure_chat"),
        "light_rp" if !run_in_light_rp => Some("light_rp"),
        _ => None,
    };
    let active = engine["enabled"] == true && session["enabled"] == true && paused_for.is_none();
    let mode = match &session["mode"] {
        Value::Null => text(&engine["mode"]),
        Value::String(s) if s.is_empty() => text(&engine["mode"]),
        Value::String(s) if matches!(s.as_str(), "advanced" | "lightweight" | "balanced") => s,
        _ => "balanced",
    }
    .to_owned();
    let mut subsystems = json!({});
    for key in [
        "personality",
        "memory",
        "emotions",
        "relationships",
        "beliefs",
        "goals",
        "reflection",
        "development",
    ] {
        subsystems[key] = Value::Bool(
            engine["subsystems"][key] == true
                && profile["subsystems"][key] != false
                && session["subsystems"][key] != false,
        );
    }
    if subsystems["memory"] != true {
        subsystems["reflection"] = false.into();
        subsystems["development"] = false.into();
    }
    let available = active && profile["enabled"] == true;
    let can_analyze = available
        && [
            "memory",
            "emotions",
            "relationships",
            "beliefs",
            "goals",
            "reflection",
            "development",
        ]
        .iter()
        .any(|key| subsystems[*key] == true);
    let has_context = (can_analyze || (available && subsystems["personality"] == true))
        && !absent(session)
            .iter()
            .any(|id| id == text(&profile["characterId"]));
    Gate {
        active,
        turn_eligible: paused_for.is_none(),
        paused_for,
        run_in_light_rp,
        mode,
        subsystems,
        has_context,
        can_analyze,
    }
}

impl Gate {
    pub fn assistant_eligible(&self, aborted: bool) -> bool {
        !aborted && self.turn_eligible
    }
}

/// Equivalent of the repository's ACCEPTED_SQL for the supplied persisted
/// message rows. A later user turn interrupts confirmation even if that user
/// turn was itself ineligible. Never reevaluate historical mode from today's gate.
pub fn accepted_story_ids(rows: &[Value], chat_id: &str, branch_id: &str) -> Vec<String> {
    let mut scoped: Vec<_> = rows
        .iter()
        .filter(|m| {
            m["chat_id"] == chat_id
                && m["branch_id"] == branch_id
                && (m["deleted"] == 0 || m["deleted"] == false)
        })
        .filter_map(|m| Some((m["sort_order"].as_i64()?, m)))
        .collect();
    scoped.sort_by_key(|(position, _)| *position);
    let eligible = |m: &Value| m["ce_eligible"] == 1 || m["ce_eligible"] == true;
    let mut users = BTreeSet::new();
    let mut replies = BTreeSet::new();
    for &(pos, row) in &scoped {
        if row["role"] == "user" {
            users.insert(pos);
        }
        if row["role"] == "assistant" && eligible(row) {
            replies.insert(pos);
        }
    }
    scoped
        .into_iter()
        .filter_map(|(pos, row)| {
            if !eligible(row) {
                return None;
            }
            let confirmed = match text(&row["role"]) {
                "assistant" => true,
                "user" => replies
                    .range((Excluded(pos), Unbounded))
                    .next()
                    .is_some_and(|next| {
                        users
                            .range((Excluded(pos), Excluded(*next)))
                            .next()
                            .is_none()
                    }),
                _ => false,
            };
            if confirmed {
                row["id"].as_str().map(str::to_owned)
            } else {
                None
            }
        })
        .collect()
}

/// Re-enabling baselines all non-deleted user/assistant rows in the affected
/// scope, preserving completed work and retry counts. The host stamps updated_at.
pub fn baseline_unanalyzed(rows: &[Value], log: &mut Value, chat_id: Option<&str>) {
    for row in rows {
        if !(row["deleted"] == false || row["deleted"] == 0)
            || !matches!(text(&row["role"]), "user" | "assistant")
            || chat_id.is_some_and(|id| row["chat_id"] != id)
        {
            continue;
        }
        let Some(id) = row["id"].as_str() else {
            continue;
        };
        if log[id]["status"] == "done" {
            continue;
        }
        if log[id].is_null() {
            log[id] = json!({"attempts":0,"chat_id":row["chat_id"],"branch_id":row["branch_id"]});
        }
        log[id]["status"] = "baseline".into();
        log[id]["reflected"] = false.into();
    }
}

pub fn pending_ids(
    accepted: &[String],
    log: &Value,
    backfill: bool,
    retry_failed: bool,
) -> Vec<String> {
    let start = if backfill {
        0
    } else {
        accepted.len().saturating_sub(24)
    };
    accepted[start..]
        .iter()
        .filter(|id| {
            let entry = &log[id.as_str()];
            entry.is_null()
                || entry["status"] == "stale"
                || (backfill && entry["status"] == "baseline")
                || (entry["status"] == "failed"
                    && (retry_failed
                        || backfill
                        || entry["attempts"].as_u64().is_some_and(|n| n < 2)))
        })
        .cloned()
        .collect()
}

/// Metadata for the original upload, joined by the host using the authorized
/// chat, not the fork's copy. Ordinary collection documents have no such row.
/// A missing original is distinct from legacy null attendance.
pub struct Upload<'a> {
    pub document_id: &'a str,
    pub message_id: Option<&'a str>,
    pub ce_participants: Option<&'a str>,
}

/// Call before scoring or reranking. The host must supply all attachment rows
/// in the current chat, including orphan documents from the left join.
pub fn filter_attachments(
    candidates: &mut Vec<Value>,
    uploads: &[Upload<'_>],
    speaker: &str,
    session: &Value,
) {
    let absent_ids = absent(session);
    let hidden: HashSet<_> = uploads
        .iter()
        .filter(|doc| {
            doc.message_id.is_none_or(str::is_empty)
                || !was_present(doc.ce_participants, speaker, &absent_ids)
        })
        .map(|doc| doc.document_id)
        .collect();
    candidates.retain(|row| !hidden.contains(text(&row["document_id"])));
}

/// Captured by trusted storage for one authorized speaker. Re-read at commit.
/// Return None on a missing chat, branch or character. The scope generation
/// changes even across an off/on cycle or a reset with identical settings.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AnalysisSnapshot {
    pub scope: Scope,
    pub generation: u64,
    pub engine: Value,
    pub session: Value,
    pub profile: Value,
    pub participants: Vec<Value>,
    pub chat_mode: String,
}

impl AnalysisSnapshot {
    fn enabled(&self) -> bool {
        let id = text(&self.profile["characterId"]);
        !id.is_empty()
            && !self.scope.owner_id.is_empty()
            && !self.scope.conversation_id.is_empty()
            && !self.scope.branch_id.is_empty()
            && self.session["chatId"] == self.scope.conversation_id
            && self.participants.iter().any(|p| p["id"] == id)
            && resolve(&self.engine, &self.profile, &self.session, &self.chat_mode).can_analyze
    }
    pub fn begin(&self, lifecycle: &mut Lifecycle) -> Option<AnalysisTicket> {
        if !self.enabled() {
            return None;
        }
        let work = lifecycle.register(
            WorkScope {
                chat_id: self.scope.conversation_id.clone(),
                branch_id: Some(self.scope.branch_id.clone()),
                character_id: Some(text(&self.profile["characterId"]).to_owned()),
            },
            WorkKind::Background,
            None,
        );
        Some(AnalysisTicket {
            before: self.clone(),
            work,
        })
    }
}

pub struct AnalysisTicket {
    before: AnalysisSnapshot,
    work: Work,
}
impl AnalysisTicket {
    pub fn signal(&self) -> &AbortSignal {
        self.work.signal()
    }
    pub fn current(&self, now: Option<&AnalysisSnapshot>) -> bool {
        self.work.is_current()
            && now.is_some_and(|s| {
                let old = &self.before;
                s.scope == old.scope
                    && s.generation == old.generation
                    && s.engine == old.engine
                    && s.session == old.session
                    && s.profile == old.profile
                    && s.participants == old.participants
                    && s.enabled()
            })
    }
    pub fn finish(self, lifecycle: &mut Lifecycle) {
        lifecycle.finish(&self.work);
    }
}
