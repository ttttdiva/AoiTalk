"""個人版の同時実行数と学習したスキルの設定。"""
from __future__ import annotations

import asyncio
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.operations import Application, Depends

from ...app_config_store import update_app_config_keys_sync
from ...services import aoidots_skills
from ...services.aoidots_kanban import LIMIT_KEY, MAX_LIMIT, PAUSED_KEY, get_kanban, limit, paused
from ..router_helpers import cookie_auth_dependency


class CardSkillOut(BaseModel):
    """How to do a kind of work, written down after a card stumbled on it."""

    id: str
    name: str
    occasion: str
    steps: str
    enabled: bool
    #: Why it was put aside without the owner.
    off_reason: str | None = None
    #: The cards that got it, and those of them that then went well.
    given: int = 0
    helped: int = 0
    edited: bool = False
    model: str | None = None
    card_id: str | None = None
    last_given_at: str | None = None
    updated_at: str | None = None


class CardSkillsOut(BaseModel):
    can_update: bool
    learning: bool
    skills: list[CardSkillOut]
    #: Names of removed ones. They are not written again.
    removed: list[str] = Field(default_factory=list)


class CardSkillsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    learning: bool


class CardSkillPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    name: str | None = Field(default=None, max_length=200)
    occasion: str | None = Field(default=None, max_length=1000)
    steps: str | None = Field(default=None, max_length=10_000)


class KanbanOut(BaseModel):
    can_update: bool
    paused: bool
    max_concurrent: int
    max_concurrent_limit: int = MAX_LIMIT


class KanbanPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    max_concurrent: int | None = Field(default=None, ge=1, le=MAX_LIMIT)
    paused: bool | None = None

    @model_validator(mode="after")
    def something(self) -> KanbanPatch:
        if self.max_concurrent is None and self.paused is None:
            raise ValueError("max_concurrent か paused を指定してください")
        return self


def register_kanban_routes(app: Application, server) -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def can_update(request: Request) -> bool:
        return getattr(server, "auth_enabled", True) is False or bool(await server._is_admin_user(request))

    async def owner_of(request: Request) -> uuid.UUID:
        user = await server._get_user_info_from_request(request) or {}
        try:
            return uuid.UUID(str(user.get("id") or user.get("user_id") or ""))
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="個人のアカウントでログインしてください") from exc

    @app.get("/api/aoidots/kanban", response_model=KanbanOut)
    async def settings(request: Request, _: None = Depends(require_auth)):
        await owner_of(request)
        return KanbanOut(can_update=await can_update(request), paused=paused(server.config), max_concurrent=limit(server.config))

    @app.patch("/api/aoidots/kanban", response_model=KanbanOut)
    async def patch_kanban(payload: KanbanPatch, request: Request, _: None = Depends(require_auth)):
        if not await can_update(request):
            raise HTTPException(status_code=403, detail="管理者だけが変更できます")
        changed = {key: value for key, value in ((LIMIT_KEY, payload.max_concurrent), (PAUSED_KEY, payload.paused)) if value is not None}
        if not await asyncio.to_thread(update_app_config_keys_sync, changed):
            raise HTTPException(status_code=500, detail="設定を保存できませんでした")
        for key, value in changed.items():
            server.config.set(key, value)
        get_kanban().wake()
        return await settings(request)

    @app.get("/api/aoidots/skills", response_model=CardSkillsOut)
    async def list_card_skills(request: Request, _: None = Depends(require_auth)):
        """What AoiDots learned from cards that stumbled."""
        skills, removed = await aoidots_skills.listed(get_kanban(), await owner_of(request))
        return CardSkillsOut(can_update=await can_update(request), learning=aoidots_skills.learning(server.config),
                             skills=[CardSkillOut(**skill) for skill in skills], removed=removed)

    @app.patch("/api/aoidots/skills", response_model=CardSkillsOut)
    async def patch_card_skills(payload: CardSkillsPatch, request: Request, _: None = Depends(require_auth)):
        """Off: nothing is written down and no card is given anything."""
        if not await can_update(request):
            raise HTTPException(status_code=403, detail="管理者だけが変更できます")
        if not await asyncio.to_thread(update_app_config_keys_sync, {aoidots_skills.LEARN_KEY: payload.learning}):
            raise HTTPException(status_code=500, detail="設定を保存できませんでした")
        server.config.set(aoidots_skills.LEARN_KEY, payload.learning)
        return await list_card_skills(request)

    @app.patch("/api/aoidots/skills/{skill_id}", response_model=CardSkillOut)
    async def patch_card_skill(skill_id: uuid.UUID, payload: CardSkillPatch, request: Request, _: None = Depends(require_auth)):
        try:
            return CardSkillOut(**await aoidots_skills.change(get_kanban(), await owner_of(request), skill_id,
                                                              **payload.model_dump(exclude_unset=True)))
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/aoidots/skills/{skill_id}", response_model=CardSkillsOut)
    async def delete_card_skill(skill_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """Remove one for good. AoiDots does not write it again."""
        try:
            await aoidots_skills.remove(get_kanban(), await owner_of(request), skill_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return await list_card_skills(request)
