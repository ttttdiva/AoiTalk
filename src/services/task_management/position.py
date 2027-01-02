"""Order siblings inside the existing project-locked task transaction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from uuid import UUID

from sqlalchemy import select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...memory.models import Task
from ._shared import TaskManagementError


@dataclass(frozen=True)
class SiblingPosition:
    task_id: UUID
    expected_updated_at: datetime
    before: bool


async def sibling_rank(
    session: AsyncSession,
    anchor: SiblingPosition,
    *,
    project_id: UUID,
    parent_id: UUID | None,
    moving_id: UUID | None,
) -> float:
    """The caller holds the project advisory lock and has checked read/write ACLs.

    Read the fresh CAS stamp while locking the anchor. Match the list query's
    stable order for ties. Do not read or rewrite siblings in other projects.
    """
    if anchor.task_id == moving_id:
        raise TaskManagementError("自分自身を挿入位置には指定できません。", status_code=400)
    siblings = (
        Task.project_id == project_id,
        Task.parent_task_id == parent_id,
        Task.deleted_at.is_(None),
        Task.archived_at.is_(None),
    )
    current = (await session.execute(
        select(Task.sort_order, Task.created_at, Task.updated_at)
        .where(*siblings, Task.id == anchor.task_id)
        .with_for_update()
    )).one_or_none()
    if current is None or current.updated_at != anchor.expected_updated_at:
        raise TaskManagementError(
            "貼り付け先が変更されました。再読み込みしてください。",
            status_code=409,
            detail={"code": "task_cas_stale"},
        )
    if moving_id is not None:
        siblings += (Task.id != moving_id,)
    order = (Task.sort_order, Task.created_at, Task.id)
    boundary = (current.sort_order, current.created_at, anchor.task_id)
    if anchor.before:
        siblings += (tuple_(*order) < boundary,)
        order = tuple(column.desc() for column in order)
        direction = -1
    else:
        siblings += (tuple_(*order) > boundary,)
        direction = 1
    neighbor = (await session.execute(
        select(Task.sort_order).where(*siblings).order_by(*order).limit(1).with_for_update()
    )).scalar_one_or_none()
    # Work on the signed axis so both directions have the same precision,
    # adjacency and collision behavior.
    start = current.sort_order * direction
    end = neighbor * direction if neighbor is not None else None
    value = start + 1 if end is None else start / 2 + end / 2
    if isfinite(value) and start < value and (end is None or value < end):
        return value * direction

    # Imported ties and adjacent binary64 values have no midpoint. Shift only
    # the colliding rows; preserve the anchor and unrelated sibling versions.
    step = max(1.0, abs(start) * 2 ** -40)
    value = start + step
    if not isfinite(value):
        raise TaskManagementError("並び順の上限に達しました。", status_code=409)
    rows = (await session.execute(
        select(Task.id, Task.sort_order).where(*siblings).order_by(*order).with_for_update()
    )).all()
    positions = []
    rank = value
    for row in rows:
        if row.sort_order * direction > rank:
            break
        rank += step
        if not isfinite(rank):
            raise TaskManagementError("並び順の上限に達しました。", status_code=409)
        positions.append({"id": row.id, "sort_order": rank * direction})
    if positions:
        await session.execute(update(Task), positions)
    return value * direction
