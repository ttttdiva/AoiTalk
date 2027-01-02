import asyncio
import time
from .models import absolute_deadline

def effective_deadline(timeout, parent=None):
    limits = [x for x in (parent, absolute_deadline.get(), None if timeout is None else time.monotonic() + timeout) if x is not None]
    return min(limits) if limits else None

def remaining(deadline):
    if deadline is None:
        return None
    value = deadline - time.monotonic()
    if value <= 0:
        raise TimeoutError("deadline_exceeded")
    return value

class BudgetLedger:
    def __init__(self, *, pages, hops, bytes, browsers):
        self._remaining = dict(pages=pages, hops=hops, bytes=bytes, browsers=browsers)
        if any(v < 0 for v in self._remaining.values()):
            raise ValueError("negative budget")
        self._lock = asyncio.Lock()
        from src.services.url_ingest_service import _ByteBudget
        self.wire_budget = _ByteBudget(bytes)

    async def consume(self, kind, amount=1):
        if kind not in self._remaining or amount < 0:
            raise ValueError("invalid budget request")
        if kind == "bytes":
            if amount == 0:
                return self.wire_budget.remaining
            reservation = self.wire_budget.reserve(amount)
            if reservation.reserved < amount:
                reservation.settle(0)
                raise ValueError("budget exceeded: bytes")
            reservation.settle(amount)
            return self.wire_budget.remaining
        async with self._lock:
            if self._remaining[kind] < amount:
                raise ValueError("budget exceeded: " + kind)
            self._remaining[kind] -= amount
            return self._remaining[kind]
