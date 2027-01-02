//! Pure scoring and selection from Vellium 49be0c0 characterEngine/{retrieval,text}.ts.
//! Candidate lookup and embeddings belong to the caller. Maps are JSON objects and sets are arrays.

use regex::Regex;
use serde_json::{Value, json};
use std::{collections::HashSet, sync::LazyLock};

const STOP: &str = "the and a an to of in on at for with is was are were be it that this he she they his her their you i me my we our as by from but or not so had has have и в на с что это не а но он она они я ты мы вы его её их по к из за у о";
const FEATURES: [&str; 8] = [
    "semantic",
    "lexical",
    "importance",
    "recency",
    "emotional",
    "entity",
    "scene",
    "unresolved",
];

fn pattern(source: &str) -> Regex {
    Regex::new(source).unwrap_or_else(|err| panic!("invalid retrieval pattern: {err}"))
}

pub(super) fn token_set(text: &str) -> HashSet<String> {
    static WORD: LazyLock<Regex> = LazyLock::new(|| pattern(r"[\p{L}\p{N}]{2,}"));
    static CJK: LazyLock<Regex> =
        LazyLock::new(|| pattern(r"[\p{sc=Han}\p{sc=Hiragana}\p{sc=Katakana}]+"));
    static IGNORE: LazyLock<HashSet<&str>> =
        LazyLock::new(|| STOP.split_ascii_whitespace().collect());
    let lower = text.to_lowercase();
    let mut out: HashSet<_> = WORD
        .find_iter(&lower)
        .map(|m| m.as_str())
        .filter(|s| !IGNORE.contains(s) && !CJK.is_match(s))
        .map(str::to_owned)
        .collect();
    for segment in CJK.find_iter(&lower) {
        let chars: Vec<_> = segment.as_str().chars().collect();
        if chars.len() == 1 {
            out.insert(segment.as_str().to_owned());
        } else {
            out.extend(chars.windows(2).map(|pair| pair.iter().collect::<String>()));
        }
    }
    out
}

pub(super) fn jaccard(a: &HashSet<String>, b: &HashSet<String>) -> f64 {
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    let common = a.intersection(b).count();
    common as f64 / (a.len() + b.len() - common) as f64
}

pub(super) fn normalize(text: &str) -> String {
    text.split(|ch: char| (ch.is_whitespace() && ch != '\u{85}') || ch == '\u{feff}')
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

pub(super) fn signature(lower: &str) -> (Vec<&str>, Vec<&str>) {
    static NUMBER: LazyLock<Regex> = LazyLock::new(|| pattern(r"[0-9]+(?:[.,][0-9]+)?"));
    static NEGATION: LazyLock<Regex> = LazyLock::new(|| {
        pattern(
            r"(not|no|never|cannot|without|нет|не|никогда|без)|n['’]t(?-u:\b)|[不没無无未別别勿]|ない|ません|なかった",
        )
    });
    static LETTER_NUMBER: LazyLock<Regex> = LazyLock::new(|| pattern(r"[\p{L}\p{N}]"));
    let numbers = NUMBER.find_iter(lower).map(|m| m.as_str()).collect();
    let is_word = |ch: char| LETTER_NUMBER.is_match(ch.encode_utf8(&mut [0; 4]));
    let negations = NEGATION
        .captures_iter(lower)
        .filter_map(|caps| {
            let m = caps.get(0)?;
            if caps.get(1).is_some()
                && (lower[..m.start()].chars().next_back().is_some_and(is_word)
                    || lower[m.end()..].chars().next().is_some_and(is_word))
            {
                return None;
            }
            Some(m.as_str())
        })
        .collect();
    (numbers, negations)
}

fn near_duplicate(a: &str, b: &str) -> bool {
    signature(&a.to_lowercase()) == signature(&b.to_lowercase())
        && (normalize(a) == normalize(b) || jaccard(&token_set(a), &token_set(b)) >= 0.85)
}

pub(super) fn strings(value: &Value) -> impl Iterator<Item = &str> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
}
pub(super) fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}
pub(super) fn number(value: &Value) -> f64 {
    value.as_f64().unwrap_or_default()
}
fn clamp(value: f64) -> f64 {
    if value.is_finite() {
        value.clamp(0.0, 1.0)
    } else {
        0.0
    }
}

