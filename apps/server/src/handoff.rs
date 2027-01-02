//! Browser identity proof produced by Gateway 85 on its authenticated channel.
//! Validate before changing the inbound URI, serving an SPA or parsing a body.
//! Only the result of this module may populate the application's gateway entry.

use std::{
    env,
    time::{SystemTime, UNIX_EPOCH},
};

use axum::{
    body::Body,
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri, header},
    response::Response,
};
use base64::{Engine as _, engine::general_purpose::URL_SAFE_NO_PAD};
use hmac::{Hmac, KeyInit, Mac};
use percent_encoding::percent_decode_str;
use sha2::Sha256;

const ENTRY: &str = "x-aoitalk-gateway-entry";
const STAMP: &str = "x-aoitalk-gateway-timestamp";
const SIGNATURE: &str = "x-aoitalk-gateway-signature";
const VERSION: &str = "aoitalk-browser-handoff-v1";
const SKEW: u64 = 30;

fn single<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let raw = values.next()?.to_str().ok()?;
    (values.next().is_none() && !raw.is_empty() && raw == raw.trim() && !raw.contains(','))
        .then_some(raw)
}

fn app_path(uri: &Uri) -> &str {
    uri.path()
        .strip_prefix("/at")
        .filter(|p| p.starts_with('/') || p.is_empty())
        .unwrap_or(uri.path())
}

/// 85 signs the URLSearchParams serialization. Preserve order and duplicate
/// business fields. The old Next transport key is not a business parameter.
fn signed_target(uri: &Uri) -> Option<String> {
    if uri.authority().is_some_and(|a| a.as_str().contains('@'))
        || uri
            .scheme_str()
            .is_some_and(|s| !matches!(s, "http" | "https"))
        || !uri.path().starts_with('/')
        || app_path(uri).starts_with("//")
        || uri.path_and_query()?.as_str().contains(['#', '\\'])
    {
        return None;
    }
    let mut result = format!("/at{}", app_path(uri));
    if let Some(query) = uri.query() {
        let mut pairs = form_urlencoded::Serializer::new(String::new());
        for (name, value) in form_urlencoded::parse(query.as_bytes()) {
            if name != "_rsc" {
                pairs.append_pair(&name, &value);
            }
        }
        let encoded = pairs.finish();
        if !encoded.is_empty() {
            result.push('?');
            result.push_str(&encoded);
        }
    }
    Some(result)
}

fn verify_signature(
    method: &Method,
    uri: &Uri,
    headers: &HeaderMap,
    key: &str,
    now: u64,
) -> Option<&'static str> {
    if key.is_empty() {
        return None;
    }
    let entry = match single(headers, ENTRY)? {
        "destination" => "destination",
        "source" => "source",
        "direct" => "direct",
        "atlas" => "atlas",
        _ => return None,
    };
    let stamp = single(headers, STAMP)?;
    if stamp.len() > 16
        || (stamp.len() > 1 && stamp.starts_with('0'))
        || !stamp.bytes().all(|b| b.is_ascii_digit())
        || now.abs_diff(stamp.parse().ok()?) > SKEW
    {
        return None;
    }
    let supplied = single(headers, SIGNATURE)?;
    if supplied.len() != 43 {
        return None;
    }
    let digest = URL_SAFE_NO_PAD.decode(supplied).ok()?;
    let target = signed_target(uri)?;
    let mut mac = Hmac::<Sha256>::new_from_slice(key.as_bytes()).ok()?;
    mac.update(format!("{VERSION}\n{entry}\n{stamp}\n{method}\n{target}").as_bytes());
    mac.verify_slice(&digest).ok()?;
    Some(entry)
}

