"""受注後の開発に関する操作 API。共通の Operations ルーターへ登録する(個人版だけ)。"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import Field
from starlette.requests import Request

from src.api.operations import Depends

from ...api.operations_routes import OpportunityResponse, _invoke, _OperationsModel, _with_session


class DevelopmentRequirementsResolveRequest(_OperationsModel):
    resolved: bool
    note: str | None = Field(default=None, max_length=2000)


class DevelopmentRetryRequest(_OperationsModel):
    expected_work_item_id: UUID
    expected_run_id: UUID
    idempotency_key: str = Field(..., min_length=1, max_length=200)
    note: str | None = Field(default=None, max_length=2000)


def register_operations_routes(router, *, get_db_manager, require_auth_dependency, current_actor,
                               protected, operations) -> None:
    @router.post("/opportunities/{opportunity_id}/development-requirements", response_model=OpportunityResponse)
    @protected
    async def resolve_development_requirements(
        opportunity_id: str,
        payload: DevelopmentRequirementsResolveRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.resolve_development_requirements,
                session,
                actor,
                opportunity_id,
                resolved=payload.resolved,
                note=payload.note,
            ),
        )

    @router.post("/opportunities/{opportunity_id}/development-retry", response_model=OpportunityResponse)
    @protected
    async def retry_development(
        opportunity_id: str, payload: DevelopmentRetryRequest, request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(operations.retry_development, session, actor, opportunity_id,
                                    **payload.model_dump()),
        )
