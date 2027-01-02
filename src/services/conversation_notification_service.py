"""Conversation message notifications and per-session mutes (Task b1735021 §4).

A human message saved in a shared conversation creates one in-app
``NotificationDelivery`` (``notification_type="conversation_message"``) per
recipient participant, reusing the existing task-notification worker and
notification list API. No new delivery infrastructure is introduced.

Recipient rules (contract §4):

- the sender never receives a notification for their own message;
- users who muted the session receive none;
- users who lost session access receive none;
- users connected over WebSocket still get a row, so the unread badge and
  the notification list stay consistent.

Push safety: the existing worker sends ``notification.message`` as the Web
Push body, so the message body is never stored in the delivery row at all.
``title`` carries only the sender display name and the session title, and
``payload`` carries only ``session_id`` / ``message_id`` (plus those two
display fields) so a client with session access can open the message itself.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.conversation_repository import ConversationRepository
from ..memory.models.conversations import ConversationMessage, ConversationSession
from ..memory.models.notifications import (
    ConversationNotificationMute,
    NotificationDelivery,
)
from .task_management.notifications import (
    _insert_notification_if_missing,
    send_web_push_to_user,
)

logger = logging.getLogger(__name__)

NOTIFICATION_TYPE_CONVERSATION_MESSAGE = "conversation_message"
NOTIFICATION_KIND_PERSON = "person"
NOTIFICATION_KIND_REPLY = "reply"

# The Web Push body is ``NotificationDelivery.message`` verbatim, so this
# text must stay free of message content. The sender and session are named
# in the title instead (contract §4 allows those two fields in a push).
CONVERSATION_MESSAGE_TEXT = "新しいメッセージが届きました"

_MAX_TITLE_LENGTH = 255
_MAX_PREVIEW_LENGTH = 200
_IMAGE_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".heic", ".heif", ".avif"}
)


def conversation_message_dedupe_key(message_id: UUID, recipient_user_id: UUID) -> str:
    """Stable idempotency key: one row per message per recipient."""

    return f"conversation_message:{message_id}:user:{recipient_user_id}"


def build_conversation_message_title(
    sender_display_name: str | None, session_title: str | None
) -> str:
    """Push-safe title: sender display name and session title only."""

    sender = (sender_display_name or "").strip() or "誰か"
    title = (session_title or "").strip()
    text = f"{sender} — {title}" if title else sender
    return text[:_MAX_TITLE_LENGTH]


def _attachment_name(item: Any) -> str:
    if isinstance(item, Mapping):
        for key in ("name", "filename", "original_name", "title"):
            value = str(item.get(key) or "").strip()
            if value:
                return value
        raw_path = str(item.get("path") or item.get("url") or "").strip()
        if raw_path:
            return Path(raw_path.split("?", 1)[0]).name
    elif isinstance(item, str) and item.strip():
        return Path(item.strip().split("?", 1)[0]).name
    return ""


def _is_image_attachment(item: Any) -> bool:
    if isinstance(item, Mapping):
        for key in ("mime_type", "content_type", "media_type", "type", "kind"):
            value = str(item.get(key) or "").strip().lower()
            if value.startswith("image/") or value == "image":
                return True
    name = _attachment_name(item)
    return bool(name and Path(name).suffix.lower() in _IMAGE_EXTENSIONS)


def build_conversation_message_preview(
    content: str | None = None,
    attachments: list[Any] | None = None,
) -> str:
    """Short preview text for ``chat.notify`` and inbox payload."""

    text = str(content or "").strip()
    if text:
        return text[:_MAX_PREVIEW_LENGTH]
    items = [item for item in (attachments or []) if item]
    if not items:
        return ""
    image_count = sum(1 for item in items if _is_image_attachment(item))
    if image_count == len(items):
        return "画像を送りました" if image_count == 1 else f"画像を{image_count}枚送りました"
    for item in items:
        if not _is_image_attachment(item):
            name = _attachment_name(item)
            if name:
                return name[:_MAX_PREVIEW_LENGTH]
    return "ファイルを送りました"


def conversation_message_payload(
    *,
    session_id: UUID,
    message_id: UUID,
    sender_display_name: str,
    session_title: str,
    text: str = "",
    kind: str = NOTIFICATION_KIND_PERSON,
) -> dict[str, Any]:
    """Client routing payload for conversation notifications."""

    return {
        "kind": kind,
        "session_id": str(session_id),
        "message_id": str(message_id),
        "sender_display_name": sender_display_name,
        "session_title": session_title,
        "text": str(text or "")[:_MAX_PREVIEW_LENGTH],
    }


async def is_conversation_muted(
    session: AsyncSession, *, session_id: UUID | str, user_id: str
) -> bool:
    """Return whether ``user_id`` muted notifications for ``session_id``."""

    result = await session.execute(
        select(ConversationNotificationMute.id).where(
            ConversationNotificationMute.session_id == UUID(str(session_id)),
            ConversationNotificationMute.user_id == str(user_id),
        )
    )
    return result.scalar_one_or_none() is not None


async def set_conversation_muted(
    session: AsyncSession,
    *,
    session_id: UUID | str,
    user_id: str,
    muted: bool,
    commit: bool = False,
) -> bool:
    """Set (or clear) a per-session mute. Returns the resulting state."""

    session_uuid = UUID(str(session_id))
    user_text = str(user_id)
    if muted:
        existing = await session.execute(
            select(ConversationNotificationMute.id).where(
                ConversationNotificationMute.session_id == session_uuid,
                ConversationNotificationMute.user_id == user_text,
            )
        )
        if existing.scalar_one_or_none() is None:
            session.add(
                ConversationNotificationMute(user_id=user_text, session_id=session_uuid)
            )
            await session.flush()
    else:
        await session.execute(
            delete(ConversationNotificationMute).where(
                ConversationNotificationMute.session_id == session_uuid,
                ConversationNotificationMute.user_id == user_text,
            )
        )
    if commit:
        await session.commit()
    return bool(muted)


async def _muted_user_ids(session: AsyncSession, *, session_id: UUID) -> set[str]:
    result = await session.execute(
        select(ConversationNotificationMute.user_id).where(
            ConversationNotificationMute.session_id == session_id
        )
    )
    return {str(row) for row in result.scalars().all()}


def _coerce_uuid(value: Any, field_name: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field_name}: {value!r}") from exc


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return (
        value.astimezone(timezone.utc).replace(tzinfo=None)
        if value.tzinfo is not None
        else value
    )


async def mark_conversation_notifications_read(
    session: AsyncSession,
    *,
    session_id: UUID | str,
    user_id: str,
    read_at: datetime | None = None,
    commit: bool = False,
) -> int:
    """Mark unread ``conversation_message`` inbox rows for one session as read.

    Only rows owned by ``user_id`` whose payload targets ``session_id`` and
    that were created at or before ``read_at`` (when supplied) are updated, so
    messages arriving after the read fence stay unread.
    """

    try:
        session_uuid = _coerce_uuid(session_id, "session_id")
        recipient_uuid = _coerce_uuid(user_id, "user_id")
    except ValueError:
        return 0

    session_key = str(session_uuid)
    fence = _naive_utc(read_at)
    mark_time = fence or datetime.utcnow()
    rows = (
        await session.execute(
            select(NotificationDelivery).where(
                NotificationDelivery.user_id == recipient_uuid,
                NotificationDelivery.channel == "in_app",
                NotificationDelivery.notification_type == NOTIFICATION_TYPE_CONVERSATION_MESSAGE,
                NotificationDelivery.read_at.is_(None),
                NotificationDelivery.status != "cancelled",
            )
        )
    ).scalars().all()
    updated = 0
    for row in rows:
        payload = row.payload if isinstance(row.payload, Mapping) else {}
        if str(payload.get("session_id") or "") != session_key:
            continue
        created_at = _naive_utc(getattr(row, "created_at", None))
        if fence is not None and created_at is not None and created_at > fence:
            continue
        row.read_at = mark_time
        row.status = "read"
        row.updated_at = mark_time
        updated += 1
    if updated and commit:
        await session.commit()
    elif updated:
        await session.flush()
    return updated


async def notify_conversation_human_message(
    session: AsyncSession,
    *,
    session_id: UUID | str,
    message_id: UUID | str,
    sender_user_id: str,
    sender_display_name: str | None = None,
    session_title: str | None = None,
    content: str | None = None,
    attachments: list[Any] | None = None,
    now: datetime | None = None,
    commit: bool = False,
) -> list[NotificationDelivery]:
    """Create ``conversation_message`` notifications for one human message.

    Callers pass the already-persisted message identity; this function only
    decides recipients and inserts the inbox rows. It never touches message
    history, WebSocket delivery, or sync, and it never raises for a session
    that cannot carry notifications (unknown/deleted session): that case
    returns ``[]`` and logs, so a human send is never failed by notification
    handling. A session without a project still creates in-app rows with a
    NULL ``project_id`` (migration 20261107_0002_notif_proj_null).
    """

    session_uuid = _coerce_uuid(session_id, "session_id")
    message_uuid = _coerce_uuid(message_id, "message_id")
    sender_text = str(sender_user_id)

    conversation = (
        await session.execute(
            select(ConversationSession).where(
                ConversationSession.id == session_uuid,
                ConversationSession.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        logger.info(
            "conversation_message notification skipped: session %s not found",
            session_uuid,
        )
        return []

    # A project-less session still carries in-app rows (project_id NULL);
    # the inbox list outer-joins Project.
    project_id = getattr(conversation, "project_id", None)

    resolved_title = (session_title or "").strip() or str(
        getattr(conversation, "title", "") or ""
    ).strip()
    repository = ConversationRepository(session)
    participants = await repository.get_session_participants(str(session_uuid))
    muted_ids = await _muted_user_ids(session, session_id=session_uuid)

    sender_name = (sender_display_name or "").strip()
    if not sender_name:
        for participant in participants:
            if (
                getattr(participant, "participant_type", None) == "user"
                and str(getattr(participant, "participant_id", "")) == sender_text
            ):
                sender_name = str(getattr(participant, "display_name", "") or "")
                break
    sender_name = sender_name.strip() or sender_text

    if content is None and attachments is None:
        message_row = (
            await session.execute(
                select(ConversationMessage).where(ConversationMessage.id == message_uuid)
            )
        ).scalar_one_or_none()
        if message_row is not None:
            content = getattr(message_row, "content", None)
            metadata = getattr(message_row, "message_metadata", None)
            if isinstance(metadata, Mapping) and isinstance(metadata.get("attachments"), list):
                attachments = metadata["attachments"]
    preview_text = build_conversation_message_preview(content=content, attachments=attachments)

    title = build_conversation_message_title(sender_name, resolved_title)
    scheduled_for = now or datetime.utcnow()
    deliveries: list[NotificationDelivery] = []

    for participant in participants:
        if getattr(participant, "participant_type", None) != "user":
            continue
        participant_id = str(getattr(participant, "participant_id", "") or "")
        if not participant_id or participant_id == sender_text:
            continue
        if getattr(participant, "status", None) != "joined":
            continue
        if participant_id in muted_ids:
            continue
        if not await repository.user_has_session_access(
            str(session_uuid), participant_id
        ):
            continue
        try:
            recipient_uuid = UUID(participant_id)
        except (TypeError, ValueError):
            logger.info(
                "conversation_message notification skipped: participant %r "
                "is not a user UUID",
                participant_id,
            )
            continue

        dedupe_key = conversation_message_dedupe_key(message_uuid, recipient_uuid)
        delivery = await _insert_notification_if_missing(
            session,
            dedupe_key=dedupe_key,
            project_id=project_id,
            task_id=None,
            occurrence_id=None,
            user_id=recipient_uuid,
            channel="in_app",
            notification_type=NOTIFICATION_TYPE_CONVERSATION_MESSAGE,
            title=title,
            message=CONVERSATION_MESSAGE_TEXT,
            scheduled_for=scheduled_for,
            payload=conversation_message_payload(
                session_id=session_uuid,
                message_id=message_uuid,
                sender_display_name=sender_name,
                session_title=resolved_title,
                text=preview_text,
                kind=NOTIFICATION_KIND_PERSON,
            ),
        )
        if delivery is None:
            # A retry/redelivery converges on the durable winner.
            existing = (
                await session.execute(
                    select(NotificationDelivery).where(
                        NotificationDelivery.dedupe_key == dedupe_key
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                deliveries.append(existing)
        else:
            deliveries.append(delivery)

    if commit:
        await session.commit()
    return deliveries


async def notify_conversation_ai_reply(
    session: AsyncSession,
    *,
    session_id: UUID | str,
    message_id: UUID | str,
    invoker_user_id: str,
    sender_id: str = "",
    sender_display_name: str | None = None,
    session_title: str | None = None,
    content: str | None = None,
    attachments: list[Any] | None = None,
    now: datetime | None = None,
    commit: bool = False,
) -> list[NotificationDelivery]:
    """Create a ``conversation_message`` (``kind="reply"``) notification for the invoking user only."""

    preview_text = build_conversation_message_preview(content=content, attachments=attachments)
    if not preview_text:
        return []
    session_uuid = _coerce_uuid(session_id, "session_id")
    message_uuid = _coerce_uuid(message_id, "message_id")
    try:
        recipient_uuid = _coerce_uuid(invoker_user_id, "invoker_user_id")
    except ValueError:
        return []

    conversation = (
        await session.execute(
            select(ConversationSession).where(
                ConversationSession.id == session_uuid,
                ConversationSession.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        return []

    if await is_conversation_muted(
        session, session_id=session_uuid, user_id=str(recipient_uuid)
    ):
        return []

    repository = ConversationRepository(session)
    if not await repository.user_has_session_access(
        str(session_uuid), str(recipient_uuid)
    ):
        return []

    resolved_title = (session_title or "").strip() or str(
        getattr(conversation, "title", "") or ""
    ).strip()
    sender_name = (sender_display_name or "").strip() or str(
        sender_id or getattr(conversation, "character_name", "") or "AI"
    ).strip()
    title = build_conversation_message_title(sender_name, resolved_title)
    scheduled_for = now or datetime.utcnow()
    dedupe_key = conversation_message_dedupe_key(message_uuid, recipient_uuid)
    delivery = await _insert_notification_if_missing(
        session,
        dedupe_key=dedupe_key,
        project_id=getattr(conversation, "project_id", None),
        task_id=None,
        occurrence_id=None,
        user_id=recipient_uuid,
        channel="in_app",
        notification_type=NOTIFICATION_TYPE_CONVERSATION_MESSAGE,
        title=title,
        message=CONVERSATION_MESSAGE_TEXT,
        scheduled_for=scheduled_for,
        payload=conversation_message_payload(
            session_id=session_uuid,
            message_id=message_uuid,
            sender_display_name=sender_name,
            session_title=resolved_title,
            text=preview_text,
            kind=NOTIFICATION_KIND_REPLY,
        ),
    )
    if delivery is None:
        return []
    if commit:
        await session.commit()
    return [delivery]


async def cancel_conversation_message_notifications(
    session: AsyncSession,
    *,
    message_id: UUID | str,
    commit: bool = False,
) -> int:
    """Cancel inbox rows created for a deleted conversation message."""

    message_key = str(message_id)
    rows = (
        await session.execute(
            select(NotificationDelivery).where(
                NotificationDelivery.channel == "in_app",
                NotificationDelivery.notification_type == NOTIFICATION_TYPE_CONVERSATION_MESSAGE,
                NotificationDelivery.status != "cancelled",
            )
        )
    ).scalars().all()
    now = datetime.utcnow()
    cancelled = 0
    for row in rows:
        payload = row.payload if isinstance(row.payload, Mapping) else {}
        if str(payload.get("message_id") or "") != message_key:
            continue
        row.status = "cancelled"
        row.updated_at = now
        cancelled += 1
    if cancelled and commit:
        await session.commit()
    elif cancelled:
        await session.flush()
    return cancelled


async def _dispatch_conversation_deliveries(
    server: Any,
    session: AsyncSession,
    deliveries: list[NotificationDelivery],
    *,
    sender_id: str,
    kind: str,
) -> None:
    if not deliveries:
        await session.commit()
        return
    now = datetime.utcnow()
    events: list[tuple[str, dict[str, Any]]] = []
    pushes: list[tuple[UUID, dict[str, Any]]] = []
    for row in deliveries:
        if row.status == "pending":
            row.status = "delivered"
            row.delivered_at = now
        payload = row.payload if isinstance(row.payload, Mapping) else {}
        conv_id = str(payload.get("session_id") or "")
        events.append((
            str(row.user_id),
            {
                "type": "chat.notify",
                "notification": {
                    "id": str(row.id),
                    "title": row.title,
                    "message": row.message,
                    "conversation_id": conv_id,
                    "message_id": str(payload.get("message_id") or ""),
                    "sender_display_name": str(payload.get("sender_display_name") or ""),
                    "session_title": str(payload.get("session_title") or ""),
                    "text": str(payload.get("text") or ""),
                    "sender_id": str(sender_id or ""),
                    "kind": str(payload.get("kind") or kind),
                },
            },
        ))
        pushes.append((
            row.user_id,
            {"notificationId": str(row.id), "tag": f"chat:{conv_id}"},
        ))
    await session.commit()
    for user_id, push_payload in pushes:
        await send_web_push_to_user(
            session,
            user_id=user_id,
            payload=push_payload,
            config=getattr(server, "config", None),
        )
    await session.commit()
    manager = getattr(server, "manager", None)
    if manager is not None:
        for user_id, event in events:
            await manager.broadcast(event, user_id=user_id)


async def deliver_human_message_notice(server: Any, **message: Any) -> None:
    """Store the notifications of one saved human message and tell the recipients' open clients.

    Best effort: a failure never fails the send. ``chat.notify`` reaches every connection of a
    recipient whichever conversation it shows, so a phone in the background hears it at once.
    A client that was away reads the same rows from ``/api/notifications``.
    """

    from ..memory.database import get_database_manager

    try:
        session = await get_database_manager().get_session()
        try:
            deliveries = await notify_conversation_human_message(session, commit=False, **message)
            await _dispatch_conversation_deliveries(
                server,
                session,
                deliveries,
                sender_id=str(message.get("sender_user_id") or ""),
                kind=NOTIFICATION_KIND_PERSON,
            )
        finally:
            await session.close()
    except Exception:
        logger.warning("Failed to notify conversation participants for %s", message.get("session_id"), exc_info=True)


async def deliver_ai_reply_notice(server: Any, **message: Any) -> None:
    """Notify only the invoking user when an AI reply finishes and is saved."""

    from ..memory.database import get_database_manager

    if message.get("interrupted") or message.get("cancelled"):
        return
    try:
        session = await get_database_manager().get_session()
        try:
            deliveries = await notify_conversation_ai_reply(
                session,
                commit=False,
                session_id=message["session_id"],
                message_id=message["message_id"],
                invoker_user_id=str(message.get("invoker_user_id") or ""),
                sender_id=str(message.get("sender_id") or ""),
                sender_display_name=message.get("sender_display_name"),
                session_title=message.get("session_title"),
                content=message.get("content"),
                attachments=message.get("attachments"),
                now=message.get("now"),
            )
            await _dispatch_conversation_deliveries(
                server,
                session,
                deliveries,
                sender_id=str(message.get("sender_id") or ""),
                kind=NOTIFICATION_KIND_REPLY,
            )
        finally:
            await session.close()
    except Exception:
        logger.warning("Failed to notify invoking user for AI reply in %s", message.get("session_id"), exc_info=True)
