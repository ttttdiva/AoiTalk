"""Authenticated, read-only shared resource endpoints."""

import inspect
from datetime import datetime
from typing import Literal
from pydantic import BaseModel
from src.api.operations import Operations, Depends, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from src.services.shared_resources.projection import resource_snapshot, resource_history


class Person(BaseModel):
    kind: Literal["agent", "external", "system"]
    id: str
    name: str
    external_label: str | None


class Named(BaseModel):
    id: str
    title: str


class Amounts(BaseModel):
    slots: float = 0
    vram_mb: float = 0


class Hold(BaseModel):
    subagent: bool = False
    hold_id: str
    can_confirm_finished: bool
    holder: Person
    card: Named | None
    task: Named | None
    acquired_at: datetime
    last_heartbeat_at: datetime
    max_hold_seconds: float | None
    span: Literal["step", "session"]
    uses: Amounts | None
    stale: bool
    stale_reason: str | None


class Waiter(BaseModel):
    subagent: bool = False
    request_id: str
    priority: int
    can_cancel: bool
    position: int
    waiter: Person
    card: Named | None
    task: Named | None
    requested_at: datetime
    reason_code: Literal[
        "held", "vram_short", "slots_full", "offline", "signin_required"
    ]
    reason_text: str
    needs: Amounts | None
    aged_priority: bool


class VramPart(BaseModel):
    kind: Literal["model_resident", "work", "other"]
    label: str
    mb: float
    reusable: bool


class Capacity(BaseModel):
    subagent_slots: int | None = None
    used_subagent_slots: int | None = None
    free_subagent_slots: int | None = None
    slots_total: float
    slots_used: float | None
    vram_total_mb: float | None
    vram_used_mb: float | None
    vram_parts: list[VramPart]


class LastUsed(BaseModel):
    ended_at: datetime
    holder_name: str


ResourceKind = Literal["device", "gpu", "cpu", "ram", "desktop", "browser"]
# edition:personal begin personal-ai
ResourceKind = Literal[
    "device", "gpu", "cpu", "ram", "desktop", "browser",
    "gpt_dots_vm", "muse_vm", "grok_bot_vm", "pickle_vm", "cue_vm", "claude_duet_vm",
]
# edition:personal end personal-ai


class ResourceView(BaseModel):
    id: str
    kind: ResourceKind
    specs: dict[str, str]
    paused: bool
    name: str
    subtitle: str
    mode: Literal["exclusive", "capacity"]
    state: Literal["free", "in_use", "full", "stale", "offline"]
    capacity: Capacity | None
    holders: list[Hold]
    queue: list[Waiter]
    last_used: LastUsed | None


class Summary(BaseModel):
    in_use: int
    free: int
    waiting: int
    stale: int


class ResourceList(BaseModel):
    can_manage: bool
    generated_at: datetime
    summary: Summary
    resources: list[ResourceView]


class HistoryEntry(BaseModel):
    hold_id: str
    holder: Person
    card: Named | None
    task: Named | None
    acquired_at: datetime
    released_at: datetime | None
    held_seconds: float
    end: Literal["released", "auto_released_stale", "force_released", "expired", "in_use", "confirming"]


async def _resolve(value):
    return await value if inspect.isawaitable(value) else value


def create_shared_resources_read_router(
    *, get_db_manager, get_user_from_request, require_auth_dependency
):
    router = Operations(
        prefix="/api/resources",
        tags=["resources"],
        dependencies=[Depends(require_auth_dependency)],
    )

    async def context(request):
        user = await _resolve(get_user_from_request(request))
        if not isinstance(user, dict) or not (user.get("id") or user.get("user_id")):
            raise HTTPException(401, "Authentication required")
        manager = await _resolve(get_db_manager())
        if manager is None:
            raise HTTPException(503, "Database unavailable")
        return user, await _resolve(manager.get_session())

    @router.get("", operation_id="resources_list", response_model=ResourceList)
    async def list_resources(request: Request):
        user, session = await context(request)
        try:
            return await resource_snapshot(
                session,
                str(user.get("id") or user.get("user_id")),
                admin=user.get("role") == "admin",
            )
        finally:
            await session.close()

    @router.get(
        "/{resource_id}/history",
        operation_id="resources_history",
        response_model=list[HistoryEntry],
    )
    async def history(
        resource_id: str, request: Request, hours: int = Query(24, ge=1, le=720)
    ):
        user, session = await context(request)
        try:
            result = await resource_history(
                session,
                resource_id,
                str(user.get("id") or user.get("user_id")),
                hours=hours,
                admin=user.get("role") == "admin",
            )
            if result is None:
                raise HTTPException(404, "Resource not found")
            return result
        finally:
            await session.close()

    return router
