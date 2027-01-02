"""Lifespan-owned recovery for Grok Chat receipt rows.

SQLite receipt-store reads and writes run on a worker thread. Turns age into
longer polling intervals and end at the 14-day recovery window.
"""

from __future__ import annotations

import asyncio
import inspect
import hashlib
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from pathlib import Path
import time
import uuid
from typing import Any, Callable

from .muse_chat_service import (RECOVERY_WINDOW, pending_muse_chat_turns,
                                recover_muse_chat_history, resolve_muse_chat_settings)
from .recovery_diagnostic import RecoveryAttempt, RecoveryStage, current_attempt, grok_cycle_counts, mark_stage
from .grok_bot_chat_service import (
    GrokBotChatSettings,
    GrokBotReceiptStore,
    RECOVERY_WINDOW_EXPIRED,
    RECOVERY_WINDOW_SECONDS as GROK_RECEIPT_RECOVERY_WINDOW_SECONDS,
    is_chat_session_id,
    resolve_grok_bot_chat_settings,
)
from .grok_bot_chat_recovery import (
    RECOVERY_REQUEST_TIMEOUT_SECONDS as GROK_OBSERVATION_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

_SESSION_CLOSE_GRACE_SECONDS = 2.0
# Allow the existing observation deadline, one repository close grace, and a
# bounded window for cached fallback/delivery. Provider observation stays at 8s.
_RECOVERY_DELIVERY_BUDGET_SECONDS = 5.0
_RECOVERY_ATTEMPT_TIMEOUT_SECONDS = (
    GROK_OBSERVATION_TIMEOUT_SECONDS
    + _SESSION_CLOSE_GRACE_SECONDS
    + _RECOVERY_DELIVERY_BUDGET_SECONDS
)
_PENDING_SESSION_CLOSE_TASKS: set[asyncio.Task[Any]] = set()
_RECOVERY_LIMIT = 1000
_GROK_RECOVERY_WINDOW_SECONDS = GROK_RECEIPT_RECOVERY_WINDOW_SECONDS
# Bounded per-Chat scheduling state, independent of the scan page size.
_GROK_SCHEDULE_LIMIT = 10000
# Window-expired replies and waiting turns settled per cycle; a larger backlog
# continues next cycle.
_GROK_EXPIRY_BATCH = 100

_MUSE_PENDING_TICK_SECONDS = 5.0
_GROK_PENDING_TICK_SECONDS = 5.0
_NO_PENDING_TICK_SECONDS = 30.0
_GROK_RECOVERY_AGE_BUCKETS = (
    (120.0, 5.0),
    (1800.0, 15.0),
    (7200.0, 60.0),
    # A turn that stays unanswered for hours or days is checked less and less
    # often: every 5 min up to 6 h, 15 min up to a day, 30 min up to 3 days,
    # hourly up to a week, then every 3 h until the 14-day window ends it.
    (21600.0, 300.0),
    (86400.0, 900.0),
    (259200.0, 1800.0),
    (604800.0, 3600.0),
)
_MAX_RECOVERY_INTERVAL_SECONDS = 10800.0
_MUSE_RECOVERY_AGE_BUCKETS = (
    (120.0, 5.0), (1800.0, 15.0), (7200.0, 60.0),
    (21600.0, 300.0), (86400.0, 900.0), (259200.0, 1800.0), (604800.0, 3600.0),
)


def _muse_recovery_interval(row_age_seconds: float) -> float:
    age = max(0.0, float(row_age_seconds))
    return next((interval for upper, interval in _MUSE_RECOVERY_AGE_BUCKETS if age <= upper),
                _MAX_RECOVERY_INTERVAL_SECONDS)


def _grok_recovery_interval(row_age_seconds: float) -> float:
    """Return the per-Chat recovery interval for a row's age."""

    try:
        age = max(0.0, float(row_age_seconds))
    except (TypeError, ValueError, OverflowError):
        age = 0.0
    for upper_bound, interval in _GROK_RECOVERY_AGE_BUCKETS:
        if age <= upper_bound:
            return interval
    return _MAX_RECOVERY_INTERVAL_SECONDS


@dataclass
class _CycleScan:
    """Result of one cycle's SQLite scan, gathered off the event loop."""

    grok_pending: dict[tuple[str, str], tuple[float, int]] = field(default_factory=dict)
    grok_expired: list[dict[str, Any]] = field(default_factory=list)
    grok_store: Any = None
    grok_scan_wrapped: bool = False
    grok_single_page: bool = True
    expired_turns: int = 0
    not_applicable: int = 0


async def _close_recovery_session(close: Callable[[], Any]) -> None:
    """Bound the caller's wait while preserving an in-progress session close."""
    attempt = current_attempt.get()
    previous = attempt.stage if attempt is not None else None
    mark_stage(RecoveryStage.CLOSE)
    try:
        await _close_recovery_session_impl(close)
    except Exception:
        if attempt is not None:
            attempt.exception_stage = attempt.stage
        raise
    finally:
        if attempt is not None and previous is not None:
            attempt.stage = previous


async def _close_recovery_session_impl(close: Callable[[], Any]) -> None:
    close_task = asyncio.create_task(close())
    _PENDING_SESSION_CLOSE_TASKS.add(close_task)

    def observe_close(task: asyncio.Task[Any]) -> None:
        _PENDING_SESSION_CLOSE_TASKS.discard(task)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.warning(
                    "Native Chat recovery session close failed: exception_type=%s",
                    type(error).__name__,
                )

    close_task.add_done_callback(observe_close)
    try:
        await asyncio.wait_for(
            asyncio.shield(close_task), timeout=_SESSION_CLOSE_GRACE_SECONDS
        )
    except asyncio.CancelledError:
        try:
            await asyncio.wait_for(
                asyncio.shield(close_task), timeout=_SESSION_CLOSE_GRACE_SECONDS
            )
        except asyncio.TimeoutError:
            logger.warning("Native Chat recovery session close still pending")
        except Exception:
            # The done callback logs the close failure; cancellation still wins.
            pass
        raise
    except asyncio.TimeoutError:
        attempt = current_attempt.get()
        if attempt is not None and not close_task.done():
            attempt.close_timeout_seconds = _SESSION_CLOSE_GRACE_SECONDS
        logger.warning("Native Chat recovery session close still pending")
        raise


@asynccontextmanager
async def _recovery_repository(repository: Any):
    """Retain the original repository while protecting its owned sessions."""
    from ..memory.conversation_repository import _session_close_handler

    token = _session_close_handler.set(_close_recovery_session)
    try:
        yield repository
    finally:
        _session_close_handler.reset(token)


class NativeChatRecoveryWorker:
    """Resume Grok Bot turns and persist replies into owned Chats."""

    def __init__(
        self,
        config: Any,
        *,
        repository_factory: Callable[[], Any] | None = None,
        muse_settings_resolver: Callable | None = None,
        muse_pending_loader: Callable | None = None,
        muse_recovery_callback: Callable | None = None,
        grok_settings_resolver: Callable[[Any], tuple[Any, Any]] | None = None,
        grok_store_factory: Callable[[Path], Any] | None = None,
        grok_recovery_callback: Callable[..., Any] | None = None,
        wall_clock: Callable[[], float] = time.time,
        recovery_timeout_seconds: float = _RECOVERY_ATTEMPT_TIMEOUT_SECONDS,
    ) -> None:
        self.config = config
        self._repository_factory = repository_factory
        self._muse_settings_resolver = muse_settings_resolver or resolve_muse_chat_settings
        self._muse_pending_loader = muse_pending_loader or pending_muse_chat_turns
        self._muse_recovery_callback = muse_recovery_callback or recover_muse_chat_history
        self._muse_last_attempt_at: dict[tuple[str, str], float] = {}
        self._muse_settled: dict[str, float] = {}
        self._grok_settings_resolver = (
            grok_settings_resolver or resolve_grok_bot_chat_settings
        )
        self._grok_store_factory = grok_store_factory or GrokBotReceiptStore
        self._grok_recovery_callback = grok_recovery_callback
        self._wall_clock = wall_clock
        try:
            timeout = float(recovery_timeout_seconds)
        except (TypeError, ValueError, OverflowError):
            timeout = _RECOVERY_ATTEMPT_TIMEOUT_SECONDS
        self._recovery_timeout_seconds = max(0.1, timeout)
        self._stop_event: asyncio.Event | None = None
        self._grok_last_attempt_at: dict[tuple[str, str], float] = {}
        self._grok_seen_operations: dict[tuple[str, str], int] = {}
        # Interval chosen for each Chat at its last attempt: a slot is free to
        # reuse only once that Chat is due again, however long its interval.
        self._grok_intervals: dict[tuple[str, str], float] = {}
        self._grok_scan_after = ""
        self._grok_capacity_pressure = False
        self._grok_blocked_in_sweep = False
        self._grok_dead_letters_logged = 0
        # Dead letters recorded for external (non-Chat) receipts before they
        # were classified as not applicable are closed once per process.
        self._external_letters_closed = False

    async def _repository(self) -> Any:
        if self._repository_factory is not None:
            value = self._repository_factory()
        else:
            from ..memory.conversation_repository import ConversationRepository

            value = ConversationRepository()
        if hasattr(value, "__await__"):
            return await value
        return value

    async def _recover_muse(self, repository: Any, owner_id: str, chat_id: str) -> None:
        async with _recovery_repository(repository) as repository:
            mark_stage(RecoveryStage.REPOSITORY_LOAD)
            session = await repository.get_session_by_id(chat_id)
            if (session is None or str(getattr(session, "user_id", "")) != owner_id
                    or getattr(session, "deleted_at", None) is not None):
                return
            result = self._muse_recovery_callback(
                self.config, session=session, requester_id=owner_id, repository=repository,
            )
            if inspect.isawaitable(result):
                mark_stage(RecoveryStage.OBSERVATION)
                await result

    async def _scan_muse(self, now: float) -> bool:
        self._muse_settled = {card: settled for card, settled in self._muse_settled.items()
                                   if now - settled <= RECOVERY_WINDOW.total_seconds()}
        try:
            settings, _ = self._muse_settings_resolver(self.config)
            if settings is None:
                return False
            turns = await self._muse_pending_loader(
                self.config, now=datetime.fromtimestamp(now, timezone.utc),
                exclude=self._muse_settled,
            )
        except Exception as error:
            logger.warning("Muse Chat recovery scan unavailable: exception_type=%s", type(error).__name__)
            return False
        groups: dict[tuple[str, str], list[Any]] = {}
        for turn in turns:
            groups.setdefault((turn.owner_id, turn.chat_id), []).append(turn)
        self._muse_last_attempt_at = {key: value for key, value in self._muse_last_attempt_at.items()
                                      if key in groups}
        try:
            repository = await self._repository() if groups else None
            for (owner_id, chat_id), group in sorted(groups.items()):
                key = (owner_id, chat_id)
                interval = min(_muse_recovery_interval(now - turn.created_at) for turn in group)
                last = self._muse_last_attempt_at.get(key)
                if last is not None and now - last < interval:
                    continue
                self._muse_last_attempt_at[key] = now
                succeeded = await self._run_attempt(
                    "muse", owner_id, chat_id, self._recover_muse(repository, owner_id, chat_id))
                if succeeded:
                    for turn in group:
                        if turn.terminal:
                            self._muse_settled[turn.card_id] = now
        except Exception as error:
            logger.warning("Muse Chat recovery scan unavailable: exception_type=%s", type(error).__name__)
            return True
        return any(turn.card_id not in self._muse_settled for turn in turns)

    async def _recover_grok(
        self,
        repository: Any,
        settings: GrokBotChatSettings,
        chat_id: str,
        owner_id: str,
        outcomes: dict[str, str] | None = None,
    ) -> None:
        async with _recovery_repository(repository) as repository:
            mark_stage(RecoveryStage.REPOSITORY_LOAD)
            session = await repository.get_session_by_id(chat_id)
            if session is None or str(getattr(session, "user_id", "")) != owner_id:
                return
            if getattr(session, "deleted_at", None) is not None:
                return
            if self._grok_recovery_callback is not None:
                result = self._grok_recovery_callback(
                    self.config,
                    session=session,
                    requester_id=owner_id,
                    repository=repository,
                )
            else:
                from .grok_bot_chat_recovery import recover_grok_bot_chat_history

                result = recover_grok_bot_chat_history(
                    self.config,
                    session=session,
                    requester_id=owner_id,
                    repository=repository,
                    outcomes=outcomes,
                )
            if inspect.isawaitable(result):
                mark_stage(RecoveryStage.OBSERVATION)
                await result

    def _grok_attemptable(self, grok_settings: Any, record: dict[str, Any]) -> bool:
        """Whether a receipt row may be recovered under the current owner binding."""

        owner_id = str(record.get("owner_id") or "")
        chat_id = str(record.get("chat_id") or "")
        binding = grok_settings.binding_for(owner_id) if owner_id else None
        if not owner_id or not chat_id or binding is None:
            return False
        if (
            int(record.get("generation") or 0) != binding.generation
            or str(record.get("target_identity") or "") != grok_settings.target_identity
        ):
            return False
        return is_chat_session_id(chat_id)

    async def _settle_expired_grok(
        self,
        repository: Any,
        grok_settings: Any,
        grok_store: Any,
        expired: list[dict[str, Any]],
        counts: dict[str, int],
    ) -> int:
        """Last placement attempt for replies whose 14-day window has passed.

        A reply that is still undelivered when its window ends is not silently
        dropped: it gets one more save attempt in its own owner's Chat, and when
        that does not save it the fragments are recorded as dead letters.  A
        receipt of an external, non-Chat id (a remote consumer or an ad-hoc
        development send) has no Chat to place it in: its fragments are closed
        as ``not_applicable`` and never count as open dead letters.  Each
        operation is then marked settled, so it is not scanned again.  Returns
        the number of Chats attempted.
        """

        by_chat: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for record in expired:
            key = (str(record.get("owner_id") or ""), str(record.get("chat_id") or ""))
            by_chat.setdefault(key, []).append(record)
        targets = 0
        for (owner_id, chat_id), records in sorted(by_chat.items()):
            outcomes: dict[str, str] = {}
            if self._grok_attemptable(grok_settings, records[0]):
                targets += 1
                token = grok_cycle_counts.set(counts)
                try:
                    await self._run_attempt(
                        "grok", owner_id, chat_id,
                        self._recover_grok(repository, grok_settings, chat_id, owner_id, outcomes),
                    )
                finally:
                    grok_cycle_counts.reset(token)
            external = not is_chat_session_id(chat_id)
            for record in records:
                operation_id = str(record["operation_id"])
                outcome = outcomes.get(operation_id)
                try:
                    if external:
                        closed = await asyncio.to_thread(
                            grok_store.settle_external_operation, operation_id
                        )
                        counts["not_applicable"] = counts.get("not_applicable", 0) + closed
                    elif outcome in {"saved", "dead_letter"}:
                        await asyncio.to_thread(grok_store.settle_expired_operation, operation_id)
                    else:
                        created = await asyncio.to_thread(
                            grok_store.settle_expired_operation,
                            operation_id, dead_letter_reason="recovery_window_expired",
                        )
                        counts["dead_letters"] += created
                        logger.info(
                            "Grok Bot reply kept as dead letter: reason=recovery_window_expired newly_recorded=%d",
                            created,
                        )
                except Exception as error:
                    logger.warning(
                        "Grok Bot expired reply settlement unavailable: exception_type=%s",
                        type(error).__name__,
                    )
        return targets

    async def _log_grok_cycle(self, grok_store: Any, targets: int, counts: dict[str, int]) -> None:
        """Log one Grok recovery cycle with its dead-letter counts.

        Dead letters are reply fragments that could not be placed in their own Chat.
        They stay in the receipt store after the recovery window, so the open total
        is reported even in a cycle where no Chat is due.  It is logged at INFO when
        it changes (and in every cycle that recovers a Chat or ends a turn), not on
        every idle tick.
        """

        dead_letters_open = 0
        count_open = getattr(grok_store, "count_undeliverable", None)
        if callable(count_open):
            try:
                dead_letters_open = int(await asyncio.to_thread(count_open))
            except Exception:
                dead_letters_open = -1
        expired_turns = counts.get("expired_turns", 0)
        not_applicable = counts.get("not_applicable", 0)
        log = (logger.info if targets or counts["dead_letters"] or expired_turns or not_applicable
               or dead_letters_open != self._grok_dead_letters_logged else logger.debug)
        self._grok_dead_letters_logged = dead_letters_open
        log("Grok recovery cycle: target_chats=%d fragments=%d saved=%d duplicates=%d dead_letters=%d dead_letters_open=%d expired_turns=%d not_applicable=%d",
            targets, counts["fragments"], counts["saved"], counts["duplicates"],
            counts["dead_letters"], dead_letters_open, expired_turns, not_applicable)

    def _scan_grok(self, now: float, grok_settings: Any, scan: _CycleScan) -> None:
        """Due Grok Chats, window-ended turns and expired replies (off the loop)."""

        if not Path(grok_settings.receipt_store_path).exists():
            return
        store = self._grok_store_factory(grok_settings.receipt_store_path)
        scan.grok_store = store
        cutoff = now - _GROK_RECOVERY_WINDOW_SECONDS
        bindings = getattr(grok_settings, "owners", {})
        previous_cursor = self._grok_scan_after
        grok_rows = store.list_recoverable_chats(
            since=cutoff, limit=_RECOVERY_LIMIT, after_chat_id=previous_cursor,
        )
        self._grok_scan_after = (
            str(grok_rows[-1]["chat_id"]) if len(grok_rows) == _RECOVERY_LIMIT else ""
        )
        scan.grok_scan_wrapped = bool(previous_cursor and not grok_rows)
        scan.grok_single_page = not previous_cursor and len(grok_rows) < _RECOVERY_LIMIT
        for chat in grok_rows:
            owner_id = str(chat.get("owner_id") or "")
            chat_id = str(chat.get("chat_id") or "")
            binding = grok_settings.binding_for(owner_id)
            if (
                not owner_id
                or not chat_id
                or owner_id not in bindings
                or binding is None
                or int(chat.get("generation") or 0) != binding.generation
                or str(chat.get("target_identity") or "") != grok_settings.target_identity
            ):
                continue
            # ConversationRepository addresses sessions by UUID. Old receipts
            # may instead contain external, non-session IDs.
            if not is_chat_session_id(chat_id):
                continue
            created_at = chat.get("newest_created_at")
            interval = _grok_recovery_interval(
                now - float(created_at) if created_at is not None else 0.0
            )
            scan.grok_pending[(owner_id, chat_id)] = (
                interval, int(chat.get("newest_operation_rowid") or 0)
            )
        if not self._external_letters_closed:
            close_external = getattr(store, "close_external_dead_letters", None)
            if callable(close_external):
                try:
                    closed = close_external()
                except Exception as error:
                    logger.warning(
                        "Grok Bot external dead letter classification unavailable: exception_type=%s",
                        type(error).__name__,
                    )
                else:
                    self._external_letters_closed = True
                    scan.not_applicable += closed
                    if closed:
                        logger.info(
                            "Grok Bot dead letters of external (non-Chat) receipts closed: count=%d resolution=not_applicable",
                            closed,
                        )
        # Turns still waiting for any reply when the 14-day window ended are
        # terminated with a recorded reason; nothing reconciles them again.
        expire_waiting = getattr(store, "expire_waiting_operations", None)
        if callable(expire_waiting):
            try:
                ended = expire_waiting(cutoff=cutoff, limit=_GROK_EXPIRY_BATCH)
            except Exception as error:
                logger.warning(
                    "Grok Bot waiting turn expiry unavailable: exception_type=%s",
                    type(error).__name__,
                )
            else:
                scan.expired_turns = len(ended)
                if ended:
                    logger.info(
                        "Grok Bot waiting turns ended at the recovery window: count=%d state=expired reason=%s",
                        len(ended), RECOVERY_WINDOW_EXPIRED,
                    )
        # Replies whose 14-day window has passed while still undelivered. They
        # are settled once (saved or dead-lettered), then never scanned.
        list_expired = getattr(store, "list_expired_undelivered", None)
        if callable(list_expired):
            try:
                scan.grok_expired = list_expired(cutoff=cutoff, limit=_GROK_EXPIRY_BATCH)
            except Exception as error:
                logger.warning(
                    "Grok Bot expired reply scan unavailable: exception_type=%s",
                    type(error).__name__,
                )

    def _scan_cycle(self, now: float, grok_settings: Any) -> _CycleScan:
        """All SQLite work of one cycle's scan; runs on a worker thread."""

        scan = _CycleScan()
        if grok_settings is not None:
            self._scan_grok(now, grok_settings, scan)
        return scan

    def _forget_grok_chat(self, key: tuple[str, str]) -> None:
        self._grok_last_attempt_at.pop(key, None)
        self._grok_seen_operations.pop(key, None)
        self._grok_intervals.pop(key, None)

    async def run_once(self) -> bool:
        """Recover due Grok rows and report whether pending rows remain."""

        now = float(self._wall_clock())
        muse_pending = await self._scan_muse(now)
        try:
            grok_settings, _grok_problem = self._grok_settings_resolver(self.config)
        except Exception as error:
            logger.warning(
                "Grok Bot recovery settings unavailable: exception_type=%s",
                type(error).__name__,
            )
            grok_settings = None
        grok_enabled = grok_settings is not None
        if not grok_enabled:
            logger.debug("Grok recovery cycle: target_chats=0 fragments=0 saved=0 duplicates=0")
            return muse_pending

        try:
            now = float(self._wall_clock())
            # The receipt store is a SQLite
            # files: read them on a worker thread so a busy or locked database
            # can never stall the server event loop.
            scan = await asyncio.to_thread(
                self._scan_cycle,
                now,
                grok_settings if grok_enabled else None,
            )
            grok_pending = scan.grok_pending
            grok_expired = scan.grok_expired
            grok_store = scan.grok_store

            if scan.grok_single_page:
                stale = (
                    set(self._grok_last_attempt_at) | set(self._grok_seen_operations)
                    | set(self._grok_intervals)
                ) - set(grok_pending)
                for key in stale:
                    self._forget_grok_chat(key)
            if not grok_pending and not grok_expired:
                await self._log_grok_cycle(grok_store, 0, {
                    "fragments": 0, "saved": 0, "duplicates": 0, "dead_letters": 0,
                    "expired_turns": scan.expired_turns, "not_applicable": scan.not_applicable,
                })
                if not self._grok_scan_after:
                    self._grok_capacity_pressure = self._grok_blocked_in_sweep
                    self._grok_blocked_in_sweep = False
                return bool(
                    muse_pending or self._grok_scan_after or scan.grok_scan_wrapped
                    or scan.expired_turns >= _GROK_EXPIRY_BATCH
                )
            repository = await self._repository()
        except Exception as error:
            logger.warning(
                "Native Chat recovery scan unavailable: exception_type=%s",
                type(error).__name__,
            )
            return True

        grok_counts = {
            "fragments": 0, "saved": 0, "duplicates": 0, "dead_letters": 0,
            "expired_turns": scan.expired_turns, "not_applicable": scan.not_applicable,
        }
        grok_targets = 0
        for (owner_id, chat_id), (interval, newest_rowid) in sorted(grok_pending.items()):
            key = (owner_id, chat_id)
            last_attempt = self._grok_last_attempt_at.get(key)
            new_operation = newest_rowid > self._grok_seen_operations.get(key, 0)
            if last_attempt is None and len(self._grok_last_attempt_at) >= _GROK_SCHEDULE_LIMIT:
                # Never evict an attempt that is not due again: that would poll
                # it early.  Each Chat is due after its own (age-based) interval.
                expired = [
                    (attempted_at, old_key)
                    for old_key, attempted_at in self._grok_last_attempt_at.items()
                    if now - attempted_at
                    >= self._grok_intervals.get(old_key, _MAX_RECOVERY_INTERVAL_SECONDS)
                ]
                if not expired:
                    self._grok_blocked_in_sweep = True
                    continue
                _, old_key = min(expired)
                self._forget_grok_chat(old_key)
            elif (last_attempt is not None and self._grok_capacity_pressure
                  and now - last_attempt >= interval
                  and not new_operation):
                # Leave a due slot available for a waiting Chat this sweep.
                continue
            self._grok_seen_operations[key] = newest_rowid
            if last_attempt is not None and not new_operation and now - last_attempt < interval:
                continue
            self._grok_last_attempt_at[key] = now
            self._grok_intervals[key] = interval
            grok_targets += 1
            token = grok_cycle_counts.set(grok_counts)
            try:
                await self._run_attempt("grok", owner_id, chat_id,
                                        self._recover_grok(repository, grok_settings, chat_id, owner_id))
            finally:
                grok_cycle_counts.reset(token)
        if grok_expired:
            grok_targets += await self._settle_expired_grok(
                repository, grok_settings, grok_store, grok_expired, grok_counts,
            )
        await self._log_grok_cycle(grok_store, grok_targets, grok_counts)
        if not self._grok_scan_after:
            self._grok_capacity_pressure = self._grok_blocked_in_sweep
            self._grok_blocked_in_sweep = False
        # ``True`` means there is still recoverable work, even when this
        # particular row is waiting for its age bucket.  The outer loop then
        # uses the five-second pending tick and notices new Chats promptly.
        return bool(
            muse_pending or grok_pending or len(grok_expired) >= _GROK_EXPIRY_BATCH
            or scan.expired_turns >= _GROK_EXPIRY_BATCH
        )

    async def _run_attempt(self, provider: str, owner_id: str, chat_id: str, operation: Any) -> bool | None:
        attempt = RecoveryAttempt()
        token = current_attempt.set(attempt)
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = loop.call_later(self._recovery_timeout_seconds, attempt.snapshot_deadline)
        label = "Muse Chat" if provider == "muse" else "Grok Bot"
        # Hash identifiers so malformed or non-UUID values can never inject log text.
        owner_hash = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()[:16]
        chat_hash = hashlib.sha256(chat_id.encode("utf-8")).hexdigest()[:16]
        try:
            await asyncio.wait_for(operation, timeout=self._recovery_timeout_seconds)
        except asyncio.TimeoutError:
            inner_close = attempt.close_timeout_seconds is not None and attempt.deadline_stage is None
            stage = attempt.deadline_stage or attempt.exception_stage or attempt.stage
            source = "repository_close" if inner_close else (
                "recovery" if attempt.deadline_stage is not None else "operation"
            )
            effective_deadline = (
                f"{attempt.close_timeout_seconds:.3f}" if inner_close else
                f"{self._recovery_timeout_seconds:.3f}" if attempt.deadline_stage is not None else
                "unknown"
            )
            logger.warning(
                "%s recovery timed out: owner/chat isolated provider=%s owner_hash=%s chat_hash=%s stage=%s elapsed_seconds=%.3f deadline_seconds=%s deadline_source=%s outcome=timeout_exception exception_type=TimeoutError",
                label, provider, owner_hash, chat_hash, stage.value, loop.time() - started,
                effective_deadline, source,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning(
                "%s recovery skipped: exception_type=%s provider=%s owner_hash=%s chat_hash=%s stage=%s elapsed_seconds=%.3f deadline_seconds=%.3f",
                label, type(error).__name__, provider, owner_hash, chat_hash,
                (attempt.deadline_stage or attempt.exception_stage or attempt.stage).value,
                loop.time() - started, self._recovery_timeout_seconds,
            )
        else:
            if attempt.deadline_stage is not None or loop.time() - started >= self._recovery_timeout_seconds:
                logger.warning(
                    "%s recovery completed after deadline: owner/chat isolated provider=%s owner_hash=%s chat_hash=%s stage=%s elapsed_seconds=%.3f deadline_seconds=%.3f deadline_source=recovery outcome=completed_after_deadline",
                    label, provider, owner_hash, chat_hash,
                    (attempt.deadline_stage or attempt.stage).value, loop.time() - started,
                    self._recovery_timeout_seconds,
                )
            return True
        finally:
            deadline.cancel()
            current_attempt.reset(token)

    async def start(self) -> None:
        """Scan immediately, then poll every 5s while work is pending."""

        stop_event = asyncio.Event()
        self._stop_event = stop_event
        try:
            while not stop_event.is_set():
                pending = await self.run_once()
                interval = (
                    min(_GROK_PENDING_TICK_SECONDS, _MUSE_PENDING_TICK_SECONDS)
                    if pending
                    else _NO_PENDING_TICK_SECONDS
                )
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    continue
        finally:
            if self._stop_event is stop_event:
                self._stop_event = None

    async def stop(self) -> None:
        event = self._stop_event
        if event is not None:
            event.set()


__all__ = ["NativeChatRecoveryWorker"]
