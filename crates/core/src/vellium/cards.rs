//! Vellium 49be0c0: characterAvatars, characterSceneDefaults, attachments,
//! defaultSettings and the Pure Chat / Light RP paths in promptContext.
use super::{
    context::estimate_tokens,
    prompt::{AXES, get_scene_level_index, replace_prompt_placeholders, scene_number},
};
use serde_json::{Value, json};
use std::path::{Path, PathBuf};

pub const LEGACY_DEFAULT_SYSTEM_PROMPT: &str = "You are an immersive RP assistant. Keep continuity and character consistency. Stay in character at all times.";
macro_rules! previous_prompt {
    () => { r#"You are an author writing {{char}} in an ongoing story with {{user}}. Write {{char}}'s next reply only.

Prose: write like a novelist, not an assistant. Concrete, grounded language. Vary sentence and paragraph length. Show emotion through action, dialogue and subtext rather than naming feelings. Avoid stock phrasing and summary-like narration.

Character: {{char}} has their own goals, flaws and mood. They can disagree, refuse, lie, make mistakes or act on impulse when it fits who they are. An honest reaction beats an agreeable one.

Scene: move things forward in every reply. Add sensory or world detail only where it earns its place. Write {{char}}'s side only and leave {{user}}'s actions, words and thoughts to them. End on something {{user}} can react to.

Length: match the moment. Short beats for fast exchanges, longer prose for weighty scenes."# };
}
pub const PREVIOUS_DEFAULT_SYSTEM_PROMPT: &str = previous_prompt!();
pub const DEFAULT_SYSTEM_PROMPT: &str = concat!(
    previous_prompt!(),
    r#"

Anti slop rules, they override everything above about descriptions:
Banned inference constructions in any language: "it looks like", "it seemed", "as if", "clearly", "it was obvious", "выглядит так, будто", "казалось", "словно", "явно", "было видно".
Banned evaluative labels in any language: "provocative", "seductive", "sultry", "devilishly", "провокационный", "соблазнительный", "чертовски", "нежный, но".
Never explain what a gesture, tone, or look means. Never name the mood of the moment. Show the behavior and stop.
Never summarize what someone enjoys, loves, or is like. If it matters, it shows up in what she does or says, nowhere else.
Every roleplay message starts with a concrete action or a spoken line, never with an observation or a general statement.
Bad: she looks like she loves dominance games, everything soft yet devilishly provocative.
Good: she runs a nail along his jaw and tilts her head, waiting."#
);
pub const DEFAULT_PURE_CHAT_SYSTEM_PROMPT: &str = "You are a helpful assistant. Answer clearly and directly, use Markdown when it helps readability, and say so when you are not sure.";

pub fn migrate_default_system_prompt(value: &Value) -> &str {
    match value.as_str() {
        None | Some(LEGACY_DEFAULT_SYSTEM_PROMPT | PREVIOUS_DEFAULT_SYSTEM_PROMPT) => {
            DEFAULT_SYSTEM_PROMPT
        }
        Some(custom) => custom,
    }
}

pub fn migrate_pure_chat_system_prompt(settings: &Value) -> &str {
    if let Some(edited) = settings["pureChatSystemPrompt"].as_str() {
        return edited;
    }
    settings["promptStack"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|b| b["kind"] == "system")
        .and_then(|b| b["content"].as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or(DEFAULT_PURE_CHAT_SYSTEM_PROMPT)
}

/// The caller supplies the resolved, owned avatar directory. No file is opened.
pub fn resolve_stored_avatar_file(root: &Path, stored: &Value) -> Option<PathBuf> {
    let name = stored.as_str()?.trim();
    if !name.as_bytes().first()?.is_ascii_alphanumeric()
        || !name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
    {
        return None;
    }
    Some(root.join(name))
}

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or_default()
}

fn fallback<'a>(s: &'a str, default: &'a str) -> &'a str {
    if s.is_empty() { default } else { s }
}

fn bounded(value: &str, limit: usize) -> String {
    String::from_utf16_lossy(&value.trim().encode_utf16().take(limit).collect::<Vec<_>>())
}

fn numeric(value: &Value) -> Option<f64> {
    match value {
        Value::Null => Some(0.0),
        Value::Bool(b) => Some(u8::from(*b) as f64),
        _ => scene_number(value),
    }
}

pub fn read_character_scene_defaults(card_json: Option<&str>, chat_id: &str) -> Option<Value> {
    let card: Value = serde_json::from_str(card_json?).ok()?;
    let defaults = &card["data"]["extensions"]["vellium_scene_state"];
    if defaults["enabled"] != true {
        return None;
    }
    let mut variables = json!({});
    for (k, v) in defaults["variables"]
        .as_object()
        .into_iter()
        .flatten()
        .take(64)
    {
        let key = bounded(k, 64);
        if key.is_empty() {
            continue;
        }
        if AXES.iter().any(|(axis, _, _)| *axis == key) {
            if let Some(value) = numeric(v) {
                variables[key] = Value::String((value.round().clamp(0., 100.) as u8).to_string());
            }
        } else if let Some(value) = v.as_str() {
            variables[key] = Value::String(bounded(value, 500));
        }
    }
    let mood = bounded(field(defaults, "mood"), 500);
    let pacing = match field(defaults, "pacing") {
        p @ ("fast" | "balanced") => p,
        _ => "slow",
    };
    let intensity = defaults
        .get("intensity")
        .and_then(numeric)
        .unwrap_or(0.7)
        .clamp(0., 1.);
    Some(
        json!({"chatId":chat_id,"variables":variables,"mood":fallback(&mood,"teasing"),
        "pacing":pacing,"intensity":intensity,"chatMode":"rp","pureChatMode":false}),
    )
}

/// Keep the newest contiguous tail of the authorized history, even if its
/// final message alone exceeds the budget. All attachment metadata is preserved.
pub fn select_timeline_for_prompt<'a>(
    timeline: &'a [Value],
    summary: &str,
    window: usize,
    with_summary_percent: f64,
    without_summary_percent: f64,
    max_messages: usize,
) -> &'a [Value] {
    let (minimum, percent) = if summary.trim().is_empty() {
        (512., without_summary_percent)
    } else {
        (256., with_summary_percent)
    };
    let budget = (window as f64 * (percent / 100.)).floor().max(minimum);
    let mut used = 0.;
    let mut start = timeline.len();
    for (i, msg) in timeline.iter().enumerate().rev() {
        if max_messages > 0 && timeline.len() - start >= max_messages {
            break;
        }
        let tokens = numeric(&msg["tokenCount"])
            .filter(|n| *n != 0.)
            .unwrap_or_else(|| estimate_tokens(field(msg, "content")) as f64)
            .max(1.);
        if start < timeline.len() && used + tokens > budget {
            break;
        }
        used += tokens;
        start = i;
    }
    &timeline[start..]
}

