"""A signed, user-bound interactive browser session for personal operations.

The native mobile/API cookie must never become sufficient for this gate.
Only the password flow on the approved Web origin, or the single-use DDNS
handoff, can issue a browser session. Each use rechecks the live user.
"""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from ...api.public_base_path import normalize_public_base_path
from .protocol import DESTINATION, MAX_SESSION, SOURCE, Source, Unavailable, web_token

NON_BROWSER_HEADERS = (
    "authorization",
    "x-internal-auth",
    "x-forwarded-authority-source",
    "x-forwarded-user",
    "x-forwarded-user-id",
    "x-aoitalk-auth-adapter",
    "x-remote-consumer-ticket",
    "x-agent-id",
    "x-aoitalk-agent-id",
)


def _port(value: str, default: str) -> str | None:
    text = os.getenv(value) or default
    if (
        not text.isascii()
        or not text.isdigit()
        or len(text) > 5
        or not 0 < int(text) <= 65535
    ):
        return None
    return "" if int(text) == 443 else f":{int(text)}"


def _local_origins(server: Any, request: Request) -> set[str]:
    # Host/Forwarded are never used to extend this list. Allow the direct
    # loopback listener, configured HTTPS deployments and bootstrap endpoint.
    origins = set()
    listener = request.scope.get("server")
    if listener and listener[0] in ("127.0.0.1", "::1", "localhost"):
        scheme = request.scope.get("scheme", "http")
        port = listener[1]
        port_suffix = (
            "" if (scheme, port) in (("http", 80), ("https", 443)) else f":{port}"
        )
        for host in ("localhost", "127.0.0.1", "[::1]"):
            origins.add(f"{scheme}://{host}{port_suffix}")
    public = _port("AOITALK_HTTPS_PORT", "6002")
    bootstrap = _port("AOITALK_BOOTSTRAP_HTTPS_PORT", "8443")
    for suffix in (public, bootstrap):
        if suffix is not None:
            origins.update(
                f"https://{host}{suffix}"
                for host in ("localhost", "127.0.0.1", "[::1]")
            )
    site = os.getenv("AOITALK_PUBLIC_HOST", "").strip().lower()
    if site and public is not None and not any(ch in site for ch in "/\\?#@*"):
        origins.add(f"https://{site}{public}")
    configured = getattr(server, "_build_cors_origins", None)
    if configured:
        origins.update(s for s in configured() if s.startswith("https://"))
    return origins - {SOURCE, DESTINATION}


def _browser_origin(request: Request, server: Any) -> str | None:
    if (
        request.method != "POST"
        or any(name in request.headers for name in NON_BROWSER_HEADERS)
        or request.headers.getlist("sec-fetch-site") != ["same-origin"]
        or not getattr(server, "auth_enabled", False)
    ):
        return None
    fetch_mode = request.headers.getlist("sec-fetch-mode")
    if len(fetch_mode) != 1 or fetch_mode[0] not in ("cors", "same-origin", "navigate"):
        return None
    origins = request.headers.getlist("origin")
    if len(origins) != 1:
        return None
    origin = origins[0]
    entry = request.scope.get("aoitalk.gateway_entry")
    if entry is not None:
        return origin if entry == "source" and origin == SOURCE else None
    if request.scope.get("aoitalk.web_port") is not True:
        return None
    if origin not in _local_origins(server, request):
        return None
    authority = urlsplit(origin).netloc
    host = request.headers.getlist("host")
    if len(host) != 1:
        return None
    # A local 85 gateway may rewrite Host. It cannot make an arbitrary
    # origin authoritative: the independently configured allow-list is above.
    if host[0].lower() != authority and request.headers.getlist("x-forwarded-host") != [
        authority
    ]:
        return None
    return origin


def browser_mount(request: Request) -> str:
    # A signed gateway may forward a prefix-stripped URI. Its public mount
    # remains /at, so its cookie cannot cover neighboring applications.
    if request.scope.get("aoitalk.gateway_entry") in ("source", "destination"):
        return "/at"
    raw = request.scope.get("aoitalk.original_uri")
    if raw is None:
        return normalize_public_base_path()
    return "/at" if raw.partition("?")[0].startswith("/at/") else ""


