"""Authenticated owner-only normal-chat tool for personal clip intake cross-search.

Wraps ``src.services.personal_clip_intake.search_bridge.cross_search`` as a
read-only chat tool so the authenticated owner can look up people, receipts,
and imported files with destination and original links.
"""
from __future__ import annotations

import inspect
from typing import Any
from uuid import UUID

from ..features import Features
from ..memory.database import get_database_manager
from ..services.personal_clip_intake.search_bridge import cross_search
from ..services.turn_context import get_turn_context, is_owner_chat_turn
from .core import ToolDefinition, ToolParam

_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100


def personal_intake_tools_enabled() -> bool:
    return not Features.is_enterprise()


def _require_owner_turn() -> tuple[Any, UUID, UUID]:
    if not personal_intake_tools_enabled():
        raise PermissionError("personal_intake_access_denied")
    turn = get_turn_context()
    if (
        not turn.user_id
        or not turn.session_id
        or not is_owner_chat_turn(turn)
        or turn.project_id
        or turn.task_id
        or turn.suppress_automatic_context
    ):
        raise PermissionError("personal_intake_access_denied")
    try:
        actor = UUID(str(turn.user_id))
        session_id = UUID(str(turn.session_id))
    except (ValueError, TypeError, AttributeError):
        raise PermissionError("personal_intake_access_denied") from None
    return turn, actor, session_id


def _normalize_limit(limit: int | None) -> int:
    if limit is None:
        return _DEFAULT_LIMIT
    if isinstance(limit, bool):
        raise ValueError("invalid_limit")
    try:
        parsed = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_limit") from exc
    return max(1, min(parsed, _MAX_LIMIT))


def _project_hit(hit: dict[str, Any]) -> dict[str, Any]:
    destination_url = str(hit.get("destination_url") or hit.get("url") or "")
    original_url = str(hit.get("original_url") or hit.get("original_link") or "")
    return {
        "kind": str(hit.get("kind") or ""),
        "title": str(hit.get("title") or ""),
        "snippet": str(hit.get("snippet") or ""),
        "destination_url": destination_url,
        "original_url": original_url,
    }


async def _require_owner_desk_attempt(turn: Any, actor: UUID, session_id: UUID) -> None:
    """Allow a live owner CLI/Web conversation attempt (engine='desk') via the Attempt bridge.

    Rejects kanban cards, other users' conversations, finished turns, and project/task-scoped turns.
    """
    if not (turn.job_id and turn.attempt_id and turn.agent_id and turn.agent_revision_id):
        raise PermissionError("personal_intake_access_denied")
    try:
        job_uuid = UUID(str(turn.job_id))
    except (ValueError, TypeError, AttributeError):
        raise PermissionError("personal_intake_access_denied") from None
    if job_uuid != session_id:
        raise PermissionError("personal_intake_access_denied")

    from ..memory.models import KanbanCard
    from ..services.kanban_attempts import active_attempt

    raw_session = get_database_manager().get_session()
    session = await raw_session if inspect.isawaitable(raw_session) else raw_session
    try:
        active = await active_attempt(
            session,
            card_id=turn.job_id,
            attempt_id=turn.attempt_id,
            agent_id=turn.agent_id,
            revision_id=turn.agent_revision_id,
            owner_id=actor,
        )
        if (
            active is None
            or (active.run.run_metadata or {}).get("engine") != "desk"
            or getattr(active.card, "project_id", None) is not None
            or active.card.id != session_id
            or await session.get(KanbanCard, active.card.id) is not None
        ):
            raise PermissionError("personal_intake_access_denied")
    finally:
        await session.close()


async def _require_owner_turn_async() -> tuple[Any, UUID, UUID]:
    if not personal_intake_tools_enabled():
        raise PermissionError("personal_intake_access_denied")
    turn = get_turn_context()
    if not turn.user_id or not turn.session_id or turn.project_id or turn.task_id:
        raise PermissionError("personal_intake_access_denied")
    try:
        actor = UUID(str(turn.user_id))
        session_id = UUID(str(turn.session_id))
    except (ValueError, TypeError, AttributeError):
        raise PermissionError("personal_intake_access_denied") from None
    if is_owner_chat_turn(turn) and not turn.suppress_automatic_context:
        return turn, actor, session_id
    await _require_owner_desk_attempt(turn, actor, session_id)
    return turn, actor, session_id


async def _personal_intake_search(
    query: str,
    limit: int = _DEFAULT_LIMIT,
) -> dict[str, Any]:
    _turn, actor, _session_id = await _require_owner_turn_async()
    cleaned_query = str(query or "").strip()
    effective_limit = _normalize_limit(limit)
    if not cleaned_query:
        return {
            "query": "",
            "count": 0,
            "items": [],
            "unavailable": [],
        }

    db = get_database_manager()
    raw = await cross_search(
        lambda: db.get_session(),
        actor,
        cleaned_query,
        limit=effective_limit,
    )
    raw_results = raw.get("results") if isinstance(raw, dict) else []
    items = [
        _project_hit(hit)
        for hit in (raw_results or [])
        if isinstance(hit, dict)
    ]
    unavailable = list(raw.get("unavailable") or []) if isinstance(raw, dict) else []
    return {
        "query": cleaned_query,
        "count": len(items),
        "items": items,
        "unavailable": unavailable,
    }


def build_personal_intake_tools() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name="personal_intake_search",
            description=(
                "知り合いの会社・連絡先・好み、レシートや領収書、取り込んだファイルを探す。"
                "種類・題名・抜粋・保存先リンク・原本リンクを返す。"
            ),
            function=_personal_intake_search,
            parameters=[
                ToolParam(
                    "query",
                    "string",
                    "検索語（人名・会社名・店名・品目・日付など）。",
                ),
                ToolParam(
                    "limit",
                    "integer",
                    "返す最大件数（1〜100、既定20）。",
                    required=False,
                    default=_DEFAULT_LIMIT,
                ),
            ],
            is_async=True,
            owner="personal_intake",
            side_effect="none",
            risk="low",
            supports_parallel=True,
        ),
    ]
