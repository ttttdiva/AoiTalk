"""Dedicated tool surface for authoritative Scoped Memory mutations."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from ..core import tool


def _actor_and_context() -> tuple[str, dict[str, Any]]:
    from ...services.turn_context import get_turn_context

    current = get_turn_context()
    if not current.user_id:
        raise PermissionError("authenticated turn context is required for memory tools")
    context = {
        "user_id": current.user_id,
        "project_id": current.project_id,
        "session_id": current.session_id,
        "task_id": current.task_id,
        "message_id": current.message_id,
        "client_message_id": current.client_message_id,
        "tool_call_id": current.tool_call_id,
    }
    # Keep the authenticated human as the memory actor.  Agent identity is
    # additive opaque lineage from the trusted server binding and never a
    # replacement principal or a prompt/model snapshot.
    binding = getattr(current, "agent_execution_binding", None)
    if binding is not None:
        agent_id = str(
            getattr(current, "agent_id", None)
            or getattr(binding, "agent_id", "")
            or ""
        ).strip()
        revision_id = str(
            getattr(current, "agent_revision_id", None)
            or getattr(binding, "agent_revision_id", "")
            or ""
        ).strip()
        if agent_id:
            context["agent_id"] = agent_id
        if revision_id:
            context["agent_revision_id"] = revision_id
        try:
            from ...services.agent_run_service import get_current_agent_run_id

            run_id = str(get_current_agent_run_id() or "").strip()
        except Exception:
            run_id = ""
        if run_id:
            context["agent_run_id"] = run_id
    return str(current.user_id), context


def _agent_retrieval_scope(context: dict[str, Any], scope: str) -> dict[str, Any] | None:
    """Return a narrow shared-memory filter for an active Agent turn."""

    from ...services.turn_context import get_turn_context, is_owner_root_memory_turn

    current = get_turn_context()
    if getattr(current, "agent_execution_binding", None) is None:
        return None
    scope_key = str(scope or "").strip().casefold()
    if scope_key in {"user", "global"} and is_owner_root_memory_turn(current):
        return None
    return {
        "allowed_scope_types": (scope_key,),
        "project_id": context.get("project_id"),
        "task_id": context.get("task_id") if scope_key == "task" else None,
        "session_id": context.get("session_id") if scope_key == "session" else None,
    }


def _agent_execution_metadata(context: dict[str, Any]) -> dict[str, str]:
    return {
        key: str(context[key])
        for key in ("agent_id", "agent_revision_id", "agent_run_id")
        if context.get(key) not in (None, "")
    }


def _json_object(value: str) -> dict[str, Any]:
    if not str(value or "").strip():
        return {}
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("value must be a JSON object")
    return parsed


def _json_refs(value: str) -> list[dict[str, Any]]:
    parsed = json.loads(str(value or ""))
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list) and all(isinstance(item, dict) for item in parsed):
        return [dict(item) for item in parsed]
    raise ValueError("evidence_json must be a JSON object or an array of objects")


@tool
async def memory_search(
    scope: str,
    query: str,
    project_id: str = "",
    task_id: str = "",
    limit: int = 10,
    mode: str = "hybrid",
) -> dict[str, Any]:
    """Search durable facts and preferences in an authorized memory scope.

    Default hybrid mode uses semantic and lexical recall. Use mode="text"
    for exact terms or a fast lexical-only retry. semantic_status reports
    whether the existing semantic index was available.

    Use when missing user-specific facts or prior decisions would change the
    answer, even without an explicit memory search request. Choose the
    appropriate scope (normally user for personal memory, project for
    project-specific facts); do not substitute memory for current source data.
    Recall known storage locations, directory organization, aliases, device
    roles and commonly used tools before repeating a broad discovery search.
    Verify the live path or configuration if its current state matters.
    """
    from ...services.scoped_memory_service import ScopedMemoryService
    from ...services.turn_context import get_turn_context, is_project_context_enabled

    actor, context = _actor_and_context()
    scope_key = str(scope or "").strip().casefold()
    implicit_project = context.get("project_id") if is_project_context_enabled(get_turn_context()) else None
    implicit_task = context.get("task_id") if scope_key == "task" else None
    args = dict(
        actor_id=actor,
        query=query,
        project_id=project_id or implicit_project,
        task_id=task_id or implicit_task,
        session_id=context.get("session_id"),
        limit=limit,
        scope_type=scope_key,
        retrieval_scope=_agent_retrieval_scope(context, scope_key),
    )
    service = ScopedMemoryService()
    if mode == "text":
        rows = await service.search(**args)
        return {"success": True, "memories": rows, "count": len(rows)}
    if mode != "hybrid":
        raise ValueError('mode must be "hybrid" or "text"')
    result = await service.search_hybrid(**args)
    return {"success": True, **result, "count": len(result["memories"])}


@tool
async def memory_get(memory_id: str) -> dict[str, Any]:
    """Read one memory, including evidence, trust, status, and lineage identifiers."""
    from ...services.scoped_memory_service import ScopedMemoryService

    actor, _ = _actor_and_context()
    return {"success": True, "memory": await ScopedMemoryService().get_memory(memory_id, actor_id=actor)}


async def _current_user_evidence(actor: str, context: dict[str, Any]):
    """Only a live, authenticated user's persisted message can be implicit evidence."""
    from ...memory.database import get_db_session
    from ...memory.models import ConversationMessage, ConversationSession
    from ...services.privacy_masking_projection import is_privacy_masking_source

    try:
        message_id = UUID(str(context.get("message_id")))
        session_id = UUID(str(context.get("session_id")))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("current persisted user message is unavailable; explicit evidence required") from exc
    async with await get_db_session() as db:
        message = await db.get(ConversationMessage, message_id)
        session = await db.get(ConversationSession, session_id)
        if (
            message is None or session is None
            or message.session_id != session_id
            or message.role != "user"
            or str(message.sender_type or "") not in ("", "user")
            or str(message.sender_id or "") != str(actor)
            or message.deleted_at is not None or session.deleted_at is not None
            or str(session.user_id) != str(actor)
            or is_privacy_masking_source(message)
        ):
            raise PermissionError("current message is not authorized durable user evidence")
        return str(message_id), str(session_id), str(message.content or ""), (
            str(session.project_id) if session.project_id else None
        )


