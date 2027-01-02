"""Authenticated, read-only transport to the loopback MediaAtlas Web reader."""

from __future__ import annotations

import hmac
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import StreamingResponse

from .browser import NO_STORE, _navigation, browser_cookie, empty, redirect, snapshot
from .interactive import browser_identity_request
from .protocol import (
    ATLAS,
    HANDOFF,
    LIFETIME,
    OPAQUE,
    SOURCE,
    Rejected,
    direct_source,
    web_token,
)
from .store import HandoffStore

_SESSION = "__Host-atlas_session"
_BINDING = "__Host-atlas_binding_"
_SECURE = dict(path="/", secure=True, httponly=True, samesite="lax")
_MEDIA = re.compile(r"api/media/[A-Za-z0-9_-]{1,160}/(content|thumbnail)")
_BYTES = re.compile(r"bytes=(?:[0-9]{1,20}-[0-9]{0,20}|-[0-9]{1,20})")
_UPSTREAM = "http://127.0.0.1:18865"
_RESPONSE_HEADERS = {
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "content-security-policy",
    "cross-origin-resource-policy",
    "x-frame-options",
}


def _key() -> bytes:
    # Current-user DPAPI. Neither the plaintext key nor its hex form is placed
    # in the inherited process environment.
    import win32crypt

    path = Path(os.environ["AOITALK_ATLAS_WEB_KEY_FILE"])
    if (
        not path.is_absolute()
        or path.name != "atlas-web.key.dpapi"
        or path.stat().st_size > 4096
    ):
        raise ValueError()
    _, key = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)
    if len(key) != 32:
        raise ValueError()
    return key


def _target(request: Request) -> tuple[str, str]:
    path = request.scope["path"].removeprefix("/api/atlas/")
    pairs = request.query_params.multi_items()
    params = dict(pairs)
    ranges = request.headers.getlist("range")
    if len(params) != len(pairs) or len(request.scope["query_string"]) > 4096:
        raise Rejected()
    if ranges and (
        len(ranges) != 1
        or not path.endswith("/content")
        or not _BYTES.fullmatch(ranges[0])
    ):
        raise Rejected()
    if path == "api/media":
        if (
            params.keys() - {"kind", "limit", "q", "cursor"}
            or params.get("kind") not in ("image", "video")
            or params.get("limit") != "48"
        ):
            raise Rejected()
    elif _MEDIA.fullmatch(path):
        if params != ({"size": "512"} if path.endswith("/thumbnail") else {}):
            raise Rejected()
    elif path not in ("", "reader.js", "reader.css") or params:
        raise Rejected()
    query = "?" + urlencode(pairs) if pairs else ""
    return "/atlas/" + path + query, ranges[0] if ranges else ""


def _signed(request: Request) -> httpx.Request:
    target, interval = _target(request)
    headers = {"Accept-Encoding": "identity"}
    if interval:
        headers["Range"] = interval
    upstream = httpx.Request(request.method, _UPSTREAM + target, headers=headers)
    stamp, nonce = str(int(time.time())), secrets.token_hex(16)
    message = "\n".join(
        (
            "atlas-web-v1",
            request.method,
            upstream.url.raw_path.decode("ascii"),
            interval,
            stamp,
            nonce,
        )
    )
    mac = hmac.digest(_key(), message.encode("ascii"), "sha256").hex()
    upstream.headers["Authorization"] = f"Atlas-Web {stamp}:{nonce}:{mac}"
    return upstream


class _ReaderStream(StreamingResponse):
    """Release the socket even if the downstream disconnects before the first byte."""

    def __init__(self, client: httpx.AsyncClient, response: httpx.Response):
        self.client = client
        self.upstream = response
        headers = {k: v for k, v in response.headers.items() if k in _RESPONSE_HEADERS}
        super().__init__(
            response.aiter_raw(),
            status_code=response.status_code,
            headers={
                **headers,
                **NO_STORE,
                "cross-origin-resource-policy": "same-origin",
            },
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.upstream.aclose()
            await self.client.aclose()


async def _stream(request: Request):
    upstream = _signed(request)
    client = httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=60)
    try:
        response = await client.send(upstream, stream=True)
        if response.status_code in (200, 206, 416):
            return _ReaderStream(client, response)
        await response.aclose()
    except BaseException:
        await client.aclose()
        raise
    await client.aclose()
    return empty(404 if response.status_code == 404 else 502)


