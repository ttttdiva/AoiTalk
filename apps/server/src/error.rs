use axum::{
    Json,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde_json::json;

#[derive(Debug, PartialEq, Eq)]
pub enum ApiError {
    Invalid,
    Unauthorized,
    Forbidden,
    NotFound,
    Conflict,
    Upstream,
    Limited,
    Unavailable,
    Rejected,
    Unsupported,
}

impl ApiError {
    pub(crate) fn from_status(status: StatusCode) -> Self {
        match status.as_u16() {
            400 | 422 => Self::Invalid,
            428 => Self::Unsupported,
            401 => Self::Unauthorized,
            403 => Self::Forbidden,
            404 => Self::NotFound,
            409 | 412 => Self::Conflict,
            429 => Self::Limited,
            503 | 504 => Self::Unavailable,
            _ => Self::Upstream,
        }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        let (status, code, message) = match self {
            Self::Unsupported => (
                428,
                "update_required",
                "接続先は安全な訂正に対応していません。変更は保存されていません。",
            ),
            Self::Invalid => (400, "invalid_input", "入力内容を確認してください。"),
            Self::Unauthorized => (
                401,
                "unauthorized",
                "ログインが必要です。認証情報を確認してください。",
            ),
            Self::Forbidden => (403, "forbidden", "この操作は許可されていません。"),
            Self::NotFound => (404, "not_found", "対象を確認できませんでした。"),
            Self::Conflict => (
                409,
                "conflict",
                "更新前の情報です。再読み込みして変更を確認してください。",
            ),
            Self::Limited => (429, "rate_limited", "しばらく待ってからお試しください。"),
            Self::Upstream => (
                502,
                "invalid_response",
                "処理結果を確認できません。再読み込みしてください。",
            ),
            Self::Unavailable => (
                503,
                "unavailable",
                "接続できません。再読み込みして状態を確認してください。",
            ),
            Self::Rejected => (
                422,
                "rejected",
                "訂正は有効になりませんでした。記憶の履歴を確認してください。",
            ),
        };
        (
            StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR),
            Json(json!({"error":{"code":code,"message":message}})),
        )
            .into_response()
    }
}
