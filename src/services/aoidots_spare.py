"""Start just one of the owner's tagged tasks when capacity becomes available."""
from __future__ import annotations

from sqlalchemy import case, func, select

from src.api.schemas.chats import ChatStart
from src.memory.models import KanbanCard, Tag, Task, TaskTag

from .chats import owner as chats

TAG = "空いたらAoiDots"
SPARE = "spare"


async def start(server, board, owner):
    from .aoidots_kanban import OPEN, paused, work

    if paused(board.config):
        return
    async with board.session() as db:
        cards = (await db.scalars(select(KanbanCard).where(
            *work(owner), KanbanCard.status.in_(OPEN)))).all()
        if any(c.status == "queued" for c in cards) or sum(
                c.status == "blocked" and c.source == SPARE for c in cards) >= 5:
            return
        if await board.engine.full(db):
            return
        found = (await db.scalars(
            select(Task.id).join(TaskTag, TaskTag.task_id == Task.id).join(Tag, Tag.id == TaskTag.tag_id)
            .where(Tag.name == TAG, Tag.created_by == owner, Task.status.in_(("open", "in_progress", "blocked")),
                   Task.deleted_at.is_(None), Task.archived_at.is_(None),
                   ~select(KanbanCard.id).where(KanbanCard.task_id == Task.id, KanbanCard.folded_into.is_(None)).exists())
            .order_by(case({"urgent": 0, "high": 1, "medium": 2, "normal": 2, "low": 4}, value=func.lower(Task.priority), else_=3),
                      Task.created_at, Task.id).limit(1))).first()
    if found is not None:
        return await chats.start(server, owner, ChatStart(task_id=str(found), client_message_id=f"spare:{found}"),
                                 source=SPARE)
