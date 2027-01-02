"""AoiDots settings that belong to the desk's prompt or to one provider."""
from __future__ import annotations

import asyncio
import copy
from collections.abc import Mapping
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src import special_routes
from src.api.operations import Application, Depends

from ...aoidots import role_prompts
from ...app_config_store import APP_CONFIG_MISSING, load_stored_app_config_sync, update_app_config_keys_sync
from ...features import Features
from ..router_helpers import cookie_auth_dependency

CONFLICT = "設定が変更されています。再取得してください"


class AoidotsRolePrompt(BaseModel):
    role: role_prompts.PromptRole
    text: str
    built_in: str
    customized: bool


class AoidotsRolePromptsOut(BaseModel):
    can_update: bool
    prompts: list[AoidotsRolePrompt]


class AoidotsRolePromptPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: role_prompts.PromptRole
    # Empty text restores the built-in prompt.
    text: str = Field(max_length=role_prompts.MAX_LENGTH)
    expected: str


# edition:personal begin personal-ai
class AoidotsGptDotsConnection(BaseModel):
    can_update: bool
    # Slack IDs are shown to administrators only.
    target: str | None = None
    bot_id: str | None = None
# edition:personal end personal-ai


class AoidotsTrashEntry(BaseModel):
    id: str
    at: str
    paths: list[str]
    #: The work whose worker deleted it. None where the card is gone or none was named.
    title: str | None
    chat_id: str | None
    bytes: int


class AoidotsTrash(BaseModel):
    entries: list[AoidotsTrashEntry]
    places: list[str]


class AoidotsTrashErase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(min_length=1)


def _stored(config: Mapping[str, Any], key: str) -> Any:
    node: Any = config
    for part in key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return APP_CONFIG_MISSING
        node = node[part]
    return node


def register_aoidots_settings_routes(app: Application, server: Any) -> None:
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

    def prompts(allowed: bool) -> AoidotsRolePromptsOut:
        saved = role_prompts.stored(server.config)
        return AoidotsRolePromptsOut(can_update=allowed, prompts=[
            AoidotsRolePrompt(role=role, text=saved.get(role, built_in), built_in=built_in, customized=role in saved)
            for role, built_in in role_prompts.BUILT_IN.items()])

    @app.get("/api/aoidots/role-prompts", response_model=AoidotsRolePromptsOut)
    async def get_role_prompts(request: Request, _: None = Depends(require_auth)):
        return prompts(await can_update(request))

    @app.patch("/api/aoidots/role-prompts", response_model=AoidotsRolePromptsOut)
    async def patch_role_prompts(payload: AoidotsRolePromptPatch, request: Request, _: None = Depends(require_auth)):
        await require_admin(request)
        async with lock:
            config = await asyncio.to_thread(load_stored_app_config_sync)
            if role_prompts.text(config, payload.role) != payload.expected:
                raise HTTPException(status_code=409, detail=CONFLICT)
            previous = _stored(config, role_prompts.SETTING_KEY)
            updated = dict(previous) if isinstance(previous, Mapping) else {}
            updated.pop(payload.role, None)
            if payload.text.strip() and payload.text != role_prompts.BUILT_IN[payload.role]:
                updated[payload.role] = payload.text
            await save(role_prompts.SETTING_KEY, updated, previous)
        return prompts(True)

    # edition:personal begin personal-ai
    @app.get("/api/aoidots/gpt-dots", response_model=AoidotsGptDotsConnection)
    async def get_gpt_dots(request: Request, _: None = Depends(require_auth)):
        from ...jobs.team_composition import setting

        if not await can_update(request):
            return AoidotsGptDotsConnection(can_update=False)
        return AoidotsGptDotsConnection(can_update=True, **{
            name: str(setting(server.config, f"gpt_dots.{name}", "") or "") for name in ("target", "bot_id")})
    # edition:personal end personal-ai

    async def trashed() -> AoidotsTrash:
        from pathlib import Path
        from sqlalchemy import String, cast, or_, select
        from ...memory.models import KanbanCard
        from ...services import trash

        found = await asyncio.to_thread(trash.entries)
        # A checkout is named after the start of its card's id, and a member's own one goes on after that.
        starts = {entry["work"].replace("-", "")[:12] for entry in found}
        starts = {f"{start[:8]}-{start[8:]}" for start in starts if re.fullmatch(r"[0-9a-f]{12}", start)}
        cards: dict[str, Any] = {}
        if starts:
            async with await server._db_manager.get_session() as db:
                cards = {card.id.hex[:12]: card for card in await db.scalars(select(KanbanCard).where(
                    or_(*(cast(KanbanCard.id, String).like(start + "%") for start in starts))))}
        for entry in found:
            entry["card"] = cards.get(entry["work"].replace("-", "")[:12])
        return AoidotsTrash(places=sorted({str(Path(entry["place"]).parent) for entry in found}), entries=[AoidotsTrashEntry(
            id=entry["id"], at=entry["at"], paths=[item["from"] for item in entry["items"]], bytes=entry["size"],
            title=getattr(entry["card"], "title", None),
            chat_id=str(entry["card"].chat_id) if getattr(entry["card"], "chat_id", None) else None) for entry in found])

    @app.get("/api/aoidots/trash", response_model=AoidotsTrash)
    async def get_trash(request: Request, _: None = Depends(require_auth)):
        await require_admin(request)
        return await trashed()

    @app.post("/api/aoidots/trash/{ident}/restore", response_model=AoidotsTrash)
    async def restore_trash(ident: str, request: Request, _: None = Depends(require_auth)):
        from ...services import trash

        await require_admin(request)
        try:
            await asyncio.to_thread(trash.restore, ident)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await trashed()

    @app.post("/api/aoidots/trash/erase", response_model=AoidotsTrash)
    async def erase_trash(payload: AoidotsTrashErase, request: Request, _: None = Depends(require_auth)):
        from ...services import trash

        await require_admin(request)
        try:
            await asyncio.to_thread(trash.erase, payload.ids)
        except OSError as exc:
            raise HTTPException(status_code=409, detail=f"使用中などの理由で、消せない物が残りました。{exc}") from exc
        return await trashed()

    special_routes.current().register_api(app, server)
