"""Event-loop ownership and application lifetime for the Rust network host."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import ipaddress
import logging
from pathlib import Path
from typing import Any

from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response

from src.native_engine import native
from src.utils.gc_manager import begin_interactive_request, end_interactive_request

from .operations import Application
from .operations.connection import client_gone, track_connection

log = logging.getLogger(__name__)


def _address(host: str, port: int) -> str:
    value = "127.0.0.1" if host == "localhost" else host.strip("[]")
    address = ipaddress.ip_address(value)
    if not 0 <= port <= 65535:
        raise ValueError("Invalid listener port")
    return f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"


@dataclass(frozen=True)
class HostConfig:
    app: Application
    host: str
    port: int
    server: Any = None
    static_dir: Path | None = None
    web_generation: str | None = None
    frontend: str | None = None
    prefix: str = "/at"
    secret: str | None = field(default=None, repr=False, compare=False)
    ssl_keyfile: str | None = None
    ssl_certfile: str | None = None
    graceful_seconds: float = 5
    workspace: bool = True
    before_listen: Callable[[], None] | None = field(default=None, repr=False, compare=False)


class AxumHost:
    """One generation. All listeners share the same registered services."""

    def __init__(self, config: HostConfig):
        self.config = config
        self.started = False
        self._exit = False
        self._native = None
        self._tasks: set[asyncio.Task] = set()
        self._state = {}
        self.addresses: list[tuple[str, int]] = []

    @property
    def should_exit(self) -> bool:
        return self._exit

    @should_exit.setter
    def should_exit(self, value: bool) -> None:
        if value:
            self._exit = True
            listener = self._native
            if listener is not None:
                listener.shutdown(self.config.graceful_seconds)

    async def _dispatch(self, scope, receive, send):
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("No application task")
        receive, send = track_connection(scope, receive, send)
        self._tasks.add(task)
        scope["state"] = self._state.copy()
        path = scope.get("path", "").removeprefix("/at/")
        interactive = scope.get("type") == "http" and path.lstrip("/") not in {"api/health", "health"}
        activity = begin_interactive_request() if interactive else None
        try:
            if scope.get("aoitalk.gateway_entry") == "direct":
                from src.security.handoff.browser import direct_scope, empty
                from src.security.handoff.protocol import Rejected

                try:
                    scope = direct_scope(scope, self.config.server)
                except Exception as error:
                    if scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                    else:
                        await empty(401 if isinstance(error, Rejected) else 503)(scope, receive, send)
                    return
            if scope.pop("aoitalk.navigation", False):
                from src.security.handoff import browser_navigation

                if self.config.server is None:
                    response = Response(status_code=403)
                else:
                    response = await browser_navigation(Request(scope, receive), self.config.server)
                await (response or Response(status_code=204))(scope, receive, send)
                return
            await self.config.app(scope, receive, send)
        except ClientDisconnect as exc:
            if not client_gone(scope, exc):
                raise
            # The operation may already have committed. Never send again.
            log.debug("応答完了前にHTTP接続が閉じられました")
        except OSError:
            raise
        except Exception as error:
            log.error("アプリケーション処理を完了できません (%s)", type(error).__name__)
            raise
        finally:
            end_interactive_request(activity)
            self._tasks.discard(task)

    async def _drain(self) -> None:
        if not self._tasks:
            return
        _, pending = await asyncio.wait(tuple(self._tasks), timeout=self.config.graceful_seconds)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def serve(self) -> None:
        cfg = self.config
        if self.should_exit:
            return
        if bool(cfg.ssl_certfile) != bool(cfg.ssl_keyfile):
            raise ValueError("Both TLS certificate and key are required")
        tls = (cfg.ssl_certfile, cfg.ssl_keyfile) if cfg.ssl_certfile else None
        listener = await native().bind_http(
            self._dispatch,
            cfg.app.operation_table(),
            {
                "api": _address(cfg.host, cfg.port),
                "web": cfg.frontend,
                # Axum verifies and serves this generation's Web releases directly.
                "web_generation": cfg.web_generation,
                "static_dir": cfg.static_dir,
                "prefix": cfg.prefix,
                "secret": cfg.secret,
                "tls": tls,
                "workspace": cfg.workspace,
            },
        )
        self._native = listener
        self.addresses = list(listener.addresses)
        try:
            if self.should_exit:
                return
            async with cfg.app.router.lifespan_context(cfg.app) as state:
                self._state = state or {}
                if self.should_exit:
                    return
                if cfg.before_listen is not None:
                    cfg.before_listen()
                    if self.should_exit:
                        return
                serving = listener.serve()
                self.started = True
                try:
                    await serving
                finally:
                    self.started = False
                    listener.shutdown(self.config.graceful_seconds)
                    await self._drain()
        finally:
            self._native = None
            listener.shutdown(self.config.graceful_seconds)
