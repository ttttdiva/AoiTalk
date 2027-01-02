"""Everything the members worked on, over all chats of one owner: who worked when, and what they did.

Read from the runs as they are recorded. Nothing is estimated: a run without a time is missing here.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from itertools import groupby
from typing import Any
import uuid

from sqlalchemy import and_, case, func, or_, select

from src.api.schemas import chats as shapes
from src.memory.models import AgentRun, ChatMember, ConversationSession, KanbanCard
from src.memory.models.chats import ChatTurn
from src.security.secret_redactor import SecretRedactor

from . import names, people, shape, store


# A retry may replace the run of an open turn. Only its current run is live.
_CURRENT = ((ChatTurn.chat_id == AgentRun.session_id) & (ChatTurn.member_id == AgentRun.chat_member_id)
            & (ChatTurn.run_id == AgentRun.id) & (ChatTurn.state != "settled"))
_STARTED = func.coalesce(ChatTurn.started_at, AgentRun.started_at, ChatTurn.created_at)
_LIVE = and_(ChatTurn.state.in_(("starting", "running")), ChatTurn.stop_at.is_(None),
             AgentRun.status.not_in(("succeeded", "failed", "cancelled")))


def _runs(owner: Any, *more: Any) -> tuple[Any, Any]:
    """The runs of this owner's chats, with the time each was last heard of. One that goes on is heard of now."""
    # A run that broke off is closed at the next start of AoiTalk, which can be hours after it stopped.
    heard = case((_LIVE, datetime.now(UTC).replace(tzinfo=None)),
                 (AgentRun.failure_class == "interrupted", func.coalesce(AgentRun.last_event_at, AgentRun.ended_at, _STARTED)),
                 else_=func.coalesce(AgentRun.ended_at, AgentRun.last_event_at, _STARTED))
    return heard, select(
        AgentRun.id, AgentRun.session_id, AgentRun.chat_member_id, AgentRun.model, AgentRun.status, AgentRun.failure_class,
        AgentRun.run_metadata, _STARTED.label("started_at"), AgentRun.ended_at, heard.label("heard"),
        ChatTurn.state.label("turn_state"), ChatTurn.stop_at, *more,
    ).select_from(AgentRun).join(KanbanCard, KanbanCard.chat_id == AgentRun.session_id).join(
        ConversationSession, ConversationSession.id == KanbanCard.chat_id
    ).outerjoin(ChatTurn, _CURRENT).where(*store.visible(owner), _STARTED.is_not(None))


async def _members(db: Any, rows: Any) -> tuple[dict[Any, ChatMember], dict[Any, str]]:
    """Everybody of these chats, and what each is called there."""
    chats: dict[Any, list[ChatMember]] = defaultdict(list)
    if ids := {row.session_id for row in rows}:
        for member in await db.scalars(select(ChatMember).where(ChatMember.chat_id == shape._ids(ids))):
            chats[member.chat_id].append(member)
    return ({member.id: member for own in chats.values() for member in own},
            {key: label for own in chats.values() for key, label in names.labels(own).items()})


def _run(row: Any) -> shapes.TimelineRun:
    state, reason = people.outcome(row)
    return shapes.TimelineRun(run_id=str(row.id), model=row.model, state=state, reason=reason, started_at=shape.stamp(row.started_at),
                              ended_at=None if state == "running" else shape.stamp(max(row.started_at, row.heard)))


