//! Vellium 49be0c0, server/domain/lorebooks.ts and chat prompt composition.
//! The caller supplies authorized books and the current visible history only.
use regex::Regex;
use serde_json::{Value, json};
use std::{collections::HashSet, sync::LazyLock};

const POSITIONS: [&str; 8] = [
    "before_char",
    "after_char",
    "before_scene",
    "after_scene",
    "before_author_note",
    "after_author_note",
    "before_history",
    "after_history",
];

fn text(v: &Value) -> String {
    match v {
        Value::Null | Value::Bool(false) => String::new(),
        Value::String(s) => s.trim().to_owned(),
        Value::Number(n) if n.as_f64() == Some(0.0) => String::new(),
        Value::Object(_) => "[object Object]".to_owned(),
        Value::Array(a) => a.iter().map(text).collect::<Vec<_>>().join(","),
        _ => v.to_string(),
    }
}

fn alias<'a>(row: &'a Value, names: &[&str]) -> &'a Value {
    names
        .iter()
        .map(|k| &row[*k])
        .find(|v| !v.is_null())
        .unwrap_or(&Value::Null)
}

fn fallback(s: String, other: impl FnOnce() -> String) -> String {
    if s.is_empty() { other() } else { s }
}

fn keys(v: &Value) -> Vec<String> {
    let mut seen = HashSet::new();
    v.as_array()
        .into_iter()
        .flatten()
        .map(text)
        .filter(|k| !k.is_empty() && seen.insert(k.to_lowercase()))
        .collect()
}

fn position(v: &Value) -> String {
    if let Some(n) = v.as_f64() {
        return if (0.0..8.0).contains(&n) {
            POSITIONS[n as usize]
        } else {
            "after_char"
        }
        .into();
    }
    match text(v).to_lowercase().as_str() {
        "before_character" => "before_char".into(),
        "" | "after_character" => "after_char".into(),
        s => s.to_owned(),
    }
}

fn order(v: &Value, default: usize) -> i64 {
    let n = match v {
        Value::Bool(b) => Some(u8::from(*b) as f64),
        Value::String(s) if s.trim().is_empty() => Some(0.0),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => v.as_f64(),
    };
    n.filter(|n| n.is_finite())
        .map_or(default as i64, |n| n.floor() as i64)
}

/// Accept both character-card arrays and SillyTavern dictionaries.
pub fn normalize_lore_book_entries(input: &Value) -> Vec<Value> {
    let rows: Vec<_> = match input {
        Value::Array(rows) => rows.iter().collect(),
        Value::Object(map) => {
            // Object.values enumerates array-index keys numerically before named keys.
            let mut pairs: Vec<_> = map.iter().collect();
            pairs.sort_by_key(|(k, _)| {
                k.parse::<u32>()
                    .ok()
                    .filter(|n| n.to_string() == **k)
                    .unwrap_or(u32::MAX)
            });
            pairs.into_iter().map(|(_, v)| v).collect()
        }
        _ => return vec![],
    };
    let mut entries = Vec::new();
    for (i, row) in rows
        .into_iter()
        .filter(|v| v.is_object() || v.is_array())
        .enumerate()
    {
        let content = text(&row["content"]);
        if content.is_empty() {
            continue;
        }
        let id = fallback(text(&row["id"]), || text(&row["uid"]));
        let logic = alias(row, &["selectiveLogic", "selective_logic"]);
        let or =
            logic.as_f64() == Some(1.0) || logic == true || text(logic).eq_ignore_ascii_case("or");
        let priority = alias(
            row,
            &["insertion_order", "insertionOrder", "order", "priority"],
        );
        entries.push(json!({
            "id": fallback(id, || format!("entry-{}", i + 1)),
            "name": fallback(text(&row["name"]), || text(&row["comment"])),
            "keys": keys(alias(row, &["keys", "key"])),
            "secondaryKeys": keys(alias(row, &["secondaryKeys", "secondary_keys", "keysecondary"])),
            "content": content,
            "enabled": row["enabled"] != false && row["disable"] != true,
            "constant": row["constant"] == true,
            "selective": row["selective"] == true,
            "selectiveLogic": if or { "or" } else { "and" },
            "position": position(&row["position"]),
            "insertionOrder": order(priority, (i + 1) * 100)
        }));
    }
    entries
}
fn parse_book(book: &Value, default_name: String) -> Option<Value> {
    let entries = normalize_lore_book_entries(&book["entries"]);
    (!entries.is_empty()).then(|| {
        json!({
            "name":fallback(text(&book["name"]),||default_name),
            "description":text(&book["description"]),"entries":entries
        })
    })
}

