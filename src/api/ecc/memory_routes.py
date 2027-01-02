"""Authenticated Scoped Memory API with legacy-compatible paths."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta, timezone
from collections.abc import Mapping
from typing import Any, Callable

from src.api.operations import Operations, Depends, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ...app_config_store import update_app_config_key_sync
from ...memory.models.projects import ContextMemory, ContextMemoryAudit, MemoryMaintenanceRun
from ...services.memory_fact_hooks import PERSONAL_FACT
from ...services.scoped_memory_service import (
    ScopedMemoryError,
    ScopedMemoryPermissionDenied,
    ScopedMemoryService,
    ScopedMemoryValidationError,
)

def _utc_iso(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


logger = logging.getLogger(__name__)


def _maintenance_reason_filter(reason):
    return reason.startswith("maintenance_", autoescape=True)


class MaintenanceSettingsUpdate(BaseModel):
    enabled: bool | None = None
    interval_hours: int | None = Field(default=None, ge=1, le=168)
    stale_days: int | None = Field(default=None, ge=7, le=3650)
    low_importance_max: int | None = Field(default=None, ge=0, le=10)
    grace_days: int | None = Field(default=None, ge=0, le=365)
    closed_task_days: int | None = Field(default=None, ge=0, le=3650)
    agent_memory_keep: int | None = Field(default=None, ge=20, le=5000)
    agent_memory_max_days: int | None = Field(default=None, ge=7, le=3650)


class MaintenancePendingItem(BaseModel):
    id: str
    excerpt: str
    reason: str
    forgotten_at: str
    purge_at: str
    restorable: bool


class MaintenanceResponse(BaseModel):
    settings: dict[str, Any]
    last_run: dict[str, Any] | None
    pending: list[MaintenancePendingItem]


class MaintenanceRunRequest(BaseModel):
    dry_run: bool


def build_memory_router(
    require_auth: Callable[..., Any],
    get_user_id: Callable[[Request], Any],
    app_instance: Any = None,
) -> Operations:
    router = Operations(prefix="/api/memories", tags=["scoped-memory"])
    service = ScopedMemoryService()

    async def actor(request: Request) -> str:
        identity = str(await get_user_id(request) or "").strip()
        # make_get_user_id falls back even if revalidation fails after the
        # cookie guard. Never merge signed-in users into one fallback account.
        if not identity or (
            identity.casefold() == "default_user" and getattr(app_instance, "auth_enabled", True)
        ):
            raise HTTPException(status_code=403, detail="memory owner unavailable")
        return identity

    def mapped_error(exc: Exception) -> HTTPException:
        if isinstance(exc, HTTPException):
            return exc
        if isinstance(exc, ScopedMemoryError):
            return HTTPException(status_code=exc.status_code, detail=str(exc))
        logger.exception("Scoped Memory API error")
        return HTTPException(status_code=500, detail="memory operation failed")

    def maintenance():
        worker = getattr(app_instance, "_memory_maintenance_worker", None)
        if worker is None:
            raise HTTPException(status_code=503, detail="memory maintenance unavailable")
        return worker

    async def require_admin(request: Request) -> None:
        if app_instance is None or not await app_instance._is_admin_user(request):
            raise HTTPException(status_code=403, detail="administrator required")

    @router.get("/maintenance", response_model=MaintenanceResponse)
    async def get_maintenance(request: Request, _=Depends(require_auth)):
        worker = maintenance()
        user_id = await actor(request)
        settings = await worker.settings()
        async with await worker.db_manager.get_session() as session:
            latest = (await session.execute(
                select(MemoryMaintenanceRun).order_by(
                    MemoryMaintenanceRun.started_at.desc()
                ).limit(1)
            )).scalar_one_or_none()
            audits = select(
                ContextMemoryAudit.memory_id, ContextMemoryAudit.reason,
                ContextMemoryAudit.created_at,
                func.row_number().over(
                    partition_by=ContextMemoryAudit.memory_id,
                    order_by=(ContextMemoryAudit.created_at.desc(), ContextMemoryAudit.id.desc()),
                ).label("rank"),
            ).where(ContextMemoryAudit.operation == "forgotten").subquery()
            rows = (await session.execute(
                select(ContextMemory, audits.c.reason, audits.c.created_at)
                .join(audits, audits.c.memory_id == ContextMemory.id)
                .where(ContextMemory.user_id == user_id, ContextMemory.status == "forgotten",
                       audits.c.rank == 1, _maintenance_reason_filter(audits.c.reason))
                .order_by(audits.c.created_at.desc()).limit(100)
            )).all()
            pending = [{"id": str(memory.id), "excerpt": memory.content[:80],
                        "reason": reason, "restorable": reason == "maintenance_stale", "forgotten_at": _utc_iso(forgotten_at),
                        "purge_at": _utc_iso(forgotten_at + timedelta(days=settings["grace_days"]))}
                       for memory, reason, forgotten_at in rows]
            last_run = None if latest is None else {
                "started_at": _utc_iso(latest.started_at),
                "finished_at": _utc_iso(latest.finished_at) if latest.finished_at else None,
                "trigger": latest.trigger, "dry_run": latest.dry_run, "summary": latest.summary,
            }
        return {"settings": settings, "last_run": last_run, "pending": pending}

    @router.put("/maintenance")
    async def put_maintenance(body: MaintenanceSettingsUpdate, request: Request, _=Depends(require_auth)):
        await require_admin(request)
        worker = maintenance()
        settings = await worker.settings()
        settings.update(body.model_dump(exclude_none=True))
        saved = await asyncio.to_thread(
            update_app_config_key_sync, "web_interface.memory.maintenance", settings
        )
        if not saved:
            raise HTTPException(status_code=500, detail="unable to save maintenance settings")
        return {"settings": settings}

    @router.post("/maintenance/run")
    async def run_maintenance(body: MaintenanceRunRequest, request: Request, _=Depends(require_auth)):
        await require_admin(request)
        return await maintenance().run_once(dry_run=body.dry_run, trigger="manual")

    @router.post("/maintenance/restore/{memory_id}")
    async def restore_maintenance(memory_id: str, request: Request, _=Depends(require_auth)):
        actor_id = await actor(request)
        try:
            memory = await service.get_memory(memory_id, actor_id=actor_id)
            if memory.get("user_id") != actor_id:
                raise HTTPException(status_code=403, detail="memory belongs to another user")
            return await service.restore_forgotten_memory(
                memory_id, actor_id=actor_id, expected_version=memory["version"]
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("/settings")
    async def get_settings(
        request: Request,
        project_id: str | None = None,
        _=Depends(require_auth),
    ):
        try:
            return {
                "success": True,
                "settings": await service.get_settings(
                    actor_id=await actor(request), project_id=project_id
                ),
            }
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.patch("/settings")
    async def patch_settings(request: Request, _=Depends(require_auth)):
        try:
            try:
                body = await request.json()
            except Exception as exc:
                raise ScopedMemoryValidationError(
                    "settings body must be valid JSON"
                ) from exc
            if not isinstance(body, Mapping):
                raise ScopedMemoryValidationError("settings body must be object")
            for key in ("user_auto_enabled", "project_auto_enabled"):
                if key in body and body[key] is not None and not isinstance(
                    body[key], bool
                ):
                    raise ScopedMemoryValidationError(f"{key} must be boolean")
            settings = await service.update_settings(
                actor_id=await actor(request),
                user_auto_enabled=body.get("user_auto_enabled"),
                project_id=body.get("project_id"),
                project_auto_enabled=body.get("project_auto_enabled"),
                docs_auto_update=body.get("docs_auto_update"),
            )
            return {"success": True, "settings": settings}
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("/jobs")
    async def list_jobs(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        _=Depends(require_auth),
    ):
        try:
            actor_id = await actor(request)
            jobs = await service.list_jobs(actor_id=actor_id, limit=limit)
            # Dreaming consolidation has its own append-only ledger.  Keep it
            # alongside legacy per-turn extraction jobs so existing clients
            # can continue reading ``jobs`` unchanged.
            try:
                dreaming_runs = await service.list_dreaming_runs(
                    actor_id=actor_id, limit=limit
                )
            except Exception:
                logger.debug("Dreaming run history unavailable", exc_info=True)
                dreaming_runs = []
            return {"success": True, "jobs": jobs, "dreaming_runs": dreaming_runs}
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("/runs")
    async def list_dreaming_runs(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        _=Depends(require_auth),
    ):
        """Return the authenticated user's Dreaming consolidation history."""
        try:
            return {
                "success": True,
                "runs": await service.list_dreaming_runs(
                    actor_id=await actor(request), limit=limit
                ),
            }
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("/overview")
    async def get_overview(request: Request, _=Depends(require_auth)):
        """Return the personal Dreaming overview without project memories."""
        try:
            return {
                "success": True,
                "overview": await service.get_dreaming_overview(
                    actor_id=await actor(request)
                ),
            }
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.post("/corrections")
    async def record_correction(request: Request, _=Depends(require_auth)):
        try:
            body = await request.json()
            result = await service.record_correction(
                actor_id=await actor(request),
                subject=body.get("subject", ""),
                desired=body.get("desired", ""),
                evidence=body.get("evidence"),
                utterance=body.get("utterance"),
                project_id=body.get("project_id"),
                task_id=body.get("task_id"),
                session_id=body.get("session_id"),
            )
            return JSONResponse(content=result, status_code=201)
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("")
    async def list_memories(
        request: Request,
        scope: str | None = None,
        scope_id: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        include_history: bool = False,
        personal_facts_only: bool = False,
        offset: int = Query(default=0, ge=0, le=2147483647),
        limit: int = Query(default=200, ge=1, le=1000),
        _=Depends(require_auth),
    ):
        try:
            actor_id = await actor(request)
            if personal_facts_only:
                if (scope != "user" or scope_id not in (None, actor_id)
                        or any(value is not None for value in (project_id, task_id, session_id, status))):
                    raise ScopedMemoryValidationError("personal facts require the current user scope")
                memories, has_more = await service.list_personal_facts(
                    actor_id=actor_id, include_history=include_history, offset=offset, limit=limit,
                )
                return {"success": True, "memories": memories, "has_more": has_more}
            memories = await service.list_memories(
                actor_id=actor_id,
                scope_type=scope,
                scope_id=scope_id,
                project_id=project_id,
                task_id=task_id,
                session_id=session_id,
                status=status,
                include_history=include_history,
                offset=offset,
                limit=limit,
            )
            return {"success": True, "memories": memories}
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.post("")
    async def create_memory(request: Request, _=Depends(require_auth)):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ScopedMemoryValidationError("expected a memory object")
            data = body.get("structured_data")
            personal = isinstance(data, dict) and PERSONAL_FACT in data
            if "create_only" in body and (body["create_only"] is not True or not personal):
                raise ScopedMemoryValidationError("create_only requires a personal fact")
            actor_id = await actor(request)
            if personal:
                # The signed session is authoritative. A tab can be stale after
                # another tab switches accounts, before the UI receives notice.
                expected_owner = request.headers.get("X-AoiTalk-Memory-Owner")
                if expected_owner is not None and expected_owner != actor_id:
                    raise ScopedMemoryPermissionDenied("the signed-in account changed")
                if any(key in body for key in ("source_ref", "evidence_refs", "evidence_span")):
                    raise ScopedMemoryValidationError("manual facts cannot supply chat evidence")
            result = await service.upsert_memory(
                actor_id=actor_id,
                content=body.get("content", ""),
                scope_type=body.get("scope", body.get("scope_type", "user")),
                scope_id=body.get("scope_id"),
                project_id=body.get("project_id"),
                task_id=body.get("task_id"),
                session_id=body.get("session_id"),
                memory_type=body.get("memory_type", "fact"),
                title=body.get("title"),
                structured_data=data,
                expected_personal_revision=0 if personal else None,
                source_type="manual",
                source_ref=body.get("source_ref"),
                evidence_refs=body.get("evidence_refs"),
                evidence_span=body.get("evidence_span"),
                confidence=body.get("confidence", 1.0),
                importance=body.get("importance", 7),
                is_pinned=body.get("is_pinned", False),
                status=body.get("status", "active"),
                idempotency_key=body.get("idempotency_key"),
            )
            return JSONResponse(content=result, status_code=201)
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.delete("/all")
    async def forget_all(request: Request, _=Depends(require_auth)):
        try:
            actor_id = await actor(request)
            rows = list(await service.list_memories(actor_id=actor_id, limit=1000))
            # Pending internal observations are forgotten together with the memories.
            rows += await service.list_memories(actor_id=actor_id, status="candidate", limit=1000)
            for row in rows:
                await service.forget_memory(
                    row["id"],
                    actor_id=actor_id,
                    expected_version=int(row.get("version") or 1),
                    reason="explicit_forget_all",
                )
            return {"success": True, "forgotten": len(rows), "deleted": 0}
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("/{memory_id}")
    async def get_memory(memory_id: str, request: Request, _=Depends(require_auth)):
        try:
            return {
                "success": True,
                "memory": await service.get_memory(
                    memory_id, actor_id=await actor(request)
                ),
            }
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.patch("/{memory_id}")
    async def update_memory(memory_id: str, request: Request, _=Depends(require_auth)):
        try:
            try:
                body = await request.json()
            except ValueError as exc:
                raise ScopedMemoryValidationError("invalid memory update") from exc
            if not isinstance(body, dict):
                raise ScopedMemoryValidationError("expected a memory update")
            # No top-level version. Older services reject this with 428 before
            # attempting their ordinary replacement, even during a rolling upgrade.
            if "personal_correction" in body:
                edit = body["personal_correction"]
                if (
                    len(body) != 1
                    or not isinstance(edit, dict)
                    or set(edit) != {"content", "version"}
                    or not isinstance(edit["content"], str)
                    or type(edit["version"]) is not int
                    or edit["version"] <= 0
                ):
                    raise ScopedMemoryValidationError("invalid personal correction")
                return await service.update_memory(
                    memory_id,
                    actor_id=await actor(request),
                    changes={"content": edit["content"]},
                    expected_version=edit["version"],
                    personal_correction=True,
                )
            if body.get("version") is None:
                raise HTTPException(status_code=428, detail="version is required")
            if (isinstance(body.get("structured_data"), dict) and PERSONAL_FACT in body["structured_data"]
                    and (type(body["version"]) is not int or body["version"] <= 0)):
                raise ScopedMemoryValidationError("expected a positive memory version")
            changes = {key: value for key, value in body.items() if key != "version"}
            return await service.update_memory(
                memory_id,
                actor_id=await actor(request),
                changes=changes,
                expected_version=int(body["version"]),
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.delete("/{memory_id}")
    async def forget_memory(
        memory_id: str,
        request: Request,
        version: int | None = None,
        _=Depends(require_auth),
    ):
        try:
            if version is None:
                raise HTTPException(status_code=428, detail="version is required")
            actor_id = await actor(request)
            # An explicit personal deletion is distinct from the existing,
            # reversible forget used by scoped managers and older clients.
            owner = request.headers.get("X-AoiTalk-Delete-Personal")
            if owner is not None:
                if owner != actor_id or actor_id.casefold() == "default_user":
                    raise ScopedMemoryPermissionDenied("the signed-in account changed")
                return await service.forget_memory(
                    memory_id, actor_id=actor_id, expected_version=version,
                    personal_delete=True,
                )
            return await service.forget_memory(
                memory_id, actor_id=actor_id, expected_version=version,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.post("/{memory_id}/move-scope")
    async def move_scope(memory_id: str, request: Request, _=Depends(require_auth)):
        try:
            body = await request.json()
            if body.get("version") is None:
                raise HTTPException(status_code=428, detail="version is required")
            return await service.move_scope(
                memory_id,
                actor_id=await actor(request),
                expected_version=int(body["version"]),
                scope_type=body.get("scope", "user"),
                scope_id=body.get("scope_id"),
                project_id=body.get("project_id"),
                task_id=body.get("task_id"),
                session_id=body.get("session_id"),
                reason=body.get("reason", "scope_move"),
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.post("/{memory_id}/promote")
    async def promote(memory_id: str, request: Request, _=Depends(require_auth)):
        try:
            body = await request.json()
            if body.get("version") is None:
                raise HTTPException(status_code=428, detail="version is required")
            return await service.promote_to_project_information(
                memory_id,
                actor_id=await actor(request),
                expected_version=int(body["version"]),
                target_section=body.get("target_section"),
                source_refs=body.get("source_refs"),
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise mapped_error(exc) from exc

    @router.get("/{memory_id}/explain")
    async def explain(memory_id: str, request: Request, _=Depends(require_auth)):
        try:
            return {
                "success": True,
                **(await service.explain(memory_id, actor_id=await actor(request))),
            }
        except Exception as exc:
            raise mapped_error(exc) from exc

    return router