async def _atlas_actor(request, server, *, admin=True):
    token = browser_cookie(request, _SESSION)
    if not token:
        return None
    try:
        actor = direct_source(token, audience=ATLAS)
        internal = web_token(actor, int(time.time()), password_reset_required=False)
        return await snapshot(
            browser_identity_request(request, server, internal), server, admin=admin
        )
    except Rejected:
        return None


async def _handoff(request, server, store, action, entry):
    from .register import _query

    if (
        os.getenv("AOITALK_ATLAS_DIRECT_ENABLED") != "1"
        or not _navigation(request)
        or entry != ("source" if action == "direct-launch" else "atlas")
    ):
        raise Rejected()
    if action == "direct-launch":
        if (
            request.query_params
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            raise Rejected()
        actor = await snapshot(request, server, admin=True)
        if not actor:
            raise Rejected()
        retry = await store.retry_after("authorize", actor)
        if retry:
            return empty(429, retry_after=retry)
        grant = await store.launch(actor, "/atlas/", destination=ATLAS)
        return redirect(ATLAS + "/atlas/start?" + urlencode({"grant": grant}))
    if action == "start":
        (grant,) = _query(request, "grant")
        state, binding = await store.start_direct(grant, destination=ATLAS)
        response = redirect(
            SOURCE + HANDOFF + "/authorize?" + urlencode({"state": state})
        )
        response.set_cookie(_BINDING + state, binding, max_age=LIFETIME, **_SECURE)
        return response
    code, state = _query(request, "code", "state")
    binding = browser_cookie(request, _BINDING + state)
    if not binding or not OPAQUE.fullmatch(binding):
        raise Rejected()
    existing = await _atlas_actor(request, server, admin=False)
    _, token, expires = await store.callback(state, binding, code, existing, ATLAS)
    remaining = expires - int(time.time())
    if remaining <= 0:
        raise Rejected()
    response = redirect(ATLAS + "/atlas/")
    response.delete_cookie(_BINDING + state, **_SECURE)
    response.set_cookie(_SESSION, token, max_age=remaining, **_SECURE)
    return response


def register_atlas(app, server, store: HandoffStore) -> None:
    @app.get("/api/atlas/", include_in_schema=False)
    @app.head("/api/atlas/", include_in_schema=False)
    @app.get("/api/atlas/{rest:path}", include_in_schema=False)
    @app.head("/api/atlas/{rest:path}", include_in_schema=False)
    async def atlas(request: Request):
        if not os.getenv("AOITALK_ATLAS_WEB_KEY_FILE"):
            return empty(404)
        entry = request.scope.get("aoitalk.gateway_entry")
        path = request.scope["path"].removeprefix("/api/atlas/")
        handoff = path in ("start", "callback", "direct-launch")
        if (
            not getattr(server, "auth_enabled", False)
            or entry not in (None, "source", "atlas")
            or "authorization" in request.headers
            or "upgrade" in request.headers
            or (entry == "atlas" and os.getenv("AOITALK_ATLAS_DIRECT_ENABLED") != "1")
            or (
                not handoff
                and request.headers.get("sec-fetch-site") in ("same-site", "cross-site")
                and not _navigation(request)
            )
        ):
            return empty(403)
        try:
            if handoff:
                return await _handoff(request, server, store, path, entry)
            if entry == "atlas":
                actor = await _atlas_actor(request, server)
            else:
                actor = await snapshot(request, server, admin=True)
            if not actor:
                return empty(401)
        except Rejected:
            return empty(403 if handoff else 401)
        except HTTPException as exc:
            return empty(403 if exc.status_code == 403 else 401)
        except Exception:
            return empty(503)
        try:
            return await _stream(request)
        except Rejected:
            return empty(404)
        except Exception:
            return empty(503)
