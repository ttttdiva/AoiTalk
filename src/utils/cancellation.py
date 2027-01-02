"""Finish an indivisible step before a cancellation is delivered."""

from __future__ import annotations

import asyncio
import contextvars
import functools
from typing import Any, Awaitable, Callable, TypeVar

T = TypeVar("T")


def run_in_thread(func: Callable[..., T], *args: Any) -> asyncio.Future[T]:
    """Start blocking ``func`` in the default executor.

    Unlike a task around ``asyncio.to_thread``, the returned future is not
    cancelled by the loop's shutdown sweep while its thread is still running.
    """

    context = contextvars.copy_context()
    return asyncio.get_running_loop().run_in_executor(None, functools.partial(context.run, func, *args))


async def finish_before_cancel(awaitable: Awaitable[T]) -> T:
    """Await to completion even if cancelled (repeatedly), then re-raise the cancellation.

    A cancelled thread keeps running, so cleanup or rollback must not start
    until the step has really ended.  The cancellation wins over the step's own
    result or error; callers that need the result then must record it in the step.
    """

    pending = asyncio.ensure_future(awaitable)
    cancellation: asyncio.CancelledError | None = None
    while not pending.done():
        try:
            await asyncio.wait({pending})
        except asyncio.CancelledError as exc:
            cancellation = cancellation or exc
    if cancellation is not None:
        if not pending.cancelled():
            pending.exception()  # Mark as retrieved.
        raise cancellation
    return pending.result()
