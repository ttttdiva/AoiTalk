"""Scheduled, auditable maintenance of scoped and agent memories."""
from __future__ import annotations

import asyncio
import inspect
import logging
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select

from src.jobs.models import AgentMemory
from src.memory.models.projects import ContextMemory, ContextMemoryAudit, MemoryMaintenanceRun
from src.memory.models.tasks import Task
from src.services.scoped_memory_service import (
    MACHINE_PENDING_SOURCES,
    _is_always_on_guidance,
    _is_automatic_memory_source,
)

logger = logging.getLogger(__name__)

DEFAULT_MAINTENANCE_SETTINGS = {
    "enabled": True, "interval_hours": 24, "stale_days": 90,
    "low_importance_max": 4, "grace_days": 14, "closed_task_days": 30,
    "agent_memory_keep": 200, "agent_memory_max_days": 180,
    "inferred_stale_days": 180, "observation_days": 30,
}

# Memories an extractor wrote: the only ones merged or retired on its own evidence.
_EXTRACTED_SOURCE_PREFIXES = ("librarian", "dreaming", "history_consolidation")
_TRUST_RANK = {"verified": 3, "trusted": 2, "inferred": 1}


def _extracted_user_memory(row) -> bool:
    return (
        row.scope_type == "user"
        and str(row.source_type or "").strip().casefold().startswith(_EXTRACTED_SOURCE_PREFIXES)
    )


def _same_statement_ids(rows) -> set:
    """Ids of extracted user memories that repeat a better row word for word."""
    groups = defaultdict(list)
    for row in rows:
        text = normalize_learning(str(row.content or ""))
        if text and _extracted_user_memory(row):
            groups[(row.scope_id, row.memory_type, text)].append(row)
    repeated = set()
    for group in groups.values():
        group.sort(key=lambda r: (_TRUST_RANK.get(str(r.trust_level or ""), 0), r.importance,
                                  r.updated_at, str(r.id)), reverse=True)
        repeated.update(r.id for r in group[1:])
    return repeated


def _unbacked_inference_unused(row, tracking_start, cutoff) -> bool:
    """A single-session inference that nothing ever backed and nobody used for a long time."""
    return (
        _extracted_user_memory(row)
        and str(row.trust_level or "") == "inferred"
        and str(row.memory_type or "") != "experience"
        and not _is_always_on_guidance(row.memory_type, row.importance)
        and (row.last_used_at or max(row.created_at, tracking_start)) < cutoff
    )


def _utc_naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def normalize_learning(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold()
                   if not c.isspace() and not unicodedata.category(c).startswith(("P", "S")))


def similar_learning(left: str, right: str) -> bool:
    a, b = normalize_learning(left), normalize_learning(right)
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= 0.85


async def restore_candidate(service, db, owner, ident, version, previous):
    """Undo only the fields changed by automatic settlement, preserving the memory audit."""
    from src.services.scoped_memory_service import _audit_snapshot

    row = await db.get(ContextMemory, ident, with_for_update=True, populate_existing=True)
    if (not row or row.version != version or row.user_id != str(owner) or previous["status"] != "candidate"
            or row.status not in ("active", "superseded", "forgotten")):
        return False
    await service._require_scope_permission(db, scope=service._scope_from_memory(row), actor_id=str(owner), write=True)
    before = _audit_snapshot(row)
    for key in ("status", "dedupe_key", "source_type", "trust_level", "importance"):
        setattr(row, key, previous[key])
    row.version += 1
    row.updated_at = datetime.utcnow()
    service._add_audit(db, memory=row, actor_id=str(owner), operation="restored", before=before, after=row,
                       turn_context={"user_id": str(owner)}, reason="undo_maintenance")
    await db.flush()
    return True


