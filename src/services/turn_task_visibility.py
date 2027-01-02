"""Tasks the server itself showed the user's chat (``search_task_candidates`` / ``list_tasks`` / ``create_task``).

The Agent authority guard refuses a ``task_id`` the turn has no explicit ``@`` reference for, and a Task outside the
chat's Project.  That made "search my Tasks, then read one" impossible: ``get_task`` on a search result was refused
in every chat.  A Task the user's own search / list returned is, by construction, one the user can access (the
service filtered it by their ACL), so *reading* it is allowed in the user's own chat -- the guard asks
``task_seen`` for read-only tools only.  Writes, Jobs, other Agents and ``strict_project_scope`` keep the old rule.

The record is the server's own (tools write it after the service returned rows); a model-supplied id never enters
it.  It is keyed by user and chat session (or the turn's message when there is no session), bounded and expiring.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Iterable, Optional

_TTL_SECONDS = 6 * 60 * 60
_MAX_SCOPES = 512
_MAX_IDS_PER_SCOPE = 500

_lock = threading.Lock()
_seen: "OrderedDict[tuple[str, str], tuple[float, dict[str, None]]]" = OrderedDict()
_turn_tasks: "OrderedDict[tuple[str, str, str], tuple[float, dict[str, None]]]" = OrderedDict()
_turn_projects: "OrderedDict[tuple[str, str, str], tuple[float, dict[str, None]]]" = OrderedDict()


def _turn_scope(turn: Any) -> Optional[tuple[str, str, str]]:
    user = str(getattr(turn, "user_id", "") or "").strip().casefold()
    session = str(getattr(turn, "session_id", "") or "").strip().casefold()
    message = str(getattr(turn, "message_id", "") or getattr(turn, "client_message_id", "") or "").strip().casefold()
    return (user, session, message) if user and session and message else None


def _note_turn_ids(store: Any, identifiers: Iterable[Any], turn: Any) -> None:
    scope = _turn_scope(_current(turn))
    ids = [str(item).strip().casefold() for item in identifiers if str(item or "").strip()]
    if not scope or not ids:
        return
    now = time.monotonic()
    with _lock:
        for key in [key for key, (expires, _) in store.items() if expires <= now]:
            del store[key]
        _, bucket = store.pop(scope, (0.0, {}))
        for identifier in ids:
            bucket.pop(identifier, None)
            bucket[identifier] = None
        while len(bucket) > _MAX_IDS_PER_SCOPE:
            bucket.pop(next(iter(bucket)))
        store[scope] = (now + _TTL_SECONDS, bucket)
        while len(store) > _MAX_SCOPES:
            store.popitem(last=False)


def _seen_in_turn(store: Any, identifier: Any, turn: Any) -> bool:
    scope = _turn_scope(_current(turn))
    key = str(identifier or "").strip().casefold()
    if not scope or not key:
        return False
    with _lock:
        entry = store.get(scope)
        return bool(entry and entry[0] > time.monotonic() and key in entry[1])


def note_tasks_seen_in_turn(task_ids: Iterable[Any], *, turn: Any = None) -> None:
    _note_turn_ids(_turn_tasks, task_ids, turn)


def note_projects_seen_in_turn(project_ids: Iterable[Any], *, turn: Any = None) -> None:
    _note_turn_ids(_turn_projects, project_ids, turn)


def task_seen_in_turn(task_id: Any, *, turn: Any = None) -> bool:
    return _seen_in_turn(_turn_tasks, task_id, turn)


def project_seen_in_turn(project_id: Any, *, turn: Any = None) -> bool:
    return _seen_in_turn(_turn_projects, project_id, turn)


def _scope(turn: Any) -> Optional[tuple[str, str]]:
    user = str(getattr(turn, "user_id", "") or "").strip().casefold()
    chat = str(
        getattr(turn, "session_id", "") or getattr(turn, "message_id", "") or getattr(turn, "client_message_id", "") or ""
    ).strip().casefold()
    return (user, chat) if user and chat else None


def _current(turn: Any) -> Any:
    if turn is not None:
        return turn
    from .turn_context import get_turn_context

    return get_turn_context()


def note_tasks_seen(task_ids: Iterable[Any], *, turn: Any = None) -> None:
    """Record Task ids a server-side Task tool just returned to this chat."""
    scope = _scope(_current(turn))
    ids = [str(item).strip().casefold() for item in task_ids if str(item or "").strip()]
    if scope is None or not ids:
        return
    now = time.monotonic()
    with _lock:
        for key in [k for k, (expires, _) in _seen.items() if expires <= now]:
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


def task_seen(task_id: Any, *, turn: Any = None) -> bool:
    """Did a server-side Task tool return ``task_id`` to this user's chat?"""
    scope = _scope(_current(turn))
    key = str(task_id or "").strip().casefold()
    if scope is None or not key:
        return False
    with _lock:
        entry = _seen.get(scope)
        return bool(entry and entry[0] > time.monotonic() and key in entry[1])


def task_ids_in(result: Any) -> list[str]:
    """Ids of the Task rows in a tool result (a list of rows, or a dict holding one)."""
    rows: Any = result
    if isinstance(result, dict):
        if result.get("id"):
            rows = [result]
        elif "tasks" in result or "recurring_waiting" in result:
            rows = [row for key in ("tasks", "recurring_waiting") for row in (result.get(key) if isinstance(result.get(key), list) else [])]
        else:
            rows = next((v for v in result.values() if isinstance(v, list)), [])
    return [str(row["id"]) for row in rows if isinstance(row, dict) and row.get("id")] if isinstance(rows, list) else []


def forget_all() -> None:
    """Test hook."""
    with _lock:
        _seen.clear()
        _turn_tasks.clear()
        _turn_projects.clear()
