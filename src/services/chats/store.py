"""Chats as they are kept. A message and who has to read it are always written together."""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select, update

from src.memory.models import (
    ChatDelivery,
    ChatMember,
    ChatTurn,
    ConversationMessage,
    ConversationSession,
    KanbanCard,
)

from . import rules

SURFACE = "chat"
#: As the writer of a message: AoiTalk itself.
NOTE = "note"


@dataclass
class Chat:
    """One chat with everything the rules need, read in one transaction."""

    session: ConversationSession
    card: KanbanCard
    members: list[ChatMember] = field(default_factory=list)
    _requests: dict[str, ConversationMessage | None] = field(default_factory=dict, init=False, repr=False)

    async def previous(self, db: Any, key: str) -> ConversationMessage | None:
        """Share the idempotency lookup with write while this transaction holds the chat lock."""
        if key not in self._requests:
            self._requests[key] = await db.scalar(select(ConversationMessage).where(
                ConversationMessage.session_id == self.id, ConversationMessage.client_message_id == key))
        return self._requests[key]

    @property
    def id(self) -> uuid.UUID:
        return self.session.id

    @property
    def lead(self) -> ChatMember:
        return next(member for member in self.members if member.lead)

    def recipient(self, ident: Any) -> ChatMember:
        member = self.member(ident)
        visited = set()
        while member and (next_id := member.options.get("replaced_by")):
            if member.id in visited:
                raise ValueError("引き継ぎ先を確認できません")
            visited.add(member.id)
            member = self.member(next_id)
        if not member:
            raise LookupError("宛先の担当が見つかりません")
        return member

    def member(self, ident: Any) -> ChatMember | None:
        return next((member for member in self.members if str(member.id) == str(ident)), None)


@asynccontextmanager
async def session(server: Any):
    from src.aoidots import state

    db = await state._open_session(server)
    try:
        db.info["chat_config"] = server.config
        yield db
    finally:
        await state._close_session(db)


async def create(db: Any, card: KanbanCard, lead: ChatMember, *, auto_title: bool = False) -> Chat:
    """Attach the work session and its first participant in the caller's transaction."""
    context: dict[str, Any] = {"surface": SURFACE}
    if auto_title:
        context["auto_title"] = True
    talk = ConversationSession(id=uuid.uuid4(), user_id=str(card.owner_id), character_name="AoiDots",
                               project_id=card.project_id, title=card.title[:200], is_active=False, context=context)
    db.add(talk)
    await db.flush([talk])
    card.chat_id = lead.chat_id = talk.id
    lead.lead = True
    db.add(lead)
    await db.flush()
    return Chat(talk, card, [lead])


def _session_scope(owner: Any):
    return (ConversationSession.user_id == str(owner), ConversationSession.deleted_at.is_(None),
            ConversationSession.context["surface"].as_string() == SURFACE)


def visible(owner: Any):
    from ..aoidots_kanban import work

    return (*work(owner), *_session_scope(owner))


async def load(db: Any, owner: Any, ident: Any, *, lock: bool = False) -> Chat:
    """By the id of the chat, of its card, or of a card folded into it. LookupError unless it is this owner's."""

    folded = select(KanbanCard.folded_into).where(KanbanCard.id == ident, KanbanCard.owner_id == owner).scalar_subquery()
    query = select(ConversationSession, KanbanCard).join(KanbanCard, KanbanCard.chat_id == ConversationSession.id).where(
        KanbanCard.owner_id == owner, KanbanCard.folded_into.is_(None), *_session_scope(owner),
        (ConversationSession.id == ident) | (KanbanCard.id == ident) | (ConversationSession.id == folded))
    found = (await db.execute(query.with_for_update() if lock else query)).first()
    if not found:
        raise LookupError("チャットが見つかりません")
    talk, card = found
    members = select(ChatMember).where(ChatMember.chat_id == talk.id).order_by(ChatMember.created_at, ChatMember.id)
    if lock:
        members = members.order_by(None).order_by(ChatMember.id).with_for_update()
    return Chat(talk, card, list(await db.scalars(members)))


