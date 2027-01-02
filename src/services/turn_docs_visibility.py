"""Canonical Docs node identities returned during one authenticated turn.

Only the node IDs are retained.  A missing message identity fails closed;
session identity alone is not sufficient to distinguish consecutive turns.
"""
from __future__ import annotations

import threading
import time
import re
from collections import OrderedDict
from typing import Any, Iterable

_TTL_SECONDS = 6 * 60 * 60
_MAX_SCOPES = 512
_MAX_IDS_PER_SCOPE = 500
_lock = threading.Lock()
_seen: "OrderedDict[tuple[str, str, str], tuple[float, dict[str, None]]]" = OrderedDict()


def _scope(turn: Any) -> tuple[str, str, str] | None:
    user = str(getattr(turn, "user_id", "") or "").strip().casefold()
    session = str(getattr(turn, "session_id", "") or "").strip().casefold()
    message = str(getattr(turn, "message_id", "") or getattr(turn, "client_message_id", "") or "").strip().casefold()
    return (user, session, message) if user and message else None


def _current(turn: Any) -> Any:
    if turn is not None:
        return turn
    from .turn_context import get_turn_context
    return get_turn_context()


def note_docs_seen(node_ids: Iterable[Any], *, turn: Any = None) -> None:
    scope = _scope(_current(turn))
    ids = [str(item).strip().casefold() for item in node_ids if str(item or "").strip()]
    if scope is None or not ids:
        return
    now = time.monotonic()
    with _lock:
        for key in [key for key, (expires, _) in _seen.items() if expires <= now]:
            del _seen[key]
        _, bucket = _seen.pop(scope, (0.0, {}))
        for item in ids:
            bucket.pop(item, None)
            bucket[item] = None
        while len(bucket) > _MAX_IDS_PER_SCOPE:
            bucket.pop(next(iter(bucket)))
        _seen[scope] = (now + _TTL_SECONDS, bucket)
        while len(_seen) > _MAX_SCOPES:
            _seen.popitem(last=False)


def docs_seen(node_id: Any, *, turn: Any = None) -> bool:
    scope = _scope(_current(turn))
    identifier = str(node_id or "").strip().casefold()
    if scope is None or not identifier:
        return False
    with _lock:
        entry = _seen.get(scope)
        return bool(entry and entry[0] > time.monotonic() and identifier in entry[1])


def resolve_seen_docs_id(value: Any, *, turn: Any = None) -> str | None:
    """Resolve a UUID or at least eight hex prefix characters within this turn."""
    scope = _scope(_current(turn))
    raw = str(value or "").strip().casefold()
    if scope is None or not re.fullmatch(r"[0-9a-f-]{8,36}", raw):
        return None
    prefix = raw.replace("-", "")
    if not 8 <= len(prefix) <= 32:
        return None
    with _lock:
        entry = _seen.get(scope)
        if not entry or entry[0] <= time.monotonic():
            return None
        matches = [identifier for identifier in entry[1]
                   if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", identifier)
                   and identifier.replace("-", "").startswith(prefix)]
        return matches[0] if len(matches) == 1 else None


def resolve_seen_docs_id(reference: Any, *, turn: Any = None) -> str | None:
    """Resolve only an unambiguous UUID prefix among this turn's returned nodes."""
    from uuid import UUID

    prefix = str(reference or "").strip().casefold()
    if len(prefix) < 8 or any(char not in "0123456789abcdef-" for char in prefix):
        return None
    scope = _scope(_current(turn))
    if scope is None:
        return None
    with _lock:
        entry = _seen.get(scope)
        if not entry or entry[0] <= time.monotonic():
            return None
        matches = [identifier for identifier in entry[1] if identifier.startswith(prefix)]
    if len(matches) != 1:
        return None
    try:
        return str(UUID(matches[0]))
    except ValueError:
        return None


def projection_node_ids(payload: Any) -> list[str]:
    """Extract node identities from server-produced read projections only.

    Inspect known record and segment fields, never arbitrary content, links,
    references or user-authored fields that may contain node-shaped data.
    """
    if not isinstance(payload, dict):
        return []
    ids = []
    for segment in payload.get("segments", ()):
        if isinstance(segment, dict) and segment.get("node_id"):
            ids.append(str(segment["node_id"]))
    for record in payload.get("records", ()):
        ids.extend(projection_node_ids(record))
    for evidence in payload.get("evidence", ()):
        if isinstance(evidence, dict):
            ids.extend(projection_node_ids(evidence.get("hit")))
            ids.extend(projection_node_ids(evidence.get("page")))
    return ids


def rendered_search_node_ids(nodes: Iterable[Any], rendered: str) -> list[str]:
    """Identify only unambiguously rendered canonical search rows."""
    lines = set(str(rendered).splitlines())
    matches: dict[str, list[str]] = {}
    for node in nodes:
        identifier = str(getattr(node, "id", "") or "")
        title = str(getattr(node, "title", "") or "")
        prefix = identifier[:8]
        if prefix and any(line.startswith(f"{prefix} | {title}") for line in lines):
            matches.setdefault(prefix.casefold(), []).append(identifier)
    return [values[0] for values in matches.values() if len(values) == 1]


def forget_all() -> None:
    with _lock:
        _seen.clear()
