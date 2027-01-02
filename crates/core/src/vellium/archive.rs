//! Vellium 49be0c0 routes/characters, routes/chats and modules/chat/exportChat.
//! Pure projections of a single owner's authorized records. Caller supplies IDs,
//! timestamps and resolved branch snapshots. No file, network or database access.
use super::{
    cards::{read_character_scene_defaults, resolve_stored_avatar_file},
    chat_context::Branch,
    lorebooks::parse_character_lore_book,
    migration::{CharacterCardData, MigrationError, import_card},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
};

#[derive(Clone, Debug, PartialEq)]
pub struct LinkedBook {
    pub id: String,
    pub source_character_id: String,
    pub data: Value,
}

#[derive(Clone, Debug, PartialEq)]
pub struct StoredCharacter {
    pub id: String,
    pub card: CharacterCardData,
    pub book: Option<LinkedBook>,
    pub sort_order: usize,
    // Retain exact bytes for bundled update comparisons, never as local authority.
    raw: String,
    avatar: Option<String>,
}

fn parse(raw: &str) -> Result<(CharacterCardData, Option<Value>), MigrationError> {
    let input: Value = serde_json::from_str(raw).map_err(|_| MigrationError::Card)?;
    if input["spec"] != "chara_card_v2" {
        return Err(MigrationError::Card);
    }
    let imported = import_card(&input)?;
    Ok((imported.card, parse_character_lore_book(&input["data"])))
}

impl StoredCharacter {
    /// Restore only an independently owned server-side filename. Legacy rows
    /// may contain paths that must never become URLs or cleanup candidates.
    pub fn restore_stored_avatar(&mut self, root: &Path, previous: &Value) {
        self.avatar = resolve_stored_avatar_file(root, previous)
            .and_then(|p| p.file_name()?.to_str().map(str::to_owned));
    }
    pub fn avatar_url(&self) -> Option<String> {
        self.avatar
            .as_ref()
            .map(|name| format!("/api/avatars/{name}"))
    }

    /// Pure replacement plan. Only a previously stored server filename may be
    /// returned as a cleanup candidate. The card's own avatar is never consulted.
    pub fn replace_avatar(
        &mut self,
        root: &Path,
        filename: &str,
    ) -> Result<Option<PathBuf>, MigrationError> {
        if resolve_stored_avatar_file(root, &json!(filename)).is_none() {
            return Err(MigrationError::Identity);
        }
        let old = self.avatar.replace(filename.trim().to_owned());
        Ok(resolve_stored_avatar_file(root, &json!(old)))
    }

    /// Compare the exact persisted bytes, independently preserving a changed
    /// linked book, the character's identity, order, avatar, and external links.
    pub fn upgrade(
        &mut self,
        previous_sha256: &str,
        next_raw: &str,
    ) -> Result<bool, MigrationError> {
        if previous_sha256.len() != 64
            || !previous_sha256
                .bytes()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        {
            return Err(MigrationError::Card);
        }
        let actual = Sha256::digest(self.raw.as_bytes());
        if !actual
            .iter()
            .zip(previous_sha256.as_bytes().as_chunks::<2>().0.iter())
            .all(|(b, hex)| {
                const DIGITS: &[u8] = b"0123456789abcdef";
                *hex == [DIGITS[(b >> 4) as usize], DIGITS[(b & 15) as usize]]
            })
        {
            return Ok(false);
        }
        let (old_card, old_book) = parse(&self.raw)?;
        if self.card != old_card {
            return Ok(false);
        }
        let (card, next_book) = parse(next_raw)?;
        if let (Some(link), Some(old), Some(new)) = (&mut self.book, old_book, next_book)
            && link.source_character_id == self.id
            && link.data == old
        {
            link.data = new;
        }
        self.raw = next_raw.to_owned();
        self.card = card;
        Ok(true)
    }
}

#[derive(Clone, Default, Debug, PartialEq)]
pub struct CharacterLibrary(Vec<StoredCharacter>);

impl CharacterLibrary {
    /// Rebuild the manual ordering from a previously staged owner snapshot.
    /// DB row order is irrelevant. Imported cards never supply avatar paths.
    pub fn restore(mut rows: Vec<StoredCharacter>) -> Result<Self, MigrationError> {
        let mut ids = HashSet::new();
        let mut books = HashSet::new();
        rows.sort_by_key(|r| r.sort_order);
        for (index, row) in rows.iter().enumerate() {
            if row.id.trim().is_empty() || !ids.insert(&row.id) || row.sort_order != index + 1 {
                return Err(MigrationError::Identity);
            }
            if let Some(book) = &row.book
                && (book.source_character_id != row.id
                    || book.id.is_empty()
                    || !books.insert(&book.id))
            {
                return Err(MigrationError::Conflict);
            }
        }
        Ok(Self(rows))
    }
    pub fn rows(&self) -> &[StoredCharacter] {
        &self.0
    }
    pub fn get_mut(&mut self, id: &str) -> Option<&mut StoredCharacter> {
        self.0.iter_mut().find(|row| row.id == id)
    }

