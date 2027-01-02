//! Vellium 49be0c0 characterEngine/personality.ts and relationships.ts.
//! The dimension order also breaks ties in the two natural-language summaries.
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;

macro_rules! dimensions {
    ($vector:ident, $default:ident, $keys:ident, $( $field:ident: $initial:literal ),+ $(,)?) => {
        #[derive(Clone, Copy, Debug, Default, PartialEq, Serialize, Deserialize)]
        pub struct $vector { $(pub $field: f64),+ }
        pub const $default: $vector = $vector { $($field: $initial),+ };
        pub const $keys: &[&str] = &[$(stringify!($field)),+];
        impl $vector {
            pub(super) fn get(&self, key: &str) -> f64 {
                match key { $(stringify!($field) => self.$field,)+ _ => unreachable!() }
            }
            pub(super) fn set(&mut self, key: &str, value: f64) {
                match key { $(stringify!($field) => self.$field = value,)+ _ => unreachable!() }
            }
        }
    }
}
dimensions!(TraitVector, DEFAULT_TRAITS, CE_TRAITS,
    openness: 0.5, conscientiousness: 0.5, extraversion: 0.5, agreeableness: 0.5, neuroticism: 0.5);
dimensions!(RelationshipVector, DEFAULT_RELATIONSHIP, CE_RELATIONSHIP_DIMENSIONS,
    trust: 0.4, affection: 0.3, attachment: 0.1, respect: 0.5, attraction: 0.1, comfort: 0.3,
    familiarity: 0.05, resentment: 0.0, suspicion: 0.15, fear: 0.0, loyalty: 0.15, rivalry: 0.0);

pub const MAX_TRAIT_STEP: f64 = 0.05;
pub const MAX_TRAIT_DRIFT: f64 = 0.25;
pub const MIN_TRAIT_EVIDENCE: usize = 2;

fn finite(value: f64) -> f64 {
    if value.is_finite() { value } else { 0.0 }
}
fn unit(value: f64) -> f64 {
    finite(value).clamp(0.0, 1.0)
}

pub fn zero_traits() -> TraitVector {
    TraitVector::default()
}

pub fn normalize_traits(raw: &Value, mut fallback: TraitVector) -> TraitVector {
    for &key in CE_TRAITS {
        if let Some(value) = raw[key].as_f64().filter(|v| v.is_finite()) {
            fallback.set(key, unit(value));
        }
    }
    fallback
}
pub fn clamp_trait_step(value: f64) -> f64 {
    finite(value).clamp(-MAX_TRAIT_STEP, MAX_TRAIT_STEP)
}

pub fn accumulate_trait_pressure(
    mut pressure: TraitVector,
    deltas: &Value,
    locked: &[&str],
    rate: f64,
    max_drift: f64,
) -> TraitVector {
    for &key in CE_TRAITS {
        if locked.contains(&key) {
            continue;
        }
        let Some(value) = deltas[key].as_f64() else {
            continue;
        };
        let step = clamp_trait_step(value) * rate.clamp(0.0, 2.0);
        if step != 0.0 && !step.is_nan() {
            pressure.set(
                key,
                (-max_drift * 2.0).max((max_drift * 2.0).min(pressure.get(key) + step)),
            );
        }
    }
    pressure
}
pub fn trait_drift(pressure: TraitVector, locked: &[&str], max_drift: f64) -> TraitVector {
    let mut drift = zero_traits();
    for &key in CE_TRAITS {
        if !locked.contains(&key) {
            drift.set(key, (-max_drift).max(max_drift.min(pressure.get(key))));
        }
    }
    drift
}
pub fn effective_traits(mut base: TraitVector, drift: TraitVector) -> TraitVector {
    for &key in CE_TRAITS {
        base.set(key, unit(base.get(key) + drift.get(key)));
    }
    base
}

