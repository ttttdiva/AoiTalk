"""HTTP routes for the WS01 generic Agent identity foundation.

The route module is intentionally a thin, authenticated boundary around
``AgentIdentityService`` and ``AgentAuthorityResolver``.  It does not accept
an actor id from a request body: mutating calls derive the human administrator
from the server's authenticated user resolver and the service performs the
database-backed role check again.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Callable, Literal, Union
from uuid import UUID

from src.api.operations import Operations, Depends, Header, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import select

from ..features import Features
from ..services.agent_authority import AgentAuthorityResolver
from ..services.agent_identity_service import (
    AgentIdentityError,
    AgentIdentityService,
)
from ..memory.models import (
    Agent,
    AgentRevision,
    ConversationSession,
    AgentProjectGrant,
    AgentSpaceAssignment,
    AgentTaskAssignment,
    PersonaOperatorAssignment,
)

logger = logging.getLogger(__name__)


async def _load_route_revision(identity: AgentIdentityService, revision_id: str) -> dict[str, Any] | None:
    session = await identity._session()
    try:
        row = (await session.execute(select(
            AgentRevision.agent_id, AgentRevision.model_overrides,
            AgentRevision.tool_ids, AgentRevision.delegate_policy,
        ).where(AgentRevision.id == UUID(str(revision_id))))).mappings().one_or_none()
        return dict(row) if row is not None else None
    finally:
        await session.close()


_MAX_MAP_FIELDS = 24
_MAX_LIST_ITEMS = 64
_SECRET_MARKERS = (
    "secret",
    "token",
    "password",
    "credential",
    "api_key",
    "apikey",
    "private_key",
    "authorization",
    "cookie",
)


class _CommandModel(BaseModel):
    """Shared strict model configuration for this API boundary."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
    )


def _bounded_map(value: Any) -> Any:
    if value is not None and (not isinstance(value, Mapping) or len(value) > _MAX_MAP_FIELDS):
        raise ValueError("object has too many fields or is not an object")
    return value


class OrganizationPatchRequest(_CommandModel):
    expected_policy_version: int | None = Field(default=None, ge=1)
    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        validation_alias=AliasChoices("display_name", "name", "company_name"),
    )
    legal_name: str | None = Field(default=None, max_length=200)
    locale: str | None = Field(default=None, max_length=32)
    timezone: str | None = Field(default=None, max_length=64)
    autonomy_level: Literal["disabled", "supervised", "bounded", "autonomous"] | None = None
    policy: dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices("policy", "policy_json"),
    )
    budget_policy: dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices("budget_policy", "budget_policy_json"),
    )

    _policy_limit = field_validator("policy", "budget_policy")(_bounded_map)


class CreateAgentRequest(_CommandModel):
    display_name: str = Field(min_length=1, max_length=160)
    idempotency_key: str | None = Field(default=None, max_length=255)
    slug: str | None = Field(default=None, max_length=100)
    character_id: str | None = Field(default=None, max_length=64)
    permission_controls_enabled: StrictBool = False


class AgentPermissionControlsRequest(_CommandModel):
    permission_controls_enabled: StrictBool


class AgentStateRequest(_CommandModel):
    expected_state: Literal["draft", "active", "paused", "retired"] | None = None
    state: Literal["draft", "active", "paused", "retired"] = Field(
        validation_alias=AliasChoices("state", "target_state")
    )


class AgentThumbnailPatchRequest(_CommandModel):
    artifact_id: UUID | None
    expected_artifact_id: UUID | None


class AgentThumbnailResponse(BaseModel):
    agent_id: UUID
    artifact_id: UUID | None


class AgentIdentityListItem(BaseModel):
    """Safe Agent identity row used by the Operations catalog."""

    model_config = ConfigDict(extra="allow")

    id: str
    display_name: str
    slug: str | None = None
    state: str
    permission_controls_enabled: bool
    character_id: str | None = None
    thumbnail_artifact_id: str | None = None
    create_hash: str
    created_by: str | None = None
    created_by_user_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    is_default_chat_agent: bool = False


class AgentIdentityListResponse(BaseModel):
    """Canonical ``GET /api/agents`` envelope."""

    success: bool = True
    agents: list[AgentIdentityListItem]
    total: int


class AgentToolCatalogItem(BaseModel):
    id: str
    label: str
    group: str
    description: str
    requires_capabilities: list[str]


class AgentToolCatalogResponse(BaseModel):
    tools: list[AgentToolCatalogItem]


class AgentLlmRoute(BaseModel):
    kind: Literal["llm"]
    provider: str
    model: str
    effort: str | None = None


class AgentPoolRoute(BaseModel):
    kind: Literal["pool"]
    pool_id: str


