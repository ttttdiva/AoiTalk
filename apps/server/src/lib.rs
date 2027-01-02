#![forbid(unsafe_code)]

//! The HTTP host is shared by the desktop launch supervisor and the Python
//! inference process. Neither launches a second HTTP server to reach the other.
pub mod browser;
mod contract;
pub use contract::http_contract;
mod error;
mod gateway;
pub mod handoff;
mod memories;
pub mod transport;
mod views;

use aoitalk_core::memory::Correction;
use axum::{
    Json,
    body::{Body, to_bytes},
    extract::Query,
    http::{Method, StatusCode, header},
    response::{IntoResponse, Response},
};
use error::ApiError;
use gateway::Gateway;
use serde::{Deserialize, Serialize};
use transport::{Runtime, Scope};
use uuid::Uuid;

#[derive(Debug, Serialize, schemars::JsonSchema)]
#[schemars(rename = "WorkspaceEntry")]
struct Item {
    id: String,
    title: String,
    body: String,
    status: String,
    updated_at: String,
    source: String,
    version: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    session_id: Option<String>,
}

#[derive(Debug, Serialize, schemars::JsonSchema)]
#[schemars(rename = "WorkspacePage")]
struct Page {
    items: Vec<Item>,
    has_more: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Filter {
    #[serde(default)]
    q: String,
    limit: Option<usize>,
}

async fn workspace(runtime: Runtime, scope: Scope, body: Body) -> Response {
    let mut response = match workspace_request(runtime, scope, body).await {
        Ok(response) => response,
        Err(err) => err.into_response(),
    };
    let headers = response.headers_mut();
    headers.insert(
        header::CACHE_CONTROL,
        header::HeaderValue::from_static("private, no-store"),
    );
    headers.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        header::HeaderValue::from_static("nosniff"),
    );
    response
}

async fn workspace_request(
    runtime: Runtime,
    scope: Scope,
    body: Body,
) -> Result<Response, ApiError> {
    let route = scope
        .path
        .strip_prefix("/api/v2/workspace/")
        .ok_or(ApiError::NotFound)?;
    match scope.method {
        Method::GET => {
            let Query(params) =
                Query::<Filter>::try_from_uri(&scope.uri).map_err(|_| ApiError::Invalid)?;
            let limit = params.limit.unwrap_or(50);
            let q = params.q.trim();
            if !(1..=100).contains(&limit) || q.chars().count() > 200 || q.contains('\0') {
                return Err(ApiError::Invalid);
            }
            let gateway = Gateway::authorized(runtime, &scope).await?;
            let mut page = match route {
                "memories" => memories::read(&gateway, q, limit).await?,
                _ => views::read(&gateway, route, q, limit).await?,
            };
            for item in &mut page.items {
                if item.updated_at.parse::<chrono::NaiveDateTime>().is_ok() {
                    item.updated_at.push('Z')
                }
            }
            Ok(Json(page).into_response())
        }
        Method::PATCH => {
            if scope
                .headers
                .get("x-aoitalk-client")
                .is_none_or(|v| v != "workspace")
                || scope
                    .headers
                    .get("sec-fetch-site")
                    .is_some_and(|v| v != "same-origin" && v != "none")
            {
                return Err(ApiError::Forbidden);
            }
            let id = route.strip_prefix("memories/").ok_or(ApiError::NotFound)?;
            let id = Uuid::parse_str(id).map_err(|_| ApiError::Invalid)?;
            let content_type = scope
                .headers
                .get(header::CONTENT_TYPE)
                .and_then(|h| h.to_str().ok())
                .and_then(|v| v.split(';').next())
                .unwrap_or_default();
            if !content_type.trim().eq_ignore_ascii_case("application/json") {
                return Err(ApiError::Invalid);
            }
            let gateway = Gateway::authorized(runtime, &scope).await?;
            let bytes = to_bytes(body, 128 * 1024)
                .await
                .map_err(|_| ApiError::Invalid)?;
            let correction: Correction =
                serde_json::from_slice(&bytes).map_err(|_| ApiError::Invalid)?;
            Ok(Json(memories::correct(&gateway, id, correction).await?).into_response())
        }
        _ => Ok(StatusCode::METHOD_NOT_ALLOWED.into_response()),
    }
}
