"""Read-only projections of existing, independently configured system automations.

The specialized settings remain authoritative; these projections never create
shadow definitions or change an existing schedule.
"""
from __future__ import annotations
from datetime import timezone
from uuid import NAMESPACE_URL, UUID, uuid5
import inspect

from sqlalchemy import func, select

from src import feature_modules
from src.memory.models.automation import HeartbeatRunState
from src.memory.models.heartbeat_history import HeartbeatRunHistory
from src.memory.models.projects import MemoryMaintenanceRun

from .schemas import AutomationRunView, AutomationView, ScheduleTrigger


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _steward_run(row):
    return AutomationRunView(
        id=row.id, state=row.status, source="manual" if row.forced else "schedule",
        created_at=_utc(row.started_at), finished_at=_utc(row.completed_at),
        error=row.safe_error_code,
    )


def _memory_run(row):
    return AutomationRunView(
        id=row.id, state="running" if row.finished_at is None else ("failed" if row.error else "succeeded"),
        source=f"{row.trigger}_dry_run" if row.dry_run else row.trigger,
        created_at=_utc(row.started_at), finished_at=_utc(row.finished_at),
        # Raw errors can contain memory contents or local paths.
        error="maintenance_failed" if row.error else None,
    )


class SystemAutomations:
    def __init__(self, server):
        self.server = server

    async def list(self, owner: str) -> list[AutomationView]:
        # Callers must restrict this cross-project operational view to admins.
        result = []
        manager = getattr(self.server, "_db_manager", None)
        steward = getattr(self.server, "_project_steward_worker", None)
        independent = getattr(getattr(self.server, "_automation_runtime", None), "day", None) is None
        if independent and steward is not None:
            schedule = steward.schedule
            due = last = None
            if manager is not None:
                session = manager.get_session()
                if inspect.isawaitable(session):
                    session = await session
                try:
                    due = await session.scalar(select(func.min(HeartbeatRunState.next_due_at)).where(
                        HeartbeatRunState.heartbeat_name == schedule.name,
                        HeartbeatRunState.scope_type == "project"))
                    row = (await session.execute(select(HeartbeatRunHistory).where(
                        HeartbeatRunHistory.heartbeat_name == schedule.name,
                        HeartbeatRunHistory.scope_type == "project"
                    ).order_by(HeartbeatRunHistory.started_at.desc(), HeartbeatRunHistory.id.desc()).limit(1))).scalar_one_or_none()
                    if row is not None:
                        last = _steward_run(row)
                finally:
                    await session.close()
            key = "project_steward"
            result.append(AutomationView(
                id=uuid5(NAMESPACE_URL, "aoitalk:system:" + key), system_key=key,
                name="Project Steward", goal=schedule.description, enabled=bool(schedule.enabled),
                trigger=ScheduleTrigger(kind="schedule", mode="interval", interval_minutes=schedule.interval_minutes),
                next_run_at=_utc(due), last_run=last,
            ))
        worker = getattr(self.server, "_memory_maintenance_worker", None)
        if independent and worker is not None:
            settings = await worker.settings()
            key = "memory_maintenance"
            result.append(AutomationView(
                id=uuid5(NAMESPACE_URL, "aoitalk:system:" + key),
                system_key=key,
                name="記憶の自動整理",
                goal="設定済みの保持条件に従って記憶を整理します。",
                enabled=bool(settings["enabled"]),
                trigger=ScheduleTrigger(kind="schedule", mode="interval", interval_minutes=max(1, int(settings["interval_hours"]) * 60)),
                management_url="/settings#memory",
            ))
        # Automations a feature module owns (each validates its own binding).
        result.extend(await feature_modules.system_automations(self.server, manager, owner))
        return result

    async def get(self, owner: str, automation_id: UUID | str) -> AutomationView | None:
        """Resolve an existing projection; API callers must require admin access."""
        identifier = UUID(str(automation_id))
        return next((row for row in await self.list(owner) if row.id == identifier), None)

    async def history(self, owner: str, automation_id: UUID | str) -> list[AutomationRunView] | None:
        """Read a bounded safe projection of the feature's canonical run ledger.

        None means the system definition has no supported history adapter.
        """
        view = await self.get(owner, automation_id)
        if view is None or not (view.system_key == "memory_maintenance" or
                                view.system_key == "project_steward"):
            return None
        manager = getattr(self.server, "_db_manager", None)
        if manager is None:
            return None
        session = manager.get_session()
        if inspect.isawaitable(session):
            session = await session
        try:
            if view.system_key == "memory_maintenance":
                stmt = select(MemoryMaintenanceRun).order_by(
                    MemoryMaintenanceRun.started_at.desc(), MemoryMaintenanceRun.id.desc()).limit(100)
                rows = (await session.execute(stmt)).scalars().all()
                return [_memory_run(row) for row in rows]
            name = self.server._project_steward_worker.schedule.name
            stmt = select(HeartbeatRunHistory).where(
                HeartbeatRunHistory.heartbeat_name == name, HeartbeatRunHistory.scope_type == "project"
            ).order_by(HeartbeatRunHistory.started_at.desc(), HeartbeatRunHistory.id.desc()).limit(100)
            rows = (await session.execute(stmt)).scalars().all()
            return [_steward_run(row) for row in rows]
        finally:
            await session.close()