    pub fn prepend(
        &mut self,
        id: &str,
        raw: &str,
        book_id: Option<&str>,
    ) -> Result<(), MigrationError> {
        if id.trim().is_empty() || self.0.iter().any(|c| c.id == id) {
            return Err(MigrationError::Identity);
        }
        let (card, parsed) = parse(raw)?;
        let book = if let Some(data) = parsed {
            let book_id = book_id
                .filter(|s| !s.trim().is_empty())
                .ok_or(MigrationError::Identity)?;
            if self
                .0
                .iter()
                .any(|c| c.book.as_ref().is_some_and(|b| b.id == book_id))
            {
                return Err(MigrationError::Conflict);
            }
            Some(LinkedBook {
                id: book_id.into(),
                source_character_id: id.into(),
                data,
            })
        } else {
            None
        };
        for row in &mut self.0 {
            row.sort_order += 1;
        }
        self.0.insert(
            0,
            StoredCharacter {
                id: id.into(),
                card,
                book,
                sort_order: 1,
                raw: raw.into(),
                avatar: None,
            },
        );
        Ok(())
    }

    pub fn reorder(&mut self, ids: &[&str]) -> Result<(), MigrationError> {
        let order: HashMap<_, _> = ids
            .iter()
            .map(|s| s.trim())
            .filter(|id| !id.is_empty())
            .enumerate()
            .map(|(i, id)| (id, i + 1))
            .collect();
        if !(1..=10000).contains(&ids.len())
            || order.len() != ids.len()
            || order.len() != self.0.len()
            || self.0.iter().any(|c| !order.contains_key(c.id.as_str()))
        {
            return Err(MigrationError::Identity);
        }
        for c in &mut self.0 {
            c.sort_order = order[c.id.as_str()];
        }
        self.0.sort_by_key(|c| c.sort_order);
        Ok(())
    }

    pub fn scene_defaults(&self, chat_id: &str, ids: &[&str]) -> Option<Value> {
        let primary = *ids.first()?;
        let row = self.0.iter().find(|row| row.id == primary)?;
        read_character_scene_defaults(Some(&row.raw), chat_id)
    }
}

pub struct ExportBranch<'a> {
    pub branch: &'a Branch,
    pub name: &'a str,
    pub parent_message_id: Option<&'a str>,
    pub created_at: &'a str,
}

pub struct ChatArchive<'a> {
    pub id: &'a str,
    pub title: &'a str,
    pub created_at: &'a str,
    pub character_ids: &'a [&'a str],
    pub lorebook_ids: &'a [&'a str],
    pub auto_conversation: bool,
    pub context_summary: &'a str,
    pub branches: &'a [ExportBranch<'a>],
    pub prompt_blocks: &'a [Value],
    pub scene_state: Option<&'a Value>,
}

fn participant(kind: &str, name: &str, character: Option<&StoredCharacter>) -> Value {
    let key = character
        .map(|c| c.id.clone())
        .unwrap_or_else(|| name.trim().to_lowercase());
    json!({"id":format!("{kind}:{key}"),"kind":kind,"name":name,
        "characterId":character.map(|c|&c.id),"avatarUrl":character.and_then(StoredCharacter::avatar_url)})
}

fn speaker(row: &Value, characters: &[&StoredCharacter]) -> Value {
    let name = row["characterName"].as_str().unwrap_or_default().trim();
    match row["role"].as_str() {
        Some("system") => participant("system", "System", None),
        Some("tool") => participant("tool", "Tool", None),
        Some("user") => participant("user", if name.is_empty() { "User" } else { name }, None),
        _ => {
            let matched = if name.is_empty() {
                (characters.len() == 1).then(|| characters[0])
            } else {
                let lower = name.to_lowercase();
                characters
                    .iter()
                    .rev()
                    .copied()
                    .find(|c| c.card.name.to_lowercase() == lower)
            };
            match matched {
                Some(c) => participant("character", &c.card.name, Some(c)),
                None => participant(
                    "character",
                    if name.is_empty() { "Assistant" } else { name },
                    None,
                ),
            }
        }
    }
}

/// The timeline already uses messageToJson keys. Never serialize internal
/// reasoning, tool credentials, hidden branch state, or arbitrary row fields.
fn public_message(row: &Value, branch: &Branch) -> Value {
    let mut message = json!({"id":row["id"],"chatId":branch.chat_id,"branchId":branch.branch_id,
        "role":row["role"],"content":row["content"],"tokenCount":row["tokenCount"],
        "tokenCountSource":if row["tokenCountSource"]=="tokenizer"{"tokenizer"}else{"estimate"},
        "attachments":row["attachments"].as_array().cloned().unwrap_or_default(),
        "ragSources":row["ragSources"].as_array().cloned().unwrap_or_default(),
        "createdAt":row["createdAt"],"parentId":row["parentId"]});
    for key in [
        "characterName",
        "generationStats",
        "generationStartedAt",
        "generationCompletedAt",
        "generationDurationMs",
    ] {
        if !row[key].is_null() {
            message[key] = row[key].clone();
        }
    }
    message
}

