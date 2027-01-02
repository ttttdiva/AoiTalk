"""Authenticated HTTP boundary for the trusted Engagement Operations kernel.

The operations service owns authorization, optimistic version checks, hashes and
state transitions.  This module intentionally contains only request parsing,
session/actor plumbing and HTTP error translation; in particular it never
performs a provider call or makes a human decision on behalf of a caller.
"""

from __future__ import annotations

import base64
import binascii
import inspect
import json
import re
from collections.abc import Mapping
from typing import Any, Callable, Literal

from src.api.operations import Operations, Depends, Query
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import IntegrityError

from .. import feature_modules
from ..services import operations_service as service


# ---------------------------------------------------------------------------
# Pydantic wire models
# ---------------------------------------------------------------------------


class _OperationsModel(BaseModel):
    """Strict command model; undeclared input must never widen authority."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class _OperationsResponseModel(BaseModel):
    """Permissive safe projection model for additive response metadata."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class ConnectionCreateRequest(_OperationsModel):
    provider_key: str = Field(..., min_length=1, max_length=120)
    display_name: str = Field(..., min_length=1, max_length=255)
    remote_account_ref: str | None = Field(default=None, max_length=255)
    project_id: str | None = None


class ConnectionUpdateRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    provider_key: str | None = Field(default=None, min_length=1, max_length=120)
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    remote_account_ref: str | None = Field(default=None, max_length=255)


class OpportunityCreateRequest(_OperationsModel):
    # ``title`` is optional at the UI edge; the route derives a stable title
    # from the source URL when omitted before calling the service.
    title: str | None = Field(default=None, max_length=500)
    source_url: str | None = Field(default=None, max_length=4000)
    source_text: str | None = Field(default=None, max_length=1_000_000)
    connection_id: str | None = None
    project_id: str | None = None
    status: str = Field(default="open", min_length=1, max_length=32)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationCreateRequest(_OperationsModel):
    estimated_effort_hours: float | None = None
    estimated_cost: float | None = None
    estimated_revenue: float | None = None
    fit: str | None = Field(default=None, max_length=32)
    risks: list[Any] = Field(default_factory=list, max_length=100)
    missing_requirements: list[Any] = Field(default_factory=list, max_length=100)
    summary: str | None = Field(default=None, max_length=32_000)
    evidence_refs: list[Any] = Field(default_factory=list, max_length=100)


class DraftCreateRequest(_OperationsModel):
    message: str = Field(..., min_length=1, max_length=64_000)
    offered_price: float | None = None
    currency: str | None = Field(default=None, max_length=16)
    delivery_estimate: str | None = Field(default=None, max_length=255)
    artifact_version_ids: list[str] = Field(default_factory=list, max_length=100)


class ArtifactCreateRequest(_OperationsModel):
    project_id: str | None = None
    opportunity_id: str | None = None
    filename: str | None = Field(default=None, max_length=512)
    # ``label`` is the multipart/UI alias for filename.
    label: str | None = Field(default=None, max_length=512)
    mime_type: str = Field(default="application/octet-stream", max_length=255)
    content_base64: str | None = Field(default=None, max_length=35_000_000)
    # Text content is accepted for JSON callers; binary callers should use
    # content_base64 or multipart ``file``.
    content: str | None = Field(default=None, max_length=25 * 1024 * 1024)
    provenance: dict[str, Any] = Field(default_factory=dict)


_ARTIFACT_REQUEST_BODY_OPENAPI = {
    "required": True,
    "content": {
        "application/json": {"schema": ArtifactCreateRequest.model_json_schema()},
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["file"],
                "properties": {
                    "project_id": {"type": ["string", "null"]},
                    "opportunity_id": {"type": ["string", "null"]},
                    "filename": {"type": ["string", "null"], "maxLength": 512},
                    "label": {"type": ["string", "null"], "maxLength": 512},
                    "mime_type": {"type": ["string", "null"], "maxLength": 255},
                    "provenance": {"type": ["string", "null"]},
                    "file": {"type": "string", "format": "binary"},
                },
            }
        },
    },
}


