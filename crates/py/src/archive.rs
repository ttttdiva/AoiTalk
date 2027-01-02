//! Vellium 49be0c0 chats.ts / characters.ts projections for the host (exportChat,
//! branch rename and delete, compressChat's fallback summary, characterSceneDefaults).
//! Python supplies one owner's authorized records; nothing here touches storage.
use aoitalk_core::vellium::{
    archive::{CharacterLibrary, ChatArchive, ExportBranch},
    cards::read_character_scene_defaults,
    chat_context::Branch,
    timeline::{BranchEntry, compress_fallback, delete_branch, rename_branch},
};
use pyo3::{exceptions::PyValueError, prelude::*};
use serde_json::{Value, json};

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or_default()
}

fn rows(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

fn branch(input: &Value) -> Branch {
    Branch {
        chat_id: text(&input["chat_id"]).into(),
        branch_id: text(&input["branch_id"]).into(),
        timeline: rows(&input["timeline"]),
        config: if input["config"].is_object() {
            input["config"].clone()
        } else {
            json!({})
        },
    }
}

fn entries(input: &Value) -> Vec<BranchEntry> {
    rows(&input["branches"])
        .iter()
        .map(|b| BranchEntry {
            snapshot: branch(b),
            name: text(&b["name"]).into(),
            parent_message_id: b["parent_message_id"].as_str().map(str::to_owned),
        })
        .collect()
}

/// Character names for participants only: an embedded book never enters the export.
fn library(characters: &[Value]) -> Result<CharacterLibrary, String> {
    let mut lib = CharacterLibrary::default();
    for row in characters.iter().rev() {
        let mut card: Value = serde_json::from_str(text(&row["raw"])).map_err(|e| e.to_string())?;
        if let Some(data) = card["data"].as_object_mut() {
            data.remove("character_book");
        }
        lib.prepend(text(&row["id"]), &card.to_string(), None)
            .map_err(|e| e.to_string())?;
    }
    Ok(lib)
}

fn export(input: &Value) -> Result<Value, String> {
    let chat = &input["chat"];
    let branches: Vec<Branch> = rows(&input["branches"]).iter().map(branch).collect();
    let specs = rows(&input["branches"]);
    let exported: Vec<ExportBranch> = branches
        .iter()
        .zip(specs.iter())
        .map(|(b, spec)| ExportBranch {
            branch: b,
            name: text(&spec["name"]),
            parent_message_id: spec["parent_message_id"].as_str(),
            created_at: text(&spec["created_at"]),
        })
        .collect();
    let character_ids: Vec<&str> = chat["character_ids"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    let lorebook_ids: Vec<&str> = chat["lorebook_ids"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    let archive = ChatArchive {
        id: text(&chat["id"]),
        title: text(&chat["title"]),
        created_at: text(&chat["created_at"]),
        character_ids: &character_ids,
        lorebook_ids: &lorebook_ids,
        auto_conversation: false,
        context_summary: text(&chat["context_summary"]),
        branches: &exported,
        prompt_blocks: &[],
        scene_state: chat.get("scene_state").filter(|v| !v.is_null()),
    };
    let lib = library(&rows(&input["characters"]))?;
    let payload = archive
        .export(&lib, input["requested"].as_str(), text(&input["now"]))
        .map_err(|e| e.to_string())?;
    Ok(json!({"filename": archive.filename(), "payload": payload}))
}

/// `{"status": n, "error": text}` reports the original route's rejection.
#[pyfunction]
pub fn vellium_archive(op: &str, input: &str) -> PyResult<String> {
    let input: Value =
        serde_json::from_str(input).map_err(|_| PyValueError::new_err("invalid archive input"))?;
    let result = match op {
        "export" => export(&input).map_err(PyValueError::new_err)?,
        "scene_defaults" => {
            read_character_scene_defaults(input["raw"].as_str(), text(&input["chat_id"]))
                .unwrap_or(Value::Null)
        }
        "rename_branch" => {
            let mut list = entries(&input);
            match rename_branch(&mut list, text(&input["id"]), text(&input["name"])) {
                Ok(()) => {
                    let id = text(&input["id"]);
                    json!({"name": list.iter().find(|b| b.snapshot.branch_id == id).map(|b| b.name.clone())})
                }
                Err(400) => {
                    json!({"status": 400, "error": "Branch name must contain 1 to 80 characters"})
                }
                Err(code) => json!({"status": code, "error": "Branch not found"}),
            }
        }
        "delete_branch" => {
            let mut list = entries(&input);
            match delete_branch(&mut list, text(&input["id"])) {
                Ok(active) => json!({"active": active}),
                Err((code, error)) => json!({"status": code, "error": error}),
            }
        }
        "compress_fallback" => {
            let mut target = branch(&input);
            let limit = input["limit"].as_u64().unwrap_or(8) as usize;
            let summary = compress_fallback(&mut target, limit);
            json!({"summary": summary, "config": target.config})
        }
        _ => return Err(PyValueError::new_err("unknown archive operation")),
    };
    Ok(result.to_string())
}
