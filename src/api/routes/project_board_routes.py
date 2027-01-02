"""Authenticated read of the project board."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.operations import Depends, Operations

from ...services.project_board import build_board, load_board


class BoardSpace(BaseModel):
    id: str
    name: str
    color: str | None = None
    project_count: int
    conflict_count: int


class BoardPurpose(BaseModel):
    text: str
    source: Literal["manual", "description", "none"]


class BoardProgress(BaseModel):
    done: int
    total: int
    waiting: int
    due_7d: int


class BoardTask(BaseModel):
    task_id: str
    title: str
    status: str
    start_at: str | None = None
    end_at: str | None = None
    all_day: bool
    idle_days: int
    card: Literal["running", "unintegrated"] | None = None


class BoardDay(BaseModel):
    date: str
    task_ids: list[str]
    timed: bool


class BoardProjectView(BaseModel):
    id: str
    space_id: str | None = None
    purpose: BoardPurpose
    focus_source: Literal["auto", "manual"]
    updated_at: str | None = None
    progress: BoardProgress
    next: list[BoardTask]
    schedule: list[BoardDay]


class BoardMember(BaseModel):
    project_id: str
    task_id: str | None = None
    card_id: str | None = None
    title: str
    note: str


class BoardConflict(BaseModel):
    key: str
    fingerprint: str
    kind: Literal["work_time", "due_day", "waiting", "linked", "file", "repository", "material", "dependency"]
    level: Literal["act", "warn"]
    cross_space: bool
    date: str | None = None
    summary: str
    members: list[BoardMember]
    files: list[str]
    files_pending: bool
    dismissed: bool


class ProjectBoardResponse(BaseModel):
    generated_at: str
    spaces: list[BoardSpace]
    projects: list[BoardProjectView]
    conflicts: list[BoardConflict]


def _space(value: str | None) -> UUID | None | str:
    if value is None:
        return ""
    if value == "none":
        return None
    try:
        return UUID(value)
    except ValueError as exc:
        raise HTTPException(400, "スペースの指定が不正です。") from exc


def create_project_board_router(get_db_manager, get_user_from_request, require_auth_dependency) -> Operations:
    router = Operations(prefix="/api", tags=["project-board"])

    @router.get("/project-board", response_model=ProjectBoardResponse)
    async def get_project_board(
        request: Request,
        space_id: str | None = None,
        include_reference: bool = False,
        _: None = Depends(require_auth_dependency),
    ) -> dict:
        actor = await get_user_from_request(request)
        if not actor or not actor.get("id"):
            raise HTTPException(401, "Not authenticated")
        space = _space(space_id)
        manager = get_db_manager()
        if manager is None:
            raise HTTPException(503, "Database is unavailable")
        session = await manager.get_session()
        try:
            snapshot = await load_board(
                session, viewer=UUID(str(actor["id"])), space_id=space, include_reference=include_reference)
        finally:
            await session.close()
        if snapshot is None:
            raise HTTPException(404, "スペースを表示できません。")
        return await build_board(snapshot)

    return router


__all__ = ["ProjectBoardResponse", "create_project_board_router"]