async def overview(server: Any, owner: uuid.UUID, hours: int) -> shapes.Timeline:
    since = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=hours)
    async with store.session(server) as db:
        heard, query = _runs(owner)
        rows = (await db.execute(query.where(heard >= since).order_by(_STARTED, AgentRun.id))).all()
        members, labels = await _members(db, rows)
        busy = {row.session_id for row in rows}
        found = await db.execute(select(KanbanCard, ConversationSession).join(
            ConversationSession, ConversationSession.id == KanbanCard.chat_id
        ).where(*store.visible(owner), or_(KanbanCard.status.in_(("running", "queued", "blocked")), KanbanCard.chat_id == shape._ids(busy))))
        chats = await shape.rows(db, [store.Chat(talk, card) for card, talk in found])
    lanes: dict[str, dict[Any, list[shapes.TimelineRun]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        lanes[str(row.session_id)][row.chat_member_id].append(_run(row))
    result = []
    for chat in chats:
        own = []
        for key, runs in lanes[chat.id].items():
            member = members.get(key)
            own.append(shapes.TimelineLane(runs=runs) if member is None else shapes.TimelineLane(
                member_id=str(member.id), label=labels[member.id], logo=shape._logo(member), lead=member.lead, runs=runs))
        own.sort(key=lambda lane: not lane.lead)
        result.append(shapes.TimelineChat(chat=chat, lanes=own))
    return shapes.Timeline(since=shape.stamp(since), chats=result)


def _when(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at


async def log(server: Any, owner: uuid.UUID, *, chat_id: uuid.UUID | None = None, limit: int = 200) -> shapes.WorkLog:
    """When each run began and ended and the tools used in between, in one list.

    A tool without a recorded time stands at the end of its run, without a time.
    """
    most = max(10, limit // 5)
    async with store.session(server) as db:
        heard, query = _runs(owner, KanbanCard.title, AgentRun.progress_json["used_tools"].label("used"), *people.SPENT)
        if chat_id:
            query = query.where(AgentRun.session_id == (await store.load(db, owner, chat_id)).id)
        rows = (await db.execute(query.order_by(heard.desc(), AgentRun.id).limit(most + 1))).all()
        members, labels = await _members(db, rows)
    # An older run can only have lines from before it was last heard of: up to there the list is complete.
    rest, rows = rows[most:], rows[:most]
    lines: list[tuple[datetime, str, int, Any, dict]] = []
    for row in rows:
        ident, used = str(row.id), row.used if isinstance(row.used, list) else []
        state, reason = people.outcome(row)
        spent = "、".join(people.usage(row))
        lines.append((row.started_at, ident, 0, row, {"kind": "start", "at": row.started_at, "what": spent if state == "running" else ""}))
        for number, item in enumerate(used, 1):
            if not isinstance(item, dict) or not item.get("tool"):
                continue
            at = _when(item.get("at"))
            # Some tools are recorded to the second only, so the first may seem older than its run.
            lines.append((max(row.started_at, at or row.heard), ident, number, row, {"kind": "tool", "at": at, "used": item}))
        if state != "running":
            lines.append((row.heard, ident, len(used) + 1, row, {"kind": "end", "at": row.heard, "ok": state == "done", "state": state, "reason": reason,
                                                                    "what": spent}))
    lines.sort(key=lambda line: line[:3], reverse=True)
    whole = [line for line in lines if not rest or line[0] > rest[0].heard]
    preview = people._preview(SecretRedactor())

    def shown(line: dict) -> shapes.LogLine:
        used, at = line.pop("used", None), shape.stamp(line.pop("at"))
        if used is None:
            return shapes.LogLine(at=at, **line)
        return shapes.LogLine(kind="tool", at=at, tool=preview(used["tool"], 200), what=preview(used.get("what"), 400), ok=bool(used.get("ok", True)))

    groups = []
    for _same, group in groupby(whole[:limit], key=lambda line: (line[3].session_id, line[3].chat_member_id, line[3].model)):
        own = list(group)
        row, member = own[0][3], members.get(own[0][3].chat_member_id)
        groups.append(shapes.LogGroup(id=f"{own[-1][1]}-{own[-1][2]}", chat_id=str(row.session_id), title=row.title,
                                      label=labels[member.id] if member else "", model=row.model, lines=[shown(line[4]) for line in own]))
    return shapes.WorkLog(groups=groups, more=bool(rest) or len(whole) > limit)
