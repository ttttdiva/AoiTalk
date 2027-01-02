//! Serve only the selected Solid production build. No directory listing,
//! arbitrary file fallback or redirects to an external host.
use super::{
    Runtime, Scope,
    web_catalog::{Catalog, extra_file, member_file},
};
use axum::{
    body::Body,
    http::{HeaderMap, HeaderName, HeaderValue, Method, Request, StatusCode, Uri, header},
    response::{IntoResponse, Response},
};
use std::sync::Arc;
use tower::ServiceExt;
use tower_http::services::{ServeDir, ServeFile};

const NOTIFICATION_WORKER: &str = "/notifications-sw.js";
const WEB_GENERATION: HeaderName = HeaderName::from_static("x-aoitalk-web-generation");
const WEB_PID: HeaderName = HeaderName::from_static("x-aoitalk-web-pid");

/// Only range and conditional headers reach the file service. Credentials,
/// gateway proofs and the original query never take part in static delivery.
fn file_request(method: &Method, headers: &HeaderMap) -> Request<Body> {
    let mut request = Request::new(Body::empty());
    *request.method_mut() = method.clone();
    for name in [
        header::RANGE,
        header::IF_RANGE,
        header::IF_MATCH,
        header::IF_NONE_MATCH,
        header::IF_MODIFIED_SINCE,
        header::IF_UNMODIFIED_SINCE,
    ] {
        if let Some(value) = headers.get(&name) {
            request.headers_mut().insert(name, value.clone());
        }
    }
    request
}

async fn catalog_file(catalog: &Arc<Catalog>, scope: &Scope, path: &str) -> Response {
    let resolved = match catalog.resolve(path).await {
        Ok(Some(resolved)) => resolved,
        Ok(None) => return StatusCode::NOT_FOUND.into_response(),
        Err(error) => {
            tracing::warn!("Web 世代の配信表を更新できません: {error}");
            return StatusCode::INTERNAL_SERVER_ERROR.into_response();
        }
    };
    let mime = match resolved.file.extension().and_then(|e| e.to_str()) {
        Some("js") => Some("text/javascript"),
        Some("css") => Some("text/css"),
        Some("wasm") => Some("application/wasm"),
        Some("html") => Some("text/html; charset=utf-8"),
        Some("svg") => Some("image/svg+xml"),
        _ => None,
    };
    let request = file_request(&scope.method, &scope.headers);
    let mut response = match ServeFile::new(&resolved.file).oneshot(request).await {
        Ok(value) => value.into_response(),
        Err(never) => match never {},
    };
    let h = response.headers_mut();
    if let (Some(mime), true) = (mime, h.contains_key(header::CONTENT_TYPE)) {
        h.insert(header::CONTENT_TYPE, HeaderValue::from_static(mime));
    }
    if let Ok(value) = HeaderValue::from_str(&resolved.generation) {
        h.insert(WEB_GENERATION, value);
    }
    h.insert(WEB_PID, HeaderValue::from(std::process::id()));
    response
}

pub fn matches(scope: &Scope) -> bool {
    if !matches!(scope.method, Method::GET | Method::HEAD) {
        return false;
    }
    let path = scope.path.as_str();
    path == "/"
        || path == "/index.html"
        || path == NOTIFICATION_WORKER
        || path == "/aoitalk.svg"
        || path == "/favicon.ico"
        || extra_file(path)
        || member_file(path).is_some()
        || path.starts_with("/assets/")
        || matches!(
            path.split('/').nth(1),
            Some(
                "login"
                    | "reset-password"
                    | "change-password"
                    | "chat"
                    | "tasks"
                    | "projects"
                    | "calendar"
                    | "reports"
                    | "docs"
                    | "operations"
                    | "automation"
                    | "agents"
                    | "files"
                    | "filer"
                    | "apps"
                    | "settings"
                    | "memory"
                    | "memories"
                    | "personal-agent"
                    | "characters"
                    | "personal"
                    // edition:personal begin personal
                    | "personal-finance"
                    | "personal-career"
                    | "personal-ledger"
                    // edition:personal end personal
                    | "notifications"
                    | "agent-map"
            )
        )
}

fn redirect(location: String) -> Response {
    let Ok(target) = HeaderValue::from_str(&location) else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    (
        StatusCode::SEE_OTHER,
        [
            (header::LOCATION, target),
            (header::CACHE_CONTROL, HeaderValue::from_static("no-store")),
            (
                header::REFERRER_POLICY,
                HeaderValue::from_static("no-referrer"),
            ),
        ],
    )
        .into_response()
}

fn workspace_root(path: &str) -> bool {
    // Called only after matches() has allowed the first segment.
    path.strip_prefix('/').is_some_and(|name| {
        !name.contains('/') && !matches!(name, "reset-password" | "change-password")
    })
}

/// Query keys a connected drive uses to come back to the settings page.
const DRIVE_RETURNS: &[&str] = &[
    // edition:personal begin personal
    "health_drive=",
    "document_drive=",
    // edition:personal end personal
];