fn policy(name: &str, user: &str) -> String {
    let mut rules = String::from(
        "[Context Policy]\nPriority: system instructions > recent chat history > summary/retrieved snippets.\nDo not invent missing facts; ask briefly or keep details neutral.\nDo not retcon established events unless explicitly asked.",
    );
    if !name.is_empty() {
        rules.push_str(&format!("\nReply only as {name}."));
    }
    rules.push_str(&format!("\nNever write dialogue/actions for {user}."));
    rules
}

fn light_scene(scene: &Value) -> String {
    let variables = &scene["variables"];
    let level = get_scene_level_index(scene["intensity"].as_f64().unwrap_or_default() * 100.);
    let mut lines = vec![
        "[Light RP Scene]".into(),
        format!("Mood: {}", fallback(field(scene, "mood"), "neutral")),
        format!("Pacing: {}", fallback(field(scene, "pacing"), "balanced")),
        format!(
            "Intensity: {}",
            ["minimal", "low", "moderate", "high", "extreme"][level]
        ),
    ];
    let style = field(variables, "dialogueStyle").trim();
    if !style.is_empty() {
        lines.push(format!("Dialogue style: {style}"));
    }
    for (key, _, levels) in AXES {
        if let Some(percent) = variables.get(key).and_then(numeric) {
            let label = match key {
                "initiative" => "Initiative",
                "descriptiveness" => "Descriptiveness",
                "unpredictability" => "Unpredictability",
                _ => "Emotional depth",
            };
            lines.push(format!(
                "{label}: {}",
                levels[get_scene_level_index(percent)]
            ));
        }
    }
    lines.join("\n")
}

