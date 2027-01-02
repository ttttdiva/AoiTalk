"""The owner's questions, work to look at, current work and diary."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any
import uuid

from sqlalchemy import DateTime, and_, cast, func, or_, select

from src.api.schemas import chats as shapes
from src.memory.models import ChatAsk, ChatMade, ConversationSession, KanbanCard
from src.services.aoidots_kanban import paused

from . import asks, day, shape, store


def _cards(owner):
    return select(KanbanCard, ConversationSession).join(
        ConversationSession, ConversationSession.id == KanbanCard.chat_id
    ).where(*store.visible(owner))


async def _work(db, owner):
    card, thread = KanbanCard, ConversationSession
    ended = func.coalesce(card.finished_at, card.updated_at)
    asking = select(ChatAsk.id).where(ChatAsk.chat_id == card.chat_id, ChatAsk.state == "open").exists()
    query = _cards(owner).where(or_(
        card.status.in_(("running", "queued")),
        and_(card.status == "blocked", ~asking),
        and_(card.status == "failed", or_(thread.last_read_at.is_(None), thread.last_read_at < ended))
    )).order_by(card.priority.desc(), card.updated_at.desc(), card.id)
    chats = [store.Chat(thread, card) for card, thread in await db.execute(query)]
    groups = {"running": [], "queued": [], "failed": []}
    for row in await shape.rows(db, chats):
        groups["failed" if row.status == "blocked" else row.status].append(row)
    return groups


async def _look(db, owner):
    card, thread, made = KanbanCard, ConversationSession, ChatMade
    # Keep the total in the same snapshot as the first page. Do not load every version of every result.
    live = cast(made.landed["live"].as_string(), DateTime)
    unseen = and_(made.seen_at.is_(None), made.undo_state.is_distinct_from("undone"))
    facts = select(
        made.chat_id, func.count().label("total"), func.count().filter(made.kind == "diff").label("diffs"),
        func.count().filter(unseen).label("unseen"), func.max(live).filter(unseen).label("live"),
    ).where(made.owner_id == owner).group_by(made.chat_id).subquery()
    at = func.coalesce(facts.c.live, card.finished_at, card.updated_at)
    finished = and_(card.status == "done", func.coalesce(facts.c.diffs, 0) == 0,
                    or_(facts.c.total.is_(None), facts.c.unseen > 0))
    query = _cards(owner).outerjoin(facts, facts.c.chat_id == card.chat_id).where(
        or_(facts.c.live.is_not(None), finished), or_(thread.last_read_at.is_(None), thread.last_read_at < at)
    ).with_only_columns(card.chat_id, card.title, card.summary, at, func.count().over()).order_by(
        at.desc(), card.id).limit(12)
    rows = (await db.execute(query)).all()
    if not rows:
        return [], 0
    query = select(made).where(made.owner_id == owner, made.chat_id.in_([row.chat_id for row in rows]), unseen,
                               or_(made.kind != "diff", live.is_not(None))).order_by(made.created_at.desc())
    items = defaultdict(list)
    for item in await shape.made(db, list(await db.scalars(query))):
        items[item.chat_id].append(item)
    looks = []
    for ident, title, summary, when, _ in rows:
        results = items[str(ident)]
        looks.append(shapes.Look(chat_id=str(ident), title=title, summary=shape.summary(summary),
                                 unsure=next((item.unsure for item in results if item.unsure), None),
                                 at=when.isoformat() + "Z", made=results))
    return looks, rows[0][-1] - len(rows)


async def _board(server, owner):
    async with store.session(server) as db:
        return await _work(db, owner), await _look(db, owner)


async def show(server: Any, owner: uuid.UUID) -> shapes.Today:
    if clock := getattr(getattr(server, "_automation_runtime", None), "day", None):
        clock.today(owner)
    waiting, diary, (groups, (look, more)) = await asyncio.gather(
        asks.waiting(server, owner), day.diary(server, owner, limit=20), _board(server, owner))
    return shapes.Today(asks=waiting, look=look, look_more=more, diary=diary.entries,
                        paused=paused(server.config), **groups)