@tool
async def memory_upsert(
    content: str,
    scope: str,
    scope_id: str = "",
    memory_type: str = "fact",
    evidence_json: str = "",
    evidence_span_json: str = "",
    reason: str = "",
    idempotency_key: str = "",
    expected_revision: int = 0,
    title: str = "",
    importance: int = 5,
    pin: bool = False,
    capture_mode: str = "",
    personal_fact_json: str = "",
    personal_fact_quote: str = "",
) -> dict[str, Any]:
    """Create or deduplicate durable memory through the scoped pipeline.

    Use for explicit requests to remember and clear, enduring user-stated
    facts or preferences if authorized and not already saved. Never save
    transient, secret, or inferred facts automatically. For a fact stated in
    the current user message, omit evidence_json, evidence_span_json, scope_id
    and idempotency_key; the server resolves and validates the evidence.
    Use capture_mode="explicit" only when the user directly requests saving;
    otherwise automatic capture respects the user's auto-memory setting.
    Prior-message evidence must be supplied explicitly, never invented.
    For enduring practical reference facts, use a concise title and self-contained
    content: preserve exact identifiers/paths, purpose, aliases, hierarchy and
    actual organization where user-stated. Keep related details together and
    independently changing subjects separate. Use fact for stable locations;
    importance 7–8 can suit frequently reused facts, but do not pin by default.
    Distinguish facts and preferences about the user and their environment from
    directives governing agent operations, reusable procedures, or project
    specifications. Do not proactively capture the latter as personal reference
    facts; use the existing instruction, Skill, and Project mechanisms.
    Do not capture hypothetical examples or unconfirmed paths as facts.
    For explicit personal measurements, clothing sizes, preferences, possessions,
    and other owner-stated personal facts, prefer memory_type="fact", scope="user",
    personal_fact_json with category, field, value (all strings), optional
    observed_on (YYYY-MM-DD), and personal_fact_quote quoting the exact current
    user statement. Value/date must appear literally in that quote. Search user
    memory first for the same category/field. For an update, reuse that identity
    and pass its current version as expected_revision. Zero means create only.
    Do not infer measurements from appearance or register examples, uncertain
    OCR, other people's facts, or sensitive identifiers.
    Never use Docs tools for personal memory or claim success before the result.
    """
    from ...services.scoped_memory_service import ScopedMemoryService
    from ...services.memory_fact_hooks import (
        PERSONAL_FACT, normalize_personal_fact, validate_personal_fact_evidence,
    )
    from ...services.turn_context import get_turn_context, is_owner_root_memory_turn

    actor, context = _actor_and_context()
    scope_key = str(scope or "").strip().casefold()
    personal_fact = None
    if personal_fact_json.strip() or personal_fact_quote.strip():
        current = get_turn_context()
        if (
            scope_key != "user" or memory_type != "fact" or evidence_json.strip()
            or context.get("project_id") or context.get("task_id")
            or (getattr(current, "agent_execution_binding", None) is not None
                and not is_owner_root_memory_turn(current))
        ):
            raise PermissionError("personal fact capture requires the owner's personal chat")
        personal_fact = normalize_personal_fact(_json_object(personal_fact_json))
    if capture_mode not in ("", "explicit", "automatic"):
        raise ValueError("invalid capture_mode")
    project_id = (scope_id or context.get("project_id")) if scope_key == "project" else None
    task_id = (scope_id or context.get("task_id")) if scope_key == "task" else None
    session_id = (scope_id or context.get("session_id")) if scope_key == "session" else None
    agent_scope = _agent_retrieval_scope(context, scope_key)
    service = ScopedMemoryService()
    provenance = {}
    if evidence_json.strip():
        # Preserve the explicit evidence contract for existing callers.
        evidence = _json_refs(evidence_json)
        if not evidence or not reason.strip() or not idempotency_key.strip():
            raise ValueError("explicit evidence requires evidence, reason and idempotency_key")
        if capture_mode == "automatic":
            raise ValueError("automatic capture requires the current user message")
        evidence_span = _json_object(evidence_span_json)
    else:
        if evidence_span_json.strip():
            raise ValueError("evidence_span_json requires explicit evidence_json")
        message_id, source_session, source_text, source_project = await _current_user_evidence(actor, context)
        if scope_key == "project" and (
            not project_id or str(project_id) != source_project
        ):
            raise PermissionError("current message is outside the target Project")
        if scope_key == "session" and str(session_id) != source_session:
            raise PermissionError("current message is outside the target session")
        if scope_key == "task" and str(task_id) != str(context.get("task_id")):
            raise PermissionError("current message is outside the target task")
        if scope_key not in ("user", "global", "project", "task", "session"):
            raise ValueError("invalid memory scope")
        if scope_key in ("user", "global") and scope_id and scope_id != (
            actor if scope_key == "user" else "global"
        ):
            raise PermissionError("current message must use the canonical personal scope")
        if capture_mode != "explicit":
            settings = await service.get_settings(actor_id=actor, project_id=project_id)
            setting = "project_auto_enabled" if project_id else "user_auto_enabled"
            if settings.get(setting) is not True:
                return {"success": False, "reason": "automatic_memory_disabled"}
        evidence = [{"type": "conversation_message", "id": message_id,
                     "message_id": message_id, "evidence_identity": f"chat:{message_id}"}]
        evidence_span = {"message_id": message_id}
        if personal_fact is not None:
            validate_personal_fact_evidence(personal_fact, quote=personal_fact_quote, source=source_text)
            evidence_span["personal_fact_quote"] = personal_fact_quote
        digest_material = [message_id, scope_key, scope_id or project_id or task_id or session_id or actor,
                           memory_type, content.strip()]
        if personal_fact is not None:
            digest_material.append(personal_fact)
        digest = hashlib.sha256(
            json.dumps(digest_material, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        idempotency_key = idempotency_key or f"current-chat:{digest}"
        reason = reason or "durable user-stated information from current message"
        provenance = {"source_session_id": source_session, "source_message_id": message_id,
                      "source_user_input": source_text}
    automatic = not evidence_json.strip() and capture_mode != "explicit"
    if personal_fact is None and expected_revision > 0:
        existing = await ScopedMemoryService().search(
            actor_id=actor,
            query=content,
            project_id=project_id,
            task_id=task_id,
            session_id=session_id,
            limit=5,
            retrieval_scope=agent_scope,
        )
        same_scope = next(
            (item for item in existing if item.get("scope_type") == scope), None
        )
        if same_scope and int(same_scope.get("version") or 1) != expected_revision:
            raise ValueError("memory revision changed; use memory_update with the latest revision")
    result = await service.upsert_memory(
        actor_id=actor,
        content=content,
        scope_type=scope_key,
        scope_id=scope_id or None,
        project_id=project_id,
        task_id=task_id,
        session_id=session_id,
        memory_type=memory_type,
        title=title or None,
        **({
            "structured_data": {PERSONAL_FACT: personal_fact},
            "expected_personal_revision": expected_revision,
        } if personal_fact is not None else {}),
        source_type=("learning_capture_model" if automatic else
                     "agent_tool_current_chat" if provenance else "agent_tool"),
        evidence_refs=evidence,
        evidence_span=evidence_span,
        importance=importance,
        is_pinned=pin,
        status="active",
        turn_context=context,
        projection_metadata={
            "reason": reason,
            **(
                {"agent_execution": _agent_execution_metadata(context)}
                if _agent_execution_metadata(context)
                else {}
            ),
        },
        idempotency_key=idempotency_key,
        **provenance,
    )
    if isinstance(result.get("memory"), dict) and result["memory"].get("status") != "active":
        return {**result, "success": False, "reason": "memory_not_active"}
    return result


@tool
async def memory_update(
    memory_id: str,
    expected_version: int,
    changes_json: str,
) -> dict[str, Any]:
    """Update memory with mandatory optimistic-lock version and retained lineage."""
    from ...services.scoped_memory_service import ScopedMemoryService

    actor, context = _actor_and_context()
    return await ScopedMemoryService().update_memory(
        memory_id,
        actor_id=actor,
        changes=_json_object(changes_json),
        expected_version=expected_version,
        turn_context=context,
    )


@tool
async def memory_forget(
    memory_id: str,
    expected_version: int,
    reason: str = "explicit_forget",
) -> dict[str, Any]:
    """Soft-forget one memory. This does not hard-delete history."""
    from ...services.scoped_memory_service import ScopedMemoryService

    actor, context = _actor_and_context()
    return await ScopedMemoryService().forget_memory(
        memory_id,
        actor_id=actor,
        expected_version=expected_version,
        reason=reason,
        turn_context=context,
    )


@tool
async def memory_move_scope(
    memory_id: str,
    expected_version: int,
    target_scope: str,
    target_scope_id: str,
    reason: str,
) -> dict[str, Any]:
    """Move memory to the current user, project, or session scope with lineage."""
    from ...services.scoped_memory_service import ScopedMemoryService

    actor, context = _actor_and_context()
    target_scope_key = str(target_scope or "").strip().casefold()
    return await ScopedMemoryService().move_scope(
        memory_id,
        actor_id=actor,
        expected_version=expected_version,
        scope_type=target_scope_key,
        scope_id=target_scope_id or None,
        project_id=(target_scope_id or context.get("project_id")) if target_scope_key == "project" else None,
        task_id=(target_scope_id or context.get("task_id")) if target_scope_key == "task" else None,
        session_id=(target_scope_id or context.get("session_id")) if target_scope_key == "session" else None,
        reason=reason,
        turn_context=context,
    )


@tool
async def memory_promote_to_project_information(
    memory_id: str,
    expected_version: int,
    target_section: str,
    source_refs_json: str,
) -> dict[str, Any]:
    """Explicitly promote a project memory to canonical Project Information Docs."""
    from ...services.scoped_memory_service import ScopedMemoryService

    actor, _ = _actor_and_context()
    source_refs = _json_refs(source_refs_json)
    return await ScopedMemoryService().promote_to_project_information(
        memory_id,
        actor_id=actor,
        expected_version=expected_version,
        target_section=target_section,
        source_refs=source_refs,
    )


@tool
async def memory_explain(memory_id: str) -> dict[str, Any]:
    """Explain memory scope, evidence, trust, dedupe identity, and lineage."""
    from ...services.scoped_memory_service import ScopedMemoryService

    actor, _ = _actor_and_context()
    return {"success": True, **(await ScopedMemoryService().explain(memory_id, actor_id=actor))}


SCOPED_MEMORY_TOOLS = [
    memory_search,
    memory_get,
    memory_upsert,
    memory_update,
    memory_forget,
    memory_move_scope,
    memory_promote_to_project_information,
    memory_explain,
]


__all__ = ["SCOPED_MEMORY_TOOLS"]