class ActionCreateRequest(_OperationsModel):
    connection_id: str
    application_draft_id: str
    idempotency_key: str | None = Field(default=None, max_length=255)
    origin_agent_id: str | None = None
    origin_agent_run_id: str | None = None
    origin_work_item_id: str | None = None


class ActionReviseRequest(_OperationsModel):
    application_draft_id: str
    expected_version: int = Field(..., ge=1)


class ActionDecisionRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    action_version: int | None = Field(default=None, ge=1)
    payload_hash: str | None = Field(default=None, max_length=64)
    artifact_hashes: list[str] | None = None
    reason: str | None = Field(default=None, max_length=4000)


class AttemptCreateRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    provider_attempt_ref: str | None = Field(default=None, max_length=255)
    executor_type: Literal["manual", "provider"] = "manual"
    execution_mode: Literal["manual", "provider"] | None = None
    execution_key: str | None = Field(default=None, max_length=255)


class AttemptCompleteRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    status: str | None = None
    # Friendly UI alias accepted in addition to the canonical service field.
    outcome: str | None = None
    evidence_artifact_ids: list[str] = Field(default_factory=list)
    provider_receipt_ref: str | None = Field(default=None, max_length=255)
    remote_resource_id: str | None = Field(default=None, max_length=255)
    remote_url: str | None = Field(default=None, max_length=4000)
    remote_status: str | None = Field(default=None, max_length=64)
    provider_observed_at: str | None = None
    evidence_note: str | None = Field(default=None, max_length=8000)
    confirmation_level: str | None = Field(default=None, max_length=32)
    error_message: str | None = Field(default=None, max_length=4000)
    result_summary: str | None = Field(default=None, max_length=4000)


class ReconcileRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    outcome: str | None = None
    # ``resolution`` is the UI alias for outcome.
    resolution: str | None = None
    evidence_artifact_ids: list[str] = Field(default_factory=list)
    provider_receipt_ref: str | None = Field(default=None, max_length=255)
    remote_resource_id: str | None = Field(default=None, max_length=255)
    remote_url: str | None = Field(default=None, max_length=4000)
    remote_status: str | None = Field(default=None, max_length=64)
    provider_observed_at: str | None = None
    evidence_note: str | None = Field(default=None, max_length=8000)
    confirmation_level: str | None = Field(default=None, max_length=32)
    result_summary: str | None = Field(default=None, max_length=8000)
    reason: str | None = Field(default=None, max_length=4000)


# Responses remain permissive so safe projections can grow without breaking
# clients.  The service's ``to_safe_dict`` methods are the source of truth for
# redaction (credentials, raw source text and absolute storage paths).
class ConnectionResponse(_OperationsResponseModel):
    id: str
    provider_key: str
    display_name: str
    remote_account_ref: str | None = None
    auth_status: str | None = None
    project_id: str | None = None
    version: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ConnectionDeleteResponse(_OperationsResponseModel):
    id: str
    deleted: bool


class ArtifactResponse(_OperationsResponseModel):
    id: str
    owner_user_id: str | None = None
    project_id: str | None = None
    filename: str | None = None
    sha256: str
    size_bytes: int
    mime_type: str
    provenance: dict[str, Any] = Field(default_factory=dict)
    created_by: str | None = None
    created_at: str | None = None




class OpportunityResponse(_OperationsResponseModel):
    id: str
    owner_user_id: str | None = None
    project_id: str | None = None
    connection_id: str | None = None
    title: str | None = None
    source_url: str | None = None
    source_text: str | None = None
    source_snapshot_hash: str | None = None
    source_snapshot: dict[str, Any] | None = None
    source_untrusted: bool | None = None
    status: str | None = None
    ai_review_status: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class WorkItemResponse(_OperationsModel):
    """案件1件の段階、報酬、締切、判定の理由。"""

    id: str
    title: str | None = None
    group: Literal["confirm", "active", "reply", "new", "passed", "archived"]
    state: str
    reason: str | None = None
    action_id: str | None = None
    action_at: str | None = None
    card_id: str | None = None
    offered_price: float | None = None
    currency: str | None = None
    reward_text: str | None = None
    reward_yen: float | None = None
    reward_kind: str | None = None
    reward_unit: str | None = None
    delivery_text: str | None = None
    deadline_at: str | None = None
    deadline_passed: bool = False
    created_at: str | None = None
    updated_at: str | None = None


