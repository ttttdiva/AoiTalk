//! Pure boundaries for Vellium 49be0c0 chat context and hybrid retrieval.
//! The caller supplies one authorized, attendance-filtered branch, sanitized
//! draft attachments and resolved provider settings. No network or DB access.
use super::{
    apply::content_hash,
    cards::{DEFAULT_SYSTEM_PROMPT, select_timeline_for_prompt},
    context::estimate_tokens,
    embeddings::{EmbeddingCache, EmbeddingError, EmbeddingHost, VectorOptions, cosine},
    lifecycle::{AbortError, AbortSignal},
    prompt::{
        build_message_array, coalesce_system_messages, default_prompt_blocks,
        merge_consecutive_roles, replace_prompt_placeholders, system_prompt_with_sections,
    },
    reasoning::{build_reasoning_aware_timeline, parse_reply_suggestions, plan_reply_suggestions},
    retrieval::{number, score_memories, select_memories, strings, text},
    tooling::prepare_provider_messages,
};
use regex::Regex;
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    sync::LazyLock,
};

fn array(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn clip(s: &str, n: usize) -> String {
    String::from_utf16_lossy(&s.encode_utf16().take(n).collect::<Vec<_>>())
}

pub trait RetrievalHost: EmbeddingHost {
    fn lexical(&self, scope: &Value, query: &str, limit: usize) -> Vec<(String, f64)>;
    fn candidates(&self, scope: &Value, lexical_ids: &[String], limit: usize) -> Vec<Value>;
}

/// The repository must enforce scope and visibility before limiting candidates.
/// Abort is terminal; unavailable optional embeddings leave lexical scoring intact.
pub async fn retrieve_memories(
    host: &mut impl RetrievalHost,
    cache: &mut EmbeddingCache,
    base: Option<&str>,
    local: bool,
    input: &Value,
    signal: &AbortSignal,
) -> Result<Value, AbortError> {
    static WORD: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[\p{L}\p{N}_-]{2,}").unwrap_or_else(|e| panic!("{e}")));
    if signal.aborted() || !host.current() {
        return Err(AbortError);
    }
    let started = host.now_ms();
    let query = text(&input["queryText"]);
    let scope = &input["scope"];
    let terms = WORD
        .find_iter(&query.to_lowercase())
        .take(12)
        .map(|m| format!("\"{}\"*", m.as_str()))
        .collect::<Vec<_>>()
        .join(" OR ");
    let mut ranks = json!({});
    let mut ids = Vec::new();
    for (id, rank) in host.lexical(scope, &terms, 120).into_iter().take(120) {
        if ranks.get(&id).is_none() {
            ids.push(id.clone())
        }
        ranks[id] = json!(rank);
    }
    let mut memories = host.candidates(scope, &ids, 256);
    memories.truncate(256);
    let mut timings = json!({"lexicalMs":host.now_ms().saturating_sub(started)});
    let mut semantic = json!({});
    if !memories.is_empty() && number(&input["weights"]["semantic"]) > 0.0 {
        let start = host.now_ms();
        let before = cache.metrics;
        let mut opts = VectorOptions {
            local,
            signal: signal.clone(),
            max_new: Some(24),
            ..Default::default()
        };
        let outcome = async {
            if let Some(q) = cache.embed_query(host, base, query, &opts).await? {
                let hashes: Vec<_> = memories
                    .iter()
                    .map(|m| content_hash(text(&m["content"])))
                    .collect();
                let items: Vec<_> = hashes
                    .iter()
                    .zip(&memories)
                    .map(|(hash, m)| (hash.as_str(), text(&m["content"])))
                    .collect();
                opts.dimension = Some(q.vector.len());
                let vectors = cache.ensure_vectors(host, base, &items, &opts).await?;
                for (m, hash) in memories.iter().zip(hashes) {
                    if let Some(vector) = vectors.get(&hash) {
                        semantic[text(&m["id"])] = json!(cosine(&q, vector))
                    }
                }
            }
            Ok::<(), EmbeddingError>(())
        }
        .await;
        if matches!(outcome, Err(EmbeddingError::Aborted)) || signal.aborted() || !host.current() {
            return Err(AbortError);
        }
        timings["semanticMs"] = json!(host.now_ms().saturating_sub(start));
        let prior = json!(before);
        for (k, v) in json!(cache.metrics).as_object().into_iter().flatten() {
            let delta = number(v) - number(&prior[k]);
            if delta > 0.0 {
                timings[k] = json!(delta as usize)
            }
        }
    }
    if signal.aborted() || !host.current() {
        return Err(AbortError);
    }
    let start = host.now_ms();
    let mut scoring = input.clone();
    scoring["lexicalRanks"] = ranks;
    let available = semantic.as_object().is_some_and(|m| !m.is_empty());
    scoring["semantic"] = semantic;
    let mut result = select_memories(&score_memories(&memories, &scoring), input);
    timings["scoreMs"] = json!(host.now_ms().saturating_sub(start));
    result["timings"] = timings;
    result["semantic"] = json!(available);
    result["considered"] = json!(memories.len());
    Ok(result)
}

pub fn normalize_config(raw: &Value) -> Value {
    let mut result = json!({});
    for (key, min, max) in [
        ("contextWindowSize", 512, 2097152),
        ("maxMessages", 0, 10000),
        ("maxOutputTokens", 1, 131072),
    ] {
        if let Some(value) = raw[key].as_f64() {
            result[key] = json!(value.floor().clamp(min as f64, max as f64) as usize)
        }
    }
    if raw["includeReasoning"].is_boolean() {
        result["includeReasoning"] = raw["includeReasoning"].clone()
    }
    if let Some(summary) = raw["summary"].as_str() {
        result["summary"] = json!(clip(summary, 100000))
    }
    if raw["excludedMessageIds"].is_array() {
        let mut seen = HashSet::new();
        result["excludedMessageIds"] = json!(
            strings(&raw["excludedMessageIds"])
                .filter(|id| id.encode_utf16().count() <= 100 && seen.insert(*id))
                .take(10000)
                .collect::<Vec<_>>()
        );
    }
    result
}

/// In-memory branch snapshot. A missing branch is never created by a preview.
#[derive(Clone)]
pub struct Branch {
    pub chat_id: String,
    pub branch_id: String,
    pub timeline: Vec<Value>,
    pub config: Value,
}

pub type ContextResult = Result<Value, u16>;

impl Branch {
    pub fn authorize(&self, chat: &str, requested: &Value) -> Result<(), u16> {
        if !requested.is_null()
            && (!requested.is_string() || text(requested).encode_utf16().count() > 100)
        {
            return Err(400);
        }
        if chat != self.chat_id
            || self.branch_id.is_empty()
            || (!text(requested).is_empty() && text(requested) != self.branch_id)
        {
            return Err(404);
        }
        Ok(())
    }
    pub fn configure(&mut self, patch: &Value, reset: bool, generating: bool) -> Result<(), u16> {
        if generating {
            return Err(409);
        }
        let valid: HashSet<_> = self
            .timeline
            .iter()
            .filter(|row| matches!(text(&row["role"]), "user" | "assistant"))
            .map(|row| text(&row["id"]))
            .collect();
        if array(&patch["excludedMessageIds"])
            .iter()
            .any(|id| id.as_str().is_none_or(|s| !valid.contains(s)))
        {
            return Err(400);
        }
        let mut raw = json!({});
        if !reset {
            raw = normalize_config(&self.config);
            for (k, v) in patch.as_object().into_iter().flatten() {
                raw[k] = v.clone()
            }
        }
        let mut config = normalize_config(&raw);
        if let Some(ids) = config
            .get_mut("excludedMessageIds")
            .and_then(Value::as_array_mut)
        {
            ids.retain(|id| valid.contains(text(id)))
        }
        self.config = config;
        Ok(())
    }

    /// The repository allocates new IDs for every row of the copied prefix.
    pub fn fork(
        &self,
        branch_id: &str,
        parent: &str,
        ids: &HashMap<String, String>,
    ) -> Result<Self, u16> {
        let end = self
            .timeline
            .iter()
            .position(|m| m["id"] == parent)
            .ok_or(404_u16)?;
        let mut timeline = self.timeline[..=end].to_vec();
        let mut seen = HashSet::new();
        for row in &mut timeline {
            let id = ids.get(text(&row["id"])).ok_or(400_u16)?;
            if id.is_empty() || !seen.insert(id) {
                return Err(400);
            }
            row["id"] = json!(id);
            row["branchId"] = json!(branch_id);
            if let Some(parent) = row["parentId"].as_str() {
                row["parentId"] = json!(ids.get(parent))
            }
        }
        let mut config = normalize_config(&self.config);
        if self.timeline[end + 1..]
            .iter()
            .any(|m| matches!(text(&m["role"]), "user" | "assistant") && m["deleted"] != true)
        {
            config["summary"] = json!("")
        }
        config["excludedMessageIds"] = json!(
            strings(&config["excludedMessageIds"])
                .filter_map(|id| ids.get(id))
                .filter(|id| seen.contains(*id))
                .collect::<Vec<_>>()
        );
        Ok(Self {
            chat_id: self.chat_id.clone(),
            branch_id: branch_id.into(),
            timeline,
            config,
        })
    }

    pub fn budget(&self, settings: &Value) -> Value {
        let config = normalize_config(&self.config);
        let window = config["contextWindowSize"]
            .as_u64()
            .or_else(|| settings["contextWindowSize"].as_u64().filter(|&v| v > 0))
            .unwrap_or(8192)
            .clamp(512, 2097152);
        let reserve = config["maxOutputTokens"]
            .as_u64()
            .or_else(|| {
                settings["samplerConfig"]["maxTokens"]
                    .as_u64()
                    .filter(|&v| v > 0)
            })
            .unwrap_or(2048);
        json!({"branchId":self.branch_id,"contextWindowSize":window,"reservedOutputTokens":reserve})
    }

    pub fn suggestions(
        &self,
        settings: &Value,
        provider: &Value,
        local: bool,
        user: &str,
        call: impl FnOnce(Value) -> Result<String, u16>,
    ) -> ContextResult {
        let request = plan_reply_suggestions(settings, Some(provider), local, &self.timeline, user)
            .map_err(|(status, _)| status)?;
        if request["suggestions"].is_array() {
            return Ok(request);
        }
        let message_id = request["messageId"].clone();
        let raw = call(request)?;
        Ok(json!({"messageId":message_id,"suggestions":parse_reply_suggestions(&raw)}))
    }
}

pub fn suggestion_settings(current: &Value, patch: &Value) -> Value {
    let mut out = json!({});
    for key in ["homeCharacterSuggestionsEnabled", "replySuggestionsEnabled"] {
        out[key] = json!(
            patch[key]
                .as_bool()
                .or_else(|| current[key].as_bool())
                .unwrap_or(false)
        )
    }
    out
}

/// attachments.ts selectFirstResponderByMention: the character whose name word appears
/// first in the message; ties keep the roster order. None without a mention.
pub fn first_responder_by_mention<'a>(content: &str, names: &[&'a str]) -> Option<&'a str> {
    static WORD: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[\p{L}\p{N}]+").unwrap_or_else(|_| unreachable!()));
    let words = |s: &str| -> Vec<String> {
        WORD.find_iter(&s.to_lowercase())
            .map(|m| m.as_str().to_owned())
            .collect()
    };
    let message = words(content);
    let mut first: HashMap<&str, usize> = HashMap::new();
    for (i, word) in message.iter().enumerate() {
        first.entry(word.as_str()).or_insert(i);
    }
    let mut best: Option<(usize, &str)> = None;
    for name in names {
        let raw = words(name);
        let long: Vec<_> = raw
            .iter()
            .filter(|w| w.encode_utf16().count() > 1)
            .collect();
        let candidates: Vec<&String> = if long.is_empty() {
            raw.iter().collect()
        } else {
            long
        };
        let Some(score) = candidates
            .iter()
            .filter_map(|w| first.get(w.as_str()).copied())
            .min()
        else {
            continue;
        };
        if best.is_none_or(|(b, _)| score < b) {
            best = Some((score, name));
        }
    }
    best.map(|(_, name)| name)
}

