"""Shared public result cache with single-flight request coalescing.

Only public, unauthenticated results are stored.  Authenticated or private
requests bypass storage and request coalescing entirely.  Caller-supplied
scope identifiers are not a trusted boundary for sharing private results.
"""
import asyncio
import time
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit


def normalize_url(url: str) -> str:
    """Canonical cache form: lower-case scheme/host, no default port or fragment."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    # IPv6 literals need brackets in the authority, especially when a port is
    # present; otherwise distinct host/port pairs can produce the same key.
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    return urlunsplit((scheme, host, parts.path or "/", parts.query, ""))


@dataclass(frozen=True)
class CacheKey:
    url: str
    formats: tuple[str, ...]
    rendered: bool
    backend: str
    backend_version: str
    sanitizer_version: str
    profile_revision: str
    policy_fingerprint: str
    headers: tuple[tuple[str, str], ...] = ()


def _cacheable(value) -> bool:
    # A transient failure or denial must never become a reusable result.
    return (not getattr(value, "private", False)
            and str(getattr(value, "status", "")) in {"200", "203"}
            and getattr(value, "provenance", {}).get("cacheable", True)
            and getattr(value, "failure_reason", None) is None)


class PublicCache:
    def __init__(self, *, ttl_seconds: float | None = 900.0, max_entries: int = 256):
        self._values = OrderedDict()
        self._expires = {}
        self._flights = {}
        self._lock = asyncio.Lock()
        self.ttl_seconds = ttl_seconds
        self.max_entries = max(1, int(max_entries))

    def __len__(self):
        return len(self._values)

    def _get_valid(self, key):
        if key not in self._values:
            return None
        expires = self._expires.get(key)
        if expires is not None and expires <= time.monotonic():
            self._values.pop(key, None)
            self._expires.pop(key, None)
            return None
        self._values.move_to_end(key)
        return deepcopy(self._values[key])

    def _store(self, key, value):
        self._values[key] = deepcopy(value)
        self._values.move_to_end(key)
        self._expires[key] = None if self.ttl_seconds is None else time.monotonic() + self.ttl_seconds
        while len(self._values) > self.max_entries:
            old, _ = self._values.popitem(last=False)
            self._expires.pop(old, None)

    async def _await_flight(self, flight, flight_key, table, timeout):
        task = flight[0]
        try:
            if timeout is not None:
                return deepcopy(await asyncio.wait_for(asyncio.shield(task), timeout))
            return deepcopy(await asyncio.shield(task))
        finally:
            async with self._lock:
                flight[1] -= 1
                if flight[1] == 0:
                    if not task.done():
                        task.cancel()
                    table.pop(flight_key, None)
            if flight[1] == 0 and not task.done():
                await asyncio.gather(task, return_exceptions=True)

    async def get_or_create(self, key, context, authorize, factory, *, authorize_result=None):
        from .budgets import remaining
        await authorize(context)
        timeout = remaining(context.deadline)
        if context.is_private:
            value = await asyncio.wait_for(factory(), timeout) if timeout is not None else await factory()
            await authorize(context)
            if authorize_result is not None:
                await authorize_result(value)
            remaining(context.deadline)
            return value
        # Only a transfer with an equal or later deadline can serve this caller:
        # its factory captures the creator's deadline and budget ledger.
        turn = context.turn_context
        scope = (context.execution_kind, context.ledger_key, getattr(turn, "user_id", None),
                 getattr(turn, "project_id", None), getattr(turn, "session_id", None),
                 getattr(turn, "attempt_id", None))
        flight_key = (key, context.deadline, context.ledger, scope)
        async with self._lock:
            cached = self._get_valid(key)
            flight = None
            if cached is None:
                flight = self._flights.get(flight_key)
                if flight is None:
                    for candidate_key, candidate in self._flights.items():
                        candidate_cache_key, candidate_deadline, candidate_ledger, candidate_scope = candidate_key
                        if (candidate_cache_key == key and candidate_ledger is context.ledger
                            and candidate_scope == scope
                            and (candidate_deadline is None or
                                 (context.deadline is not None and candidate_deadline >= context.deadline))):
                            flight_key, flight = candidate_key, candidate
                            break
                if flight is None:
                    flight = [asyncio.create_task(factory()), 0]
                    self._flights[flight_key] = flight
                flight[1] += 1
        if cached is not None:
            # Authority and the current outbound policy are rechecked on hits.
            await authorize(context)
            if authorize_result is not None:
                await authorize_result(cached)
            remaining(context.deadline)
            return cached
        value = await self._await_flight(flight, flight_key, self._flights, timeout)
        await authorize(context)
        if authorize_result is not None:
            await authorize_result(value)
        remaining(context.deadline)
        if _cacheable(value):
            async with self._lock:
                self._store(key, value)
        return value