class WorkListResponse(_OperationsModel):
    items: list[WorkItemResponse]
    more: bool = False
    passed_count: int = 0
    archived_count: int = 0


class OpportunityDetailResponse(OpportunityResponse):
    """Authorized detail projection, including immutable analysis versions."""

    work: WorkItemResponse | None = None
    evaluations: list[dict[str, Any]] = Field(default_factory=list)
    drafts: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)


class EvaluationResponse(_OperationsResponseModel):
    id: str
    opportunity_id: str | None = None
    owner_user_id: str | None = None
    project_id: str | None = None
    version: int | None = None
    estimated_effort_hours: float | None = None
    estimated_cost: float | None = None
    estimated_revenue: float | None = None
    fit: str | None = None
    risks: list[Any] = Field(default_factory=list)
    missing_requirements: list[Any] = Field(default_factory=list)
    summary: str | None = None
    evidence_refs: list[Any] = Field(default_factory=list)
    created_by: str | None = None
    created_at: str | None = None


class DraftResponse(_OperationsResponseModel):
    id: str
    opportunity_id: str | None = None
    owner_user_id: str | None = None
    project_id: str | None = None
    version: int | None = None
    message: str | None = None
    offered_price: float | None = None
    currency: str | None = None
    delivery_estimate: str | None = None
    artifact_version_ids: list[str] = Field(default_factory=list)
    draft_hash: str | None = None
    created_by: str | None = None
    created_at: str | None = None


class AttemptResponse(_OperationsResponseModel):
    id: str
    action_id: str | None = None
    status: str | None = None
    action_version: int | None = None
    executor_type: str | None = None
    execution_mode: str | None = None
    provider_key: str | None = None
    provider_adapter_key: str | None = None
    provider_adapter_version: str | None = None
    capability_snapshot_id: str | None = None
    capability_snapshot_hash: str | None = None
    execution_key: str | None = None
    provider_attempt_ref: str | None = None
    provider_recovery_available: bool = False
    provider_lease_expires_at: str | None = None
    evidence_artifact_ids: list[str] = Field(default_factory=list)
    result_summary: str | None = None
    error_message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    ended_at: str | None = None
    created_by: str | None = None


class ActionResponse(_OperationsResponseModel):
    id: str
    title: str | None = None
    deadline_at: str | None = None
    deadline_passed: bool = False
    owner_user_id: str | None = None
    project_id: str | None = None
    opportunity_id: str | None = None
    source_url: str | None = None
    source_snapshot_hash: str | None = None
    connection_id: str | None = None
    application_draft_id: str | None = None
    content_item_id: str | None = None
    content_variant_id: str | None = None
    content_variant_revision_id: str | None = None
    persona_revision_id: str | None = None
    platform_account_id: str | None = None
    platform_account_revision_id: str | None = None
    platform: str | None = None
    execution_mode: str | None = None
    capability_snapshot_id: str | None = None
    capability_snapshot_hash: str | None = None
    adapter_key: str | None = None
    adapter_version: str | None = None
    execution_key: str | None = None
    action_type: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    payload_hash: str | None = None
    artifact_hashes: list[str] = Field(default_factory=list)
    action_version: int | None = None
    version: int | None = None
    status: str | None = None
    approvals: list[dict[str, Any]] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    receipt: dict[str, Any] | None = None
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    history: dict[str, Any] = Field(default_factory=dict)
    created_by: str | None = None
    origin_agent_id: str | None = None
    origin_agent_run_id: str | None = None
    origin_work_item_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ActionListItemResponse(_OperationsResponseModel):
    """Bounded collection projection; exact payload is detail-only."""

    id: str
    title: str | None = None
    deadline_at: str | None = None
    deadline_passed: bool = False
    owner_user_id: str | None = None
    project_id: str | None = None
    opportunity_id: str | None = None
    connection_id: str | None = None
    application_draft_id: str | None = None
    content_item_id: str | None = None
    content_variant_id: str | None = None
    content_variant_revision_id: str | None = None
    persona_revision_id: str | None = None
    platform_account_id: str | None = None
    platform_account_revision_id: str | None = None
    platform: str | None = None
    execution_mode: str | None = None
    capability_snapshot_id: str | None = None
    capability_snapshot_hash: str | None = None
    adapter_key: str | None = None
    adapter_version: str | None = None
    execution_key: str | None = None
    action_type: str | None = None
    payload_hash: str | None = None
    artifact_hashes: list[str] = Field(default_factory=list)
    action_version: int | None = None
    version: int | None = None
    status: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    origin_agent_id: str | None = None
    origin_agent_run_id: str | None = None
    origin_work_item_id: str | None = None