pub(super) fn entity_match(entities: &Value, scene: &HashSet<String>) -> f64 {
    let count = strings(entities).count();
    if count == 0 || scene.is_empty() {
        return 0.0;
    }
    let hits = strings(entities)
        .map(normalize)
        .filter(|entity| {
            !entity.is_empty()
                && scene
                    .iter()
                    .any(|candidate| candidate.contains(entity) || entity.contains(candidate))
        })
        .count();
    clamp(hits as f64 / count.min(3) as f64)
}

/// Rank CeMemory records using precomputed lexicalRanks and optional semantic similarities.
pub fn score_memories(memories: &[Value], input: &Value) -> Vec<Value> {
    let query = token_set(text(&input["queryText"]));
    let scene: HashSet<_> = strings(&input["sceneEntities"])
        .map(normalize)
        .filter(|s| !s.is_empty())
        .collect();
    let scene_tokens = token_set(text(&input["sceneLabel"]));
    let ranks = &input["lexicalRanks"];
    let best = ranks
        .as_object()
        .into_iter()
        .flat_map(|m| m.values())
        .filter_map(Value::as_f64)
        .filter(|v| *v < 0.0)
        .reduce(f64::min)
        .unwrap_or(-1.0);
    let semantic = &input["semantic"];
    let use_semantic = semantic
        .as_object()
        .is_some_and(|m| m.values().any(Value::is_number));
    // Preserve the CeRetrievalWeights field order even with alphabetically sorted JSON keys.
    let weights = FEATURES.map(|key| {
        if key == "semantic" && !use_semantic {
            0.0
        } else {
            number(&input["weights"][key]).max(0.0)
        }
    });
    let sum: f64 = weights.iter().sum();
    let denominator = if sum == 0.0 { 1.0 } else { sum };
    let half_life = number(&input["recencyHalfLife"]).max(1.0);
    let valence = number(&input["currentValence"]);
    let mut scored = Vec::with_capacity(memories.len());
    for memory in memories {
        let id = text(&memory["id"]);
        let tags = strings(&memory["tags"]).collect::<Vec<_>>().join(" ");
        let words = token_set(&format!("{} {tags}", text(&memory["content"])));
        let overlap = if query.is_empty() {
            0.0
        } else {
            words.intersection(&query).count() as f64 / query.len() as f64
        };
        let bm25 = clamp(number(&ranks[id]) / best);
        let age = (number(&input["tailPosition"]) - number(&memory["position"])).max(0.0);
        let impact = number(&memory["emotionalImpact"]);
        let same_sign = impact.partial_cmp(&0.0) == valence.partial_cmp(&0.0);
        let tags = tags.to_ascii_lowercase();
        let unresolved = memory["resolved"] != true
            && (memory["type"] == "prospective"
                || ["promise", "conflict", "debt", "unfinished", "plan"]
                    .iter()
                    .any(|s| tags.contains(s)));
        let values = [
            clamp((number(&semantic[id]) - 0.15) / 0.65),
            bm25.max(clamp(overlap * 1.4)),
            clamp(number(&memory["importance"])),
            (-std::f64::consts::LN_2 * age / half_life).exp(),
            clamp(impact.abs() * if same_sign { 1.0 } else { 0.6 }),
            entity_match(&memory["entities"], &scene),
            if scene_tokens.is_empty() {
                0.0
            } else {
                clamp(jaccard(&scene_tokens, &token_set(text(&memory["sceneLabel"]))) * 2.0)
            },
            if unresolved { 1.0 } else { 0.0 },
        ];
        let mut score = weights.iter().zip(values).map(|(w, v)| w * v).sum::<f64>() / denominator;
        let pinned = memory["pinned"] == true;
        if pinned {
            score = 0.3 + score * 0.7;
        }
        if memory["status"] == "contested" {
            score *= 0.85;
        }
        let reasons: Vec<_> = [
            (pinned, "pinned"),
            (values[0] >= 0.5, "semantic"),
            (values[1] >= 0.4, "keyword"),
            (values[2] >= 0.75, "important"),
            (values[3] >= 0.6, "recent"),
            (values[4] >= 0.6, "emotional"),
            (values[5] >= 0.5, "entity"),
            (unresolved, "unresolved"),
        ]
        .into_iter()
        .filter_map(|(yes, reason)| yes.then_some(reason))
        .collect();
        let features: Value = FEATURES.into_iter().zip(values.map(Value::from)).collect();
        scored.push(
            json!({ "memory": memory, "score": score, "features": features, "reasons": reasons }),
        );
    }
    // Vellium's newId() emits lowercase UUIDv4 strings.
    scored.sort_by(|a, b| {
        number(&b["score"])
            .total_cmp(&number(&a["score"]))
            .then_with(|| (b["memory"]["pinned"] == true).cmp(&(a["memory"]["pinned"] == true)))
            .then_with(|| text(&a["memory"]["id"]).cmp(text(&b["memory"]["id"])))
    });
    scored
}

