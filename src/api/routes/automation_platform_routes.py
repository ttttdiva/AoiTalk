"""Owner-scoped management for the shared automation dispatcher."""

from collections.abc import Awaitable
from typing import TypeVar
from uuid import UUID

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from src.api.operations import RequestValidationError
from src.api.operations import Operation
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import DBAPIError

from src.services.automation_platform.schemas import AutomationInput, AutomationRunView, AutomationView
from src.services.automation_platform.service import AutomationService, AutomationServiceError

from ..agent_identity_routes import _is_human_user, _resolve_user, _user_field
from ..router_helpers import cookie_auth_dependency


class AutomationListResponse(BaseModel):
    automations: list[AutomationView]


class AutomationHistoryResponse(BaseModel):
    runs: list[AutomationRunView]


class AutomationStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class AutomationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class _AutomationRoute(Operation):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def sanitized(request: Request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                raise HTTPException(422, "automation_request_invalid") from exc

        return sanitized


_T = TypeVar("_T")


async def _invoke(operation: Awaitable[_T]) -> _T:
    try:
        return await operation
    except AutomationServiceError as exc:
        raise HTTPException(exc.status_code, exc.code) from exc
    except DBAPIError as exc:
        raise HTTPException(503, "automation_storage_unavailable") from exc


def register_automation_platform_routes(app, server) -> None:
    from src.services.automation_platform.system import SystemAutomations

    system = SystemAutomations(server)
    router = Operations(
        prefix="/api/automations",
        tags=["automations"],
        route_class=_AutomationRoute,
        dependencies=[Depends(cookie_auth_dependency(server._enforce_cookie_auth))],
    )

    async def context(request: Request):
        user = await _resolve_user(server._get_user_info_from_request, request)
        if not _is_human_user(user):
            raise HTTPException(403, "automation_human_required")
        try:
            owner = str(UUID(str(_user_field(user, "id") or _user_field(user, "user_id"))))
        except ValueError as exc:
            raise HTTPException(401, "automation_identity_required") from exc
        manager = getattr(server, "_db_manager", None)
        if manager is None:
            raise HTTPException(503, "automation_storage_unavailable")
        return owner, _user_field(user, "role") == "admin", AutomationService(manager)

    @router.get("", response_model=AutomationListResponse, operation_id="list_automations")
    async def list_automations(ctx=Depends(context)):
        owner, is_admin, service = ctx
        definitions = await _invoke(service.list(owner))
        if is_admin:
            existing_ids = {str(row["id"] if isinstance(row, dict) else row.id) for row in definitions}
            definitions = [*definitions, *[row for row in await _invoke(system.list(owner))
                                          if str(row.id) not in existing_ids]]
        return AutomationListResponse(automations=definitions)

    async def read_with_system(operation, system_method, owner, is_admin, automation_id):
        try:
            return await _invoke(operation)
        except HTTPException as exc:
            if exc.status_code != 404 or not is_admin:
                raise
            response = await _invoke(system_method(owner, automation_id))
            if response is None:
                raise
            return response

    @router.post("", response_model=AutomationView, status_code=201, operation_id="create_automation")
    async def create_automation(body: AutomationInput, request_id: UUID | None = None, ctx=Depends(context)):
        owner, _, service = ctx
        return await _invoke(service.create(owner, body, request_id=request_id))

    @router.get("/{automation_id}", response_model=AutomationView, operation_id="get_automation")
    async def get_automation(automation_id: UUID, ctx=Depends(context)):
        owner, is_admin, service = ctx
        return await read_with_system(service.get(owner, automation_id), system.get, owner, is_admin, automation_id)

    @router.put("/{automation_id}", response_model=AutomationView, operation_id="replace_automation")
    async def replace_automation(automation_id: UUID, body: AutomationInput, ctx=Depends(context)):
        owner, _, service = ctx
        return await _invoke(service.replace(owner, automation_id, body))

    @router.patch("/{automation_id}/state", response_model=AutomationView, operation_id="set_automation_state")
    async def set_automation_state(automation_id: UUID, body: AutomationStateRequest, ctx=Depends(context)):
        owner, _, service = ctx
        return await _invoke(service.set_enabled(owner, automation_id, body.enabled))

    @router.delete("/{automation_id}", status_code=204, operation_id="delete_automation")
    async def delete_automation(automation_id: UUID, ctx=Depends(context)):
        owner, _, service = ctx
        await _invoke(service.delete(owner, automation_id))
        return Response(status_code=204)

    @router.post("/{automation_id}/run", response_model=AutomationRunView, status_code=202, operation_id="run_automation_now")
    async def run_automation_now(automation_id: UUID, body: AutomationRunRequest, ctx=Depends(context)):
        owner, _, service = ctx
        return await _invoke(service.run_now(owner, automation_id, request_id=body.request_id))

    @router.get("/{automation_id}/history", response_model=AutomationHistoryResponse, operation_id="list_automation_runs")
    async def list_automation_runs(automation_id: UUID, ctx=Depends(context)):
        owner, is_admin, service = ctx
        runs = await read_with_system(service.history(owner, automation_id), system.history, owner, is_admin, automation_id)
        return AutomationHistoryResponse(runs=runs)

    app.include_router(router)