pub fn attachment_text(row: &Value) -> String {
    let files: Vec<_> = array(&row["attachments"])
        .iter()
        .filter(|a| a["type"] == "text" && !text(&a["content"]).trim().is_empty())
        .map(|a| {
            format!(
                "[{}]:\n{}",
                text(&a["filename"]),
                clip(text(&a["content"]), 4000)
            )
        })
        .collect();
    if files.is_empty() {
        String::new()
    } else {
        format!("\n\n---\n[Attached files]\n{}", files.join("\n\n"))
    }
}

pub fn persona(persona: &Value, user: &str) -> String {
    let lines: Vec<_> = [
        ("description", "Description"),
        ("personality", "Personality"),
        ("scenario", "Scenario"),
    ]
    .into_iter()
    .filter_map(|(key, label)| {
        persona[key]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(|s| format!("{label}: {s}"))
    })
    .collect();
    if lines.is_empty() {
        String::new()
    } else {
        format!("[User Persona]\nName: {user}\n{}", lines.join("\n"))
    }
}

#[derive(Default)]
struct Accounting {
    sections: Vec<Value>,
    tokens: usize,
    images: bool,
}
impl Accounting {
    fn add(&mut self, source: &str, s: &str) {
        if s.trim().is_empty() {
            return;
        }
        let n = estimate_tokens(s);
        self.tokens += n;
        if let Some(item) = self
            .sections
            .iter_mut()
            .find(|item| item["source"] == source)
        {
            item["text"] = json!(format!("{}\n\n{s}", text(&item["text"])));
            item["tokens"] = json!(number(&item["tokens"]) as usize + n);
        } else {
            self.sections
                .push(json!({"source":source,"text":s,"tokens":n}))
        }
    }
    fn account(
        &mut self,
        messages: &[Value],
        hints: &[(String, String)],
        files: &[(String, String)],
    ) {
        for message in messages {
            let system = message["role"] == "system";
            let mut rest = if let Some(parts) = message["content"].as_array() {
                self.images |= parts.iter().any(|p| p["type"] == "image_url");
                parts
                    .iter()
                    .filter_map(|p| p["text"].as_str())
                    .collect::<Vec<_>>()
                    .join("\n")
            } else {
                text(&message["content"]).to_owned()
            };
            for (source, s) in if system { hints } else { files } {
                let value = s.trim();
                if !value.is_empty()
                    && let Some(at) = rest.find(value)
                {
                    self.add(source, value);
                    rest.replace_range(at..at + value.len(), "");
                }
            }
            self.add(if system { "instructions" } else { "history" }, rest.trim());
            self.add("reasoning", text(&message["reasoning_content"]));
            let tools = array(&message["tool_history"])
                .iter()
                .map(|t| {
                    format!(
                        "{}({}) → {}",
                        text(&t["name"]),
                        text(&t["args"]),
                        text(&t["result"])
                    )
                })
                .collect::<Vec<_>>()
                .join("\n");
            self.add("history", &tools);
        }
        let n = messages.len() * 4 + 2;
        self.sections
            .push(json!({"source":"formatting","tokens":n,"text":""}));
        self.tokens += n;
    }
}