# List response models are intentionally direct arrays on the wire.  The
# frontend normalizer also accepts wrapped forms for compatibility with older
# deployments.
ConnectionListResponse = list[ConnectionResponse]
OpportunityListResponse = list[OpportunityResponse]
ActionListResponse = list[ActionListItemResponse]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ARTIFACT_MAX_BYTES = 25 * 1024 * 1024
_ARTIFACT_JSON_MAX_BYTES = 36 * 1024 * 1024


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _raise_http_error(exc: Exception) -> None:
    """Translate known service boundary errors without leaking internals."""

    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, service.OperationsError):
        raise HTTPException(
            status_code=int(getattr(exc, "status_code", 400) or 400),
            detail=str(exc),
        ) from exc
    if isinstance(exc, IntegrityError):
        raise HTTPException(status_code=409, detail="operation conflicts with an existing record") from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc) or "operation access denied") from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


async def _invoke(method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return await _maybe_await(method(*args, **kwargs))
    except Exception as exc:  # service errors are deliberately mapped here
        _raise_http_error(exc)
        raise AssertionError("unreachable")


async def _get_session(get_db_manager: Callable[[], Any]) -> Any:
    manager = get_db_manager() if callable(get_db_manager) else get_db_manager
    manager = await _maybe_await(manager)
    if manager is None or not callable(getattr(manager, "get_session", None)):
        raise HTTPException(status_code=503, detail="database is unavailable")
    try:
        session = await _maybe_await(manager.get_session())
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database is unavailable") from exc
    if session is None:
        raise HTTPException(status_code=503, detail="database is unavailable")
    return session


async def _close_session(session: Any) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            await _maybe_await(close())
        except Exception:
            # Do not replace a successful response or the original service
            # error with a best-effort connection cleanup failure.
            return


async def _actor(get_user_from_request: Callable[..., Any], request: Request) -> Any:
    try:
        user = await _maybe_await(get_user_from_request(request))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Not authenticated") from exc
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def _principal_field(principal: Any, name: str, default: Any = None) -> Any:
    if isinstance(principal, Mapping):
        return principal.get(name, default)
    return getattr(principal, name, default)


_PRINCIPAL_AUTHORITY_ABSENT = object()


def _authenticated_human_actor(user: Any) -> dict[str, Any]:
    """Stamp human authority only for a normal authenticated user with no marker."""

    raw_actor_type = _principal_field(user, "actor_type", _PRINCIPAL_AUTHORITY_ABSENT)
    is_agent = bool(_principal_field(user, "is_agent", False))
    if is_agent:
        actor_type: Any = "agent"
    elif raw_actor_type is _PRINCIPAL_AUTHORITY_ABSENT:
        actor_type = (
            "human"
            if _principal_field(user, "_authority_source") == "web_session"
            else "unknown"
        )
    else:
        # Preserve explicit classifications, including invalid/empty values.
        # OperationsService owns the fail-closed classification and rejection.
        actor_type = raw_actor_type

    return {
        "id": _principal_field(user, "id"),
        "user_id": _principal_field(user, "user_id"),
        "role": _principal_field(user, "role", ""),
        "actor_type": actor_type,
        "is_agent": is_agent,
    }


async def _with_session(
    get_db_manager: Callable[[], Any],
    callback: Callable[[Any], Any],
) -> Any:
    session = await _get_session(get_db_manager)
    try:
        return await _maybe_await(callback(session))
    finally:
        await _close_session(session)


def _json_object(value: Any, *, field: str) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"{field} must be a JSON object") from exc
        if isinstance(parsed, Mapping):
            return dict(parsed)
    raise HTTPException(status_code=422, detail=f"{field} must be a JSON object")


