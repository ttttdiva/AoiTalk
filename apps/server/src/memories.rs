use aoitalk_core::memory::{Correction, Memory, MemoryError, personal};
use chrono::{DateTime, NaiveDateTime};
use serde::{Deserialize, Serialize};
#[derive(Serialize, schemars::JsonSchema)]
pub struct CorrectionReceipt {
    id: String,
    version: u64,
}
use uuid::Uuid;

use crate::{ApiError, Gateway, Item, Page};

fn now() -> NaiveDateTime {
    DateTime::from(std::time::SystemTime::now()).naive_utc()
}

#[derive(Deserialize)]
struct List {
    memories: Vec<Memory>,
}

#[derive(Deserialize)]
struct Detail {
    memory: Memory,
}

pub async fn read(gateway: &Gateway, q: &str, limit: usize) -> Result<Page, ApiError> {
    let count = if q.is_empty() { limit + 1 } else { 1000 };
    let rows = gateway
        .get(
            "/api/memories",
            &[
                ("scope", "user"),
                ("status", "active"),
                ("limit", &count.to_string()),
            ],
        )
        .await?;
    let list: List = serde_json::from_value(rows).map_err(|_| ApiError::Upstream)?;
    let selected = personal(&list.memories, &gateway.actor, now(), q, limit + 1);
    let has_more = selected.len() > limit || list.memories.len() >= count;
    let items = selected
        .into_iter()
        .take(limit)
        .map(|m| Item {
            session_id: None,
            id: m.id.clone(),
            title: m
                .title
                .as_ref()
                .filter(|v| !v.trim().is_empty())
                .cloned()
                .unwrap_or_else(|| {
                    m.content
                        .lines()
                        .next()
                        .unwrap_or("")
                        .chars()
                        .take(64)
                        .collect()
                }),
            body: m.content.clone(),
            status: m.status.clone(),
            updated_at: m.updated_at.clone(),
            source: m.source_type.clone(),
            version: m.editable_version(),
        })
        .collect();
    Ok(Page { items, has_more })
}

pub async fn correct(
    gateway: &Gateway,
    id: Uuid,
    mut input: Correction,
) -> Result<CorrectionReceipt, ApiError> {
    let before = gateway.get(&format!("/api/memories/{id}"), &[]).await?;
    let Detail { memory } = serde_json::from_value(before).map_err(|_| ApiError::Upstream)?;
    if memory.id != id.to_string() {
        return Err(ApiError::Upstream);
    }
    memory
        .check_correction(&gateway.actor, now(), &input)
        .map_err(|err| match err {
            MemoryError::Hidden => ApiError::NotFound,
            MemoryError::Conflict => ApiError::Conflict,
            MemoryError::Invalid => ApiError::Invalid,
        })?;
    input.content = input.content.trim().to_string();
    // The owner takes a row lock and checks version/status again before writing.
    let receipt = gateway.update_memory(id, &input).await?;
    let Detail { memory: next } =
        serde_json::from_value(receipt).map_err(|_| ApiError::Upstream)?;
    if next.status == "rejected" {
        return Err(ApiError::Rejected);
    }
    if !next.current_for(&gateway.actor, now())
        || next.id == memory.id
        || next.supersedes_id.as_ref() != Some(&memory.id)
        || next.version.checked_sub(1) != Some(input.version)
        || next.content != input.content
        || next.id.parse::<Uuid>().is_err()
    {
        return Err(ApiError::Upstream);
    }
    Ok(CorrectionReceipt {
        id: next.id,
        version: next.version,
    })
}