def attach_interactive_session(
    response: Response,
    request: Request,
    server: Any,
    *,
    user_id: Any,
    session_version: int,
    password_reset_required: bool,
) -> bool:
    """Call only after successful password validation and the normal login audit.

    False keeps the ordinary API cookie. A signing/configuration failure on a
    verified browser request is an error, never a fallback to weaker credentials.
    """
    origin = _browser_origin(request, server)
    if not origin:
        return False
    path = request.scope.get("path")
    if path not in (
        "/api/auth/login",
        "/api/auth/login-form",
        "/api/auth/change-password",
    ):
        return False
    if path == "/api/auth/change-password":
        previous = server._get_request_cookie(request, server.next_cookie_name)
        claims = server._decode_next_session_cookie(previous) if previous else None
        if (
            not isinstance(claims, dict)
            or claims.get("sub") != str(user_id)
            or "purpose" in claims
            or type(claims.get("exp")) is not int
            or claims["exp"] <= time.time()
        ):
            return False
    if (
        type(session_version) is not int
        or session_version <= 0
        or type(password_reset_required) is not bool
        or not user_id
        or server.next_cookie_name == server.cookie_name
    ):
        raise HTTPException(503, "Webセッションを発行できません")
    now = int(time.time())
    lifetime = min(MAX_SESSION, server.session_ttl_seconds)
    if type(lifetime) is not int or lifetime <= 0:
        raise HTTPException(503, "Webセッションを発行できません")
    try:
        actor = Source(UUID(str(user_id)), session_version, now + lifetime)
        token = web_token(actor, now, password_reset_required=password_reset_required)
    except (Unavailable, ValueError) as exc:
        raise HTTPException(503, "Webセッションを発行できません") from exc
    options = {
        "secure": origin.startswith("https://"),
        "httponly": True,
        "samesite": "lax",
    }
    prefix = browser_mount(request) or "/"
    for location in ("/", "/at"):
        response.delete_cookie(server.cookie_name, path=location, **options)
        if location != prefix:
            response.delete_cookie(server.next_cookie_name, path=location, **options)
    response.set_cookie(
        server.next_cookie_name, token, path=prefix, max_age=lifetime, **options
    )
    response.headers["cache-control"] = "private, no-store"
    return True


def browser_identity_request(request: Request, server: Any, token: str) -> Request:
    # Only this signed token may choose the owner. No inherited identity from
    # headers, API cookies or any other transport credential may participate.
    return Request(
        {
            **request.scope,
            "headers": [
                (b"cookie", f"{server.next_cookie_name}={token}".encode("latin1"))
            ],
        }
    )


def human_session(server: Any, user: dict) -> bool:
    return (
        getattr(server, "auth_enabled", True) is not False
        and user.get("_authority_source") == "web_session"
        and not user.get("is_agent")
        and all(
            user.get(key) in (None, "", "human", "user")
            for key in ("actor_type", "principal_kind")
        )
    )


async def interactive_owner(server: Any, request: Request, *, admin: bool) -> str:
    """Revalidate only the dedicated browser credential, with no inherited identity."""
    if "authorization" in request.headers or not request.headers.get("cookie"):
        raise HTTPException(401, "本人のWebセッションが必要です")
    cookie = server._get_request_cookie(request, server.next_cookie_name)
    if not cookie:
        raise HTTPException(401, "署名済みWebセッションが必要です")
    verified = browser_identity_request(request, server, cookie)
    try:
        subject = server._get_next_user_id_from_request(
            verified, raise_on_db_error=True
        )
        if not subject:
            raise HTTPException(401, "署名済みWebセッションが必要です")
        user = await server._get_user_info_from_request(
            verified, raise_on_db_error=True
        )
    except ValueError as exc:
        raise HTTPException(401, "WebセッションのユーザーIDが不正です") from exc
    if not user:
        raise HTTPException(401, "本人のWebセッションが必要です")
    if not human_session(server, user) or (admin and user.get("role") != "admin"):
        raise HTTPException(
            403,
            "本人の管理者Webセッションが必要です"
            if admin
            else "本人のWebセッションが必要です",
        )
    try:
        owner = str(UUID(str(user["id"])))
        if owner != str(UUID(str(subject))):
            raise HTTPException(403, "Webセッションの主体が一致しません")
        return owner
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(403, "永続ユーザーIDが必要です") from exc
