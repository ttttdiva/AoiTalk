"""Authenticated Personal Docs roster endpoint."""
from typing import Any
from uuid import UUID

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, Field

from ...services.docs_event_monitor_roster import run_docs_event_monitor_roster
from ...services.event_monitor_roster import EventMonitorRosterError


class RosterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(max_length=24)
    args: dict[str, Any] = Field(default_factory=dict)
    docs_library_id: UUID | None = None
    instance_id: UUID | None = None


class RosterResponse(BaseModel):
    data: dict[str, Any] | list[dict[str, Any]]


def create_event_monitor_roster_router(get_db_manager, get_user_from_request, require_auth_dependency):
    router = Operations(dependencies=[Depends(require_auth_dependency)])

    @router.post("/api/docs/event-monitor-roster", response_model=RosterResponse)
    async def roster(body: RosterRequest, request: Request):
        user = await get_user_from_request(request)
        try:
            actor = UUID(str(user["id"])) if user and user.get("id") else None
        except (ValueError, TypeError):
            actor = None
        if actor is None:
            raise HTTPException(status_code=401, detail={"code": "unauthenticated", "message": "認証が必要です。"})
        session = await get_db_manager().get_session()
        try:
            data = await run_docs_event_monitor_roster(session, actor, body.action, body.args, docs_library_id=body.docs_library_id, instance_id=str(body.instance_id) if body.instance_id else None)
            await session.commit()
            return {"data": data}
        except EventMonitorRosterError as exc:
            await session.rollback()
            raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        finally:
            await session.close()
    return router