pub fn parse_character_lore_book(raw: &Value) -> Option<Value> {
    let name = fallback(text(&raw["name"]), || "Character".into());
    parse_book(&raw["character_book"], format!("{name} LoreBook"))
}

pub fn parse_silly_tavern_world_info(raw: &Value) -> Option<Value> {
    parse_book(raw, "Imported World Info".into())
}

pub fn serialize_silly_tavern_world_info(book: &Value) -> Value {
    let mut entries = json!({});
    for e in normalize_lore_book_entries(&book["entries"]) {
        let pos = match e["position"].as_str().unwrap_or_default() {
            "before_scenario" => 2,
            "after_scenario" => 3,
            p => POSITIONS.iter().position(|s| *s == p).unwrap_or(1),
        };
        entries[text(&e["id"])] = json!({
            "uid":e["id"],"key":e["keys"],"keysecondary":e["secondaryKeys"],
            "comment":e["name"],"content":e["content"],"constant":e["constant"],
            "selective":e["selective"],"selectiveLogic":u8::from(e["selectiveLogic"]=="or"),
            "disable":e["enabled"]!=true,"order":e["insertionOrder"],
            "insertion_order":e["insertionOrder"],"position":pos
        });
    }
    json!({"name":fallback(text(&book["name"]),||"LoreBook".into()),
        "description":text(&book["description"]),"entries":entries})
}

/// AoiTalk exports cards from fields, not the stored raw card (Vellium sends
/// card_json as imported). Write the current book in the Character Card V2
/// `character_book` shape so that `parse_character_lore_book` restores it.
pub fn serialize_character_book(book: &Value) -> Value {
    let entries: Vec<_> = normalize_lore_book_entries(&book["entries"])
        .into_iter()
        .map(|e| {
            json!({"id":e["id"],"name":e["name"],"comment":e["name"],"keys":e["keys"],
                "secondary_keys":e["secondaryKeys"],"content":e["content"],"enabled":e["enabled"],
                "constant":e["constant"],"selective":e["selective"],
                "selective_logic":e["selectiveLogic"],"position":e["position"],
                "insertion_order":e["insertionOrder"],"extensions":{}})
        })
        .collect();
    json!({"name":text(&book["name"]),"description":text(&book["description"]),
        "extensions":{},"entries":entries})
}

/// Match literal symbols as substrings. Words use Unicode L/N/_ boundaries;
/// consecutive spaces in a phrase can span messages.
fn matches_key(haystack: &str, key: &Value) -> bool {
    static WORD: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[\p{L}\p{N}_]").unwrap_or_else(|e| panic!("{e}")));
    let is_word = |c: char| WORD.is_match(c.encode_utf8(&mut [0; 4]));
    let key = text(key).to_lowercase();
    if key.is_empty() {
        return false;
    }
    if !key.chars().all(|c| c == ' ' || is_word(c)) {
        return haystack.contains(&key);
    }
    let mut words = key.split_ascii_whitespace();
    let Some(first) = words.next() else {
        return false;
    };
    haystack.match_indices(first).any(|(at, _)| {
        if haystack[..at].chars().next_back().is_some_and(is_word) {
            return false;
        }
        let mut rest = &haystack[at + first.len()..];
        for word in words.clone() {
            let trimmed = rest.trim_start_matches(|c: char| c.is_whitespace() || c == '\u{feff}');
            if trimmed.len() == rest.len() {
                return false;
            }
            let Some(next) = trimmed.strip_prefix(word) else {
                return false;
            };
            rest = next;
        }
        !rest.chars().next().is_some_and(is_word)
    })
}

