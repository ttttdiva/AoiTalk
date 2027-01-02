"""Request-scoped session LLM main route override."""

from __future__ import annotations

import contextvars
from typing import Any

_SESSION_MAIN_ROUTE_OVERRIDE: contextvars.ContextVar[dict[str, str] | None] = (
    contextvars.ContextVar(
        "aoitalk_session_main_route_override",
        default=None,
    )
)
def session_main_route_override() -> dict[str, str] | None:
    raw = _SESSION_MAIN_ROUTE_OVERRIDE.get()
    if not isinstance(raw, dict):
        return None
    fragment = {
        key: str(raw.get(key) or "").strip()
        for key in ("provider", "model", "effort", "pool_id", "billing")
    }
    if not fragment.get("pool_id"):
        fragment.pop("pool_id", None)
    if fragment.get("billing") != "paid":
        fragment.pop("billing", None)
    if not any(fragment.values()):
        return None
    return fragment


def bind_session_main_route_override(
    main_route: dict[str, Any] | None,
) -> contextvars.Token[dict[str, str] | None]:
    if not isinstance(main_route, dict):
        return _SESSION_MAIN_ROUTE_OVERRIDE.set(None)
    fragment = {
        "provider": str(main_route.get("provider") or "").strip().lower(),
        "model": str(main_route.get("model") or "").strip(),
        "effort": str(
            main_route.get("effort") or main_route.get("reasoning_effort") or ""
        ).strip(),
        "pool_id": str(main_route.get("pool_id") or "").strip(),
        "billing": str(main_route.get("billing") or "").strip(),
    }
    if not fragment.get("pool_id"):
        fragment.pop("pool_id", None)
    if fragment.get("billing") != "paid":
        fragment.pop("billing", None)
    if not any(fragment.values()):
        return _SESSION_MAIN_ROUTE_OVERRIDE.set(None)
    return _SESSION_MAIN_ROUTE_OVERRIDE.set(fragment)


def reset_session_main_route_override(
    token: contextvars.Token[dict[str, str] | None],
) -> None:
    _SESSION_MAIN_ROUTE_OVERRIDE.reset(token)


__all__ = [
    "bind_session_main_route_override",
    "reset_session_main_route_override",
    "session_main_route_override",
]
