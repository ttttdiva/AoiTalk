"""Transactional source matching for user automation definitions."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.memory.models.automation_platform import AutomationDefinition
from src.memory.models.conversations import ConversationMessage, ConversationSession


async def read_chat_source(session: AsyncSession, owner: str, context: dict):
    from src.services.agent_automation_events import is_automation_generated

    message = await session.get(ConversationMessage, UUID(context["message_id"]))
    if (message is None or message.deleted_at or not message.is_active_branch
            or message.role != "user" or message.sender_type not in {"user", "human"}
            or message.sender_id != owner or is_automation_generated(message.message_metadata)):
        return None
    conversation = await session.get(ConversationSession, message.session_id)
    if (conversation is None or conversation.deleted_at or conversation.app_id
            or str(conversation.user_id) != owner or str(conversation.id) != context.get("conversation_id")
            or str(conversation.project_id or "") != str(context.get("project_id") or "")):
        return None
    return message, conversation


async def _definitions(session: AsyncSession, owners: set[str]):
    return (await session.scalars(select(AutomationDefinition).where(
        AutomationDefinition.owner_user_id.in_(owners),
        AutomationDefinition.trigger_kind == "event",
        AutomationDefinition.enabled.is_(True),
        AutomationDefinition.deleted_at.is_(None),
        AutomationDefinition.system_key.is_(None),
    ).order_by(AutomationDefinition.id).with_for_update())).all()


async def _enqueue_match(session: AsyncSession, definition: AutomationDefinition, event_type: str, event_id: str,
                         project_id: Any, occurred_at: datetime | None, data: dict[str, Any], key: str) -> bool:
    spec = definition.spec or {}
    trigger = spec.get("trigger") or {}
    if trigger.get("event_type") != event_type:
        return False
    if occurred_at is not None:
        cursor = definition.source_cursor or {}
        try:
            activation = datetime.fromisoformat(cursor["activation_at"]) if cursor.get("activation_at") else definition.created_at
        except (TypeError, ValueError):
            return False
        if activation and occurred_at < activation:
            return False
    if spec.get("project_id") and str(spec["project_id"]) != str(project_id or ""):
        return False
    filters = trigger.get("filters") or {}
    if not isinstance(filters, dict) or any(data.get(k) != v for k, v in filters.items()):
        return False

    from .service import enqueue_run

    await enqueue_run(session, definition, key, "event", context={
        "event_type": event_type, "event_id": str(event_id),
        "project_id": str(project_id) if project_id else None, **data,
    })
    return True


async def enqueue_event(
    session: AsyncSession, event_type: str, event_id: str, *,
    owner_user_id: str | None, project_id: Any = None,
    payload: dict[str, Any] | None = None, occurred_at: datetime | None = None,
) -> int:
    """Match owner-scoped definitions and enqueue in the source transaction.

    Callers supply canonical, trusted scope and a stable source identity. Neither
    incoming payload nor filters grant authority. No historical replay occurs.
    """
    if not owner_user_id or not event_id:
        return 0
    rows = await _definitions(session, {str(owner_user_id)})
    data = dict(payload or {})
    count = 0
    for definition in rows:
        if await _enqueue_match(session, definition, event_type, event_id, project_id, occurred_at, data, f"{event_type}:{event_id}"):
            count += 1
    return count


async def record_card_event(session: AsyncSession, card: Any) -> None:
    """Publish the start and the end of a card without feeding an automation's own cards back."""
    event = {"running": "card.started", "done": "card.completed", "failed": "card.failed"}.get(card.status)
    if event is None or card.source == "automation":
        return
    when = card.started_at if card.status == "running" else card.finished_at
    await enqueue_event(session, event, f"{card.id}:{card.status}:{card.attempts}", owner_user_id=str(card.owner_id),
                        project_id=card.project_id, occurred_at=when, payload={"card_id": str(card.id), "status": card.status})


async def poll_task_events(session: AsyncSession, *, page_size: int = 100) -> int:
    """Fan out committed source facts and remove them in the same transaction.

    Rows are locked before definitions, which are then locked in UUID order.
    Deletion is safe only after all matching durable runs have been inserted.
    A rollback retains the outbox rows. This also bounds storage when idle.
    """
    from src.memory.models.automation_platform import AutomationSourceOutbox

    rows = (await session.scalars(select(AutomationSourceOutbox)
        .order_by(AutomationSourceOutbox.id)
        .with_for_update(skip_locked=True).limit(max(1, min(page_size, 500))))).all()
    if not rows:
        return 0
    owners = {row.owner_user_id for row in rows}
    definitions = await _definitions(session, owners)
    for row in rows:
        data = ({"task_id": str(row.entity_id), "activity_type": row.detail}
                if row.event_type == "task.changed"
                else {"project_id": str(row.entity_id), "change": row.detail})
        for definition in definitions:
            if definition.owner_user_id != row.owner_user_id:
                continue
            await _enqueue_match(session, definition, row.event_type, str(row.id), row.project_id,
                                 row.occurred_at, data, f"outbox:{row.id}")
        await session.delete(row)
    return len(rows)
