"""Minimal bounded HTTP/1.1 client on ``http.client`` (no redirects, no proxy, no cookies)."""

from __future__ import annotations

import http.client
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urlsplit


class HttpError(Exception):
    """``kind``: timeout|refused|reset|too_large|other. ``phase``: connect|send|read."""

    def __init__(self, kind: str, phase: str) -> None:
        super().__init__(f"{phase}:{kind}")
        self.kind = kind
        self.phase = phase


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 12.0,
    connect_timeout: float | None = None,
    max_bytes: int = 2_000_000,
) -> Response:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HttpError("other", "connect")
    deadline = time.monotonic() + timeout
    port = parts.port or (443 if parts.scheme == "https" else 80)
    connect_limit = min(connect_timeout if connect_timeout else timeout, timeout)
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname, port, timeout=connect_limit, context=ssl.create_default_context()
        )
    else:
        conn = http.client.HTTPConnection(parts.hostname, port, timeout=connect_limit)
    phase = "connect"
    try:
        sock = _connect(parts.hostname, port, min(deadline, time.monotonic() + connect_limit))
        if parts.scheme == "https":
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parts.hostname)
        conn.sock = sock
        phase = "send"
        _arm(conn, deadline)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        merged = {"Accept": "application/json", "Accept-Encoding": "identity", "Connection": "close"}
        merged.update(headers or {})
        if body is not None:
            merged.setdefault("Content-Type", "application/json")
        conn.request(method, target, body=body, headers=merged)
        phase = "read"
        _arm(conn, deadline)
        response = conn.getresponse()
        chunks = bytearray()
        while True:
            _arm(conn, deadline)
            chunk = response.read(65_536)
            if not chunk:
                break
            chunks.extend(chunk)
            if len(chunks) > max_bytes:
                raise HttpError("too_large", "read")
        return Response(response.status, {k.lower(): v for k, v in response.getheaders()}, bytes(chunks))
    except HttpError:
        raise
    except (TimeoutError, socket.timeout):
        raise HttpError("timeout", phase) from None
    except ConnectionRefusedError:
        raise HttpError("refused", phase) from None
    except (ConnectionError, http.client.HTTPException):
        raise HttpError("reset", phase) from None
    except (OSError, ssl.SSLError, ValueError):
        raise HttpError("other", phase) from None
    finally:
        conn.close()


def _connect(host: str, port: int, deadline: float) -> socket.socket:
    """Connect within ``deadline`` over all addresses, IPv4 first.

    ``socket.create_connection`` gives every address the full timeout, so one
    unroutable IPv6 address would double the caller's budget.
    """
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    infos.sort(key=lambda info: info[0] != socket.AF_INET)
    last: BaseException = TimeoutError()
    for index, (family, kind, proto, _name, address) in enumerate(infos):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # Leave a share of the budget for the addresses still to try.
        share = remaining if index == len(infos) - 1 else max(0.25, remaining / 2)
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(remaining, share))
            sock.connect(address)
            return sock
        except OSError as exc:
            sock.close()
            last = exc
    raise last


def _arm(conn: http.client.HTTPConnection, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    if conn.sock is not None:
        conn.sock.settimeout(remaining)
