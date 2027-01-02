"""Project Steward durable per-project worker under AutomationRuntime.

The historical state/history tables remain authoritative to preserve encrypted cursors.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Mapping, Optional

from sqlalchemy import case, or_, select, update
from sqlalchemy.exc import IntegrityError

from ..llm.call_observation import CALL_INT_LABELS, CALL_TEXT_LABELS, closed_text_fact
from ..llm.generation_error import (
    GenerationErrorKind,
    classify_generation_error,
    daily_rate_limit,
)
from ..memory.models import HeartbeatRunState, Project

# Heartbeat run history is an optional companion to the scheduler state.  The
# history model/repository is loaded lazily so lightweight test databases and
# older deployments which have not applied its migration can continue to run
# the scheduler without making logging a correctness dependency.
try:  # pragma: no cover - exercised when the history migration is installed
    from .history import HeartbeatRunHistoryRepository, project_result as _project_history_result
except Exception:  # pragma: no cover - compatibility with pre-history trees
    HeartbeatRunHistoryRepository = None  # type: ignore[assignment,misc]
    _project_history_result = None  # type: ignore[assignment]
from .models import StewardSchedule

logger = logging.getLogger(__name__)

HEARTBEAT_OK = "HEARTBEAT_OK"
HEARTBEAT_RETRY_DELAY = timedelta(minutes=10)
HEARTBEAT_RETRY_JITTER_SECONDS = 120
HEARTBEAT_STALE_AFTER = timedelta(minutes=15)

# Project Steward execution is intentionally single-flight across scopes and
# runner instances on the canonical heartbeat event loop.  The callback may
# share provider/session resources that do not support concurrent requests, and
# startup catch-up should not create an error storm by launching every project
# at once.
_project_steward_execution_lock = asyncio.Lock()

ERROR_EXECUTOR_UNAVAILABLE = "executor_unavailable"
ERROR_EXECUTION_FAILED = "execution_failed"
ERROR_EXECUTION_TIMEOUT = "execution_timeout"
ERROR_STALE_RUNNING = "stale_running_recovered"
# A 429 whose response explicitly names a DAILY limit (OpenRouter's free-tier daily cap).  It opens the provider circuit like a 402 does; a minute-level 429 never does.
ERROR_RATE_LIMIT_DAILY = "rate_limit_daily"
# The circuit follows the reset moment the response states, kept short of a day-plus so a wrong or stale value cannot park the scheduler: a moment that is
# not in the future, or further away than this, is not trusted and the circuit takes its ordinary 30/60/120 minute length.
DAILY_LIMIT_MAX_WAIT = timedelta(hours=36)
# The first probe after the stated reset waits this long, so a provider clock that is a little ahead of ours does not cost a wasted request.
DAILY_LIMIT_RESET_MARGIN = timedelta(seconds=60)

_CURSOR_UNSET = object()
# A result that does not return ``selection_state_json`` leaves that column alone.
_SELECTION_UNSET = object()

# Closed vocabulary of Project Steward phases (names only).  The Steward keeps
# the phase it is in current in a plain dict owned by the runner, so a run the
# runner cancels or sees fail can still be attributed to a phase.
_STEWARD_PHASES = frozenset(
    {
        "collect",
        "generation",
        "validation",
        "apply",
        "candidate_review",
        "questions",
    }
)


# Integer facts a phase may show in the timeout / failure log (labels are fixed; nothing else is ever printed).
# The Steward's own "実行区間" line uses the same list (ProjectStewardService has an equal copy; a test keeps them equal).
_PHASE_COUNT_FACTS = (
    ("prompt_chars", "prompt"),
    ("response_chars", "resp"),
    ("evidence_rows", "rows"),
    ("active_memories", "active"),
    ("mem_shown", "mem_shown"),
    ("mem_relevant", "mem_rel"),
    ("mem_fair", "mem_fair"),
    ("mem_overflow", "mem_over"),
    ("mem_reserve", "mem_res"),
    ("mem_unshowable", "mem_unshow"),
    ("mem_revised", "mem_rev"),
    ("mem_fair_turn", "fair_turn"),
    ("mem_deferred", "mem_def"),
    ("mem_deferred_turn", "def_turn"),
    ("mem_paging", "paging"),
    ("upserts", "upserts"),
    ("forgets", "forgets"),
    ("apply_tries", "tries"),
    ("apply_returned", "returned"),
    ("apply_slowest_ms", "slow_ms"),
    ("apply_enqueue_ms", "enq_ms"),
    ("apply_in_enqueue", "in_enq"),
) + CALL_INT_LABELS  # the model-call facts are labelled where they are defined (call_observation.CALL_FACTS)
# Text facts of a phase that may be printed: only a closed finish_reason and a charset-checked model id (anything else is "other").
_PHASE_TEXT_FACTS = CALL_TEXT_LABELS


def _counts_text(facts: Any) -> str:
    """``prompt=N,resp=M,rows=K`` from integer facts, then the closed text facts (finish, model); never anything else."""

    if not isinstance(facts, Mapping):
        return ""
    parts = []
    for key, label in _PHASE_COUNT_FACTS:
        value = facts.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            parts.append(f"{label}={value}")
    for key, label in _PHASE_TEXT_FACTS:
        value = facts.get(key)
        if closed_text_fact(key, value):
            parts.append(f"{label}={value}")
    return ",".join(parts)


def _value_digest(value: Any) -> str:
    """First 12 hex digits of the sha256 of a JSON value (None -> '-').  A receipt, never the value."""

    if value is None:
        return "-"
    try:
        try:
            text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            text = repr(value)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    except Exception:  # e.g. a self-referencing value: a receipt must never fail the run it describes
        return "unreadable"


def _progress_snapshot(progress: Mapping[str, Any] | None) -> tuple[str | None, float | None, str]:
    """Return (phase, seconds in that phase, finished-phase summary).

    Only closed-vocabulary phase names and numbers are read; anything else in
    the shared dict is ignored.
    """

    if not isinstance(progress, Mapping):
        return None, None, "-"
    phase = progress.get("phase")
    phase = phase if isinstance(phase, str) and phase in _STEWARD_PHASES else None
    phase_seconds = None
    started = progress.get("phase_started_monotonic")
    if phase is not None and isinstance(started, (int, float)):
        phase_seconds = max(0.0, time.monotonic() - float(started))
    parts: list[str] = []
    finished = progress.get("phases")
    if isinstance(finished, list):
        for entry in finished[:16]:
            if (
                isinstance(entry, Mapping)
                and entry.get("name") in _STEWARD_PHASES
                and isinstance(entry.get("seconds"), (int, float))
            ):
                counts = _counts_text(entry)
                parts.append(
                    f"{entry['name']}={float(entry['seconds']):.1f}s"
                    + (f"({counts})" if counts else "")
                )
    return phase, phase_seconds, " ".join(parts) or "-"


def _steward_failure_facts(progress: Mapping[str, Any], exc: BaseException) -> dict[str, Any]:
    """Project fixed diagnostic fields only; never serialize exception text."""
    allowed = {"TimeoutError", "ValueError", "TypeError", "RuntimeError", "ProjectStewardExecutionError", "ProjectStewardValidationError", "HTTPStatusError", "APIStatusError", "RateLimitError"}
    name = type(exc).__name__
    facts: dict[str, Any] = {"exception_type": name if name in allowed else "Exception"}
    try:
        status = getattr(exc, "status_code", None)
        if type(status) is not int:
            status = getattr(getattr(exc, "response", None), "status_code", None)
        if type(status) is int and 100 <= status <= 599:
            facts["http_status"] = status
    except Exception:
        pass
    phases = progress.get("phases")
    entries = list(phases) if isinstance(phases, list) else []
    entries.append(progress.get("phase_facts"))
    for entry in entries:
        if isinstance(entry, Mapping):
            count = entry.get("evidence_rows")
            if type(count) is int and count >= 0:
                facts["evidence_count"] = count
    return facts


def _quota_diagnostic(exc: BaseException) -> tuple[str, str, str, str]:
    """Read only allowlisted structured fields; never render provider content."""
    def attribute(obj: Any, name: str) -> Any:
        try:
            return getattr(obj, name, None)
        except Exception:
            return None

    status = attribute(exc, "status_code")
    if type(status) is not int or status not in (401, 402, 403, 404, 429, 500, 503):
        status = attribute(attribute(exc, "response"), "status_code")
    safe_status = str(status) if type(status) is int and status in (401, 402, 403, 404, 429, 500, 503) else "unknown"

    allowed_codes = {
        "insufficient_quota", "billing_hard_limit_reached",
        "project_spend_limit_exceeded", "organization_spend_limit_exceeded",
        "quota_exceeded", "credit_balance_exhausted", "rate_limit_exceeded",
    }
    body = attribute(exc, "body")
    payload = body.get("error") if type(body) is dict else None
    if type(payload) is not dict:
        payload = body if type(body) is dict else {}
    candidates = (payload.get("code"), payload.get("type"), attribute(exc, "code"))
    code = next((value for value in candidates if type(value) is str and value in allowed_codes), "unknown")
    metadata = payload.get("metadata")
    if type(metadata) is not dict:
        metadata = {}
    allowed_sources = {
        "openrouter_credits", "openrouter_in_flight_budget", "openrouter_key_limit",
        "openrouter_guardrail_budget", "openrouter_workspace_budget", "openrouter_free_tier_daily",
    }
    allowed_reasons = {"weight_exceeds_budget", "in_flight_budget_exhausted"}
    source = metadata.get("limit_source")
    reason = metadata.get("reason")
    source = source if type(source) is str and source in allowed_sources else "unknown"
    reason = reason if type(reason) is str and reason in allowed_reasons else "unknown"
    return safe_status, code, source, reason


class ProjectStewardWorker:
    """Heartbeatのdurableバックグラウンド実行を管理する。"""

    def __init__(
        self,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        schedule: StewardSchedule | None = None,
        history_repository: Any | None = None,
        execute_callback: Optional[
            Callable[
                [StewardSchedule, Dict[str, Any]],
                Awaitable[Mapping[str, Any]],
            ]
        ] = None,
    ):
        self._running = False

        self._admin_notify_fn: Optional[Callable[[Dict[str, Any]], Coroutine]] = None
        self._last_results: Dict[str, Dict[str, Any]] = {}
        self._provider_circuits: Dict[str, Dict[str, Any]] = {}
        self._provider_circuits_loaded: set[str] = set()
        self._circuit_restore_failures_logged: set[str] = set()

        self._session_factory = session_factory
        self._clock = clock or datetime.utcnow
        self.schedule = schedule or StewardSchedule()
        self._execute_callback = execute_callback
        # Run history is observational.  Keep an injectable repository for
        # tests/alternate persistence backends and resolve the production
        # adapter lazily to preserve compatibility with pre-migration stores.
        self._history_repository = history_repository
        self._history_repository_checked = history_repository is not None

        self._check_interval = 60  # メインループのチェック間隔（秒）
        self._heartbeat_timeout_seconds = float(
            os.getenv("AOITALK_HEARTBEAT_TIMEOUT_SECONDS", "60")
        )

    def set_execute_callback(
        self,
        callback: Optional[
            Callable[
                [StewardSchedule, Dict[str, Any]],
                Awaitable[Mapping[str, Any]],
            ]
        ],
    ) -> None:
        """Heartbeatの唯一のagent/steward実行境界を設定する。"""
        self._execute_callback = callback

    def set_admin_notify_fn(self, fn: Callable[[Dict[str, Any]], Coroutine]) -> None:
        """管理者向け通知ブロードキャスト関数を設定"""
        self._admin_notify_fn = fn

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is not None:
            value = value.astimezone().astimezone(tz=None).replace(tzinfo=None)
        return value

    async def _get_session(self):
        if self._session_factory is not None:
            session = self._session_factory()
            if asyncio.iscoroutine(session):
                session = await session
            return session

        from ..memory.database import get_database_manager

        return await get_database_manager().get_session()

    @staticmethod
    async def _close_session(session: Any) -> None:
        close = getattr(session, "close", None)
        if not callable(close):
            return
        result = close()
        if asyncio.iscoroutine(result):
            await result

    @staticmethod
    async def _rollback_quietly(session: Any) -> None:
        rollback = getattr(session, "rollback", None)
        if not callable(rollback):
            return
        try:
            result = rollback()
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            pass

    def _resolve_history_repository(self) -> Any | None:
        """Resolve the optional durable run-history adapter.

        History is deliberately outside the scheduler state transaction.  A
        deployment can therefore run an older schema (or a unit-test SQLite
        database that only creates ``heartbeat_run_states``) while still
        making normal Heartbeat progress.  Callers treat a missing adapter or
        table as an observational failure and continue.
        """

        if self._history_repository_checked:
            return self._history_repository

        self._history_repository_checked = True
        repository_type = HeartbeatRunHistoryRepository
        if repository_type is None:
            try:
                from .history import HeartbeatRunHistoryRepository as repository_type
            except Exception:
                return None

        constructors = (
            lambda: repository_type(session_factory=self._session_factory),
            lambda: repository_type(self._session_factory),
            lambda: repository_type(),
        )
        for constructor in constructors:
            try:
                self._history_repository = constructor()
                return self._history_repository
            except TypeError:
                continue
            except Exception:
                logger.debug(
                    "Heartbeat history repository initialization failed",
                    exc_info=True,
                )
                return None
        return None

    @staticmethod
    def _history_identifier(value: Any) -> Any | None:
        """Extract a history row identifier from repository return values."""

        if value is None:
            return None
        if isinstance(value, Mapping):
            return value.get("id") or value.get("run_id") or value.get("history_id")
        return getattr(value, "id", None) or value

    async def _history_call(self, operation: str, **kwargs: Any) -> Any | None:
        """Invoke one repository operation without allowing errors to escape."""

        repository = self._resolve_history_repository()
        if repository is None:
            return None

        method = getattr(repository, operation, None)
        if not callable(method):
            return None

        # Repositories evolved while the history schema was being introduced.
        # Filter optional kwargs for older adapters, while retaining all values
        # for implementations that explicitly accept ``**kwargs``.
        call_kwargs = dict(kwargs)
        try:
            signature = inspect.signature(method)
            parameters = signature.parameters
            accepts_var_kwargs = any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
            if not accepts_var_kwargs:
                accepted = set(parameters)
                # The row identifier has appeared under all three names in
                # early adapters.  Translate it to the one the method uses.
                identifier = (
                    call_kwargs.get("history_id")
                    or call_kwargs.get("run_id")
                    or call_kwargs.get("id")
                )
                if identifier is not None:
                    for key in ("history_id", "run_id", "id"):
                        if key in accepted:
                            call_kwargs[key] = identifier
                call_kwargs = {
                    key: value
                    for key, value in call_kwargs.items()
                    if key in accepted
                }
        except (TypeError, ValueError):
            # Some C-extension/test doubles do not expose a signature.  They
            # generally accept **kwargs; let the invocation decide.
            pass

        try:
            result = method(**call_kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception:
            # Logging must never change Heartbeat retry/cursor semantics.  A
            # missing table after a rolling deployment is expected, so keep
            # this at debug level rather than filling the application log.
            logger.debug(
                "Heartbeat run history operation failed: %s",
                operation,
                exc_info=True,
            )
            return None

    @staticmethod
    def _history_text(value: Any, *, limit: int) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        return text[:limit]

    @classmethod
    def _history_questions(cls, value: Any) -> list[dict[str, str]]:
        """Project only bounded, safe question metadata into run history."""

        if not isinstance(value, (list, tuple)):
            return []
        questions: list[dict[str, str]] = []
        for item in list(value)[:16]:
            if not isinstance(item, Mapping):
                continue
            title = cls._history_text(item.get("title"), limit=200)
            message = cls._history_text(item.get("message"), limit=500)
            urgency = cls._history_text(item.get("urgency"), limit=24) or "normal"
            if title is None and message is None:
                continue
            questions.append(
                {
                    "title": title or "Question",
                    "message": message or "",
                    "urgency": urgency,
                }
            )
        return questions

    @classmethod
    def _history_result_projection(
        cls,
        result: Mapping[str, Any] | None,
        *,
        status: str,
        next_cursor: Any = _CURSOR_UNSET,
        fallback_cursor: Any = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        # Keep one sanitizer as the source of truth for all history writes.
        # In particular, this prevents the direct-model compatibility path
        # from ever persisting raw question text, evidence-shaped keys, or
        # exception messages.
        source = dict(result) if isinstance(result, Mapping) else {}
        if _project_history_result is None:
            return {
                "status": "failed" if status not in {"ok", "success", "alert"} else "succeeded",
                "success": status in {"ok", "success", "alert"},
                "memory_upsert_count": 0,
                "forgotten_count": 0,
                "question_count": 0,
                "continuation_pending": bool(source.get("continuation_pending")),
                "forced": bool(source.get("forced")),
                "generic_action_count": 0,
                "generic_action_failure_count": 0,
                "result_summary": None,
                "questions_json": [],
                "safe_error_code": None,
                "error_code": None,
            }
        projected = _project_history_result(
            source,
            status=status,
            error_code=error_code,
        )
        return {
            **projected,
            # Compatibility aliases consumed by transitional repositories;
            # ``cursor_json`` and ``error_message`` are intentionally omitted.
            "questions_json": projected["questions"],
            "error_code": projected["safe_error_code"],
        }

    async def _history_start(
        self,
        heartbeat: StewardSchedule,
        claim: Dict[str, Any],
    ) -> Any | None:
        """Best-effort append of a ``running`` history row after claiming."""

        values = {
            "heartbeat_name": heartbeat.name,
            "mode": heartbeat.mode,
            "scope_type": claim.get("scope_type"),
            "scope_id": claim.get("scope_id"),
            "project_id": claim.get("project_id"),
            "owner_user_id": claim.get("owner_user_id"),
            "started_at": claim.get("started_at"),
            "completed_at": None,
            "status": "running",
            "success": None,
            "forced": bool(claim.get("force")),
            "memory_upsert_count": 0,
            "forgotten_count": 0,
            "question_count": 0,
            "continuation_pending": False,
            "result_summary": None,
            "questions_json": [],
            "safe_error_code": None,
            "generic_action_count": 0,
            "generic_action_failure_count": 0,
        }
        started = await self._history_call("start_run", **values)
        if started is None:
            started = await self._history_call("record_start", **values)
        identifier = self._history_identifier(started)
        if identifier is not None:
            return identifier

        # Direct-model fallback keeps the adapter useful during a partial
        # deployment where the repository module is unavailable.  Filter by
        # reflected columns so small test doubles and transitional schemas are
        # tolerated without changing scheduler state.
        try:
            from ..memory.models import HeartbeatRunHistory
        except Exception:
            return None

        session = None
        try:
            session = await self._get_session()
            columns = set(HeartbeatRunHistory.__table__.columns.keys())
            row = HeartbeatRunHistory(
                **{
                    key: value
                    for key, value in values.items()
                    if key in columns
                }
            )
            session.add(row)
            await session.commit()
            return getattr(row, "id", None)
        except Exception:
            if session is not None:
                await self._rollback_quietly(session)
            return None
        finally:
            if session is not None:
                await self._close_session(session)

    async def _history_complete(
        self,
        heartbeat: StewardSchedule,
        claim: Mapping[str, Any],
        *,
        result: Mapping[str, Any] | None,
        status: str,
        next_cursor: Any = _CURSOR_UNSET,
        error_code: str | None = None,
    ) -> None:
        """Best-effort terminalization; never raises into scheduler logic."""

        result_for_history = dict(result) if isinstance(result, Mapping) else {}
        result_for_history["mode"] = heartbeat.mode
        result_for_history.setdefault("forced", bool(claim.get("force")))
        projection = self._history_result_projection(
            result_for_history,
            status=status,
            next_cursor=next_cursor,
            fallback_cursor=claim.get("cursor_json"),
            error_code=error_code,
        )
        completed_at = self._now()
        values = {
            "heartbeat_name": heartbeat.name,
            "mode": heartbeat.mode,
            "scope_type": claim.get("scope_type"),
            "scope_id": claim.get("scope_id"),
            "project_id": claim.get("project_id"),
            "owner_user_id": (
                result_for_history.get("owner_user_id")
                if isinstance(result_for_history, Mapping)
                else claim.get("owner_user_id")
            ),
            "started_at": claim.get("started_at"),
            "completed_at": completed_at,
            **projection,
        }
        # ``HeartbeatRunHistoryRepository.complete_run`` accepts a projected
        # result mapping.  Supplying this explicit mapping also keeps the
        # adapter compatible with repositories that expose only the compact
        # ``record_run`` contract instead of individual count parameters.
        values["result"] = {
            "status": projection["status"],
            "memory_upsert_count": projection["memory_upsert_count"],
            "forgotten_count": projection["forgotten_count"],
            "question_count": projection["question_count"],
            "continuation_pending": projection["continuation_pending"],
            "questions": projection["questions_json"],
            "result_summary": projection["result_summary"],
            "safe_error_code": projection["safe_error_code"],
        }
        # Closed phase name of a run that did not complete (see history.py for
        # the allowlist); it only becomes a token in the closed summary.
        if isinstance(result_for_history.get("failed_phase"), str):
            values["result"]["failed_phase"] = result_for_history["failed_phase"]
        for key in ("mode", "exception_type", "http_status", "evidence_count", "docs_candidates_created", "docs_auto_applied", "docs_updates_rejected", "docs_update_failures", "docs_evidence_stale"):
            if key in result_for_history:
                values["result"][key] = result_for_history[key]
        history_id = claim.get("history_id")
        if history_id is not None:
            values["history_id"] = history_id
            values["run_id"] = history_id
            completed = await self._history_call("complete_run", **values)
            if completed is None:
                await self._history_call("record_complete", **values)
        else:
            recorded = await self._history_call("record_run", **values)
            if recorded is None:
                # Direct fallback for a repository-less partial deployment.
                try:
                    from ..memory.models import HeartbeatRunHistory
                    session = await self._get_session()
                    columns = set(HeartbeatRunHistory.__table__.columns.keys())
                    row = HeartbeatRunHistory(
                        **{
                            key: value
                            for key, value in values.items()
                            if key in columns and key not in {"history_id", "run_id"}
                        }
                    )
                    session.add(row)
                    await session.commit()
                except Exception:
                    if "session" in locals() and session is not None:
                        await self._rollback_quietly(session)
                finally:
                    if "session" in locals() and session is not None:
                        await self._close_session(session)

    async def _history_prune(self, heartbeat_name: str | None = None) -> None:
        """Apply repository retention policy without making it required."""

        # Let the repository's configured age/per-scope limits remain
        # authoritative; this call merely gives it an opportunity to clean up
        # after a terminal run.  Retention is observer work and is never part
        # of the scheduler state transaction.
        values: dict[str, Any] = {"heartbeat_name": heartbeat_name}
        purged = await self._history_call("purge", **values)
        if purged is None:
            await self._history_call("prune", **values)

    async def _reconcile_stale_history(self) -> int:
        """Mark orphaned ``running`` history rows failed at startup."""

        now = self._now()
        cutoff = now - HEARTBEAT_STALE_AFTER
        values = {
            "now": now,
            "cutoff": cutoff,
            "error_code": ERROR_STALE_RUNNING,
            "error_message": ERROR_STALE_RUNNING,
        }
        for operation in (
            "reconcile_stale_runs",
            "recover_stale_runs",
            "mark_stale_running",
        ):
            result = await self._history_call(operation, **values)
            if result is not None:
                try:
                    return int(result)
                except (TypeError, ValueError):
                    return 0

        # Repository-less fallback.  Missing table/schema errors are swallowed
        # just like the adapter path above.
        try:
            from sqlalchemy import select
            from ..memory.models import HeartbeatRunHistory
            session = await self._get_session()
            rows = (
                (
                    await session.execute(
                        select(HeartbeatRunHistory)
                        .where(
                            HeartbeatRunHistory.status == "running",
                            HeartbeatRunHistory.started_at < cutoff,
                        )
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.status = "stale"
                row.success = False
                row.completed_at = now
                row.safe_error_code = ERROR_STALE_RUNNING
                row.updated_at = now
            if rows:
                await session.commit()
            else:
                await session.rollback()
            return len(rows)
        except Exception:
            if "session" in locals() and session is not None:
                await self._rollback_quietly(session)
            return 0
        finally:
            if "session" in locals() and session is not None:
                await self._close_session(session)

    async def start(self) -> None:
        """バックグラウンドタスクを開始（外部スケジューラ使用時は復旧のみ）。"""
        if self._running:
            return

        await self._recover_stale_running()
        try:
            await self._reconcile_stale_history()
        except Exception:
            # Defensive guard for custom repositories: history reconciliation
            # is observational and must never prevent scheduler startup.
            logger.debug(
                "Heartbeat run history startup reconciliation failed",
                exc_info=True,
            )
        await self._reschedule_project_steward_startup_catchup()
        self._running = True
        logger.info("[ProjectStewardWorker] 開始")

    async def stop(self) -> None:
        """バックグラウンドタスクを停止"""
        self._running = False
        logger.info("[ProjectStewardWorker] 停止")

    async def trigger(self, name: str) -> Optional[Dict[str, Any]]:
        """既存API互換の手動force実行。schedulerと同じstate transitionを使う。"""
        heartbeat = self.schedule
        if name != heartbeat.name:
            return None

        scopes = self._unique_scopes(await self._execution_scopes(heartbeat))
        if not scopes:
            result = {
                "heartbeat_name": heartbeat.name,
                "executed_at": self._now().isoformat(),
                "status": "no_project_scope",
                "response": None,
                "is_alert": False,
                "action_results": [],
            }
            self._last_results[heartbeat.name] = result
            return result

        results = []
        for scope in scopes:
            result = await self._run_stateful(heartbeat, scope, force=True)
            if result is not None:
                results.append(result)

        return self._aggregate_scope_results(heartbeat, results)

    async def list_history(
        self,
        *,
        heartbeat_name: str | None = None,
        mode: str | None = None,
        project_id: uuid.UUID | str | None = None,
        statuses: List[str] | None = None,
        cursor: str | None = None,
        limit: int = 25,
    ) -> Any:
        """Read the bounded operational history through the runner adapter.

        This is intentionally a read-only convenience boundary for the API;
        the scheduler's mutable state and execution paths do not depend on it.
        A missing history table is surfaced to the caller so the API can return
        a safe 503 while normal Heartbeat scheduling continues.
        """

        repository = self._resolve_history_repository()
        if repository is None:
            raise RuntimeError("Heartbeat history is unavailable")
        method = getattr(repository, "list_runs", None) or getattr(
            repository, "list", None
        )
        if not callable(method):
            raise RuntimeError("Heartbeat history reader is unavailable")
        kwargs: dict[str, Any] = {
            "heartbeat_name": heartbeat_name,
            "mode": mode,
            "project_id": project_id,
            "statuses": statuses,
            "cursor": cursor,
            "limit": limit,
        }
        result = method(**kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def scheduled_tick(self) -> None:
        """Run only after startup recovery completed successfully."""
        if self._running:
            await self._tick()

    async def _tick(self) -> None:
        """1回のチェックサイクル。downtime分をinterval単位でreplayしない。"""
        heartbeat = self.schedule
        if not heartbeat.enabled or not self._is_in_active_hours(heartbeat):
            return
        for scope in self._unique_scopes(await self._execution_scopes(heartbeat)):
            await self._run_stateful(heartbeat, scope, force=False)

    async def _execution_scopes(
        self,
        heartbeat: StewardSchedule,
    ) -> List[Dict[str, Any]]:
        session = await self._get_session()
        try:
            rows = (
                (
                    await session.execute(
                        select(Project.id)
                        .where(
                            Project.deleted_at.is_(None),
                            Project.is_completed.is_(False),
                        )
                        .order_by(Project.id)
                    )
                )
                .scalars()
                .all()
            )
        finally:
            await self._close_session(session)

        return [
            {
                "scope_type": "project",
                "scope_id": str(project_id),
                "project_id": project_id,
            }
            for project_id in rows
        ]

    @staticmethod
    def _stable_jitter_seconds(*parts: Any, maximum: int) -> int:
        """Return deterministic jitter in the inclusive range ``[0, maximum]``."""
        if maximum < 0:
            raise ValueError("maximum must be non-negative")
        payload = "\0".join(str(part or "") for part in parts)
        digest = hashlib.sha256(payload.encode("utf-8")).digest()
        return int.from_bytes(digest, "big") % (maximum + 1)

    @classmethod
    def _initial_due_at(
        cls,
        heartbeat: StewardSchedule,
        scope: Mapping[str, Any],
        now: datetime,
    ) -> datetime:
        """Spread new project steward scopes across their scheduling interval."""
        spread_seconds = max(60, int(heartbeat.interval_minutes) * 60)
        offset = 1 + cls._stable_jitter_seconds(
            heartbeat.name,
            scope["scope_type"],
            scope["scope_id"],
            "initial",
            maximum=spread_seconds - 1,
        )
        return now + timedelta(seconds=offset)

    @classmethod
    def _project_steward_startup_due_at(
        cls,
        heartbeat: StewardSchedule,
        scope: Mapping[str, Any],
        now: datetime,
    ) -> datetime:
        """Spread startup catch-up for a Project Steward across its interval.

        A scope that was already due when the process stopped must not all run
        in the first scheduler tick after startup.  Use the same deterministic
        hashing strategy as initial state creation, but with a distinct salt so
        a scope's startup slot is stable without coupling it to its initial
        slot.  The one-second floor guarantees the returned timestamp is
        strictly in the future even when the scheduler clock has only
        second-level precision.
        """
        spread_seconds = max(60, int(heartbeat.interval_minutes) * 60)
        offset = 1 + cls._stable_jitter_seconds(
            heartbeat.name,
            scope["scope_type"],
            scope["scope_id"],
            "startup_catchup",
            maximum=spread_seconds - 1,
        )
        return now + timedelta(seconds=offset)

    @classmethod
    def _failure_retry_due_at(
        cls,
        *,
        heartbeat_name: str,
        scope_type: str,
        scope_id: str,
        now: datetime,
    ) -> datetime:
        """Schedule a failed scope for a deterministic 10–12 minute retry."""
        jitter = cls._stable_jitter_seconds(
            heartbeat_name,
            scope_type,
            scope_id,
            "retry",
            maximum=HEARTBEAT_RETRY_JITTER_SECONDS,
        )
        return now + HEARTBEAT_RETRY_DELAY + timedelta(seconds=jitter)

    @classmethod
    def _unique_scopes(
        cls,
        scopes: List[Mapping[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Normalize scopes and remove duplicate identities while preserving order."""
        unique: List[Dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for scope in scopes:
            normalized = cls._normalize_scope(scope)
            identity = (normalized["scope_type"], normalized["scope_id"])
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(normalized)
        return unique

    @staticmethod
    def _normalize_scope(scope: Mapping[str, Any]) -> Dict[str, Any]:
        scope_type = str(scope.get("scope_type") or "").strip().casefold()

        if scope_type == "global":
            return {
                "scope_type": "global",
                "scope_id": "global",
                "project_id": None,
            }

        if scope_type != "project":
            raise ValueError("unsupported Heartbeat scope_type")

        project_id = uuid.UUID(str(scope.get("project_id")))
        scope_id = str(project_id)
        supplied_scope_id = str(scope.get("scope_id") or "").strip()
        if supplied_scope_id and supplied_scope_id != scope_id:
            raise ValueError("Heartbeat project scope_id/project_id mismatch")

        return {
            "scope_type": "project",
            "scope_id": scope_id,
            "project_id": project_id,
        }

    async def _ensure_state(
        self,
        heartbeat: StewardSchedule,
        scope: Mapping[str, Any],
    ) -> None:
        normalized = self._normalize_scope(scope)

        for attempt in range(2):
            session = await self._get_session()
            try:
                existing = await session.scalar(
                    select(HeartbeatRunState.id).where(
                        HeartbeatRunState.heartbeat_name == heartbeat.name,
                        HeartbeatRunState.scope_type
                        == normalized["scope_type"],
                        HeartbeatRunState.scope_id == normalized["scope_id"],
                    )
                )
                if existing is not None:
                    return

                now = self._now()
                next_due_at = self._initial_due_at(heartbeat, normalized, now) if normalized["scope_type"] == "project" else None
                session.add(
                    HeartbeatRunState(
                        heartbeat_name=heartbeat.name,
                        scope_type=normalized["scope_type"],
                        scope_id=normalized["scope_id"],
                        project_id=normalized["project_id"],
                        last_started_at=None,
                        last_completed_at=None,
                        last_success_at=None,
                        next_due_at=next_due_at,
                        status="idle",
                        error_message=None,
                        created_at=now,
                        updated_at=now,
                    )
                )

                try:
                    await session.commit()
                    return
                except IntegrityError:
                    await self._rollback_quietly(session)
                    if attempt == 0:
                        continue
                    raise
            finally:
                await self._close_session(session)

    async def _recover_stale_running(self) -> int:
        now = self._now()
        cutoff = now - HEARTBEAT_STALE_AFTER
        recovered = 0

        session = await self._get_session()
        try:
            rows = (
                (
                    await session.execute(
                        select(HeartbeatRunState)
                        .where(HeartbeatRunState.status == "running")
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )

            for state in rows:
                started_at = state.last_started_at
                if started_at is not None and started_at > cutoff:
                    continue

                state.status = "failed"
                state.error_message = ERROR_STALE_RUNNING
                state.last_completed_at = now
                state.next_due_at = self._failure_retry_due_at(
                    heartbeat_name=state.heartbeat_name,
                    scope_type=state.scope_type,
                    scope_id=state.scope_id,
                    now=now,
                )
                state.updated_at = now
                recovered += 1

            if recovered:
                await session.commit()
            else:
                await session.rollback()
        except Exception:
            await self._rollback_quietly(session)
            raise
        finally:
            await self._close_session(session)

        return recovered

    async def _reschedule_project_steward_startup_catchup(self) -> int:
        """Move overdue Project Steward scopes into future startup slots.

        Durable states can remain overdue while the service is down.  Running
        every such scope on the first scheduler tick causes a startup burst
        (and, when the provider is unavailable, an error storm).  Only known
        Project Steward definitions are touched; generic heartbeat semantics
        and legacy ``NULL`` due timestamps are left to the normal claim path.
        """
        if not self.schedule.enabled:
            return 0
        project_stewards = {self.schedule.name: self.schedule}

        now = self._now()
        session = await self._get_session()
        rescheduled = 0
        try:
            states = (
                (
                    await session.execute(
                        select(HeartbeatRunState)
                        .where(
                            HeartbeatRunState.scope_type == "project",
                            or_(
                                HeartbeatRunState.status == "idle",
                                HeartbeatRunState.status == "failed",
                            ),
                            HeartbeatRunState.next_due_at.is_not(None),
                            HeartbeatRunState.next_due_at <= now,
                            HeartbeatRunState.heartbeat_name.in_(
                                project_stewards.keys()
                            ),
                        )
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )

            for state in states:
                heartbeat = project_stewards.get(state.heartbeat_name)
                if heartbeat is None:
                    continue

                scope = {
                    "scope_type": state.scope_type,
                    "scope_id": state.scope_id,
                    "project_id": state.project_id,
                }
                state.next_due_at = self._project_steward_startup_due_at(
                    heartbeat,
                    scope,
                    now,
                )
                state.updated_at = now
                rescheduled += 1

            if rescheduled:
                await session.commit()
            else:
                await session.rollback()
        except Exception:
            await self._rollback_quietly(session)
            raise
        finally:
            await self._close_session(session)

        return rescheduled

    async def _claim(
        self,
        heartbeat: StewardSchedule,
        scope: Mapping[str, Any],
        *,
        force: bool,
    ) -> Optional[Dict[str, Any]]:
        normalized = self._normalize_scope(scope)
        await self._ensure_state(heartbeat, normalized)

        now = self._now()
        stale_cutoff = now - HEARTBEAT_STALE_AFTER

        session = await self._get_session()
        try:
            state = await session.scalar(
                select(HeartbeatRunState)
                .where(
                    HeartbeatRunState.heartbeat_name == heartbeat.name,
                    HeartbeatRunState.scope_type == normalized["scope_type"],
                    HeartbeatRunState.scope_id == normalized["scope_id"],
                )
                .with_for_update()
            )
            if state is None:
                await session.rollback()
                return None

            recovered_stale = False
            if state.status == "running":
                started_at = state.last_started_at
                if started_at is not None and started_at > stale_cutoff:
                    await session.rollback()
                    return None

                recovered_stale = True
                state.status = "failed"
                state.error_message = ERROR_STALE_RUNNING
                state.last_completed_at = now
                state.next_due_at = self._failure_retry_due_at(
                    heartbeat_name=state.heartbeat_name,
                    scope_type=state.scope_type,
                    scope_id=state.scope_id,
                    now=now,
                )
                state.updated_at = now

            if state.status not in {"idle", "failed"}:
                await session.rollback()
                return None

            if (
                not force
                and normalized["scope_type"] == "project"
                and state.next_due_at is None
                and state.last_started_at is None
                and state.last_completed_at is None
            ):
                state.next_due_at = self._initial_due_at(heartbeat, normalized, now)
                state.updated_at = now
                await session.commit()
                return None

            if (
                not force
                and state.next_due_at is not None
                and state.next_due_at > now
            ):
                if recovered_stale:
                    # The stale ``running`` mark above must survive even
                    # though the scope is not due yet: its retry time was just
                    # set, and rolling the recovery back would leave the scope
                    # ``running`` forever (nothing else reclaims it).
                    await session.commit()
                    try:
                        await self._reconcile_stale_history()
                    except Exception:
                        logger.debug("stale history reconciliation failed", exc_info=True)
                else:
                    await session.rollback()
                return None

            previous_cursor = copy.deepcopy(state.cursor_json)
            previous_selection_state = copy.deepcopy(state.selection_state_json)
            previous_success_at = state.last_success_at

            state.status = "running"
            state.error_message = None
            state.last_started_at = now
            state.updated_at = now

            claim = {
                "state_id": state.id,
                "heartbeat_name": heartbeat.name,
                "mode": heartbeat.mode,
                "scope_type": normalized["scope_type"],
                "scope_id": normalized["scope_id"],
                "project_id": normalized["project_id"],
                "started_at": now,
                "last_success_at": previous_success_at,
                "cursor_json": previous_cursor,
                "selection_state": previous_selection_state,
                "force": force,
            }

            await session.commit()
            return claim
        except Exception:
            await self._rollback_quietly(session)
            raise
        finally:
            await self._close_session(session)

    async def _complete_success(
        self,
        heartbeat: StewardSchedule,
        claim: Mapping[str, Any],
        *,
        next_cursor: Any = _CURSOR_UNSET,
        next_selection_state: Any = _SELECTION_UNSET,
    ) -> None:
        completed_at = self._now()
        next_due_at = completed_at + timedelta(
            minutes=int(heartbeat.interval_minutes)
        )

        session = await self._get_session()
        try:
            state = await session.scalar(
                select(HeartbeatRunState)
                .where(HeartbeatRunState.id == claim["state_id"])
                .with_for_update()
            )
            if (
                state is None
                or state.status != "running"
                or state.last_started_at != claim["started_at"]
            ):
                await session.rollback()
                raise RuntimeError("heartbeat_claim_lost")

            state.status = "idle"
            state.error_message = None
            state.last_completed_at = completed_at
            state.last_success_at = completed_at
            state.next_due_at = next_due_at
            state.updated_at = completed_at

            if next_cursor is not _CURSOR_UNSET:
                state.cursor_json = next_cursor
            # Same UPDATE as the cursor: the selection state moves only when the
            # run succeeded and the cursor moves with it.
            if next_selection_state is not _SELECTION_UNSET:
                state.selection_state_json = next_selection_state

            receipt = self._cursor_receipt(claim, state.cursor_json, state.selection_state_json)
            await session.commit()
            self._log_cursor_receipt(claim, "success", receipt)
        except Exception:
            await self._rollback_quietly(session)
            raise
        finally:
            await self._close_session(session)

    async def _complete_failure(
        self,
        claim: Mapping[str, Any],
        *,
        error_code: str,
        retry_at: datetime | None = None,
        rate_limited: bool = False,
    ) -> None:
        completed_at = self._now()

        failures = 1
        if claim.get("mode") == "project_steward" and retry_at is None and not rate_limited:
            # History is optional and written separately; keep the scheduler usable
            # on installations that have not yet installed the history table.
            history_session = await self._get_session()
            try:
                from ..memory.models import HeartbeatRunHistory
                rows = (await history_session.execute(
                    select(HeartbeatRunHistory.status)
                    .where(HeartbeatRunHistory.heartbeat_name == claim["heartbeat_name"],
                           HeartbeatRunHistory.scope_type == claim["scope_type"],
                           HeartbeatRunHistory.scope_id == claim["scope_id"],
                           HeartbeatRunHistory.started_at <= claim["started_at"],
                           HeartbeatRunHistory.status != "running")
                    .order_by(HeartbeatRunHistory.started_at.desc(), HeartbeatRunHistory.id.desc())
                    .limit(8)
                )).scalars().all()
                for status in rows:
                    if status not in {"failed", "stale"}:
                        break
                    failures += 1
            except Exception:
                await self._rollback_quietly(history_session)
                logger.debug("heartbeat retry history unavailable", exc_info=True)
            finally:
                await self._close_session(history_session)

        session = await self._get_session()
        try:
            if retry_at is not None:
                await session.execute(
                    update(HeartbeatRunState)
                    .where(HeartbeatRunState.id == claim["state_id"],
                           HeartbeatRunState.last_started_at == claim["started_at"],
                           or_(HeartbeatRunState.status == "running",
                               (HeartbeatRunState.status == "failed") &
                               (HeartbeatRunState.error_message == error_code)))
                    .values(status="failed", error_message=error_code,
                            last_completed_at=completed_at, updated_at=completed_at,
                            next_due_at=case(
                                ((HeartbeatRunState.status == "failed") &
                                 (HeartbeatRunState.next_due_at > retry_at), HeartbeatRunState.next_due_at),
                                else_=retry_at))
                )
                await session.commit()
                return
            state = await session.scalar(
                select(HeartbeatRunState)
                .where(HeartbeatRunState.id == claim["state_id"])
                .with_for_update()
            )
            if (
                state is None
                or state.status != "running"
                or state.last_started_at != claim["started_at"]
            ):
                await session.rollback()
                return

            state.status = "failed"
            state.error_message = error_code
            state.last_completed_at = completed_at
            state.next_due_at = self._failure_retry_due_at(
                heartbeat_name=str(claim["heartbeat_name"]),
                scope_type=str(claim["scope_type"]),
                scope_id=str(claim["scope_id"]),
                now=completed_at,
            )
            if claim.get("mode") == "project_steward" and not rate_limited:
                state.next_due_at = completed_at + timedelta(minutes=min(1440, 12 * 2 ** (failures - 1)))
            if retry_at is not None:
                state.next_due_at = retry_at
            state.updated_at = completed_at

            # failure/timeoutではlast_success_atとcursor_jsonを変更しない。
            receipt = self._cursor_receipt(claim, state.cursor_json, state.selection_state_json)
            await session.commit()
            self._log_cursor_receipt(claim, error_code, receipt)
        except Exception:
            await self._rollback_quietly(session)
            raise
        finally:
            await self._close_session(session)

    @staticmethod
    def _cursor_receipt(claim: Mapping[str, Any], cursor_after: Any, selection_after: Any) -> dict[str, str]:
        """Digests (12 hex digits) of the cursor and the selection state at claim time and as the row now holds them."""

        return {
            "cursor_before": _value_digest(claim.get("cursor_json")),
            "cursor_after": _value_digest(cursor_after),
            "selection_before": _value_digest(claim.get("selection_state")),
            "selection_after": _value_digest(selection_after),
        }

    @staticmethod
    def _log_cursor_receipt(claim: Mapping[str, Any], outcome: str, receipt: Mapping[str, str]) -> None:
        """A run's receipt that the cursor (and the selection state) did / did not move.  Digests only."""

        try:
            logger.info(
                "[ProjectStewardWorker] cursor receipt: heartbeat=%s scope=%s outcome=%s "
                "cursor_before=%s cursor_after=%s cursor_unchanged=%s "
                "selection_before=%s selection_after=%s selection_unchanged=%s",
                claim.get("heartbeat_name"),
                claim.get("scope_id"),
                outcome,
                receipt["cursor_before"],
                receipt["cursor_after"],
                receipt["cursor_before"] == receipt["cursor_after"],
                receipt["selection_before"],
                receipt["selection_after"],
                receipt["selection_before"] == receipt["selection_after"],
            )
        except Exception:  # pragma: no cover - a receipt must never fail a run
            logger.debug("cursor receipt could not be logged", exc_info=True)

    def _open_provider_circuit(self, name: str, kind: str, exc: BaseException) -> None:
        previous = self._provider_circuits.get(name, {})
        count = min(int(previous.get("count", 0)) + 1, 3)
        until = self._now() + timedelta(minutes=min(30 * (2 ** (count - 1)), 120))
        if kind == ERROR_RATE_LIMIT_DAILY:
            # Open until the moment the provider's response says the daily limit lifts; unreadable or implausible -> the length above (as for a 402).
            until = self._daily_limit_resume_at(exc) or until
        status, _, source, _ = _quota_diagnostic(exc)
        self._provider_circuits[name] = {
            "count": count, "until": until, "kind": kind,
            "http_status": status, "limit_source": source,
        }
        logger.warning(
            "[ProjectStewardWorker] provider circuit opened: heartbeat=%s kind=%s http_status=%s limit_source=%s resume_at=%s",
            name, kind, status, source, until.isoformat(),
        )

    def _daily_limit_resume_at(self, exc: BaseException) -> datetime | None:
        """The moment a daily-limit 429 says it lifts (plus a small margin) in the scheduler's clock, or ``None`` when it does not say or it is implausible."""

        limit = daily_rate_limit(exc)
        if limit is None:
            return None
        now = self._now()
        candidates: list[datetime] = []
        if limit.reset_at_epoch is not None:
            try:
                candidates.append(datetime.fromtimestamp(limit.reset_at_epoch, timezone.utc).replace(tzinfo=None))
            except (OverflowError, OSError, ValueError):
                pass
        if limit.retry_after_seconds is not None:
            candidates.append(now + timedelta(seconds=limit.retry_after_seconds))
        for moment in candidates:
            if now < moment <= now + DAILY_LIMIT_MAX_WAIT:
                return moment + DAILY_LIMIT_RESET_MARGIN
        return None

    def _durable_state_available(self) -> bool:
        """Whether the scheduler's durable state can be read now: an injected session factory, or the application's own database once it is up.

        The runner production uses is the module singleton ``ProjectStewardWorker()`` (no session factory): its sessions come from the default database
        manager, which the runner's own ``start()`` has initialized by the time a scope is run.  Where no database exists (a unit test that stubs the
        claim) there is nothing to restore and nothing is touched.
        """

        if self._session_factory is not None:
            return True
        try:
            # The module's own global, read WITHOUT creating it: ``get_database_manager`` would create a default manager whose arguments only count on the first call.
            from ..memory import database as database_module

            manager = getattr(database_module, "_db_manager", None)
            return manager is not None and bool(manager.is_initialized())
        except Exception:
            return False

    async def _restore_provider_circuit_when_durable(self, name: str) -> None:
        """Restore the circuit from the durable state before a scope is claimed.  The restore only ever ADDS a suppression: a failure to read leaves the
        in-memory circuit as it was (the claim that follows reads the same database and fails the same way when it is down)."""

        if not self._durable_state_available():
            return
        try:
            await self._restore_provider_circuit(name)
        except Exception as exc:
            if name not in self._circuit_restore_failures_logged:
                self._circuit_restore_failures_logged.add(name)
                logger.warning("[ProjectStewardWorker] provider circuit restore failed: heartbeat=%s exception_type=%s", name, type(exc).__name__)
        else:
            self._circuit_restore_failures_logged.discard(name)

    async def _restore_provider_circuit(self, name: str) -> None:
        session = await self._get_session()
        try:
            kinds = {GenerationErrorKind.INSUFFICIENT_QUOTA, GenerationErrorKind.AUTHENTICATION,
                     GenerationErrorKind.PRICE_LIMIT, GenerationErrorKind.MODEL_NOT_FOUND, ERROR_RATE_LIMIT_DAILY}
            state = await session.scalar(
                select(HeartbeatRunState)
                .where(HeartbeatRunState.heartbeat_name == name,
                       HeartbeatRunState.status == "failed",
                       HeartbeatRunState.error_message.in_(kinds),
                       HeartbeatRunState.next_due_at > self._now())
                .order_by(HeartbeatRunState.next_due_at.desc())
                .limit(1)
            )
            if state is None:
                state = await session.scalar(
                    select(HeartbeatRunState)
                    .where(HeartbeatRunState.heartbeat_name == name,
                           HeartbeatRunState.last_completed_at.is_not(None))
                    .order_by(HeartbeatRunState.last_completed_at.desc(), HeartbeatRunState.updated_at.desc())
                    .limit(1)
                )
            if state is not None and state.status == "failed" and state.error_message in kinds and state.next_due_at:
                minutes = (state.next_due_at - state.last_completed_at).total_seconds() / 60
                count = 3 if minutes >= 90 else 2 if minutes >= 45 else 1
                existing = self._provider_circuits.get(name)
                if existing is None or state.next_due_at > existing["until"]:
                    self._provider_circuits[name] = {"count": count, "until": state.next_due_at,
                        "kind": state.error_message, "http_status": "unknown", "limit_source": "unknown"}
            self._provider_circuits_loaded.add(name)
        finally:
            await self._close_session(session)

    def _close_provider_circuit(self, name: str) -> None:
        circuit = self._provider_circuits.pop(name, None)
        if circuit is not None:
            logger.info(
                "[ProjectStewardWorker] provider circuit closed: heartbeat=%s kind=%s http_status=%s limit_source=%s resume_at=%s",
                name, circuit["kind"], circuit["http_status"], circuit["limit_source"],
                circuit["until"].isoformat(),
            )

    @staticmethod
    def _blocking_error_code(kind: str) -> str:
        """The code stored for a blocking failure: the kind itself, except that a rate limit which blocks is a DAILY one."""

        return ERROR_RATE_LIMIT_DAILY if kind == GenerationErrorKind.RATE_LIMIT else kind

    @staticmethod
    def _provider_blocking(kind: str, exc: BaseException) -> bool:
        if kind in (GenerationErrorKind.INSUFFICIENT_QUOTA, GenerationErrorKind.AUTHENTICATION, GenerationErrorKind.PRICE_LIMIT):
            return True
        if kind == GenerationErrorKind.RATE_LIMIT:
            # A transient 429 (per minute, or one that does not say) is left to the ordinary retry; only a response that explicitly names a daily limit blocks.
            return daily_rate_limit(exc) is not None
        if kind != GenerationErrorKind.MODEL_NOT_FOUND:
            return False
        # A generic 404 may refer to an unrelated resource. Require model or
        # provider routing evidence before suppressing every scope.
        body = getattr(exc, "body", None)
        evidence = (str(body) + " " + str(exc)).lower()
        return any(marker in evidence for marker in (
            "model_not_found", "unknown_model", "model not found",
            "no allowed providers", "no endpoints found", "no provider",
            "model does not exist", "model is not found",
        ))

    async def _run_stateful(
        self,
        heartbeat: StewardSchedule,
        scope: Mapping[str, Any],
        *,
        force: bool,
    ) -> Optional[Dict[str, Any]]:
        """Run one scope, serializing Project Steward executions globally."""
        async with _project_steward_execution_lock:
            return await self._run_stateful_locked(heartbeat, scope, force=force)

    async def _run_stateful_locked(
        self,
        heartbeat: StewardSchedule,
        scope: Mapping[str, Any],
        *,
        force: bool,
    ) -> Optional[Dict[str, Any]]:
        if not force and not self._is_in_active_hours(heartbeat):
            return None

        await self._restore_provider_circuit_when_durable(heartbeat.name)
        circuit = self._provider_circuits.get(heartbeat.name)
        if not force and circuit is not None and self._now() < circuit["until"]:
            return None

        claim = await self._claim(heartbeat, scope, force=force)
        if claim is None:
            return None

        executed_at = self._now()
        # Insert a running history row only after the scheduler claim has
        # committed.  A history outage must never turn a valid claim into a
        # retry or cursor mutation; terminalization is attempted below after
        # the authoritative state transition.
        history_id = await self._history_start(heartbeat, claim)
        if history_id is not None:
            claim["history_id"] = history_id

        if self._execute_callback is None:
            self._close_provider_circuit(heartbeat.name)
            await self._complete_failure(
                claim,
                error_code=ERROR_EXECUTOR_UNAVAILABLE,
            )
            result = {
                "heartbeat_name": heartbeat.name,
                "executed_at": executed_at.isoformat(),
                "status": "executor_unavailable",
                "response": None,
                "is_alert": False,
                "action_results": [],
                "scope_type": claim["scope_type"],
                "scope_id": claim["scope_id"],
                "project_id": (
                    str(claim["project_id"])
                    if claim["project_id"] is not None
                    else None
                ),
            }
            await self._history_complete(
                heartbeat,
                claim,
                result=result,
                status=result["status"],
                error_code=ERROR_EXECUTOR_UNAVAILABLE,
            )
            await self._history_prune(heartbeat.name)
            self._last_results[heartbeat.name] = result
            return result

        # Manual triggers wait for a response. Scheduled work limits each
        # model attempt separately and keeps the same phase diagnostics.
        timeout = self._heartbeat_timeout_seconds if force else None
        run_started_monotonic = time.monotonic()
        deadline_monotonic = run_started_monotonic + timeout if timeout is not None else None
        progress: Dict[str, Any] = {}
        execution_context = {
            "heartbeat_name": heartbeat.name,
            "mode": heartbeat.mode,
            "scope_type": claim["scope_type"],
            "scope_id": claim["scope_id"],
            "project_id": (
                str(claim["project_id"])
                if claim["project_id"] is not None
                else None
            ),
            "last_success_at": (
                claim["last_success_at"].isoformat()
                if claim["last_success_at"] is not None
                else None
            ),
            "cursor_json": copy.deepcopy(claim["cursor_json"]),
            "selection_state": copy.deepcopy(claim.get("selection_state")),
            "force": bool(force),
            "deadline_monotonic": deadline_monotonic,
            "progress": progress,
        }

        try:
            raw_result = await asyncio.wait_for(
                self._execute_callback(heartbeat, execution_context),
                timeout=timeout,
            )
        except asyncio.CancelledError:
            # shutdown時はrunningをそのまま残し、次回startupのstale recoveryへ委ねる。
            raise
        except asyncio.TimeoutError as exc:
            self._close_provider_circuit(heartbeat.name)
            failed_phase, phase_seconds, phases_summary = _progress_snapshot(progress)
            elapsed = time.monotonic() - run_started_monotonic
            logger.warning(
                "[ProjectStewardWorker] execution timeout: heartbeat=%s scope=%s "
                "limit=%.0fs elapsed=%.1fs phase=%s phase_elapsed=%s "
                "phase_counts=%s phases=%s",
                heartbeat.name,
                claim["scope_id"],
                self._heartbeat_timeout_seconds,
                elapsed,
                failed_phase or "-",
                f"{phase_seconds:.1f}s" if phase_seconds is not None else "-",
                _counts_text(progress.get("phase_facts")) or "-",
                phases_summary,
            )
            await self._complete_failure(
                claim,
                error_code=ERROR_EXECUTION_TIMEOUT,
            )
            result = {
                "heartbeat_name": heartbeat.name,
                "executed_at": executed_at.isoformat(),
                "status": "timeout",
                "response": None,
                "is_alert": False,
                "action_results": [],
                "scope_type": claim["scope_type"],
                "scope_id": claim["scope_id"],
                "project_id": execution_context["project_id"],
            }
            if failed_phase is not None:
                result["failed_phase"] = failed_phase
            result.update(_steward_failure_facts(progress, exc))
            await self._history_complete(
                heartbeat,
                claim,
                result=result,
                status=result["status"],
                error_code=ERROR_EXECUTION_TIMEOUT,
            )
            await self._history_prune(heartbeat.name)
            self._last_results[heartbeat.name] = result
            return result
        except Exception as exc:
            generation_failure = classify_generation_error(exc)
            blocking = self._provider_blocking(generation_failure.kind, exc)
            blocking_code = self._blocking_error_code(generation_failure.kind) if blocking else ERROR_EXECUTION_FAILED
            if blocking:
                self._open_provider_circuit(heartbeat.name, blocking_code, exc)
                diagnostic_status, diagnostic_code, limit_source, limit_reason = _quota_diagnostic(exc)
                logger.warning(
                    "[ProjectStewardWorker] execution unavailable: heartbeat=%s scope=%s reason=%s diagnostic_kind=%s provider=unknown http_status=%s provider_code=%s limit_source=%s limit_reason=%s",
                    heartbeat.name,
                    claim["scope_id"],
                    generation_failure.user_message,
                    blocking_code,
                    diagnostic_status,
                    diagnostic_code,
                    limit_source,
                    limit_reason,
                )
            elif generation_failure.kind == GenerationErrorKind.RATE_LIMIT:
                # Transient 429: ordinary failure and retry, no traceback, no long circuit.
                self._close_provider_circuit(heartbeat.name)
                diagnostic_status, diagnostic_code, limit_source, limit_reason = _quota_diagnostic(exc)
                logger.warning(
                    "[ProjectStewardWorker] execution rate limited: heartbeat=%s scope=%s reason=%s diagnostic_kind=%s provider=unknown http_status=%s provider_code=%s limit_source=%s limit_reason=%s",
                    heartbeat.name,
                    claim["scope_id"],
                    generation_failure.kind,
                    generation_failure.kind,
                    diagnostic_status,
                    diagnostic_code,
                    limit_source,
                    limit_reason,
                )
            else:
                self._close_provider_circuit(heartbeat.name)
                failed_phase, _phase_seconds, phases_summary = _progress_snapshot(progress)
                logger.exception(
                    "[ProjectStewardWorker] execution failed: heartbeat=%s scope=%s "
                    "elapsed=%.1fs phase=%s phase_counts=%s phases=%s",
                    heartbeat.name,
                    claim["scope_id"],
                    time.monotonic() - run_started_monotonic,
                    failed_phase or "-",
                    _counts_text(progress.get("phase_facts")) or "-",
                    phases_summary,
                )
            await self._complete_failure(
                claim,
                error_code=blocking_code,
                rate_limited=generation_failure.kind == GenerationErrorKind.RATE_LIMIT,
                **({"retry_at": self._provider_circuits[heartbeat.name]["until"]} if blocking else {}),
            )
            result = {
                "heartbeat_name": heartbeat.name,
                "executed_at": executed_at.isoformat(),
                "status": "error",
                "response": None,
                "is_alert": False,
                "action_results": [],
                "scope_type": claim["scope_type"],
                "scope_id": claim["scope_id"],
                "project_id": execution_context["project_id"],
            }
            _failed_phase = _progress_snapshot(progress)[0]
            if _failed_phase is not None:
                result["failed_phase"] = _failed_phase
            result.update(_steward_failure_facts(progress, exc))
            await self._history_complete(
                heartbeat,
                claim,
                result=result,
                status=result["status"],
                error_code=blocking_code,
            )
            await self._history_prune(heartbeat.name)
            self._last_results[heartbeat.name] = result
            return result

        self._close_provider_circuit(heartbeat.name)
        if not isinstance(raw_result, Mapping):
            await self._complete_failure(
                claim,
                error_code=ERROR_EXECUTION_FAILED,
            )
            result = {
                "heartbeat_name": heartbeat.name,
                "executed_at": executed_at.isoformat(),
                "status": "error",
                "response": None,
                "is_alert": False,
                "action_results": [],
                "scope_type": claim["scope_type"],
                "scope_id": claim["scope_id"],
                "project_id": execution_context["project_id"],
            }
            await self._history_complete(
                heartbeat,
                claim,
                result=result,
                status=result["status"],
                error_code=ERROR_EXECUTION_FAILED,
            )
            await self._history_prune(heartbeat.name)
            self._last_results[heartbeat.name] = result
            return result

        result = dict(raw_result)
        history_owner_id = result.pop("owner_user_id", None)
        next_cursor = result.pop("cursor_json", _CURSOR_UNSET)
        next_selection_state = result.pop("selection_state_json", _SELECTION_UNSET)

        result.setdefault("heartbeat_name", heartbeat.name)
        result.setdefault("executed_at", executed_at.isoformat())
        result.setdefault("status", "ok")
        result.setdefault("response", HEARTBEAT_OK)
        result.setdefault("is_alert", result.get("status") == "alert")
        result["scope_type"] = claim["scope_type"]
        result["scope_id"] = claim["scope_id"]
        result["project_id"] = execution_context["project_id"]

        if (
            result.get("is_alert")
            and heartbeat.notify_channel == "websocket"
            and result.get("response")
        ):
            await self._notify(
                heartbeat,
                str(result["response"]),
                executed_at,
            )

        # The Project Steward has no generic actions. Historical receipts retain this empty field.
        result["action_results"] = []

        await self._complete_success(
            heartbeat,
            claim,
            next_cursor=next_cursor,
            next_selection_state=next_selection_state,
        )

        if history_owner_id is not None:
            # Keep owner information for ACL-aware history repositories without
            # exposing it through the existing ``last_result`` API payload.
            history_result = dict(result)
            history_result["owner_user_id"] = history_owner_id
        else:
            history_result = result
        await self._history_complete(
            heartbeat,
            claim,
            result=history_result,
            status=str(result.get("status") or "ok"),
            next_cursor=next_cursor,
        )
        await self._history_prune(heartbeat.name)

        self._last_results[heartbeat.name] = result
        return result

    def _aggregate_scope_results(
        self,
        heartbeat: StewardSchedule,
        results: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        if len(results) == 1:
            return results[0]

        statuses = [str(item.get("status") or "") for item in results]
        any_failure = any(
            status
            in {
                "error",
                "timeout",
                "executor_unavailable",
            }
            for status in statuses
        )
        any_alert = any(bool(item.get("is_alert")) for item in results)

        aggregate = {
            "heartbeat_name": heartbeat.name,
            "executed_at": self._now().isoformat(),
            "status": (
                "partial_failure"
                if any_failure
                else "alert"
                if any_alert
                else "ok"
            ),
            "response": None,
            "is_alert": any_alert,
            "action_results": [],
            "scope_results": results,
        }
        self._last_results[heartbeat.name] = aggregate
        return aggregate

    def _is_in_active_hours(self, heartbeat: StewardSchedule) -> bool:
        """active_hours内かどうか判定"""
        if not heartbeat.active_hours:
            return True

        start_str = heartbeat.active_hours.get("start")
        end_str = heartbeat.active_hours.get("end")
        if not start_str or not end_str:
            return True

        tz_name = heartbeat.active_hours.get("timezone")
        try:
            import zoneinfo
            tz = zoneinfo.ZoneInfo(tz_name) if tz_name else None
        except Exception:
            tz = None

        now = datetime.now(tz)
        current_time = now.strftime("%H:%M")
        return start_str <= current_time < end_str

    async def _notify(self, heartbeat: StewardSchedule, message: str, timestamp: datetime) -> None:
        """管理者接続のみへ WebSocket アラートを通知する。"""
        notify_fn = self._admin_notify_fn
        if not notify_fn:
            logger.error(
                "[ProjectStewardWorker] admin notify callback is not configured; alert dropped"
            )
            return

        payload = {
            "type": "project_steward_alert",
            "data": {
                "heartbeat_name": heartbeat.name,
                "message": message,
                "timestamp": timestamp.isoformat(),
            },
        }

        try:
            await notify_fn(payload)
        except Exception as e:
            logger.error(f"[ProjectStewardWorker] 通知エラー: {e}")