def _artifact_content_from_json(payload: ArtifactCreateRequest) -> bytes | None:
    if payload.content_base64 is not None:
        try:
            return base64.b64decode(payload.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(status_code=422, detail="content_base64 is invalid") from exc
    if payload.content is not None:
        return payload.content.encode("utf-8")
    return None


async def _bounded_json(request: Request, *, max_bytes: int) -> Any:
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_bytes:
                raise HTTPException(status_code=413, detail="artifact payload is too large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid content-length") from exc
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail="artifact payload is too large")
        chunks.append(chunk)
    try:
        return json.loads(b"".join(chunks))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail="invalid JSON artifact payload") from exc


def _validate_model(model_type: type[BaseModel], value: Any) -> BaseModel:
    """Validate manually parsed multipart/JSON payloads like FastAPI bodies."""

    try:
        return model_type.model_validate(value)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc


# ---------------------------------------------------------------------------
# Router factory and endpoints
# ---------------------------------------------------------------------------


def create_operations_router(
    get_db_manager: Callable[[], Any],
    get_user_from_request: Callable[..., Any],
    require_auth_dependency: Callable[..., Any],
) -> Operations:
    """Build the authenticated Operations API router."""

    router = Operations(prefix="/api/operations", tags=["operations"])
    operations = service.create_operations_service()

    async def current_actor(request: Request) -> Any:
        user = await _actor(get_user_from_request, request)
        return _authenticated_human_actor(user)

    def protected(endpoint: Callable[..., Any]) -> Callable[..., Any]:
        # Kept as documentation for callers that introspect this module; each
        # endpoint declares Depends explicitly so FastAPI exposes auth in the
        # generated contract.
        return endpoint

    feature_modules.register_operations_routes(
        router, get_db_manager=get_db_manager, require_auth_dependency=require_auth_dependency,
        current_actor=current_actor, protected=protected, operations=operations,
    )

    @router.get("/connections", response_model=ConnectionListResponse)
    @protected
    async def list_connections(
        request: Request,
        project_id: str | None = None,
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.list_connections,
                session,
                actor,
                project_id=project_id,
                limit=limit,
                offset=offset,
            ),
        )

    @router.post("/connections", response_model=ConnectionResponse)
    @protected
    async def create_connection(
        payload: ConnectionCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.create_connection,
                session,
                actor,
                **payload.model_dump(exclude_unset=True),
            ),
        )

    @router.patch("/connections/{connection_id}", response_model=ConnectionResponse)
    @protected
    async def update_connection(
        connection_id: str,
        payload: ConnectionUpdateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.update_connection,
                session,
                actor,
                connection_id,
                **payload.model_dump(exclude_unset=True),
            ),
        )

    @router.delete("/connections/{connection_id}", response_model=ConnectionDeleteResponse)
    @protected
    async def delete_connection(
        connection_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(operations.delete_connection, session, actor, connection_id),
        )

    @router.post(
        "/artifacts",
        response_model=ArtifactResponse,
        openapi_extra={"requestBody": _ARTIFACT_REQUEST_BODY_OPENAPI},
    )
    @protected
    async def create_artifact(
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        content_type = request.headers.get("content-type", "").lower()
        upload: Any = None
        if content_type.startswith("multipart/"):
            declared_length = request.headers.get("content-length")
            if declared_length is None:
                raise HTTPException(
                    status_code=411,
                    detail="multipart artifact upload requires content-length",
                )
            try:
                if int(declared_length) > _ARTIFACT_MAX_BYTES + 1024 * 1024:
                    raise HTTPException(status_code=413, detail="artifact payload is too large")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="invalid content-length") from exc
            try:
                form = await request.form(max_part_size=_ARTIFACT_MAX_BYTES + 1)
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(status_code=422, detail="invalid multipart artifact payload") from exc
            raw_values: dict[str, Any] = {str(key): value for key, value in form.items() if str(key) != "file"}
            upload = form.get("file")
            if isinstance(upload, UploadFile) or (
                upload is not None and callable(getattr(upload, "read", None))
            ):
                raw_values.setdefault("filename", getattr(upload, "filename", None))
                raw_values.setdefault("mime_type", getattr(upload, "content_type", None) or "application/octet-stream")
            if "provenance" in raw_values:
                raw_values["provenance"] = _json_object(raw_values["provenance"], field="provenance")
            payload = _validate_model(ArtifactCreateRequest, raw_values)
            if upload is not None and callable(getattr(upload, "read", None)):
                content = await _maybe_await(upload.read(_ARTIFACT_MAX_BYTES + 1))
                if len(content) > _ARTIFACT_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="artifact content exceeds 25 MiB")
            else:
                content = _artifact_content_from_json(payload)
        else:
            try:
                raw_json = await _bounded_json(
                    request,
                    max_bytes=_ARTIFACT_JSON_MAX_BYTES,
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(status_code=422, detail="invalid JSON artifact payload") from exc
            payload = _validate_model(ArtifactCreateRequest, raw_json)
            content = _artifact_content_from_json(payload)

        project_id = payload.project_id
        # The browser upload form identifies the opportunity rather than a
        # project.  Resolve it through the service's authorization-aware read
        # path before registering the artifact in that project scope.
        if not project_id and payload.opportunity_id:
            detail = await _with_session(
                get_db_manager,
                lambda session: _invoke(
                    operations.get_opportunity,
                    session,
                    actor,
                    payload.opportunity_id,
                    include_versions=False,
                ),
            )
            if isinstance(detail, Mapping):
                project_id = detail.get("project_id")

        filename = payload.filename or payload.label
        # A multipart UploadFile's filename is captured into payload above;
        # preserve a safe fallback for JSON registrations without a filename.
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.create_artifact,
                session,
                actor,
                content=content,
                filename=filename,
                mime_type=payload.mime_type,
                project_id=project_id,
                provenance=payload.provenance,
            ),
        )

    @router.get(
        "/artifacts/{artifact_id}/content",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    @protected
    async def get_artifact_content(
        artifact_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        """Download an authorized artifact for human review.

        Artifact bytes may come from an external client workspace, so only
        images and text are rendered inline; everything else is an attachment
        served with a sandbox CSP and nosniff.
        """

        actor = await current_actor(request)
        artifact, data = await _with_session(
            get_db_manager,
            lambda session: _invoke(operations.get_artifact_content, session, actor, artifact_id),
        )
        mime = str(artifact.get("mime_type") or "application/octet-stream").lower()
        inline_types = {"image/png": "image/png", "image/jpeg": "image/jpeg", "text/plain": "text/plain; charset=utf-8",
                        "text/markdown": "text/plain; charset=utf-8", "application/json": "text/plain; charset=utf-8"}
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", str(artifact.get("filename") or "artifact"))[:120] or "artifact"
        disposition = "inline" if mime in inline_types else "attachment"
        return Response(
            content=data,
            media_type=inline_types.get(mime, "application/octet-stream"),
            headers={
                "Content-Disposition": f'{disposition}; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'",
                "Cache-Control": "private, no-store",
            },
        )

    @router.get("/worklist", response_model=WorkListResponse)
    @protected
    async def list_work(
        request: Request,
        view: Literal["current", "passed", "archived"] = "current",
        query: str | None = Query(default=None, max_length=200),
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.list_work, session, actor, view=view, query=query, limit=limit, offset=offset,
            ),
        )

    @router.get("/opportunities", response_model=OpportunityListResponse)
    @protected
    async def list_opportunities(
        request: Request,
        project_id: str | None = None,
        connection_id: str | None = None,
        status: str | None = None,
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.list_opportunities,
                session,
                actor,
                project_id=project_id,
                connection_id=connection_id,
                status=status,
                limit=limit,
                offset=offset,
            ),
        )

    @router.post("/opportunities", response_model=OpportunityResponse)
    @protected
    async def create_opportunity(
        payload: OpportunityCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        data = payload.model_dump(exclude_unset=True)
        if not data.get("title") or not str(data.get("title")).strip():
            data["title"] = service.default_opportunity_title(data.get("source_url"))
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(operations.create_opportunity, session, actor, **data),
        )

    @router.get("/opportunities/{opportunity_id}", response_model=OpportunityDetailResponse)
    @protected
    async def get_opportunity(
        opportunity_id: str,
        request: Request,
        include_versions: bool = True,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.get_opportunity,
                session,
                actor,
                opportunity_id,
                include_versions=include_versions,
            ),
        )

    @router.post("/opportunities/{opportunity_id}/archive", response_model=OpportunityResponse)
    @protected
    async def archive_opportunity(opportunity_id: str, request: Request,
                                  _: Any = Depends(require_auth_dependency)) -> Any:
        actor = await current_actor(request)
        return await _with_session(get_db_manager, lambda session: _invoke(
            operations.set_opportunity_archived, session, actor, opportunity_id, archived=True))

    @router.post("/opportunities/{opportunity_id}/restore", response_model=OpportunityResponse)
    @protected
    async def restore_opportunity(opportunity_id: str, request: Request,
                                  _: Any = Depends(require_auth_dependency)) -> Any:
        actor = await current_actor(request)
        return await _with_session(get_db_manager, lambda session: _invoke(
            operations.set_opportunity_archived, session, actor, opportunity_id, archived=False))

    @router.post("/opportunities/{opportunity_id}/evaluations", response_model=EvaluationResponse)
    @protected
    async def create_evaluation(
        opportunity_id: str,
        payload: EvaluationCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.create_evaluation,
                session,
                actor,
                opportunity_id,
                **payload.model_dump(exclude_unset=True),
            ),
        )

    @router.post("/opportunities/{opportunity_id}/drafts", response_model=DraftResponse)
    @protected
    async def create_draft(
        opportunity_id: str,
        payload: DraftCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.create_draft,
                session,
                actor,
                opportunity_id,
                **payload.model_dump(exclude_unset=True),
            ),
        )

    @router.get("/actions", response_model=ActionListResponse)
    @protected
    async def list_actions(
        request: Request,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.list_actions,
                session,
                actor,
                project_id=project_id,
                status=status,
                limit=limit,
                offset=offset,
            ),
        )

    @router.post("/actions", response_model=ActionResponse)
    @protected
    async def create_action(
        payload: ActionCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        key = payload.idempotency_key or request.headers.get("idempotency-key")
        if not key:
            raise HTTPException(status_code=422, detail="idempotency_key is required")
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.create_action,
                session,
                actor,
                connection_id=payload.connection_id,
                application_draft_id=payload.application_draft_id,
                idempotency_key=key,
                payload=None,
                origin_agent_id=payload.origin_agent_id,
                origin_agent_run_id=payload.origin_agent_run_id,
                origin_work_item_id=payload.origin_work_item_id,
            ),
        )

    @router.get("/actions/{action_id}", response_model=ActionResponse)
    @protected
    async def get_action(
        action_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(operations.get_action, session, actor, action_id),
        )

    @router.post("/actions/{action_id}/revise", response_model=ActionResponse)
    @protected
    async def revise_action(
        action_id: str,
        payload: ActionReviseRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.revise_action,
                session,
                actor,
                action_id,
                application_draft_id=payload.application_draft_id,
                expected_version=payload.expected_version,
            ),
        )

    @router.post("/actions/{action_id}/approve", response_model=ActionResponse)
    @protected
    async def approve_action(
        action_id: str,
        payload: ActionDecisionRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.approve_action,
                session,
                actor,
                action_id,
                expected_version=payload.expected_version,
                action_version=payload.action_version,
                payload_hash=payload.payload_hash,
                artifact_hashes=payload.artifact_hashes,
                reason=payload.reason,
            ),
        )

    @router.post("/actions/{action_id}/reject", response_model=ActionResponse)
    @protected
    async def reject_action(
        action_id: str,
        payload: ActionDecisionRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.reject_action,
                session,
                actor,
                action_id,
                expected_version=payload.expected_version,
                action_version=payload.action_version,
                payload_hash=payload.payload_hash,
                artifact_hashes=payload.artifact_hashes,
                reason=payload.reason,
            ),
        )

    @router.post("/actions/{action_id}/attempts", response_model=AttemptResponse)
    @protected
    async def create_attempt(
        action_id: str,
        payload: AttemptCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.create_attempt,
                session,
                actor,
                action_id,
                expected_version=payload.expected_version,
                provider_attempt_ref=payload.provider_attempt_ref,
                executor_type=payload.executor_type,
                execution_mode=payload.execution_mode,
                execution_key=payload.execution_key,
            ),
        )

    @router.post("/actions/{action_id}/attempts/{attempt_id}/complete", response_model=ActionResponse)
    @protected
    async def complete_attempt(
        action_id: str,
        attempt_id: str,
        payload: AttemptCompleteRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        status_value = payload.status or payload.outcome
        if not status_value:
            raise HTTPException(status_code=422, detail="status is required")
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.complete_attempt,
                session,
                actor,
                action_id,
                attempt_id,
                status=status_value,
                expected_version=payload.expected_version,
                evidence_artifact_ids=payload.evidence_artifact_ids,
                provider_receipt_ref=payload.provider_receipt_ref,
                result_summary=payload.result_summary,
                remote_resource_id=payload.remote_resource_id,
                remote_url=payload.remote_url,
                remote_status=payload.remote_status,
                provider_observed_at=payload.provider_observed_at,
                evidence_note=payload.evidence_note,
                confirmation_level=payload.confirmation_level,
                error_message=payload.error_message,
            ),
        )

    @router.post("/actions/{action_id}/reconcile", response_model=ActionResponse)
    @protected
    async def reconcile_action(
        action_id: str,
        payload: ReconcileRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        outcome = payload.outcome or payload.resolution
        if not outcome:
            raise HTTPException(status_code=422, detail="outcome is required")
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                operations.reconcile_action,
                session,
                actor,
                action_id,
                outcome=outcome,
                expected_version=payload.expected_version,
                evidence_artifact_ids=payload.evidence_artifact_ids,
                provider_receipt_ref=payload.provider_receipt_ref,
                result_summary=payload.result_summary,
                remote_resource_id=payload.remote_resource_id,
                remote_url=payload.remote_url,
                remote_status=payload.remote_status,
                provider_observed_at=payload.provider_observed_at,
                evidence_note=payload.evidence_note,
                confirmation_level=payload.confirmation_level,
                reason=payload.reason,
            ),
        )

    return router


# Alias used by a few route registries and tests.
build_operations_router = create_operations_router


__all__ = [
    "ActionCreateRequest",
    "ActionDecisionRequest",
    "ActionResponse",
    "ActionReviseRequest",
    "ArtifactCreateRequest",
    "ArtifactResponse",
    "AttemptCompleteRequest",
    "AttemptCreateRequest",
    "AttemptResponse",
    "ConnectionCreateRequest",
    "ConnectionListResponse",
    "ConnectionResponse",
    "ConnectionUpdateRequest",
    "DraftCreateRequest",
    "DraftResponse",
    "EvaluationCreateRequest",
    "EvaluationResponse",
    "OpportunityCreateRequest",
    "OpportunityDetailResponse",
    "OpportunityListResponse",
    "OpportunityResponse",
    "ReconcileRequest",
    "build_operations_router",
    "create_operations_router",
]
