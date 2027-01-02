//! In-memory port of Vellium 49be0c0 chatOrchestrator, replyVariants,
//! repository and contentHandlers for an already authorized single-speaker
//! snapshot. The host owns IDs, authentication, durable transactions and abort
//! signals. No network, database, or background task is started here.
use super::{
    cards::{DEFAULT_PURE_CHAT_SYSTEM_PROMPT, build_pure_prompt},
    chat_context::Branch,
    generation::{stream_error_message, stream_text_delta},
    prompt::{build_message_array, build_system_prompt},
    reasoning::{
        RP_REASONING_SYSTEM_PROMPT, append_rp_reasoning_turn_guard, build_reasoning_aware_timeline,
        inline_rp_reasoning_history,
    },
};
use serde_json::{Value, json};

pub fn rename_branch(branches: &mut [BranchEntry], id: &str, name: &str) -> Result<(), u16> {
    let normalized = name.split_whitespace().collect::<Vec<_>>().join(" ");
    if !(1..=80).contains(&normalized.encode_utf16().count()) {
        return Err(400);
    }
    let branch = branches
        .iter_mut()
        .find(|b| b.snapshot.branch_id == id)
        .ok_or(404u16)?;
    branch.name = normalized;
    Ok(())
}

pub struct BranchEntry {
    pub snapshot: Branch,
    pub name: String,
    pub parent_message_id: Option<String>,
}

/// Branches belong to a single chat and are ordered by creation time.
pub fn delete_branch<'a>(
    branches: &'a mut Vec<BranchEntry>,
    id: &str,
) -> Result<&'a str, (u16, &'static str)> {
    let index = branches
        .iter()
        .position(|b| b.snapshot.branch_id == id)
        .ok_or((404u16, "Branch not found"))?;
    if branches.len() == 1 {
        return Err((409, "The last branch cannot be deleted"));
    }
    branches.remove(index);
    Ok(&branches[0].snapshot.branch_id)
}

fn field<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}

fn history(rows: &[Value], config: &Value) -> Vec<Value> {
    let excluded = config["excludedMessageIds"].as_array();
    build_reasoning_aware_timeline(rows, config["includeReasoning"] != false)
        .into_iter()
        .filter(|r| !excluded.is_some_and(|ids| ids.contains(&r["id"])))
        .collect()
}

pub fn compress_fallback(branch: &mut Branch, limit: usize) -> String {
    fn first_line(s: &str) -> String {
        let units = s
            .split('\n')
            .next()
            .unwrap_or_default()
            .encode_utf16()
            .take(80)
            .collect::<Vec<_>>();
        String::from_utf16_lossy(&units)
    }
    let rows = history(&branch.timeline, &branch.config);
    let start = if limit == 0 {
        0
    } else {
        rows.len().saturating_sub(limit)
    };
    let summary = rows[start..]
        .iter()
        .map(|r| {
            let mut line = format!("{}: {}", field(r, "role"), first_line(field(r, "content")));
            let note = field(r, "reasoningContent");
            if !note.is_empty() {
                line.push_str(" | reasoning: ");
                line.push_str(&first_line(note));
            }
            line
        })
        .collect::<Vec<_>>()
        .join("\n");
    branch.config["summary"] = json!(summary);
    summary
}

/// The timeline must be filtered by speaker visibility before entering here.
pub fn prompt_messages(rows: &[Value], config: &Value, settings: &Value) -> Vec<Value> {
    let pure = settings["chatMode"] == "pure_chat" || settings["pureChatMode"] == true;
    let rp = !pure && settings["rpReasoningEnabled"] == true;
    let mut system = if pure {
        build_pure_prompt(
            &json!({"baseSystemPrompt":settings["pureChatSystemPrompt"].as_str().unwrap_or(DEFAULT_PURE_CHAT_SYSTEM_PROMPT),
            "currentCharacter":settings["characterCard"],"userName":settings["userName"]}),
        )
    } else {
        build_system_prompt(
            &json!({"blocks":settings["promptStack"],"defaultSystemPrompt":settings["defaultSystemPrompt"],
            "characterCard":settings["characterCard"],"userName":settings["userName"]}),
            &[],
        )
    };
    let mut rows = history(rows, config);
    if rp {
        system.push_str("\n\n");
        system.push_str(RP_REASONING_SYSTEM_PROMPT);
        for row in rows.iter_mut().filter(|r| r["role"] == "assistant") {
            let inline = inline_rp_reasoning_history(
                field(row, "content"),
                row["reasoningContent"].as_str(),
            );
            row["content"] = inline["content"].clone();
            if let Some(obj) = row.as_object_mut() {
                obj.remove("reasoningContent");
            }
        }
    }
    let messages = build_message_array(
        &system,
        &rows,
        if pure {
            ""
        } else {
            field(settings, "authorNote")
        },
        field(config, "summary"),
        field(&settings["characterCard"], "name"),
        field(settings, "userName"),
        field(&settings["characterCard"], "postHistoryInstructions"),
    );
    if rp {
        append_rp_reasoning_turn_guard(&messages)
    } else {
        messages
    }
}

/// Only the most recent turn can be switched. Each alternative owns its
/// associated tool/trace rows. Earlier hidden variants never enter prompts.
pub struct Timeline {
    branch: Branch,
    alternatives: Vec<Vec<Value>>,
    selected: usize,
}

impl Timeline {
    pub fn new(branch: Branch) -> Self {
        Self {
            branch,
            alternatives: Vec::new(),
            selected: 0,
        }
    }
    pub fn snapshot(&self) -> &Branch {
        &self.branch
    }
    pub fn into_branch(self) -> Branch {
        self.branch
    }

