"""Tell the user what a request is waiting for while a managed local model is prepared.

A request that needs a cold start (source verification, process launch, weight
loading) or that queues behind another model operation used to show nothing for
minutes. The shared-runtime client polls the broker while its acquisition is
blocked and calls :class:`LocalRuntimeProgress`, which turns the broker's phase
into ordinary ``status_update`` stream events (one sentence such as
"ローカルモデルを準備中（ソース検証 42秒）").
"""
from __future__ import annotations

from contextlib import contextmanager
import contextvars
import logging
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Optional

from src.shared_local_runtime.progress import (
    READY_MESSAGE,
    STATUS_PREPARING,
    STATUS_READY,
    acquisition_message,
    effective_phase,
    phase_label,
    whole_seconds,
)

from .generation_cancellation import set_current_generation_cancellation

logger = logging.getLogger(__name__)

# A phase change is announced at once; the same phase is only repeated at this
# pace so a long wait updates its seconds without flooding the run's event log.
REPEAT_SECONDS = 5.0


class LocalRuntimeProgress:
    """Callable fed with broker rows; emits ``status_update`` stream events.

    The broker rows arrive on a helper thread of the shared-runtime client, so
    events are emitted inside a copy of the context that was current when the
    request began: the run and session the event belongs to stay those of the
    request being served. The copy does not carry the generation cancellation
    handle: stream emitters check (and consume) pending steering interrupts
    through it, and that signal belongs to the request thread - it must neither
    be swallowed by a helper thread nor raised out of an informational event."""

    def __init__(
        self,
        emitter: Callable[[str, dict[str, Any]], Any],
        *,
        context: Optional[contextvars.Context] = None,
        clock: Callable[[], float] = time.monotonic,
        repeat_seconds: float = REPEAT_SECONDS,
    ) -> None:
        self._emitter = emitter
        self._context = context
        self._clock = clock
        self._repeat_seconds = repeat_seconds
        self._lock = threading.Lock()
        self._phase: Optional[str] = None
        self._last_emitted = 0.0
        self._announced = False
        self._closed = False

    @property
    def announced(self) -> bool:
        return self._announced

    def __call__(self, row: Mapping[str, Any]) -> None:
        phase = row.get("phase")
        if phase_label(phase) is None:
            return
        blocked_by = row.get("blocked_by")
        elapsed = whole_seconds(row.get("phase_elapsed_s"))
        message = acquisition_message(phase, elapsed, blocked_by)
        # A wait behind the same model's own cold start is reported as that start's phase.
        phase = effective_phase(phase, blocked_by)
        payload = {
            "status": STATUS_PREPARING,
            "stage": "local_runtime",
            "phase": phase,
            "message": message,
        }
        total = whole_seconds(row.get("elapsed_s"))
        if total is not None:
            payload["elapsed_s"] = total
        with self._lock:
            now = self._clock()
            if self._closed:
                return
            if phase == self._phase and now - self._last_emitted < self._repeat_seconds:
                return
            self._phase = phase
            self._last_emitted = now
            self._announced = True
            self._emit(payload)

    def finish(self) -> None:
        """The model is ready: replace the preparation sentence with the normal one."""
        with self._lock:
            if self._closed or not self._announced:
                self._closed = True
                return
            self._closed = True
            self._emit({"status": STATUS_READY, "stage": "local_runtime", "message": READY_MESSAGE})

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _emit(self, payload: dict[str, Any]) -> None:
        def deliver() -> None:
            set_current_generation_cancellation(None)
            self._emitter("status_update", payload)

        context = self._context if self._context is not None else contextvars.copy_context()
        try:
            context.copy().run(deliver)
        except Exception:
            # Progress is informational; it must never fail the request it describes.
            logger.debug("local runtime progress emission failed", exc_info=True)


@contextmanager
def local_runtime_progress_reporting(
    emitter: Optional[Callable[[str, dict[str, Any]], Any]],
) -> Iterator[Optional[LocalRuntimeProgress]]:
    """Report broker phases of acquisitions made inside the block through ``emitter``.

    Yields the reporter (call ``finish()`` once the model is ready) or ``None``
    when nobody listens to the stream or no shared runtime is in use."""
    if emitter is None:
        yield None
        return
    try:
        from src.service_manager._shared_local_runtime import acquire_progress
    except ImportError:
        yield None
        return
    reporter = LocalRuntimeProgress(emitter, context=contextvars.copy_context())
    try:
        with acquire_progress(reporter):
            yield reporter
    finally:
        reporter.close()