/// Budget a host-assembled speaker window using the same accounting as preview.
/// Only the number of retained dialogue messages crosses back to the caller.
pub fn fit_speaker_window(
    system: &str,
    without_memory: Option<&str>,
    dialogue: &[Value],
    window: usize,
    reserve: usize,
) -> Option<(usize, bool)> {
    let available = window.checked_sub(reserve)?;
    if dialogue.is_empty() {
        return None;
    }
    let cost = |message: &Value| {
        let mut accounting = Accounting::default();
        accounting.account(std::slice::from_ref(message), &[], &[]);
        accounting.tokens - 2 // reply prefix is charged once for the entire request
    };
    let instructions = |s: &str| cost(&json!({"role":"system","content":s}));
    let mut tokens = instructions(system) + 2 + dialogue.iter().map(cost).sum::<usize>();
    let drop_memory = tokens > available && without_memory.is_some();
    if let Some(base) = without_memory.filter(|_| drop_memory) {
        tokens = tokens - instructions(system) + instructions(base);
    }
    let mut start = 0;
    while tokens > available && start + 1 < dialogue.len() {
        tokens -= cost(&dialogue[start]);
        start += 1;
    }
    (tokens <= available).then_some((start, drop_memory))
}

/// buildChatContext's history choice for one speaker whose rows the host already
/// filtered by attendance: manual exclusions, maxMessages and the tail budget, with
/// the current message as the last candidate. Returns the kept row IDs (oldest
/// first, without the current message) and the preview history rows.
pub fn select_speaker_history(input: &Value) -> Value {
    let config = normalize_config(&input["config"]);
    let settings = &input["settings"];
    let reasoning = config["includeReasoning"]
        .as_bool()
        .unwrap_or(settings["includeReasoningInContext"] != false);
    let max = config["maxMessages"]
        .as_u64()
        .or_else(|| settings["contextMaxMessages"].as_u64())
        .unwrap_or_default() as usize;
    let window = (number(&input["window"]) as usize).max(1);
    let summary = text(&input["summary"]);
    let timeline = timeline(
        array(&input["rows"]),
        &json!({"draft":input["current"]}),
        reasoning,
    );
    let excluded: HashSet<_> = strings(&config["excludedMessageIds"]).collect();
    let candidates: Vec<_> = timeline
        .iter()
        .filter(|m| !excluded.contains(text(&m["id"])))
        .cloned()
        .collect();
    let percent =
        |key: &str, default: f64| settings[key].as_f64().unwrap_or(default).clamp(5.0, 95.0);
    let selected = select_timeline_for_prompt(
        &candidates,
        summary,
        window,
        percent("contextTailBudgetWithSummaryPercent", 35.0),
        percent("contextTailBudgetWithoutSummaryPercent", 75.0),
        max,
    );
    let included: HashSet<_> = selected.iter().map(|m| text(&m["id"])).collect();
    let positions: HashMap<_, _> = candidates
        .iter()
        .enumerate()
        .map(|(i, m)| (text(&m["id"]), i))
        .collect();
    let history: Vec<_> = timeline.iter().map(|m| {
        let id = text(&m["id"]);
        let reason = if excluded.contains(id) { "manual" } else if max > 0 && positions.get(id).is_some_and(|i| *i < candidates.len().saturating_sub(max)) { "limit" } else { "budget" };
        json!({"id":id,"role":m["role"],"content":clip(text(&m["content"]),500),"tokens":m["tokenCount"],"included":included.contains(id),"reason":reason})
    }).collect();
    let kept: Vec<_> = selected
        .iter()
        .map(|m| text(&m["id"]))
        .filter(|id| *id != "__draft__")
        .collect();
    json!({"selected":kept,"history":history,"maxMessages":max,"includeReasoning":reasoning,"config":config})
}

