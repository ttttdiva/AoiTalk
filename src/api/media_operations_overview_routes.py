"""Read-only Calendar route for the MediaOps workspace."""

from __future__ import annotations

from typing import Any, Callable

from src.api.operations import Operations, Depends, Query
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, Field

from ..services.media_operations_overview_service import MediaOperationsOverviewService
from .media_operations_routes import (
    _actor,
    _invoke,
    _principal_projection,
    _with_session,
)


class _OverviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class CalendarReference(_OverviewModel):
    type: str
    id: str


class MediaCalendarEvent(_OverviewModel):
    id: str
    source: str
    kind: str
    title: str
    starts_at: str
    ends_at: str | None = None
    status: str
    platform: str | None = None
    persona_label: str | None = None
    character: str | None = None
    target_account: dict[str, Any] | None = None
    content_summary: str | None = None
    media_readiness: dict[str, Any] = Field(default_factory=dict)
    qa_status: str | None = None
    rights_status: str | None = None
    approval_status: str | None = None
    execution_status: str | None = None
    receipt_status: str | None = None
    receipt: dict[str, Any] | None = None
    requires_human_action: bool = False
    reference: CalendarReference


class MediaCalendarResponse(_OverviewModel):
    start: str
    end: str
    items: list[MediaCalendarEvent] = Field(default_factory=list, max_length=100)
    total: int = Field(ge=0)
    has_more: bool = False


def create_media_operations_overview_router(
    get_db_manager: Callable[[], Any],
    get_user_from_request: Callable[..., Any],
    require_auth_dependency: Callable[..., Any],
) -> Operations:
    router = Operations(prefix="/api/operations/media", tags=["operations-media"])
    overview = MediaOperationsOverviewService()

    async def current_actor(request: Request) -> dict[str, Any]:
        user = await _actor(get_user_from_request, request)
        return _principal_projection(user)

    @router.get(
        "/calendar",
        response_model=MediaCalendarResponse,
        operation_id="media_get_calendar",
    )
    async def get_calendar(
        request: Request,
        project_id: str | None = Query(default=None),
        start: str | None = Query(default=None, max_length=64),
        end: str | None = Query(default=None, max_length=64),
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                overview.get_calendar,
                session,
                actor,
                project_id=project_id,
                start=start,
                end=end,
                limit=limit,
                offset=offset,
            ),
        )

    return router


__all__ = [
    "CalendarReference",
    "MediaCalendarEvent",
    "MediaCalendarResponse",
    "create_media_operations_overview_router",
]