pub fn get_triggered_lore_entries(entries: &[Value], timeline_texts: &[String]) -> Vec<Value> {
    let haystack = timeline_texts.join("\n").to_lowercase();
    let matches = |key: &Value| matches_key(&haystack, key);
    let mut out: Vec<_> = entries
        .iter()
        .filter(|e| {
            if e["enabled"] != true || text(&e["content"]).is_empty() {
                return false;
            }
            if e["constant"] == true {
                return true;
            }
            if !e["keys"].as_array().into_iter().flatten().any(matches) {
                return false;
            }
            let Some(secondary) = e["secondaryKeys"].as_array() else {
                return true;
            };
            if e["selective"] != true || secondary.is_empty() {
                return true;
            }
            if e["selectiveLogic"] == "or" {
                secondary.iter().any(matches)
            } else {
                secondary.iter().all(matches)
            }
        })
        .cloned()
        .collect();
    out.sort_by_key(|e| e["insertionOrder"].as_i64().unwrap_or_default());
    out
}

fn anchor(pos: &str) -> (&'static str, f64, f64) {
    let (side, kind) = pos.split_once('_').unwrap_or_default();
    let default = ("character", 3.0, 0.49);
    let shift = match side {
        "before" => -0.49,
        "after" => 0.49,
        _ => return default,
    };
    let (kind, order) = match kind {
        "system" => ("system", 1.0),
        "jailbreak" => ("jailbreak", 2.0),
        "char" | "character" => ("character", 3.0),
        "author_note" => ("author_note", 4.0),
        "scenario" | "scene" => ("scene", 6.0),
        "history" => ("history", 7.0),
        _ => return default,
    };
    (kind, order, shift)
}

pub fn inject_lore_blocks(base_blocks: &[Value], entries: &[Value]) -> Vec<Value> {
    let mut blocks = base_blocks.to_vec();
    if entries.is_empty() {
        return blocks;
    }
    let order = |b: &Value| b["order"].as_f64().unwrap_or_default();
    for (i, e) in entries.iter().enumerate() {
        let (kind, default, shift) = anchor(e["position"].as_str().unwrap_or_default());
        let at = base_blocks
            .iter()
            .find(|b| b["kind"] == kind)
            .map_or(default, order);
        blocks.push(json!({"id":format!("lore-{}-{i}",text(&e["id"])),
            "kind":"lore","enabled":true,"order":at+shift+i as f64/10000.0,"content":e["content"]}));
    }
    blocks.sort_by(|a, b| order(a).total_cmp(&order(b)));
    blocks
}

