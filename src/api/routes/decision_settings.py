"""Web settings API for DecisionRouter provider enablement and fallback order."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from ...services.decision_provider import (
    DECISION_ROUTER_CONFIG_KEY,
    GEMINI,
    _read_config_section,
    normalize_decision_router_config,
    registered_decision_providers,
)
from ...services.decision_router import ORDERS
from ...services.llm_engine_switch_service import persist_config_changes
from ...services.outbound_privacy_service import current_effective_privacy_mode
from ...services.torchcast_decision_runtime import TORCHCAST_MODEL, torchcast_runtime
from ..operations import Application, Depends

_PATH = "/api/settings/decision-router"
_PRIVATE = {"Cache-Control": "private, no-store"}

_STATUS_LABELS = {
    "stopped": "停止中",
    "downloading": "ダウンロード中",
    "starting": "起動中",
    "running": "実行中",
    "error": "エラー",
}


class DecisionProviderToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    enabled: bool


class DecisionRouterUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[DecisionProviderToggle] = Field(default_factory=list)


def _provider_status(config: Any, provider_id: str, kind: str) -> tuple[str, bool]:
    if kind == "local":
        if provider_id == TORCHCAST_MODEL:
            try:
                snap = torchcast_runtime.snapshot(config)
                raw = str(snap.get("local_status") or "stopped")
                return _STATUS_LABELS.get(raw, raw), raw == "running"
            except Exception:
                return "確認不可", False
        return "停止中", False
    if provider_id == GEMINI:
        ok = bool(os.environ.get("GEMINI_DECISION_API_KEY", "").strip())
        return ("APIキー設定済み" if ok else "APIキー未設定"), ok
    if provider_id == "jev":
        ok = bool(os.environ.get("JEV_API_KEY", "").strip())
        return ("APIキー設定済み" if ok else "APIキー未設定"), ok
    return "設定未確認", False


def build_decision_router_view(config: Any, *, can_edit: bool) -> dict[str, Any]:
    raw = _read_config_section(config, DECISION_ROUTER_CONFIG_KEY)
    normalized = normalize_decision_router_config(raw)
    specs = {spec.id: spec for spec in registered_decision_providers()}
    providers: list[dict[str, Any]] = []
    effective_order: list[str] = []
    for entry in normalized:
        spec = specs[entry["id"]]
        status_label, ready = _provider_status(config, spec.id, spec.kind)
        enabled = bool(entry["enabled"])
        if enabled:
            effective_order.append(spec.id)
        providers.append(
            {
                "id": spec.id,
                "label": spec.label,
                "kind": spec.kind,
                "enabled": enabled,
                "default_enabled": spec.default_enabled,
                "cost_label": spec.cost_label,
                "status_label": status_label,
                "ready": ready,
            }
        )

    privacy_mode = current_effective_privacy_mode(config)
    return {
        "providers": providers,
        "effective_order": effective_order,
        "privacy_mode": privacy_mode,
        "applied_targets": [
            "AoiDots 難易度判定（card_difficulty）",
            "一般の閉集合判定（既定ルート）",
        ],
        "excluded_targets": [
            {
                "purpose": "search_rank",
                "label": "検索順位（search_rank）",
                "route": [specs[p].label if p in specs else p for p in ORDERS["search_rank"]],
            },
            {
                "purpose": "browser_scope",
                "label": "ブラウザ範囲（browser_scope）",
                "route": [specs[p].label if p in specs else p for p in ORDERS["browser_scope"]],
            },
            {
                "purpose": "external_app",
                "label": "外部アプリ明示順",
                "route": [],
            },
        ],
        "fallback_label": "普通 / 単独（card_difficulty）",
        "can_edit": can_edit,
    }


def register_decision_settings_routes(
    app: Application,
    server: Any,
    require_auth: Any,
    human_admin: Any,
) -> None:
    async def _can_edit(request: Request) -> bool:
        try:
            await human_admin(request)
            return True
        except HTTPException:
            return False

    @app.get(_PATH)
    async def get_decision_router_settings(
        request: Request,
        _: None = Depends(require_auth),
    ):
        """Return registered decision models, order, enablement, and route scope."""
        can_edit = await _can_edit(request)
        view = await asyncio.to_thread(
            build_decision_router_view, server.config, can_edit=can_edit
        )
        return JSONResponse(view, headers=_PRIVATE)

    @app.put(_PATH)
    async def put_decision_router_settings(
        request: Request,
        payload: DecisionRouterUpdate,
        _: None = Depends(require_auth),
    ):
        """Persist DecisionRouter provider order and enablement flags."""
        try:
            await human_admin(request)
        except HTTPException as error:
            raise HTTPException(
                error.status_code,
                "人間の管理者による認証が必要です。",
                headers=_PRIVATE,
            ) from None
        try:
            normalized = normalize_decision_router_config(
                [item.model_dump() for item in payload.providers],
                strict=True,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc), headers=_PRIVATE) from None
        await asyncio.to_thread(
            persist_config_changes,
            server.config,
            {DECISION_ROUTER_CONFIG_KEY: {"providers": normalized}},
        )
        view = await asyncio.to_thread(
            build_decision_router_view, server.config, can_edit=True
        )
        return JSONResponse(view, headers=_PRIVATE)
