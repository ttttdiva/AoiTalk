use super::{
    Analysis, Attitude, Category, Change, CharacterError, Emotion, Profile, Source, Trait, Turn,
    valid_id,
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Default, Serialize, PartialEq)]
pub struct CharacterState {
    /// Effective values, separate from the immutable shared profile.
    pub traits: BTreeMap<Trait, u8>,
    pub emotions: BTreeMap<Emotion, f64>,
    pub mood: f64,
    /// Each value runs from the current speaker to a target. Never reciprocal.
    pub relationships: BTreeMap<String, BTreeMap<Attitude, i16>>,
    pub memories: Vec<Memory>,
    pub beliefs: Vec<Record>,
    pub goals: BTreeMap<String, Record>,
    pub reflections: Vec<Record>,
    pub development: Vec<Record>,
    #[serde(skip)]
    evidence: BTreeSet<Source>,
}

#[derive(Debug, Serialize, PartialEq)]
pub struct Record {
    pub source: Source,
    pub change: Change,
}

#[derive(Debug, Serialize, PartialEq)]
pub struct Memory {
    pub source: Source,
    pub minute: u32,
    pub category: Category,
    pub text: String,
    pub importance: u8,
    pub confidence: u8,
    pub pinned: bool,
    pub archived: bool,
    pub recalled: bool,
}

impl Emotion {
    fn half_life_minutes(self) -> f64 {
        match self {
            Self::Embarrassment => 10.0,
            Self::Fear | Self::Anger => 30.0,
            Self::Curiosity | Self::Joy => 90.0,
            Self::Sadness => 180.0,
            Self::Affection => 360.0,
        }
    }

    fn valence(self) -> f64 {
        match self {
            Self::Anger | Self::Fear | Self::Sadness | Self::Embarrassment => -1.0,
            Self::Joy | Self::Affection => 1.0,
            Self::Curiosity => 0.0,
        }
    }
}

impl Change {
    pub fn valid(&self) -> bool {
        let valid_text = |text: &str| text.len() <= 4096 && !text.trim().is_empty();
        match self {
            Self::Memory {
                text,
                importance,
                confidence,
                ..
            } => valid_text(text) && *importance <= 100 && *confidence <= 100,
            Self::Emotion { delta, .. } => delta.unsigned_abs() <= 100,
            Self::Relationship { target, delta, .. } => {
                valid_id(target) && delta.unsigned_abs() <= 100
            }
            Self::Belief {
                text, confidence, ..
            } => valid_text(text) && *confidence <= 100,
            Self::Goal { id, text, .. } => valid_id(id) && valid_text(text),
            Self::Reflection { text } => valid_text(text),
            Self::Development { delta, .. } => delta.unsigned_abs() <= 5,
        }
    }
}

impl CharacterState {
    pub(super) fn decay(&mut self, elapsed: u32) {
        if elapsed == 0 {
            return;
        }
        let minutes = f64::from(elapsed);
        for (emotion, strength) in &mut self.emotions {
            *strength *= (-minutes / emotion.half_life_minutes()).exp2();
        }
        self.mood *= (-minutes / 1440.0).exp2();
    }

    pub(super) fn apply(
        &mut self,
        profile: &Profile,
        turn: &Turn,
        analysis: &Analysis,
    ) -> Result<(), CharacterError> {
        if analysis.changes.len() > 64 || !analysis.changes.iter().all(Change::valid) {
            return Err(CharacterError::Invalid);
        }
        let evidence = analysis
            .depends_on
            .iter()
            .filter(|s| self.evidence.contains(s))
            .collect::<BTreeSet<_>>();
        let mut developed = BTreeSet::new();
        for change in &analysis.changes {
            let record = || Record {
                source: turn.source(),
                change: change.clone(),
            };
            match change {
                Change::Memory {
                    category,
                    text,
                    importance,
                    confidence,
                } => {
                    if *confidence > 0 {
                        self.evidence.insert(turn.source());
                    }
                    self.memories.push(Memory {
                        source: turn.source(),
                        minute: turn.minute,
                        category: *category,
                        text: text.clone(),
                        importance: *importance,
                        confidence: *confidence,
                        pinned: analysis.pinned,
                        archived: false,
                        recalled: false,
                    });
                }
                Change::Emotion { emotion, delta } => {
                    let strength = self.emotions.entry(*emotion).or_default();
                    let before = *strength;
                    *strength = (before + f64::from(*delta)).clamp(0.0, 100.0);
                    self.mood = (self.mood + emotion.valence() * (*strength - before) / 5.0)
                        .clamp(-100.0, 100.0);
                }
                Change::Relationship {
                    target,
                    attitude,
                    delta,
                } => {
                    if *target == profile.character_id {
                        return Err(CharacterError::Invalid);
                    }
                    let relation = self.relationships.entry(target.clone()).or_default();
                    let value = relation.entry(*attitude).or_default();
                    *value = (*value + i16::from(*delta)).clamp(-100, 100);
                }
                Change::Belief { .. } => self.beliefs.push(record()),
                Change::Goal { id, .. } => {
                    self.goals.insert(id.clone(), record());
                }
                Change::Reflection { .. } => {
                    if !evidence.is_empty() {
                        self.reflections.push(record());
                    }
                }
                Change::Development { trait_name, delta } => {
                    if !profile.development_enabled
                        || profile.locked_traits.contains(trait_name)
                        || evidence.len() < 2
                    {
                        continue;
                    }
                    if !developed.insert(*trait_name) {
                        return Err(CharacterError::Conflict);
                    }
                    let baseline = profile.traits.get(trait_name).copied().unwrap_or(50);
                    let value = self.traits.entry(*trait_name).or_insert(baseline);
                    *value = value
                        .saturating_add_signed(*delta)
                        .clamp(baseline.saturating_sub(20), (baseline + 20).min(100));
                    self.development.push(record());
                }
            }
        }
        Ok(())
    }
}
