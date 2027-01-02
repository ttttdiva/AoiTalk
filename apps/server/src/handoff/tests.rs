use super::*;

const KEY: &str = "fixture-only-key";
const NOW: u64 = 1_800_000_000;
const START: &str = "/at/api/auth/handoff/start?next=%2Fat%2Fchat";

// Independent vectors computed with the Gateway's Node.js URLSearchParams
// serialization and node:crypto HMAC implementation.
fn proof(entry: &'static str, sig: &'static str) -> HeaderMap {
    let mut headers = HeaderMap::new();
    headers.insert(ENTRY, HeaderValue::from_static(entry));
    headers.insert(STAMP, HeaderValue::from_static("1800000000"));
    headers.insert(SIGNATURE, HeaderValue::from_static(sig));
    headers
}

#[test]
fn signature_binds_exact_method_entry_target_and_timestamp() {
    let mut h = proof("destination", "jopB9h0XPfUA3GDz6Z1GowYtKadInPr7u05JlJMbVWU");
    let uri = START.parse().unwrap();
    for now in [NOW - 30, NOW, NOW + 30] {
        assert_eq!(
            verify_signature(&Method::GET, &uri, &h, KEY, now),
            Some("destination")
        );
    }
    for now in [NOW - 31, NOW + 31] {
        assert!(verify_signature(&Method::GET, &uri, &h, KEY, now).is_none());
    }
    for path in ["/api/auth/handoff/start?next=%2fat%2fchat", START] {
        assert!(verify_signature(&Method::GET, &path.parse().unwrap(), &h, KEY, NOW).is_some());
    }
    assert!(verify_signature(&Method::POST, &uri, &h, KEY, NOW).is_none());
    assert!(verify_signature(&Method::GET, &uri, &h, "", NOW).is_none());
    assert!(verify_signature(&Method::GET, &uri, &h, "wrong", NOW).is_none());
    h.insert(ENTRY, HeaderValue::from_static("source"));
    assert!(verify_signature(&Method::GET, &uri, &h, KEY, NOW).is_none());
}

#[test]
fn ignored_transport_parameters_do_not_modify_sensitive_pairs() {
    let h = proof("destination", "aLLz0ENa7i3857DbFXQxCdnqTdSBsWu8c8vmu7kmedo");
    for (uri, valid) in [
        ("/at/docs?project=one&project=two&space=a+b", true),
        (
            "/docs?_rsc=client&project=one&project=two&space=a%20b",
            true,
        ),
        ("/at/docs?project=two&project=one&space=a+b", false),
        ("/at/docs?project=one&space=a+b", false),
        (
            "/at/docs?project=one&project=two&space=a+b&extra=yes",
            false,
        ),
        ("/docs-more?project=one&project=two&space=a+b", false),
    ] {
        assert_eq!(
            verify_signature(&Method::GET, &uri.parse().unwrap(), &h, KEY, NOW).is_some(),
            valid
        );
    }
}

#[test]
fn gateway_85_golden_vector_and_sensitive_path_aliases() {
    let mut h = proof("destination", "sRqDurVjEfs1k4lyFWS4GtzR1rTUE0VWnIh4t3XtEls");
    h.insert(STAMP, HeaderValue::from_static("1700000000"));
    let uri = "/at/api/auth/handoff/start?state=vector%20space&_rsc=transport-token&dup=1&dup=two"
        .parse()
        .unwrap();
    assert_eq!(
        verify_signature(
            &Method::GET,
            &uri,
            &h,
            "browser-handoff-cross-repo-test-secret-0123456789",
            1_700_000_000
        ),
        Some("destination")
    );
    for raw in [
        "/at/api/auth/%6Cogin",
        "/at/%6Cogin",
        "/api%2Fauth%2Fhandoff/start",
    ] {
        let denied = verify_ingress(&Method::GET, &raw.parse().unwrap(), &HeaderMap::new(), None)
            .unwrap_err();
        assert_eq!(denied.status(), 403);
    }
}

#[test]
fn marked_request_requires_explicit_generation_secret() {
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let mut mac = Hmac::<Sha256>::new_from_slice(KEY.as_bytes()).unwrap();
    mac.update(format!("{VERSION}\nsource\n{timestamp}\nGET\n/at/docs").as_bytes());
    let mut h = HeaderMap::new();
    h.insert(ENTRY, HeaderValue::from_static("source"));
    h.insert(
        STAMP,
        HeaderValue::from_str(&timestamp.to_string()).unwrap(),
    );
    h.insert(
        SIGNATURE,
        HeaderValue::from_str(&URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes())).unwrap(),
    );
    let uri = "/at/docs".parse().unwrap();
    assert!(verify_ingress(&Method::GET, &uri, &h, None).is_err());
    assert!(verify_ingress(&Method::GET, &uri, &h, Some("rotated")).is_err());
    assert!(verify_signature(&Method::GET, &uri, &h, KEY, timestamp).is_some());
}

