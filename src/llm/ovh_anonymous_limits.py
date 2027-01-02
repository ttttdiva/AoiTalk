"""One conservative anonymous OVH slot per model, shared by chat and Jobs."""
from __future__ import annotations

import asyncio
from email.utils import parsedate_to_datetime
import math
import time

import httpx
import portalocker

MODELS = ("gpt-oss-120b", "gpt-oss-20b")
# 31s between admissions guarantees at most 2 sends in every rolling minute.
_SPACING = 31
_UNKNOWN_429 = 60


def _state_file(model: str):
    from src.services.agent_storage import data_root

    if model not in MODELS:
        raise ValueError("Unsupported anonymous OVH model")
    return data_root() / "agents" / "internal" / "ovh-anonymous" / (model + ".retry-at")


def _read(path) -> int:
    try:
        with path.open("rb") as stream:
            value = stream.read(25)
    except FileNotFoundError:
        return 0
    if len(value) > 12 or not value.isdigit() or int(value) > 253_402_300_799:
        raise ValueError("Invalid OVH quota receipt")
    return int(value)


def _update(model: str, *, retry_at: int | None = None) -> int:
    path = _state_file(model)
    path.parent.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(path.with_suffix(".lock"), timeout=0.2, check_interval=0.02):
        old = _read(path)
        if retry_at is None:
            now = time.time()
            if old > now:
                return math.ceil(old - now)
            new = math.ceil(now + _SPACING)
        else:
            new = max(old, retry_at)
        pending = path.with_suffix(".tmp")
        pending.write_text(str(new), encoding="ascii")
        pending.replace(path)
        return 0


def retry_at(model: str) -> int:
    try:
        return _read(_state_file(model))
    except (OSError, ValueError):
        return 0


def _provider_retry_at(value: str) -> int:
    now = time.time()
    value = value.strip()
    try:
        if value.isascii() and value.isdecimal() and len(value) <= 8:
            delay = int(value)
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                raise ValueError("Retry-After date has no timezone")
            delay = date.timestamp() - now
        if delay > 0:
            return math.ceil(now + delay)
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return math.ceil(now + _UNKNOWN_429)


async def send(model: str, request: httpx.Request, upstream) -> httpx.Response:
    # Neither regular chat nor connection checks may turn this into a paid
    # credentialed request, including when a caller's client adds cookies.
    for name in ("authorization", "cookie", "x-api-key", "api-key", "proxy-authorization"):
        request.headers.pop(name, None)
    try:
        remaining = await asyncio.to_thread(_update, model)
    except (OSError, ValueError, portalocker.exceptions.LockException):
        remaining = _UNKNOWN_429  # no proven reservation means no provider request
    if remaining:
        return httpx.Response(429, request=request, headers={"Retry-After": str(remaining)},
                              json={"error": {"message": "Anonymous OVH model is in cooldown"}})
    response = await upstream(request)
    if response.status_code == 429:
        deadline = _provider_retry_at(response.headers.get("Retry-After", ""))
        try:
            await asyncio.to_thread(_update, model, retry_at=deadline)
        except (OSError, ValueError, portalocker.exceptions.LockException):
            # Preserve the upstream 429; the request already reserved a short local slot.
            pass
    return response
