"""API ルートで使う、認証主体の読み取りと DB session の開閉。"""
from __future__ import annotations

from collections.abc import Mapping
from inspect import isawaitable
from typing import Any, Callable

from starlette.exceptions import HTTPException
from starlette.requests import Request


async def _maybe_await(value: Any) -> Any:
    return (
        await value
        if isawaitable(value)
        else value
    )


async def _get_session(
    get_db_manager: Callable[[], Any],
) -> Any:
    manager = (
        get_db_manager()
        if callable(get_db_manager)
        else get_db_manager
    )
    manager = await _maybe_await(manager)
    if (
        manager is None
        or not callable(
            getattr(
                manager,
                "get_session",
                None,
            )
        )
    ):
        raise HTTPException(
            status_code=503,
            detail="database is unavailable",
        )
    try:
        session = await _maybe_await(
            manager.get_session()
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="database is unavailable",
        ) from exc
    if session is None:
        raise HTTPException(
            status_code=503,
            detail="database is unavailable",
        )
    return session


async def _close_session(session: Any) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            await _maybe_await(close())
        except Exception:
            return


async def _actor(
    get_user_from_request: Callable[..., Any],
    request: Request,
) -> Any:
    try:
        user = await _maybe_await(
            get_user_from_request(request)
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
        ) from exc
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
        )
    return user


async def _with_session(
    get_db_manager: Callable[[], Any],
    callback: Callable[[Any], Any],
) -> Any:
    session = await _get_session(
        get_db_manager
    )
    try:
        return await _maybe_await(
            callback(session)
        )
    finally:
        await _close_session(session)


def _principal_projection(
    principal: Any,
) -> dict[str, Any]:
    def field(
        name: str,
        default: Any = None,
    ) -> Any:
        if isinstance(principal, Mapping):
            return principal.get(
                name,
                default,
            )
        return getattr(
            principal,
            name,
            default,
        )

    # Authentication resolves the principal, but callers also need a
    # server-owned authority classification for human-only review actions.
    # A normal browser session is the only implicit human authority; bearer
    # and internal callers remain fail-closed unless they carry an explicit
    # non-human marker.  Never let a client-provided ``is_agent`` value be
    # hidden by an ``actor_type=human`` marker.
    raw_actor_type = field("actor_type", None)
    is_agent = bool(field("is_agent", False))
    authority_source = field("_authority_source", None)
    if is_agent:
        actor_type: Any = "agent"
    elif authority_source == "web_session":
        # A normal browser session is the only implicit human authority.  Do
        # not accept an actor_type supplied by a client/test principal as a
        # substitute for this server-owned authentication provenance.
        actor_type = "human"
    elif authority_source in {"bearer", "internal"}:
        # Non-browser callers stay non-human by default.  An internal,
        # server-stamped classification may be retained, but arbitrary
        # ``actor_type=human`` markers never cross this boundary.
        normalized = str(raw_actor_type or "unknown").strip().lower()
        actor_type = normalized if normalized in {"agent", "system", "unknown"} else "unknown"
    else:
        # Older resolver adapters returned the already-authenticated actor
        # classification without the newer ``_authority_source`` stamp.  The
        # value is still server-owned (the callback above resolves the user;
        # request fields are never read here), so preserve only the explicit
        # human/admin classifications for backwards compatibility.  Requests
        # carrying a bearer/internal source take the fail-closed branch above.
        normalized = str(raw_actor_type or "unknown").strip().lower()
        actor_type = normalized if normalized in {"human", "admin", "agent", "system", "unknown"} else "unknown"

    return {
        "id": field("id"),
        "user_id": field("user_id"),
        "role": field("role", ""),
        "actor_type": actor_type,
        "is_agent": is_agent,
    }