class MemoryMaintenanceService:
    def __init__(self, db_manager, scoped_memory_service, config_getter):
        self.db_manager = db_manager
        self.scoped_memory_service = scoped_memory_service
        self.config_getter = config_getter
        self._task = None
        self._lock = asyncio.Lock()
        self.startup_delay_seconds = 900.0

    async def settings(self) -> dict[str, Any]:
        config = self.config_getter()
        if inspect.isawaitable(config):
            config = await config
        config = config if isinstance(config, dict) else {}
        if "web_interface" in config:
            config = config.get("web_interface", {}).get("memory", {}).get("maintenance", {})
        elif "maintenance" in config:
            config = config.get("maintenance", {})
        return {**DEFAULT_MAINTENANCE_SETTINGS, **(config if isinstance(config, dict) else {})}

    async def start(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._worker(), name="memory-maintenance")

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _worker(self):
        # Never run destructive maintenance while the server is still starting.
        await asyncio.sleep(self.startup_delay_seconds)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Memory maintenance scheduler failed", exc_info=True)
            await asyncio.sleep(3600)

    async def tick(self):
        """Check the existing authoritative configuration and last completed run."""
        settings = await self.settings()
        if not settings["enabled"]:
            return
        async with await self.db_manager.get_session() as session:
            last = (await session.execute(
                select(MemoryMaintenanceRun.finished_at)
                .where(MemoryMaintenanceRun.finished_at.is_not(None), MemoryMaintenanceRun.dry_run.is_(False))
                .order_by(MemoryMaintenanceRun.finished_at.desc()).limit(1)
            )).scalar_one_or_none()
        if last is None or last <= datetime.utcnow() - timedelta(hours=settings["interval_hours"]):
            await self.run_once(trigger="schedule")

    async def run_once(self, *, now=None, dry_run=False, trigger="schedule", owner=None) -> dict:
        now = _utc_naive(now or datetime.utcnow())
        summary = {"users": 0, "forgotten": {key: 0 for key in
                   ("expired", "superseded", "duplicate", "scope_closed", "stale")},
                   "settled": {key: 0 for key in
                   ("activated", "duplicate", "observation_expired")},
                   "carried_over": 0, "purged": 0, "agent_memories_deleted": 0,
                   "errors": 0, "dry_run": bool(dry_run)}
        async with self._lock:
            async with await self.db_manager.get_session() as session:
                run = MemoryMaintenanceRun(started_at=now, trigger=trigger, dry_run=bool(dry_run), summary=summary.copy())
                session.add(run)
                await session.commit()
                run_id = run.id
            failure = None
            try:
                settings = await self.settings()
                await self._settle_pending(now, settings, summary, dry_run, owner)
                await self._maintain_context(now, settings, summary, dry_run, owner)
                if owner is None:
                    await self._maintain_agents(now, settings, summary, dry_run)
            except Exception as exc:
                failure = str(exc)
                summary["errors"] += 1
                logger.warning("Memory maintenance failed", exc_info=True)
            finally:
                async with await self.db_manager.get_session() as session:
                    run = await session.get(MemoryMaintenanceRun, run_id)
                    run.finished_at = datetime.utcnow()
                    run.summary = summary
                    run.error = failure
                    await session.commit()
        return summary

    async def _settle_pending(self, now, settings, summary, dry_run, owner):
        """Settle pending rows nobody will approve: activate by rule, expire old observations."""
        async with await self.db_manager.get_session() as session:
            rows = (await session.execute(select(ContextMemory).where(
                ContextMemory.user_id.is_not(None) if owner is None else ContextMemory.user_id == str(owner), ContextMemory.status == "candidate"
            ).order_by(ContextMemory.created_at, ContextMemory.id))).scalars().all()
        observation_cutoff = now - timedelta(days=settings["observation_days"])
        for row in rows:
            source = str(row.source_type or "").strip().casefold()
            try:
                if source in MACHINE_PENDING_SOURCES:
                    # The Project Steward owns its Project inbox and Task rules wait for a
                    # repetition; only an unrepeated user correction is dropped after a while.
                    if (source != "learning_capture_auto" or row.scope_type != "user" or row.is_pinned
                            or max(row.created_at, row.updated_at or row.created_at) >= observation_cutoff):
                        continue
                    if not dry_run:
                        await self.scoped_memory_service.forget_memory(
                            str(row.id), actor_id=row.user_id, expected_version=row.version,
                            full_deletion=False, reason="maintenance_observation_expired")
                    summary["settled"]["observation_expired"] += 1
                    continue
                if dry_run:
                    outcome = "activated"
                else:
                    result = await self.scoped_memory_service.activate_pending_candidate(
                        str(row.id), actor_id=row.user_id)
                    outcome = {"superseded": "duplicate"}.get(
                        str(result.get("operation")), "activated")
                summary["settled"][outcome] += 1
            except Exception:
                summary["errors"] += 1
                logger.warning("Memory maintenance could not settle %s", row.id, exc_info=True)

    async def _maintain_context(self, now, settings, summary, dry_run, owner):
        async with await self.db_manager.get_session() as session:
            scope = ContextMemory.user_id.is_not(None) if owner is None else ContextMemory.user_id == str(owner)
            rows = (await session.scalars(select(ContextMemory).where(scope))).all()
            task_ids = {r.task_id for r in rows if r.task_id is not None}
            tasks = {}
            if task_ids:
                tasks = {t.id: t for t in (await session.execute(select(Task).where(Task.id.in_(task_ids)))).scalars().all()}
            audits = (await session.execute(select(ContextMemoryAudit).where(
                ContextMemoryAudit.operation == "forgotten", ContextMemoryAudit.memory_id.is_not(None)
            ).order_by(ContextMemoryAudit.created_at.desc(), ContextMemoryAudit.id.desc()))).scalars().all()
            latest_audit = {}
            for audit in audits:
                latest_audit.setdefault(audit.memory_id, audit)
            # ``last_used_at`` was never recorded before maintenance existed, so
            # "unused" is only measurable from the first maintenance run onwards.
            tracking_start = (await session.execute(select(func.min(MemoryMaintenanceRun.started_at)))).scalar_one_or_none() or now

        by_user = defaultdict(list)
        for row in rows:
            by_user[row.user_id].append(row)
        summary["users"] = len(by_user)
        grace_cutoff = now - timedelta(days=settings["grace_days"])
        for user, memories in by_user.items():
            active = [r for r in memories if r.status == "active"]
            eligible = [r for r in active if not r.is_pinned]
            superseded_ids = {r.supersedes_id for r in active if r.supersedes_id is not None}
            duplicates = defaultdict(list)
            for row in active:
                if row.dedupe_key is not None:
                    duplicates[(row.scope_type, row.scope_id, row.memory_type, row.dedupe_key)].append(row)
            duplicate_ids = set()
            for group in duplicates.values():
                group.sort(key=lambda r: (r.importance, r.updated_at, str(r.id)), reverse=True)
                duplicate_ids.update(r.id for r in group[1:])
            duplicate_ids.update(_same_statement_ids(eligible))
            stale_cutoff = now - timedelta(days=settings["stale_days"])
            inferred_cutoff = now - timedelta(days=settings["inferred_stale_days"])
            task_cutoff = now - timedelta(days=settings["closed_task_days"])
            selected = set()
            newly_forgotten = []
            used = 0
            stale_used = 0
            stale_limit = len(active) * 30 // 100
            # Stable age order makes deferred stale memories progress on later runs.
            eligible.sort(key=lambda r: (r.last_used_at or r.created_at, str(r.id)))
            for reason in ("expired", "superseded", "duplicate", "scope_closed", "stale"):
                for row in eligible:
                    if row.id in selected:
                        continue
                    task = tasks.get(row.task_id)
                    match = {
                        "expired": row.expires_at is not None and row.expires_at <= now,
                        "superseded": row.id in superseded_ids,
                        "duplicate": row.id in duplicate_ids,
                        "scope_closed": row.scope_type == "task" and task is not None and (
                            task.deleted_at is not None or (task.completed_at is not None and task.completed_at <= task_cutoff)),
                        "stale": (_is_automatic_memory_source(row.source_type) and row.importance <= settings["low_importance_max"]
                            and not _is_always_on_guidance(row.memory_type, row.importance)
                            and (row.last_used_at or max(row.created_at, tracking_start)) < stale_cutoff)
                            or _unbacked_inference_unused(row, tracking_start, inferred_cutoff),
                    }[reason]
                    if not match:
                        continue
                    selected.add(row.id)
                    if used >= 500 or (reason == "stale" and stale_used >= stale_limit):
                        summary["carried_over"] += 1
                        continue
                    try:
                        if not dry_run:
                            extra = {"stale_before": max(stale_cutoff, inferred_cutoff), "stale_tracking_start": tracking_start} if reason == "stale" else {}
                            await self.scoped_memory_service.forget_memory(str(row.id), actor_id=user,
                                expected_version=row.version, full_deletion=False, reason="maintenance_" + reason, **extra)
                        newly_forgotten.append(row)
                        summary["forgotten"][reason] += 1
                        used += 1
                        if reason == "stale":
                            stale_used += 1
                    except Exception:
                        summary["errors"] += 1
                        logger.warning("Memory maintenance could not forget %s", row.id, exc_info=True)
            # The diary only performs reversible changes. Purges belong to explicit retention runs.
            if owner is not None:
                continue
            if settings["grace_days"] == 0:
                for row in newly_forgotten:
                    try:
                        if not dry_run:
                            await self.scoped_memory_service.purge_inactive_memory(
                                str(row.id), actor_id=user, reason="maintenance_purge",
                                expected_version=row.version + 1,
                            )
                        summary["purged"] += 1
                    except Exception:
                        summary["errors"] += 1
                        logger.warning("Memory maintenance could not purge %s", row.id, exc_info=True)
            for row in memories:
                if row.is_pinned:
                    continue
                audit = latest_audit.get(row.id)
                purge = (row.status == "superseded" and row.updated_at < grace_cutoff) or (
                    row.status == "forgotten" and audit is not None and
                    (audit.reason or "").startswith("maintenance_") and audit.created_at <= grace_cutoff)
                if not purge:
                    continue
                try:
                    if not dry_run:
                        await self.scoped_memory_service.purge_inactive_memory(
                            str(row.id), actor_id=user, reason="maintenance_purge", expected_version=row.version)
                    summary["purged"] += 1
                except Exception:
                    summary["errors"] += 1
                    logger.warning("Memory maintenance could not purge %s", row.id, exc_info=True)

    async def _maintain_agents(self, now, settings, summary, dry_run):
        async with await self.db_manager.get_session() as session:
            rows = (await session.execute(select(AgentMemory).order_by(
                AgentMemory.created_at.desc(), AgentMemory.id.desc()))).scalars().all()
            seen = defaultdict(list)
            exact_seen = defaultdict(set)
            examined = defaultdict(int)
            kept = defaultdict(int)
            ids = []
            cutoff = now - timedelta(days=settings["agent_memory_max_days"])
            for row in rows:
                examined[row.agent_id] += 1
                duplicate = row.content in exact_seen[row.agent_id] or (examined[row.agent_id] <= 300 and any(
                    similar_learning(row.content, content) for content in seen[row.agent_id]
                ))
                if duplicate or kept[row.agent_id] >= settings["agent_memory_keep"] or row.created_at < cutoff:
                    ids.append(row.id)
                else:
                    exact_seen[row.agent_id].add(row.content)
                    if examined[row.agent_id] <= 300:
                        seen[row.agent_id].append(row.content)
                    kept[row.agent_id] += 1
            if ids and not dry_run:
                await session.execute(delete(AgentMemory).where(AgentMemory.id.in_(ids)))
                await session.commit()
            summary["agent_memories_deleted"] = len(ids)