/// The preview's token accounting for an already assembled request. ``hints`` are
/// (source, text) pairs inside the instructions, as in buildChatContext's onSection;
/// files are the attachment texts inside the dialogue (the "attachments" section).
pub fn account_messages(
    messages: &[Value],
    hints: &[(String, String)],
    files: &[(String, String)],
) -> Value {
    let mut accounting = Accounting::default();
    accounting.account(messages, hints, files);
    json!({"sections":accounting.sections,"inputTokens":accounting.tokens,"hasImages":accounting.images})
}

fn compose(
    settings: &Value,
    request: &Value,
    selected: &[Value],
    summary: &str,
    merge: bool,
    character_context: &str,
) -> (Vec<Value>, Accounting) {
    let user = request["userPersona"]["name"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("User");
    let name = text(&settings["characterCard"]["name"]);
    let mut ctx = settings.clone();
    ctx["userName"] = json!(user);
    if !ctx["blocks"].is_array() {
        ctx["blocks"] = json!(default_prompt_blocks())
    }
    if !ctx["intensity"].is_number() {
        ctx["intensity"] = json!(0.5)
    }
    let default = text(&settings["defaultSystemPrompt"]);
    let character = text(&settings["characterCard"]["systemPrompt"]).trim();
    ctx["defaultSystemPrompt"] = json!(if !character.is_empty() {
        character
    } else if !default.is_empty() {
        default
    } else {
        DEFAULT_SYSTEM_PROMPT
    });
    let mut hints = Vec::new();
    let mut system = system_prompt_with_sections(&ctx, &[], None, |kind, s| {
        hints.push((kind.to_owned(), replace_prompt_placeholders(s, name, user)))
    });
    let persona = persona(&request["userPersona"], user);
    for (source, s) in [
        ("persona", persona.as_str()),
        ("instructions", text(&settings["runtimeSystemPrompt"])),
        ("rag", text(&settings["ragAppendix"])),
        ("characterState", character_context),
    ] {
        if !s.trim().is_empty() {
            system.push_str("\n\n");
            system.push_str(s);
            hints.push((source.into(), s.to_owned()))
        }
    }
    if !summary.is_empty() {
        hints.push(("summary".into(),format!("[Previous context summary]\nUse this as soft memory. Prefer recent visible messages when conflicts appear.\n{summary}")))
    }
    let mut files = Vec::new();
    let mut rows = selected.to_vec();
    for row in &mut rows {
        let file = attachment_text(row);
        if !file.is_empty() {
            files.push((
                "attachments".into(),
                replace_prompt_placeholders(&file, name, user),
            ))
        }
        row["content"] = json!(format!("{}{file}", text(&row["content"])));
    }
    let mut messages = build_message_array(
        &system,
        &rows,
        text(&settings["authorNote"]),
        summary,
        name,
        user,
        text(&settings["characterCard"]["postHistoryInstructions"]),
    );
    if merge {
        messages = merge_consecutive_roles(&messages)
    }
    messages = coalesce_system_messages(&messages);
    let mut accounting = Accounting::default();
    let official = settings["officialOpenAI"] == true;
    if official {
        for m in &mut messages {
            if let Some(map) = m.as_object_mut() {
                map.remove("reasoning_content");
            }
        }
    }
    accounting.account(&messages, &hints, &files);
    prepare_provider_messages(&mut messages, official);
    (messages, accounting)
}

fn timeline(rows: &[Value], draft: &Value, reasoning: bool) -> Vec<Value> {
    let mut history = rows.to_vec();
    let content = clip(text(&draft["draft"]), 100000);
    if !content.trim().is_empty() || !array(&draft["attachments"]).is_empty() {
        history.push(json!({"id":"__draft__","role":"user","content":content,"attachments":draft["attachments"],"characterName":draft["userPersona"]["name"]}))
    }
    let mut timeline = build_reasoning_aware_timeline(&history, reasoning);
    let mut kept = 0;
    for row in timeline.iter_mut().rev() {
        if !array(&row["toolHistory"]).is_empty() {
            kept += 1;
            if kept > 3
                && let Some(fields) = row.as_object_mut()
            {
                fields.remove("toolHistory");
            }
        }
        let calls = array(&row["toolHistory"]);
        let tools = calls
            .iter()
            .map(|c| {
                format!(
                    "{} {} {}",
                    text(&c["name"]),
                    text(&c["args"]),
                    text(&c["result"])
                )
            })
            .collect::<Vec<_>>()
            .join("\n");
        let n = estimate_tokens(&format!(
            "{}{}",
            text(&row["content"]),
            attachment_text(row)
        )) + estimate_tokens(text(&row["reasoningContent"]))
            + estimate_tokens(&tools)
            + calls.len() * 8
            + 4;
        row["tokenCount"] = json!(n);
    }
    timeline
}

impl Branch {
    fn assemble(&self, settings: &Value, request: &Value) -> Value {
        let config = normalize_config(&self.config);
        let budget = self.budget(settings);
        let window = number(&budget["contextWindowSize"]) as usize;
        let reserve = number(&budget["reservedOutputTokens"]) as usize;
        let reasoning = config["includeReasoning"]
            .as_bool()
            .unwrap_or(settings["includeReasoningInContext"] != false);
        let max = config["maxMessages"]
            .as_u64()
            .or_else(|| settings["contextMaxMessages"].as_u64())
            .unwrap_or_default() as usize;
        let summary = if settings["mayUseSharedSummary"] == false {
            ""
        } else {
            config["summary"]
                .as_str()
                .unwrap_or_else(|| text(&settings["contextSummary"]))
        };
        let timeline = timeline(&self.timeline, request, reasoning);
        let excluded: HashSet<_> = strings(&config["excludedMessageIds"]).collect();
        let candidates: Vec<_> = timeline
            .iter()
            .filter(|m| !excluded.contains(text(&m["id"])))
            .cloned()
            .collect();
        let percent =
            |key: &str, default: f64| settings[key].as_f64().unwrap_or(default).clamp(5.0, 95.0);
        let mut selected = select_timeline_for_prompt(
            &candidates,
            summary,
            window,
            percent("contextTailBudgetWithSummaryPercent", 35.0),
            percent("contextTailBudgetWithoutSummaryPercent", 75.0),
            max,
        );
        let mut appendix = text(&settings["characterContext"]);
        let merge = settings["mergeConsecutiveRoles"] == true || !excluded.is_empty();
        let (messages, accounting) = loop {
            let (messages, accounting) =
                compose(settings, request, selected, summary, merge, appendix);
            if accounting.tokens + reserve <= window {
                break (messages, accounting);
            }
            if !appendix.is_empty() {
                appendix = "";
                continue;
            }
            if selected.len() <= 1 {
                break (messages, accounting);
            }
            let mut excess = accounting.tokens + reserve - window;
            while selected.len() > 1 && excess > 0 {
                excess = excess.saturating_sub(number(&selected[0]["tokenCount"]) as usize);
                selected = &selected[1..];
            }
        };
        let included: HashSet<_> = selected.iter().map(|m| text(&m["id"])).collect();
        let positions: HashMap<_, _> = candidates
            .iter()
            .enumerate()
            .map(|(i, m)| (text(&m["id"]), i))
            .collect();
        let history:Vec<_>=timeline.iter().map(|m|{
            let id=text(&m["id"]);
            let reason=if excluded.contains(id){"manual"}else if max>0 && positions.get(id).is_some_and(|i|*i<candidates.len().saturating_sub(max)){"limit"}else{"budget"};
            json!({"id":id,"role":m["role"],"content":clip(text(&m["content"]),500),"tokens":m["tokenCount"],"included":included.contains(id),"reason":reason})
        }).collect();
        let mut result = json!({"branchId":self.branch_id,"model":settings["activeModel"],"config":config,
            "effective":{"contextWindowSize":window,"maxMessages":max,"includeReasoning":reasoning,"summary":summary},
            "inputTokens":accounting.tokens,"reservedOutputTokens":reserve,"availableTokens":window.saturating_sub(accounting.tokens+reserve),
            "overBudget":accounting.tokens+reserve>window,"countSource":"estimate","sections":accounting.sections,
            "history":history,"messages":messages,"hasImages":accounting.images,"hasTools":settings["hasTools"]==true});
        if let Some(last) = self
            .timeline
            .iter()
            .rev()
            .find(|m| m["role"] == "assistant" && m["generationStats"].is_object())
        {
            result["lastGeneration"] = last["generationStats"].clone()
        }
        result
    }

    /// Only an explicitly enabled, local OpenAI-compatible llama.cpp host
    /// may format and count a prompt. No generation endpoint is used here.
    pub fn preview(
        &self,
        settings: &Value,
        request: &Value,
        mut post: impl FnMut(&str, Value) -> Option<Value>,
    ) -> Value {
        let mut result = self.assemble(settings, request);
        if settings["local"] == true
            && settings["llamaCppManagementEnabled"] == true
            && settings["providerType"] == "openai"
            && result["hasImages"] != true
            && result["hasTools"] != true
        {
            let mut body = json!({"messages":result["messages"],"add_generation_prompt":true});
            if settings["chatTemplateKwargs"].is_object() {
                body["chat_template_kwargs"] = settings["chatTemplateKwargs"].clone()
            }
            if let Some(template) = post("/apply-template", body)
                && let Some(prompt) = template["prompt"].as_str()
                && let Some(data) = post(
                    "/tokenize",
                    json!({"content":prompt,"add_special":true,"parse_special":true}),
                )
                && let Some(tokens) = data["tokens"].as_array()
            {
                let total = tokens.len() + number(&result["reservedOutputTokens"]) as usize;
                let window = number(&result["effective"]["contextWindowSize"]) as usize;
                result["inputTokens"] = json!(tokens.len());
                result["countSource"] = json!("tokenizer");
                result["overBudget"] = json!(total > window);
                result["availableTokens"] = json!(window.saturating_sub(total));
            }
        }
        for m in result["messages"].as_array_mut().into_iter().flatten() {
            for part in m["content"].as_array_mut().into_iter().flatten() {
                if part["type"] == "image_url" {
                    part["image_url"] = json!({"url":"[image]"})
                }
            }
        }
        result
    }

    /// Build both attempts from the same frozen prompt. An unsupported option
    /// can be retried only before a successful stream, never after partial output.
    pub fn stream(
        &self,
        settings: &Value,
        request: &Value,
        mut send: impl FnMut(Value) -> (u16, Value),
    ) -> ContextResult {
        let plan = self.assemble(settings, request);
        if plan["overBudget"] == true {
            return Err(400);
        }
        let mut body = json!({"model":plan["model"],"messages":plan["messages"],"max_tokens":plan["reservedOutputTokens"],"stream":true,"stream_options":{"include_usage":true}});
        let (mut status, mut response) = send(body.clone());
        if matches!(status, 400 | 422) {
            let error = response.to_string().to_lowercase();
            if (error.contains("stream_options") || error.contains("include_usage"))
                && [
                    "unknown",
                    "unsupported",
                    "unexpected",
                    "extra",
                    "not permitted",
                    "not allowed",
                    "unrecognized",
                ]
                .iter()
                .any(|p| error.contains(p))
            {
                if let Some(map) = body.as_object_mut() {
                    map.remove("stream_options");
                }
                (status, response) = send(body);
            }
        }
        if (200..300).contains(&status) {
            Ok(response)
        } else {
            Err(status)
        }
    }
}

/// Provider event tracker. Times are milliseconds on one monotonic clock.
/// Usage may arrive on a terminal chunk whose choices array is empty.
#[derive(Default)]
pub struct GenerationTracker {
    usage: Value,
    timings: Value,
    streamed: String,
    first: Option<(u64, usize)>,
    last: u64,
}
impl GenerationTracker {
    pub fn observe(&mut self, chunk: &Value, delta: &str, at: u64) {
        for (target, key) in [(&mut self.usage, "usage"), (&mut self.timings, "timings")] {
            for (k, v) in chunk[key].as_object().into_iter().flatten() {
                target[k] = v.clone()
            }
        }
        if !delta.is_empty() {
            self.first
                .get_or_insert_with(|| (at, estimate_tokens(delta)));
            self.last = at;
            self.streamed.push_str(delta);
        }
    }
    pub fn finish(self, content: &str, started: u64, completed: u64) -> Value {
        let nonnegative = |v: &Value| v.as_f64().filter(|n| *n >= 0.0);
        let predicted = nonnegative(&self.timings["predicted_n"]);
        let provided = nonnegative(&self.usage["completion_tokens"]).or(predicted);
        let units = estimate_tokens(if self.streamed.is_empty() {
            content
        } else {
            &self.streamed
        });
        let output = provided.unwrap_or(units as f64);
        let provider_ms = nonnegative(&self.timings["predicted_ms"]).filter(|v| *v > 0.0);
        let mut stats = json!({"outputTokens":output as u64,"tokenSource":if provided.is_some(){"provider"}else{"estimate"},"totalMs":completed.saturating_sub(started)});
        for (key, v) in [
            ("inputTokens", &self.usage["prompt_tokens"]),
            (
                "reasoningTokens",
                &self.usage["completion_tokens_details"]["reasoning_tokens"],
            ),
            (
                "cachedTokens",
                &self.usage["prompt_tokens_details"]["cached_tokens"],
            ),
        ] {
            if nonnegative(v).is_some() {
                stats[key] = v.clone()
            }
        }
        if let Some((first, _)) = self.first {
            stats["firstTokenMs"] = json!(first.saturating_sub(started))
        }
        let measured = self
            .first
            .and_then(|(first, _)| self.last.checked_sub(first))
            .filter(|&v| v > 0)
            .map(|v| v as f64);
        if let Some(ms) = provider_ms.or(measured) {
            stats["decodeMs"] = json!(ms as u64);
            let remaining = (1.0
                - self.first.map_or(0, |(_, n)| n) as f64
                    / estimate_tokens(&self.streamed).max(1) as f64)
                .max(0.0);
            let numerator = provider_ms.and(predicted);
            let speed = numerator.unwrap_or(output * remaining) * 1000.0 / ms;
            if speed.is_finite() && speed > 0.0 {
                stats["tokensPerSecond"] = json!(speed);
                stats["speedSource"] = json!(if numerator.is_some() {
                    "provider"
                } else {
                    "measured"
                });
            }
        }
        stats
    }
}

pub fn edit_message(row: &mut Value, content: &str) {
    if let Some(fields) = row.as_object_mut() {
        for k in [
            "generationStats",
            "generationDurationMs",
            "generationStartedAt",
            "generationCompletedAt",
        ] {
            fields.remove(k);
        }
        row["content"] = json!(content);
        row["tokenCount"] = json!(estimate_tokens(content));
        row["tokenCountSource"] = json!("estimate");
    }
}
