//! Synthetic migration rehearsal only. Nothing here reads or writes a database.
//! The caller supplies already authorized 41 rows and stable bindings. Existing
//! conversations, memory, shared revisions and media stay at their original IDs.

use std::collections::BTreeMap;

use serde::Serialize;
use serde_json::{Map, Value};
use thiserror::Error;

use super::binding::Binding;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum MigrationError {
    #[error("キャラクターの識別子または種別が不正です")]
    Identity,
    #[error("キャラクターカードまたは共有版の形式が不正です")]
    Card,
    #[error("移行先のキャラクターまたはプロファイルが競合しています")]
    Conflict,
}

/// CharacterCardData for prompt assembly. No authority to resolve local assets.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CharacterCardData {
    pub name: String,
    pub description: String,
    pub personality: String,
    pub scenario: String,
    pub system_prompt: String,
    pub mes_example: String,
    pub greeting: String,
    pub post_history_instructions: String,
    pub alternate_greetings: Vec<String>,
    pub creator: String,
    pub character_version: String,
    pub extensions: Map<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ImportedCard {
    pub card: CharacterCardData,
    /// Embedded entries retain their fields, array order and flags for
    /// the lore engine. This adapter never activates or evaluates an entry.
    pub lorebook: Option<Value>,
}

fn text(value: &Value) -> Result<String, MigrationError> {
    match value {
        Value::String(s) => Ok(s.clone()),
        Value::Null => Ok(String::new()),
        _ => Err(MigrationError::Card),
    }
}

/// Accept a SillyTavern V2 envelope or its data object. Imported extensions
/// cannot supply 41 bindings, voice references, paths or tool permissions.
pub fn import_card(input: &Value) -> Result<ImportedCard, MigrationError> {
    if input
        .get("spec")
        .is_some_and(|s| s != "chara_card_v2" || !input["data"].is_object())
        || input.get("spec_version").is_some_and(|v| v != "2.0")
    {
        return Err(MigrationError::Card);
    }
    let data = input.get("data").unwrap_or(input);
    let name = text(&data["name"])?;
    if name.trim().is_empty() {
        return Err(MigrationError::Card);
    }
    let mut extensions = match &data["extensions"] {
        Value::Null => Map::new(),
        Value::Object(map) => map.clone(),
        _ => return Err(MigrationError::Card),
    };
    extensions.remove("aoitalk");
    let alternate_greetings = match &data["alternate_greetings"] {
        Value::Null => vec![],
        value => serde_json::from_value(value.clone()).map_err(|_| MigrationError::Card)?,
    };
    let lorebook = match &data["character_book"] {
        Value::Null => None,
        book => {
            let mut book = book.clone();
            let entries = &book["entries"];
            let mut rows: Vec<_> = match entries {
                Value::Array(rows) => rows.clone(),
                Value::Object(rows) => rows.values().cloned().collect(),
                Value::Null if book.is_object() => vec![],
                _ => return Err(MigrationError::Card),
            };
            rows.retain(|row| {
                row["content"]
                    .as_str()
                    .is_some_and(|s| !s.trim().is_empty())
            });
            if rows.is_empty() {
                None
            } else {
                if text(&book["name"])?.trim().is_empty() {
                    book["name"] = Value::String(format!("{} LoreBook", name.trim()));
                }
                book["entries"] = Value::Array(rows);
                Some(book)
            }
        }
    };
    Ok(ImportedCard {
        card: CharacterCardData {
            name,
            description: text(&data["description"])?,
            personality: text(&data["personality"])?,
            scenario: text(&data["scenario"])?,
            system_prompt: text(&data["system_prompt"])?,
            mes_example: text(&data["mes_example"])?,
            greeting: text(&data["first_mes"])?,
            post_history_instructions: text(&data["post_history_instructions"])?,
            alternate_greetings,
            creator: text(&data["creator"])?,
            character_version: text(&data["character_version"])?,
            extensions,
        },
        lorebook,
    })
}

