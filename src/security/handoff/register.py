"""HTTP operations for browser SSO, registered recipients and consumer apps.

Gateway origin is an internal scope attribute set by the signed Axum
transport. Never use a request header, host or forwarded value as a fallback.
"""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlencode

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .browser import (
    BINDING_PREFIX,
    DIRECT_BINDING,
    DIRECT_COOKIE,
    _navigation,
    NO_STORE,
    bounded,
    browser_cookie,
    empty,
    login_form,
    portal_reauthentication,
    redirect,
    safe_return,
    snapshot,
)
from .protocol import (
    ATLAS,
    ATLAS_CALLBACK,
    CALLBACK,
    CLIENTS_ENV,
    DESTINATION,
    DIRECT,
    direct_source,
    HANDOFF,
    LIFETIME,
    OPAQUE,
    SOURCE,
    Rejected,
    Unavailable,
    authenticate,
    json_data,
    registrations,
)
from .interactive import interactive_owner
from .store import HandoffStore


def _gateway(request: Request, entry: str, action: str) -> None:
    original = request.scope.get("aoitalk.original_uri", "")
    expected = f"{HANDOFF}/{action}"
    if (
        request.method != "GET"
        or request.scope.get("aoitalk.gateway_entry") != entry
        or not isinstance(original, str)
        or original.partition("?")[0] not in (expected, expected.removeprefix("/at"))
        or "authorization" in request.headers
    ):
        raise Rejected()


def _query(request: Request, *names: str) -> tuple[str, ...]:
    pairs = request.query_params.multi_items()
    if tuple(k for k, _ in pairs) != names or any(
        not OPAQUE.fullmatch(v) for _, v in pairs
    ):
        raise Rejected()
    return tuple(v for _, v in pairs)


def _only(headers, name: str) -> str | None:
    values = headers.getlist(name)
    return values[0] if len(values) == 1 else None


async def _body(request: Request) -> dict[str, str]:
    media = (_only(request.headers, "content-type") or "").lower().split(";")
    if media[0].strip() != "application/json" or any(
        p.strip() not in ("", "charset=utf-8") for p in media[1:]
    ):
        raise Rejected()
    return json_data(await bounded(request, 8192))


async def _client_operation(
    request: Request, store: HandoffStore, endpoint: str
) -> Response:
    try:
        if request.method != "POST":
            return empty(405)
        client = authenticate(_only(request.headers, "authorization"))
        bucket = "requests" if endpoint == "requests" else "exchange"
        retry = await store.retry_after(bucket, client)
        if retry:
            return empty(429, retry_after=retry)
        if not client:
            return empty(401)
        # Browser requests must not produce S2S assertions. Node's fetch also
        # sends Sec-Fetch-Mode: cors, so that field alone is not a browser signal.
        if "origin" in request.headers or "sec-fetch-site" in request.headers:
            return empty(403)
        data = await _body(request)
        if endpoint == "requests":
            origin, handle = await store.create(client, data)
            params = urlencode({"request": handle, "state": data["state"]})
            result = {
                "authorization_url": f"{origin}{HANDOFF}/client-authorize?{params}",
                "expires_in": LIFETIME,
            }
        elif endpoint == "consumer-renew":
            result = await store.renew(client, data)
        else:
            result = await store.exchange(
                client, data, consumer=endpoint == "consumer-exchange"
            )
        return JSONResponse(result, headers=NO_STORE)
    except Rejected:
        return empty(400)
    except Exception:
        return empty(503)


