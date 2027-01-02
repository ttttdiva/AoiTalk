"""成人向けチームで使うローカルモデルの設定 API。"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.operations import Application, Depends
from src.api.router_helpers import cookie_auth_dependency
from src.api.routes.aoidots_routes import AoidotsControlModel, control_models
from src.api.routes.aoidots_settings_routes import CONFLICT, _stored
from src.app_config_store import load_stored_app_config_sync, update_app_config_keys_sync
from src.features import Features

SPECIALTY_KEY = "agent_jobs.specialty_teams.nsfw.local_route"
LOCAL_PROVIDER = "openai_compatible_local"


class AoidotsNsfwModelsOut(BaseModel):
    can_update: bool
    local_models: list[AoidotsControlModel]
    local_model_id: str | None


class AoidotsNsfwLocalSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_id: str | None = Field(default=None, max_length=512)
    expected: str | None = Field(default=None, max_length=512)


class AoidotsNsfwModelsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local: AoidotsNsfwLocalSelection


def register_nsfw_model_routes(app: Application, server: Any) -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    lock = asyncio.Lock()

    async def can_update(request: Request) -> bool:
        return getattr(server, "auth_enabled", True) is False or bool(await server._is_admin_user(request))

    async def require_admin(request: Request) -> None:
        if not await can_update(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")

    async def save(key: str, value: Any, previous: Any) -> None:
        """Compare-and-set one key, then publish it to the running configuration."""
        if not await asyncio.to_thread(update_app_config_keys_sync, {key: value}, expected_values={key: previous}):
            raise HTTPException(status_code=409, detail=CONFLICT)
        server.config.set(key, value)

    def nsfw(allowed: bool) -> AoidotsNsfwModelsOut:
        from src.jobs.team_composition import setting

        route = setting(server.config, SPECIALTY_KEY)
        selected = str(route.get("model") or "") or None if isinstance(route, Mapping) else None
        local = control_models(server.config, selected)
        return AoidotsNsfwModelsOut(can_update=allowed, local_models=local, local_model_id=selected)

    def require_nsfw_profile() -> None:
        if Features.is_enterprise():
            raise HTTPException(status_code=403, detail="This setting is not available in Enterprise")

    @app.get("/api/aoidots/nsfw-models", response_model=AoidotsNsfwModelsOut)
    async def get_nsfw_models(request: Request, _: None = Depends(require_auth)):
        require_nsfw_profile()
        allowed = await can_update(request)
        return await asyncio.to_thread(nsfw, allowed)

    @app.patch("/api/aoidots/nsfw-models", response_model=AoidotsNsfwModelsOut)
    async def patch_nsfw_models(payload: AoidotsNsfwModelsPatch, request: Request, _: None = Depends(require_auth)):
        require_nsfw_profile()
        await require_admin(request)
        async with lock:
            config = await asyncio.to_thread(load_stored_app_config_sync)
            choice = payload.local
            previous = _stored(config, SPECIALTY_KEY)
            current = previous.get("model") if isinstance(previous, Mapping) else None
            known = await asyncio.to_thread(nsfw, True)
            if (current or None) != choice.expected:
                raise HTTPException(status_code=409, detail=CONFLICT)
            if choice.model_id:
                from src.jobs.model_ledger import disabled_message

                target = next((item for item in known.local_models if item.id == choice.model_id), None)
                if not target:
                    raise HTTPException(status_code=400, detail="登録されていないローカルモデルです")
                if target.disabled_by:
                    raise HTTPException(status_code=403, detail=disabled_message(target.disabled_by))
            await save(SPECIALTY_KEY,
                       {"provider": LOCAL_PROVIDER, "model": choice.model_id} if choice.model_id else None, previous)
        return await asyncio.to_thread(nsfw, True)
