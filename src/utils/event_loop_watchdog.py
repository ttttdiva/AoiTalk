"""Report event-loop stalls together with the stack that caused them.

On 2026-11-10 the HTTP server froze for 13-60 s several times; every in-flight
database connect expired at once (``TimeoutError``) and the log held nothing that
said what had blocked the loop.  This watchdog records, from a separate thread,
the loop thread's stack while the stall is happening and a line when it ends.
It never touches the loop except by scheduling a timer callback.

Two blind spots made later stalls undiagnosable, so they are covered here too:

* SQLAlchemy's async ORM runs its synchronous core in a greenlet, so the loop
  thread's own stack starts at ``Session.get`` and never shows which
  application coroutine was awaiting it.  The report therefore also lists the
  ``await`` chain of the task the loop is running.
* A full garbage collection of a multi-GB heap can itself hold the loop for
  seconds while the sampled stack just shows whatever allocated at that moment
  (json decoding, ORM instance creation).  Collections slower than
  ``GC_PAUSE_REPORT_SECONDS`` are reported with their generation.

A collection that runs far longer than its work warrants (a generation-0 pass
that frees 15 objects took 63 s on 2026-11-15) is a finalizer or ``tp_dealloc``
blocking on I/O, e.g. an unclosed SQLite connection checkpointing its WAL on a
saturated disk.  While such a collection is still running, the monitor reports
the collecting thread's stack, what every other thread is doing, and how much
CPU the collecting thread used in the last second: a thread that burns no CPU is
blocked in a system call, not traversing objects.  Connections that reach the
collector unclosed are reported by ``src.utils.sqlite_connection``.
"""

from __future__ import annotations

import asyncio
import collections
import gc
import logging
import sys
import threading
import time
import traceback

from . import process_memory
from .sqlite_connection import drain_unclosed_connection_reports

logger = logging.getLogger(__name__)

TICK_SECONDS = 0.5
STALL_THRESHOLD_SECONDS = 5.0
CHECK_SECONDS = 1.0
STACK_LIMIT = 30
TASK_CHAIN_LIMIT = 40
GC_PAUSE_REPORT_SECONDS = 0.5
# A collection still running after this long is described while it runs.
GC_IN_PROGRESS_REPORT_SECONDS = 2.0
OTHER_THREAD_LIMIT = 40


