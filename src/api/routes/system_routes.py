"""ヘルスチェック・管理者再起動・ランタイム機能フラグ系ルート (server.py から移設)"""

import asyncio
import hashlib
import hmac
import logging
import os
import re
import sys
from datetime import datetime, timedelta
from src.runtime_paths import HOME_ROOT
from typing import TYPE_CHECKING, Any, Dict
from uuid import uuid4

from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError
from sqlalchemy import select, text
from starlette.background import BackgroundTask

# edition:personal begin voice
from ...bot.service import discord_bot_service
# edition:personal end voice
from ...features import Features
from ...restart_watchdog import launch_restart_watchdog
from ...service_manager._qdrant_server import managed_qdrant_status
from ...services import local_browser
from ...runtime_features import (
    RuntimeFeatureRollbackError,
    runtime_feature_coordinator,
    runtime_feature_manager,
)
from ...services.graceful_shutdown import GracefulShutdownError, GracefulShutdownGate
from ...services.managed_admin_restart import launch_managed_restart, managed_restart_enabled
from ...services.admin_restart_admission import (
    active_chat_requests,
    release_admin_restart,
    reserve_admin_restart,
)
from ..router_helpers import cookie_auth_dependency
# edition:personal begin mobile
from .mobile_identity_routes import register_mobile_identity_routes
# edition:personal end mobile
from .payloads import RuntimeFeaturePatchPayload
from .power_routes import register_power_routes

if TYPE_CHECKING:
    from ..server import WebChatServer

logger = logging.getLogger(__name__)
BOOT_ID = str(uuid4())
_STORAGE_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
_STORAGE_FINGERPRINT_HEADER = "x-aoitalk-storage-fingerprint"


def _storage_fingerprint(database: str, schema: str) -> str:
    """Return an opaque identity for the active PostgreSQL connection.

    The probe intentionally never returns either value.  A live E2E harness
    supplies the expected fingerprint and receives only a boolean match.
    """
    # Keep PostgreSQL's case-sensitive quoted identifiers distinct.  The
    # caller's expected fingerprint is derived from the exact URL/schema text.
    canonical = f"{database.strip()}\x00{schema.strip()}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _ShutdownPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_boot_id: StrictStr
    operation_id: StrictStr




def _task_is_active(task: Any) -> bool:
    done = getattr(task, "done", None)
    # An object that cannot report completion is treated as active.
    return not callable(done) or not bool(done())


def _is_background_worker_session(server: Any, session_id: Any) -> bool:
    key = str(session_id or "").strip()
    if not key:
        return False
    sessions = getattr(server, "_background_worker_session_ids", None)
    return isinstance(sessions, set) and key in sessions


def _task_is_background_worker(server: Any, task: Any) -> bool:
    return _is_background_worker_session(
        server, getattr(task, "_conversation_session_id", None)
    )


# A generation or chat dispatch with no progress for this long is stuck, not
# working: a restart drain does not wait for it.
_STALLED_WORK_SECONDS = 300.0


def _is_stalled(last_progress: datetime | None) -> bool:
    return last_progress is not None and datetime.utcnow() - last_progress > timedelta(
        seconds=_STALLED_WORK_SECONDS
    )


def _generation_is_stalled(server: Any, key: Any) -> bool:
    store = getattr(server, "_conversation_generation_status", None)
    status = store.get(key) if isinstance(store, dict) else None
    updated = status.get("updated_at") if isinstance(status, dict) else None
    try:
        last_progress = datetime.fromisoformat(str(updated).removesuffix("Z")) if updated else None
    except ValueError:
        return False
    return _is_stalled(last_progress)


