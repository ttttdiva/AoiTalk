"""Direct, ACL-aware Operations tools for the root LLM runtime.

These tools are intentionally a narrow facade over :class:`OperationsService`.
The service remains the authorization and optimistic-version boundary; this
module only resolves the authenticated turn principal, opens a short-lived DB
session, and returns LLM-safe projections.  In particular, source snapshots,
credential references, and application bodies are never returned by the
read-oriented projections.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping, Sequence
from typing import Any, Optional
from uuid import UUID

from ..memory.database import get_database_manager
from ..services.operations_service import create_operations_service
from ..services.project_context import get_runtime_project_context
from ..services.turn_context import get_turn_context
from .core import ToolDefinition, tool

logger = logging.getLogger(__name__)

def _turn_actor() -> dict[str, Any]:
    """Resolve an agent actor from the server-bound TurnContext.

    The model cannot provide a user id or role as a tool argument.  The
    OperationsService re-checks this actor's ACL for every call.
    """

    turn = get_turn_context()
    raw_user_id = str(getattr(turn, "user_id", None) or "").strip()
    if not raw_user_id:
        raise PermissionError("authenticated turn identity is required")
    try:
        # Validate before handing the value to SQLAlchemy so malformed context
        # cannot be interpreted as a different identity by a backend adapter.
        UUID(raw_user_id)
    except (TypeError, ValueError) as exc:
        raise PermissionError("authenticated turn identity is invalid") from exc

    actor: dict[str, Any] = {
        "id": raw_user_id,
        "user_id": raw_user_id,
        "actor_type": "agent",
        "is_agent": True,
    }
    runtime_context = get_runtime_project_context()
    if isinstance(runtime_context, Mapping):
        role = runtime_context.get("user_role", runtime_context.get("role"))
        if role:
            actor["role"] = str(role)
        if runtime_context.get("is_admin") is True:
            actor["role"] = "admin"
    return actor


def _effective_project_id(requested: str | None) -> str | None:
    """Bind an optional argument to the server-selected Project scope."""

    requested_value = str(requested or "").strip() or None
    bound_value = str(getattr(get_turn_context(), "project_id", None) or "").strip() or None
    if requested_value and bound_value:
        try:
            same_project = UUID(requested_value) == UUID(bound_value)
        except (TypeError, ValueError):
            same_project = requested_value.casefold() == bound_value.casefold()
        if not same_project:
            raise PermissionError("requested Project does not match the authenticated turn scope")
    return requested_value or bound_value


def _validate_text(value: str | None, label: str, max_bytes: int, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"{label} is required")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    if required and not value.strip():
        raise ValueError(f"{label} must not be empty")
    if len(value.encode("utf-8")) > max_bytes:
        raise ValueError(f"{label} exceeds maximum size")
    return value


def _safe_connection(value: Mapping[str, Any]) -> dict[str, Any]:
    """Whitelist the connection projection (never credential references)."""

    return {
        key: value.get(key)
        for key in (
            "id",
            "owner_user_id",
            "project_id",
            "provider_key",
            "display_name",
            "remote_account_ref",
            "auth_status",
            "version",
            "created_at",
            "updated_at",
        )
        if key in value
    }


def _safe_action(value: Mapping[str, Any]) -> dict[str, Any]:
    """Expose proposal state without payload bodies, receipts, or credentials."""

    result = {
        key: value.get(key)
        for key in (
            "id",
            "owner_user_id",
            "project_id",
            "opportunity_id",
            "connection_id",
            "application_draft_id",
            "content_item_id",
            "content_variant_id",
            "content_variant_revision_id",
            "persona_revision_id",
            "platform_account_id",
            "platform_account_revision_id",
            "platform",
            "action_type",
            "payload_hash",
            "artifact_hashes",
            "action_version",
            "version",
            "status",
            "created_by",
            "created_at",
            "updated_at",
        )
        if key in value
    }
    payload = value.get("payload")
    if isinstance(payload, Mapping):
        connection = payload.get("connection")
        if isinstance(connection, Mapping):
            result["payload"] = {
                "connection": {
                    key: connection.get(key)
                    for key in ("id", "version", "provider_key", "remote_account_ref")
                    if key in connection
                }
            }
    timeline = value.get("timeline")
    if isinstance(timeline, Sequence) and not isinstance(timeline, (str, bytes, bytearray)):
        safe_timeline: list[dict[str, Any]] = []
        for item in timeline:
            if not isinstance(item, Mapping):
                continue
            safe_timeline.append(
                {
                    key: item.get(key)
                    for key in (
                        "id",
                        "event_type",
                        "status",
                        "actor_id",
                        "actor_type",
                        "created_at",
                    )
                    if key in item
                }
            )
        result["timeline"] = safe_timeline
    return result


async def _invoke(service_method: str, **kwargs: Any) -> Any:
    actor = _turn_actor()
    manager = get_database_manager()
    session = await manager.get_session()
    try:
        return await getattr(create_operations_service(), service_method)(session, actor, **kwargs)
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            result = close()
            if inspect.isawaitable(result):
                await result


@tool
async def operations_list_connections(project_id: Optional[str] = None) -> list[dict[str, Any]]:
    """List manual external connections accessible to the authenticated turn."""

    rows = await _invoke("list_connections", project_id=_effective_project_id(project_id))
    return [_safe_connection(item) for item in rows if isinstance(item, Mapping)]


@tool
async def operations_propose_action(
    connection_id: str,
    application_draft_id: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Propose a submit-application action bound to an exact draft version."""

    key_value = _validate_text(idempotency_key, "idempotency_key", 255, required=True)
    result = await _invoke(
        "create_action",
        connection_id=connection_id,
        application_draft_id=application_draft_id,
        idempotency_key=key_value,
    )
    safe = _safe_action(result if isinstance(result, Mapping) else {})
    return {
        **safe,
        "action_id": safe.get("id"),
        "summary": "Action proposal created and awaits explicit human approval before any execution.",
    }


@tool
async def operations_get_action(action_id: str) -> dict[str, Any]:
    """Read accessible action proposal state without payload or receipt bodies."""

    result = await _invoke("get_action", action_id=action_id)
    return _safe_action(result if isinstance(result, Mapping) else {})


OPERATIONS_READ_TOOL_NAMES = frozenset(
    {
        "operations_list_connections",
        "operations_get_action",
    }
)
OPERATIONS_MUTATION_TOOL_NAMES = frozenset(
    {
        "operations_propose_action",
    }
)
ENGAGEMENT_OPERATIONS_TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    operations_list_connections,
    operations_propose_action,
    operations_get_action,
)

ALL_OPERATIONS_TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = ENGAGEMENT_OPERATIONS_TOOL_DEFINITIONS


__all__ = [
    "OPERATIONS_MUTATION_TOOL_NAMES",
    "OPERATIONS_READ_TOOL_NAMES",
    "ENGAGEMENT_OPERATIONS_TOOL_DEFINITIONS",
    "ALL_OPERATIONS_TOOL_DEFINITIONS",
    "operations_get_action",
    "operations_list_connections",
    "operations_propose_action",
]