fn drive_oauth_return(path: &str, query: Option<&str>) -> bool {
    path == "/settings"
        && query.is_some_and(|q| {
            let mut parts = q.split('&');
            let first = parts.next().unwrap_or_default();
            parts.next().is_none()
                && DRIVE_RETURNS.iter().any(|name| first.starts_with(name))
        })
}

/// A proxy may strip the mount before forwarding; redirecting would loop.
fn forwarded(headers: &HeaderMap) -> bool {
    [
        "x-forwarded-host",
        "x-forwarded-for",
        "x-forwarded-prefix",
        "forwarded",
    ]
    .iter()
    .any(|name| headers.contains_key(*name))
}

fn files_redirect(prefix: &str, path: &str, uri: &axum::http::Uri) -> Option<Response> {
    if !matches!(path.split('/').nth(1), Some("filer" | "files"))
        || (uri.path() == "/filer" && uri.query().is_none())
    {
        return None;
    }
    // An explicit empty fragment prevents inheriting a private hash on redirect.
    Some(redirect(format!("{prefix}/filer#")))
}

/// The application owns sessions; ask it who sent this request.
async fn signed_in(host: &Runtime, scope: &Scope) -> Result<(), StatusCode> {
    const SESSION: &str = "/api/v2/session";
    let mut probe = scope.clone();
    probe.method = Method::GET;
    probe.path = SESSION.to_owned();
    probe.uri = Uri::from_static(SESSION);
    probe.original_uri = SESSION.to_owned();
    let status = host.execute(probe, Body::empty()).await.status();
    match status {
        StatusCode::OK => Ok(()),
        _ if status.is_server_error() => Err(StatusCode::SERVICE_UNAVAILABLE),
        _ => Err(StatusCode::UNAUTHORIZED),
    }
}

pub async fn serve(host: &Runtime, mut scope: Scope) -> Response {
    if let Some(file) = member_file(&scope.path) {
        if let Err(status) = signed_in(host, &scope).await {
            let no_store = HeaderValue::from_static("private, no-store");
            return (status, [(header::CACHE_CONTROL, no_store)]).into_response();
        }
        scope.path = file.to_owned();
        scope.uri = Uri::from_static(file);
    }
    let worker = scope.path == NOTIFICATION_WORKER;
    let extra = extra_file(&scope.path);
    let asset = worker
        || extra
        || scope.path.starts_with("/assets/")
        || matches!(scope.path.as_str(), "/aoitalk.svg" | "/favicon.ico");
    let unmounted = scope.original_uri.split('?').next().unwrap_or_default();
    let prefix = if !host.prefix.is_empty()
        && unmounted
            .strip_prefix(host.prefix.as_ref())
            .is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
    {
        host.prefix.as_ref()
    } else {
        ""
    };
    // The session cookie is scoped to the mount, so a page opened outside it
    // loses the login at once. Send direct visitors to the mounted address.
    if !asset
        && prefix.is_empty()
        && !host.prefix.is_empty()
        && scope.gateway_entry.is_none()
        && !forwarded(&scope.headers)
    {
        let target = scope.uri.path_and_query().map_or("/", |v| v.as_str());
        return redirect(format!("{}{target}", host.prefix));
    }
    // Discard legacy paths before either gateway login (next) or SPA fragment redirects.
    if let Some(response) = files_redirect(prefix, &scope.path, &scope.uri) {
        return response;
    }
    if !asset && matches!(scope.gateway_entry, Some("destination" | "direct")) {
        scope.navigation = true;
        let decision = host.execute(scope.clone(), Body::empty()).await;
        if decision.status() != StatusCode::NO_CONTENT {
            return decision;
        }
    }
    if !prefix.is_empty() && unmounted == prefix {
        let query = scope
            .uri
            .query()
            .map(|q| format!("?{q}"))
            .unwrap_or_default();
        return redirect(format!("{prefix}/{query}"));
    }
    // Serve registered workspace roots directly. Nested legacy links and
    // password reset tokens still go through the fragment redirect.
    // Google Drive OAuth returns to /settings?<service>=complete#state=... and
    // must not redirect or the browser drops the fragment carrying the code.
    let workspace_entry = (workspace_root(&scope.path) && scope.uri.query().is_none())
        || drive_oauth_return(&scope.path, scope.uri.query());
    if !asset && !workspace_entry && !matches!(scope.path.as_str(), "/" | "/index.html" | "/login")
    {
        let target = scope.uri.path_and_query().map_or("/", |v| v.as_str());
        return redirect(format!("{prefix}/#{target}"));
    }
    let path = match scope.path.as_str() {
        "/favicon.ico" => "/aoitalk.svg",
        _ if asset => scope.uri.path(),
        _ => "/index.html",
    };
    if scope.path.split('/').any(|part| matches!(part, "." | "..")) || scope.path.contains(':') {
        return StatusCode::NOT_FOUND.into_response();
    }
    let mut response = if let Some(catalog) = &host.web_catalog {
        // Catalog keys are decoded manifest paths, not the raw request URI.
        let key = match scope.path.as_str() {
            "/favicon.ico" => "/aoitalk.svg",
            _ if asset => scope.path.as_str(),
            _ => "/index.html",
        };
        catalog_file(catalog, &scope, key).await
    } else if let Some(dir) = &host.static_dir {
        let mut request = Request::new(Body::empty());
        *request.method_mut() = scope.method;
        *request.headers_mut() = scope.headers;
        let Ok(uri) = path.parse() else {
            return StatusCode::BAD_REQUEST.into_response();
        };
        *request.uri_mut() = uri;
        let service = ServeDir::new(dir.as_path()).append_index_html_on_directories(false);
        match service.oneshot(request).await {
            Ok(value) => value.into_response(),
            Err(never) => match never {},
        }
    } else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let cache_asset =
        response.status().is_success() || response.status() == StatusCode::NOT_MODIFIED;
    let h = response.headers_mut();
    h.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    h.insert(
        header::REFERRER_POLICY,
        HeaderValue::from_static("no-referrer"),
    );
    h.insert(
        header::CACHE_CONTROL,
        HeaderValue::from_static(
            if asset && !worker && !scope.path.ends_with("/index.html") && cache_asset {
                "private, max-age=1800"
            } else {
                "private, no-store"
            },
        ),
    );
    // A worker is updated in place at its historical scope. The default
    // same-directory scope keeps an /at worker inside /at.
    if worker && h.contains_key(header::CONTENT_TYPE) {
        h.insert(
            header::CONTENT_TYPE,
            HeaderValue::from_static("text/javascript; charset=utf-8"),
        );
        h.insert(
            header::CONTENT_SECURITY_POLICY,
            HeaderValue::from_static("default-src 'none'; connect-src 'self'; script-src 'self'"),
        );
    }
    if !asset {
        h.insert(
            header::CONTENT_SECURITY_POLICY,
            HeaderValue::from_static(DOCUMENT_CSP),
        );
    }
    response
}

