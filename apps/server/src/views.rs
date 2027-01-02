//! Read-only, per-request projections of the authenticated data owners.
//! Do not forward whole records: session context, card bodies and Project
//! metadata are intentionally outside the workspace summary contract.

use crate::{ApiError, Gateway, Item, Page};
use serde_json::Value;

const ENDED_CARDS_WINDOW: usize = 100;
const CHAT_SEARCH_LIMIT: usize = 50;
const DOCS_LIMIT: usize = 100;

pub async fn read(gateway: &Gateway, kind: &str, q: &str, limit: usize) -> Result<Page, ApiError> {
    if !(1..=100).contains(&limit) {
        return Err(ApiError::Invalid);
    }
    match kind {
        "tasks" => {
            let (data, more) = gateway
                .get_page(
                    "/api/tasks",
                    &[
                        ("projection", "compact"),
                        ("limit", &limit.to_string()),
                        ("search", &literal_pattern(q)),
                    ],
                )
                .await?;
            let rows = array(&data)?;
            project(rows, task, "", limit, more.unwrap_or(rows.len() == limit))
        }
        "projects" => {
            // Only this endpoint has no pagination or search parameter.
            let data = gateway.get("/api/projects", &[]).await?;
            project(array(&data["projects"])?, project_item, q, limit, false)
        }
        "conversations" if q.is_empty() => conversations(gateway, limit).await,
        "conversations" => {
            let data = gateway
                .get(
                    "/api/conversations/search",
                    &[
                        ("q", q),
                        ("limit", &(limit + 1).min(CHAT_SEARCH_LIMIT).to_string()),
                    ],
                )
                .await?;
            let rows = array(&data["results"])?;
            // Search returns neither a cursor nor an uncapped total.
            project(
                rows,
                conversation_hit,
                "",
                limit,
                rows.len() == CHAT_SEARCH_LIMIT,
            )
        }
        "docs" => {
            let data = gateway
                .get(
                    "/api/docs/search",
                    &[
                        ("q", &literal_pattern(q)),
                        ("limit", &(limit + 1).min(DOCS_LIMIT).to_string()),
                    ],
                )
                .await?;
            let rows = array(&data["results"])?;
            project(rows, document, "", limit, rows.len() == DOCS_LIMIT)
        }
        "cards" => {
            // Keep workspace search bounded to visible summaries. Passing q
            // to chats would search the entire message history.
            let data = gateway
                .get(
                    "/api/aoidots/chats",
                    &[("limit", &ENDED_CARDS_WINDOW.to_string())],
                )
                .await?;
            let more = data["more"].as_bool().ok_or(ApiError::Upstream)?;
            project(array(&data["chats"])?, card, q, limit, more)
        }
        _ => Err(ApiError::NotFound),
    }
}

async fn conversations(gateway: &Gateway, limit: usize) -> Result<Page, ApiError> {
    let mut items = Vec::with_capacity(limit);
    let mut offset = 0;
    // The owner filters Project ACLs *after* SQL pagination. A short or
    // empty visible page is not the end. Bound cost for a sparse history.
    for _ in 0..4 {
        let size = limit + 1 - items.len();
        let data = gateway
            .get(
                "/api/conversations",
                &[
                    ("limit", &size.to_string()),
                    ("offset", &offset.to_string()),
                ],
            )
            .await?;
        let more = data["has_more"].as_bool().ok_or(ApiError::Upstream)?;
        let page = project(array(&data["conversations"])?, session, "", size - 1, more)?;
        items.extend(page.items);
        if !page.has_more || items.len() == limit {
            return Ok(Page {
                items,
                has_more: page.has_more,
            });
        }
        offset = next_offset(&data, offset)?;
    }
    Ok(Page {
        items,
        has_more: true,
    })
}

fn next_offset(data: &Value, offset: u64) -> Result<u64, ApiError> {
    data["next_offset"]
        .as_u64()
        .filter(|&next| next > offset)
        .ok_or(ApiError::Upstream)
}

// These two FastAPI operations build PostgreSQL ILIKE patterns from the
// supplied term. Treat search-box input literally, including '_' in names.
fn literal_pattern(q: &str) -> String {
    q.replace('\\', "\\\\")
        .replace('%', "\\%")
        .replace('_', "\\_")
}

fn array(value: &Value) -> Result<&[Value], ApiError> {
    value
        .as_array()
        .map(Vec::as_slice)
        .ok_or(ApiError::Upstream)
}

