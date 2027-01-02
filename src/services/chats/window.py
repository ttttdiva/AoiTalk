"""A CLI opened by the owner participates by polling. It never owns a turn or a checkout."""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update

from src.api.schemas import chats as shapes
from src.memory.models import ChatDecision, ChatDelivery, ChatMember, ConversationMessage

from . import names, rules, shape, store
from .engine import engine


async def _load(db: Any, server: Any, actor: UUID, ident: UUID) -> store.Chat:
    chat = await store.load(db, actor, ident, lock=True)
    if await engine(server).board.local(chat.card):
        raise ValueError("このPCの中だけで進める仕事には外の窓から参加できません")
    return chat


def _find(chat: store.Chat, window_id: UUID) -> ChatMember | None:
    return next((m for m in chat.members if m.kind == "window" and m.options.get("window_id") == str(window_id)), None)


def _active(chat: store.Chat, member: ChatMember | None) -> ChatMember:
    if member is None or member.options.get("left"):
        raise LookupError("この窓は参加していません。参加し直してください")
    if member.state == "stopped" or chat.card.status == "cancelled":
        raise ValueError("本人が止めています。本人が再開するまで待ってください")
    return member


def _pending(chat, member):
    return select(ConversationMessage).select_from(ConversationMessage).join(ChatDelivery, ChatDelivery.message_id == ConversationMessage.id).where(
        ConversationMessage.session_id == chat.id, ChatDelivery.chat_id == chat.id,
        ChatDelivery.member_id == member.id, ChatDelivery.state == "pending", ChatDelivery.held.is_(False))


async def _events(db: Any, chat: store.Chat, member: ChatMember, message: ConversationMessage | None = None):
    chat_id = str(chat.id)
    unread = await db.scalar(_pending(chat, member).with_only_columns(func.count(ChatDelivery.id)))
    events = [shapes.event("chat.changed", chat_id=chat_id, chat=(await shape.rows(db, [chat]))[0]),
              shapes.event("chat.member", chat_id=chat_id, member=shape.member(member, names.labels(chat.members), unread=unread))]
    if message is not None:
        events.append(shapes.event("chat.message", chat_id=chat_id, message=(await shape.messages(db, chat, [message]))[0]))
    return events


async def change(server: Any, actor: UUID, ident: UUID, window_id: UUID, operation: UUID, *,
                 name: str | None = None, say: shapes.ChatSay | None = None,
                 decide: shapes.DecisionIn | None = None) -> dict[str, Any]:
    """Join with a name, speak, decide, or leave. The chat lock serializes naming and retries."""
    key = f"window:{operation}"
    payload = {"window": str(window_id), "name": name, "say": say and say.model_dump(), "decide": decide and decide.model_dump()}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    async with store.session(server) as db:
        chat = await _load(db, server, actor, ident)
        for other in chat.members:
            prior = other.options.get("unchanged", {}).get(key) if other.kind == "window" else None
            if prior and prior != digest:
                raise ValueError("この操作番号は別の内容で使われています")
        member = _find(chat, window_id)
        if member is None:
            if name is None:
                raise LookupError("先にこの窓で参加してください")
            member = ChatMember(chat_id=chat.id, handle=rules.handle_for(name, (m.handle for m in chat.members)),
                                kind="window", writes=False, state="resting", route={"hears": "asks"},
                                options={"window_id": str(window_id), "left": True})
            db.add(member)
            await db.flush()
            chat.members.append(member)
        result = dict(window_id=str(window_id), member_id=str(member.id), handle=member.handle)
        previous = await chat.previous(db, key)
        if previous:
            if (previous.message_metadata or {}).get("window_request") != digest:
                raise ValueError("この操作番号は別の内容で使われています")
            if say or decide:
                result["message_id"] = str(previous.id)
            return result
        if say or decide:
            _active(chat, member)
            if say:
                targets = []
                for who in say.to:
                    target = chat.member(who) or next((m for m in chat.members if m.handle == who.lstrip("@＠")), None)
                    if target is None:
                        raise ValueError("宛先の担当が見つかりません")
                    targets.append(target.id)
                message = await store.write(db, chat, member, say.text, to=targets, reply_to=say.reply_to,
                                            refs=[r.model_dump(exclude_none=True) for r in say.refs], client_message_id=key)
            else:
                assert decide is not None
                refs = [r.model_dump(exclude_none=True) for r in decide.refs]
                decision = ChatDecision(chat_id=chat.id, member_id=member.id, text=decide.text, refs=refs)
                db.add(decision)
                await db.flush()
                message = await store.write(db, chat, member, decide.text, kind="decision", decision_id=decision.id,
                                            refs=refs, first=True, client_message_id=key)
            result["message_id"] = str(message.id)
        else:
            leaving = name is None
            unchanged = member.options.get("unchanged", {})
            if key in unchanged:
                return result
            if not leaving and (chat.card.status == "cancelled" or member.state == "stopped"):
                raise ValueError("本人が止めています")
            changed = bool(member.options.get("left")) != leaving
            member.options = {**member.options, "left": leaving}
            if not changed:
                member.options = {**member.options, "unchanged": {**unchanged, key: digest}}
                await db.commit()
                return result
            action = "退出しました" if leaving else "参加しました"
            message = await store.write(db, chat, store.NOTE, f"{member.handle} が{action}", kind="note",
                                        wake=False, client_message_id=key)
        message.message_metadata = {**(message.message_metadata or {}), "window_request": digest}
        chat_id = chat.id
        events = await _events(db, chat, member, message)
        await db.commit()
    if say or decide:
        engine(server).wake()
    await store.publish(server, actor, *events)
    return result


