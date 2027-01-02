"""Loopback side of the Firecrawl per-operation egress protocol.

The child probes POST /probe with the launcher token before reporting readiness.
It propagates X-AoiTalk-Egress-Operation from authenticated control requests to
every sender, including spawned crawl and batch workers. POST /authorize takes
the launcher token, operation, sender kind, method and full URL. Only HTTP 200
with an IP permits a send. The sender must dial that address at the URL's port,
preserve the URL authority for HTTP and TLS, and repeat authorization at each
redirect and browser request. Its reviewed crawler applies its own path matcher
before requesting a permit, including for redirects and browser resources. A SOCKS host/port check alone grants no permit.
The child must prevent other egress and strip control credentials from Chrome's
environment. No upstream build is supported until these obligations are verified.
"""

import asyncio
from contextlib import contextmanager, suppress
from contextvars import copy_context
from dataclasses import dataclass
from hmac import compare_digest
import ipaddress
import json
from secrets import token_hex
from typing import Awaitable, Callable

import h11

from .budgets import remaining
from .gateway import is_public_ip, validate_url
from .models import AcquisitionError, FailureReason

PROTOCOL = "aoitalk/1"
_KINDS = frozenset({"http_fetch", "http_redirect", "chrome_navigation", "chrome_subresource"})
_MAX_BODY = 16 * 1024
_REQUEST_TIMEOUT = 2.0


def _target(url):
    parts, origin = validate_url(url)
    # Keep the query, the exact path escaping and the spelling of an absolute DNS name.
    query = parts.query if "?" in url.split("#", 1)[0] else None
    return (origin, parts.hostname, parts.path or "/", query)


@dataclass(frozen=True)
class _Scope:
    permits: Callable[[str, str], bool]
    resolve: Callable[[str], Awaitable[str]]
    deadline: float | None


class FirecrawlEgressBridge:
    """Keep Firecrawl's scope credentials and request proofs local to the daemon lifetime."""

    def __init__(self):
        self.token = token_hex(32)
        self.probed = False
        self._scopes: dict[str, _Scope] = {}
        self._connections: set[asyncio.Task] = set()
        self._server: asyncio.Server | None = None
        self._closing = False

    async def start(self) -> dict[str, str]:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        return {"AOITALK_EGRESS_BRIDGE_URL": f"http://127.0.0.1:{port}",
                "AOITALK_EGRESS_BRIDGE_TOKEN": self.token}

    async def close(self):
        self._closing = True
        self._scopes.clear()
        if self._server is not None:
            self._server.close()
            for task in self._connections:
                task.cancel()
            await asyncio.gather(*self._connections, return_exceptions=True)
            await self._server.wait_closed()
            self._server = None

    @contextmanager
    def scope(self, kind, urls, authorize, deadline):
        remaining(deadline)
        if self._closing or self._server is None:
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "Firecrawl egress bridge is closed")
        seeds = frozenset(_target(url) for url in urls)
        if kind not in {"scrape", "batch", "map", "crawl"} or not seeds:
            raise AcquisitionError(FailureReason.POLICY_DENIED, "invalid Firecrawl egress scope")
        origins = frozenset(seed[:2] for seed in seeds)
        scope_id = token_hex(32)
        execution = copy_context()

        def permits(url, sender):
            target = _target(url)
            # A single rendered page may load same-origin resources. Main-frame
            # navigations and HTTP redirects still require an exact seed URL.
            if kind == "scrape" and sender == "chrome_subresource":
                return target[:2] in origins
            return target in seeds if kind in {"scrape", "batch"} else target[:2] in origins

        async def resolve(url):
            # Authority uses turn ContextVars, which a loopback request does not inherit.
            return await asyncio.create_task(authorize(url), context=execution.copy())

        self._scopes[scope_id] = _Scope(permits, resolve, deadline)
        try:
            yield scope_id
        finally:
            self.revoke(scope_id)

    def active(self, operation):
        scope = self._scopes.get(operation)
        if scope is None:
            return False
        try:
            remaining(scope.deadline)
        except TimeoutError:
            return False
        return True

    def revoke(self, operation):
        self._scopes.pop(operation, None)

    async def _decision(self, path, body):
        token = body.get("token")
        if self._closing or not isinstance(token, str) or not token.isascii() or not compare_digest(token, self.token):
            return None
        if path == b"/probe" and body.keys() == {"token"}:
            self.probed = True
            return {"protocol": PROTOCOL}
        if path != b"/authorize" or body.keys() != {"token", "operation", "kind", "method", "url"}:
            return None
        if any(not isinstance(value, str) for value in body.values()):
            return None
        operation = body["operation"]
        scope = self._scopes.get(operation)
        if scope is None or body["kind"] not in _KINDS or body["method"] not in {"GET", "HEAD"}:
            return None
        url = body["url"]
        try:
            if not scope.permits(url, body["kind"]):
                return None
            async with asyncio.timeout(remaining(scope.deadline)):
                address = ipaddress.ip_address(await scope.resolve(url))
            remaining(scope.deadline)
            if self._scopes.get(operation) is not scope:
                return None
            if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
                return None
            if not is_public_ip(address):
                return None
        except Exception:
            return None
        return {"ip": str(address)}

    async def _read_request(self, reader, conn):
        request = None
        body = bytearray()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await reader.read(4096))
            elif isinstance(event, h11.Request) and event.method == b"POST" and event.target in {b"/authorize", b"/probe"}:
                request = event
            elif isinstance(event, h11.Data) and request is not None:
                body.extend(event.data)
                if len(body) > _MAX_BODY:
                    return None
            elif isinstance(event, h11.EndOfMessage) and request is not None:
                value = json.loads(body)
                return await self._decision(request.target, value) if isinstance(value, dict) else None
            else:
                return None

    async def _accept(self, reader, writer):
        task = asyncio.current_task()
        if self._closing or len(self._connections) >= 64:
            writer.close()
            return
        self._connections.add(task)
        conn = h11.Connection(h11.SERVER, max_incomplete_event_size=4096)
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT):
                result = await self._read_request(reader, conn)
                body = json.dumps(result if result is not None else {}).encode("ascii")
                headers = [(b"content-type", b"application/json"), (b"connection", b"close"),
                           (b"content-length", str(len(body)).encode("ascii"))]
                writer.write(conn.send(h11.Response(status_code=200 if result is not None else 403, headers=headers)))
                writer.write(conn.send(h11.Data(data=body)))
                writer.write(conn.send(h11.EndOfMessage()))
                await writer.drain()
        except (ValueError, TimeoutError, OSError, RecursionError, h11.ProtocolError):
            pass  # The connection ends without a permit.
        finally:
            writer.close()
            try:
                with suppress(OSError):
                    await writer.wait_closed()
            finally:
                self._connections.discard(task)
