//! Pure ports of Vellium 49be0c0 server/modules/chat/{reasoningContext,rpReasoning,replySuggestions}.
//! Only Vellium's stored roleplay traces are consumed. Provider I/O and authorization stay with the caller.
use super::{context::estimate_tokens, retrieval::text};
use regex::{Captures, Regex};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    sync::LazyLock,
};

pub const RP_REASONING_SYSTEM_PROMPT: &str = r#"Before every reply, write a short reasoning block inside <think>...</think>.

Its only job is to work out how the character should respond next. Briefly note what just happened or was said, its tone and subtext, and what the moment calls for; if something is slang, a reference or ambiguous, decode it in your own words. Then decide the reply: the main point, what the character says or does, and the tone and length that fit. The character may have their own opinion, and it does not have to match the user's.

Write it as a plain first-person working note, not in the character's voice or style, roughly 2-5 sentences (about 30-60 words). Keep it on the scene and the reply: no commentary about rules, the roleplay, the prompt or being an AI, and do not restate the character card or the last message.

Immediately after </think>, write the actual reply. It follows the plan but does not retell it word for word. Never skip the reasoning block, even if the message is short."#;

pub const RP_REASONING_TURN_GUARD: &str = r#"[Mandatory format for the next assistant turn]
Start the response with exactly <think>. Write a plain 2-5 sentence (about 30-60 words) first-person note on how the character should respond, not in the character's voice and with no commentary about rules or the roleplay, then close it with </think> and immediately write the actual reply. Emit no text before <think>. This requirement applies on every turn, even if an earlier assistant message omitted the block."#;

const REASONING: &str = "__reasoning__";

fn pattern(source: &str) -> Regex {
    Regex::new(source).unwrap_or_else(|error| panic!("invalid reasoning pattern: {error}"))
}

fn clip(input: &str, max: usize, keep: usize) -> String {
    if input.encode_utf16().count() <= max {
        return input.to_owned();
    }
    let prefix = input.encode_utf16().take(keep).collect::<Vec<_>>();
    format!("{}…", String::from_utf16_lossy(&prefix))
}

fn trace(content: &str) -> Option<Value> {
    let row = serde_json::from_str::<Value>(content).ok()?;
    (row["kind"] == "tool_call").then_some(row)
}

pub fn extract_stored_reasoning(content: &str) -> String {
    trace(content)
        .filter(|row| row["name"] == REASONING)
        .map(|row| text(&row["result"]).trim().to_owned())
        .unwrap_or_default()
}

#[derive(Debug, PartialEq, Eq)]
pub struct MediaReference {
    pub url: String,
    pub markdown: Option<String>,
}

fn media_references(row: &Value) -> Vec<MediaReference> {
    let Ok(result) = serde_json::from_str::<Value>(text(&row["result"])) else {
        return vec![];
    };
    if result["kind"] != "vellium_media_result" {
        return vec![];
    }
    result["media"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|item| {
            let url = text(&item["url"]).trim();
            let markdown = text(&item["markdown"]).trim();
            (item["type"] == "image" && !url.is_empty()).then(|| MediaReference {
                url: url.to_owned(),
                markdown: (!markdown.is_empty()).then(|| markdown.to_owned()),
            })
        })
        .collect()
}

pub fn extract_stored_media_references(content: &str) -> Vec<MediaReference> {
    trace(content)
        .as_ref()
        .map(media_references)
        .unwrap_or_default()
}

fn prior_call(row: &Value, fallback_id: &str, media_count: usize) -> Option<Value> {
    let name = text(&row["name"]).trim();
    if name.is_empty() || name == REASONING {
        return None;
    }
    let args = text(&row["args"]).trim();
    let args = if args.encode_utf16().count() <= 1500 && serde_json::from_str::<Value>(args).is_ok()
    {
        args
    } else {
        "{}"
    };
    let result = text(&row["result"]).trim();
    let result = match media_count {
        0 if result.is_empty() => "(empty)".to_owned(),
        0 => clip(result, 600, 600),
        1 => "Image generated and shown to the user.".to_owned(),
        n => format!("{n} images generated and shown to the user."),
    };
    let id = text(&row["callId"]).trim();
    Some(
        json!({"name": name, "args": args, "result": result, "id": if id.is_empty() { fallback_id } else { id }}),
    )
}

pub fn extract_stored_tool_call(content: &str, fallback_id: &str) -> Option<Value> {
    let row = trace(content)?;
    prior_call(&row, fallback_id, media_references(&row).len())
}

