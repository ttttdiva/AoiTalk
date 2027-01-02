"""Executor protocol.

An executor runs exactly one attempt of one step on one execution means and
returns a normalized :class:`AttemptResult`.  It owns failure classification
and the ``side_effects`` / ``resume_handle`` facts the engine needs for
fallback and recovery.  It never decides what happens next.

Rules every executor must follow:

* ``start`` must return quickly with a handle whose ``state`` is JSON
  serializable; ``wait`` performs the long operation and calls
  ``on_progress`` at least every 30 seconds while running and whenever a
  side effect begins (so ``side_effects`` is persisted before the effect).
* A provider / CLI failure must be classified into :class:`FailureClass`.
  402, ``insufficient_quota``, Codex / Grok usage-limit messages and
  exhausted pools are ``QUOTA_EXHAUSTED``.  Plain 429 is ``RATE_LIMITED``.
  Connection errors, 5xx, missing executable and unknown model are
  ``UNAVAILABLE``.  A timeout with ``side_effects == NONE`` is
  ``TIMEOUT_PRE_EFFECT``; otherwise ``TIMEOUT``.
* Typed results are submitted through the assigned tool. Final text is a report.
* ``capabilities(route)`` is pure and cheap; the engine uses it to drop
  route entries that cannot provide the tools, workspace write or sandbox a
  step requires.
* A relay which aggregates a transcript sets ``AttemptResult.final_message_text``
  to its confirmed final utterance.
* Secrets never appear in ``AttemptResult``, ``AttemptHandle.state`` or
  ``AttemptProgress``.
"""
from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from ..types import (
    AttemptHandle,
    AttemptInput,
    AttemptResult,
    ExecutorCapabilities,
    ProgressCallback,
    RouteEntry,
)


Receipt = Literal["read", "unread", "unsure"]


class NextTurn:
    """No live channel and no evidence about a previous process."""

    async def deliver(self, handle: AttemptHandle, input_id: str, message: str) -> Receipt:
        return "unread"

    async def seen(self, route, native_session, folder, input_ids) -> dict[str, Receipt]:
        return dict.fromkeys(input_ids, "unsure")


@runtime_checkable
class Executor(Protocol):
    id: str

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities: ...

    async def start(self, attempt: AttemptInput) -> AttemptHandle: ...

    async def wait(self, handle: AttemptHandle, *, on_progress: ProgressCallback) -> AttemptResult: ...

    async def resume(
        self, handle: AttemptHandle, attempt: AttemptInput, *, on_progress: ProgressCallback
    ) -> AttemptResult:
        """Continue an attempt after a process restart.

        ``attempt`` is the same :class:`AttemptInput` the original ``start``
        received (the engine re-supplies it from the durable step input), so
        the handle only needs the provider-side continuation (native CLI
        session id, remote thread, cwd).  Only valid when
        ``capabilities(route).resumable`` is true.  Non-resumable executors
        raise ``NotImplementedError``; the engine then starts a new attempt.
        """
        ...

    async def cancel(self, handle: AttemptHandle) -> None: ...

    async def deliver(self, handle: AttemptHandle, input_id: str, message: str) -> Receipt: ...

    async def seen(self, route, native_session, folder, input_ids) -> dict[str, Receipt]: ...


class ExecutorError(RuntimeError):
    """Raised by executors for programming errors (bad handle, bad route).

    Provider and CLI failures are *not* raised; they are returned as a
    failed :class:`AttemptResult` with a ``failure_class``.
    """