pub fn describe_drift(drift: TraitVector) -> String {
    let mut changes = [
        (
            drift.openness,
            "more open to new experiences",
            "more set in their ways",
        ),
        (
            drift.conscientiousness,
            "more disciplined",
            "less careful about obligations",
        ),
        (drift.extraversion, "more outgoing", "more withdrawn"),
        (
            drift.agreeableness,
            "softer and more accommodating",
            "harder and less accommodating",
        ),
        (
            drift.neuroticism,
            "more easily shaken",
            "steadier under pressure",
        ),
    ];
    changes.sort_by(|a, b| b.0.abs().total_cmp(&a.0.abs()));
    changes
        .into_iter()
        .filter(|(v, _, _)| v.abs() >= 0.06)
        .map(|(v, up, down)| {
            let degree = if v.abs() >= 0.16 {
                "noticeably"
            } else {
                "slightly"
            };
            format!("{degree} {}", if v > 0.0 { up } else { down })
        })
        .collect::<Vec<_>>()
        .join(", ")
}
pub fn describe_temperament(t: TraitVector) -> String {
    [
        (t.extraversion, "outgoing", "reserved"),
        (t.agreeableness, "warm-hearted", "blunt"),
        (t.neuroticism, "emotionally sensitive", "emotionally steady"),
        (t.openness, "curious", "traditional"),
        (t.conscientiousness, "dependable", "impulsive"),
    ]
    .into_iter()
    .filter_map(|(v, high, low)| {
        if v >= 0.7 {
            Some(high)
        } else if v <= 0.3 {
            Some(low)
        } else {
            None
        }
    })
    .collect::<Vec<_>>()
    .join(", ")
}

const MOMENTARY_HALF_LIFE: f64 = 8.0;
const MAX_STABLE_STEP: f64 = 0.12;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RelationshipRecord {
    pub target: String,
    pub name: String,
    pub stable: RelationshipVector,
    pub momentary: RelationshipVector,
    pub interactions: u64,
    pub last_interpretation: String,
}
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RelationshipContext {
    pub traits: TraitVector,
    pub forgiveness: f64,
    pub thin_skin: f64,
    #[serde(default)]
    pub frozen: HashSet<String>,
}
impl Default for RelationshipContext {
    fn default() -> Self {
        Self {
            traits: DEFAULT_TRAITS,
            forgiveness: 0.5,
            thin_skin: 0.5,
            frozen: HashSet::new(),
        }
    }
}
impl RelationshipContext {
    fn frozen(&self, target: &str, dim: &str) -> bool {
        !self.frozen.is_empty()
            && self
                .frozen
                .contains(&format!("relationship.{target}.{dim}"))
    }
}
pub fn new_relationship(target: &str, name: &str, initial: &Value) -> RelationshipRecord {
    let mut stable = DEFAULT_RELATIONSHIP;
    for &key in CE_RELATIONSHIP_DIMENSIONS {
        if let Some(value) = initial[key].as_f64() {
            stable.set(key, unit(value));
        }
    }
    RelationshipRecord {
        target: target.into(),
        name: name.into(),
        stable,
        momentary: RelationshipVector::default(),
        interactions: 0,
        last_interpretation: String::new(),
    }
}

pub fn stable_rate(
    dim: &str,
    positive: bool,
    rel: &RelationshipVector,
    ctx: &RelationshipContext,
) -> f64 {
    let traits = ctx.traits;
    match (dim, positive) {
        ("trust", true) => {
            0.12 * (1.0 - 0.8 * rel.resentment)
                * (1.0 - 0.6 * rel.suspicion)
                * (0.35 + 0.65 * (rel.familiarity * 2.0).min(1.0))
        }
        ("trust", false) => 0.5 * (0.8 + traits.neuroticism * 0.4),
        ("resentment", true) => 0.35 * (0.7 + ctx.thin_skin * 0.6),
        ("resentment", false) => 0.08 * (0.4 + ctx.forgiveness),
        ("suspicion", true) => 0.3 * (0.8 + traits.neuroticism * 0.4),
        ("suspicion", false) => 0.12,
        ("affection", true) => {
            0.2 * (0.8 + traits.agreeableness * 0.4) * (1.0 - 0.5 * rel.resentment)
        }
        ("affection", false) => 0.22,
        ("familiarity", true) => 0.18,
        ("familiarity", false) => 0.02,
        ("attachment" | "loyalty", true) => 0.12,
        ("attachment" | "loyalty", false) => 0.18,
        ("fear", true) => 0.35,
        ("fear", false) => 0.1,
        _ => 0.2,
    }
}