// Mirror character_service._prompt_character for already verified snapshots.
// Never consult the current shared head or infer ownership from the card.
fn from_existing(row: &Value) -> Result<ImportedCard, MigrationError> {
    let snapshot = &row["shared_profile_snapshot"];
    let profile = if snapshot.is_null() {
        if !row["shared_character_id"].is_null() {
            return Err(MigrationError::Card);
        }
        row
    } else {
        if !snapshot["profile"].is_object() || row["shared_character_id"].is_null() {
            return Err(MigrationError::Card);
        }
        &snapshot["profile"]
    };
    let mut data = Map::new();
    for key in [
        "scenario",
        "system_prompt",
        "alternate_greetings",
        "character_book",
    ] {
        data.insert(key.into(), row[key].clone());
    }
    for (target, source) in [
        ("name", "name"),
        ("description", "description"),
        ("personality", "personality_summary"),
        ("mes_example", "example_messages"),
    ] {
        data.insert(target.into(), profile[source].clone());
    }
    data.insert("first_mes".into(), row["first_message"].clone());
    data.insert("character_version".into(), "1.0".into());
    import_card(&Value::Object(data))
}

/// One atomic characters / ce_profiles / character_engine_bindings insertion.
/// The borrowed 41 definition is the sole source of voice_parameters,
/// avatar_image_path, shared IDs, tone, model and other local-only settings.
/// It is deliberately excluded from card serialization.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Migrated<'a> {
    pub binding: Binding,
    pub definition: &'a Value,
    pub imported: ImportedCard,
    pub profile_config: Map<String, Value>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Rehearsal<'a> {
    rows: BTreeMap<(String, String), Migrated<'a>>,
}