async def _join(db: Any, chat: Chat, text: str, *, author: ChatMember | None) -> None:
    from . import engine, people

    if "@" not in text and "＠" not in text:
        return
    config = db.info.get("chat_config")
    choices = await asyncio.to_thread(people.catalog, config if config is not None else engine.engine().server.config)
    taken = {name.casefold() for member in chat.members for name in (member.handle, *member.options.get("names", ()))}
    available = {item.handle: item for item in (*choices.members, *choices.models)
                 if item.handle.casefold() not in taken and not item.off}
    names, _ = rules.mentions(text, [*available, *(member.handle for member in chat.members)])
    for name in names:
        if name not in available:
            continue
        choice = available[name]
        if chat.card.options.get("local") and choice.id not in ("aoidots", "local_llm") and not choice.id.startswith("local/"):
            if author is None:
                raise ValueError(f"このPCの中だけで進めるため、@{name} は呼べません")
            # A worker's final reply must remain recordable during recovery.
            continue
        writes = not chat.card.options.get("read_only") and (author is None or author.writes)
        if not writes and choice.id in people.UNRESTRICTED and await people.needs_read_guard(chat.card.folder):
            if author is None:
                raise ValueError(f"@{name} は読み取り専用で作業できません")
            continue
        member = ChatMember(id=uuid.uuid4(), chat_id=chat.id, handle=name, folder=chat.card.folder, writes=writes,
                            options={"logo": choice.logo, "label": choice.label, "hears": choice.hears,
                                     "own_folder": writes,
                                     **({"invited": True, "parent_member_id": str(author.id)} if author else {})},
                            **people.nomination(choice))
        db.add(member)
        chat.members.append(member)
    await db.flush()


