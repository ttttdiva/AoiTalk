"""Authenticated project schedule endpoints on the native operation registry."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator
from starlette.requests import Request

from ....services.task_management.schedule import ProjectSchedule
from ...operations import Depends, Operations
from ._shared import TaskRouterContext
from .project_scope import _expected, _id, project_scope


class _PhasePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    start_on: date | None = None
    end_on: date | None = None
    sort_order: FiniteFloat | None = None

    @field_validator("sort_order", mode="before")
    @classmethod
    def numeric_order(cls, raw):
        if isinstance(raw, bool):
            raise ValueError("表示順は数値で指定してください。")
        return raw

    @field_validator("start_on", "end_on", mode="before")
    @classmethod
    def wall_day(cls, raw):
        if not isinstance(raw, str) or len(raw) != 10 or raw[4] != "-" or raw[7] != "-":
            raise ValueError("YYYY-MM-DD 形式で指定してください。")
        return date.fromisoformat(raw)


class _PhaseCreate(_PhasePatch):
    name: str
    start_on: date
    end_on: date


class _Placement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phase_id: UUID | None = None
    x_ratio: FiniteFloat = Field(ge=0, le=1)
    y: FiniteFloat = Field(ge=-100000, le=100000)

    @field_validator("x_ratio", "y", mode="before")
    @classmethod
    def numeric_coordinate(cls, raw):
        if isinstance(raw, bool):
            raise ValueError("座標は数値で指定してください。")
        return raw


def register_schedule_routes(router: Operations, ctx: TaskRouterContext) -> None:
    auth = Depends(ctx.require_auth_dependency)
    base = "/projects/{project_id}/schedule"

    scoped = project_scope(ctx, ProjectSchedule)

    @router.get(base)
    async def get_schedule(request: Request, project_id: str, _auth=auth):
        async with scoped(request, project_id, write=False) as schedule:
            return await schedule.read()

    @router.post(base)
    async def create_phase(request: Request, project_id: str, payload: _PhaseCreate, _auth=auth):
        async with scoped(request, project_id) as schedule:
            return await schedule.save_phase(payload.model_dump(exclude_unset=True))

    @router.patch(base + "/phases/{phase_id}")
    async def update_phase(
        request: Request, project_id: str, phase_id: str, payload: _PhasePatch, _auth=auth
    ):
        async with scoped(request, project_id) as schedule:
            return await schedule.save_phase(
                payload.model_dump(exclude_unset=True), _id(phase_id, "phase_id"), _expected(request)
            )

    @router.delete(base + "/phases/{phase_id}")
    async def delete_phase(request: Request, project_id: str, phase_id: str, _auth=auth):
        async with scoped(request, project_id) as schedule:
            return await schedule.delete_phase(_id(phase_id, "phase_id"), _expected(request))

    @router.put(base + "/placements/{task_id}")
    async def save_placement(
        request: Request, project_id: str, task_id: str, payload: _Placement, _auth=auth
    ):
        async with scoped(request, project_id) as schedule:
            return await schedule.place(
                _id(task_id, "task_id"), payload.model_dump(), _expected(request, allow_new=True)
            )

    @router.delete(base + "/placements/{task_id}")
    async def delete_placement(request: Request, project_id: str, task_id: str, _auth=auth):
        async with scoped(request, project_id) as schedule:
            return await schedule.place(_id(task_id, "task_id"), None, _expected(request))
