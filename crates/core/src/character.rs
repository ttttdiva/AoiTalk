//! Replay the accepted history of ONE speaker on ONE authorized branch.
//! The server resolves access and builds the timeline. Helpers only propose changes:
//! they do not control attendance, source revisions, pins or the active branch.

mod analysis;
mod context;
mod state;

#[cfg(test)]
mod tests;

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};
use thiserror::Error;

pub use analysis::PreparedAnalysis;
pub use state::{CharacterState, Memory, Record};

#[derive(Debug, Error, PartialEq, Eq)]
pub enum CharacterError {
    #[error("キャラクターの所属範囲が一致しません")]
    Scope,
    #[error("会話履歴の順序・識別子または版が不正です")]
    Timeline,
    #[error("同一発言に複数の有効な分析があります")]
    Conflict,
    #[error("キャラクター設定または分析の形式が不正です")]
    Invalid,
    #[error("この発言は分析の対象外です")]
    Ineligible,
    #[error("会話または設定が更新されたため、分析の再取得が必要です")]
    Stale,
}

#[derive(Clone, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Scope {
    pub owner_id: String,
    pub conversation_id: String,
    pub branch_id: String,
}

/// A content or attendance edit must advance the revision.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    pub message_id: String,
    pub revision: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Profile {
    pub character_id: String,
    pub persona: String,
    #[serde(default)]
    pub traits: BTreeMap<Trait, u8>,
    #[serde(default)]
    pub locked_traits: BTreeSet<Trait>,
    #[serde(default)]
    pub development_enabled: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ProjectionRequest {
    pub scope: Scope,
    pub profile: Profile,
    /// Effective master AND conversation AND profile setting, after mode selection.
    #[serde(default)]
    pub enabled: bool,
    pub turns: Vec<Turn>,
    #[serde(default)]
    pub query: String,
    #[serde(default = "default_budget")]
    pub budget_chars: usize,
    /// Exact provenance of an optional shared summary. Unknown provenance is unsafe.
    #[serde(default)]
    pub summary: Option<Summary>,
}

fn default_budget() -> usize {
    1200
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Summary {
    pub scope: Scope,
    pub sources: Vec<Source>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Turn {
    pub scope: Scope,
    pub message_id: String,
    pub revision: u64,
    /// Story time, not wall time or message creation time.
    pub minute: u32,
    pub status: Status,
    /// Missing attendance is deliberately not inferred from current membership.
    #[serde(default)]
    pub present: Vec<String>,
    #[serde(default)]
    pub analyses: Vec<Analysis>,
}

impl Turn {
    fn source(&self) -> Source {
        Source {
            message_id: self.message_id.clone(),
            revision: self.revision,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Accepted,
    Pending,
    Interrupted,
    Deleted,
    Masked,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Analysis {
    pub character_id: String,
    pub source_revision: u64,
    /// Earlier records actually used by the helper. Invalidations propagate transitively.
    #[serde(default)]
    pub depends_on: Vec<Source>,
    /// User controls, outside the helper output.
    #[serde(default)]
    pub pinned: bool,
    #[serde(default)]
    pub forgotten: bool,
    pub changes: Vec<Change>,
}

/// The only portion of the record supplied by a state-analysis model.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Change {
    Memory {
        category: Category,
        text: String,
        importance: u8,
        confidence: u8,
    },
    Emotion {
        emotion: Emotion,
        delta: i8,
    },
    Relationship {
        target: String,
        attitude: Attitude,
        delta: i8,
    },
    Belief {
        basis: Basis,
        text: String,
        confidence: u8,
    },
    Goal {
        id: String,
        text: String,
        completed: bool,
    },
    Reflection {
        text: String,
    },
    Development {
        trait_name: Trait,
        delta: i8,
    },
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Category {
    Episodic,
    Semantic,
    Social,
    Emotional,
    Reflective,
    Prospective,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Basis {
    Observed,
    Hearsay,
    Suspicion,
    Assumption,
    Secret,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum Trait {
    Openness,
    Conscientiousness,
    Extraversion,
    Agreeableness,
    Neuroticism,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum Emotion {
    Joy,
    Sadness,
    Anger,
    Fear,
    Affection,
    Embarrassment,
    Curiosity,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "snake_case")]
pub enum Attitude {
    Trust,
    Affection,
    Resentment,
}

#[derive(Debug, Serialize, PartialEq)]
pub struct Projection {
    pub scope: Scope,
    pub character_id: String,
    /// Allowlist for history, attachments and lore triggers.
    pub visible_message_ids: Vec<String>,
    pub may_use_shared_summary: bool,
    /// Private data for the speaking character only.
    pub notes: String,
    /// Inspector data. Never render this into the shared prompt.
    pub state: CharacterState,
}

fn valid_id(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 256
        && value.trim() == value
        && !value.contains(char::is_control)
}

impl ProjectionRequest {
    /// Fork a timeline prefix in trusted storage. Contains all speakers, so use
    /// project() to obtain a particular speaker's view of the new branch.
    pub fn fork(&self, branch_id: String, through: &Source) -> Result<Self, CharacterError> {
        if !valid_id(&branch_id) || branch_id == self.scope.branch_id {
            return Err(CharacterError::Scope);
        }
        let end = self
            .turns
            .iter()
            .position(|turn| {
                turn.message_id == through.message_id
                    && turn.revision == through.revision
                    && turn.status == Status::Accepted
            })
            .ok_or(CharacterError::Timeline)?;
        let mut scope = self.scope.clone();
        scope.branch_id = branch_id;
        let mut turns = self.turns[..=end].to_vec();
        for turn in &mut turns {
            if turn.scope != self.scope {
                return Err(CharacterError::Scope);
            }
            turn.scope = scope.clone();
        }
        Ok(Self {
            scope,
            profile: self.profile.clone(),
            enabled: self.enabled,
            turns,
            query: String::new(),
            budget_chars: self.budget_chars,
            summary: None,
        })
    }
}

/// One source policy for helper input and the speaking character's projection.
/// A helper needs only the raw source window, never a second fold and retrieval.
fn visit_visible(
    input: &ProjectionRequest,
    mut visit: impl FnMut(&Turn, Option<&Analysis>) -> Result<(), CharacterError>,
) -> Result<(), CharacterError> {
    let scope = &input.scope;
    let profile = &input.profile;
    if !valid_id(&scope.owner_id)
        || !valid_id(&scope.conversation_id)
        || !valid_id(&scope.branch_id)
        || !valid_id(&profile.character_id)
    {
        return Err(CharacterError::Scope);
    }
    if profile.persona.len() > 32_768
        || profile.traits.values().any(|v| *v > 100)
        || input.query.len() > 8192
        || input.budget_chars > 32_768
    {
        return Err(CharacterError::Invalid);
    }

    let mut versions = BTreeMap::new();
    let mut minute = 0;

    for turn in &input.turns {
        if turn.scope != *scope {
            return Err(CharacterError::Scope);
        }
        if !valid_id(&turn.message_id)
            || turn.revision == 0
            || versions.insert(&turn.message_id, None).is_some()
        {
            return Err(CharacterError::Timeline);
        }
        if turn.status != Status::Accepted || !turn.present.contains(&profile.character_id) {
            continue;
        }
        let mut current = turn.analyses.iter().filter(|a| {
            a.character_id == profile.character_id && a.source_revision == turn.revision
        });
        let analysis = current.next();
        if current.next().is_some() {
            return Err(CharacterError::Conflict);
        }
        if let Some(a) = analysis
            && (a.forgotten
                || a.depends_on
                    .iter()
                    .any(|src| versions.get(&src.message_id) != Some(&Some(src.revision))))
        {
            continue;
        }
        if turn.minute < minute {
            return Err(CharacterError::Timeline);
        }
        minute = turn.minute;
        visit(turn, analysis)?;
        versions.insert(&turn.message_id, Some(turn.revision));
    }
    Ok(())
}

/// No partial state escapes on malformed input. Replaying identical input is idempotent.
pub fn project(input: &ProjectionRequest) -> Result<Projection, CharacterError> {
    let profile = &input.profile;
    let mut state = CharacterState::default();
    if input.enabled {
        state.traits.clone_from(&profile.traits);
    }
    let mut minute = 0;
    let mut visible_message_ids = Vec::new();
    visit_visible(input, |turn, analysis| {
        state.decay(turn.minute - minute);
        minute = turn.minute;
        if input.enabled
            && let Some(a) = analysis
        {
            state.apply(profile, turn, a)?;
        }
        visible_message_ids.push(turn.message_id.clone());
        Ok(())
    })?;
    let may_use_shared_summary = input.enabled
        && !input.turns.is_empty()
        && visible_message_ids.len() == input.turns.len()
        && input.summary.as_ref().is_some_and(|s| {
            s.scope == input.scope
                && s.sources.len() == input.turns.len()
                && s.sources
                    .iter()
                    .zip(&input.turns)
                    .all(|(src, t)| src.message_id == t.message_id && src.revision == t.revision)
        });

    let notes = if input.enabled {
        context::build(&mut state, input, minute)
    } else {
        String::new()
    };
    Ok(Projection {
        scope: input.scope.clone(),
        character_id: profile.character_id.clone(),
        visible_message_ids,
        may_use_shared_summary,
        notes,
        state,
    })
}
