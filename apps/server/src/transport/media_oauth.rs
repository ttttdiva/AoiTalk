//! A single-use, asset-free landing page for media OAuth. The confidential
//! provider parameters are read only in the browser. They are never copied to
//! HTML, logs, fragments, an analytics event or the application's route state.

use super::Scope;
use axum::{
    http::{StatusCode, header},
    response::{Html, IntoResponse, Response},
};
use uuid::Uuid;

pub(super) fn callback(scope: &Scope) -> Response {
    render(scope.original_uri.starts_with("/at/"))
}

fn render(mounted: bool) -> Response {
    let nonce = Uuid::new_v4().simple().to_string();
    let prefix = if mounted { "/at" } else { "" };
    let body = PAGE
        .replace("__NONCE__", &nonce)
        .replace("__MOUNT__", prefix);
    let policy = format!(
        "default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; \
         connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    );
    (
        StatusCode::OK,
        [
            (header::CACHE_CONTROL, "no-store, max-age=0"),
            (header::REFERRER_POLICY, "no-referrer"),
            (header::X_CONTENT_TYPE_OPTIONS, "nosniff"),
            (header::X_FRAME_OPTIONS, "DENY"),
            (header::CONTENT_SECURITY_POLICY, policy.as_str()),
        ],
        Html(body),
    )
        .into_response()
}

const PAGE: &str = r#"<!doctype html>
<html lang="ja"><head>
<meta charset="UTF-8"><meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>本人接続 · AoiTalk</title>
<style nonce="__NONCE__">
:root{color-scheme:light dark}
body{margin:0;display:grid;min-height:100dvh;place-items:center;font:14px/1.65 system-ui,sans-serif}
main{width:min(28rem,calc(100% - 32px))}h1{font-size:1.15rem}
</style></head><body>
<main><h1>AoiTalk · 本人接続</h1>
<p id="status" role="status">接続結果を確認しています…</p>
<noscript>JavaScript が必要です。接続状態を確認してください。</noscript>
<a href="__MOUNT__/#/operations/settings/connections">外部連携に戻る</a></main>
<script nonce="__NONCE__">
(async () => {
  const home = '__MOUNT__/#/operations/settings/connections';
  const query = new URLSearchParams(location.search);
  try { history.replaceState(null, '', '__MOUNT__/operations/media/oauth/callback'); }
  catch { location.replace(home); return; }
  let account = '';
  try {
    account = sessionStorage.getItem('aoitalk-media-account-v2') || '';
    sessionStorage.removeItem('aoitalk-media-account-v2');
  } catch {}
  const finish = outcome => {
    try { sessionStorage.setItem('aoitalk-media-result-v2', outcome); } catch {}
    location.replace(home);
  };
  const states = query.getAll('state');
  const codes = query.getAll('code');
  const denied = query.getAll('error');
  if (states.length !== 1 || !states[0].trim() || states[0].length > 4096 ||
      codes.length + denied.length !== 1 ||
      (codes.length && (!codes[0].trim() || codes[0].length > 16384)) ||
      (denied.length && (!denied[0].trim() || denied[0].length > 256))) {
    finish('invalid'); return;
  }
  const body = JSON.stringify(denied.length ? {state:states[0],error:denied[0]} : {state:states[0],code:codes[0]});
  if (new TextEncoder().encode(body).byteLength > 16384) { finish('invalid'); return; }
  try {
    const response = await fetch('__MOUNT__/api/operations/media/oauth/callback', {
      method:'POST', credentials:'same-origin', mode:'same-origin', redirect:'error',
      referrerPolicy:'no-referrer', cache:'no-store', body,
      headers:{'Content-Type':'application/json','X-AoiTalk-Client':'workspace'},
      signal:AbortSignal.timeout(45000)
    });
    if (!response.ok) {
      finish(response.status === 401 ? 'login' : response.status === 409 ? 'stale' : 'unconfirmed');
      return;
    }
    const value = await response.json();
    if (!account || value?.platform_account_id !== account) { finish('unconfirmed'); return; }
    if (value.status === 'consent_denied') finish('denied');
    else if (value.status === 'connected' && !denied.length) finish('connected');
    else finish('unconfirmed');
  } catch { finish('unconfirmed'); }
})();
</script></body></html>"#;

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::to_bytes;

    #[tokio::test]
    async fn nonce_is_unique_and_only_mounted_destinations_are_used() -> anyhow::Result<()> {
        let response = render(true);
        let policy = response.headers()[header::CONTENT_SECURITY_POLICY]
            .to_str()?
            .to_owned();
        assert_ne!(
            policy,
            render(true).headers()[header::CONTENT_SECURITY_POLICY].to_str()?
        );
        assert!(policy.contains("connect-src 'self'"));
        assert!(policy.contains("frame-ancestors 'none'"));
        assert_eq!(response.headers()[header::REFERRER_POLICY], "no-referrer");
        assert!(
            response.headers()[header::CACHE_CONTROL]
                .to_str()?
                .contains("no-store")
        );
        let html = String::from_utf8(to_bytes(response.into_body(), 16384).await?.to_vec())?;
        assert!(html.contains("fetch('/at/api/operations/media/oauth/callback'"));
        assert!(html.contains("'/at/#/operations/settings/connections'"));
        assert!(!html.contains("__NONCE__") && !html.contains("__MOUNT__"));
        assert!(!html.contains("src="));
        let root = String::from_utf8(to_bytes(render(false).into_body(), 16384).await?.to_vec())?;
        assert!(root.contains("fetch('/api/operations/media/oauth/callback'"));
        assert!(!root.contains("/at/"));
        Ok(())
    }
}
