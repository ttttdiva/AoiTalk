"""Private native-only lease API for another local app sharing the Torchcast runtime."""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
import re
import time
from uuid import UUID

from src.api.operations import Application
from starlette.exceptions import HTTPException
from starlette.requests import Request

from ...services.decision_provider import LocalDecisionService
from ...services.jev_decision_service import JevError
from ...services.torchcast_decision_runtime import TORCHCAST_MODEL, torchcast_runtime
from .decision_gateway_routes import bounded_json

PREFIX = "/api/local-decision/torchcast"
LEASE_TTL = 120.0
MAX_LEASES = 64
TOKEN_FILENAME = "torchcast-share.key"


def read_shared_key() -> str:
    # Same-user private application state, not an API or account credential.
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return ""
    try:
        value = (Path(local) / "AoiTalk" / TOKEN_FILENAME).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""
    return value if re.fullmatch(r"[A-Za-z0-9_-]{43}", value) else ""


def authorize(request: Request) -> None:
    host = request.headers.get("host", "")
    if (request.client is None or request.client.host != "127.0.0.1"
            or not re.fullmatch(r"127\.0\.0\.1:\d{1,5}", host)
            or any(k in request.headers for k in (
                "origin", "sec-fetch-site", "forwarded", "x-forwarded-for",
                "x-forwarded-host", "x-forwarded-proto"))):
        raise HTTPException(403, "Native loopback clients only")
    key = read_shared_key()
    if not key or not hmac.compare_digest(request.headers.get("authorization", "").encode("latin-1"), ("Bearer " + key).encode("ascii")):
        raise HTTPException(401, "Invalid shared Decision credential")



def lease_id(body: dict) -> str:
    try:
        value = body["lease"]
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
        return value
    except (KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(400, "Invalid lease") from None


class SharedTorchcastAccess:
    """One existing worker, kept only while a local client holds a lease."""
    def __init__(self, config, lock: asyncio.Lock, runtime=None):
        self.config = config
        self.lock = lock
        self.runtime = runtime if runtime is not None else torchcast_runtime
        self.leases: dict[str, float] = {}
        self.active: dict[str, int] = {}
        self._reaper: asyncio.Task | None = None

    def snapshot(self):
        state = self.runtime.snapshot(self.config)
        return {"model": TORCHCAST_MODEL, "status": state["local_status"],
                "error": state["local_error"]}

    @property
    def has_clients(self):
        return bool(self.leases or self.active)

    async def _stop_if_unused(self):
        if not self.has_clients:
            await self.runtime.stop()

    async def acquire(self, identifier: str):
        async with self.lock:
            if identifier not in self.leases:
                if len(self.leases) >= MAX_LEASES:
                    raise HTTPException(429, "Too many shared leases")
                self.leases[identifier] = time.monotonic() + LEASE_TTL
                self.runtime.start(self.config)
            else:
                self.leases[identifier] = time.monotonic() + LEASE_TTL
            if self._reaper is None or self._reaper.done():
                self._reaper = asyncio.create_task(self._reap(), name="shared-torchcast-reaper")
            return self.snapshot()

    async def heartbeat(self, identifier: str):
        async with self.lock:
            if self.leases.get(identifier, 0) <= time.monotonic():
                raise HTTPException(409, "Shared lease expired")
            self.leases[identifier] = time.monotonic() + LEASE_TTL
            return self.snapshot()

    async def release(self, identifier: str):
        async with self.lock:
            if self.leases.pop(identifier, None) is not None:
                await self._stop_if_unused()
            return self.snapshot()

    async def evaluate(self, identifier: str, state, questions):
        async with self.lock:
            if self.leases.get(identifier, 0) <= time.monotonic():
                raise HTTPException(409, "Shared lease expired")
            self.leases[identifier] = time.monotonic() + LEASE_TTL
            if self.snapshot()["status"] != "running":
                raise HTTPException(503, "Shared Decision runtime not ready")
            self.active[identifier] = self.active.get(identifier, 0) + 1
        try:
            service = LocalDecisionService(self.config, timeout_seconds=12)
            result = await service.evaluate(self.runtime, state, questions)
            return {"model": result.model, "answers": dict(result.answers),
                    "usage": {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens}}
        except JevError as exc:
            raise HTTPException(503, exc.code) from None
        finally:
            async with self.lock:
                count = self.active.get(identifier, 1) - 1
                if count:
                    self.active[identifier] = count
                else:
                    self.active.pop(identifier, None)
                await self._stop_if_unused()

    async def _reap(self):
        while True:
            await asyncio.sleep(15)
            async with self.lock:
                now = time.monotonic()
                expired = [key for key, deadline in self.leases.items() if deadline <= now]
                for key in expired:
                    self.leases.pop(key, None)
                if expired:
                    await self._stop_if_unused()
                if not self.has_clients:
                    return

    async def close(self):
        if self._reaper is not None:
            self._reaper.cancel()
            await asyncio.gather(self._reaper, return_exceptions=True)
        self.leases.clear()
        self.active.clear()


def register_shared_torchcast_routes(app: Application, access: SharedTorchcastAccess):
    @app.post(PREFIX + "/acquire", include_in_schema=False)
    async def acquire(request: Request):
        authorize(request)
        body = await bounded_json(request)
        if set(body) != {"lease"}:
            raise HTTPException(400, "Invalid acquire")
        return await access.acquire(lease_id(body))

    @app.post(PREFIX + "/heartbeat", include_in_schema=False)
    async def heartbeat(request: Request):
        authorize(request)
        body = await bounded_json(request)
        if set(body) != {"lease"}:
            raise HTTPException(400, "Invalid heartbeat")
        return await access.heartbeat(lease_id(body))

    @app.post(PREFIX + "/release", include_in_schema=False)
    async def release(request: Request):
        authorize(request)
        body = await bounded_json(request)
        if set(body) != {"lease"}:
            raise HTTPException(400, "Invalid release")
        return await access.release(lease_id(body))

    @app.post(PREFIX + "/evaluate", include_in_schema=False)
    async def evaluate(request: Request):
        authorize(request)
        body = await bounded_json(request)
        if set(body) != {"lease", "state", "questions"}:
            raise HTTPException(400, "Invalid decision")
        return await access.evaluate(lease_id(body), body["state"], body["questions"])
