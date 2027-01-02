"""Operations of the owner. All lookups, including cursors, are scoped to the owner's chat."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.orm import Bundle, load_only

from src.api.schemas import chats as shapes
from src.memory.models import ChatAsk, ChatDecision, ChatDelivery, ChatMade, ChatMember
from src.memory.models import ConversationMessage as Message
from src.memory.models import ConversationSession as Talk
from src.memory.models import KanbanCard as Card
from src.memory.models.chats import ChatRequest, ChatTurn
from src.runtime_paths import HOME_ROOT
from src.security.field_crypto import FieldCryptoError
from src.services import aoidots_choice, aoidots_files
from src.services.aoidots_kanban import LEFT, OPEN
from src.services.conversation_title_service import fallback_title_from_first_message

from . import asks, engine, folders, names, people, rules, shape, store

def _uuid(value: Any) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise ValueError("指定された番号を確認してください") from exc


async def _matches(db: Any, cards: list[Card], words: str) -> set:
    """Search decrypted messages in batches, without keeping entire conversations in memory."""
    query = words.casefold()
    found = {c.chat_id for c in cards if query in c.title.casefold()}
    remaining = {c.chat_id for c in cards} - found
    if remaining:
        stream = await db.stream_scalars(select(Message).options(load_only(Message.session_id, Message._content))
            .where(Message.session_id.in_(remaining), Message.deleted_at.is_(None)).execution_options(yield_per=500))
        try:
            async for msg in stream:
                if msg.session_id in found:
                    continue
                try:
                    matched = query in msg.content.casefold()
                except (FieldCryptoError, UnicodeDecodeError):
                    continue
                if matched:
                    found.add(msg.session_id)
                    if len(found) == len(cards):
                        break
        finally:
            await stream.close()
    return found


async def rows(server: Any, owner: uuid.UUID, *, status: str | None = None, words: str = "", project_id: Any = None,
               task_id: Any = None, before: str | None = None, limit: int = 60) -> shapes.ChatList:
    async with store.session(server) as db:
        query = select(
            Bundle("talk", Talk.id, Talk.is_pinned, Talk.last_read_at, Talk.message_count, Talk.last_activity),
            Bundle("card", Card.id, Card.chat_id, Card.owner_id, Card.conversation_id, Card.title, Card.status, Card.priority, Card.source, Card.task_id,
                   Card.project_id, Card.created_at, Card.updated_at, Card.finished_at, Card.error, Card.summary, Card.options)
        ).select_from(Talk).join(Card, Card.chat_id == Talk.id).where(*store.visible(owner))
        if project_id:
            query = query.where(Card.project_id == _uuid(project_id))
        if task_id:
            query = query.where(Card.task_id == _uuid(task_id))
        if status:
            query = query.where(Card.status.in_([s.strip() for s in status.split(",")]))
        else:
            query = query.where(Card.status.not_in(OPEN) if before else True).order_by(Card.status.in_(OPEN).desc())
        if before:
            try:
                cursor = uuid.UUID(before)
            except ValueError:
                when = datetime.fromisoformat(before)
                if when.tzinfo:
                    when = when.astimezone(UTC).replace(tzinfo=None)
                query = query.where(Card.updated_at < when)
            else:
                last = await store.load(db, owner, cursor)
                query = query.where(tuple_(Card.updated_at, Card.id) < (last.card.updated_at, last.card.id))
        query = query.order_by(Card.updated_at.desc(), Card.id.desc())
        words = words.strip()
        if words:
            found = (await db.execute(query)).all()
        elif status or before:
            found = (await db.execute(query.limit(limit + 1))).all()
        else:
            found = list(await db.execute(query.where(Card.status.in_(OPEN))))
            found.extend(await db.execute(query.where(Card.status.not_in(OPEN)).limit(limit + 1)))
        matches = await _matches(db, [card for _, card in found], words) if words else None
        chats = [store.Chat(talk, card) for talk, card in found if matches is None or talk.id in matches]
        count = limit + (0 if status else sum(c.card.status in OPEN for c in chats))
        return shapes.ChatList(chats=await shape.rows(db, chats[:count]), more=len(chats) > count)


async def _files(server: Any, owner: uuid.UUID, wish: shapes.ChatStart | shapes.ChatSay) -> list:
    if not wish.attachments:
        return []
    try:
        return await asyncio.to_thread(aoidots_files.checked, server._resolve_workspace_root(), str(owner),
                                       [item.model_dump() for item in wish.attachments])
    except LookupError as exc:
        raise LookupError(f"添付ファイルが見つかりません：{exc}") from exc


def _public(files: list) -> list:
    return [{k: v for k, v in item.items() if k != "place"} for item in files]


async def _begin(db: Any, board: Any, card: Card, wish: shapes.ChatStart, files: list) -> Message:
    """Attach the first request before the new card is visible to workers."""
    db.info["chat_config"] = board.config
    local = await board.local(card)
    named = wish.assignee or wish.model
    rating = (aoidots_choice.settled(card) if local or named else await board._rated(card))
    card.options = {**card.options, **rating, "local": local}
    lead = local or not rating.get("solo") or wish.assignee == "aoidots"
    handle, options = ("AoiDots" if lead else "担当"), {"named": bool(named)}
    if named and not lead:
        catalog = await asyncio.to_thread(people.catalog, board.config)
        choice = next((item for item in (*catalog.members, *catalog.models) if item.id == named), None)
        if choice:
            handle = choice.handle
            options.update(logo=choice.logo, label=choice.label, hears=choice.hears)
    person = ChatMember(handle=handle, kind="aoidots" if lead else "worker",
                        folder=card.folder, assignee=None if lead else card.assignee, wanted_model=card.options.get("model"),
                        role=aoidots_choice.purpose(card), difficulty=rating.get("difficulty"), options=options)
    chat = await store.create(db, card, person, auto_title=not (wish.title or wish.task_id))
    return await store.write(db, chat, rules.OWNER,
                      aoidots_files.words(card.body) if wish.task_id else wish.text,
                      refs=[ref.model_dump(exclude_none=True) for ref in wish.refs], attachments=_public(files),
                      client_message_id=wish.client_message_id)


async def start(server: Any, owner: uuid.UUID, wish: shapes.ChatStart, *, source: str = "screen", origin: Any = None) -> shapes.ChatDetail:
    board = engine.engine(server).board
    key = wish.client_message_id
    fingerprint = hashlib.sha256(wish.model_dump_json().encode()).hexdigest()
    async with store.session(server) as db:
        # No chat exists to lock yet. Serialize just this owner's request across processes.
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{owner}:{key}", 0))))
        known = await db.get(ChatRequest, (owner, key))
        if known:
            if known.fingerprint != fingerprint:
                raise ValueError("同じ送信番号で依頼の内容が変わっています")
            return await _detail(db, await store.load(db, owner, known.chat_id))
        if origin and not await db.scalar(select(Talk.id).where(Talk.id == _uuid(origin), Talk.user_id == str(owner),
                                                               Talk.deleted_at.is_(None))):
            raise LookupError("依頼元の会話が見つかりません")
        files = await _files(server, owner, wish)
        body = aoidots_files.told(wish.text, files)
        folder = wish.folder
        own_screen = any(ref.kind == "screen" and ref.own for ref in wish.refs)
        if folder or own_screen:
            await folders.require_owner(db, owner)
        if own_screen:
            folder = str(HOME_ROOT)
        elif folder:
            folder = await asyncio.to_thread(folders.check, folder)
        model = wish.model or ("hiapi" if wish.assignee == "hiapi" else None)
        fields = dict(open_chat=False, source=source, folder=folder, conversation_id=origin, session=db,
                      assignee=None if wish.assignee in ("aoidots", "hiapi") else wish.assignee,
                      options={"model": model} if model else {})
        if wish.task_id:
            card = await board.add_task(owner, _uuid(wish.task_id), note=body, **fields)
        else:
            title = (wish.title or "").strip() or fallback_title_from_first_message(wish.text) or (
                wish.refs[0].label if wish.refs else files[0]["name"]) or "チャット"
            card = await board.add_new(owner, title, body or title, key=f"{source}:{key}", project_id=wish.project_id, **fields)
        if card.owner_id != owner or card.folded_into:
            raise LookupError("依頼が見つかりません")
        first = None if card.chat_id else await _begin(db, board, card, wish, files)
        chat = await store.load(db, owner, card.chat_id, lock=True)
        if wish.task_id and first is None and (wish.text.strip() or wish.refs or files):
            first = await store.write(db, chat, rules.OWNER, wish.text, client_message_id=key,
                                      refs=[ref.model_dump(exclude_none=True) for ref in wish.refs],
                                      attachments=_public(files))
        db.add(ChatRequest(owner_id=owner, client_message_id=key, fingerprint=fingerprint, chat_id=chat.id))
        result = await _detail(db, chat)
        events = await _events(db, chat, first) if first else []
        await _commit(db, server, owner, chat, *events, wake=True)
        return result


_titles: dict[str, asyncio.Task] = {}


def schedule_title(server: Any, owner: uuid.UUID, ident: str) -> None:
    """After the first reply, generate outside the transaction. Never overwrite a manual edit."""
    if ident not in _titles:
        task = asyncio.create_task(_title(server, owner, ident))
        _titles[ident] = task
        task.add_done_callback(lambda _: _titles.pop(ident, None))


async def _title(server: Any, owner: uuid.UUID, ident: str) -> None:
    try:
        from src.assistant.conversation_title_events import (
            _generate_title_with_free_models,
        )
        from src.services.conversation_title_service import generate_conversation_title

        async with store.session(server) as db:
            chat = await store.load(db, owner, ident)
            if not chat.session.context.get("auto_title") or chat.card.options.get("local"):
                return
            if not await engine.engine(server).board.outbound(chat.card):
                return
            messages = list(await db.scalars(select(Message).where(
                Message.session_id == chat.id, Message.deleted_at.is_(None), Message.message_metadata["kind"].as_string() == "say"
            ).order_by(Message.created_at, Message.id).limit(6)))
        generated = await generate_conversation_title(messages, lambda prompt: _generate_title_with_free_models(
            prompt, owner_user_id=str(owner), session=chat.session))
        if not generated:
            return
        async with store.session(server) as db:
            current = await store.load(db, owner, ident, lock=True)
            if current.session.context.get("auto_title") and current.card.title == chat.card.title:
                current.session.context = {**current.session.context, "auto_title": False}
                current.session.title = current.card.title = generated.title
                await _commit(db, server, owner, current)
    except Exception:
        logging.getLogger(__name__).exception("Could not generate chat title for %s", ident)


async def _detail(db: Any, chat: store.Chat) -> shapes.ChatDetail:
    turns = await shape.opened(db, [chat.id])
    row, = await shape.rows(db, [chat], turns=turns)
    counts = dict((await db.execute(select(ChatDelivery.member_id, func.count()).where(
        ChatDelivery.chat_id == chat.id, ChatDelivery.state != "heard").group_by(ChatDelivery.member_id))).all())
    decisions = await db.scalars(_active(chat).order_by(ChatDecision.created_at, ChatDecision.id))
    waiting = (await db.scalars(select(ChatAsk).where(ChatAsk.chat_id == chat.id, ChatAsk.state == "open")
                               .order_by(ChatAsk.created_at))).all()
    newest = (await db.scalars(select(ChatMade).where(ChatMade.chat_id == chat.id).distinct(ChatMade.key)
                              .order_by(ChatMade.key, ChatMade.version.desc()))).all()
    last = await db.scalar(select(Message.id).where(Message.session_id == chat.id, Message.deleted_at.is_(None))
                           .order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
    card, labels = chat.card, names.labels(chat.members)
    return shapes.ChatDetail(**row.model_dump(), members_full=[shape.member(m, labels, unread=counts.get(m.id, 0), turn=turns.get(m.id)) for m in sorted(
            chat.members, key=lambda m: (m.state == "running", m.updated_at), reverse=True)],
        decisions=[shape.decision(d, chat) for d in decisions], asks_open=await shape.asks(db, waiting),
        made=await shape.made(db, sorted(newest, key=lambda m: m.created_at, reverse=True)), folder=card.folder,
        branch=(card.worktree or {}).get("branch"), origin_id=shape.ident(card.conversation_id),
        error=shape.problem(card.error), last_message_id=shape.ident(last))


async def detail(server: Any, owner: uuid.UUID, ident: uuid.UUID) -> shapes.ChatDetail:
    async with store.session(server) as db:
        return await _detail(db, await store.load(db, owner, ident))


async def _commit(db: Any, server: Any, owner: uuid.UUID, chat: store.Chat, *events: dict, wake: bool = False) -> None:
    await db.flush()
    row, = await shape.rows(db, [chat])
    await db.commit()
    if wake:
        engine.engine(server).wake()
    await store.publish(server, owner, *events, shapes.event("chat.changed", chat_id=str(chat.id), chat=row))


async def change(server: Any, owner: uuid.UUID, ident: uuid.UUID, wish: shapes.ChatPatch) -> shapes.ChatDetail:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        talk, card = chat.session, chat.card
        if wish.title is not None:
            if not wish.title.strip():
                raise ValueError("題名を入力してください")
            card.title = wish.title.strip()
            talk.title = card.title[:200]
            talk.context = {**talk.context, "auto_title": False}
        if wish.pinned is not None and wish.pinned != talk.is_pinned:
            talk.is_pinned = wish.pinned
            talk.pin_updated_at = datetime.utcnow()
            talk.pinned_at = talk.pin_updated_at if wish.pinned else None
        if wish.priority is not None:
            card.priority = wish.priority
        if wish.read:
            talk.last_read_at = talk.last_activity
        await _commit(db, server, owner, chat, wake=wish.priority is not None)
        return await _detail(db, chat)


async def messages(server: Any, owner: uuid.UUID, ident: uuid.UUID, *, before: Any = None, after: Any = None, around: Any = None,
                   limit: int = 60) -> shapes.ChatMessages:
    if sum(bool(x) for x in (before, after, around)) > 1:
        raise ValueError("基準にする発言は1つだけ指定してください")
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident)
        query = select(Message).where(Message.session_id == chat.id, Message.deleted_at.is_(None))
        order = tuple_(Message.created_at, Message.id)
        older = query.order_by(Message.created_at.desc(), Message.id.desc())
        newer = query.order_by(Message.created_at, Message.id)
        if cursor := before or after or around:
            point = await db.scalar(query.where(Message.id == _uuid(cursor)))
            if not point:
                raise LookupError("基準にする発言が見つかりません")
            key = (point.created_at, point.id)
            older, newer = older.where(order < key), newer.where(order > key)
        if around:
            left = (await db.scalars(older.limit(limit + 1))).all()
            right = (await db.scalars(newer.limit(limit + 1))).all()
            n = min(len(left), max(limit // 2, limit - 1 - len(right)))
            m = limit - n - 1
            page = [*reversed(left[:n]), point, *right[:m]]
            previous, following = len(left) > n, len(right) > m
        else:
            batch = (await db.scalars((newer if after else older).limit(limit + 1))).all()
            page = batch[:limit] if after else list(reversed(batch[:limit]))
            previous = True if after else len(batch) > limit
            following = len(batch) > limit if after else bool(before)
        return shapes.ChatMessages(messages=await shape.messages(db, chat, page), more_before=previous, more_after=following)


def _resume(card: Card) -> None:
    if card.status not in ("running", "queued"):
        if card.status in ("cancelled", "failed", "done") or card.options.get(LEFT):
            card.round += 1
        card.options = {key: value for key, value in card.options.items() if key != LEFT}
        card.status, card.finished_at, card.error, card.told_status = "queued", None, None, None
        card.summary = card.result = None


async def _events(db: Any, chat: store.Chat, msg: Message) -> list[dict]:
    # Include any automatic note written along with this message.
    sent = [msg] if chat.session.last_activity == msg.created_at else (await db.scalars(select(Message).where(
                            Message.session_id == chat.id, Message.created_at >= msg.created_at,
                            Message.deleted_at.is_(None)).order_by(Message.created_at, Message.id))).all()
    return [shapes.event("chat.message", chat_id=str(chat.id), message=item) for item in await shape.messages(db, chat, sent)]


async def say(server: Any, owner: uuid.UUID, ident: uuid.UUID, wish: shapes.ChatSay) -> shapes.ChatMessage:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        prior = await chat.previous(db, wish.client_message_id)
        if prior:
            if prior.sender_id != rules.OWNER or prior.content != wish.text:
                raise ValueError("同じ送信番号で本文が変わっています")
            if prior.deleted_at:
                raise ValueError("この発言は取り消しました")
            return (await shape.messages(db, chat, [prior]))[0]
        files = await _files(server, owner, wish)
        msg = await store.write(db, chat, rules.OWNER, wish.text, to=wish.to, reply_to=wish.reply_to,
                                refs=[ref.model_dump(exclude_none=True) for ref in wish.refs], attachments=_public(files),
                                client_message_id=wish.client_message_id)
        events = await _events(db, chat, msg)
        message = shapes.ChatMessage.model_validate(events[0]["message"])
        # A window polls on its own. Its mail cannot start a turn that will settle the card.
        if any(r.state == "now" and chat.recipient(r.member_id).kind != "window" for r in message.reads):
            _resume(chat.card)
        elif chat.card.status == "cancelled":
            _resume(chat.card)
            chat.card.status, chat.card.finished_at = "done", msg.created_at
        await _commit(db, server, owner, chat, *events, wake=True)
        return message


async def withdraw(server: Any, owner: uuid.UUID, ident: uuid.UUID, message_id: uuid.UUID) -> None:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        msg = await db.scalar(select(Message).where(Message.session_id == chat.id, Message.id == message_id).with_for_update())
        if not msg or msg.sender_id != rules.OWNER or msg.message_metadata.get("kind") != "say":
            raise LookupError("取り消せる発言が見つかりません")
        if msg.deleted_at:
            return
        if msg.message_metadata.get("request"):
            raise ValueError("最初の依頼を取り消すにはチャットを停止してください")
        deliveries = (await db.scalars(select(ChatDelivery).where(ChatDelivery.message_id == msg.id).with_for_update())).all()
        if str(message_id) in shape.in_windows(chat.members) or any(d.state != "pending" for d in deliveries):
            raise ValueError("担当が読んだか、すでに渡しているため取り消せません")
        await db.execute(delete(ChatDelivery).where(ChatDelivery.message_id == msg.id))
        msg.deleted_at = datetime.utcnow()
        chat.session.message_count -= 1
        chat.card.updated_at = msg.deleted_at
        ready = set(await db.scalars(select(ChatDelivery.member_id).where(ChatDelivery.chat_id == chat.id,
                    ChatDelivery.now, ChatDelivery.state == "pending", ~ChatDelivery.held)))
        for member in chat.members:
            if member.state in ("ready", "waiting") and member.id not in ready:
                member.state, member.waits_until = "resting", None
        await engine.after_cancel(db, chat)
        await _commit(db, server, owner, chat, shapes.event("chat.gone", chat_id=str(chat.id), message_id=str(msg.id)), wake=True)


async def stop(server: Any, owner: uuid.UUID, ident: uuid.UUID, *, operation: uuid.UUID | None = None) -> shapes.ChatDetail:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        if operation is not None:
            context = chat.session.context or {}
            stops = context.get("plugin_stops", [])
            if str(operation) in stops:
                return await _detail(db, chat)
            chat.session.context = {**context, "plugin_stops": [*stops, str(operation)]}
        if chat.card.status not in OPEN:
            result = await _detail(db, chat)
            if operation is not None:
                await db.commit()
            return result
        turns = list(await db.scalars(select(ChatTurn).where(ChatTurn.chat_id == chat.id,
                     ChatTurn.state.in_(("starting", "running", "unsure")), ChatTurn.stop_at.is_(None)).with_for_update()))
        for turn in turns:
            turn.stop_at = datetime.utcnow()
        for member in chat.members:
            member.state, member.waits_until = "stopped", None
        chat.card.status, chat.card.finished_at, chat.card.error = "cancelled", datetime.utcnow(), None
        closed = await asks.withdraw(db, chat.id)
        await _commit(db, server, owner, chat)
        active = engine.engine(server)
        await asyncio.gather(*(active.stop_member(turn.member_id, turn_id=turn.id) for turn in turns))
        for ask in closed:
            await asks.told(server, ask)
        active.wake()
    return await detail(server, owner, ident)


async def again(server: Any, owner: uuid.UUID, ident: uuid.UUID) -> shapes.ChatDetail:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        if chat.card.status == "blocked":
            if await db.scalar(select(ChatAsk.id).where(ChatAsk.chat_id == chat.id, ChatAsk.state == "open").limit(1)):
                raise ValueError("先にチャットの質問に答えてください")
        if chat.card.status in ("cancelled", "failed", "blocked"):
            _resume(chat.card)
            chat.lead.state, chat.lead.error, chat.lead.waits_until = "ready", None, None
            msg = await store.write(db, chat, store.NOTE, "本人が続きを頼みました。", kind="note", to=[chat.lead.id])
            await _commit(db, server, owner, chat, *await _events(db, chat, msg), wake=True)
        return await _detail(db, chat)


def _active(chat: store.Chat):
    return select(ChatDecision).where(ChatDecision.chat_id == chat.id, ChatDecision.replaced_by.is_(None),
                                      ChatDecision.withdrawn_at.is_(None))


async def decide(server: Any, owner: uuid.UUID, ident: uuid.UUID, wish: shapes.DecisionIn) -> shapes.ChatDecision:
    if not wish.text.strip():
        raise ValueError("決まったことを入力してください")
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        refs = [ref.model_dump(exclude_none=True) for ref in wish.refs]
        active = list(await db.scalars(_active(chat).with_for_update()))
        for item in active:
            if not item.member_id and item.text == wish.text and (item.refs or []) == refs:
                return shape.decision(item, chat)
        previous = None
        if wish.replaces:
            previous = next((d for d in active if str(d.id) == wish.replaces), None)
            if not previous:
                raise ValueError("その決定はすでに変更されています")
        item = ChatDecision(chat_id=chat.id, text=wish.text, refs=refs)
        db.add(item)
        await db.flush()
        if previous:
            previous.replaced_by = item.id
        msg = await store.write(db, chat, rules.OWNER, wish.text, kind="decision", decision_id=item.id, refs=refs)
        await _commit(db, server, owner, chat, *await _events(db, chat, msg), wake=True)
        return shape.decision(item, chat)


async def undecide(server: Any, owner: uuid.UUID, ident: uuid.UUID, decision_id: uuid.UUID) -> None:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident, lock=True)
        item = await db.scalar(select(ChatDecision).where(ChatDecision.chat_id == chat.id, ChatDecision.id == decision_id,
                                                         ChatDecision.replaced_by.is_(None)).with_for_update())
        if not item:
            raise LookupError("決定が見つかりません")
        if item.withdrawn_at:
            return
        item.withdrawn_at = datetime.utcnow()
        msg = await store.write(db, chat, rules.OWNER, f"この決定を取り消しました：{item.text}", kind="decision", decision_id=item.id)
        await _commit(db, server, owner, chat, *await _events(db, chat, msg), wake=True)
