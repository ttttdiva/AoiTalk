"""Authorized task counts. Conditions follow Web's FilterRules.tsx."""

from collections import Counter
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import String, and_, cast, false, func, or_, select, true
from sqlalchemy.orm import load_only, selectinload

from ...memory.models import Project, Tag, Task, TaskAssignee, TaskTag, User
from ._shared import LEGACY_STATUS_MAP, TaskManagementError
from .effective_state import effective_states


def _canon_status(value: str) -> str:
    raw = (value or "").strip().lower()
    return LEGACY_STATUS_MAP.get(raw, raw)


def _expand_status_values(values: list[str]) -> list[str]:
    expanded: list[str] = []
    for raw in values:
        canon = _canon_status(raw)
        if canon not in expanded:
            expanded.append(canon)
        if canon == "open" and "todo" not in expanded:
            expanded.append("todo")
    return expanded


class Rule(BaseModel):
    field: Literal["status", "priority", "project", "title", "assignee", "tag", "start_at", "end_at"]
    op: Literal["is", "is_not", "is_set", "is_not_set", "contains", "not_contains", "on_or_after", "on_or_before", "on"]
    value: str


class Conditions(BaseModel):
    logic: Literal["and", "or"]
    rules: list[Rule]
    statuses: list[str] | None = None
    excluded_statuses: list[str] = Field(default_factory=list)


def _text(rule, column):
    query = rule.value.lower().strip()
    present = and_(column.is_not(None), column != "")
    if rule.op in ("is_set", "is_not_set"):
        return present
    if rule.op in ("contains", "not_contains"):
        return and_(present, func.lower(column).contains(query, autoescape=True))
    return and_(present, func.lower(column) == query)


def _predicate(rule):
    field = rule.field
    if field in ("start_at", "end_at"):
        return _date_test(func.date(getattr(Task, field)), rule)
    if field == "tag":
        found = select(TaskTag.task_id).join(Tag, Tag.id == TaskTag.tag_id).where(
            TaskTag.task_id == Task.id, _text(rule, Tag.name)
        ).correlate(Task).exists()
    elif field == "assignee":
        name = func.coalesce(func.nullif(User.display_name, ""), func.nullif(User.username, ""),
                             cast(User.id, String))
        found = select(TaskAssignee.task_id).join(User, User.id == TaskAssignee.user_id).where(
            TaskAssignee.task_id == Task.id, _text(rule, name)
        ).correlate(Task).exists()
    elif field == "project":
        found = or_(_text(rule, cast(Task.project_id, String)), _text(rule, Project.name))
    elif field == "status" and rule.op in ("is", "is_not"):
        expanded = _expand_status_values([rule.value])
        found = and_(Task.status.is_not(None), func.lower(Task.status).in_(expanded))
    else:
        found = _text(rule, getattr(Task, field))
    return ~found if rule.op in ("is_not", "is_not_set", "not_contains") else found


def _date_test(value, rule):
    is_column = value is not None and not isinstance(value, date)
    if rule.op in ("is_set", "is_not_set"):
        if not is_column:
            return (value is not None) == (rule.op == "is_set")
        return value.is_not(None) if rule.op == "is_set" else value.is_(None)
    if value is None:
        return False
    query = rule.value.strip().lower()
    try:
        ref = date.fromisoformat(query)
    except (ValueError, OverflowError):
        return false() if is_column else False
    if rule.op == "on_or_after":
        return value >= ref
    if rule.op == "on_or_before":
        return value <= ref
    if rule.op == "on":
        return value == ref
    return false() if is_column else False


def _effective_match(task, state, rule):
    if rule.field == "status":
        same = _canon_status(state.status) == _canon_status(rule.value)
        return not same if rule.op == "is_not" else same
    if rule.field == "start_at":
        value = state.display_start or task.start_at
    else:
        value = state.display_end or task.end_at
    return _date_test(value.date() if value else None, rule)


async def aggregate_counts(session, stmt, rules, day):
    try:
        conditions = Conditions.model_validate_json(rules) if rules is not None else Conditions(logic="and", rules=[])
        if day:
            date.fromisoformat(day)
    except ValueError as exc:
        raise TaskManagementError("Invalid task rules or day") from exc

    projects, spaces = Counter(), Counter()

    def add(project, space, count):
        projects[str(project)] += count
        if space is not None:
            spaces[str(space)] += count

    if stmt is None:
        return {"projects": {}, "spaces": {}, "total": 0}

    every = conditions.logic == "and"
    combine = and_ if every else or_
    effective_fields = {"status", "start_at", "end_at"}
    dynamic = [r for r in conditions.rules if r.field in effective_fields]
    static = [r for r in conditions.rules if r.field not in effective_fields]
    grouped = stmt.with_only_columns(Task.project_id, Project.space_id, func.count())
    if conditions.rules:
        grouped = grouped.where(combine(*(_predicate(r) for r in conditions.rules)))
    if conditions.statuses is not None:
        grouped = grouped.where(Task.status.in_(_expand_status_values(conditions.statuses)))
    if conditions.excluded_statuses:
        grouped = grouped.where(Task.status.not_in(_expand_status_values(conditions.excluded_statuses)))
    needs_effective = bool(dynamic or conditions.excluded_statuses or conditions.statuses is not None)
    if needs_effective:
        grouped = grouped.where(~Task.recurrence_rule.has())
    for row in (await session.execute(grouped.group_by(Task.project_id, Project.space_id))).all():
        add(*row)

    # Only recurrence-dependent rules need the same generated next occurrence
    # as compact. Read just the inputs to effective_states in bounded batches.
    if needs_effective:
        excluded_canon = {_canon_status(s) for s in conditions.excluded_statuses}
        allowed_canon = (
            {_canon_status(s) for s in conditions.statuses}
            if conditions.statuses is not None
            else None
        )
        matches = combine(true() if every else false(), *(_predicate(r) for r in static))
        series = stmt.where(Task.recurrence_rule.has()).options(
            load_only(Task.id, Task.project_id, Task.status, Task.all_day, Task.start_at, Task.end_at),
            selectinload(Task.recurrence_rule),
        ).add_columns(Project.space_id, matches).order_by(Task.id)
        if every:
            series = series.where(matches)
        batch_size = 100
        page = series
        while True:
            rows = (await session.execute(page.limit(batch_size))).all()
            if not rows:
                break
            states = await effective_states(session, (row[0] for row in rows))
            for task, space, matched in rows:
                status = _canon_status(states[task.id].status)
                if status in excluded_canon:
                    continue
                if allowed_canon is not None and status not in allowed_canon:
                    continue
                tests = (_effective_match(task, states[task.id], rule) for rule in dynamic)
                include = not conditions.rules or (all(tests) if every else matched or any(tests))
                if include:
                    add(task.project_id, space, 1)
            if len(rows) < batch_size:
                break
            page = series.where(Task.id > rows[-1][0].id)

    return {"projects": dict(projects), "spaces": dict(spaces), "total": sum(projects.values())}
