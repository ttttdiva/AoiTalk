"""Source sessions, fixed browser redirects and the minimal form adapter."""

from __future__ import annotations

import json
import os
import time
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit
from uuid import UUID

from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from ...api.routes.payloads import LoginPayload
from .interactive import browser_identity_request, browser_mount, human_session
from .protocol import (
    DESTINATION, HANDOFF, MAX_SESSION, Rejected, Source, TOKEN, direct_source, web_token,
)

DIRECT_COOKIE = "__Host-aoitalk_direct"
DIRECT_BINDING = "__Host-aoitalk_direct_binding_"


BINDING_PREFIX = "__Secure-aoitalk_handoff_binding_"
NO_STORE = {
    "cache-control": "no-store, no-cache, must-revalidate, proxy-revalidate",
    "pragma": "no-cache",
    "expires": "0",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}


def empty(status: int, *, retry_after: int = 0) -> Response:
    headers = dict(NO_STORE)
    if retry_after:
        headers["retry-after"] = str(retry_after)
    return Response(status_code=status, headers=headers)


def redirect(location: str) -> Response:
    return Response(status_code=303, headers={**NO_STORE, "location": location})


def safe_return(raw: str | None, *, base: str = "/at", keep_hash: bool = False) -> str:
    """Restrict redirects to app pages; never derive the origin from Host or Forwarded."""
    default = base + "/chat"
    if not raw or not raw.startswith("/") or len(raw) > 2048:
        return default
    if raw.startswith("//") or "\\" in raw or _controls(raw):
        return default
    try:
        parsed = urlsplit(raw)
        path = parsed.path
        if base and (path == base or path.startswith(base + "/")):
            path = path[len(base) :] or "/"
        decoded = unquote(path, errors="strict")
        if (
            parsed.netloc
            or parsed.scheme
            or not decoded.startswith("/")
            or "//" in decoded
            or "\\" in decoded
            or _controls(decoded)
            or "%" in decoded
            or any(part in (".", "..") for part in decoded.split("/"))
            or decoded.lower().startswith(
                (
                    "/login",
                    "/reset-password",
                    "/change-password",
                    "/api/",
                    "/_next/",
                    "/favicon.ico",
                )
            )
            or decoded.lower() == "/api"
        ):
            return default
        result = (
            base
            if base and path == "/"
            else base + quote(path, safe="/;:,@%~!$&'()*+=")
        )
        if parsed.query:
            result += "?" + quote(parsed.query, safe="/;:,@%~!$&'()*+=?")
        if keep_hash and parsed.fragment:
            result += "#" + quote(parsed.fragment, safe="/;:,@%~!$&'()*+=?")
        return result if len(result) <= 2048 else default
    except (ValueError, UnicodeError):
        return default


def _controls(s: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in s)


def browser_cookie(request: Request, name: str) -> str | None:
    headers = request.headers.getlist("cookie")
    if not headers:
        return None
    if len(headers) != 1:
        raise Rejected()
    values = []
    for pair in headers[0].split(";"):
        key, _, value = pair.strip().partition("=")
        if key.strip() == name:
            if key != name or not value or value.strip() != value:
                raise Rejected()
            values.append(value)
    if len(values) > 1:
        raise Rejected()
    return values[0] if values else None


def direct_scope(scope: dict, server: Any) -> dict:
    """Isolate direct credentials before dispatch to any HTTP or WebSocket handler.

    Never return the short-lived internal representation to the browser.
    Source, timed and inherited parent-domain cookies cannot select the actor.
    """
    if os.getenv("AOITALK_WAN_DIRECT_ENABLED") != "1" or not getattr(server, "auth_enabled", False):
        raise Rejected()
    req = Request({**scope, "type": "http"})
    if scope["type"] == "websocket" and "token" in req.query_params:
        raise Rejected()
    authorization = req.headers.getlist("authorization")
    if authorization:
        if (
            len(authorization) != 1
            or "cookie" in req.headers
            or not authorization[0].startswith("Bearer ")
            or not TOKEN.fullmatch(authorization[0][7:])
        ):
            raise Rejected()
        return scope
    if scope["path"] in (
        "/api/auth/handoff/start", "/api/auth/handoff/callback",
        "/api/mobile/server-identity/challenge",
    ):
        return scope
    token = browser_cookie(req, DIRECT_COOKIE)
    if not token:
        raise Rejected()
    actor = direct_source(token)
    internal = web_token(actor, int(time.time()), password_reset_required=False)
    headers = [(key, value) for key, value in scope["headers"] if key.lower() != b"cookie"]
    headers.append((b"cookie", f"{server.next_cookie_name}={internal}".encode("latin1")))
    return {**scope, "headers": headers}