impl<'a> Rehearsal<'a> {
    pub fn rows(&self) -> impl ExactSizeIterator<Item = &Migrated<'a>> {
        self.rows.values()
    }

    /// Return an isolated candidate. Dropping it rolls back the entire batch,
    /// including newly created profiles, without replaying deletes.
    pub fn stage(
        &self,
        owner_id: &str,
        batch: &[(Binding, &'a Value)],
    ) -> Result<Self, MigrationError> {
        let mut next = self.clone();
        for (binding, row) in batch {
            if binding.owner_id != owner_id
                || [owner_id, &binding.character_id, &binding.profile_id]
                    .iter()
                    .any(|s| {
                        s.is_empty()
                            || s.len() > 256
                            || s.trim() != *s
                            || s.contains(char::is_control)
                    })
                || row["id"].as_str() != Some(binding.character_id.as_str())
                || !matches!(
                    row["character_type"].as_str(),
                    Some("roleplay" | "assistant")
                )
            {
                return Err(MigrationError::Identity);
            }
            let key = (owner_id.to_owned(), binding.character_id.clone());
            if let Some(existing) = next.rows.get(&key) {
                if existing.binding != *binding || existing.definition != *row {
                    return Err(MigrationError::Conflict);
                }
                continue;
            }
            if next.rows().any(|r| {
                r.binding.owner_id == owner_id && r.binding.profile_id == binding.profile_id
            }) {
                return Err(MigrationError::Conflict);
            }
            next.rows.insert(
                key,
                Migrated {
                    binding: binding.clone(),
                    definition: row,
                    imported: from_existing(row)?,
                    profile_config: Map::new(),
                },
            );
        }
        Ok(next)
    }
}

/// Upgrade raw rows from an authorized legacy export before converting them
/// into binding-scoped encrypted records. Missing participant lists stay unknown.
pub fn upgrade_export(input: &Value) -> Result<Value, MigrationError> {
    let mut next = input.clone();
    let object = next.as_object_mut().ok_or(MigrationError::Card)?;
    for name in ["messages", "ce_memories", "ce_runs"] {
        let Some(records) = object.get_mut(name) else {
            continue;
        };
        for item in records.as_array_mut().ok_or(MigrationError::Card)? {
            let row = item.as_object_mut().ok_or(MigrationError::Card)?;
            match name {
                "messages" => {
                    row.entry("ce_eligible").or_insert(1.into());
                    row.entry("ce_participants").or_insert(Value::Null);
                }
                "ce_memories" => {
                    row.entry("contradicts_json").or_insert("[]".into());
                }
                _ if row.get("status").and_then(Value::as_str) == Some("running") => {
                    row.insert("status".into(), "skipped".into());
                    row.insert("detail".into(), "Interrupted by application restart".into());
                }
                _ => {}
            }
        }
    }
    Ok(next)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn binding(id: &str) -> Binding {
        Binding {
            owner_id: "owner".into(),
            character_id: id.into(),
            profile_id: format!("profile-{id}"),
        }
    }

    #[test]
    fn isolated_batch_replay_and_rollback() -> Result<(), MigrationError> {
        let assistant = json!({"id":"a","name":"助手","character_type":"assistant"});
        let linked = json!({
            "id":"b","character_type":"roleplay","name":"旧名",
            "voice_id":"voice-1","voice_parameters":{"assets":[{"id":"ref-1"}]},
            "avatar_image_path":"fixture.png","system_prompt":"ローカル設定",
            "first_message":"こんにちは","alternate_greetings":["おはよう"],
            "shared_character_id":"shared-b","shared_revision_id":"rev-b",
            "shared_profile_snapshot":{"owner_user_id":"publisher","revision":7,
                "profile":{"name":"採用名","personality_summary":"静か","tone":"丁寧",
                    "description":"採用版","example_messages":"会話例"}}
        });
        let other = json!({"id":"c","name":"採用名","character_type":"roleplay"});
        let before = Rehearsal::default().stage("owner", &[(binding("a"), &assistant)])?;
        let baseline = before.clone();
        let batch = [
            (binding("a"), &assistant),
            (binding("b"), &linked),
            (binding("c"), &other),
        ];
        let candidate = before.stage("owner", &batch)?;
        assert_eq!(candidate.rows().len(), 3);
        assert_eq!(candidate.stage("owner", &batch)?, candidate);
        let b = candidate
            .rows()
            .find(|r| r.binding.character_id == "b")
            .ok_or(MigrationError::Identity)?;
        assert!(std::ptr::eq(b.definition, &linked));
        assert_eq!(b.definition["voice_parameters"]["assets"][0]["id"], "ref-1");
        assert_eq!(b.definition["avatar_image_path"], "fixture.png");
        assert_eq!(b.definition["shared_character_id"], "shared-b");
        assert_eq!(b.definition["shared_revision_id"], "rev-b");
        assert_eq!(
            b.definition["shared_profile_snapshot"]["profile"]["tone"],
            "丁寧"
        );
        let card = &b.imported.card;
        assert_eq!(card.name, "採用名");
        assert_eq!(card.personality, "静か");
        assert_eq!(card.mes_example, "会話例");
        assert_eq!(card.system_prompt, "ローカル設定");
        assert_eq!(card.greeting, "こんにちは");
        assert_eq!(card.alternate_greetings, ["おはよう"]);
        drop(candidate);
        assert_eq!(before, baseline);
        assert_eq!(before.rows().len(), 1);
        Ok(())
    }

    #[test]
    fn conflict_or_foreign_owner_cannot_commit_partial_batch() {
        let a = json!({"id":"a","name":"A","character_type":"roleplay"});
        let b = json!({"id":"b","name":"B","character_type":"roleplay"});
        let mut collision = binding("b");
        collision.profile_id = binding("a").profile_id;
        let empty = Rehearsal::default();
        assert_eq!(
            empty.stage("owner", &[(binding("a"), &a), (collision, &b)]),
            Err(MigrationError::Conflict)
        );
        let changed = json!({"id":"a","name":"別名","character_type":"roleplay"});
        assert_eq!(
            empty.stage("owner", &[(binding("a"), &a), (binding("a"), &changed)]),
            Err(MigrationError::Conflict)
        );
        assert_eq!(
            empty.stage("other", &[(binding("a"), &a)]),
            Err(MigrationError::Identity)
        );
        assert_eq!(
            empty.stage("owner", &[(binding("a"), &b)]),
            Err(MigrationError::Identity)
        );
        assert_eq!(empty.rows().len(), 0);
    }

    #[test]
    fn v2_keeps_embedded_lore_without_importing_local_references() -> Result<(), MigrationError> {
        let v2 = json!({"spec":"chara_card_v2","spec_version":"2.0","data":{
            "name":"A","first_mes":"Hi","mes_example":"Example","post_history_instructions":"Stay",
            "extensions":{"aoitalk":{"voice_id":"foreign","avatar_image_path":"foreign.png"},"other":1},
            "character_book":{"entries":[{"content":" "},{"keys":["A"],"content":"Lore","enabled":false}]}
        }});
        let imported = import_card(&v2)?;
        assert_eq!(imported, import_card(&v2["data"])?);
        assert!(!imported.card.extensions.contains_key("aoitalk"));
        assert_eq!(imported.card.extensions["other"], 1);
        assert_eq!(imported.card.post_history_instructions, "Stay");
        assert_eq!(
            imported.lorebook,
            Some(json!({"name":"A LoreBook","entries":[
                {"keys":["A"],"content":"Lore","enabled":false}
            ]}))
        );
        assert_eq!(
            import_card(&json!({"name":"A","alternate_greetings":[1]})),
            Err(MigrationError::Card)
        );
        Ok(())
    }
}