fn duplicates(memory: &Value, other: &Value) -> bool {
    memory["status"] != "contested"
        && other["status"] != "contested"
        && !strings(&memory["contradicts"]).any(|s| s == text(&other["id"]))
        && !strings(&other["contradicts"]).any(|s| s == text(&memory["id"]))
        && near_duplicate(text(&other["content"]), text(&memory["content"]))
}

/// Select in score order. Stop collecting skip reasons as soon as the quota is filled.
pub fn select_memories(scored: &[Value], options: &Value) -> Value {
    let top_k = number(&options["topK"]).floor().clamp(0.0, 40.0) as usize;
    let prompt: HashSet<_> = strings(&options["promptMessageIds"]).collect();
    let mut selected: Vec<&Value> = Vec::new();
    let mut skipped = Vec::new();
    for item in scored {
        if selected.len() >= top_k {
            break;
        }
        let memory = &item["memory"];
        let f = &item["features"];
        let relevance = ["semantic", "lexical", "entity", "scene"]
            .map(|key| number(&f[key]))
            .into_iter()
            .fold(0.0, f64::max);
        let distilled = matches!(text(&memory["type"]), "reflective" | "semantic")
            || memory["origin"] == "consolidation";
        let mut sources = strings(&memory["sourceMessageIds"]).peekable();
        let reason =
            if !distilled && sources.peek().is_some() && sources.all(|id| prompt.contains(id)) {
                "in_history"
            } else if memory["pinned"] != true
                && relevance < 0.15
                && number(&f["importance"]) < 0.85
                && !(number(&f["unresolved"]) != 0.0 && number(&f["entity"]) > 0.0)
            {
                "low_relevance"
            } else if selected
                .iter()
                .any(|other| duplicates(memory, &other["memory"]))
            {
                "near_duplicate"
            } else {
                selected.push(item);
                continue;
            };
        if skipped.len() < 40 {
            skipped.push(json!({"memoryId": memory["id"], "reason": reason}));
        }
    }
    json!({"selected": selected, "skipped": skipped})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn memory(id: &str, patch: Value) -> Value {
        let mut m = json!({"id":id,"content":"Robin returned the red book to Alice",
            "type":"episodic","importance":0.6,"emotionalImpact":0.2,"entities":["Robin"],
            "tags":[],"sourceMessageIds":[format!("{id}-source")],"contradicts":[],"position":1,
            "sceneLabel":"library","pinned":false,"status":"active","origin":"analysis","resolved":false});
        for (k, v) in patch.as_object().into_iter().flatten() {
            m[k] = v.clone();
        }
        m
    }
    fn input() -> Value {
        json!({"queryText":"book","sceneEntities":["Robin"],"currentValence":0.1,"tailPosition":10000,
               "recencyHalfLife":50,"weights":{"semantic":0.4,"lexical":0.2,"importance":0.15,
               "recency":0.1,"emotional":0.05,"entity":0.05,"scene":0.025,"unresolved":0.025}})
    }
    #[test]
    fn normalizes_ranks_and_redistributes_unavailable_semantic_weight() {
        let old = memory("old", json!({"importance":0.95,"pinned":true}));
        let recent = memory(
            "recent",
            json!({"content":"Small talk","entities":[],"position":9999,"importance":0.1}),
        );
        let mut params = input();
        params["lexicalRanks"] = json!({"old":-1e-12,"recent":-2e-13});
        params["semantic"] = json!({"old":0.9,"recent":-0.5});
        let scored = score_memories(&[recent, old.clone()], &params);
        assert_eq!(scored[0]["memory"]["id"], "old");
        assert_eq!(
            scored[0]["reasons"],
            json!(["pinned", "semantic", "keyword", "important", "entity"])
        );
        assert_eq!(scored[0]["features"]["lexical"], 1.0);
        assert_eq!(scored[1]["features"]["lexical"], 0.2);
        for item in scored {
            for key in FEATURES {
                assert!(
                    item["features"][key]
                        .as_f64()
                        .is_some_and(|f| (0.0..=1.0).contains(&f))
                );
            }
        }
        let fallback = score_memories(&[old], &input());
        assert!((number(&fallback[0]["score"]) - (0.3 + 0.7 * 0.4025 / 0.6)).abs() < 1e-12);
        let result = select_memories(&fallback, &json!({"topK":2}));
        assert_eq!(result["selected"][0]["memory"]["id"], "old");
    }

    #[test]
    fn duplicates_preserve_conflicts_and_negation() {
        let scored = score_memories(
            &[
                memory("a", json!({})),
                memory("copy", json!({})),
                memory(
                    "contradiction",
                    json!({"content":"Robin did not return the red book to Alice","contradicts":["a"],"status":"contested"}),
                ),
                memory(
                    "negated",
                    json!({"content":"Robin never returned the red book to Alice"}),
                ),
            ],
            &input(),
        );
        let result = select_memories(&scored, &json!({"topK":8}));
        assert_eq!(
            result["skipped"],
            json!([{"memoryId":"copy","reason":"near_duplicate"}])
        );
        assert_eq!(result["selected"][0]["memory"]["id"], "a");
        assert_eq!(result["selected"][1]["memory"]["id"], "negated");
        assert_eq!(result["selected"][2]["memory"]["id"], "contradiction");
        assert!(!near_duplicate("read book", "not read book"));
        assert!(!near_duplicate("本を読む 1", "本を読む 2"));
        assert!(!near_duplicate("read book", "не read book"));
        assert_eq!(
            token_set("the 赤い本 星"),
            HashSet::from(["赤い".into(), "い本".into(), "星".into()])
        );
    }

    #[test]
    fn visible_raw_history_is_skipped_even_if_pinned() {
        let scored = score_memories(
            &[
                memory(
                    "raw",
                    json!({"pinned":true,"sourceMessageIds":["in-prompt"]}),
                ),
                memory(
                    "insight",
                    json!({"content":"Alice has come to trust Robin","type":"reflective","sourceMessageIds":["in-prompt"]}),
                ),
                memory(
                    "important",
                    json!({"content":"A life changing event","entities":[],"importance":0.95}),
                ),
            ],
            &input(),
        );
        let result = select_memories(&scored, &json!({"topK":4,"promptMessageIds":["in-prompt"]}));
        assert_eq!(
            result["skipped"],
            json!([{"memoryId":"raw","reason":"in_history"}])
        );
        assert_eq!(result["selected"].as_array().map(Vec::len), Some(2));
        assert_eq!(
            select_memories(&scored, &json!({"topK":null}))["selected"],
            json!([])
        );
    }

    #[test]
    fn selection_caps_skips_and_stops_at_quota() {
        let mut memories: Vec<_> = (0..42)
            .map(|i| memory(&i.to_string(), json!({"content":"noise","entities":[]})))
            .collect();
        memories.push(memory("z", json!({"pinned":true})));
        let scored = score_memories(&memories, &json!({"weights": {"semantic":0,"lexical":0}}));
        let result = select_memories(&scored, &json!({"topK":1.9}));
        assert_eq!(result["selected"][0]["memory"]["id"], "z");
        assert_eq!(result["skipped"], json!([]));
        let rest = select_memories(&scored, &json!({"topK":2}));
        assert_eq!(rest["skipped"].as_array().map(Vec::len), Some(40));
        assert_eq!(rest["skipped"][0]["reason"], "low_relevance");
    }
}
