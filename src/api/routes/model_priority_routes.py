"""Authenticated owner-scoped temporary model priority API routes."""
from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, Field

from ..router_helpers import cookie_auth_dependency


class ModelPriorityRuleResponse(BaseModel):
    id: str
    ledger_id: str
    ledger_label: str
    executor: str
    use: str
    use_label: str
    direction: Literal["prefer", "avoid"]
    rank: int | None = None
    effort: str | None = None
    expires_at: str | None = None
    until_reset: bool = False
    deadline_label: str = ""
    reason: str = ""
    created_at: str
    ledger_enabled: bool = True
    selection_note: str = ""


class ModelPriorityLedgerItem(BaseModel):
    id: str
    label: str
    model_id: str
    enabled: bool = True


class ModelPriorityListResponse(BaseModel):
    rules: list[ModelPriorityRuleResponse]
    ledger: list[ModelPriorityLedgerItem] = Field(default_factory=list)


PriorityRank = Annotated[int, Field(strict=True, ge=1, le=10000)]
PriorityId = Annotated[str, Field(min_length=1, max_length=64)]


class ModelPriorityBatchRequest(BaseModel):
    """Omit preview_token for a preview. Confirm the same input with the returned token."""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["set", "edit", "clear"]
    ledger_ids: list[PriorityId] = Field(default_factory=list, max_length=200)
    uses: list[PriorityId] = Field(default_factory=list, max_length=32)
    all_uses: bool = False
    rule_ids: list[PriorityId] = Field(default_factory=list, max_length=2200)
    direction: Literal["prefer", "avoid"] | None = None
    rank: PriorityRank | None = None
    ranks: dict[str, dict[str, PriorityRank]] = Field(default_factory=dict)
    expires_at: str | None = Field(default=None, max_length=64)
    until_reset: bool = False
    reason: str | None = Field(default=None, max_length=500)
    replace_existing: bool = False
    preview_token: str | None = Field(default=None, min_length=64, max_length=64)


class ModelPriorityBatchRow(BaseModel):
    ledger_id: str
    ledger_label: str
    use: str
    use_label: str
    direction: Literal["prefer", "avoid"]
    rank: int | None
    expires_at: str | None
    reason: str
    existing_id: str | None


class ModelPriorityBatchResponse(BaseModel):
    applied: bool
    preview_token: str
    targets: list[ModelPriorityBatchRow]
    excluded: list[ModelPriorityBatchRow]
    conflicts: list[ModelPriorityRuleResponse]
    rules: list[ModelPriorityRuleResponse]


class ModelPriorityCreateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ledger_id: str = Field(min_length=1, max_length=64)
    use: Literal["design", "review", "coding", "research", "worker",
                 "secretary", "librarian", "aux"]
    direction: Literal["prefer", "avoid"] = "prefer"
    rank: int | None = Field(default=None, ge=1, le=10000)
    effort: str | None = Field(default=None, max_length=32)
    replace_rule_id: str | None = None
    order_only: bool = False
    expires_at: str | None = None
    until_reset: bool = False
    reason: str = Field(default="", max_length=500)


class ModelPriorityCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: list[ModelPriorityCreateItem] = Field(min_length=1, max_length=200)


class ModelPriorityDeleteResponse(BaseModel):
    deleted: bool
    removed_count: int


async def _resolve_owner_user_id(server, request: Request) -> str:
    getter = getattr(server, "_get_user_info_from_request", None)
    user_info = await getter(request) if callable(getter) else None
    if isinstance(user_info, dict):
        user_id = str(user_info.get("id") or user_info.get("user_id") or "").strip()
        if user_id:
            return user_id
    if getattr(server, "auth_enabled", True) is False:
        return "default_user"
    raise HTTPException(status_code=401, detail="Authentication required")


def register_model_priority_routes(app: Application, server) -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    @app.get("/api/model-priorities", response_model=ModelPriorityListResponse)
    async def list_model_priorities(
        request: Request,
        _: None = Depends(require_auth),
    ):
        from ...jobs import model_ledger, model_priority, quota_status

        owner_user_id = await _resolve_owner_user_id(server, request)
        manager = getattr(server, "_db_manager", None)
        if manager is None:
            return ModelPriorityListResponse(rules=[])
        statuses = quota_status.cached()
        async with await manager.get_session() as session:
            active = await model_priority.load_active_rules_safe(session, owner_user_id, statuses=statuses)
        config = getattr(server, "config", None)
        ledger = await asyncio.to_thread(model_ledger.ledger, config)
        return ModelPriorityListResponse(
            rules=[ModelPriorityRuleResponse(**model_priority.serialize_rule(
                rule, statuses, config=getattr(server, "config", None))) for rule in active],
            ledger=[ModelPriorityLedgerItem(id=row.id, label=row.label, model_id=row.model_id,
                                            enabled=row.enabled)
                    for row in ledger if model_ledger.route_enabled(
                        config, row.executor, row.route.get("provider"), row.route.get("model"))],
        )

    @app.post("/api/model-priorities/batch", response_model=ModelPriorityBatchResponse)
    async def batch_model_priorities(
        payload: ModelPriorityBatchRequest,
        request: Request,
        _: None = Depends(require_auth),
    ):
        from ...jobs import model_priority_batch

        owner = await _resolve_owner_user_id(server, request)
        manager = getattr(server, "_db_manager", None)
        if manager is None:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            async with await manager.get_session() as session:
                result = await model_priority_batch.process(
                    session, owner, payload, config=getattr(server, "config", None),
                    registry=getattr(server._kanban(), "executors", None),
                )
                response = ModelPriorityBatchResponse(**result)
                if response.applied:
                    await session.commit()
                return response
        except model_priority_batch.StalePreview as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/model-priorities", response_model=ModelPriorityListResponse)
    async def create_model_priorities(
        payload: ModelPriorityCreateRequest,
        request: Request,
        _: None = Depends(require_auth),
    ):
        from ...jobs import model_priority, quota_status

        owner_user_id = await _resolve_owner_user_id(server, request)
        manager = getattr(server, "_db_manager", None)
        if manager is None:
            raise HTTPException(status_code=503, detail="Database unavailable")
        statuses = quota_status.cached()
        try:
            async with await manager.get_session() as session:
                created = await model_priority.set_rules(
                    session,
                    owner_user_id,
                    [item.model_dump(exclude_unset=True) for item in payload.rules],
                    statuses=statuses,
                    config=getattr(server, "config", None),
                )
                await session.commit()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return ModelPriorityListResponse(
            rules=[ModelPriorityRuleResponse(**model_priority.serialize_rule(
                rule, statuses, config=getattr(server, "config", None))) for rule in created]
        )

    @app.delete("/api/model-priorities/{rule_id}", response_model=ModelPriorityDeleteResponse)
    async def delete_model_priority(
        rule_id: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        from ...jobs import model_priority

        owner_user_id = await _resolve_owner_user_id(server, request)
        manager = getattr(server, "_db_manager", None)
        if manager is None:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            async with await manager.get_session() as session:
                removed = await model_priority.clear_rules(session, owner_user_id, rule_id=rule_id)
                await session.commit()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not removed:
            raise HTTPException(status_code=404, detail="優先の指示が見つかりません")
        return ModelPriorityDeleteResponse(deleted=True, removed_count=len(removed))