#[derive(Debug, PartialEq)]
enum Denial {
    Forbidden,
    Method(&'static str),
}

impl Denial {
    fn response(self) -> Response {
        let mut response = Response::new(Body::empty());
        *response.status_mut() = match self {
            Self::Forbidden => StatusCode::FORBIDDEN,
            Self::Method(method) => {
                response
                    .headers_mut()
                    .insert(header::ALLOW, HeaderValue::from_static(method));
                StatusCode::METHOD_NOT_ALLOWED
            }
        };
        let headers = response.headers_mut();
        headers.insert(
            header::CACHE_CONTROL,
            HeaderValue::from_static("no-store, no-cache, must-revalidate, proxy-revalidate"),
        );
        headers.insert(
            header::REFERRER_POLICY,
            HeaderValue::from_static("no-referrer"),
        );
        headers.insert(header::PRAGMA, HeaderValue::from_static("no-cache"));
        headers.insert(header::EXPIRES, HeaderValue::from_static("0"));
        headers.insert(
            header::X_CONTENT_TYPE_OPTIONS,
            HeaderValue::from_static("nosniff"),
        );
        response
    }
}

fn entry_policy(method: &Method, path: &str, entry: Option<&str>) -> Result<(), Denial> {
    if entry == Some("atlas") {
        if !path.starts_with("/api/atlas/")
            || path.contains(['%', '\\'])
            || path.split('/').any(|part| matches!(part, "." | ".."))
            || !matches!(*method, Method::GET | Method::HEAD)
        {
            return Err(Denial::Forbidden);
        }
        return Ok(());
    }
    if matches!(entry, Some("destination" | "direct"))
        && [
            "/login",
            "/reset-password",
            "/api/auth/login",
            "/api/auth/login-form",
            "/api/auth/reset-password",
        ]
        .iter()
        .any(|p| {
            path == *p
                || path
                    .strip_prefix(p)
                    .is_some_and(|rest| rest.starts_with('/'))
        })
    {
        return Err(Denial::Forbidden);
    }
    if matches!(path, "/api/auth/login" | "/api/auth/reset-password") && method == Method::GET {
        return Err(Denial::Method("POST"));
    }
    if entry == Some("direct")
        && path.starts_with("/api/auth/handoff/")
        && !matches!(
            path,
            "/api/auth/handoff/start"
                | "/api/auth/handoff/callback"
                | "/api/auth/handoff/direct-session"
        )
    {
        return Err(Denial::Forbidden);
    }
    let required = match path {
        "/api/auth/handoff/direct-launch" => Some("source"),
        "/api/auth/handoff/direct-session" => Some("direct"),
        "/api/auth/handoff/start" | "/api/auth/handoff/callback" if entry == Some("direct") => {
            Some("direct")
        }
        "/api/auth/handoff/start" | "/api/auth/handoff/callback" => Some("destination"),
        "/api/auth/handoff/authorize" | "/api/auth/handoff/client-authorize" => Some("source"),
        _ => None,
    };
    if required.is_some() && required != entry {
        return Err(Denial::Forbidden);
    }
    if (required.is_some() || path == "/api/auth/handoff/registry-status") && method != Method::GET
    {
        return Err(Denial::Method("GET"));
    }
    if matches!(
        path,
        "/api/auth/handoff/requests"
            | "/api/auth/handoff/exchange"
            | "/api/auth/handoff/consumer-exchange"
            | "/api/auth/handoff/consumer-renew"
            | "/api/auth/login-form"
    ) && method != Method::POST
    {
        return Err(Denial::Method("POST"));
    }
    Ok(())
}

/// Only a browser on the dedicated origin may change state or open a socket.
/// Native transport supplies an explicit application bearer and no Origin.
/// Browser origins accepted on the direct entry. Empty means none is accepted.
const DIRECT_WEB_ORIGINS: &[&str] = &[
    // edition:personal begin personal
    "https://at.direct.nk-h01.f5.si",
    // edition:personal end personal
];
/// Browser origins accepted on the reader entry. Empty means none is accepted.
const ATLAS_WEB_ORIGINS: &[&str] = &[
    // edition:personal begin personal
    "https://atlas.direct.nk-h01.f5.si",
    // edition:personal end personal
];

fn accepted_origin(headers: &HeaderMap, accepted: &[&str]) -> bool {
    single(headers, "origin").is_some_and(|value| accepted.contains(&value))
}

fn direct_origin(method: &Method, headers: &HeaderMap) -> Result<(), Denial> {
    if headers.contains_key(header::AUTHORIZATION) {
        if headers.contains_key(header::ORIGIN)
            || headers.contains_key(header::COOKIE)
            || !single(headers, "authorization")
                .is_some_and(|value| value.starts_with("Bearer ") && value.len() > 7)
        {
            return Err(Denial::Forbidden);
        }
    } else if ((method != Method::GET && method != Method::HEAD)
        || headers.contains_key(header::UPGRADE))
        && (!accepted_origin(headers, DIRECT_WEB_ORIGINS)
            || (headers.contains_key("sec-fetch-site")
                && single(headers, "sec-fetch-site") != Some("same-origin")))
    {
        return Err(Denial::Forbidden);
    }
    Ok(())
}

/// A missing proof is permitted on public and local paths. A malformed
/// proof must not fall back to a local request or a login page.
pub fn verify_ingress(
    method: &Method,
    uri: &Uri,
    headers: &HeaderMap,
    secret: Option<&str>,
) -> Result<Option<&'static str>, Response> {
    let entry = if [ENTRY, STAMP, SIGNATURE]
        .iter()
        .any(|name| headers.contains_key(*name))
    {
        let base = ["AOITALK_PUBLIC_BASE_PATH", "NEXT_PUBLIC_BASE_PATH"]
            .iter()
            .filter_map(|key| env::var(key).ok())
            .find(|s| !s.trim().is_empty());
        if base.is_some_and(|s| s.trim().trim_end_matches('/') != "/at") {
            return Err(Denial::Forbidden.response());
        }
        // The boot generation provides its verified key directly. Inherited
        // environment values are never a fallback for a missing secret.
        let key = secret.ok_or_else(|| Denial::Forbidden.response())?;
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Denial::Forbidden.response())?
            .as_secs();
        Some(
            verify_signature(method, uri, headers, key.trim(), now)
                .ok_or_else(|| Denial::Forbidden.response())?,
        )
    } else {
        None
    };
    if entry == Some("atlas")
        && (env::var("AOITALK_ATLAS_DIRECT_ENABLED").as_deref() != Ok("1")
            || headers.contains_key(header::AUTHORIZATION)
            || headers.contains_key(header::UPGRADE)
            || (headers.contains_key(header::ORIGIN)
                && !accepted_origin(headers, ATLAS_WEB_ORIGINS)))
    {
        return Err(Denial::Forbidden.response());
    }
    if entry == Some("direct") {
        if env::var("AOITALK_WAN_DIRECT_ENABLED").as_deref() != Ok("1") {
            return Err(Denial::Forbidden.response());
        }
        direct_origin(method, headers).map_err(Denial::response)?;
    }
    let path = app_path(uri);
    // Routing decodes the path once. Do not let alternate encodings reach
    // authentication handlers under a different signed path or policy.
    if path.contains('%') {
        let decoded = percent_decode_str(path)
            .decode_utf8()
            .map_err(|_| Denial::Forbidden.response())?;
        if ["/api/auth/", "/login", "/reset-password"]
            .iter()
            .any(|p| decoded.starts_with(p))
        {
            return Err(Denial::Forbidden.response());
        }
    }
    entry_policy(method, path, entry).map_err(Denial::response)?;
    Ok(entry)
}

#[cfg(test)]
mod tests;
