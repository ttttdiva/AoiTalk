"""Task edges share the project lock order with moves, reorders and schedules.

An edge may join two projects of one Space. Adding one takes the graph lock,
then both projects, then the rows, so two additions cannot close a cycle that
neither of them sees. Nothing else takes the graph lock.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ...memory.models import Project, Task, TaskDependency
from ...memory.project_repository import ProjectRepository
from ._shared import TaskManagementError

_GRAPH_LOCK = "aoitalk:task-dependency-graph"
#: Shown instead of the other task when its project cannot be read.
HIDDEN_TITLE = "閲覧権限のないタスク"


def _live_edges():
    before = aliased(Task)
    after = aliased(Task)
    query = (
        select(TaskDependency, after, before)
        .join(after, after.id == TaskDependency.task_id)
        .join(before, before.id == TaskDependency.depends_on_task_id)
        .where(before.deleted_at.is_(None), after.deleted_at.is_(None))
    )
    return query, after, before


async def _project_for(session: AsyncSession, task_id: UUID) -> UUID:
    project_id = await session.scalar(
        select(Task.project_id).where(Task.id == task_id, Task.deleted_at.is_(None))
    )
    if project_id is None:
        raise TaskManagementError("タスクが見つかりません。", 404)
    return project_id


async def list_edges(
    session: AsyncSession, service, actor: UUID, *,
    project_id: UUID | None = None, task_id: UUID | None = None,
) -> list[dict]:
    """Edges inside a project, or every edge of one task including other projects."""
    if task_id is not None:
        actual = await _project_for(session, task_id)
        if project_id is not None and project_id != actual:
            raise TaskManagementError("タスクが対象プロジェクトにありません。", 404)
        project_id = actual
    if project_id is None:
        raise TaskManagementError("プロジェクトまたはタスクを指定してください。")
    await service.require_project_permission(session, project_id=project_id, user_id=actor, permission="read")
    query, after, before = _live_edges()
    query = query.with_only_columns(
        TaskDependency, after.title, after.project_id, before.title, before.project_id,
    )
    if task_id is not None:
        query = query.where(or_(
            TaskDependency.task_id == task_id, TaskDependency.depends_on_task_id == task_id,
        ))
    else:
        query = query.where(before.project_id == project_id, after.project_id == project_id)
    rows = (await session.execute(query.order_by(TaskDependency.created_at, TaskDependency.id))).all()

    names: dict[UUID, str | None] = {}
    for other in {row[index] for row in rows for index in (2, 4)}:
        readable = other == project_id or await ProjectRepository.has_permission(
            session, project_id=other, user_id=actor, permission="read",
        )
        names[other] = await session.scalar(
            select(Project.name).where(Project.id == other, Project.deleted_at.is_(None))
        ) if readable else None

    result = []
    for row, title, project, prerequisite, prerequisite_project in rows:
        item = row.to_dict()
        for prefix, value, owner in (("task", title, project),
                                     ("depends_on_task", prerequisite, prerequisite_project)):
            shown = names[owner] is not None
            item[f"{prefix}_title"] = value if shown else HIDDEN_TITLE
            item[f"{prefix}_project_id"] = str(owner) if shown else None
            item[f"{prefix}_project_name"] = names[owner]
        result.append(item)
    return result


async def _require_same_space(session: AsyncSession, project: UUID, other: UUID) -> None:
    if other == project:
        return
    spaces = dict((await session.execute(
        select(Project.id, Project.space_id).where(Project.id.in_([project, other]))
    )).all())
    if spaces.get(project) is None or spaces.get(project) != spaces.get(other):
        raise TaskManagementError("同じスペース内のタスクを指定してください。")


async def _lock_task(session, task_ids, projects) -> dict:
    result = await session.execute(
        select(Task.id, Task.source, Task.updated_at)
        .where(Task.id.in_(task_ids), Task.project_id.in_(projects), Task.deleted_at.is_(None))
        .order_by(Task.id).with_for_update()
    )
    rows = {row.id: row for row in result}
    if any(row.source == "remote" for row in rows.values()):
        raise TaskManagementError("リモートタスクは参照専用です。")
    return rows


async def create_edge(
    session: AsyncSession, service, actor: UUID, task_id: UUID, prerequisite_id: UUID, *,
    expected: datetime | None = None,
) -> dict:
    if task_id == prerequisite_id:
        raise TaskManagementError("タスクを自分自身の前提にはできません。")
    await session.execute(
        text("select pg_advisory_xact_lock(hashtext(:lock_key))"), {"lock_key": _GRAPH_LOCK}
    )
    project = await _project_for(session, task_id)
    other = await _project_for(session, prerequisite_id)
    await _require_same_space(session, project, other)
    await service._lock_project_acl_for_task_write(
        session, project_ids=[project, other], user_id=actor, require_read=True,
        read_only_project_ids=[other] if other != project else [],
    )
    # The locked project rows can no longer change Space.
    await _require_same_space(session, project, other)
    rows = await _lock_task(session, [task_id, prerequisite_id], [project, other])
    if len(rows) != 2:
        raise TaskManagementError("タスクが移動または削除されました。再読み込みしてください。", 409)
    if expected is not None and rows[task_id].updated_at != expected:
        raise TaskManagementError("タスクが更新されました。再読み込みしてください。", 409)
    if await session.scalar(select(TaskDependency.id).where(
        TaskDependency.task_id == task_id, TaskDependency.depends_on_task_id == prerequisite_id,
    )):
        raise TaskManagementError("同じ依存関係が既に登録されています。", 409)

    # Every live edge counts, including one left behind by a project that changed Space.
    pending = {prerequisite_id}
    visited: set[UUID] = set()
    while pending:
        if task_id in pending:
            raise TaskManagementError("この依存関係を追加すると循環が発生します。", 409)
        visited |= pending
        query, _, _ = _live_edges()
        pending = set((await session.scalars(
            query.with_only_columns(TaskDependency.depends_on_task_id)
            .where(TaskDependency.task_id.in_(pending))
        )).all()) - visited
    row = TaskDependency(task_id=task_id, depends_on_task_id=prerequisite_id)
    session.add(row)
    await session.flush()
    return row.to_dict()


async def remove_edge(session: AsyncSession, service, actor: UUID, dependency_id: UUID) -> None:
    """Drop one edge. Only the waiting task's project is written, wherever the other one is now."""
    pair = (await session.execute(
        select(TaskDependency.task_id, TaskDependency.depends_on_task_id)
        .where(TaskDependency.id == dependency_id)
    )).one_or_none()
    if pair is None:
        raise TaskManagementError("依存関係が見つかりません。", 404)
    project = await _project_for(session, pair.task_id)
    await service._lock_project_acl_for_task_write(
        session, project_ids=[project], user_id=actor, require_read=True
    )
    if not await _lock_task(session, [pair.task_id], [project]):
        raise TaskManagementError("タスクが移動または削除されました。再読み込みしてください。", 409)
    row = await session.scalar(
        select(TaskDependency).where(
            TaskDependency.id == dependency_id,
            TaskDependency.task_id == pair.task_id,
            TaskDependency.depends_on_task_id == pair.depends_on_task_id,
        ).with_for_update()
    )
    if row is None:
        raise TaskManagementError("依存関係はすでに変更されています。", 409)
    await session.delete(row)
