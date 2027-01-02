"""Compact task list filters applied to authorized rows before pagination."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ...memory.models import Project, Tag, Task, TaskOccurrence, TaskRecurrenceRule, TaskTag, TimeEntry
from ...task_time import get_timer_timezone, timer_api_datetime
from .due_completion import _auto_close_now


def match_text(statement, text: str):
    # Literal substring matching also handles user-entered % and _ characters.
    def matches(row):
        tags = select(TaskTag.task_id).join(Tag, Tag.id == TaskTag.tag_id).where(
            TaskTag.task_id == row.id,
            Tag.space_id == Project.space_id,
            Tag.name.icontains(text, autoescape=True),
        ).correlate(row, Project).exists()
        return or_(row.title.icontains(text, autoescape=True),
                   row.description.icontains(text, autoescape=True), tags)

    child = aliased(Task)
    child_match = select(child.id).where(
        child.parent_task_id == Task.id, child.project_id == Task.project_id,
        child.deleted_at.is_(None), child.archived_at.is_(None), matches(child),
    ).correlate(Task, Project).exists()
    return statement.where(or_(matches(Task), Project.name.icontains(text, autoescape=True), child_match))


def filter_dates(statement, *, unfinished: bool, hide_future: bool, overdue: bool):
    if not (unfinished or hide_future or overdue):
        return statement
    from ..work_intelligence import _CLOSED_TASK_STATUSES

    now = _auto_close_now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rule = aliased(TaskRecurrenceRule)
    slot = aliased(TaskOccurrence)
    earliest = (
        select(TaskOccurrence.id)
        .where(
            TaskOccurrence.task_id == Task.id,
            TaskOccurrence.deleted_at.is_(None),
            TaskOccurrence.source_kind != "recurrence_skip",
            func.lower(func.trim(TaskOccurrence.status)).not_in(_CLOSED_TASK_STATUSES),
        )
        .order_by(TaskOccurrence.start_at, TaskOccurrence.id)
        .limit(1).correlate(Task).scalar_subquery()
    )
    # Match effective_states before LIMIT/OFFSET. Removing a rule can leave
    # historical open slots, but only a series can override the task itself.
    statement = statement.outerjoin(rule, rule.task_id == Task.id).outerjoin(
        slot, and_(rule.id.is_not(None), slot.id == earliest)
    )
    has_occurrence = select(TaskOccurrence.id).where(
        TaskOccurrence.task_id == Task.id,
        TaskOccurrence.deleted_at.is_(None),
    ).correlate(Task).exists()
    no_pending = and_(rule.id.is_not(None), slot.id.is_(None), has_occurrence)
    if unfinished or overdue:
        statement = statement.where(
            ~no_pending,
            func.lower(func.trim(func.coalesce(slot.status, Task.status))).not_in(_CLOSED_TASK_STATUSES),
        )
    if hide_future:
        # An exhausted finite series displays its original dates. A series
        # awaiting an unmaterialized next turn must not use those dates.
        if not (unfinished or overdue):
            ended = and_(rule.recur_forever.is_(False), or_(rule.end_date < now, rule.end_count <= 1))
            statement = statement.where(or_(~no_pending, ended))
        start = func.coalesce(slot.start_at, Task.start_at)
        statement = statement.where(or_(start.is_(None), start < today + timedelta(days=1)))
    if overdue:
        end = func.coalesce(slot.end_at, Task.end_at)
        all_day = func.coalesce(slot.all_day, Task.all_day)
        statement = statement.where(or_(
            and_(all_day.is_(True), end < today),
            and_(all_day.is_(False), end < now),
        ))
    return statement


async def page_timing(session: AsyncSession, user_id: UUID, task_ids: list[UUID]):
    """Bound aggregate output to the displayed page and one user's active timer."""
    if not task_ids:
        return {}, {}
    scope = (
        TimeEntry.task_id.in_(task_ids),
        TimeEntry.user_id == user_id,
        TimeEntry.deleted_at.is_(None),
    )
    zone = get_timer_timezone().key
    elapsed = func.extract("epoch", func.timezone(zone, TimeEntry.ended_at)
                           - func.timezone(zone, TimeEntry.started_at))
    totals = (await session.execute(
        select(TimeEntry.task_id, func.sum(func.floor(func.greatest(0, elapsed))))
        .where(*scope, TimeEntry.ended_at.is_not(None)).group_by(TimeEntry.task_id)
    )).all()
    running = (await session.execute(
        select(TimeEntry.id, TimeEntry.task_id, TimeEntry.started_at)
        .where(*scope, TimeEntry.ended_at.is_(None))
    )).all()
    return {task_id: int(seconds) for task_id, seconds in totals}, {
        row.task_id: {
            "id": str(row.id), "task_id": str(row.task_id), "user_id": str(user_id),
            "started_at": timer_api_datetime(row.started_at), "ended_at": None,
        }
        for row in running
    }
