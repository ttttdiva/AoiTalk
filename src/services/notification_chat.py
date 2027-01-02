"""The inbox and Web Push share one owner question, across all its versions."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import logging

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from src.aoidots import state
from src.memory.models import ChatAsk, NotificationDelivery, User, WebPushSubscription
from src.services import web_push

logger = logging.getLogger(__name__)


async def record(db, row: ChatAsk):
    tag = f"ask:{row.id}"
    key = f"{tag}:{row.version}"
    now = datetime.now(UTC).replace(tzinfo=None)
    removed = await db.execute(update(NotificationDelivery).where(
        NotificationDelivery.user_id == row.owner_id, NotificationDelivery.notification_type == "chat_ask",
        NotificationDelivery.dedupe_key.like(tag + ":%"), NotificationDelivery.dedupe_key != key,
        NotificationDelivery.status != "cancelled").values(status="cancelled", read_at=now))
    payload = {"tag": tag, "ask_id": str(row.id), "version": row.version}
    enabled = await db.scalar(select(User.user_settings["chat_ask_notifications"].as_boolean()).where(
        User.id == row.owner_id))
    if row.state != "open" or enabled is False:
        return {**payload, "close": True} if removed.rowcount else None
    question = (row.target or {}).get("question_id", "")
    url = f"/#/chats/{row.chat_id}?ask={row.id}&message={question}"
    payload.update(url=url, chat_id=str(row.chat_id), message_id=question)
    title, body = "返事がいる", row.question[:160]
    ident = await db.scalar(insert(NotificationDelivery).values(
        user_id=row.owner_id, channel="in_app", notification_type="chat_ask", dedupe_key=key,
        title=title, message=body, scheduled_for=now, delivered_at=now, status="delivered", payload=payload
    ).on_conflict_do_nothing(index_elements=["dedupe_key"]).returning(NotificationDelivery.id))
    if ident:
        return {**payload, "title": title, "body": body, "notificationId": str(ident)}


async def send(server, owner, payload):
    db = await state._open_session(server)
    try:
        rows = list(await db.scalars(select(WebPushSubscription).where(WebPushSubscription.user_id == owner)))
    finally:
        await state._close_session(db)

    async def deliver(row):
        try:
            endpoint = await web_push.validate_web_push_endpoint(row.endpoint)
            result = await web_push.send_web_push(
                {"endpoint": endpoint, "keys": {"p256dh": row.p256dh, "auth": row.auth}}, payload,
                content_encoding=row.content_encoding, config=server.config, user_id=str(owner))
            if not result.sent:
                logger.info("Question push unavailable: %s", result.reason)
        except Exception:
            logger.warning("Could not deliver question push for %s", payload["ask_id"])

    await asyncio.gather(*(deliver(row) for row in rows))
