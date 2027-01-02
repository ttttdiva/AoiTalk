//! Connect workspace reads to registered, permission-checked operations in
//! process. The path and verb come only from typed code. No network client,
//! internal key, forwarded user ID, shared cache or ambient service account.
use axum::{
    body::{Body, to_bytes},
    http::{HeaderValue, Method, header},
};
use serde::Serialize;
use serde_json::Value;

use crate::{
    ApiError,
    transport::{Runtime, Scope},
};

const MAX_BYTES: usize = 16 * 1024 * 1024;

pub struct Gateway {
    host: Runtime,
    request: Scope,
    pub actor: String,
}

impl Gateway {
    pub async fn authorized(host: Runtime, request: &Scope) -> Result<Self, ApiError> {
        let mut request = request.clone();
        let mut headers = axum::http::HeaderMap::new();
        for name in [
            header::AUTHORIZATION,
            header::COOKIE,
            header::HOST,
            header::USER_AGENT,
            header::ORIGIN,
        ] {
            for v in request.headers.get_all(&name) {
                headers.append(&name, v.clone());
            }
        }
        request.headers = headers;
        let mut gateway = Self {
            host,
            request,
            actor: String::new(),
        };
        let user = gateway.get("/api/v2/session", &[]).await?;
        if user["authenticated"] != true {
            return Err(ApiError::Unauthorized);
        }
        if user["user"]["password_reset_required"] == true {
            return Err(ApiError::Forbidden);
        }
        gateway.actor = user["user"]["id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or(ApiError::Unauthorized)?
            .into();
        Ok(gateway)
    }

    pub async fn get(&self, path: &str, query: &[(&str, &str)]) -> Result<Value, ApiError> {
        Ok(self.get_page(path, query).await?.0)
    }

    pub async fn get_page(
        &self,
        path: &str,
        query: &[(&str, &str)],
    ) -> Result<(Value, Option<bool>), ApiError> {
        let query = form_urlencoded::Serializer::new(String::new())
            .extend_pairs(query.iter().copied())
            .finish();
        self.execute(Method::GET, path, &query, Vec::new()).await
    }

    pub async fn update_memory(
        &self,
        id: uuid::Uuid,
        body: &impl Serialize,
    ) -> Result<Value, ApiError> {
        let payload = serde_json::to_vec(&serde_json::json!({"personal_correction":body}))
            .map_err(|_| ApiError::Invalid)?;
        Ok(self
            .execute(Method::PATCH, &format!("/api/memories/{id}"), "", payload)
            .await?
            .0)
    }

    async fn execute(
        &self,
        method: Method,
        path: &str,
        query: &str,
        payload: Vec<u8>,
    ) -> Result<(Value, Option<bool>), ApiError> {
        let mut scope = self.request.clone();
        scope.path = path.to_owned();
        scope.method = method;
        scope.uri = if query.is_empty() {
            path.to_owned()
        } else {
            format!("{path}?{query}")
        }
        .parse()
        .map_err(|_| ApiError::Invalid)?;
        scope.original_uri = scope.uri.to_string();
        if !payload.is_empty() {
            scope.headers.insert(
                header::CONTENT_TYPE,
                HeaderValue::from_static("application/json"),
            );
            scope
                .headers
                .insert(header::CONTENT_LENGTH, HeaderValue::from(payload.len()));
        }
        let response = self.host.execute(scope, Body::from(payload)).await;
        if !response.status().is_success() {
            let error = ApiError::from_status(response.status());
            // Finish the in-process rejection just like a successful response.
            // Do not surface the upstream payload or let it override the denial.
            let _ = to_bytes(response.into_body(), MAX_BYTES).await;
            return Err(error);
        }
        let more = response
            .headers()
            .get("x-aoitalk-has-more")
            .and_then(|v| v.to_str().ok())
            .and_then(|s| match s {
                "true" | "1" => Some(true),
                "false" | "0" => Some(false),
                _ => None,
            });
        let bytes = to_bytes(response.into_body(), MAX_BYTES)
            .await
            .map_err(|_| ApiError::Upstream)?;
        let value: Value = serde_json::from_slice(&bytes).map_err(|_| ApiError::Upstream)?;
        if value.get("success") == Some(&Value::Bool(false)) {
            return Err(ApiError::Upstream);
        }
        Ok((value, more))
    }
}