pub fn strip_stored_media_links(content: &str, media: &[MediaReference]) -> String {
    if media.is_empty() {
        return content.to_owned();
    }
    static IMAGE: LazyLock<Regex> =
        LazyLock::new(|| pattern(r#"!\[[^\]\n]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)"#));
    static SPACE: LazyLock<Regex> = LazyLock::new(|| pattern(r"[ \t]+\n"));
    static BREAKS: LazyLock<Regex> = LazyLock::new(|| pattern(r"\n{3,}"));
    let mut sanitized = content.to_owned();
    for reference in media {
        if let Some(markdown) = &reference.markdown {
            sanitized = sanitized.replace(markdown, "");
        }
    }
    let urls: HashSet<_> = media.iter().map(|m| m.url.as_str()).collect();
    let stripped = IMAGE.replace_all(&sanitized, |caps: &Captures<'_>| {
        if urls.contains(&caps[1]) {
            String::new()
        } else {
            caps[0].to_owned()
        }
    });
    let cleaned = SPACE.replace_all(&stripped, "\n");
    let normalized = BREAKS.replace_all(&cleaned, "\n\n");
    match normalized.trim() {
        "" if media.len() == 1 => "[Generated image shown to the user.]".to_owned(),
        "" => format!("[{} generated images shown to the user.]", media.len()),
        value => value.to_owned(),
    }
}

#[derive(Default)]
struct TraceGroup {
    reasoning: Vec<String>,
    media: Vec<MediaReference>,
    calls: Vec<Value>,
}

pub fn build_reasoning_aware_timeline(timeline: &[Value], include_reasoning: bool) -> Vec<Value> {
    let mut groups = HashMap::<&str, TraceGroup>::new();
    for message in timeline {
        let parent = text(&message["parentId"]);
        if message["role"] != "tool" || parent.is_empty() {
            continue;
        }
        let Some(row) = trace(text(&message["content"])) else {
            continue;
        };
        let group = groups.entry(parent).or_default();
        let media = media_references(&row);
        let fallback = format!("prior_{}", text(&message["id"]));
        if let Some(call) = prior_call(&row, &fallback, media.len()) {
            group.calls.push(call);
        }
        let note = text(&row["result"]).trim();
        if include_reasoning && row["name"] == REASONING && !note.is_empty() {
            group.reasoning.push(note.to_owned());
        }
        group.media.extend(media);
    }
    timeline
        .iter()
        .filter_map(|message| {
            if message["role"] == "user" {
                return Some(message.clone());
            }
            let original = text(&message["content"]);
            if message["role"] != "assistant"
                || original
                    .strip_prefix("[Error]")
                    .is_some_and(|s| s.starts_with(char::is_whitespace))
            {
                return None;
            }
            let mut result = message.clone();
            let Some(group) = groups.get(text(&message["id"])) else {
                return Some(result);
            };
            let content = strip_stored_media_links(original, &group.media);
            if content == original && group.reasoning.is_empty() && group.calls.is_empty() {
                return Some(result);
            }
            let note = group.reasoning.join("\n\n");
            let body = [content.as_str(), note.as_str()]
                .into_iter()
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join("\n");
            result["tokenCount"] = json!(estimate_tokens(&body));
            result["content"] = Value::String(content);
            if !note.is_empty() {
                result["reasoningContent"] = Value::String(note);
            }
            if !group.calls.is_empty() {
                result["toolHistory"] = Value::Array(group.calls.clone());
            }
            Some(result)
        })
        .collect()
}

pub fn inline_rp_reasoning_history(content: &str, note: Option<&str>) -> Value {
    match note.unwrap_or_default().trim() {
        "" => json!({"content":content}),
        note => json!({"content":format!("<think>\n{note}\n</think>\n\n{content}")}),
    }
}

pub fn append_rp_reasoning_turn_guard(messages: &[Value]) -> Vec<Value> {
    let mut output = messages.to_vec();
    if let Some(system) = output.iter_mut().find(|row| row["role"] == "system") {
        let content = match &system["content"] {
            Value::String(s) => s.clone(),
            Value::Null => String::new(),
            other => other.to_string(),
        };
        system["content"] = Value::String(
            content
                .split(RP_REASONING_TURN_GUARD)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .chain([RP_REASONING_TURN_GUARD])
                .collect::<Vec<_>>()
                .join("\n\n"),
        );
    } else {
        output.insert(
            0,
            json!({"role":"system","content":RP_REASONING_TURN_GUARD}),
        );
    }
    output
}

pub const REPLY_SUGGESTION_COUNT: usize = 3;
pub const REPLY_SUGGESTIONS_SYSTEM_PROMPT: &str = "Reply suggestions task.
You help the user of an interactive chat or roleplay decide what to say next.
Write exactly 3 different short messages that {{user}} could send next in reply to {{char}}.
Write them in {{user}}'s voice and in the same language as the conversation; one or two sentences each.
Make them meaningfully different: for example an in-character action, a question, and a line that moves the story forward.
Never continue as {{char}} and never add commentary.
Write one suggestion per line: reply: message";

fn strip_reasoning(input: &str) -> String {
    static NOTE: LazyLock<Regex> = LazyLock::new(|| pattern(r"(?is)<think>.*?(?:</think>|\z)"));
    NOTE.replace_all(input, "").trim().to_owned()
}

pub fn parse_reply_suggestions(raw: &str) -> Vec<String> {
    static BULLET: LazyLock<Regex> = LazyLock::new(|| pattern(r"^\s*(?:[-*•]|[0-9]+[.)])\s*"));
    let input = strip_reasoning(raw);
    let mut seen = HashSet::new();
    input
        .lines()
        .map(|line| BULLET.replace(line, ""))
        .map(|s| {
            let normalized = s
                .trim_start_matches(['"', '“', '«', '\''])
                .trim_end_matches(['"', '”', '»', '\''])
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
            clip(&normalized, 280, 279)
        })
        .filter(|s| !s.is_empty() && seen.insert(s.to_lowercase()))
        .take(REPLY_SUGGESTION_COUNT)
        .collect()
}

/// Pure planning only. The caller supplies a resolved branch and provider,
/// verifies the provider URL and handles cancellation and transport.
pub fn plan_reply_suggestions(
    settings: &Value,
    provider: Option<&Value>,
    is_local: bool,
    timeline: &[Value],
    user_name: &str,
) -> Result<Value, (u16, &'static str)> {
    if settings["replySuggestionsEnabled"] != true {
        return Err((409, "Reply suggestions are disabled"));
    }
    let rows = timeline
        .iter()
        .filter(|row| {
            matches!(text(&row["role"]), "user" | "assistant")
                && !text(&row["content"]).trim().is_empty()
        })
        .collect::<Vec<_>>();
    let last = rows.last().copied().unwrap_or(&Value::Null);
    if last["role"] != "assistant" {
        return Ok(json!({"messageId":last["id"],"suggestions":[]}));
    }
    let model = text(&settings["activeModel"]);
    let Some(provider) = provider.filter(|p| {
        !p.is_null() && !model.is_empty() && !text(&settings["activeProviderId"]).is_empty()
    }) else {
        return Err((400, "Select a provider and model first"));
    };
    if (settings["fullLocalMode"] == true
        || provider["full_local_only"] == true
        || provider["full_local_only"] == 1)
        && !is_local
    {
        return Err((403, "Provider blocked by Full Local Mode"));
    }
    fn name(raw: &str, fallback: &str) -> String {
        if raw.trim().is_empty() {
            return fallback.to_owned();
        }
        String::from_utf16_lossy(&raw.trim().encode_utf16().take(80).collect::<Vec<_>>())
    }
    let user = name(&user_name.replace(|ch: char| ch <= '\u{1f}', " "), "User");
    let character = name(text(&last["characterName"]), "Character");
    let transcript = rows[rows.len().saturating_sub(12)..]
        .iter()
        .map(|row| {
            let speaker = match (text(&row["role"]), text(&row["characterName"])) {
                ("user", _) => user.as_str(),
                (_, "") => character.as_str(),
                (_, speaker) => speaker,
            };
            format!("{speaker}: {}", strip_reasoning(text(&row["content"])))
        })
        .rev()
        .scan(0usize, |used, line| {
            *used += line.encode_utf16().count() + 2;
            (*used <= 8002).then_some(line)
        })
        .collect::<Vec<_>>();
    let transcript = transcript
        .into_iter()
        .rev()
        .collect::<Vec<_>>()
        .join("\n\n");
    Ok(json!({
        "messageId":last["id"], "modelId":model, "timeoutMs":45000,
        "systemPrompt":REPLY_SUGGESTIONS_SYSTEM_PROMPT.replace("{{user}}", &user).replace("{{char}}", &character),
        "userPrompt":format!("Conversation:\n\n{transcript}\n\nNow write the {REPLY_SUGGESTION_COUNT} suggested messages for {user}."),
        "samplerConfig":{"temperature":0.9,"maxTokens":400}, "apiParamPolicy":settings["apiParamPolicy"]
    }))
}