/// Call again after each history budget cut, always with the original base blocks.
/// Vellium does not impose a second token limit on lore entries.
pub fn compose_lore_blocks(
    base_blocks: &[Value],
    entries: &[Value],
    selected: &[Value],
    pure_chat_mode: bool,
    light_rp_mode: bool,
) -> Vec<Value> {
    if pure_chat_mode
        || light_rp_mode
        || !base_blocks
            .iter()
            .any(|b| b["kind"] == "lore" && b["enabled"] == true)
    {
        return base_blocks.to_vec();
    }
    let texts = selected
        .iter()
        .map(|m| m["content"].as_str().unwrap_or_default().to_owned())
        .collect::<Vec<_>>();
    inject_lore_blocks(base_blocks, &get_triggered_lore_entries(entries, &texts))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_words_unicode_phrases_and_symbols() {
        let entries = normalize_lore_book_entries(&json!([
            {"id":"he","keys":["he"],"content":"he-lore"},
            {"id":"hero","keys":["hero"],"content":"hero-lore"},
            {"id":"phrase","keys":["白い  猫"],"content":"cat"},
            {"id":"symbol","keys":["C++"],"content":"lang"}
        ]));
        assert!(
            get_triggered_lore_entries(
                &entries,
                &["she moved through the hall _he he2 英he".into()]
            )
            .is_empty()
        );
        let matched = get_triggered_lore_entries(
            &entries,
            &[
                "the HERO arrived".into(),
                "白い".into(),
                "猫! myC++17".into(),
            ],
        );
        assert_eq!(matched, entries[1..]);
    }

    #[test]
    fn world_info_dictionary_round_trip_and_selective_or() {
        let raw = json!({"name":"World Info","description":"Imported","entries":{
            "1":{"uid":1,"key":["primary","Primary"],"keysecondary":["secondary","backup"],
                "selective":true,"selectiveLogic":1,"content":"st-entry","position":0,"order":150}
        }});
        let parsed = parse_silly_tavern_world_info(&raw).unwrap_or_default();
        assert_eq!(parsed["name"], "World Info");
        let entries = parsed["entries"].as_array().cloned().unwrap_or_default();
        assert_eq!(
            entries,
            vec![json!({"id":"1","name":"","keys":["primary"],
            "secondaryKeys":["secondary","backup"],"selective":true,"selectiveLogic":"or",
            "constant":false,"enabled":true,"content":"st-entry","position":"before_char","insertionOrder":150})]
        );
        assert!(get_triggered_lore_entries(&entries, &["primary only".into()]).is_empty());
        assert_eq!(
            get_triggered_lore_entries(&entries, &["primary and backup together".into()]),
            entries
        );
        assert_eq!(
            parse_silly_tavern_world_info(&serialize_silly_tavern_world_info(&parsed)),
            Some(parsed)
        );
    }

    #[test]
    fn card_defaults_numeric_order_and_secondary_and() {
        let book = parse_character_lore_book(&json!({"name":"A","character_book":{"entries":{
            "10":{"content":"ten","constant":true,"priority":"-1.1"},
            "2":{"content":"two","keys":["a"],"selective":true,"secondary_keys":["b","c"]},
            "12":{"content":"off","constant":true,"disable":true},
            "13":{"content":"   "}
        }}}))
        .unwrap_or_default();
        assert_eq!(book["name"], "A LoreBook");
        let entries = book["entries"].as_array().cloned().unwrap_or_default();
        assert_eq!(entries.len(), 3);
        assert_eq!(entries[0]["content"], "two");
        assert_eq!(entries[1]["insertionOrder"], -2);
        assert_eq!(
            get_triggered_lore_entries(&entries, &["a b".into()]),
            entries[1..2]
        );
        assert_eq!(
            get_triggered_lore_entries(&entries, &["a b c".into()]),
            [entries[1].clone(), entries[0].clone()]
        );
    }

    #[test]
    fn character_book_export_round_trip() {
        let book = parse_character_lore_book(&json!({"name":"A","character_book":{"name":"Book",
        "description":"d","entries":[
            {"id":"x","comment":"c","keys":["k"],"secondary_keys":["s"],"selective":true,
             "selectiveLogic":1,"content":"one","position":5,"insertion_order":"7"},
            {"content":"two","constant":true,"disable":true}
        ]}}))
        .unwrap_or_default();
        let exported = json!({"name":"A","character_book":serialize_character_book(&book)});
        assert_eq!(parse_character_lore_book(&exported), Some(book));
    }

    #[test]
    fn author_note_history_and_missing_anchors() {
        let blocks = vec![
            json!({"kind":"author_note","order":4}),
            json!({"kind":"history","order":9}),
        ];
        let entries = normalize_lore_book_entries(&json!([
            {"id":"before-note","content":"A","position":"before_author_note"},
            {"id":"after-history","content":"B","position":"after_history"},
            {"id":"missing","content":"C","position":"before_scenario"}
        ]));
        let injected = inject_lore_blocks(&blocks, &entries);
        assert_eq!(injected[0]["id"], "lore-before-note-0");
        assert_eq!(injected[1], blocks[0]);
        assert_eq!(injected[2]["order"], 6.0 - 0.49 + 0.0002);
        assert_eq!(injected[3], blocks[1]);
        assert_eq!(injected[4]["id"], "lore-after-history-1");
    }

    #[test]
    fn recompose_only_from_budgeted_history_and_enabled_rp_stack() {
        let mut blocks = vec![json!({"kind":"lore","enabled":true,"order":5})];
        let entries = normalize_lore_book_entries(&json!([{"content":"secret","keys":["key"]}]));
        let timeline = [
            json!({"content":"key"}),
            json!({"content":"other","reasoningContent":"key"}),
        ];
        assert_eq!(
            compose_lore_blocks(&blocks, &entries, &timeline, false, false).len(),
            2
        );
        assert_eq!(
            compose_lore_blocks(&blocks, &entries, &timeline[1..], false, false),
            blocks
        );
        assert_eq!(
            compose_lore_blocks(&blocks, &entries, &timeline, true, false),
            blocks
        );
        assert_eq!(
            compose_lore_blocks(&blocks, &entries, &timeline, false, true),
            blocks
        );
        blocks[0]["enabled"] = json!(false);
        assert_eq!(
            compose_lore_blocks(&blocks, &entries, &timeline, false, false),
            blocks
        );
    }
}