async def _batch(db: Any, chat: store.Chat, member: ChatMember, *, continuing: bool) -> dict[str, Any] | None:
    # Persist the exact batch, including background messages. A later arrival cannot be
    # acknowledged by an older receipt. No engine run is created for a window.
    query = _pending(chat, member)
    batch = member.options.get("batch")
    if not batch and not continuing and not await db.scalar(query.where(ChatDelivery.now.is_(True)).exists().select()):
        return None
    if batch:
        query = query.where(ChatDelivery.message_id.in_([UUID(i) for i in batch["ids"]]))
    messages = (await db.scalars(query.order_by(ChatDelivery.first.desc(), ChatDelivery.created_at, ChatDelivery.message_id).limit(21))).all()
    if not messages:
        member.options = {**member.options, "batch": None}
        if batch:
            return await _batch(db, chat, member, continuing=batch["more"])
        return None
    page: list[shapes.ChatMessage] = []
    size = 0
    for item in await shape.messages(db, chat, messages[:20]):
        size += len(item.model_dump_json(exclude_none=True).encode())
        if not batch and page and size > 1_000_000:
            break
        page.append(item)
    if not batch:
        batch = {"receipt": str(uuid4()), "ids": [m.id for m in page], "more": len(messages) > len(page)}
        member.options = {**member.options, "batch": batch}
    return {"messages": [m.model_dump(mode="json", exclude_none=True) for m in page],
            "receipt": batch["receipt"], "more": batch["more"]}


async def wait(server: Any, actor: UUID, ident: UUID, window_id: UUID, receipt: UUID | None, seconds: int) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        async with store.session(server) as db:
            chat = await _load(db, server, actor, ident)
            member = _active(chat, _find(chat, window_id))
            batch = member.options.get("batch")
            confirmed = batch and batch["receipt"] == str(receipt)
            if confirmed:
                await db.execute(update(ChatDelivery).where(
                    ChatDelivery.chat_id == chat.id, ChatDelivery.member_id == member.id, ChatDelivery.state == "pending",
                    ChatDelivery.message_id.in_([UUID(i) for i in batch["ids"]])
                ).values(state="heard", heard_at=datetime.now(UTC).replace(tzinfo=None)))
                member.options = {**member.options, "batch": None}
            result = await _batch(db, chat, member, continuing=bool(confirmed and batch["more"]))
            events = await _events(db, chat, member) if confirmed else []
            await db.commit()
        if events:
            await store.publish(server, actor, *events)
        if result:
            return result
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return {"messages": [], "more": False}
        await asyncio.sleep(min(1, remaining))