AgentRevisionRoute = Annotated[
    Union[AgentLlmRoute, AgentPoolRoute],
    Field(discriminator="kind"),
]


class AgentModelOverride(BaseModel):
    routes: list[AgentRevisionRoute]
    primary_count: int | None = Field(default=None, ge=1, le=64)
    allow_paid_fallback: bool | None = None
    fallback_on: list[Literal["model_unavailable", "provider_unavailable", "rate_limited", "connect_timeout", "quota_exhausted"]] | None = None

    @field_validator("fallback_on", mode="before")
    @classmethod
    def validate_fallback_on(cls, value: Any) -> Any:
        from ..services.agent_route_fallback_policy import normalize_fallback_on

        normalized = normalize_fallback_on(value)
        return list(normalized) if normalized is not None else None


class AgentDelegatePolicy(BaseModel):
    agents: list[str] | Literal["any_owned"]


class AgentEffectiveModelRoute(BaseModel):
    route: AgentRevisionRoute
    source: Literal["agent", "global", "global_free_pool", "legacy", "specialty_team"]
    candidates: list[AgentRevisionRoute] = []
    primary_count: int = 1


class AgentRevisionProjection(BaseModel):
    id: UUID
    agent_id: UUID
    version: int
    display_name: str
    mission: str
    responsibility_summary: str
    operational_instructions: str
    capability_ceiling: list[str]
    wake_policy: dict[str, Any]
    budget_policy: dict[str, Any]
    concurrency_policy: dict[str, Any]
    model_overrides: dict[str, AgentModelOverride | bool | str] | None
    tool_ids: list[str] | None
    delegate_policy: AgentDelegatePolicy | None
    effective_model_routes: dict[str, AgentEffectiveModelRoute]
    content_hash: str
    created_by: UUID | None
    created_by_user_id: UUID | None
    created_at: str | None
    route_warnings: list[dict[str, str]] | None = None


class EditableAgentRevision(BaseModel):
    revision_id: UUID
    version: int
    content_hash: str
    mission: str
    responsibility_summary: str
    operational_instructions: str


class AgentRevisionEnvelope(BaseModel):
    success: bool
    revision: AgentRevisionProjection


class AgentRevisionListEnvelope(BaseModel):
    success: bool
    revisions: list[AgentRevisionProjection]
    total: int


class CreateRevisionRequest(_CommandModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=160)
    mission: str | None = Field(default=None, max_length=10_000)
    responsibility_summary: str | None = Field(default=None, max_length=10_000)
    operational_instructions: str | None = Field(default=None, max_length=30_000)
    capability_ceiling: list[str] | None = Field(
        default=None,
        max_length=_MAX_LIST_ITEMS,
        validation_alias=AliasChoices("capability_ceiling", "capability_ceiling_json"),
    )
    wake_policy: dict[str, Any] | None = None
    budget_policy: dict[str, Any] | None = None
    concurrency_policy: dict[str, Any] | None = None
    model_overrides: dict[str, Any] | None = None
    tool_ids: list[str] | None = Field(default=None, max_length=_MAX_LIST_ITEMS)
    delegate_policy: dict[str, Any] | None = None
    idempotency_key: str | None = Field(default=None, max_length=255)
    version: int | None = Field(default=None, ge=1, le=2_000_000_000)
    content_hash: str | None = Field(default=None, min_length=64, max_length=64)

    _policy_limit = field_validator(
        "wake_policy",
        "budget_policy",
        "concurrency_policy",
        "model_overrides",
        "delegate_policy",
    )(_bounded_map)


class OrganizationProfilePatchRequest(_CommandModel):
    job_title: str | None = Field(default=None, max_length=160)
    responsibility_summary: str | None = Field(default=None, max_length=10_000)
    primary_space_id: str | None = Field(default=None, max_length=64)
    manager_user_id: str | None = Field(default=None, max_length=64)
    manager_agent_id: str | None = Field(default=None, max_length=64)
    autonomy_level: Literal["disabled", "supervised", "bounded", "autonomous"] | None = None
    company_permission_ceiling: dict[str, Any] | None = None
    employment_state: Literal["active", "on_leave", "suspended", "terminated", "contractor"] | None = None

    _policy_limit = field_validator("company_permission_ceiling")(_bounded_map)


class SpaceAssignmentRequest(_CommandModel):
    space_id: str = Field(min_length=1, max_length=64)
    assignment_kind: Literal["primary", "secondary", "supporting"] = "supporting"
    role_label: str | None = Field(default=None, max_length=120)
    policy_ceiling: dict[str, Any] | None = None
    active_from: datetime | None = None
    active_until: datetime | None = None

    _policy_limit = field_validator("policy_ceiling")(_bounded_map)


