"""Authenticated ordinary-chat tools for the EventMonitor roster."""
from __future__ import annotations

import os
from typing import Any
from uuid import UUID

from .core import ToolDefinition, ToolParam

_READ = ("status", "search", "get_account", "get_identity", "unresolved", "operation_status")
_IDENTITY = ("rename_identity", "link_account", "unlink_account", "reject_relation", "adopt_csv_name")


def roster_enabled() -> bool:
    from ..features import Features

    return not Features.is_enterprise() and os.environ.get("EVENT_MONITOR_ROSTER_ENABLED", "").lower() in {"1", "true", "yes", "on"}


async def _run(action: str, args: dict[str, Any], instance_id: str, docs_library_id: str) -> Any:
    from ..services.turn_context import get_turn_context, is_owner_chat_turn
    from ..memory.database import get_database_manager
    from ..services.docs_event_monitor_roster import run_docs_event_monitor_roster

    if not roster_enabled():
        raise PermissionError("roster integration disabled")
    turn = get_turn_context()
    if not turn.user_id or not is_owner_chat_turn(turn) or turn.project_id:
        raise PermissionError("認証済みの個人Chatが必要です。")
    try:
        actor = UUID(str(turn.user_id))
        library = UUID(docs_library_id) if docs_library_id else None
    except (ValueError, TypeError, AttributeError):
        raise PermissionError("invalid authenticated context or library") from None
    if not isinstance(args, dict):
        raise ValueError("args must be an object")
    if action not in _READ:
        from ..llm.generation_cancellation import raise_if_generation_mutation_blocked

        raise_if_generation_mutation_blocked()
    session = await get_database_manager().get_session()
    try:
        return await run_docs_event_monitor_roster(
            session, actor, action, args, docs_library_id=library,
            instance_id=instance_id or None,
        )
    finally:
        await session.close()


async def _read(action: str, args: dict[str, Any], instance_id: str = "", docs_library_id: str = "") -> Any:
    if action not in _READ:
        raise ValueError("unsupported read action")
    return await _run(action, args, instance_id, docs_library_id)


async def _mutate(action: str, args: dict[str, Any], instance_id: str = "", docs_library_id: str = "") -> Any:
    if action != "upsert_note":
        raise ValueError("unsupported note action")
    return await _run(action, args, instance_id, docs_library_id)


async def _identity_mutate(action: str, args: dict[str, Any], instance_id: str = "", docs_library_id: str = "") -> Any:
    if action not in _IDENTITY:
        raise ValueError("unsupported identity action")
    return await _run(action, args, instance_id, docs_library_id)


def build_roster_tools() -> list[ToolDefinition]:
    scope_parameters = [
        ToolParam("instance_id", "string", "Instance ID returned by status; required except for status.", required=False, default=""),
        ToolParam("docs_library_id", "string", "Authorized personal Docs library ID, if needed.", required=False, default=""),
    ]
    guidance = (" Call status first, then search and get the exact account; ask the user when candidates are ambiguous. "
                "Use only explicitly supplied public information and its source URL/quotation; never send private contacts. "
                "For writes use the returned revision and a unique operation_id. On unknown outcome use operation_status "
                "and retry only the identical request with the same ID; on conflict ask before a new request.")
    return [
        ToolDefinition("event_monitor_roster_read", "Read the EventMonitor roster: status, search, get_account, get_identity, unresolved, operation_status." + guidance,
                       _read, [
                           ToolParam("action", "string", enum=list(_READ)),
                           ToolParam(
                               "args", "object",
                               "status: {}; search: query, platform?, monitored?, limit?, offset?; "
                               "get_account: account_id; get_identity: identity_id; "
                               "unresolved: limit?, offset?; operation_status: operation_id.",
                           ),
                           *scope_parameters,
                       ], is_async=True, owner="roster"),
        ToolDefinition("event_monitor_roster_mutate", "Save or correct an explicitly requested public note with upsert_note." + guidance,
                       _mutate, [
                           ToolParam("action", "string", enum=["upsert_note"]),
                           ToolParam(
                               "args", "object",
                               "Use operation_id (UUID), account_id, expected_revision (integer), text, "
                               "url?, quote?, source_date?, state?, note_id? for an existing user note. "
                               "State is user_confirmed, unresolved, or rejected. Carry over existing evidence when correcting the text.",
                           ),
                           *scope_parameters,
                       ], is_async=True,
                       owner="roster", side_effect="mutation", risk="medium", supports_parallel=False),
        ToolDefinition("event_monitor_roster_identity_mutate", "Change an identity or account association only after user confirmation." + guidance,
                       _identity_mutate, [
                           ToolParam("action", "string", enum=list(_IDENTITY)),
                           ToolParam(
                               "args", "object",
                               "All actions take a UUID operation_id and integer expected_revision. "
                               "rename_identity/adopt_csv_name: identity_id, display_name. "
                               "link_account: account_id, target_id, target_revision, quote, url?, kind?, resolve_relation_id?. "
                               "unlink_account: account_id, display_name. reject_relation: relation_id.",
                           ),
                           *scope_parameters,
                       ], is_async=True,
                       owner="roster", side_effect="mutation", risk="medium", requires_approval=True, supports_parallel=False),
    ]
