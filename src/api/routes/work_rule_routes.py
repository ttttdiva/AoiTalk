"""REST API routes for conversational work rules ("仕事のルール")."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Literal

from src.api.operations import Application, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict

from src.api.router_helpers import cookie_auth_dependency
from src.services.work_rule_service import (
    WorkRuleNotFoundError,
    WorkRulePermissionError,
    WorkRuleStateError,
    WorkRuleValidationError,
    confirm_proposal,
    create_proposal,
    get_proposal,
    list_active_work_rules,
    reject_proposal,
    undo_proposal,
)


class WorkRuleOut(BaseModel):
    kind: str = "work_rule"
    rule_id: str
    rule_text: str
    scope_kind: Literal["global", "project", "file_type", "work_type"]
    scope_label: str
    project_id: str | None = None
    project_name: str | None = None
    file_type: str | None = None
    work_type: str | None = None
    storage_path: str | None = None
    naming_pattern: str | None = None
    dedupe_topic: str | None = None
    version: int = 1
    status: str = "active"
    updated_at: str | None = None


class WorkRuleProposalPayload(BaseModel):
    proposal_id: str
    operation: Literal["add", "update", "delete"]
    status: Literal["pending", "confirmed", "rejected", "reverted"]
    rule_text: str
    previous_rule_text: str | None = None
    target_rule_id: str | None = None
    scope_kind: Literal["global", "project", "file_type", "work_type"]
    scope_label: str
    project_id: str | None = None
    project_name: str | None = None
    file_type: str | None = None
    work_type: str | None = None
    storage_path: str | None = None
    ambiguity_note: str | None = None
    conflict_summary: str | None = None
    confirmation_text: str | None = None
    can_undo: bool = False
    applied_rule_id: str | None = None
    updated_at: str | None = None


class WorkRuleListOut(BaseModel):
    rules: list[WorkRuleOut]
    total: int


class WorkRuleProposalCreateIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rule_text: str | None = None
    operation: Literal["add", "update", "delete"] = "add"
    target_rule_id: str | None = None
    scope_kind: Literal["global", "project", "file_type", "work_type"] | None = None
    project_id: str | None = None
    project_name: str | None = None
    file_type: str | None = None
    work_type: str | None = None
    storage_path: str | None = None
    naming_pattern: str | None = None
    dedupe_topic: str | None = None
    ambiguity_note: str | None = None
    session_id: str | None = None


class WorkRuleProposalOut(BaseModel):
    proposal: WorkRuleProposalPayload


class WorkRuleProposalConfirmIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rule_text: str | None = None
    scope_kind: Literal["global", "project", "file_type", "work_type"] | None = None
    project_id: str | None = None
    file_type: str | None = None
    work_type: str | None = None
    storage_path: str | None = None


class WorkRuleProposalConfirmOut(BaseModel):
    proposal: WorkRuleProposalPayload
    rule: WorkRuleOut | None = None
    confirmation_text: str


class WorkRuleProposalActionOut(BaseModel):
    proposal: WorkRuleProposalPayload
    message: str


async def _resolve_owner_user_id(server: Any, request: Request) -> str:
    getter = getattr(server, "_get_user_info_from_request", None)
    user_info = await getter(request) if callable(getter) else None
    if isinstance(user_info, dict):
        user_id = str(user_info.get("id") or user_info.get("user_id") or "").strip()
        if user_id:
            return user_id
    if getattr(server, "auth_enabled", True) is False:
        return "default_user"
    raise HTTPException(status_code=401, detail="Authentication required")


@asynccontextmanager
async def _open_session(server: Any):
    session_factory = getattr(server, "_work_rule_session_factory", None)
    if callable(session_factory):
        async with session_factory() as session:
            yield session
        return
    db_manager = getattr(server, "db_manager", None)
    if db_manager is None:
        from src.memory.database import get_database_manager

        db_manager = get_database_manager()
    if not getattr(db_manager, "is_initialized", False):
        raise HTTPException(status_code=503, detail="Database is not initialized")
    async with await db_manager.get_session() as session:
        yield session


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, WorkRuleValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, WorkRulePermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, WorkRuleNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, WorkRuleStateError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise exc


def register_work_rule_routes(app: Application, server: Any) -> None:
    enforce = getattr(server, "_enforce_cookie_auth", None)
    if callable(enforce):
        require_auth = cookie_auth_dependency(enforce)
    else:
        async def require_auth() -> None:
            return None

    @app.get("/api/work-rules", response_model=WorkRuleListOut)
    async def api_list_work_rules(
        request: Request,
        scope_kind: str | None = None,
        project_id: str | None = None,
        file_type: str | None = None,
        work_type: str | None = None,
        _: None = Depends(require_auth),
    ):
        user_id = await _resolve_owner_user_id(server, request)
        async with _open_session(server) as session:
            rules = await list_active_work_rules(
                session,
                user_id,
                scope_kind=scope_kind,
                project_id=project_id,
                file_type=file_type,
                work_type=work_type,
            )
        return WorkRuleListOut(
            rules=[WorkRuleOut.model_validate(item) for item in rules],
            total=len(rules),
        )

    @app.post("/api/work-rules/proposals", response_model=WorkRuleProposalOut)
    async def api_create_work_rule_proposal(
        body: WorkRuleProposalCreateIn,
        request: Request,
        _: None = Depends(require_auth),
    ):
        user_id = await _resolve_owner_user_id(server, request)
        try:
            async with _open_session(server) as session:
                proposal = await create_proposal(
                    session,
                    user_id,
                    rule_text=body.rule_text,
                    operation=body.operation,
                    target_rule_id=body.target_rule_id,
                    scope_kind=body.scope_kind,
                    project_id=body.project_id,
                    project_name=body.project_name,
                    file_type=body.file_type,
                    work_type=body.work_type,
                    storage_path=body.storage_path,
                    naming_pattern=body.naming_pattern,
                    dedupe_topic=body.dedupe_topic,
                    ambiguity_note=body.ambiguity_note,
                    session_id=body.session_id,
                )
                await session.commit()
        except Exception as exc:
            _raise_http(exc)
        return WorkRuleProposalOut(proposal=WorkRuleProposalPayload.model_validate(proposal))

    @app.get("/api/work-rules/proposals/{proposal_id}", response_model=WorkRuleProposalOut)
    async def api_get_work_rule_proposal(
        proposal_id: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        user_id = await _resolve_owner_user_id(server, request)
        try:
            async with _open_session(server) as session:
                proposal = await get_proposal(session, user_id, proposal_id)
        except Exception as exc:
            _raise_http(exc)
        return WorkRuleProposalOut(proposal=WorkRuleProposalPayload.model_validate(proposal))

    @app.post("/api/work-rules/proposals/{proposal_id}/confirm", response_model=WorkRuleProposalConfirmOut)
    async def api_confirm_work_rule_proposal(
        proposal_id: str,
        request: Request,
        body: WorkRuleProposalConfirmIn | None = None,
        _: None = Depends(require_auth),
    ):
        user_id = await _resolve_owner_user_id(server, request)
        payload = body or WorkRuleProposalConfirmIn()
        try:
            async with _open_session(server) as session:
                result = await confirm_proposal(
                    session,
                    user_id,
                    proposal_id,
                    rule_text=payload.rule_text,
                    scope_kind=payload.scope_kind,
                    project_id=payload.project_id,
                    file_type=payload.file_type,
                    work_type=payload.work_type,
                    storage_path=payload.storage_path,
                )
                await session.commit()
        except Exception as exc:
            _raise_http(exc)
        return WorkRuleProposalConfirmOut(
            proposal=WorkRuleProposalPayload.model_validate(result["proposal"]),
            rule=WorkRuleOut.model_validate(result["rule"]) if result.get("rule") is not None else None,
            confirmation_text=str(result["confirmation_text"]),
        )

    @app.post("/api/work-rules/proposals/{proposal_id}/reject", response_model=WorkRuleProposalActionOut)
    async def api_reject_work_rule_proposal(
        proposal_id: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        user_id = await _resolve_owner_user_id(server, request)
        try:
            async with _open_session(server) as session:
                result = await reject_proposal(session, user_id, proposal_id)
                await session.commit()
        except Exception as exc:
            _raise_http(exc)
        return WorkRuleProposalActionOut(
            proposal=WorkRuleProposalPayload.model_validate(result["proposal"]),
            message=str(result["message"]),
        )

    @app.post("/api/work-rules/proposals/{proposal_id}/undo", response_model=WorkRuleProposalActionOut)
    async def api_undo_work_rule_proposal(
        proposal_id: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        user_id = await _resolve_owner_user_id(server, request)
        try:
            async with _open_session(server) as session:
                result = await undo_proposal(session, user_id, proposal_id)
                await session.commit()
        except Exception as exc:
            _raise_http(exc)
        return WorkRuleProposalActionOut(
            proposal=WorkRuleProposalPayload.model_validate(result["proposal"]),
            message=str(result["message"]),
        )