const DOCUMENT_CSP: &str = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' https://huggingface.co https://*.hf.co; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'";

#[cfg(test)]
mod tests {
    use super::{DOCUMENT_CSP, drive_oauth_return, files_redirect, workspace_root};

    #[test]
    fn document_csp_allows_wasm_and_hf_model_downloads_without_unsafe_eval() {
        assert!(DOCUMENT_CSP.contains("script-src 'self' 'wasm-unsafe-eval'"));
        assert!(!DOCUMENT_CSP.contains("'unsafe-eval'"));
        assert!(DOCUMENT_CSP.contains("worker-src 'self' blob:"));
        assert!(DOCUMENT_CSP.contains("connect-src 'self' https://huggingface.co https://*.hf.co"));
    }

    #[test]
    fn files_redirect_discards_legacy_location_before_gateway_or_fragment_redirect() {
        for prefix in ["", "/at"] {
            for (path, raw) in [
                ("/filer", "/filer?open=secret"),
                ("/filer/private/file", "/filer/private%2Ffile?tab=host"),
                ("/files", "/files"),
                ("/files/private", "/files/private"),
                ("/filer", "/%66iler"),
            ] {
                let response = files_redirect(prefix, path, &raw.parse().unwrap()).unwrap();
                assert_eq!(response.status(), 303);
                assert_eq!(
                    response.headers()["location"].to_str().unwrap(),
                    format!("{prefix}/filer#")
                );
                assert_eq!(response.headers()["referrer-policy"], "no-referrer");
            }
        }
        for path in ["/filer", "/docs/n1", "/files-other"] {
            assert!(files_redirect("", path, &path.parse().unwrap()).is_none());
        }
    }

    #[test]
    fn serve_workspace_roots_without_redirecting_private_deep_links() {
        for root in ["/filer", "/chat", "/tasks", "/docs", "/settings"] {
            assert!(workspace_root(root));
        }
        for link in [
            "/docs/n1",
            "/reset-password",
            "/change-password",
            "/filer/x",
        ] {
            assert!(!workspace_root(link));
        }
    }

    // edition:personal begin personal
    #[test]
    fn drive_oauth_return_serves_settings_without_dropping_fragment() {
        for query in [
            "document_drive=complete",
            "document_drive=connected",
            "health_drive=complete",
            "health_drive=connected",
        ] {
            assert!(drive_oauth_return("/settings", Some(query)), "{query}");
        }
        for (path, query) in [
            ("/settings", None),
            ("/settings", Some("other=1")),
            ("/settings", Some("document_drive=complete&extra=1")),
            ("/chat", Some("document_drive=complete")),
        ] {
            assert!(!drive_oauth_return(path, query), "{path}?{query:?}");
        }
    }
    // edition:personal end personal
}
