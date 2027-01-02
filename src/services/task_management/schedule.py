"""Project schedule. A placement never edits a task's own dates or status."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...memory.models import ProjectSchedulePhase as Phase, Task, TaskSchedulePlacement as Placement
from ...memory.models.tasks import task_audit_iso
from ._shared import TaskManagementError


def _serialize(row: Phase | Placement) -> dict:
    return {
        **row.to_dict(),
        "created_at": task_audit_iso(row.created_at),
        "updated_at": task_audit_iso(row.updated_at),
    }


def _compare(row: Phase | Placement | None, expected: datetime | str | None) -> None:
    if expected is None:
        return
    if expected == "new" and row is None:
        return
    if row is None or row.updated_at != expected:
        raise TaskManagementError("別の画面で変更されました。再読み込みしてください。", status_code=409)


def _next_version(previous: datetime) -> datetime:
    return max(datetime.now(timezone.utc).replace(tzinfo=None), previous + timedelta(microseconds=1))


class ProjectSchedule:
    """All writes run after the caller has locked project ACLs in this transaction."""

    def __init__(self, session: AsyncSession, project_id: UUID, actor: UUID):
        self.session = session
        self.project = project_id
        self.actor = actor

    async def read(self) -> dict:
        phases = (await self.session.scalars(
            select(Phase).where(Phase.project_id == self.project)
            .order_by(Phase.sort_order, Phase.start_on, Phase.created_at, Phase.id)
        )).all()
        placements = (await self.session.scalars(
            select(Placement).join(Task, Task.id == Placement.task_id)
            .where(Task.project_id == self.project, Task.deleted_at.is_(None))
            .order_by(Placement.task_id)
        )).all()
        return {
            "project_id": str(self.project),
            "phases": [_serialize(row) for row in phases],
            "placements": [_serialize(row) for row in placements],
        }

    async def _phase(self, phase_id: UUID) -> Phase:
        row = await self.session.scalar(
            select(Phase).where(Phase.project_id == self.project, Phase.id == phase_id)
            .with_for_update().execution_options(populate_existing=True)
        )
        if row is None:
            raise TaskManagementError("工程が見つかりません。", status_code=404)
        return row

    async def save_phase(
        self, data: dict, phase_id: UUID | None = None, expected: datetime | None = None
    ) -> dict:
        if phase_id is None:
            row = Phase(project_id=self.project, created_by=self.actor, sort_order=0)
        else:
            row = await self._phase(phase_id)
            _compare(row, expected)
        name = data.get("name", row.name)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 255:
            raise TaskManagementError("工程名を1〜255文字で入力してください。", status_code=400)
        start = data.get("start_on", row.start_on)
        end = data.get("end_on", row.end_on)
        if not isinstance(start, date) or not isinstance(end, date) or end < start:
            raise TaskManagementError("終了日は開始日以降を指定してください。", status_code=400)
        if "sort_order" in data and data["sort_order"] is None:
            raise TaskManagementError("表示順を指定してください。", status_code=400)
        row.name, row.start_on, row.end_on = name.strip(), start, end
        row.sort_order = data.get("sort_order", row.sort_order)
        if phase_id is None:
            self.session.add(row)
        else:
            row.updated_at = _next_version(row.updated_at)
        await self.session.flush()
        return _serialize(row)

    async def delete_phase(self, phase_id: UUID, expected: datetime | None) -> dict:
        row = await self._phase(phase_id)
        _compare(row, expected)
        # Preserve layout and advance its revision. A plain ON DELETE SET NULL
        # would leave old clients holding a valid CAS stamp for a changed row.
        await self.session.execute(
            update(Placement).where(Placement.phase_id == phase_id)
            .values(phase_id=None, updated_at=datetime.now(timezone.utc).replace(tzinfo=None))
        )
        await self.session.delete(row)
        return {"success": True}

    async def place(
        self, task_id: UUID, data: dict | None, expected: datetime | str | None
    ) -> dict:
        # Project moves take this same project lock first. Recheck ownership
        # under the task row lock before touching an existing placement.
        task = (await self.session.execute(
            select(Task.id, Task.source).where(
                Task.id == task_id, Task.project_id == self.project, Task.deleted_at.is_(None)
            ).with_for_update()
        )).one_or_none()
        if task is None:
            raise TaskManagementError("この案件のタスクが見つかりません。", status_code=404)
        if task.source == "remote":
            raise TaskManagementError("リモートタスクの配置は変更できません。", status_code=400)
        if data and data["phase_id"] is not None:
            await self._phase(data["phase_id"])
        row = await self.session.scalar(
            select(Placement).where(Placement.task_id == task_id)
            .with_for_update().execution_options(populate_existing=True)
        )
        _compare(row, expected)
        if data is None:
            if row is not None:
                await self.session.delete(row)
            return {"success": True}
        if row is None:
            row = Placement(task_id=task_id)
            self.session.add(row)
        else:
            row.updated_at = _next_version(row.updated_at)
        row.phase_id = data["phase_id"]
        row.x_ratio = data["x_ratio"]
        row.y = data["y"]
        await self.session.flush()
        return _serialize(row)