    fn tail(&self) -> Option<usize> {
        self.branch
            .timeline
            .iter()
            .rposition(|m| matches!(field(m, "role"), "user" | "assistant"))
    }

    pub fn rows(&self) -> Vec<Value> {
        let mut visible = self.branch.timeline.clone();
        if self.alternatives.len() > 1
            && let Some(i) = self.tail()
        {
            visible[i]["variants"] = json!({"index":self.selected,"count":self.alternatives.len()});
        }
        visible
    }

    pub fn select(&mut self, current_id: &str, direction: i8) -> Result<(), u16> {
        let tail = self.tail().ok_or(409u16)?;
        let current = &self.branch.timeline[tail];
        if current["role"] != "assistant" || current["id"] != current_id {
            return Err(409);
        }
        if !matches!(direction, -1 | 1) {
            return Err(400);
        }
        let next = self
            .selected
            .checked_add_signed(direction as isize)
            .ok_or(400u16)?;
        let replacement = self.alternatives.get(next).ok_or(400u16)?;
        self.branch.timeline.truncate(tail);
        self.branch.timeline.extend_from_slice(replacement);
        self.branch.config["summary"] = json!("");
        self.selected = next;
        Ok(())
    }

    fn check_id(&self, id: &str) -> Result<(), u16> {
        if id.trim().is_empty() {
            return Err(400);
        }
        if self
            .branch
            .timeline
            .iter()
            .chain(self.alternatives.iter().flatten())
            .any(|m| m["id"] == id)
        {
            return Err(409);
        }
        Ok(())
    }

    pub fn send(&mut self, id: &str, content: &str) -> Result<Pending<'_>, u16> {
        self.check_id(id)?;
        self.alternatives.clear();
        self.selected = 0;
        self.branch.timeline.push(
            json!({"id":id,"branchId":self.branch.branch_id,"role":"user","content":content}),
        );
        self.regenerate()
    }

    pub fn regenerate(&mut self) -> Result<Pending<'_>, u16> {
        let tail = self.tail().ok_or(400u16)?;
        let end = if self.branch.timeline[tail]["role"] == "assistant" {
            tail
        } else {
            self.branch.timeline.len()
        };
        Ok(Pending {
            timeline: self,
            end,
            buffer: String::new(),
        })
    }
}

/// A pending response borrows the snapshot exclusively. Drop, error, or
/// interruption discards the buffer. Only finish can install an assistant row.
pub struct Pending<'a> {
    timeline: &'a mut Timeline,
    end: usize,
    buffer: String,
}

impl Pending<'_> {
    fn prefix(&self) -> &[Value] {
        &self.timeline.branch.timeline[..self.end]
    }

    pub fn prompt(&self, settings: &Value) -> Vec<Value> {
        let mut config = self.timeline.branch.config.clone();
        if self.end < self.timeline.branch.timeline.len() {
            config["summary"] = json!("");
        }
        prompt_messages(self.prefix(), &config, settings)
    }

    pub fn fallback(mut self, id: &str) -> Result<Value, u16> {
        let user = self
            .prefix()
            .iter()
            .rev()
            .find(|m| m["role"] == "user")
            .map(|r| field(r, "content"))
            .filter(|s| !s.is_empty())
            .unwrap_or("...");
        self.buffer = format!("[No provider configured] Echo: {user}");
        self.finish(id)
    }

    pub fn delta(&mut self, text: &str) -> Value {
        self.buffer.push_str(text);
        json!({"type":"delta","chatId":self.timeline.branch.chat_id,"delta":text})
    }

    pub fn abort(self) -> Value {
        json!({"type":"done","chatId":self.timeline.branch.chat_id,"interrupted":true})
    }

    pub fn stream(
        mut self,
        id: &str,
        chunks: impl IntoIterator<Item = Value>,
        mut stopped: impl FnMut() -> bool,
        mut emit: impl FnMut(Value),
    ) -> Result<(), u16> {
        for chunk in chunks {
            if stopped() {
                emit(self.abort());
                return Ok(());
            }
            if !chunk["error"].is_null() {
                emit(
                    json!({"type":"error","chatId":self.timeline.branch.chat_id,"error":stream_error_message(&chunk)}),
                );
                return Ok(());
            }
            let text = stream_text_delta(&chunk);
            if !text.is_empty() {
                emit(self.delta(&text));
            }
        }
        if stopped() {
            emit(self.abort());
        } else {
            emit(self.finish(id)?);
        }
        Ok(())
    }

    pub fn finish(self, id: &str) -> Result<Value, u16> {
        self.timeline.check_id(id)?;
        if self.buffer.trim().is_empty() {
            return Err(400);
        }
        let parent = self
            .prefix()
            .iter()
            .rev()
            .find(|r| r["role"] == "user")
            .map(|r| r["id"].clone());
        let branch = &mut self.timeline.branch;
        if self.end < branch.timeline.len() {
            let previous = branch.timeline.split_off(self.end);
            if self.timeline.alternatives.is_empty() {
                self.timeline.alternatives.push(previous);
            }
            branch.config["summary"] = json!("");
        }
        let reply = json!({"role":"assistant","id":id,"parentId":parent,"branchId":branch.branch_id,"content":self.buffer});
        if !self.timeline.alternatives.is_empty() {
            self.timeline.selected = self.timeline.alternatives.len();
            self.timeline.alternatives.push(vec![reply.clone()]);
        }
        branch.timeline.push(reply);
        Ok(json!({"type":"done","chatId":branch.chat_id}))
    }
}