pub fn apply_relationship_event(
    record: &RelationshipRecord,
    deltas: &Value,
    importance: f64,
    interpretation: &str,
    ctx: &RelationshipContext,
) -> RelationshipRecord {
    let mut next = record.clone();
    let weight = 0.4 + 0.6 * unit(importance);
    for &dim in CE_RELATIONSHIP_DIMENSIONS {
        let Some(raw) = deltas[dim].as_f64() else {
            continue;
        };
        if !raw.is_finite() || raw == 0.0 || ctx.frozen(&record.target, dim) {
            continue;
        }
        let d = raw.clamp(-1.0, 1.0);
        next.momentary.set(
            dim,
            finite(next.momentary.get(dim) + d * 0.8).clamp(-1.0, 1.0),
        );
        let step = d * stable_rate(dim, d > 0.0, &next.stable, ctx) * weight;
        next.stable.set(
            dim,
            unit(next.stable.get(dim) + step.clamp(-MAX_STABLE_STEP, MAX_STABLE_STEP)),
        );
    }
    if !ctx.frozen(&record.target, "familiarity") {
        let f = next.stable.familiarity;
        next.stable.familiarity = unit(f + 0.01 * (1.0 - f));
    }
    next.interactions += 1;
    if !interpretation.is_empty() {
        interpretation.clone_into(&mut next.last_interpretation);
    }
    next
}

