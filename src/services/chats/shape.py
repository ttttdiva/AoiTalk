"""Bulk projections for the chat screens."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
import re
from typing import Any

from sqlalchemy import UUID, any_, cast, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import load_only

from src.api.schemas import chats as shapes
from src.memory.models import (
    ChatAsk,
    ChatDecision,
    ChatDelivery,
    ChatMade,
    ChatMember,
    ChatTurn,
    ConversationMessage,
    ConversationSession,
    KanbanCard,
    Project,
)

from src.security.field_crypto import FieldCryptoError

from . import names, rules
from .store import Chat


def stamp(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def ident(value: Any) -> str | None:
    return str(value) if value else None


def brief(text: str) -> str:
    return " ".join(text[:500].split())[:120]


def summary(text: str | None) -> str:
    """Use the first sentence of the body, skipping Markdown headings and handover headers."""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith(("#", "```")):
            continue
        line = re.sub(r"^(?:>\s*|[-*+]\s+|\d+[.)]\s+)+", "", line)
        line = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"[*~`]|__", "", line).strip()
        if not line or re.match(r"^(担当|終わり方|最後に書いていたこと|受け持ち)\s*[:：　]", line):
            continue
        return brief(re.split(r"(?<=[。！？])|(?<=[.!?])\s", line, maxsplit=1)[0])
    return ""


def problem(text: str | None) -> str | None:
    if text and not re.search(r"[ぁ-んァ-ヶ一-龠]", text):
        return "作業を続けられませんでした"
    return text


def _ids(ids):
    return any_(cast(list(ids), ARRAY(UUID)))


async def opened(db: Any, ids: Sequence[Any]) -> dict:
    return {t.member_id: t for t in await db.scalars(select(ChatTurn).where(
        ChatTurn.chat_id == _ids(ids), ChatTurn.state != "settled", ChatTurn.stop_at.is_(None)))}


def _line(card: KanbanCard, members: list[ChatMember], labels: dict, turns: dict, question: str, last: ConversationMessage | None,
          until: datetime | None) -> str:
    if card.status == "failed":
        return problem(card.error) or "作業を続けられませんでした"
    if card.status == "cancelled":
        return ""
    if question:
        return question
    if card.status == "blocked":
        return (card.error or "").strip() or "止まっています"
    if card.status == "running":
        for person in members:
            if turn := turns.get(person.id):
                return f"{labels[person.id]}：{turn.doing or '作業中'}"
    if card.status == "queued":
        waiting = next((m for m in members if m.state == "waiting" and m.waits_until == until), None)
        if waiting:
            reason = problem(waiting.error) or "空き待ち"
            return reason if waiting.handle == "担当" else f"{labels[waiting.id]}：{reason}"
        return "開始を待っています"
    if card.status == "done":
        from ..aoidots_kanban import LEFT, left_over

        if rest := card.options.get(LEFT, left_over(card.summary)):
            return summary(rest)
    said, report = summary(last.content if last else ""), summary(card.summary)
    return report or said if card.status == "done" else said or report  # After the report only small notes come.


async def rows(db: Any, chats: Sequence[Chat], *, turns: dict | None = None) -> list[shapes.ChatRow]:
    if not chats:
        return []
    from ..aoidots_kanban import paused
    from ..outbound_privacy_service import effective_privacy_mode

    config = db.info.get("chat_config")
    stopped = paused(config)
    ids = [chat.id for chat in chats]
    projects = {chat.card.project_id for chat in chats if chat.card.project_id}
    details = {p.id: p for p in await db.execute(select(Project.id, Project.name, Project.project_metadata)
               .where(Project.id.in_(projects)))} if projects else {}
    origins = {chat.card.conversation_id for chat in chats if chat.card.conversation_id}
    contexts = {(t.id, t.user_id): t.context for t in await db.execute(select(
        ConversationSession.id, ConversationSession.user_id, ConversationSession.context
    ).where(ConversationSession.id == _ids(origins)))} if origins else {}
    if turns is None:
        turns = await opened(db, ids)
    people = {chat.id: list(chat.members) for chat in chats}
    missing = [key for key, members in people.items() if not members]
    if missing:
        query = select(ChatMember).where(ChatMember.chat_id == _ids(missing)).options(load_only(
            ChatMember.chat_id, ChatMember.handle, ChatMember.kind, ChatMember.assignee, ChatMember.wanted_model,
            ChatMember.options, ChatMember.route, ChatMember.created_at,
            ChatMember.state, ChatMember.waits_until, ChatMember.error, ChatMember.lead, ChatMember.updated_at))
        for item in await db.scalars(query):
            people[item.chat_id].append(item)
    for members in people.values():
        # Sort the copies, preserving lock order on the chat itself.
        members.sort(key=lambda m: m.id)
        members.sort(key=lambda m: (m.lead, m.state == "running", m.updated_at), reverse=True)
    questions = defaultdict(list)
    for ask in await db.scalars(select(ChatAsk).where(ChatAsk.chat_id == _ids(ids), ChatAsk.state == "open").order_by(ChatAsk.created_at)):
        questions[ask.chat_id].append(ask)
    # One ordered index lookup per session in a single query, independent of the size of its history.
    msg = ConversationMessage
    newest = select(msg.id).where(msg.session_id == ConversationSession.id, msg.deleted_at.is_(None),
        msg.message_metadata["kind"].as_string().is_distinct_from("record")).order_by(
        msg.created_at.desc(), msg.id.desc()).limit(1).correlate(ConversationSession).scalar_subquery()
    previews = [chat.id for chat in chats if chat.card.status in ("done", "running")]
    latest = {m.session_id: m for m in await db.scalars(select(msg).where(
        msg.id.in_(select(newest).where(ConversationSession.id == _ids(previews)))))} if previews else {}
    result = []
    for chat in chats:
        talk, card = chat.session, chat.card
        project = details.get(card.project_id)
        user = str(card.owner_id)
        local = bool(card.options.get("local")) or effective_privacy_mode(
            config, user_id=user, session_context=contexts.get((card.conversation_id, user)),
            project_metadata=project.project_metadata if project else None) == "local_only"
        members, asks_here, last = people[chat.id], questions[chat.id], latest.get(chat.id)
        labels = names.labels(members)
        until = min((m.waits_until for m in members if m.state == "waiting" and m.waits_until), default=None)
        paused_here = stopped and card.status == "queued"
        try:
            line = "一時停止中" if paused_here else _line(
                card, members, labels, turns, asks_here[0].question if asks_here else "", last, until)
        except (FieldCryptoError, UnicodeDecodeError):
            result.append(shapes.ChatRow(id=str(chat.id), card_id=str(card.id), unavailable=True, local=local,
                title="この会話は開けません", status=card.status, created_at=stamp(card.created_at),
                updated_at=stamp(card.updated_at)))
            continue
        result.append(shapes.ChatRow(
            id=str(chat.id), card_id=str(card.id), local=local, title=card.title, status=card.status, line=brief(line), paused=paused_here,
            members=[shapes.ChatFace(handle=m.handle, logo=_logo(m), label=labels[m.id], model=_face_model(m), state=m.state) for m in members],
            asks=len(asks_here), unread=bool(talk.message_count and (not talk.last_read_at or talk.last_activity > talk.last_read_at)),
            pinned=talk.is_pinned, priority=card.priority, source=card.source, task_id=ident(card.task_id),
            project_id=ident(card.project_id), project_name=project.name if project else None, waits_until=stamp(until),
            created_at=stamp(card.created_at), updated_at=stamp(card.updated_at), finished_at=stamp(card.finished_at)))
    return result


def _provider(value: Any) -> str:
    key = str(value or "").strip().replace("_", "-").lower()
    return "" if not key or key == "aoidots" else key


def _logo(row: ChatMember) -> str:
    route = row.route or {}
    for candidate in (route.get("provider"), route.get("executor"), row.options.get("logo"), row.assignee):
        value = str(candidate or "").strip()
        if value and _provider(value):
            return value
    return ""


def _face_model(row: ChatMember) -> str | None:
    route = row.route or {}
    provider = _provider(route.get("provider") or route.get("executor") or row.assignee)
    model = route.get("model") or row.wanted_model
    if not provider and model and "/" in model:
        head, rest = model.split("/", 1)
        if _provider(head) in names.PROVIDERS:
            provider, model = _provider(head), rest
    if not provider and not model:
        return None
    billing = (route.get("options") or {}).get("billing")
    title = names.named(provider, model, billing) if provider in names.PROVIDERS else names.model("", model or "")
    return title or None


async def labels(db: Any, chat_id: Any) -> dict:
    """For a caller that holds only one member of the chat."""
    return names.labels(await db.scalars(select(ChatMember).where(ChatMember.chat_id == chat_id)))


def member(row: ChatMember, labels: dict, *, unread: int = 0, turn: ChatTurn | None = None) -> shapes.ChatMember:
    choice, route = row.choice or {}, row.route or {}
    return shapes.ChatMember(
        id=str(row.id), handle=row.handle, kind=row.kind, logo=_logo(row),
        label=labels[row.id], model=route.get("model") or row.wanted_model,
        assignee=row.assignee, wanted_model=row.wanted_model,
        lead=row.lead, purpose=row.purpose, state=row.state, doing=turn.doing if turn else None,
        run_id=ident(turn.run_id) if turn else None, started_at=stamp(turn.started_at or turn.created_at) if turn else None, waits_until=stamp(row.waits_until),
        error=problem(row.error), hears="asks" if row.kind == "window" else row.options.get("hears", "after"),
        turns=row.turns, unread=unread, named=bool(row.assignee or row.wanted_model or row.options.get("named")),
        chosen_by=choice.get("reason"), passed_over=choice.get("passed") or [], folder=row.folder,
        branch=(row.worktree or {}).get("branch"))


def decision(row: ChatDecision, chat: Chat) -> shapes.ChatDecision:
    author = chat.member(row.member_id)
    return shapes.ChatDecision(id=str(row.id), text=row.text, by=ident(row.member_id) or rules.OWNER,
                               handle=names.labels(chat.members)[author.id] if author else "本人", refs=row.refs or [], at=stamp(row.created_at))


def in_windows(members):
    return {ident for m in members if m.kind == "window"
            for ident in (m.options.get("batch") or {}).get("ids", ())}


async def messages(db: Any, chat: Chat, found: Sequence[ConversationMessage]) -> list[shapes.ChatMessage]:
    if not found:
        return []
    targets = {m.parent_message_id for m in found if m.parent_message_id}
    replies = {m.id: shapes.ReplyTo(id=str(m.id), handle=m.sender_display_name or "", text=brief(m.content))
               for m in await db.scalars(select(ConversationMessage).where(
                   ConversationMessage.session_id == chat.id, ConversationMessage.deleted_at.is_(None),
                   ConversationMessage.id.in_(targets)))} if targets else {}
    deliveries = defaultdict(list)
    for delivery in await db.scalars(select(ChatDelivery).where(ChatDelivery.chat_id == chat.id,
                                     ChatDelivery.message_id.in_([m.id for m in found])).order_by(ChatDelivery.member_id)):
        deliveries[delivery.message_id].append(delivery)
    shown = defaultdict(dict)  # The newest version of each thing that came with a message.
    for key, message, ident_ in await db.execute(select(ChatMade.key, ChatMade.message_id, ChatMade.id).where(
            ChatMade.chat_id == chat.id, ChatMade.message_id.in_([m.id for m in found])).order_by(ChatMade.version)):
        shown[message][key] = str(ident_)
    result = []
    sent_to_windows = in_windows(chat.members)
    for msg in found:
        data = msg.message_metadata or {}
        sent = deliveries[msg.id]
        reads = [shapes.Heard(member_id=str(d.member_id), state="heard" if d.state == "heard" else "now" if d.now else "later")
                 for d in sent]
        sender = msg.sender_id or data.get("by") or (rules.OWNER if msg.role == "user" else "note")
        author = chat.member(sender)
        result.append(shapes.ChatMessage(
            id=str(msg.id), at=stamp(msg.created_at), kind=data.get("kind", "say"), by=sender,
            handle=msg.sender_display_name or "", logo=data.get("logo") or (_logo(author) if author else ""), text=msg.content, reads=reads,
            reply_to=replies.get(msg.parent_message_id), refs=data.get("refs", []), attachments=data.get("attachments", []),
            made=list(dict.fromkeys([*data.get("made", []), *shown[msg.id].values()])), ask_id=data.get("ask_id"), decision_id=data.get("decision_id"),
            model=data.get("model"), run_id=data.get("run_id"), seconds=data.get("seconds"), tools=data.get("tools"),
            client_message_id=msg.client_message_id, can_withdraw=sender == rules.OWNER and data.get("kind", "say") == "say"
            and not data.get("request") and str(msg.id) not in sent_to_windows and all(d.state == "pending" for d in sent)))
    return result


async def _labels(db: Any, found: Sequence[Any]):
    ids = {row.chat_id for row in found}
    titles = {key: (title, surface) for key, title, surface in await db.execute(select(ConversationSession.id,
                  func.coalesce(KanbanCard.title, ConversationSession.title), ConversationSession.context["surface"].as_string())
                  .outerjoin(KanbanCard, KanbanCard.chat_id == ConversationSession.id).where(ConversationSession.id.in_(ids)))}
    people = defaultdict(list)
    for member in await db.scalars(select(ChatMember).where(ChatMember.chat_id == _ids(ids))):
        people[member.chat_id].append(member)
    return titles, {key: name for members in people.values() for key, name in names.labels(members).items()}


async def asks(db: Any, found: Sequence[ChatAsk]) -> list[shapes.Ask]:
    if not found:
        return []
    titles, people = await _labels(db, found)
    answered = [a.message_id for a in found if a.message_id]
    pending = set(await db.scalars(select(ChatDelivery.message_id).where(
        ChatDelivery.message_id.in_(answered)).group_by(ChatDelivery.message_id)
        .having(func.bool_and(ChatDelivery.state == "pending")))) if answered else set()
    if pending:
        windows = await db.scalars(select(ChatMember).where(ChatMember.kind == "window",
                                   ChatMember.chat_id == _ids({a.chat_id for a in found})))
        sent = in_windows(windows)
        pending = {ident for ident in pending if str(ident) not in sent}

    def project(a: ChatAsk) -> shapes.Ask:
        return shapes.Ask(
            id=str(a.id), chat_id=str(a.chat_id), chat_title=titles[a.chat_id][0] or "AoiDots",
            place="chat" if titles[a.chat_id][1] == "chat" else "desk",
            member_id=ident(a.member_id), handle=people.get(a.member_id, "AoiDots"), kind=a.kind, question=a.question,
            about=a.about or "", choices=a.choices or [], url=(a.target or {}).get("url"), refs=a.refs or [], state=a.state,
            folder=(a.target or {}).get("folder"), version=a.version, answer=a.answer, choice=a.choice,
            can_reopen=a.state == "answered" and a.message_id in pending and not (a.target or {}).get("folder"),
            at=stamp(a.created_at), answered_at=stamp(a.answered_at))

    result = []
    for ask in found:
        try:
            result.append(project(ask))
        except (FieldCryptoError, UnicodeDecodeError):
            result.append(shapes.Ask(id=str(ask.id), chat_id=str(ask.chat_id), chat_title="この会話は開けません",
                                     kind=ask.kind, unavailable=True, question="この会話は開けません",
                                     state=ask.state, version=ask.version,
                                     at=stamp(ask.created_at)))
    return result


async def made(db: Any, found: Sequence[ChatMade]) -> list[shapes.Made]:
    if not found:
        return []
    titles, people = await _labels(db, found)
    counts = {(chat_id, key): n for chat_id, key, n in await db.execute(select(
        ChatMade.chat_id, ChatMade.key, func.count()).where(ChatMade.chat_id.in_(titles.keys())).group_by(ChatMade.chat_id, ChatMade.key))}
    items = []
    for row in found:
        land = row.landed or {}
        commits = land.get("commits") or []
        commit = land.get("commit") or (commits[-1] if commits else "")
        landed = shapes.Landed(branch=land.get("branch", ""), commit=commit, live_at=land.get("live_at") or land.get("live"),
                               error=problem(land.get("error"))) if land else None
        items.append(shapes.Made(
            id=str(row.id), chat_id=str(row.chat_id), chat_title=titles[row.chat_id][0], member_id=ident(row.member_id),
            handle=people.get(row.member_id, ""), message_id=ident(row.message_id), kind=row.kind, key=row.key,
            version=row.version, versions=counts[row.chat_id, row.key], title=row.title, unsure=row.unsure, landed=landed,
            undo_state=row.undo_state, undo_error=problem((row.undo or {}).get("error")),
            can_undo=bool(commit and row.undo_state not in ("undoing", "undone")), seen=row.seen_at is not None,
            at=stamp(row.created_at), **{k: row.data[k] for k in ("summary", "files", "added", "removed", "path", "node_id",
                                         "url", "mime", "size", "width", "height") if k in row.data}))
    return items