impl ChatArchive<'_> {
    pub fn filename(&self) -> String {
        let mut cleaned = String::new();
        let mut invalid = false;
        for ch in self.title.chars() {
            if "\\/:*?\"<>|".contains(ch) || ch.is_control() && !ch.is_whitespace() {
                if !invalid {
                    cleaned.push('-');
                }
                invalid = true;
            } else {
                cleaned.push(ch);
                invalid = false;
            }
        }
        let title = cleaned.split_whitespace().collect::<Vec<_>>().join(" ");
        let title = String::from_utf16_lossy(&title.encode_utf16().take(80).collect::<Vec<_>>());
        format!(
            "{}.vellium-chat.json",
            if title.is_empty() { "chat" } else { &title }
        )
    }

    /// Branch timeline order is authoritative, as in getTimelineRows. Each
    /// snapshot must be scoped to this chat before anything is exported.
    pub fn export(
        &self,
        library: &CharacterLibrary,
        requested: Option<&str>,
        now: &str,
    ) -> Result<Value, MigrationError> {
        let mut ordered = self.branches.iter().collect::<Vec<_>>();
        ordered.sort_by_key(|b| b.created_at);
        let active = ordered
            .iter()
            .find(|b| Some(b.branch.branch_id.as_str()) == requested)
            .or_else(|| ordered.first())
            .ok_or(MigrationError::Identity)?;
        let active_id = &active.branch.branch_id;
        let mut branches = Vec::new();
        let mut groups = json!({});
        for item in &ordered {
            let b = item.branch;
            b.authorize(self.id, &Value::Null)
                .map_err(|_| MigrationError::Identity)?;
            if groups.get(&b.branch_id).is_some() {
                return Err(MigrationError::Conflict);
            }
            let mut messages = Vec::new();
            for row in &b.timeline {
                if row["deleted"] == true || row["deleted"] == 1 {
                    continue;
                }
                if (!row["chatId"].is_null() && row["chatId"] != self.id)
                    || (!row["branchId"].is_null() && row["branchId"] != b.branch_id)
                {
                    return Err(MigrationError::Identity);
                }
                messages.push(public_message(row, b));
            }
            groups[&b.branch_id] = Value::Array(messages);
            branches.push(json!({"id":b.branch_id,"name":item.name,"chatId":self.id,
                "parentMessageId":item.parent_message_id,"createdAt":item.created_at,"contextConfig":b.config}));
        }
        let mut branch_ids = ordered
            .iter()
            .map(|b| &b.branch.branch_id)
            .collect::<Vec<_>>();
        branch_ids.sort();
        let messages: Vec<_> = branch_ids
            .into_iter()
            .flat_map(|id| groups[id].as_array().into_iter().flatten())
            .collect();
        let characters: Vec<_> = self
            .character_ids
            .iter()
            .filter_map(|id| library.rows().iter().find(|c| c.id == *id))
            .collect();
        let mut participants = Vec::new();
        let mut seen = HashSet::new();
        for person in characters
            .iter()
            .map(|c| participant("character", &c.card.name, Some(c)))
            .chain(messages.iter().map(|row| speaker(row, &characters)))
        {
            if seen.insert(person["id"].as_str().unwrap_or_default().to_owned()) {
                participants.push(person);
            }
        }
        let conversation:Vec<_>=groups[active_id].as_array().into_iter().flatten().enumerate().map(|(i,m)|{
            let person=speaker(m,&characters);
            json!({"sequence":i+1,"id":m["id"],"role":m["role"],"speakerId":person["id"],
                "speakerName":person["name"],"characterId":person["characterId"],"content":m["content"],
                "attachments":m["attachments"],"tokenCount":m["tokenCount"],"createdAt":m["createdAt"],"parentId":m["parentId"]})
        }).collect();
        let summary = active.branch.config["summary"]
            .as_str()
            .unwrap_or(self.context_summary);
        Ok(
            json!({"format":"vellium.chat.export","version":2,"exportedAt":now,
            "chat":{"id":self.id,"title":self.title,"characterId":self.character_ids.first(),
                "characterIds":self.character_ids,"lorebookId":self.lorebook_ids.first(),"lorebookIds":self.lorebook_ids,
                "autoConversation":self.auto_conversation,"contextSummary":summary,"createdAt":self.created_at},
            "participants":participants,"conversation":{"branchId":active_id,"branchName":active.name,
                "multiCharacter":characters.len()>1,"messages":conversation},
            "activeBranchId":active_id,"branches":branches,"messages":messages,"messagesByBranch":groups,
            "promptBlocks":self.prompt_blocks,"sceneState":self.scene_state}),
        )
    }
}
