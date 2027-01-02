from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from ...memory.models.tasks import TaskOccurrence
from .due_completion import _auto_close_now
from ..work_intelligence import _CLOSED_TASK_STATUSES
from ._shared import MAX_RECURRENCE_HORIZON_DAYS, TaskManagementError, build_occurrence_schedule


@dataclass
class EffectiveState:
    is_recurring: bool
    status: str
    current_occurrence_start_at: datetime | None = None
    current_occurrence_end_at: datetime | None = None
    next_occurrence_at: datetime | None = None
    last_occurrence_start_at: datetime | None = None
    last_occurrence_status: str | None = None

    display_start: datetime | None = None
    display_end: datetime | None = None
    display_all_day: bool | None = None

    def display_dates(self, task):
        start = self.display_start or task.start_at
        end = self.display_end or task.end_at
        return {
            "effective_start_at": start.isoformat() if start else None,
            "effective_end_at": end.isoformat() if end else None,
            "effective_all_day": bool(task.all_day if self.display_all_day is None else self.display_all_day),
        }

    def recurrence(self, rule):
        return {
            "rrule": rule.rrule,
            "current_occurrence_start_at": self.current_occurrence_start_at.isoformat() if self.current_occurrence_start_at else None,
            "next_occurrence_at": self.next_occurrence_at.isoformat() if self.next_occurrence_at else None,
            "last_occurrence_start_at": self.last_occurrence_start_at.isoformat() if self.last_occurrence_start_at else None,
            "last_occurrence_status": self.last_occurrence_status,
        }


async def effective_states(session, tasks, *, now=None) -> dict[UUID, EffectiveState]:
    now = _auto_close_now(now)
    tasks = list(tasks)
    recurring = [task for task in tasks if getattr(task, "recurrence_rule", None) is not None]
    by_task = {task.id: [] for task in recurring}
    if recurring:
        result = await session.execute(select(TaskOccurrence).where(
            TaskOccurrence.task_id.in_(by_task), TaskOccurrence.deleted_at.is_(None)
        ).order_by(TaskOccurrence.start_at, TaskOccurrence.id).execution_options(autoflush=False))
        for occurrence in result.scalars().all():
            by_task[occurrence.task_id].append(occurrence)
    states = {}
    for task in tasks:
        rule = getattr(task, "recurrence_rule", None)
        task_status = "open" if task.status == "todo" else task.status
        state = EffectiveState(rule is not None, task_status)
        states[task.id] = state
        if rule is None:
            continue
        occurrences = by_task[task.id]
        if not occurrences:
            continue
        # A skip records the original slot of a cancellation or move. It is
        # neither an active item nor a completed item in the user's history.
        live = [o for o in occurrences if getattr(o, "source_kind", None) != "recurrence_skip"]
        past = [o for o in live if o.start_at <= now]
        if past:
            state.last_occurrence_start_at = past[-1].start_at
            state.last_occurrence_status = "open" if past[-1].status == "todo" else past[-1].status
        pending = [o for o in live if (o.status or '').strip().lower() not in _CLOSED_TASK_STATUSES]
        if pending:
            current = pending[0]
            state.display_start = current.start_at
            state.display_end = getattr(current, "end_at", None)
            state.display_all_day = getattr(current, "all_day", None)
            if current.start_at <= now:
                state.status = "open" if current.status == "todo" else current.status
                state.current_occurrence_start_at = current.start_at
                state.current_occurrence_end_at = getattr(current, "end_at", None)
            else:
                state.status = 'waiting_next_occurrence'
                state.next_occurrence_at = current.start_at
            continue
        boundary = max(now, occurrences[-1].start_at)
        state.status = 'waiting_next_occurrence'
        # A finite rule whose count or date is exhausted cannot have another turn.
        ended = rule.recur_forever is False and (
            (rule.end_date is not None and rule.end_date < now)
            or (rule.end_count is not None and rule.end_count <= 1)
        )
        try:
            schedule = build_occurrence_schedule(
                start_at=task.start_at, end_at=task.end_at,
                recurrence_rrule=rule.rrule, all_day=bool(task.all_day),
                horizon_days=MAX_RECURRENCE_HORIZON_DAYS, base_now=boundary,
                skip_weekend=bool(rule.skip_weekend), skip_holiday=bool(rule.skip_holiday),
                skip_mode=rule.skip_mode or 'shift_forward',
            )
        except (TaskManagementError, OverflowError):
            schedule = []
        if not ended:
            future = [item for item in schedule if item.start_at > boundary and
                      (rule.recur_forever is not False or rule.end_date is None or item.start_at <= rule.end_date)]
            if future:
                next_slot = min(future, key=lambda item: item.start_at)
                state.next_occurrence_at = state.display_start = next_slot.start_at
                state.display_end = getattr(next_slot, "end_at", None)
                state.display_all_day = getattr(next_slot, "all_day", None)
        if state.next_occurrence_at is None and ended:
            state.status = 'closed'
    return states
