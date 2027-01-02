"""Explicit, bounded Agent work/activity reference tool."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from .core import ToolDefinition, ToolParam


async def _human_session_acl(
    session_id: str,
    *,
    user_id: str | None = None,
    user_role: str | None = None,
) -> bool:
    from ..memory.database import get_database_manager
    from ..memory.models import ConversationParticipant, ConversationSession
    from sqlalchemy import and_, select

    try:
        sid = UUID(str(session_id))
        uid = UUID(str(user_id)) if user_id else None
    except (TypeError, ValueError):
        return False
    manager = get_database_manager()
    session = manager.get_session()
    db = await session if hasattr(session, "__await__") else session
    try:
        row = await db.get(ConversationSession, sid)
        if row is None or getattr(row, "deleted_at", None) is not None:
            return False
        if str(user_role or "").casefold() == "admin":
            return True
        if uid is None:
            return False
        if str(row.user_id) == str(uid):
            return True
        result = await db.execute(
            select(ConversationParticipant).where(
                and_(
                    ConversationParticipant.session_id == sid,
                    ConversationParticipant.participant_id == uid,
                    ConversationParticipant.participant_type == "user",
                    ConversationParticipant.status == "joined",
                )
            )
        )
        return result.scalar_one_or_none() is not None
    finally:
        await db.close()


async def _human_project_acl(
    project_id: str,
    *,
    user_id: str | None = None,
    user_role: str | None = None,
) -> bool:
    from ..memory.database import get_database_manager
    from ..memory.project_repository import ProjectRepository

    try:
        pid = UUID(str(project_id))
        uid = UUID(str(user_id)) if user_id else None
    except (TypeError, ValueError):
        return False
    if uid is None:
        return False
    manager = get_database_manager()
    session = manager.get_session()
    db = await session if hasattr(session, "__await__") else session
    try:
        return bool(
            await ProjectRepository.has_permission(
                db,
                project_id=pid,
                user_id=uid,
                permission="read",
            )
        )
    finally:
        await db.close()


# This is the model-facing projection; operator inspection retains its DTO.
_TOKEN = re.compile(r"^[A-Za-z0-9_.:@+-]{1,255}$")
_ERROR = re.compile(r"^[a-z][a-z0-9_]*(?::[a-z][a-z0-9_]*)?$")
_ERROR_SECRET = re.compile(r"secret|password|credential|api_key|authorization|bearer", re.I)
_CREDENTIAL = re.compile(r"^(?:sk-|ghp_|gho_|github_pat_|xox[baprs]-|AIza)|secret|password|credential|api[_-]?key", re.I)
_MAX_OUTPUT = 48000
_RUN_FIELDS = ("id", "status", "session_id", "project_id", "task_id", "work_item_id",
               "agent_id", "agent_revision_id", "created_at", "updated_at", "started_at", "ended_at", "error")
_WORK_FIELDS = ("id", "state", "conversation_session_id", "project_id", "task_id",
                "assigned_agent_id", "agent_revision_id", "active_agent_run_id", "root_work_item_id",
                "parent_work_item_id", "created_at", "updated_at", "started_at", "completed_at",
                "cancelled_at", "safe_error_code")
_REF_FIELDS = ("id", "resource_id", "artifact_id", "ref_id", "kind", "type", "hash",
               "resource_hash", "artifact_hash", "ref_hash")


def _token(value: Any, limit: int = 128) -> str | None:
    if not isinstance(value, str) or len(value) > limit:
        return None
    return value if _TOKEN.fullmatch(value) and not _CREDENTIAL.search(value) else None


def _compact_activity(result: dict[str, Any], limit: int) -> dict[str, Any]:
    runs, work = result.get("runs") or [], result.get("work_items") or []
    payload: dict[str, Any] = {"success": True, "agent_id": _token(result.get("agent_id")),
        "runs": [], "work_items": [], "resource_refs": [],
        "counts": {"fetched_runs": len(runs), "fetched_work_items": len(work)},
        "may_have_more": True if len(runs) >= limit or len(work) >= limit else None, "truncated": False}
    ref_index: dict[str, int] = {}
    def add_ref(value: Any) -> int | None:
        if isinstance(value, str):
            ref = _token(value, 255)
        elif isinstance(value, dict):
            ref = {}
            for key in _REF_FIELDS:
                raw = value.get(key)
                if raw is not None:
                    clean = _token(raw, 255)
                    if clean is None:
                        payload["truncated"] = True
                    else:
                        ref[key] = clean
        else:
            return None
        if isinstance(ref, dict) and not any(ref.get(k) for k in ("id", "resource_id", "artifact_id", "ref_id", "hash", "resource_hash", "artifact_hash", "ref_hash")):
            ref = None
        if not ref:
            payload["truncated"] = True
            return None
        key = json.dumps(ref, sort_keys=True, ensure_ascii=False)
        if key in ref_index:
            return ref_index[key]
        if len(ref_index) >= 64:
            payload["truncated"] = True
            return None
        idx = len(payload["resource_refs"])
        payload["resource_refs"].append(ref)
        ref_index[key] = idx
        return idx
    for name, entries, fields in (("runs", runs, _RUN_FIELDS), ("work_items", work, _WORK_FIELDS)):
        for item in entries:
            if not isinstance(item, dict):
                payload["truncated"] = True
                continue
            row = {}
            for key in fields:
                raw = item.get(key)
                if raw is None:
                    continue
                value = _token(raw)
                if key in {"error", "safe_error_code"} and value and (not _ERROR.fullmatch(value) or _ERROR_SECRET.search(value)):
                    value = None
                if value is None:
                    payload["truncated"] = True
                else:
                    row[key] = value
            refs = item.get("resource_refs") or []
            indices = []
            for ref in refs[:64] if isinstance(refs, list) else []:
                index = add_ref(ref)
                if index is not None and index not in indices:
                    indices.append(index)
            if isinstance(refs, list) and len(refs) > 64:
                payload["truncated"] = True
            if indices:
                row["resource_ref_indexes"] = indices
            payload[name].append(row)
            if len(json.dumps(payload, ensure_ascii=True)) > _MAX_OUTPUT - 2048:
                payload[name].pop()
                payload["truncated"] = True
                break
    if len(result.get("resource_refs") or []) > 64:
        payload["truncated"] = True
    for ref in (result.get("resource_refs") or [])[:64]:
        add_ref(ref)
    # Refs added after the last row must also fit the total bound.
    while len(json.dumps(payload, ensure_ascii=True)) > _MAX_OUTPUT - 128:
        payload["truncated"] = True
        if payload["resource_refs"]:
            removed = len(payload["resource_refs"]) - 1
            payload["resource_refs"].pop()
            for row in payload["runs"] + payload["work_items"]:
                if "resource_ref_indexes" in row:
                    row["resource_ref_indexes"] = [i for i in row["resource_ref_indexes"] if i != removed]
        elif payload["work_items"]:
            payload["work_items"].pop()
        elif payload["runs"]:
            payload["runs"].pop()
        else:
            break
    payload["counts"].update(runs=len(payload["runs"]), work_items=len(payload["work_items"]))
    return payload


async def _read_agent_activity(limit: int = 20) -> str:
    from ..services.agent_run_service import AgentRunService
    from ..services.turn_context import get_turn_context

    context = get_turn_context()
    agent_id = str(context.agent_id or "").strip()
    user_id = str(context.user_id or "").strip()
    if not agent_id or not user_id:
        return json.dumps(
            {"success": False, "error": "Agent activity requires a trusted Agent/human turn"},
            ensure_ascii=False,
        )
    safe_limit = max(1, min(int(limit or 20), 50))
    result = await AgentRunService().list_agent_activity(
        agent_id,
        user_id=user_id,
        session_acl=_human_session_acl,
        project_acl=_human_project_acl,
        limit=safe_limit,
    )
    return json.dumps(_compact_activity(result, safe_limit), ensure_ascii=False)


def build_agent_activity_tool() -> ToolDefinition:
    return ToolDefinition(
        name="agent_activity",
        description=(
            "Read bounded status and safe resource references from the current Agent's "
            "permission-checked work/run ledger. Resource reference indexes point into resource_refs. Conversation bodies and tool arguments are excluded."
        ),
        function=_read_agent_activity,
        parameters=[
            ToolParam(
                name="limit",
                type="integer",
                required=False,
                default=20,
                description="Maximum number of bounded activity entries.",
            )
        ],
        is_async=True,
        risk="low",
        side_effect="none",
        requires_approval=False,
        supports_parallel=False,
        owner="agent_activity",
    )


__all__ = ["build_agent_activity_tool"]