def _thread_cpu_seconds(native_id: int) -> float | None:
    """User+kernel CPU seconds used so far by one thread (Windows only)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenThread.restype = wintypes.HANDLE
        kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        handle = kernel32.OpenThread(0x0800, False, native_id)  # THREAD_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            ok = kernel32.GetThreadTimes(
                handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            )
            if not ok:
                return None
            ticks = lambda ft: (ft.dwHighDateTime << 32 | ft.dwLowDateTime)  # noqa: E731
            return (ticks(kernel) + ticks(user)) / 1e7
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


class EventLoopWatchdog:
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        name: str = "server",
        threshold: float = STALL_THRESHOLD_SECONDS,
        tick: float = TICK_SECONDS,
        check: float = CHECK_SECONDS,
    ) -> None:
        self._loop = loop
        self._name = name
        self._threshold = threshold
        self._tick = tick
        self._check = check
        self._last_tick = time.monotonic()
        self._loop_thread_id: int | None = None
        self._stalled_since: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Filled by the gc callback (which may run in any thread, inside any
        # allocation) and logged by the monitor thread; the callback itself must
        # not log or take locks.
        self._gc_pauses: collections.deque[tuple] = collections.deque(maxlen=32)
        self._gc_started: float | None = None
        self._gc_memory_start: process_memory.MemorySample | None = None
        self._gc_thread_id: int | None = None
        self._gc_native_id: int | None = None
        self._gc_generation = -1
        # The collection the monitor already described (identified by its start time).
        self._gc_described: float | None = None
        self._gc_cpu_mark: tuple[float, float] | None = None  # (wall, cpu) when first seen

    def start(self) -> None:
        # A timer chain (not a Task) so shutting the loop down leaves nothing
        # pending behind.
        self._loop.call_soon_threadsafe(self._on_tick)
        gc.callbacks.append(self._on_gc)
        self._thread = threading.Thread(
            target=self._monitor, name=f"event-loop-watchdog-{self._name}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            gc.callbacks.remove(self._on_gc)
        except ValueError:
            pass

    def _on_gc(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._gc_thread_id = threading.get_ident()
            self._gc_native_id = threading.get_native_id()
            self._gc_generation = int(info.get("generation", -1))
            try:
                self._gc_memory_start = process_memory.sample()  # about 2 microseconds
            except Exception:
                self._gc_memory_start = None
            self._gc_started = time.perf_counter()
            return
        started, self._gc_started = self._gc_started, None
        if started is None:
            return
        elapsed = time.perf_counter() - started
        if elapsed >= GC_PAUSE_REPORT_SECONDS:
            # A collector callback must never raise into the interpreter.
            try:
                after = process_memory.sample(system=True)
            except Exception:
                after = None
            self._gc_pauses.append(
                (
                    elapsed,
                    int(info.get("generation", -1)),
                    int(info.get("collected", 0)),
                    self._gc_memory_start,
                    after,
                )
            )

    def _on_tick(self) -> None:
        self._loop_thread_id = threading.get_ident()
        self._last_tick = time.monotonic()
        if not self._stop.is_set() and not self._loop.is_closed():
            self._loop.call_later(self._tick, self._on_tick)

    def _monitor(self) -> None:
        while not self._stop.wait(self._check):
            try:
                if self._loop.is_closed():
                    return
                self._check_once(time.monotonic())
                self._report_gc_in_progress()
                self._report_gc_pauses()
            except Exception:  # a diagnostic must never take the process down
                logger.debug("Event loop watchdog check failed", exc_info=True)

    def _check_once(self, now: float) -> None:
        if not self._loop.is_running() or self._loop_thread_id is None:
            self._stalled_since = None
            return
        lag = now - self._last_tick
        if lag >= self._threshold:
            if self._stalled_since is None:
                self._stalled_since = self._last_tick
                logger.warning(
                    "Event loop '%s' has not run for %.1fs; loop thread stack:\n%s\n"
                    "running task await chain (outermost first):\n%s",
                    self._name,
                    lag,
                    self._loop_thread_stack(),
                    self._running_task_chain(),
                )
            return
        if self._stalled_since is not None:
            logger.warning(
                "Event loop '%s' recovered after a stall of about %.1fs",
                self._name,
                now - self._stalled_since,
            )
            self._stalled_since = None

    def _report_gc_in_progress(self) -> None:
        started = self._gc_started
        if started is None:
            self._gc_described = None
            self._gc_cpu_mark = None
            return
        now = time.perf_counter()
        running = now - started
        if running < GC_IN_PROGRESS_REPORT_SECONDS:
            return
        native_id = self._gc_native_id
        cpu = _thread_cpu_seconds(native_id) if native_id is not None else None
        if self._gc_described != started:
            self._gc_described = started
            self._gc_cpu_mark = (now, cpu) if cpu is not None else None
            logger.warning(
                "Garbage collection (generation=%d) has been running for %.1fs on thread %s; %s; "
                "collecting thread stack:\n%s\nother threads:\n%s",
                self._gc_generation,
                running,
                native_id,
                process_memory.describe_pause(
                    self._gc_memory_start, process_memory.sample(system=True), running
                ),
                self._stack_of(self._gc_thread_id),
                self._other_threads(self._gc_thread_id),
            )
            return
        mark = self._gc_cpu_mark
        if mark is not None and cpu is not None:
            wall = now - mark[0]
            if wall >= 1.0:
                logger.warning(
                    "Garbage collection still running after %.1fs: the collecting thread used %.2fs of CPU "
                    "in the last %.1fs (little CPU means it is blocked in a system call, e.g. a finalizer "
                    "closing a file/connection, not traversing objects)",
                    running,
                    cpu - mark[1],
                    wall,
                )
                self._gc_cpu_mark = (now, cpu)

    @staticmethod
    def _stack_of(thread_id: int | None) -> str:
        frame = sys._current_frames().get(thread_id if thread_id is not None else -1)
        if frame is None:
            return "(thread not found)"
        return "".join(traceback.format_stack(frame, limit=STACK_LIMIT)).rstrip()

    @staticmethod
    def _other_threads(skip_id: int | None) -> str:
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        lines = []
        for ident, frame in list(sys._current_frames().items()):
            if ident == skip_id or ident == threading.get_ident():
                continue
            code = frame.f_code
            lines.append(
                f"  {names.get(ident, ident)}: {code.co_filename}:{frame.f_lineno} in {code.co_name}"
            )
            if len(lines) >= OTHER_THREAD_LIMIT:
                break
        return "\n".join(lines) or "  (none)"

    def _report_gc_pauses(self) -> None:
        for report in drain_unclosed_connection_reports():
            logger.warning(
                "SQLite connection reached the garbage collector unclosed: database=%s opened_in=%s "
                "closing it took %.2fs",
                report.database,
                report.opened_in,
                report.close_seconds,
            )
        while self._gc_pauses:
            elapsed, generation, collected, before, after = self._gc_pauses.popleft()
            logger.warning(
                "Garbage collection paused the process for %.2fs (generation=%d collected=%d); %s",
                elapsed,
                generation,
                collected,
                process_memory.describe_pause(before, after, elapsed),
            )

    def _running_task_chain(self) -> str:
        """The application coroutines of the task whose step the loop is executing.

        ``sys._current_frames`` shows only the active greenlet's frames, so a
        stall inside SQLAlchemy's async ORM would otherwise name no caller.

        The task is found by asking which coroutine is *running* (``cr_running``),
        not through ``asyncio.tasks._current_tasks``: that registry is stale when
        the loop is inside an I/O callback and unreliable under nest_asyncio (the
        11/15 10:12 stall was labelled with an unrelated worker task).
        """
        running = None
        for _ in range(3):
            try:
                candidates = list(asyncio.all_tasks(self._loop))
            except RuntimeError:  # the task set changed while it was iterated
                continue
            for task in candidates:
                coro = task.get_coro()
                if getattr(coro, "cr_running", False) or getattr(coro, "gi_running", False):
                    running = task
                    break
            break
        if running is None:
            return "(no task step is running: the loop is inside a callback or I/O handling)"
        lines = [f"  task {running.get_name()!r}"]
        coro = running.get_coro()
        while coro is not None and len(lines) <= TASK_CHAIN_LIMIT:
            frame = (
                getattr(coro, "cr_frame", None)
                or getattr(coro, "gi_frame", None)
                or getattr(coro, "ag_frame", None)
            )
            if frame is not None:
                code = frame.f_code
                lines.append(f'  File "{code.co_filename}", line {frame.f_lineno}, in {code.co_name}')
            coro = (
                getattr(coro, "cr_await", None)
                or getattr(coro, "gi_yieldfrom", None)
                or getattr(coro, "ag_await", None)
            )
        return "\n".join(lines)

    def _loop_thread_stack(self) -> str:
        frame = sys._current_frames().get(self._loop_thread_id or -1)
        if frame is None:
            return "(loop thread not found)"
        return "".join(traceback.format_stack(frame, limit=STACK_LIMIT)).rstrip()


def start_event_loop_watchdog(loop: asyncio.AbstractEventLoop, **kwargs) -> EventLoopWatchdog:
    watchdog = EventLoopWatchdog(loop, **kwargs)
    watchdog.start()
    return watchdog