async def snapshot(request: Request, server: Any, *, admin: bool = False) -> Source | None:
    """None means no credentials; malformed/stale credentials are never anonymous."""
    if "authorization" in request.headers:
        raise Rejected()
    timed = browser_cookie(request, server.cookie_name)
    web = browser_cookie(request, server.next_cookie_name)
    if timed is None and web is None:
        return None
    # An API-issued timed cookie cannot be upgraded to an interactive Web session.
    if timed or not web:
        raise Rejected()
    claims = server._decode_next_session_cookie(web)
    if (
        not isinstance(claims, dict)
        or "purpose" in claims
        or claims.get("password_reset_required") is not False
    ):
        raise Rejected()
    subject = claims.get("sub")
    version = claims.get("session_version", 1)
    expires = claims.get("exp")
    if (
        not isinstance(subject, str)
        or type(version) is not int
        or version < 1
        or type(expires) is not int
        or expires <= time.time()
    ):
        raise Rejected()
    try:
        user_id = UUID(subject)
    except ValueError as exc:
        raise Rejected() from exc
    verified = browser_identity_request(request, server, web)
    user = await server._get_user_info_from_request(verified, raise_on_db_error=True)
    if (
        not user
        or user.get("is_active") is not True
        or user.get("is_password_reset_required") is not False
        or user.get("session_version") != version
        or str(user.get("id")) != str(user_id)
        or not human_session(server, user)
    ):
        raise Rejected()
    if admin and user.get("role") != "admin":
        raise HTTPException(403)
    return Source(user_id, version, min(expires, int(time.time()) + MAX_SESSION))


def _navigation(request: Request) -> bool:
    headers = request.headers
    if request.method != "GET" or "upgrade" in headers:
        return False
    if (
        any(
            key in headers
            for key in (
                "rsc",
                "next-router-prefetch",
                "next-router-state-tree",
                "x-middleware-prefetch",
            )
        )
        or "_rsc" in request.query_params
    ):
        return False
    if "text/x-component" in headers.get("accept", "").lower() or any(
        "prefetch" in headers.get(key, "").lower() for key in ("purpose", "sec-purpose")
    ):
        return False
    if any(
        k in headers
        for k in (
            "sec-fetch-mode",
            "sec-fetch-dest",
            "sec-fetch-user",
            "sec-fetch-site",
        )
    ):
        return (
            headers.get("sec-fetch-mode") == "navigate"
            and headers.get("sec-fetch-dest") == "document"
        )
    return True


async def browser_navigation(request: Request, server: Any) -> Response | None:
    """Call only before returning an SPA document. Assets and APIs have their own policy."""
    if request.scope.get("aoitalk.gateway_entry") == "direct":
        try:
            return None if await snapshot(request, server) else empty(401)
        except Exception:
            return empty(403)
    if request.scope.get("aoitalk.gateway_entry") != "destination":
        return None
    try:
        if await snapshot(request, server):
            return None
        if not _navigation(request):
            return empty(403)
        target = request.scope.get("aoitalk.original_uri")
        if not isinstance(target, str):
            return empty(403)
        # edition:personal begin sns
        if target.split("?", 1)[0] in (
            "/operations/media/oauth/callback",
            "/at/operations/media/oauth/callback",
        ):
            # Never copy an OAuth code to the source or the login URL.
            return empty(403)
        # edition:personal end sns
        return redirect(
            DESTINATION + HANDOFF + "/start?" + urlencode({"next": safe_return(target)})
        )
    except Exception:
        return empty(403)


async def bounded(request: Request, maximum: int) -> bytes:
    lengths = request.headers.getlist("content-length")
    if lengths and (
        len(lengths) != 1
        or not lengths[0].isascii()
        or not lengths[0].isdigit()
        or len(lengths[0]) > 12
        or int(lengths[0]) > maximum
    ):
        raise Rejected()
    data = bytearray()
    async for chunk in request.stream():
        if len(chunk) > maximum - len(data):
            raise Rejected()
        data.extend(chunk)
    if lengths and int(lengths[0]) != len(data):
        raise Rejected()
    return bytes(data)


async def _login_fields(request: Request) -> dict[str, str]:
    headers = request.headers.getlist("content-type")
    if len(headers) != 1 or headers[0].partition(";")[0].strip().lower() not in (
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    ):
        raise Rejected()
    data = await bounded(request, 64 * 1024)

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}

    async with Request(request.scope, receive).form(
        max_files=0,
        max_fields=4,
        max_part_size=16 * 1024,
    ) as form:
        keys = {"username", "password", "credential_source", "next"}
        if (
            set(form) - keys
            or len(form.multi_items()) != len(form)
            or any(not isinstance(v, str) for v in form.values())
        ):
            raise Rejected()
        return dict(form)


