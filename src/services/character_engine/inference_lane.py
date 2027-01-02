"""Running Vellium helpers of each approved speaker.

A helper on a local route shares the speaker's model, so a new turn interrupts it.
A helper on a cloud route runs beside the conversation and is only cancelled by an
owner change.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from threading import Lock

from ...llm.generation_cancellation import (
    GenerationCancellationHandle, get_current_generation_cancellation,
    reset_current_generation_cancellation, set_current_generation_cancellation,
)
from .store import conflict

_lock = Lock()
_active = set()


def _key(person):
    return person.owner_id, person.session_id, person.character_id


class AnalysisLane:
    def __init__(self, person, generation, run_id):
        self.key = _key(person)
        self.generation = generation
        self.run_id = run_id
        # Narrowed once the route is resolved; an unresolved route stays interruptible.
        self.exclusive = True
        self.drained = Future()
        self.handle = GenerationCancellationHandle(run_id)
        parent = get_current_generation_cancellation()
        self.release = parent.add_cancel_callback(self.handle.request_cancel) if parent else None
        self.token = set_current_generation_cancellation(self.handle)
        with _lock:
            _active.add(self)

    def check(self):
        if self.handle.cancel_requested.is_set():
            raise conflict()

    def close(self):
        with _lock:
            _active.discard(self)
        reset_current_generation_cancellation(self.token)
        if self.release:
            self.release()
        self.drained.set_result(None)


def _lanes(person):
    with _lock:
        return [lane for lane in _active if lane.key == _key(person)]


def running(person) -> set[str]:
    """Run IDs of this speaker's helpers whose result can still be accepted."""
    return {lane.run_id for lane in _lanes(person) if not lane.handle.cancel_requested.is_set()}


def invalidate(person, through, *, exclusive_only=False):
    current = [lane for lane in _lanes(person)
               if lane.generation <= through and (lane.exclusive or not exclusive_only)]
    for lane in current:
        lane.handle.request_cancel()
    return current


async def drain(person, through):
    lanes = invalidate(person, through, exclusive_only=True)
    if not lanes:
        return False
    # Do not cancel a worker's completion receipt if the waiting chat is closed.
    await asyncio.gather(*(asyncio.shield(asyncio.wrap_future(lane.drained)) for lane in lanes))
    return True