def _inflight_reasons(server: Any) -> list[str] | None:
    """Read-only look at in-process work; ``None`` means state is unknown."""
    reasons: list[str] = []
    try:
        dispatch = server._conversation_dispatch_tasks
        generation = server._conversation_generation_tasks
        late = server._conversation_late_finalize_tasks
        if not isinstance(dispatch, (set, list, tuple)) or not isinstance(generation, dict):
            return None
        if not isinstance(late, (set, list, tuple)):
            return None
        if any(
            _task_is_active(task) and not _task_is_background_worker(server, task)
            for task in list(dispatch)
        ):
            reasons.append("conversation_dispatch")
        if any(
            _task_is_active(task)
            for session_id, tasks in list(generation.items())
            if not _is_background_worker_session(server, session_id)
            and not _generation_is_stalled(server, session_id)
            for task in list(tasks)
        ):
            reasons.append("conversation_generation")
        if any(
            _task_is_active(task) and not _task_is_background_worker(server, task)
            for task in active_chat_requests(server)
        ):
            reasons.append("admin_restart_chat_active")
        if any(
            _task_is_active(task) and not _task_is_background_worker(server, task)
            for task in list(late)
        ):
            reasons.append("conversation_late_finalize")

        # AgentWork is preemptible by default: shutdown requeues it without
        # spending an attempt.  Only open non-preemptible sections (external
        # sends, partial writes, billing, migrations) hold a shutdown.
        from ...services import work_preemption

        if work_preemption.active_sections():
            reasons.append("agent_work_non_preemptible")

        from ...services import gpu_admission

        with gpu_admission._registry_lock:
            gpu = list(gpu_admission._registry.values())
        for admission in gpu:
            with admission.lock:
                if (
                    admission.phase != "OPEN"
                    or admission.spawns
                    or admission.lease is not None
                    or admission.manifest
                ):
                    reasons.append("gpu_admission_active")
                    break
    except Exception:
        logger.warning("Shutdown in-process busy inspection failed", exc_info=True)
        return None
    return reasons


async def _db_active_reasons(server: Any) -> list[str] | None:
    """Inspect durable chat dispatch work; ``None`` means state is unknown.

    Historical ``uncertain`` AgentRun rows (quarantined remote continuations)
    and admission-only queued stubs are deliberately not counted: they are not
    executing work and must never be resent or cancelled here.
    """
    manager = getattr(server, "_db_manager", None)
    if manager is None or not callable(getattr(manager, "get_session", None)):
        return None
    from ...memory.models import AgentRun, ConversationSession

    # Running and claimable AgentWork rows are not counted: preemptible work
    # is requeued at shutdown, and the non-preemptible part is observed
    # in-process through its open sections.
    queries = [
        (
            "db_chat_dispatch",
            AgentRun.id,
            AgentRun.dispatch_status.in_(("pending", "claimed")),
        ),
    ]
    session = None
    reasons: list[str] = []
    try:
        session = await manager.get_session()
        for reason, column, condition in queries:
            statement = (
                select(
                    column,
                    ConversationSession.context,
                    AgentRun.created_at,
                    AgentRun.updated_at,
                    AgentRun.last_event_at,
                )
                .outerjoin(
                    ConversationSession,
                    ConversationSession.id == AgentRun.session_id,
                )
                .where(condition)
            )
            result = await session.execute(statement)
            active_rows = result.all()
            blocking_rows = [
                run_id
                for run_id, context, *moments in active_rows
                if not (
                    isinstance(context, dict)
                    and context.get("background_worker") is True
                )
                # The run's last event (or the row itself) shows progress.
                and not _is_stalled(max((m for m in moments if m is not None), default=None))
            ]
            if blocking_rows:
                reasons.append(reason)
    except Exception:
        logger.warning("Shutdown DB busy inspection failed", exc_info=True)
        return None
    finally:
        if session is not None:
            try:
                await session.close()
            except Exception:
                logger.debug("Shutdown busy inspection session close failed")
    return reasons


