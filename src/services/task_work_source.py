"""Discover existing AoiTalk Tasks whose date has come, for the kanban.

The source is deliberately read-only with respect to Tasks.  It discovers a
Task only when an explicit active :class:`AgentTaskAssignment` and matching
:class:`AgentProjectGrant` exist; Space membership or text in the task cannot
grant authority.  Task mutations remain owned by ``TaskManagementService``
and the normal project ACL boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from ..jobs.models import TaskJobLink

from ..memory.models import (
    Agent,
    AgentProjectGrant,
    AgentRevision,
    AgentSpaceAssignment,
    AgentTaskAssignment,
    Task,
    TaskDependency,
)
from .project_permissions import normalize_project_member_permissions
from .task_management.due_completion import _auto_close_now, _local_wall_clock


TASK_TERMINAL_STATES = frozenset({"completed", "complete", "closed", "cancelled", "canceled", "archived", "done"})
TASK_EXECUTABLE_STATES = frozenset({"todo", "open", "in_progress", "ready", "review", "pending"})


def _uuid(value: Any) -> str | None:
    return str(value) if value is not None else None


def _normalized_state(value: Any) -> str:
    return str(value or "").strip().casefold()


def _priority(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return {"urgent": 100, "high": 75, "medium": 50, "normal": 50, "low": 25}.get(
        str(value or "").strip().casefold(), 0
    )


def _metadata(task: Task) -> dict[str, Any]:
    raw = getattr(task, "task_metadata", None)
    return dict(raw) if isinstance(raw, Mapping) else {}


@dataclass(frozen=True)
class DueTask:
    task_id: str
    project_id: str
    owner_user_id: str
    agent_id: str
    title: str
    description: str
    priority: int
    end_at: datetime | None
    created_at: datetime


class DueTaskSource:
    """Discover assigned Tasks that can go on the kanban."""

    def __init__(self, *, include_all_tasks: bool = True) -> None:
        self.include_all_tasks = bool(include_all_tasks)

    async def discover(self, session: Any, *, now: datetime | None = None,
                       task_id: UUID | None = None) -> list[DueTask]:
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        # Task dates use the calendar's wall clock; grants and assignments use UTC.
        task_now = _auto_close_now(now)
        access_now = now.astimezone(timezone.utc).replace(tzinfo=None)
        query = (
            select(Task)
            .options(selectinload(Task.project))
            .where(Task.deleted_at.is_(None), Task.archived_at.is_(None))
            .order_by(Task.created_at, Task.id)
        )
        if task_id is not None:
            query = query.where(Task.id == task_id).execution_options(populate_existing=True)
        result = await session.execute(query)
        candidates: list[DueTask] = []
        for task in result.scalars().all():
            state = _normalized_state(task.status)
            if state not in TASK_EXECUTABLE_STATES or state in TASK_TERMINAL_STATES:
                continue
            if getattr(task, "completed_at", None) is not None:
                continue
            project = getattr(task, "project", None)
            if project is None or getattr(project, "deleted_at", None) is not None or bool(getattr(project, "is_completed", False)):
                continue
            metadata = _metadata(task)
            if await session.scalar(select(TaskJobLink.id).where(
                    TaskJobLink.task_id == task.id, TaskJobLink.origin != "scheduler").limit(1)) is not None:
                # Work a chat already gave to an earlier version. Its date must never start it a second time.
                continue
            if not self.include_all_tasks and not bool(metadata.get("autonomous_enabled")):
                continue
            if not await self._dependencies_ready(session, task):
                continue
            assignments = (
                await session.execute(
                    select(AgentTaskAssignment)
                    .where(
                        AgentTaskAssignment.task_id == task.id,
                        AgentTaskAssignment.assignment_role.in_(("owner", "executor")),
                        AgentTaskAssignment.state == "active",
                        or_(AgentTaskAssignment.active_from.is_(None), AgentTaskAssignment.active_from <= access_now),
                        or_(AgentTaskAssignment.active_until.is_(None), AgentTaskAssignment.active_until > access_now),
                    )
                    .order_by(AgentTaskAssignment.created_at, AgentTaskAssignment.id)
                )
            ).scalars().all()
            for assignment in assignments:
                agent = await session.get(Agent, assignment.agent_id)
                if agent is None or str(agent.state or "") != "active":
                    continue
                grant = (
                    await session.execute(
                        select(AgentProjectGrant)
                        .where(
                            AgentProjectGrant.project_id == task.project_id,
                            AgentProjectGrant.agent_id == assignment.agent_id,
                            AgentProjectGrant.state == "active",
                            or_(AgentProjectGrant.active_from.is_(None), AgentProjectGrant.active_from <= access_now),
                            or_(AgentProjectGrant.active_until.is_(None), AgentProjectGrant.active_until > access_now),
                        )
                        .order_by(AgentProjectGrant.created_at.desc())
                    )
                ).scalars().first()
                if grant is None:
                    continue
                permissions = normalize_project_member_permissions(getattr(grant, "permissions", None))
                if permissions.get("write") is not True and permissions.get("delete") is not True:
                    continue
                if project.space_id is not None:
                    space_assignment = (
                        await session.execute(
                            select(AgentSpaceAssignment).where(
                                AgentSpaceAssignment.agent_id == agent.id,
                                AgentSpaceAssignment.space_id == project.space_id,
                                AgentSpaceAssignment.state == "active",
                                or_(AgentSpaceAssignment.active_from.is_(None), AgentSpaceAssignment.active_from <= access_now),
                                or_(AgentSpaceAssignment.active_until.is_(None), AgentSpaceAssignment.active_until > access_now),
                            )
                        )
                    ).scalars().first()
                    if space_assignment is None:
                        continue
                revision = (
                    await session.execute(
                        select(AgentRevision)
                        .where(AgentRevision.agent_id == agent.id)
                        .order_by(AgentRevision.version.desc())
                        .limit(1)
                    )
                ).scalars().first()
                if revision is None:
                    continue
                if launch_window(_local_wall_clock(task.start_at), _local_wall_clock(task.end_at), task_now)[0] != "ready":
                    continue
                candidates.append(DueTask(
                    task_id=str(task.id),
                    project_id=str(task.project_id),
                    owner_user_id=str(project.owner_id),
                    agent_id=str(agent.id),
                    title=str(task.title or "")[:240],
                    description=str(task.description or ""),
                    priority=_priority(task.priority),
                    end_at=_local_wall_clock(task.end_at),
                    created_at=task.created_at,
                ))
                break

        return candidates

    async def _dependencies_ready(self, session: Any, task: Task) -> bool:
        dependencies = (
            await session.execute(
                select(Task).join(TaskDependency, TaskDependency.depends_on_task_id == Task.id).where(TaskDependency.task_id == task.id)
            )
        ).scalars().all()
        for dependency in dependencies:
            if dependency.deleted_at is not None or dependency.archived_at is not None:
                return False
            if _normalized_state(dependency.status) not in TASK_TERMINAL_STATES:
                return False
        return True


def launch_window(start: datetime | None, due: datetime | None, now: datetime) -> tuple[str, datetime | None]:
    """Whether a Task may start now. Only its start time holds it back; its due date never does."""
    if start is None or start <= now:
        return "ready", None
    return ("rejected", None) if due is not None and start > due else ("scheduled", start)


def launch_order(candidate: Any, now: datetime) -> tuple:
    """Overdue work first, then by priority, due date and age."""
    created = candidate.created_at
    if created.tzinfo:
        created = created.astimezone(timezone.utc).replace(tzinfo=None)
    return (0 if candidate.end_at is not None and candidate.end_at < now else 1,
            -candidate.priority, candidate.end_at or datetime.max, created)


__all__ = ["DueTaskSource", "launch_order", "launch_window", "DueTask", "TASK_TERMINAL_STATES", "TASK_EXECUTABLE_STATES"]