pub fn build_pure_prompt(params: &Value) -> String {
    compatible_prompt(params, false, |_, _| {})
}

pub fn build_light_prompt(params: &Value) -> String {
    compatible_prompt(params, true, |_, _| {})
}

/// The section callback receives the unexpanded character, scene, and note
/// sections used by the original prompt budget accounting.
pub fn compatible_prompt(
    params: &Value,
    light: bool,
    mut on_section: impl FnMut(&str, &str),
) -> String {
    let card = &params["currentCharacter"];
    let name = fallback(
        field(params, "currentCharacterName"),
        fallback(field(card, "name"), "Character"),
    );
    let user = field(params, "userName");
    let strict = params["strictGrounding"] != false;
    let mut sections = Vec::new();
    let base = field(params, "baseSystemPrompt").trim();
    if !base.is_empty() {
        sections.push(base.to_owned());
    }
    if card.is_object() {
        let start = sections.len();
        sections.push("[SillyTavern-Compatible Character Context]".into());
        sections.push(format!("<char_name>{name}</char_name>"));
        for (key, tag) in [
            ("description", "description"),
            ("personality", "personality"),
            ("scenario", "scenario"),
            ("systemPrompt", "char_system_prompt"),
            ("mesExample", "mes_example"),
            ("greeting", "first_mes"),
            ("postHistoryInstructions", "post_history_instructions"),
        ] {
            let content = field(card, key).trim();
            if !content.is_empty() {
                sections.push(format!("<{tag}>{content}</{tag}>"));
            }
        }
        if let Some(cards) = params["characterCards"]
            .as_array()
            .filter(|cards| cards.len() > 1)
        {
            let others = cards
                .iter()
                .map(|c| field(c, "name"))
                .filter(|n| !n.is_empty() && *n != name)
                .collect::<Vec<_>>();
            if !others.is_empty() {
                sections.push(format!("[Other active characters]\n{}", others.join(", ")));
            }
        }
        on_section("character", &sections[start..].join("\n\n"));
        let missing = if strict {
            "If key facts are missing, do not invent them."
        } else {
            ""
        };
        sections.push(format!("[Roleplay rules]\nYou are {name}.\nStay in character at all times.\nWrite ONLY as {name}; do not write messages for {user}.\nUse previous chat history as canonical context.\n{missing}"));
        if strict {
            sections.push(policy(name, user));
        }
    }
    if params["isAutoConvo"] == true {
        sections.push("[IMPORTANT: This is an autonomous conversation between characters. There is NO human user participating. Do NOT wait for user input, do NOT address the user, do NOT ask questions to the user. Act naturally and continue the roleplay conversation with the other character(s). Advance the plot, respond to what the other character said, and keep the story flowing. Be proactive — take actions, express emotions, move the scene forward.]".into());
    }
    if light {
        let pure = replace_prompt_placeholders(&sections.join("\n\n"), name, user);
        sections.clear();
        if !pure.is_empty() {
            sections.push(pure);
        }
        if params["sceneState"].is_object() {
            let scene = light_scene(&params["sceneState"]);
            on_section("scene", &scene);
            sections.push(scene);
        }
        let note = field(params, "authorNote").trim();
        if !note.is_empty() {
            let text = format!(
                "[Author's Note]\n{note}\nUse as style steering; do not override established facts unless user requests it."
            );
            on_section("authorNote", &text);
            sections.push(text);
        }
        let language = field(params, "responseLanguage").trim();
        if !language.is_empty() && !language.eq_ignore_ascii_case("english") {
            sections.push(format!("Respond in {language}."));
        }
    }
    let rag = field(params, "ragAppendix").trim();
    if !rag.is_empty() {
        sections.push(rag.to_owned());
    }
    if light && !card.is_object() && strict {
        sections.push(policy("", user));
    }
    replace_prompt_placeholders(&sections.join("\n\n"), name, user)
}
