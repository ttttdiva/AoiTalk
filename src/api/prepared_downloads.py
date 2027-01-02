"""Built downloads kept briefly for chunked (Range) delivery.

The managed-network route to the browser can cut one large response after a
few hundred KB, so the page first asks the server to build the payload and
keep it under a ticket, then fetches it in ranges and retries each range
smaller instead of losing the whole transfer. Tickets are bound to one user
and one scope, expire, and are dropped by the page when done. Only temporary
payloads are deleted; a prepared regular file is never removed.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

TTL_SECONDS = 30 * 60
_tickets: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def _remove(entry: dict[str, Any]) -> None:
    if not entry["temporary"]:
        return
    try:
        entry["path"].unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("一時ダウンロードを削除できませんでした (%s): %s", entry["path"], exc)


def register(
    *,
    user_id: Any,
    scope: str,
    path: Path,
    filename: str,
    mime_type: str = "application/zip",
    temporary: bool = True,
) -> dict[str, Any]:
    now = time.monotonic()
    with _lock:
        expired = [key for key, entry in _tickets.items() if entry["expires"] <= now]
        stale = [_tickets.pop(key) for key in expired]
        ticket = secrets.token_urlsafe(32)
        _tickets[ticket] = {
            "user_id": str(user_id),
            "scope": scope,
            "path": Path(path),
            "filename": filename,
            "mime_type": mime_type,
            "temporary": temporary,
            "expires": now + TTL_SECONDS,
        }
    for entry in stale:
        _remove(entry)
    return {
        "ticket": ticket,
        "filename": filename,
        "size": Path(path).stat().st_size,
    }


def lookup(ticket: str, *, user_id: Any, scope: str) -> dict[str, Any] | None:
    stale = None
    with _lock:
        entry = _tickets.get(ticket)
        if entry is not None and entry["expires"] <= time.monotonic():
            stale = _tickets.pop(ticket)
            entry = None
    if stale is not None:
        _remove(stale)
        return None
    if entry is None or entry["user_id"] != str(user_id) or entry["scope"] != scope:
        return None
    return entry


def drop(ticket: str, *, user_id: Any, scope: str) -> bool:
    if lookup(ticket, user_id=user_id, scope=scope) is None:
        return False
    with _lock:
        entry = _tickets.pop(ticket, None)
    if entry is not None:
        _remove(entry)
    return entry is not None