async def _collect_shutdown_busy_reasons(server: Any) -> list[str] | None:
    """Private read-only collector; never stops or cancels anything."""
    try:
        inflight = _inflight_reasons(server)
        if inflight is None:
            return None
        durable = await _db_active_reasons(server)
        if durable is None:
            return None
        runtime_factory = getattr(server, "get_shared_resource_runtime", None)
        if callable(runtime_factory):
            from ...services.shared_resources.gpu_trial import active_gpu_sections
            if await active_gpu_sections(runtime_factory()) and "gpu_admission_active" not in inflight:
                inflight.append("gpu_admission_active")
        return list(dict.fromkeys(inflight + durable))
    except Exception:
        logger.warning("Shutdown busy observation unavailable")
        return None


async def _release_embedding_runtime() -> None:
    """Free the private embedding worker's GPU memory before a graceful exit.

    Busy requests are never cancelled; the worker's own atexit close still
    stops it once the process ends.
    """
    module = sys.modules.get("src.rag.embedding")
    runtime = module.peek_embedding_runtime() if module is not None else None
    if runtime is None:
        return
    try:
        result = await runtime.release()
        logger.info("Embedding runtime release before shutdown: %s", result.get("reason"))
    except Exception:
        logger.warning("Embedding runtime release before shutdown failed", exc_info=True)


def _request_graceful_exit(server: Any) -> None:
    binding = getattr(server, "_graceful_shutdown_binding", None)
    if binding is None:
        raise RuntimeError("graceful shutdown binding is unavailable")
    binding.request_exit()


def runtime_feature_response() -> Dict[str, Any]:
    """Return runtime feature flags with live bot service state."""
    status = runtime_feature_manager.status()
    # edition:personal begin voice
    status["discord_bot_service"] = discord_bot_service.status()
    # edition:personal end voice
    # Application capability flags are distinct from the low-level runtime
    # adapter flags above.  Include the effective profile values so clients
    # can hide company/autonomous panels without treating missing keys as an
    # implicit allow.
    status["application_features"] = Features.get_all()
    return status