#[test]
fn no_local_or_header_fallback() {
    let h = proof("source", "qPR1eoT_ODDkhJ2wFfL7L_KvsFoBWBqVy1y8GT5xGjc");
    let uri = "/at/api/auth/handoff/authorize?state=Z".parse().unwrap();
    assert_eq!(
        verify_signature(&Method::GET, &uri, &h, KEY, NOW),
        Some("source")
    );
    for name in [ENTRY, STAMP, SIGNATURE] {
        let mut repeated = h.clone();
        repeated.append(name, h[name].clone());
        assert!(verify_signature(&Method::GET, &uri, &repeated, KEY, NOW).is_none());
        repeated.remove(name);
        assert!(verify_signature(&Method::GET, &uri, &repeated, KEY, NOW).is_none());
    }
    for path in [
        "/at/api/auth/handoff/authorize",
        "/api/auth/handoff/start",
        "/api/auth/handoff/callback",
        "/api/auth/handoff/client-authorize",
    ] {
        let mut spoof = HeaderMap::new();
        spoof.insert(header::HOST, HeaderValue::from_static("az-vnetspace.com"));
        spoof.insert(
            "x-forwarded-by",
            HeaderValue::from_static("85-CaddyGateway-ServiceSupervisor"),
        );
        let error = verify_ingress(&Method::GET, &path.parse().unwrap(), &spoof, None).unwrap_err();
        assert_eq!(error.status(), 403);
        assert_eq!(error.headers()[header::REFERRER_POLICY], "no-referrer");
    }
    for path in [
        "/api/auth/login",
        "/api/auth/login-form",
        "/login",
        "/reset-password",
    ] {
        assert_eq!(
            entry_policy(&Method::POST, path, Some("destination")),
            Err(Denial::Forbidden)
        );
        assert!(entry_policy(&Method::POST, path, Some("source")).is_ok());
        assert!(entry_policy(&Method::POST, path, None).is_ok());
    }
    assert_eq!(
        entry_policy(
            &Method::HEAD,
            "/api/auth/handoff/start",
            Some("destination")
        ),
        Err(Denial::Method("GET"))
    );
    assert_eq!(
        entry_policy(&Method::GET, "/api/auth/handoff/start", Some("source")),
        Err(Denial::Forbidden)
    );
    assert_eq!(
        entry_policy(
            &Method::GET,
            "/api/auth/handoff/authorize",
            Some("destination")
        ),
        Err(Denial::Forbidden)
    );
    assert_eq!(
        entry_policy(&Method::OPTIONS, "/api/auth/handoff/exchange", None),
        Err(Denial::Method("POST"))
    );
}

#[test]
fn direct_is_a_distinct_signed_browser_entry() {
    for path in ["/api/auth/handoff/start", "/api/auth/handoff/callback"] {
        assert!(entry_policy(&Method::GET, path, Some("direct")).is_ok());
    }
    for path in [
        "/api/auth/handoff/direct-launch",
        "/api/auth/handoff/authorize",
        "/api/auth/handoff/exchange",
        "/api/auth/login",
    ] {
        assert_eq!(
            entry_policy(&Method::GET, path, Some("direct")),
            Err(Denial::Forbidden)
        );
    }
    for entry in [None, Some("destination"), Some("source")] {
        assert!(entry_policy(&Method::GET, "/api/auth/handoff/direct-session", entry).is_err());
    }
    let mut headers = HeaderMap::new();
    assert!(direct_origin(&Method::POST, &headers).is_err());
    headers.insert(header::UPGRADE, HeaderValue::from_static("websocket"));
    assert!(direct_origin(&Method::GET, &headers).is_err());
    headers.insert(
        header::ORIGIN,
        HeaderValue::from_static("https://other.invalid"),
    );
    assert!(direct_origin(&Method::POST, &headers).is_err());
    // edition:personal begin personal
    headers.insert(
        header::ORIGIN,
        HeaderValue::from_static("https://nk-h01.f5.si"),
    );
    assert!(direct_origin(&Method::POST, &headers).is_err());
    headers.insert(
        header::ORIGIN,
        HeaderValue::from_static("https://at.direct.nk-h01.f5.si"),
    );
    assert!(direct_origin(&Method::POST, &headers).is_ok());
    // edition:personal end personal
    headers.insert(
        header::AUTHORIZATION,
        HeaderValue::from_static("Bearer fixture"),
    );
    assert!(direct_origin(&Method::GET, &headers).is_err());
    headers.remove(header::ORIGIN);
    assert!(direct_origin(&Method::GET, &headers).is_ok());
}

#[test]
fn atlas_entry_is_a_read_only_transport_for_the_reader_only() {
    for path in ["/api/atlas/", "/api/atlas/api/media", "/api/atlas/callback"] {
        assert!(entry_policy(&Method::GET, path, Some("atlas")).is_ok());
        assert!(entry_policy(&Method::HEAD, path, Some("atlas")).is_ok());
        assert!(entry_policy(&Method::POST, path, Some("atlas")).is_err());
    }
    for path in ["/", "/api/health", "/api/atlas/../x", "/api/atlas/%2e"] {
        assert!(entry_policy(&Method::GET, path, Some("atlas")).is_err());
    }
}