class ProjectGrantRequest(_CommandModel):
    project_id: str = Field(min_length=1, max_length=64)
    role: Literal["owner", "admin", "member", "viewer"] = "viewer"
    permissions: dict[str, bool] | None = None
    active_from: datetime | None = None
    active_until: datetime | None = None

    _permission_limit = field_validator("permissions")(_bounded_map)


class TaskAssignmentRequest(_CommandModel):
    task_id: str = Field(min_length=1, max_length=64)
    assignment_role: Literal["owner", "executor", "reviewer", "observer"] = Field(
        default="executor",
        validation_alias=AliasChoices("assignment_role", "role"),
    )
    active_from: datetime | None = None
    active_until: datetime | None = None


class TaskAgentAssignmentItem(BaseModel):
    id: str
    agent_id: str
    task_id: str
    display_name: str
    assignment_role: Literal["owner", "executor", "reviewer", "observer"]
    state: Literal["active", "revoked", "expired"]
    active_from: str | None = None
    active_until: str | None = None


class TaskAgentAssignmentProjection(BaseModel):
    task_id: str
    can_manage: bool
    truncated: bool
    assignments: list[TaskAgentAssignmentItem]


# edition:personal begin sns
class PersonaOperatorAssignmentRequest(_CommandModel):
    persona_id: str = Field(min_length=1, max_length=64)
    role: Literal["operator", "strategist", "researcher", "creator", "analyst", "publisher"] = "operator"
    is_primary: bool = False
    capability_ceiling: list[str] = Field(default_factory=list, max_length=_MAX_LIST_ITEMS)
    active_from: datetime | None = None
    active_until: datetime | None = None


class PersonaOperatorCeilingRequest(_CommandModel):
    capability_ceiling: list[str] = Field(max_length=_MAX_LIST_ITEMS)
    expected_capability_ceiling: list[str] = Field(max_length=_MAX_LIST_ITEMS)
# edition:personal end sns


class AssignmentStateRequest(_CommandModel):
    state: Literal["active", "revoked", "expired"] = Field(
        validation_alias=AliasChoices("state", "target_state")
    )


def _dump(
    payload: BaseModel,
    *,
    exclude_unset: bool = False,
    include_none: bool = False,
) -> dict[str, Any]:
    """Dump a validated request without allowing aliases to become authority."""

    return payload.model_dump(
        mode="python",
        exclude_none=not include_none,
        exclude_unset=exclude_unset,
    )


def _json_safe(value: Any, *, _depth: int = 0) -> Any:
    """Project service DTOs into bounded JSON and omit secret-shaped keys."""

    if _depth > 8:
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (UUID, datetime)):
        return value.isoformat()
    if hasattr(value, "to_safe_dict") and callable(value.to_safe_dict):
        return _json_safe(value.to_safe_dict(), _depth=_depth + 1)
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _json_safe(value.to_dict(), _depth=_depth + 1)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            key_folded = key.casefold()
            if any(marker in key_folded for marker in _SECRET_MARKERS):
                continue
            result[key] = _json_safe(raw_value, _depth=_depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item, _depth=_depth + 1) for item in list(value)[:500]]
    # Service DTOs should never reach this branch.  Avoid serializing arbitrary
    # objects (which could expose ORM internals or provider credentials).
    return None


def _response(key: str, value: Any, *, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        content={"success": True, key: _json_safe(value)},
        status_code=status_code,
    )


def _list_response(key: str, values: Any) -> JSONResponse:
    items = values if isinstance(values, (list, tuple)) else []
    safe = _json_safe(list(items))
    return JSONResponse(content={"success": True, key: safe, "total": len(items)})


def _service_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, AgentIdentityError):
        return HTTPException(status_code=int(exc.status_code), detail=exc.message)
    if isinstance(exc, (ValueError, TypeError)):
        return HTTPException(status_code=422, detail=str(exc) or "invalid request")
    logger.exception("Agent identity API operation failed", exc_info=exc)
    return HTTPException(status_code=500, detail="Agent identity operation failed")


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


async def _resolve_user(get_user_from_request: Callable[..., Any], request: Request) -> Any:
    try:
        user = await _maybe_await(get_user_from_request(request))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Not authenticated") from exc
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def _user_field(user: Any, name: str, default: Any = None) -> Any:
    if isinstance(user, Mapping):
        return user.get(name, default)
    return getattr(user, name, default)


def _is_human_user(user: Any) -> bool:
    actor_kind = _user_field(user, "actor_type") or _user_field(user, "principal_kind")
    return not _user_field(user, "is_agent", False) and (
        not actor_kind or str(actor_kind).strip().casefold() == "human"
    )