_RESUME = "resume-ddns"
_PAGE_HEADERS = {
    **NO_STORE,
    "content-security-policy": "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "x-frame-options": "DENY",
}


def portal_reauthentication(request: Request, server: Any) -> Response | None:
    """An API session may open the portal, but can never authorize a handoff."""
    if (
        request.scope.get("aoitalk.gateway_entry") != "source"
        or not _navigation(request)
        or request.headers.get("sec-fetch-dest") != "document"
        or not browser_cookie(request, server.cookie_name)
        or browser_cookie(request, server.next_cookie_name) is not None
    ):
        return None
    return _reauth_form()


def _reauth_form(*, failed: bool = False) -> Response:
    message = (
        '<p role="alert">ログインできませんでした。入力内容を確認してください。</p>'
        if failed
        else ""
    )
    return HTMLResponse(
        f"""<!doctype html><html lang="ja"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>AoiTalk | 再ログイン</title>
        <main><h1>AoiTalk に再ログイン</h1>
        <p>別のサイトで AoiTalk を開くには、ポータルでの再ログインが必要です。</p>
        {message}
        <form method="post" action="/at/api/auth/login-form">
        <input type="hidden" name="next" value="{_RESUME}">
        <p><label>ユーザー名 <input name="username" autocomplete="username" required></label></p>
        <p><label>パスワード <input type="password" name="password" autocomplete="current-password" required></label></p>
        <p><label>認証先 <select name="credential_source"><option value="local">ローカル</option>
        <option value="active_directory">Active Directory</option></select></label></p>
        <button type="submit">ログインして続ける</button></form></main></html>""",
        status_code=401 if failed else 403,
        # A no-referrer form navigation can send Origin: null. Disclose only
        # the public origin, never the authorization query.
        headers={**_PAGE_HEADERS, "referrer-policy": "origin"},
    )


async def login_form(request: Request, login: Any) -> Response:
    """The JSON handler owns throttle, AD selection, audit and cookie issuance."""
    if (
        request.scope.get("aoitalk.gateway_entry") in ("destination", "direct")
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        return empty(403)
    try:
        fields = await _login_fields(request)
        source = fields.get("credential_source")
        if source is not None:
            source = source.strip().lower().replace("-", "_")
            if source not in ("ad", "active_directory", "local"):
                raise Rejected()
        payload = LoginPayload(
            username=fields.get("username", ""),
            password=fields.get("password", ""),
            credential_source=source,
        )
        target = fields.get("next", "")
        if len(target) > 2048:
            raise Rejected()
    except (ValueError, HTTPException, MultiPartException, Rejected):
        return JSONResponse({"detail": "Invalid login input"}, 400, headers=NO_STORE)
    base = browser_mount(request)
    destination = safe_return(target, base=base, keep_hash=True)
    resume = (
        target == _RESUME and request.scope.get("aoitalk.gateway_entry") == "source"
    )
    try:
        result = await login(payload, request)
    except HTTPException as exc:
        if exc.status_code == 429:
            return JSONResponse(
                {"detail": "Too many login attempts. Try again shortly."},
                status_code=429,
                headers={**NO_STORE, **(exc.headers or {})},
            )
        if resume and exc.status_code == 401:
            return _reauth_form(failed=True)
        error = "auth_unavailable" if exc.status_code >= 500 else "auth_failed"
        if not payload.username or not payload.password:
            error = "missing"
        query = {"next": destination} if target else {}
        query["error"] = error
        return redirect(base + "/login?" + urlencode(query))
    if result.status_code != 200:
        return empty(result.status_code)
    body = json.loads(result.body)
    if body.get("authenticated") is not True:
        return empty(403)
    if body.get("user", {}).get("password_reset_required"):
        response = redirect(base + "/change-password")
    elif resume:
        # Start a fresh transaction after password entry. The previous binding
        # may already have expired. Never carry state or a user URL through login.
        url = DESTINATION + "/at/chat"
        response = HTMLResponse(
            f'<!doctype html><html lang="ja"><meta charset="utf-8">'
            f'<meta http-equiv="refresh" content="0;url={url}">'
            f'<title>AoiTalk</title><a href="{url}">AoiTalk を開く</a></html>',
            headers=_PAGE_HEADERS,
        )
    else:
        response = redirect(destination)
    for value in result.headers.getlist("set-cookie"):
        response.headers.append("set-cookie", value)
    return response
