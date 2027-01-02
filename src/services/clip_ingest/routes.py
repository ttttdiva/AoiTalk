"""Clip ingest model route selection (light = clip_ingest, strong = clip_ingest_strong)."""
from __future__ import annotations

from typing import Any

CLIP_INGEST_ROUTE_KEY = "model_routing.classes.clip_ingest"
CLIP_INGEST_STRONG_ROUTE_KEY = "model_routing.classes.clip_ingest_strong"


def clip_ingest_route(config: Any) -> dict[str, Any]:
    """クリップ取り込み枠の設定を辞書として読む。未設定はメイン継承扱い。"""

    getter = getattr(config, "get", None)
    if not callable(getter):
        return {"inherit": True}
    try:
        raw = getter(CLIP_INGEST_ROUTE_KEY, {}) or {}
    except Exception:
        return {"inherit": True}
    if not isinstance(raw, dict) or not raw:
        return {"inherit": True}
    return dict(raw)


def clip_ingest_strong_is_inherited(config: Any) -> bool:
    getter = getattr(config, "get", None)
    try:
        route = getter(CLIP_INGEST_STRONG_ROUTE_KEY, {}) if callable(getter) else {}
    except Exception:
        route = {}
    return not isinstance(route, dict) or not route or route.get("inherit", True) is not False


def clip_ingest_strong_route(config: Any) -> dict[str, Any]:
    """Strong route; ``inherit`` (or unset) means "use the clip_ingest route"."""

    if clip_ingest_strong_is_inherited(config):
        return clip_ingest_route(config)
    getter = getattr(config, "get")
    return dict(getter(CLIP_INGEST_STRONG_ROUTE_KEY, {}))