def create_agent_identity_router(
    get_db_manager,
    get_user_from_request,
    require_auth_dependency,
    config=None,
) -> Operations:
    """Build WS01 Organization, Agent, assignment, and authority routes."""

    # ``get_db_manager`` is a callable in WebChatServer but accepting an
    # already-created manager keeps this factory easy to exercise in tests.
    try:
        db_manager = get_db_manager() if callable(get_db_manager) else get_db_manager
    except Exception:
        db_manager = None

    identity = AgentIdentityService(db_manager, config=config)
    authority = AgentAuthorityResolver(db_manager, config=config)
    router = Operations(prefix="/api", tags=["agent-identity"])

    async def current_user(request: Request) -> Any:
        return await _resolve_user(get_user_from_request, request)

    async def admin_actor(request: Request) -> Any:
        user = await current_user(request)
        actor_kind = _user_field(user, "actor_type") or _user_field(user, "principal_kind")
        if bool(_user_field(user, "is_agent", False)):
            raise HTTPException(status_code=403, detail="administrator human authorization required")
        if actor_kind and str(actor_kind).strip().casefold() not in {"human"}:
            raise HTTPException(status_code=403, detail="administrator human authorization required")
        role = str(_user_field(user, "role", "") or "").strip().casefold()
        if role != "admin":
            raise HTTPException(status_code=403, detail="administrator authorization required")
        actor_id = _user_field(user, "id") or _user_field(user, "user_id")
        if actor_id in (None, ""):
            raise HTTPException(status_code=401, detail="Not authenticated")
        return actor_id

    async def human_actor(request: Request) -> tuple[Any, str]:
        user = await current_user(request)
        if not _is_human_user(user):
            raise HTTPException(status_code=403, detail="ordinary human authorization required")
        actor_id = _user_field(user, "id") or _user_field(user, "user_id")
        if actor_id in (None, ""):
            raise HTTPException(status_code=401, detail="Not authenticated")
        return actor_id, str(_user_field(user, "role", "user") or "user")

    def assignment_response(kind: str, value: Any, *, status_code: int = 200) -> JSONResponse:
        return _response(kind, value, status_code=status_code)

    async def _invoke(method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return await _maybe_await(method(*args, **kwargs))
        except Exception as exc:
            raise _service_error(exc) from exc

    # ── Organization ──────────────────────────────────────────────────
    @router.get("/organization")
    async def get_organization(request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        await current_user(request)
        return _response("organization", await _invoke(identity.organizations.get))

    @router.put("/organization")
    @router.patch("/organization")
    async def patch_organization(
        payload: OrganizationPatchRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return _response(
            "organization",
            await _invoke(
                identity.organizations.update,
                _dump(payload, exclude_unset=True, include_none=True),
                actor_user_id=actor_id,
            ),
        )

    # ── Agent identity and revisions ──────────────────────────────────
    @router.post("/agents", status_code=201)
    async def post_agent(
        payload: CreateAgentRequest,
        request: Request,
        header_idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=255),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        body = _dump(payload)
        body_key = body.pop("idempotency_key", None)
        if body_key and header_idempotency_key and body_key != header_idempotency_key:
            raise HTTPException(status_code=409, detail="idempotency key header/body mismatch")
        key = body_key or header_idempotency_key
        if not key:
            raise HTTPException(status_code=422, detail="idempotency_key is required")
        body["idempotency_key"] = key
        return _response("agent", await _invoke(identity.create_agent, **body, actor_user_id=actor_id), status_code=201)

    @router.get("/agents", response_model=AgentIdentityListResponse)
    async def get_agents(
        request: Request,
        state: str | None = Query(default=None, max_length=16),
        limit: int = Query(default=100, ge=1, le=200),
        task_candidates: bool = Query(default=False, description="Only active workers available for task assignment"),
        _: Any = Depends(require_auth_dependency),
    ) -> AgentIdentityListResponse:
        user = await current_user(request)
        actor_id = _user_field(user, "id") or _user_field(user, "user_id")
        role = str(_user_field(user, "role", "user") or "user").strip().casefold()
        kwargs: dict[str, Any] = {"state": state, "limit": limit}
        if task_candidates:
            kwargs["task_candidates"] = True
        # Operations users see the Agents they own, including the lazily
        # provisioned default Chat Agent.  Administrators retain the existing
        # all-Agent catalog.  The service marks the default by its stable
        # provisioning key, never by its mutable display name or slug.
        if role != "admin":
            if actor_id in (None, ""):
                raise HTTPException(status_code=401, detail="Not authenticated")
            kwargs["owner_user_id"] = actor_id
        values = await _invoke(identity.list_agents, **kwargs)
        items = values if isinstance(values, (list, tuple)) else []
        return AgentIdentityListResponse(
            agents=[AgentIdentityListItem.model_validate(item) for item in _json_safe(list(items))],
            total=len(items),
        )

    @router.get("/agents/catalog")
    async def get_agent_catalog(request: Request, _: Any = Depends(require_auth_dependency)) -> dict[str, Any]:
        if not Features.autonomous_agent_runtime():
            raise HTTPException(status_code=404, detail="agent runtime is disabled")
        actor_id = await admin_actor(request)
        return await _invoke(identity.agent_catalog, actor_user_id=actor_id)

    @router.get("/agent-tools/catalog", response_model=AgentToolCatalogResponse)
    async def get_agent_tools_catalog(
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        await current_user(request)
        # This catalog is server-owned metadata and is available to all
        # authenticated users; authority still comes from each AgentRevision
        # ceiling and the existing runtime guards.
        return JSONResponse(content=_json_safe(identity.agent_tools_catalog()))

    @router.get("/agents/{agent_id}")
    async def get_agent(agent_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        await current_user(request)
        result = await _invoke(identity.get_agent, agent_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        return _response("agent", result)

    @router.get("/agents/{agent_id}/sessions")
    async def get_agent_sessions(
        agent_id: UUID,
        request: Request,
        limit: int = Query(default=100, ge=1, le=200),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id, role = await human_actor(request)
        session = await identity._session()
        try:
            agent = await session.get(Agent, agent_id)
            if agent is None:
                raise HTTPException(status_code=404, detail="Agent not found")
            if role.strip().casefold() != "admin" and str(agent.created_by) != str(actor_id):
                raise HTTPException(status_code=403, detail="Agent owner authorization required")
            stmt = (
                select(ConversationSession)
                .where(ConversationSession.agent_id == agent_id, ConversationSession.deleted_at.is_(None))
                .order_by(ConversationSession.last_activity.desc(), ConversationSession.id.desc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return _list_response("sessions", [
                {
                    "id": str(row.id),
                    "user_id": row.user_id,
                    "agent_id": str(row.agent_id),
                    "character_name": row.character_name,
                    "title": row.title,
                    "session_start": row.session_start,
                    "last_activity": row.last_activity,
                    "message_count": row.message_count,
                    "project_id": str(row.project_id) if row.project_id else None,
                }
                for row in rows
            ])
        finally:
            await session.close()

    @router.patch("/agents/{agent_id}/thumbnail", response_model=AgentThumbnailResponse)
    async def patch_agent_thumbnail(agent_id: str, payload: AgentThumbnailPatchRequest, request: Request, _: Any = Depends(require_auth_dependency)) -> Any:
        actor_id = await admin_actor(request)
        return await _invoke(identity.update_thumbnail, agent_id=agent_id, artifact_id=payload.artifact_id, expected_artifact_id=payload.expected_artifact_id, actor_user_id=actor_id)

    @router.patch("/agents/{agent_id}/permission-controls")
    async def patch_permission_controls(agent_id: str, payload: AgentPermissionControlsRequest,
        request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id, _ = await human_actor(request)
        return _response("agent", await _invoke(identity.set_permission_controls,
            agent_id=agent_id, enabled=payload.permission_controls_enabled, actor_user_id=actor_id))

    @router.patch("/agents/{agent_id}/state")
    async def patch_agent_state(
        agent_id: str,
        payload: AgentStateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id, _actor_role = await human_actor(request)
        return _response("agent", await _invoke(identity.transition_agent, agent_id, payload.state, actor_user_id=actor_id, expected_state=payload.expected_state))

    @router.post(
        "/agents/{agent_id}/revisions",
        status_code=201,
        response_model=AgentRevisionEnvelope,
    )
    async def post_agent_revision(
        agent_id: str,
        payload: CreateRevisionRequest,
        request: Request,
        header_idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=255),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id, _actor_role = await human_actor(request)
        # Preserve omitted legacy/P2 fields so the service can inherit them
        # from the latest immutable revision. Explicit values still pass
        # through the same bounded service validation.
        body = _dump(payload, exclude_unset=True)
        body_key = body.pop("idempotency_key", None)
        if body_key and header_idempotency_key and body_key != header_idempotency_key:
            raise HTTPException(status_code=409, detail="idempotency key header/body mismatch")
        key = body_key or header_idempotency_key
        if not key:
            raise HTTPException(status_code=422, detail="idempotency_key is required")
        body["idempotency_key"] = key
        return _response("revision", await _invoke(identity.create_revision, agent_id=agent_id, **body, actor_user_id=actor_id), status_code=201)

    @router.get(
        "/agents/{agent_id}/revisions",
        response_model=AgentRevisionListEnvelope,
    )
    async def get_agent_revisions(
        agent_id: str,
        limit: int = Query(default=100, ge=1, le=200),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        return _list_response("revisions", await _invoke(identity.list_revisions, agent_id, limit=limit))

    @router.get("/agents/{agent_id}/revisions/{revision_id}/editable", response_model=EditableAgentRevision)
    async def get_editable_agent_revision(agent_id: str, revision_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id, _ = await human_actor(request)
        result = await _invoke(identity.get_editable_revision, agent_id, revision_id, actor_user_id=actor_id)
        return JSONResponse(content=result, headers={"Cache-Control": "no-store"})

    @router.get(
        "/agent-revisions/{revision_id}",
        response_model=AgentRevisionEnvelope,
    )
    async def get_revision(revision_id: str, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        result = await _invoke(identity.get_revision, revision_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Agent revision not found")
        return _response("revision", result)

    # ── Company profile ───────────────────────────────────────────────
    @router.get("/agents/{agent_id}/organization-profile")
    async def get_organization_profile(agent_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        await current_user(request)
        result = await _invoke(identity.get_organization_profile, agent_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Agent organization profile not found")
        return _response("organization_profile", result)

    @router.patch("/agents/{agent_id}/organization-profile")
    async def patch_organization_profile(
        agent_id: str,
        payload: OrganizationProfilePatchRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return _response(
            "organization_profile",
            await _invoke(
                identity.upsert_organization_profile,
                agent_id=agent_id,
                payload=_dump(payload, exclude_unset=True, include_none=True),
                actor_user_id=actor_id,
            ),
        )

    # ── Explicit assignment relations ────────────────────────────────
    @router.post("/agents/{agent_id}/space-assignments", status_code=201)
    async def post_space_assignment(
        agent_id: str,
        payload: SpaceAssignmentRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("space_assignment", await _invoke(identity.create_space_assignment, agent_id=agent_id, **_dump(payload), actor_user_id=actor_id), status_code=201)

    @router.get("/agents/{agent_id}/space-assignments")
    async def get_space_assignments(
        agent_id: str,
        request: Request,
        include_inactive: bool = Query(default=False),
        limit: int = Query(default=200, ge=1, le=500),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        await current_user(request)
        return _list_response("space_assignments", await _invoke(identity.list_assignments, AgentSpaceAssignment, agent_id=agent_id, include_inactive=include_inactive, limit=limit))

    @router.post("/agents/{agent_id}/space-assignments/{assignment_id}/revoke")
    async def revoke_space_assignment(agent_id: str, assignment_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("space_assignment", await _invoke(identity.revoke_assignment, AgentSpaceAssignment, assignment_id, actor_user_id=actor_id, agent_id=agent_id))

    @router.patch("/agents/{agent_id}/space-assignments/{assignment_id}/state")
    async def patch_space_assignment_state(agent_id: str, assignment_id: str, payload: AssignmentStateRequest, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("space_assignment", await _invoke(identity.transition_assignment, AgentSpaceAssignment, assignment_id, payload.state, actor_user_id=actor_id, agent_id=agent_id))

    @router.post("/agents/{agent_id}/project-grants", status_code=201)
    async def post_project_grant(
        agent_id: str,
        payload: ProjectGrantRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("project_grant", await _invoke(identity.create_project_grant, agent_id=agent_id, **_dump(payload), actor_user_id=actor_id), status_code=201)

    @router.get("/agents/{agent_id}/project-grants")
    async def get_project_grants(
        agent_id: str,
        request: Request,
        include_inactive: bool = Query(default=False),
        limit: int = Query(default=200, ge=1, le=500),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        await current_user(request)
        return _list_response("project_grants", await _invoke(identity.list_assignments, AgentProjectGrant, agent_id=agent_id, include_inactive=include_inactive, limit=limit))

    @router.post("/agents/{agent_id}/project-grants/{assignment_id}/revoke")
    async def revoke_project_grant(agent_id: str, assignment_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("project_grant", await _invoke(identity.revoke_assignment, AgentProjectGrant, assignment_id, actor_user_id=actor_id, agent_id=agent_id))

    @router.patch("/agents/{agent_id}/project-grants/{assignment_id}/state")
    async def patch_project_grant_state(agent_id: str, assignment_id: str, payload: AssignmentStateRequest, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("project_grant", await _invoke(identity.transition_assignment, AgentProjectGrant, assignment_id, payload.state, actor_user_id=actor_id, agent_id=agent_id))

    @router.get("/tasks/{task_id}/agent-assignees", response_model=TaskAgentAssignmentProjection)
    async def get_task_agent_assignees(
        task_id: str, request: Request, _: Any = Depends(require_auth_dependency),
    ) -> Any:
        user = await current_user(request)
        actor_id = _user_field(user, "id") or _user_field(user, "user_id")
        return await _invoke(identity.task_assignment_projection, task_id=task_id, actor_user_id=actor_id)

    @router.post("/agents/{agent_id}/task-assignments", status_code=201)
    async def post_task_assignment(
        agent_id: str,
        payload: TaskAssignmentRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("task_assignment", await _invoke(identity.create_task_assignment, agent_id=agent_id, **_dump(payload), actor_user_id=actor_id), status_code=201)

    @router.get("/agents/{agent_id}/task-assignments")
    async def get_task_assignments(
        agent_id: str,
        request: Request,
        include_inactive: bool = Query(default=False),
        limit: int = Query(default=200, ge=1, le=500),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        await current_user(request)
        return _list_response("task_assignments", await _invoke(identity.list_assignments, AgentTaskAssignment, agent_id=agent_id, include_inactive=include_inactive, limit=limit))

    @router.post("/agents/{agent_id}/task-assignments/{assignment_id}/revoke")
    async def revoke_task_assignment(agent_id: str, assignment_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("task_assignment", await _invoke(identity.revoke_assignment, AgentTaskAssignment, assignment_id, actor_user_id=actor_id, agent_id=agent_id))

    @router.patch("/agents/{agent_id}/task-assignments/{assignment_id}/state")
    async def patch_task_assignment_state(agent_id: str, assignment_id: str, payload: AssignmentStateRequest, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("task_assignment", await _invoke(identity.transition_assignment, AgentTaskAssignment, assignment_id, payload.state, actor_user_id=actor_id, agent_id=agent_id))

    # edition:personal begin sns
    @router.post("/agents/{agent_id}/persona-operator-assignments", status_code=201)
    async def post_persona_operator_assignment(
        agent_id: str,
        payload: PersonaOperatorAssignmentRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("persona_operator_assignment", await _invoke(identity.create_persona_operator_assignment, agent_id=agent_id, **_dump(payload), actor_user_id=actor_id), status_code=201)

    @router.patch("/agents/{agent_id}/persona-operator-assignments/{assignment_id}")
    async def patch_persona_operator_ceiling(
        agent_id: str,
        assignment_id: str,
        payload: PersonaOperatorCeilingRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("persona_operator_assignment", await _invoke(
            identity.update_persona_operator_ceiling, agent_id=agent_id, assignment_id=assignment_id,
            **_dump(payload), actor_user_id=actor_id))

    @router.get("/agents/{agent_id}/persona-operator-assignments")
    async def get_persona_operator_assignments(
        agent_id: str,
        request: Request,
        include_inactive: bool = Query(default=False),
        limit: int = Query(default=200, ge=1, le=500),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        await current_user(request)
        return _list_response("persona_operator_assignments", await _invoke(identity.list_assignments, PersonaOperatorAssignment, agent_id=agent_id, include_inactive=include_inactive, limit=limit))

    @router.post("/agents/{agent_id}/persona-operator-assignments/{assignment_id}/revoke")
    async def revoke_persona_operator_assignment(agent_id: str, assignment_id: str, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("persona_operator_assignment", await _invoke(identity.revoke_assignment, PersonaOperatorAssignment, assignment_id, actor_user_id=actor_id, agent_id=agent_id))

    @router.patch("/agents/{agent_id}/persona-operator-assignments/{assignment_id}/state")
    async def patch_persona_operator_assignment_state(agent_id: str, assignment_id: str, payload: AssignmentStateRequest, request: Request, _: Any = Depends(require_auth_dependency)) -> JSONResponse:
        actor_id = await admin_actor(request)
        return assignment_response("persona_operator_assignment", await _invoke(identity.transition_assignment, PersonaOperatorAssignment, assignment_id, payload.state, actor_user_id=actor_id, agent_id=agent_id))
    # edition:personal end sns

    # ── Effective authority inspection ────────────────────────────────
    @router.get("/agents/{agent_id}/effective-authority")
    @router.get("/agents/{agent_id}/authority")
    async def get_agent_authority(
        agent_id: str,
        request: Request,
        revision_id: str | None = Query(default=None, max_length=64),
        project_id: str | None = Query(default=None, max_length=64),
        space_id: str | None = Query(default=None, max_length=64),
        persona_id: str | None = Query(default=None, max_length=64),
        required_capability: str | None = Query(default=None, max_length=80),
        tool_capabilities: list[str] | None = Query(default=None, max_length=_MAX_LIST_ITEMS),
        harness_capabilities: list[str] | None = Query(default=None, max_length=_MAX_LIST_ITEMS),
        external_action_approved: bool | None = Query(default=None),
        _: Any = Depends(require_auth_dependency),
    ) -> JSONResponse:
        actor_id = await admin_actor(request)

        def split_capabilities(values: list[str] | None) -> list[str] | None:
            if values is None:
                return None
            result: list[str] = []
            for value in values:
                for item in str(value).split(","):
                    item = item.strip()
                    if item and item not in result:
                        result.append(item)
            return result

        result = await _invoke(
            authority.resolve,
            agent_id=agent_id,
            actor_user_id=actor_id,
            permission_controls_snapshot=False,
            revision_id=revision_id,
            project_id=project_id,
            space_id=space_id,
            persona_id=persona_id,
            required_capability=required_capability,
            tool_capabilities=split_capabilities(tool_capabilities),
            harness_capabilities=split_capabilities(harness_capabilities),
            external_action_approved=external_action_approved,
        )
        if hasattr(result, "to_dict") and callable(result.to_dict):
            result = result.to_dict()
        return _response("authority", result)

    @router.get("/agents/{agent_id}/route-metadata")
    async def get_agent_route_metadata(
        agent_id: UUID,
        request: Request,
        role: Literal["chat", "summarize", "code", "review", "research", "planner", "researcher", "writer", "data_worker", "general_worker", "operator", "explorer", "code_worker", "reviewer", "summarizer"],
        revision_id: UUID | None = None,
        project_id: UUID | None = None,
        space_id: UUID | None = None,
        persona_id: UUID | None = None,
        required_capability: str | None = Query(default=None, max_length=80),
        _: Any = Depends(require_auth_dependency),
    ) -> dict[str, Any]:
        """Return only bounded route identifiers and the existing authority decision."""
        from ..services.agent_revision_v2 import resolve_agent_role_route_v2

        actor_id = await admin_actor(request)
        try:
            decision = await authority.resolve(
                agent_id=agent_id, actor_user_id=actor_id,
                permission_controls_snapshot=False, revision_id=revision_id,
                project_id=project_id, space_id=space_id, persona_id=persona_id,
                required_capability=required_capability,
            )
        except Exception:
            raise HTTPException(status_code=503, detail="Authority unavailable") from None
        safe_authority = {
            "allowed": bool(decision.allowed),
            "agent_id": decision.agent_id,
            "agent_revision_id": decision.agent_revision_id,
            "project_id": decision.project_id,
            "space_id": decision.space_id,
            "persona_id": decision.persona_id,
            "capabilities": sorted(decision.capabilities),
            "deny_reasons": list(decision.deny_reasons),
        }
        result: dict[str, Any] = {"authority": safe_authority, "role": role, "route": None, "route_status": "unknown"}
        if not decision.allowed or not decision.agent_revision_id:
            return result
        try:
            revision = await _load_route_revision(identity, decision.agent_revision_id)
            if not revision or str(revision.get("agent_id")) != str(agent_id):
                return result
            route, source = resolve_agent_role_route_v2(config, revision, role)
        except Exception:
            # Resolver errors can contain configuration details: never log or return them.
            return result
        if route is None:
            result["route_status"] = "unavailable"
            return result
        if source not in {"agent", "global", "global_free_pool"}:
            return result
        def identifier(value: Any) -> str | None:
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value):
                return None
            if "://" in value or re.match(
                r"(?i)^(?:sk-|ghp_|github_pat_|aoitpat_|hf_|xox[baprs]-|bearer[\s:]+|AIza)",
                value,
            ) or re.fullmatch(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", value):
                return None
            return value
        kind = route.get("kind") if isinstance(route, Mapping) else None
        keys = ("provider", "model") if kind == "llm" else ("pool_id",) if kind == "pool" else ()
        clean = {key: identifier(route.get(key)) for key in keys}
        if not keys or any(value is None for value in clean.values()):
            return result
        result["route"] = {"kind": kind, **clean, "source": source}
        result["route_status"] = "available"
        return result

    return router


__all__ = [
    "OrganizationPatchRequest",
    "CreateAgentRequest",
    "AgentStateRequest",
    "AgentIdentityListItem",
    "AgentIdentityListResponse",
    "CreateRevisionRequest",
    "AgentRevisionEnvelope",
    "AgentRevisionListEnvelope",
    "AgentRevisionProjection",
    "AgentEffectiveModelRoute",
    "AgentRevisionRoute",
    "AgentToolCatalogItem",
    "AgentToolCatalogResponse",
    "OrganizationProfilePatchRequest",
    "SpaceAssignmentRequest",
    "ProjectGrantRequest",
    "TaskAssignmentRequest",
    # edition:personal begin sns
    "PersonaOperatorAssignmentRequest",
    "PersonaOperatorCeilingRequest",
    # edition:personal end sns
    "AssignmentStateRequest",
    "create_agent_identity_router",
    "create_agent_router",
]

create_agent_router = create_agent_identity_router