def _with_qdrant_health(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Expose managed Qdrant degradation without changing API liveness."""
    qdrant = managed_qdrant_status()
    if qdrant.get("mode") == "local-managed":
        payload["qdrant"] = qdrant
    return _with_browser_health(payload)


def _with_browser_health(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Expose only the process-local, no-I/O browser status projection."""
    if local_browser.is_enabled():
        payload["browser"] = local_browser.status().to_dict()
    return payload


def register_system_routes(app: Application, server: "WebChatServer") -> None:
    """health / admin restart / runtime features 系ルートを登録する"""
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    # edition:personal begin mobile
    # Native mobile performs this unauthenticated proof before sending a JWT.
    # Keep it in the system route registrar so server.py remains the stable
    # composition root and the endpoint stays hidden from shared OpenAPI.
    register_mobile_identity_routes(app, server)
    # edition:personal end mobile

    def health_snapshot():
        # edition:personal begin free-team
        from ...services.free_team_service import openai_usage_actual_health_status
        # edition:personal end free-team
        from ...service_manager._native_runtime import current_generation

        migration = getattr(server, "_feedback_migration_status", "ready")
        degraded = Features.is_enterprise() and migration != "ready"
        payload = {
            "status": "degraded" if degraded else "ok",
            "boot_id": BOOT_ID,
        }
        # edition:personal begin free-team
        payload["openai_usage_actual"] = openai_usage_actual_health_status()
        # edition:personal end free-team
        generation = current_generation()
        if generation:
            payload["native_generation"] = generation
        if degraded:
            payload["feedback_migration"] = migration
        return JSONResponse(_with_qdrant_health(payload), status_code=503 if degraded else 200)

    @app.get("/health")
    async def health_check():
        """認証不要のヘルスチェック"""
        return health_snapshot()

    @app.get("/api/health")
    async def api_health_check():
        """認証不要のAPIヘルスチェック"""
        return health_snapshot()

    @app.get("/api/verification/storage", include_in_schema=False)
    async def verification_storage_probe(request: Request):
        """Confirm the actual FastAPI DB target without disclosing identity.

        This is a read-only, internal-authenticated handshake used by live E2E
        setup.  An absent/stale server, a DB mismatch, and an unavailable DB
        all fail closed; no connection details or credentials are returned.
        """
        configured_key = str(os.environ.get("INTERNAL_API_KEY", "") or "").strip()
        supplied_key = str(request.headers.get("x-internal-auth", "") or "").strip()
        if not configured_key or not supplied_key or not hmac.compare_digest(
            supplied_key, configured_key
        ):
            return JSONResponse({"verified": False}, status_code=404)

        expected = str(
            request.headers.get(_STORAGE_FINGERPRINT_HEADER, "") or ""
        ).strip().lower()
        if not _STORAGE_FINGERPRINT_RE.fullmatch(expected):
            return JSONResponse({"verified": False}, status_code=400)

        manager = getattr(server, "_db_manager", None)
        if manager is None or not callable(getattr(manager, "get_session", None)):
            return JSONResponse({"verified": False}, status_code=503)

        session = None
        try:
            session = await manager.get_session()
            result = await session.execute(
                text(
                    "select current_database() as database_name, "
                    "current_schema() as schema_name"
                )
            )
            row = result.first()
            if row is None:
                return JSONResponse({"verified": False}, status_code=503)
            database = getattr(row, "database_name", None)
            schema = getattr(row, "schema_name", None)
            if database is None or schema is None:
                database, schema = row[0], row[1]
            actual = _storage_fingerprint(str(database), str(schema))
        except Exception:
            return JSONResponse({"verified": False}, status_code=503)
        finally:
            if session is not None:
                try:
                    await session.close()
                except Exception:
                    logger.debug("Verification storage probe session close failed")

        if not hmac.compare_digest(actual, expected):
            return JSONResponse({"verified": False}, status_code=409)
        return JSONResponse({"verified": True}, status_code=200)

    @app.post(
        "/api/admin/restart",
        responses={
            409: {"description": "A restart is already in progress, or the managed restart target changed"},
            503: {"description": "The restart could not be launched"},
        },
    )
    async def admin_restart(request: Request, _: None = Depends(require_auth)):
        """管理者限定: 実行中の処理を待たずに全プロセスを即時に強制再起動する"""
        is_admin = await server._is_admin_user(request)
        if not is_admin:
            raise HTTPException(status_code=403, detail="Admin only")

        # Managed Windows installations use exactly the same verify, forced
        # stop, swap and start path as the operator CLI. Never fall back to
        # exit 42 when that path cannot be launched.
        expected = request.headers.get("x-aoitalk-restart-boot")
        if expected is not None and (expected != BOOT_ID or not managed_restart_enabled()):
            raise HTTPException(status_code=409, detail="Managed restart target unavailable")
        if managed_restart_enabled():
            previous = getattr(server, "_managed_admin_restart", None)
            if (getattr(server, "_managed_restart_launching", False) is True
                    or (previous is not None and previous.process.poll() is None)):
                return JSONResponse(
                    {"success": False, "error": "restart_pending"}, status_code=409
                )
            try:
                server._managed_restart_launching = True

                async def launch():
                    try:
                        server._managed_admin_restart = await asyncio.to_thread(
                            launch_managed_restart, HOME_ROOT, BOOT_ID, request.headers)
                    finally:
                        server._managed_restart_launching = False

                await asyncio.shield(launch())
            except (OSError, ValueError, RuntimeError):
                logger.exception("Managed admin restart could not be launched")
                return JSONResponse(
                    {"success": False, "error": "restart_unavailable"}, status_code=503
                )
            logger.info("Admin restart requested — canonical restart operator launched")
            return JSONResponse({"success": True, "managed": True, "message": "再起動を開始します"})

        # Standalone run.bat installations retain their local launcher path.
        # Owner rule 2026-12-23: the restart is forced. Running Jobs, chats,
        # drain reservations and unknown busy state never refuse it. Only a
        # repeat of an exit already scheduled is answered as pending.
        if getattr(server, "_forced_restart_scheduled", False):
            return JSONResponse(
                {
                    "success": False,
                    "error": "restart_pending",
                    "message": "再起動を実行中です。",
                },
                status_code=409,
            )
        server._forced_restart_scheduled = True
        # Fence new chat sends for the last moment before the exit.
        reserved = reserve_admin_restart(server)
        logger.info("Admin restart requested — forced exit with code 42")

        async def _restart():
            await asyncio.sleep(0.5)
            try:
                from src.service_manager import kill_services

                project_root = HOME_ROOT
                if not launch_restart_watchdog(project_root):
                    logger.warning("Failed to launch restart fallback watchdog")

                kill_services()
            finally:
                # exit code 42 signals run.bat to restart all services. The
                # detached watchdog only relaunches run.bat when that launcher
                # never enters a fresh :start cycle.
                os._exit(42)

        restart_task = _restart()
        try:
            asyncio.create_task(restart_task)
        except RuntimeError:
            restart_task.close()
            server._forced_restart_scheduled = False
            if reserved:
                release_admin_restart(server)
            logger.warning("Admin restart refused; event loop is unavailable")
            return JSONResponse(
                {"success": False, "error": "restart_unavailable"}, status_code=503
            )
        return JSONResponse({"success": True, "message": "再起動します"})

    @app.get("/api/admin/restart", include_in_schema=False)
    async def admin_restart_status(request: Request, _: None = Depends(require_auth)):
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Admin only")
        operation = getattr(server, "_managed_admin_restart", None)
        return JSONResponse(operation.status() if operation else {"state": "idle"})

    shutdown_gate = GracefulShutdownGate(
        BOOT_ID, lambda: _request_graceful_exit(server)
    )

    def _shutdown_error(exc: GracefulShutdownError) -> JSONResponse:
        return JSONResponse(
            {"success": False, "error": exc.code}, status_code=exc.http_status
        )

    async def _dispatch_shutdown(operation_id: str) -> None:
        await _release_embedding_runtime()
        try:
            shutdown_gate.dispatch(operation_id)
        except GracefulShutdownError as exc:
            release_admin_restart(server)
            logger.error("Graceful shutdown dispatch failed: %s", exc.code)

    def _shutdown_supported() -> bool:
        binding = getattr(server, "_graceful_shutdown_binding", None)
        try:
            return binding is not None and binding.supported() is True
        except Exception:
            return False

    async def _drain_shutdown(operation_id: str) -> None:
        # The drain loop has just observed an idle state; the gate keeps this
        # one-shot and refuses a conflicting /api/admin/shutdown operation.
        shutdown_gate.prepare(
            expected_boot_id=BOOT_ID, operation_id=operation_id, busy_reasons=[]
        )
        await _release_embedding_runtime()
        shutdown_gate.dispatch(operation_id)

    async def _require_admin(request: Request) -> None:
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Admin only")

    async def graceful_shutdown(payload: _ShutdownPayload) -> JSONResponse:
        """処理中でないときだけ正常終了する。処理中は 409 と理由コードを返す。"""

        def prepare(busy_reasons):
            return shutdown_gate.prepare(
                expected_boot_id=payload.expected_boot_id,
                operation_id=payload.operation_id,
                busy_reasons=busy_reasons,
            )

        # With an unknown busy state the gate still resolves stale boot,
        # malformed keys, replays and key conflicts first.
        try:
            receipt = prepare(None)
        except GracefulShutdownError as exc:
            if exc.code != "busy_state_unknown":
                return _shutdown_error(exc)
        else:
            return JSONResponse(
                {"success": receipt.state != "failed", **receipt.to_dict()}
            )

        if not _shutdown_supported():
            return JSONResponse(
                {"success": False, "error": "shutdown_unavailable"}, status_code=503
            )
        # The immediate shutdown and local power paths have no drain watcher.
        # Close admission before observing work, including across DB awaits.
        if not reserve_admin_restart(server):
            return JSONResponse(
                {"success": False, "error": "operation_busy", "busy_reasons": ["admin_restart_pending"]},
                status_code=409,
            )
        prepared = False
        try:
            busy_reasons = await _collect_shutdown_busy_reasons(server)
            receipt = prepare(busy_reasons)
            prepared = True
        except GracefulShutdownError as exc:
            if exc.code == "operation_busy":
                logger.info("Graceful shutdown refused; busy: %s", busy_reasons)
                return JSONResponse(
                    {"success": False, "error": exc.code, "busy_reasons": list(busy_reasons)},
                    status_code=exc.http_status,
                )
            return _shutdown_error(exc)
        finally:
            if not prepared:
                release_admin_restart(server)

        class _ShutdownResponse(JSONResponse):
            async def __call__(self, scope, receive, send):
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    if shutdown_gate.release_if_unsent(receipt.operation_id):
                        release_admin_restart(server)

        logger.info("Graceful shutdown accepted for operation %s", receipt.operation_id)
        return _ShutdownResponse(
            {"success": True, **receipt.to_dict()},
            background=BackgroundTask(_dispatch_shutdown, receipt.operation_id),
        )

    @app.post("/api/admin/shutdown", include_in_schema=False)
    async def admin_shutdown(request: Request, _: None = Depends(require_auth)):
        """管理者限定: 管理された無処理窓での正常終了 (run.bat は exit 0 で終了)"""
        is_admin = await server._is_admin_user(request)
        if not is_admin:
            raise HTTPException(status_code=403, detail="Admin only")
        try:
            payload = _ShutdownPayload.model_validate(await request.json())
        except (ValueError, ValidationError):
            return JSONResponse(
                {"success": False, "error": "invalid_request"}, status_code=422
            )
        return await graceful_shutdown(payload)

    register_power_routes(app, server, require_auth, _ShutdownPayload, graceful_shutdown)

    @app.get("/api/runtime/features")
    async def get_runtime_features(_: None = Depends(require_auth)):
        """Expose explicit runtime feature/adaptor state."""
        # edition:personal begin voice
        discord_bot_service.configure(server.config)
        # edition:personal end voice
        return JSONResponse(runtime_feature_response())

    @app.patch("/api/runtime/features")
    async def update_runtime_feature(
        payload: RuntimeFeaturePatchPayload,
        request: Request,
        _: None = Depends(require_auth),
    ):
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Admin only")
        changes = payload.changes()
        static_features = {
            "local_mic": "voice_input",
            "local_speaker": "tts_output",
            "tts": "tts_output",
            # edition:personal begin voice
            "discord_bot": "discord_bot",
            "discord_text": "discord_bot",
            "discord_vc_input": "discord_bot",
            "discord_vc_output": "discord_bot",
            # edition:personal end voice
        }
        for feature, enabled in changes.items():
            static_feature = static_features.get(feature)
            if enabled and static_feature and not Features.is_enabled(static_feature):
                raise HTTPException(
                    status_code=403,
                    detail="Runtime feature is disabled in this Enterprise profile",
                )

        try:
            await runtime_feature_coordinator.update_features(
                changes,
                config=server.config,
                # edition:personal begin voice
                discord_service=discord_bot_service,
                # edition:personal end voice
            )
            status = runtime_feature_response()
            definitions = {item["key"]: item for item in status["definitions"]}
            return JSONResponse(
                {
                    "status": "updated",
                    "restart_required": any(
                        bool(definitions.get(feature, {}).get("restart_required"))
                        for feature in changes
                    ),
                    **status,
                }
            )
        except RuntimeFeatureRollbackError as exc:
            logger.critical("Runtime feature rollback failed", exc_info=True)
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except Exception as exc:
            logger.error("Runtime feature update failed: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=(400 if isinstance(exc, ValueError) else 503),
                detail=f"ランタイム機能の変更に失敗しました: {exc}",
            ) from exc