async def write(db: Any, chat: Chat, by: str | ChatMember, text: str, *, kind: Literal["say", "note", "decision", "ask", "answer", "made", "record"] = "say",
                to: Iterable[Any] = (), reply_to: Any = None, refs: Iterable[Mapping[str, Any]] = (), attachments: Iterable[Mapping[str, Any]] = (),
                made: Iterable[Any] = (), ask_id: Any = None, decision_id: Any = None, first: bool = False, wake: bool = True,
                client_message_id: str | None = None, run: Mapping[str, Any] | None = None,
                mentions: bool = True) -> ConversationMessage:
    """Write the message and all deliveries in the caller's transaction. Lock the session clock even for engine notes."""
    from .made import makers

    talk = chat.session
    sender = by if isinstance(by, str) else str(by.id)
    author = chat.member(sender)
    if sender not in (rules.OWNER, NOTE) and not author:
        raise LookupError("担当が見つかりません")
    clock = await db.scalar(select(ConversationSession.last_activity).where(ConversationSession.id == chat.id).with_for_update())
    if client_message_id:
        prior = await chat.previous(db, client_message_id)
        if prior:
            if prior.content != text or prior.sender_id != sender:
                raise ValueError("同じ送信番号で本文または発言者が変わっています")
            if prior.deleted_at:
                raise ValueError("この発言は取り消しました")
            return prior
    reply = None
    if reply_to:
        reply = await db.scalar(select(ConversationMessage).where(ConversationMessage.id == uuid.UUID(str(reply_to)),
                                ConversationMessage.session_id == chat.id, ConversationMessage.deleted_at.is_(None)))
        if not reply:
            raise LookupError("返信先の発言が見つかりません")
    refs, targets = list(refs), [str(item) for item in to]
    if any(not chat.member(target) for target in targets):
        raise LookupError("宛先の担当が見つかりません")
    addressed = kind == "say" and mentions
    if addressed and wake and sender != NOTE and chat.card.source != "cli_session":
        await _join(db, chat, text, author=author)
    earlier = {name: str(m.id) for m in chat.members for name in m.options.get("names", ())}
    if addressed and earlier:
        called, _ = rules.mentions(text, [*earlier, *(m.handle for m in chat.members)])
        targets += [earlier[name] for name in called if name in earlier]
    recipients = {str(m.id): chat.recipient(m.id) for m in chat.members}
    who = [rules.Who(str(m.id), m.handle, m.lead, recipients[str(m.id)].state == "stopped") for m in chat.members]
    if kind == "decision":
        running = await db.scalars(select(ChatTurn.member_id).where(
            ChatTurn.chat_id == chat.id, ChatTurn.state.in_(("starting", "running")), ChatTurn.stop_at.is_(None)))
        reading = rules.decided(who, map(str, running), by=sender)
    else:
        writers = await makers(db, chat, refs) if refs and sender == rules.OWNER else []
        reading = rules.readers(sender, text if addressed else "", who, to=targets,
                                reply_to=reply.sender_id if reply else None, makers=map(str, writers))
    at = max(datetime.utcnow(), clock + timedelta(microseconds=1)) if clock else datetime.utcnow()
    data = {"kind": kind, "by": sender, "refs": refs, "attachments": list(attachments), "made": list(map(str, made)),
            "ask_id": str(ask_id) if ask_id else None, "decision_id": str(decision_id) if decision_id else None,
            **(run or {})}
    if data.get("run_id"):
        data["run_id"] = str(data["run_id"])
    if sender == rules.OWNER and kind == "say" and not talk.message_count:
        data["request"] = True
    if author:
        data["logo"] = (author.options or {}).get("logo") or author.assignee or ""
        data.setdefault("model", (author.route or {}).get("model") or author.wanted_model)
    msg = ConversationMessage(id=uuid.uuid4(), session_id=chat.id, role="user" if sender == rules.OWNER else "assistant",
                              sender_id=sender, sender_type="member" if author else sender,
                              sender_display_name=author.handle if author else "本人" if sender == rules.OWNER else "AoiTalk",
                              content=text, created_at=at, parent_message_id=reply.id if reply else None,
                              message_metadata={k: v for k, v in data.items() if v is not None and v != []},
                              client_message_id=client_message_id)
    db.add(msg)
    if client_message_id:
        chat._requests[client_message_id] = msg
    talk.message_count = (talk.message_count or 0) + 1
    talk.last_activity = chat.card.updated_at = at
    if sender == rules.OWNER:
        talk.last_read_at = at
        if kind == "answer" and chat.card.status == "blocked":
            chat.card.status = "queued"
            chat.card.told_status = None
    await db.flush()
    if kind == "record":
        return msg
    if author and kind == "say" and author.options.get("independent"):
        author.options = {**author.options, "independent": False}
        await db.execute(update(ChatDelivery).where(ChatDelivery.member_id == author.id, ChatDelivery.held).values(held=False))
    immediate = {recipients[key].id for key in reading.now}
    for member in chat.members:
        if member.options.get("replaced_by") or member.id == getattr(author, "id", None):
            continue
        now = wake and member.id in immediate
        held = bool(member.options.get("independent") and author and kind == "say")
        db.add(ChatDelivery(chat_id=chat.id, member_id=member.id, message_id=msg.id, created_at=at,
                            now=now, first=first or kind == "decision", held=held))
        if now and not held and member.state in ("resting", "stopped"):
            member.state = "resting" if member.kind == "window" else "ready"
    await db.flush()
    if unknown := [name for name in reading.unknown if name.casefold() not in map(str.casefold, earlier)]:
        names = "、".join("@" + name for name in unknown)
        await write(db, chat, NOTE, f"{names} を呼べませんでした。担当の一覧で名前と利用状況を確認してください。", kind="note", wake=False)
    return msg


async def publish(server: Any, owner: Any, *events: Mapping[str, Any]) -> None:
    """Broadcast only after commit. A disconnected screen catches up from the database."""
    for event in events:
        message = event.get("message")
        if message and message.get("kind") == "say" and message.get("by") not in (rules.OWNER, NOTE):
            from .owner import schedule_title

            schedule_title(server, owner, event["chat_id"])
        try:
            await server.manager.broadcast(dict(event), user_id=str(owner))
        except (ConnectionError, RuntimeError):
            logging.getLogger(__name__).debug("Chat screen disconnected", exc_info=True)
