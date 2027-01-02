use super::{Attitude, Basis, Category, Change, CharacterState, Emotion, ProjectionRequest, Trait};
use std::cmp::Reverse;
use std::collections::BTreeSet;

/// Keep each attributed note intact, even at a multibyte boundary.
struct Notes {
    text: String,
    remaining: usize,
}

impl Notes {
    fn push(&mut self, line: String) -> bool {
        let cost = line.chars().count() + usize::from(!self.text.is_empty());
        if cost > self.remaining {
            return false;
        }
        if !self.text.is_empty() {
            self.text.push('\n');
        }
        self.text.push_str(&line);
        self.remaining -= cost;
        true
    }
}

/// Adjacent characters retain useful Japanese matches without a tokenizer.
fn pairs(text: &str) -> impl Iterator<Item = (char, char)> + '_ {
    let chars = text
        .chars()
        .filter(|c| !c.is_whitespace())
        .map(|c| c.to_ascii_lowercase());
    chars.clone().zip(chars.skip(1))
}

fn recall(state: &mut CharacterState, input: &ProjectionRequest, minute: u32, notes: &mut Notes) {
    let query: BTreeSet<_> = pairs(&input.query).collect();
    let single = input
        .query
        .trim()
        .chars()
        .next()
        .map(|c| c.to_ascii_lowercase());
    let mut ranked = Vec::new();
    for (i, m) in state.memories.iter_mut().enumerate() {
        let age_days = (minute - m.minute) / 1440;
        m.archived =
            age_days >= 30 && m.importance < 40 && !m.pinned && m.category != Category::Prospective;
        if m.archived || m.confidence == 0 || notes.remaining == 0 {
            continue;
        }
        let relevance = if query.is_empty() {
            usize::from(single.is_some_and(|c| m.text.chars().any(|v| v.eq_ignore_ascii_case(&c))))
                * 200
        } else {
            let matches: BTreeSet<_> = pairs(&m.text).filter(|pair| query.contains(pair)).collect();
            200 * matches.len() / query.len()
        };
        let score = relevance
            + usize::from(m.importance)
            + usize::from(m.confidence) / 2
            + 30_usize.saturating_sub(age_days as usize);
        ranked.push(Reverse((m.pinned, score, i)));
    }
    ranked.sort_unstable();
    let mut used = BTreeSet::new();
    for Reverse((_, _, i)) in ranked {
        let m = &mut state.memories[i];
        if used.len() == 12 {
            break;
        }
        if used.contains(m.text.trim()) {
            continue;
        }
        let label = if m.confidence < 50 {
            "曖昧な記憶"
        } else {
            "記憶"
        };
        if notes.push(format!("{label} {:?}", m.text)) {
            m.recalled = true;
            used.insert(m.text.trim().to_owned());
        }
    }
}

pub(super) fn build(state: &mut CharacterState, input: &ProjectionRequest, minute: u32) -> String {
    let mut notes = Notes {
        text: String::new(),
        remaining: input.budget_chars,
    };
    // A quoted string keeps embedded line breaks inside the same data field.
    if !input.profile.persona.is_empty() {
        notes.push(format!("人物像 {:?}", input.profile.persona));
    }
    for (axis, value) in &state.traits {
        let name = match axis {
            Trait::Openness => "新しい経験への関心",
            Trait::Conscientiousness => "計画性",
            Trait::Extraversion => "社交性",
            Trait::Agreeableness => "協調性",
            Trait::Neuroticism => "不安の感じやすさ",
        };
        let baseline = input.profile.traits.get(axis).copied().unwrap_or(50);
        let tendency = match value.cmp(&baseline) {
            std::cmp::Ordering::Greater => "以前より強まった",
            std::cmp::Ordering::Less => "以前より弱まった",
            _ if *value > 60 => "強い",
            _ if *value < 40 => "弱い",
            _ => continue,
        };
        notes.push(format!("{name}が{tendency}"));
    }
    if state.mood.abs() > 5.0 {
        notes.push(
            if state.mood > 0.0 {
                "気分は明るい"
            } else {
                "気分は沈みがち"
            }
            .to_owned(),
        );
    }
    for (emotion, strength) in &state.emotions {
        if *strength < 10.0 {
            continue;
        }
        let label = match emotion {
            Emotion::Joy => "喜び",
            Emotion::Sadness => "悲しみ",
            Emotion::Anger => "怒り",
            Emotion::Fear => "恐れ",
            Emotion::Affection => "親しみ",
            Emotion::Embarrassment => "恥ずかしさ",
            Emotion::Curiosity => "好奇心",
        };
        notes.push(format!("今は{label}を感じている"));
    }
    for (target, relation) in &state.relationships {
        for (attitude, value) in relation {
            if *value == 0 {
                continue;
            }
            let label = match attitude {
                Attitude::Trust => "信頼",
                Attitude::Affection => "好意",
                Attitude::Resentment => "反感",
            };
            let strength = if *value > 0 { "強い" } else { "薄い" };
            notes.push(format!("{target:?}への{label}が{strength}"));
        }
    }
    for goal in state.goals.values() {
        if let Change::Goal {
            text,
            completed: false,
            ..
        } = &goal.change
        {
            notes.push(format!("未解決の目標 {text:?}"));
        }
    }
    for b in state.beliefs.iter().rev().take(4) {
        if let Change::Belief {
            basis,
            text,
            confidence,
        } = &b.change
        {
            let status = match basis {
                Basis::Secret => "他者には伏せていること",
                Basis::Suspicion => "疑念",
                Basis::Hearsay => "伝聞",
                Basis::Assumption => "思い込み",
                Basis::Observed => "本人が見たこと",
            };
            if *confidence > 0 {
                let qualifier = if *confidence < 50 {
                    "（不確か）"
                } else {
                    ""
                };
                notes.push(format!("{status}{qualifier} {text:?}"));
            }
        }
    }
    if let Some(record) = state.reflections.last()
        && let Change::Reflection { text } = &record.change
    {
        notes.push(format!("最近の気づき {text:?}"));
    }
    recall(state, input, minute, &mut notes);
    notes.text
}
