"""Garbage-collection policy of the server process.

Why it exists
-------------
CPython 3.12 collects its oldest generation (gen2) when 10 gen1 collections have happened *and*
the objects promoted since the last full collection exceed a quarter of those that survived it.
A backend with a multi-GB heap (millions of tracked objects) promotes request- and run-scoped
object graphs (ORM rows, JSON, model responses) constantly, so it paid a full traversal of the
whole heap every 20-60 seconds: 0.5-1.9 s of frozen event loop each, freeing only 5k-45k objects
(11/15 boots; ``Garbage collection paused`` lines).  A full collection is not incremental in 3.12
and holds the GIL, so those pauses are pure latency.

What it does (each part can be switched off, see :class:`GcSettings`)
---------------------------------------------------------------------
* Raises the young-generation thresholds so short-lived graphs die before they are promoted and
  automatic gen2 collections become rare (measured on a 7.5M-object heap under a server-like churn
  pattern: total GC time 8.0 s -> 2.3 s per 40 s, no gen2 pause at all).
* After lifespan startup, before accepting the first network request, runs
  ``gc.collect()`` once and ``gc.freeze()``: the objects created
  during startup (modules, classes, routers, configuration - about 0.7M tracked objects, ~0.3 s of a
  full traversal) move to the permanent generation and are no longer traversed or touched.
* Schedules full collection on a worker thread after 5 minutes, preferring a quiet HTTP
  window for up to 90 seconds. Growth of 512 MiB still triggers early collection.
  CPython can pause other threads during traversal even when the worker owns the call.  Cyclic
  garbage that was promoted to gen2 waits for that collection: a synthetic worst case (everything
  lives ~1 s, 470k objects/s) grew 50 MB/s, which the working-set trigger catches within seconds;
  the production rate (5k-45k objects freed per full collection every 30 s) is ~1000x lower.

What it deliberately does not do: trim or pin the working set.  Trimming a 2.6 GB heap and collecting
cost only +0.9 s of soft page faults on this machine (672k faults served from the standby list); a hard
minimum working set would take physical memory from every other application.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping

from . import process_memory

logger = logging.getLogger(__name__)

PYTHON_DEFAULT_THRESHOLDS = (700, 10, 10)
DEFAULT_THRESHOLDS = (20000, 10, 1000)
AUTOMATIC_THRESHOLDS = (20000, 10, 100)
CHECK_SECONDS = 30.0
INTERACTIVE_QUIET_SECONDS = 8.0
MAX_IDLE_DEFERRAL_SECONDS = 90.0
SETTLE_FALLBACK_SECONDS = 180.0


@dataclass(frozen=True)
class GcSettings:
    enabled: bool = True
    freeze: bool = True
    # Explicit delays retain the operator's schedule. The default follows the
    # real startup boundary, with a timer only for hosts without that signal.
    settle_seconds: float | None = None
    thresholds: tuple[int, int, int] = DEFAULT_THRESHOLDS
    # Fixed cadence of the full collection the manager runs itself; 0 leaves it to the automatic one.
    full_interval_seconds: float = 300.0
    # Collect early once the working set has grown this much since the last full collection.
    rss_growth_bytes: int = 512 * 1024**2

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "GcSettings":
        env = os.environ if env is None else env

        def flag(name: str, default: bool) -> bool:
            raw = str(env.get(name, "")).strip().lower()
            if not raw:
                return default
            return raw not in {"0", "false", "off", "no"}

        def number(name: str, default: float, minimum: float = 0.0) -> float:
            try:
                return max(minimum, float(env.get(name, default)))
            except (TypeError, ValueError):
                return default

        thresholds = DEFAULT_THRESHOLDS
        raw = str(env.get("AOITALK_GC_THRESHOLDS", "")).strip()
        if raw:
            try:
                parsed = tuple(int(part) for part in raw.split(","))
                if len(parsed) == 3 and all(value >= 1 for value in parsed):
                    thresholds = parsed  # type: ignore[assignment]
            except ValueError:
                pass
        return cls(
            enabled=flag("AOITALK_GC_TUNING", True),
            freeze=flag("AOITALK_GC_FREEZE", True),
            settle_seconds=(
                number("AOITALK_GC_SETTLE_SECONDS", SETTLE_FALLBACK_SECONDS)
                if str(env.get("AOITALK_GC_SETTLE_SECONDS", "")).strip() else None
            ),
            thresholds=thresholds,
            full_interval_seconds=number("AOITALK_GC_FULL_INTERVAL_SECONDS", 300.0),
            rss_growth_bytes=int(number("AOITALK_GC_RSS_GROWTH_MB", 512.0, 64.0)) * 1024**2,
        )


class GcManager:
    def __init__(
        self,
        settings: GcSettings | None = None,
        *,
        collect: Callable[[], int] | None = None,
        sample: Callable[..., process_memory.MemorySample] | None = None,
    ) -> None:
        self.settings = settings or GcSettings.from_env()
        # The full collection itself; tests inject their own instead of patching ``gc.collect``,
        # which every other thread of the process would then call too.
        self._collect: Callable[[], int] = collect or (lambda: gc.collect())
        self._sample = sample or process_memory.sample
        self._loop: asyncio.AbstractEventLoop | None = None
        self._handle: asyncio.TimerHandle | None = None
        self._previous_thresholds: tuple[int, int, int] | None = None
        self._frozen = False
        self._settled_once = False
        # Held for the whole life of a full-collection thread: starting one is a single atomic
        # acquire, so two collections can never overlap whatever calls ``_check``.
        self._collecting = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._last_full_at = time.monotonic()
        self._last_full_working_set: int | None = None
        self._started = False
        self.full_collections = 0
        self._requests = 0
        self._last_request_end = float("-inf")

    # -- lifecycle -----------------------------------------------------------------------------
    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Apply the thresholds now and schedule the post-startup freeze (once)."""
        if self._started or not self.settings.enabled:
            return
        self._started = True
        self._loop = loop
        self._previous_thresholds = gc.get_threshold()
        thresholds = self.settings.thresholds
        if thresholds == DEFAULT_THRESHOLDS and not self.settings.full_interval_seconds:
            thresholds = AUTOMATIC_THRESHOLDS
        gc.set_threshold(*thresholds)
        delay = self.settings.settle_seconds
        schedule = "before listen" if delay is None else f"after {delay:.1f}s"
        logger.info(
            "GC tuning: thresholds %s -> %s; freeze %s %s; full collection every %.0fs "
            "(or working set +%d MiB)",
            self._previous_thresholds,
            thresholds,
            "on" if self.settings.freeze else "off",
            schedule,
            self.settings.full_interval_seconds,
            self.settings.rss_growth_bytes // 1024**2,
        )
        self._handle = loop.call_later(SETTLE_FALLBACK_SECONDS if delay is None else delay, self._settled)

    def before_listen(self) -> None:
        """Keep the startup freeze out of user requests and the readiness probe."""
        if (
            not self._started or self._settled_once or self.settings.settle_seconds is not None
            or not self.settings.freeze or self._loop is not asyncio.get_running_loop()
        ):
            return
        if self._handle is not None:
            self._handle.cancel()
        self._settled()

    def stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        if self._started and self._previous_thresholds is not None:
            gc.set_threshold(*self._previous_thresholds)
        self._started = False

    # -- steps ---------------------------------------------------------------------------------
    def _settled(self) -> None:
        """The server has started: freeze what startup built, then take over full collections."""
        self._handle = None
        if self._settled_once:
            return
        self._settled_once = True
        try:
            if self.settings.freeze and not self._frozen:
                self._freeze_once()
            self._last_full_at = time.monotonic()
            self._last_full_working_set = self._sample().working_set
        except Exception:
            logger.warning("GC freeze after startup failed", exc_info=True)
        self._schedule_check()

    def _freeze_once(self) -> None:
        started = time.perf_counter()
        gc.collect()
        gc.freeze()
        self._frozen = True
        logger.info(
            "gc.freeze after startup: frozen_objects=%d tracked_remaining=%d collect_and_freeze=%.2fs",
            gc.get_freeze_count(),
            len(gc.get_objects()),
            time.perf_counter() - started,
        )

    def _schedule_check(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or self.settings.full_interval_seconds <= 0:
            return
        self._handle = loop.call_later(CHECK_SECONDS, self._check)

    def _quiet(self, now: float) -> bool:
        return not self._requests and now - self._last_request_end >= INTERACTIVE_QUIET_SECONDS

    def _check(self) -> None:
        self._handle = None
        try:
            now = time.monotonic()
            overdue = now - self._last_full_at - self.settings.full_interval_seconds
            due = overdue >= 0 and (self._quiet(now) or overdue >= MAX_IDLE_DEFERRAL_SECONDS)
            grown = False
            if not due and self._last_full_working_set is not None:
                current = self._sample().working_set
                grown = (
                    current is not None
                    and current - self._last_full_working_set >= self.settings.rss_growth_bytes
                )
            if (due or grown) and self._collecting.acquire(blocking=False):
                self._idle.clear()
                try:
                    threading.Thread(
                        target=self._collect_full,
                        args=("working set grew" if grown else "scheduled",),
                        name="gc-full-collection",
                        daemon=True,
                    ).start()
                except BaseException:
                    self._idle.set()
                    self._collecting.release()
                    raise
        except Exception:
            logger.warning("GC schedule check failed", exc_info=True)
        self._schedule_check()

    def _collect_full(self, reason: str) -> None:
        try:
            before = self._sample()
            started = time.perf_counter()
            collected = self._collect()
            elapsed = time.perf_counter() - started
            after = self._sample(system=True)
            self.full_collections += 1
            self._last_full_at = time.monotonic()
            self._last_full_working_set = after.working_set
            logger.info(
                "Full garbage collection (%s): collected=%d elapsed=%.2fs; %s",
                reason,
                collected,
                elapsed,
                process_memory.describe_pause(before, after, elapsed),
            )
        except Exception:
            logger.warning("Scheduled garbage collection failed", exc_info=True)
        finally:
            self._idle.set()
            self._collecting.release()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Wait until no full collection is running (shutdown and tests)."""
        return self._idle.wait(timeout)


_manager: GcManager | None = None


def begin_interactive_request() -> GcManager | None:
    manager = _manager
    if manager is not None and manager._started:
        manager._requests += 1
        return manager
    return None


def end_interactive_request(manager: GcManager | None) -> None:
    if manager is not None:
        manager._requests -= 1
        manager._last_request_end = time.monotonic()


def start_gc_manager(loop: asyncio.AbstractEventLoop, settings: GcSettings | None = None) -> GcManager:
    """Start (once per process) the GC policy on the server loop."""
    global _manager
    if _manager is None:
        _manager = GcManager(settings)
        _manager.start(loop)
    return _manager


def _reset_for_tests() -> None:
    global _manager
    if _manager is not None:
        _manager.stop()
    _manager = None