def register_handoff(app: Any, server: Any, login: Any) -> None:
    """Register private transport endpoints alongside the shared authentication routes."""

    async def session():
        if server._db_manager is None:
            raise Unavailable()
        return await server._db_manager.get_session()

    from .atlas import register_atlas

    store = HandoffStore(session)
    register_atlas(app, server, store)

    @app.post("/api/auth/login-form", include_in_schema=False)
    async def password_form(request: Request):
        return await login_form(request, login)

    @app.get("/api/auth/handoff/direct-session", include_in_schema=False)
    async def direct_session(request: Request):
        # Only the locally signed, fixed-path forward_auth request is accepted.
        if (
            request.scope.get("aoitalk.gateway_entry") != "direct"
            or request.scope.get("aoitalk.original_uri", "").removesuffix("?") not in (
                HANDOFF + "/direct-session", HANDOFF.removeprefix("/at") + "/direct-session"
            )
            or request.query_params
            or not getattr(server, "auth_enabled", False)
        ):
            return empty(403)
        try:
            if "authorization" in request.headers:
                user = await server._get_user_info_from_request(request, raise_on_db_error=True)
                if not user or user.get("_authority_source") != "bearer":
                    return empty(401)
                if (
                    user.get("is_active") is not True
                    or user.get("is_password_reset_required") is not False
                    or user.get("is_agent")
                ):
                    return empty(403)
            elif not await snapshot(request, server):
                return empty(401)
            return empty(204)
        except Rejected:
            return empty(401)
        except Exception:
            return empty(503)

    @app.get("/api/auth/handoff/direct-launch", include_in_schema=False)
    async def direct_launch(request: Request):
        try:
            _gateway(request, "source", "direct-launch")
            if (
                os.getenv("AOITALK_WAN_DIRECT_ENABLED") != "1"
                or not _navigation(request)
                or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
                or request.query_params
            ):
                raise Rejected()
            source = await snapshot(request, server)
            if not source:
                raise Rejected()
            retry = await store.retry_after("authorize", source)
            if retry:
                return empty(429, retry_after=retry)
            grant = await store.launch(source, "/at/chat")
            return redirect(DIRECT + HANDOFF + "/start?" + urlencode({"grant": grant}))
        except Exception:
            return empty(403)

    @app.get("/api/auth/handoff/start", include_in_schema=False)
    async def start(request: Request):
        try:
            direct = request.scope.get("aoitalk.gateway_entry") == "direct"
            if direct:
                _gateway(request, "direct", "start")
                (grant,) = _query(request, "grant")
                if not _navigation(request):
                    raise Rejected()
                state, binding = await store.start_direct(grant)
            else:
                _gateway(request, "destination", "start")
                if "grant" in request.query_params:
                    raise Rejected()
                values = request.query_params.getlist("next")
                path = safe_return(values[0] if len(values) == 1 else None)
                if await snapshot(request, server):
                    return redirect(DESTINATION + path)
                state, binding = await store.start(path)
            response = redirect(
                SOURCE + HANDOFF + "/authorize?" + urlencode({"state": state})
            )
            response.set_cookie(
                (DIRECT_BINDING if direct else BINDING_PREFIX) + state,
                binding,
                max_age=LIFETIME,
                path="/" if direct else CALLBACK,
                secure=True,
                httponly=True,
                samesite="lax",
            )
            return response
        except Exception:
            return empty(403)

    @app.get("/api/auth/handoff/authorize", include_in_schema=False)
    async def authorize(request: Request):
        try:
            _gateway(request, "source", "authorize")
            (state,) = _query(request, "state")
            challenge = portal_reauthentication(request, server)
            if challenge is not None:
                return challenge
            source = await snapshot(request, server)
            if not source:
                raise Rejected()
            destination, code = await store.authorize_browser(state, source)
            callback_path = ATLAS_CALLBACK if destination == ATLAS else CALLBACK
            return redirect(
                destination + callback_path + "?" + urlencode({"code": code, "state": state})
            )
        except Exception:
            return empty(403)

    @app.get("/api/auth/handoff/callback", include_in_schema=False)
    async def callback(request: Request):
        try:
            direct = request.scope.get("aoitalk.gateway_entry") == "direct"
            _gateway(request, "direct" if direct else "destination", "callback")
            code, state = _query(request, "code", "state")
            binding = browser_cookie(request, (DIRECT_BINDING if direct else BINDING_PREFIX) + state)
            if not binding or not OPAQUE.fullmatch(binding):
                raise Rejected()
            destination = DIRECT if direct else DESTINATION
            if direct:
                previous = browser_cookie(request, DIRECT_COOKIE)
                existing = direct_source(previous) if previous else None
                if existing:
                    # A revoked generation may not block reauthentication. Keep
                    # the account-swap guard for any still-live direct session.
                    from .interactive import browser_identity_request
                    from .protocol import web_token
                    verified = browser_identity_request(
                        request, server, web_token(existing, int(time.time()), password_reset_required=False)
                    )
                    if not await server._get_user_info_from_request(verified, raise_on_db_error=True):
                        existing = None
            else:
                existing = await snapshot(request, server)
            path, token, expires = await store.callback(state, binding, code, existing, destination)
            remaining = expires - int(time.time())
            if remaining < 1:
                raise Rejected()
            response = redirect(destination + safe_return(path))
            secure = {"secure": True, "httponly": True, "samesite": "lax"}
            if direct:
                response.delete_cookie(DIRECT_BINDING + state, path="/", **secure)
                response.set_cookie(DIRECT_COOKIE, token, max_age=remaining, path="/", **secure)
                return response
            response.delete_cookie(BINDING_PREFIX + state, path=CALLBACK, **secure)
            if server.cookie_name != server.next_cookie_name:
                for old_path in ["/", "/at"]:
                    response.delete_cookie(server.cookie_name, path=old_path, **secure)
            response.delete_cookie(server.next_cookie_name, path="/", **secure)
            response.set_cookie(
                server.next_cookie_name, token, max_age=remaining, path="/at", **secure
            )
            return response
        except Exception:
            return empty(403)

    @app.get("/api/auth/handoff/client-authorize", include_in_schema=False)
    async def client_authorize(request: Request):
        try:
            _gateway(request, "source", "client-authorize")
        except Rejected:
            return empty(403)
        try:
            handle, state = _query(request, "request", "state")
        except Rejected:
            return empty(400)
        try:
            try:
                source = await snapshot(request, server)
            except Rejected:
                source = None
            retry = await store.retry_after("authorize", source)
            if retry:
                return empty(429, retry_after=retry)
            if not source:
                return empty(403)
            callback_url, code = await store.authorize_client(handle, state, source)
            return redirect(
                callback_url + "?" + urlencode({"code": code, "state": state})
            )
        except Rejected:
            return empty(403)
        except Exception:
            return empty(503)

    @app.post("/api/auth/handoff/requests", include_in_schema=False)
    async def create_request(request: Request):
        return await _client_operation(request, store, "requests")

    @app.post("/api/auth/handoff/exchange", include_in_schema=False)
    async def exchange(request: Request):
        return await _client_operation(request, store, "exchange")

    @app.post("/api/auth/handoff/consumer-exchange", include_in_schema=False)
    async def consumer_exchange(request: Request):
        return await _client_operation(request, store, "consumer-exchange")

    @app.post("/api/auth/handoff/consumer-renew", include_in_schema=False)
    async def consumer_renew(request: Request):
        return await _client_operation(request, store, "consumer-renew")

    @app.get("/api/auth/handoff/registry-status", include_in_schema=False)
    async def registry_status(request: Request):
        try:
            await interactive_owner(server, request, admin=True)
            return JSONResponse(
                {
                    "fieldPresent": bool(os.getenv(CLIENTS_ENV, "").strip()),
                    "entryCount": len(registrations()),
                },
                headers=NO_STORE,
            )
        except HTTPException as exc:
            message = (
                "認証が必要です" if exc.status_code == 401 else "管理者権限が必要です"
            )
            return JSONResponse(
                {"detail": message}, status_code=exc.status_code, headers=NO_STORE
            )
        except Exception:
            return empty(503)