fn project(
    rows: &[Value],
    map: fn(&Value) -> Result<Item, ApiError>,
    local_query: &str,
    limit: usize,
    mut has_more: bool,
) -> Result<Page, ApiError> {
    let needle = local_query.to_lowercase();
    let mut items = Vec::with_capacity(limit);
    for row in rows {
        let mut item = map(row)?;
        if !needle.is_empty()
            && ![&item.title, &item.body, &item.id]
                .iter()
                .any(|s| s.to_lowercase().contains(&needle))
        {
            continue;
        }
        if items.len() == limit {
            has_more = true;
            break;
        }
        if let Some((end, _)) = item.body.char_indices().nth(1024) {
            item.body.truncate(end);
            item.body.push('…');
        }
        items.push(item);
    }
    Ok(Page { items, has_more })
}

fn text<'a>(row: &'a Value, key: &str) -> Option<&'a str> {
    row[key].as_str().filter(|s| !s.trim().is_empty())
}

fn required<'a>(row: &'a Value, key: &str) -> Result<&'a str, ApiError> {
    text(row, key).ok_or(ApiError::Upstream)
}

fn task(row: &Value) -> Result<Item, ApiError> {
    Ok(Item {
        session_id: None,
        id: required(row, "id")?.into(),
        title: required(row, "title")?.into(),
        body: text(row, "description_excerpt").unwrap_or_default().into(),
        // The occurrence, not the parent row, determines current status.
        status: required(row, "effective_status")?.into(),
        updated_at: text(row, "updated_at").unwrap_or_default().into(),
        source: text(row, "project_name").unwrap_or("Task").into(),
        version: None,
    })
}

fn project_item(row: &Value) -> Result<Item, ApiError> {
    let completed = row["is_completed"].as_bool().ok_or(ApiError::Upstream)?;
    Ok(Item {
        session_id: None,
        id: required(row, "id")?.into(),
        title: required(row, "name")?.into(),
        body: text(row, "description").unwrap_or_default().into(),
        status: if completed { "completed" } else { "active" }.into(),
        updated_at: text(row, "updated_at").unwrap_or_default().into(),
        source: "プロジェクト".into(),
        version: None,
    })
}

fn chat(row: &Value, body: &str, timestamp: Option<&str>) -> Result<Item, ApiError> {
    Ok(Item {
        session_id: text(row, "session_id").map(str::to_owned),
        id: required(row, "id")?.into(),
        title: text(row, "title").unwrap_or("無題の会話").into(),
        body: body.into(),
        status: text(row, "history_status").unwrap_or_default().into(),
        updated_at: timestamp.unwrap_or_default().into(),
        source: text(row, "character_name").unwrap_or("会話").into(),
        version: None,
    })
}

fn session(row: &Value) -> Result<Item, ApiError> {
    chat(
        row,
        text(row, "current_summary").unwrap_or_default(),
        text(row, "last_activity").or_else(|| text(row, "session_start")),
    )
}

fn conversation_hit(row: &Value) -> Result<Item, ApiError> {
    // Multiple hits can belong to the same session. Preserve the API's
    // message:… / session:… ID rather than collapsing on session_id.
    chat(
        row,
        text(row, "snippet").unwrap_or_default(),
        text(row, "created_at").or_else(|| text(row, "last_activity")),
    )
}

fn document(row: &Value) -> Result<Item, ApiError> {
    let tags = array(&row["tags"])?
        .iter()
        .filter_map(Value::as_str)
        .map(|tag| format!("#{tag}"))
        .collect::<Vec<_>>();
    Ok(Item {
        session_id: None,
        id: required(row, "id")?.into(),
        title: text(row, "title").unwrap_or("無題").into(),
        body: tags.join(" "),
        source: text(row, "parent_title").unwrap_or("Docs").into(),
        // /api/docs/search is a title/parent/tag projection only.
        status: String::new(),
        updated_at: String::new(),
        version: None,
    })
}

fn card(row: &Value) -> Result<Item, ApiError> {
    Ok(Item {
        session_id: Some(required(row, "id")?.into()),
        id: required(row, "card_id")?.into(),
        title: required(row, "title")?.into(),
        body: text(row, "line").unwrap_or_default().into(),
        status: required(row, "status")?.into(),
        updated_at: required(row, "updated_at")?.into(),
        source: "仕事のチャット".into(),
        version: None,
    })
}

#[cfg(test)]
mod tests;