pub fn decay_relationship(
    record: &RelationshipRecord,
    dt: f64,
    ctx: &RelationshipContext,
) -> RelationshipRecord {
    let mut next = record.clone();
    if !dt.is_finite() || dt <= 0.0 {
        return next;
    }
    let exponent = -std::f64::consts::LN_2 * dt;
    let factor = (exponent / MOMENTARY_HALF_LIFE).exp();
    for &dim in CE_RELATIONSHIP_DIMENSIONS {
        if !ctx.frozen(&record.target, dim) {
            next.momentary.set(dim, record.momentary.get(dim) * factor);
        }
    }
    if !ctx.frozen(&record.target, "resentment") {
        let half_life = 400.0 + (1.0 - unit(ctx.forgiveness)) * 4000.0;
        next.stable.resentment *= (exponent / half_life).exp();
    }
    next
}
pub fn set_relationship_values(record: &RelationshipRecord, values: &Value) -> RelationshipRecord {
    let mut next = record.clone();
    for &dim in CE_RELATIONSHIP_DIMENSIONS {
        if let Some(value) = values[dim].as_f64().filter(|v| v.is_finite()) {
            next.stable.set(dim, unit(value));
            next.momentary.set(dim, 0.0);
        }
    }
    next
}
pub fn effective_relationship(record: &RelationshipRecord) -> RelationshipVector {
    let mut out = RelationshipVector::default();
    for &dim in CE_RELATIONSHIP_DIMENSIONS {
        out.set(
            dim,
            unit(record.stable.get(dim) + record.momentary.get(dim) * 0.5),
        );
    }
    out
}
pub fn describe_relationship(record: &RelationshipRecord) -> String {
    let r = effective_relationship(record);
    let mut parts = Vec::new();
    if r.familiarity < 0.15 {
        parts.push("barely knows them".to_owned());
    } else if r.familiarity > 0.7 {
        parts.push("knows them well".to_owned());
    }
    for (value, high, mid, low) in [
        (r.trust, "deep trust", "growing trust", "little trust"),
        (r.affection, "strong affection", "warmth", ""),
        (r.attachment, "real attachment", "some attachment", ""),
        (r.respect, "high respect", "respect", "little respect"),
        (r.attraction, "strong attraction", "some attraction", ""),
        (r.comfort, "at ease around them", "fairly comfortable", ""),
        (r.loyalty, "fiercely loyal", "loyal", ""),
        (r.resentment, "deep resentment", "lingering resentment", ""),
        (r.suspicion, "strong suspicion", "wariness", ""),
        (r.fear, "afraid of them", "uneasy around them", ""),
        (r.rivalry, "intense rivalry", "competitive", ""),
    ] {
        if value >= 0.72 {
            parts.push(high.to_owned());
        } else if value >= 0.5 {
            parts.push(mid.to_owned());
        } else if value <= 0.18 && !low.is_empty() {
            parts.push(low.to_owned());
        }
    }
    if (r.affection >= 0.5 || r.attachment >= 0.5) && (r.resentment >= 0.4 || r.suspicion >= 0.5) {
        parts.push("conflicted about them".to_owned());
    }
    let mut recent: Vec<_> = CE_RELATIONSHIP_DIMENSIONS
        .iter()
        .map(|&key| (key, record.momentary.get(key)))
        .filter(|(_, value)| value.abs() >= 0.25)
        .collect();
    recent.sort_by(|a, b| b.1.abs().total_cmp(&a.1.abs()));
    for (dim, value) in recent.into_iter().take(2) {
        let direction = if value > 0.0 { "more" } else { "less" };
        parts.push(format!("{direction} {dim} than usual right now"));
    }
    if parts.is_empty() {
        "neutral".to_owned()
    } else {
        parts.join(", ")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn locked_traits_and_bounded_drift() {
        let locked = &["openness"];
        let mut pressure = zero_traits();
        for _ in 0..50 {
            pressure = accumulate_trait_pressure(
                pressure,
                &json!({"openness":1,"agreeableness":-1}),
                locked,
                2.0,
                0.1,
            );
        }
        assert_eq!(pressure.agreeableness, -0.2);
        let drift = trait_drift(pressure, locked, 0.1);
        assert_eq!(drift.openness, 0.0);
        assert_eq!(drift.agreeableness, -0.1);
        assert_eq!(effective_traits(DEFAULT_TRAITS, drift).agreeableness, 0.4);
        assert_eq!(DEFAULT_TRAITS.agreeableness, 0.5);
        assert_eq!(
            accumulate_trait_pressure(
                zero_traits(),
                &json!({"neuroticism":0.05}),
                &[],
                0.0,
                MAX_TRAIT_DRIFT
            ),
            zero_traits()
        );
    }
    #[test]
    fn trust_is_harder_to_gain_than_lose_and_both_layers_freeze() {
        let initial = new_relationship("user", "Robin", &json!({}));
        let mut ctx = RelationshipContext::default();
        let mut gained =
            apply_relationship_event(&initial, &json!({"trust":1}), 1.0, "Kept a promise", &ctx);
        let lost =
            apply_relationship_event(&initial, &json!({"trust":-1}), 1.0, "Betrayed trust", &ctx);
        assert!(
            gained.stable.trust - initial.stable.trust < initial.stable.trust - lost.stable.trust
        );
        assert!((lost.stable.trust - initial.stable.trust).abs() <= 0.12);
        ctx.frozen.insert("relationship.user.trust".into());
        let frozen = apply_relationship_event(&gained, &json!({"trust":-1}), 1.0, "", &ctx);
        assert_eq!(frozen.stable.trust, gained.stable.trust);
        assert_eq!(frozen.last_interpretation, "Kept a promise");
        assert_eq!(
            decay_relationship(&gained, 80.0, &ctx).momentary.trust,
            gained.momentary.trust
        );
        gained.momentary.affection = 0.5;
        let manual = set_relationship_values(&gained, &json!({"trust":0.9}));
        assert_eq!(manual.stable.trust, 0.9);
        assert_eq!(manual.momentary.trust, 0.0);
        assert_eq!(manual.momentary.affection, 0.5);
    }
    #[test]
    fn narratives_preserve_thresholds_and_order() {
        let base = normalize_traits(
            &json!({"openness":-1,"extraversion":0.7,"agreeableness":0.3,"conscientiousness":"1","neuroticism":2}),
            DEFAULT_TRAITS,
        );
        assert_eq!(
            describe_temperament(base),
            "outgoing, blunt, emotionally sensitive, traditional"
        );
        assert_eq!(
            describe_drift(TraitVector {
                openness: 0.06,
                extraversion: -0.16,
                neuroticism: 0.16,
                ..zero_traits()
            }),
            "noticeably more withdrawn, noticeably more easily shaken, slightly more open to new experiences"
        );
        let initial = new_relationship(
            "user",
            "Robin",
            &json!({"affection":0.5,"resentment":0.4,"familiarity":0.2}),
        );
        let ctx = RelationshipContext::default();
        let changed = apply_relationship_event(
            &initial,
            &json!({"resentment":1,"trust":-1,"affection":1}),
            1.0,
            "",
            &ctx,
        );
        assert_eq!(
            describe_relationship(&changed),
            "little trust, strong affection, respect, deep resentment, conflicted about them, less trust than usual right now, more affection than usual right now"
        );
        let faded = decay_relationship(&changed, 8.0, &ctx);
        assert_eq!(faded.momentary.trust, -0.4);
        assert!(faded.stable.resentment < changed.stable.resentment);
        assert_eq!(decay_relationship(&changed, f64::NAN, &ctx), changed);
    }
}
