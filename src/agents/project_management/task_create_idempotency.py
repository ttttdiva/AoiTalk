"""同一の実行内で同じ内容の create_task が繰り返されたときに Task を二重作成しない。

モデルが同じ create_task を（並列ツール呼び出しなどで）続けて 2 回呼ぶと、
同じ内容の Task が 2 件できる。同じ実行（Agent Run / Job Attempt / チャットターン）の中で、
内容が同一の呼び出しが再度来たら、新規作成せず先に作った Task を返す。
別の実行、または内容が違う呼び出しは従来どおり作成する。

登録は プロセス内の短期レジストリで行う。実行の識別子（Agent Run ID。Job Attempt では
Attempt ID）はプロセスをまたいで再利用されないため、再起動後の再試行（別 Attempt）が
前回の作成に影響されることはない。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterator
from contextlib import contextmanager

# 同一実行内の二重呼び出しを覆うだけでよいので、短い保持時間と小さな上限で足りる。
_ENTRY_TTL_SECONDS = 6 * 60 * 60
_MAX_ENTRIES = 2048


@dataclass(frozen=True)
class CreatedTaskRecord:
    task_id: str
    result: dict[str, Any]
    created_at: float


_registry_lock = threading.Lock()
_entries: "OrderedDict[tuple[str, str], CreatedTaskRecord]" = OrderedDict()
_scope_locks: dict[str, tuple[threading.Lock, float]] = {}


def current_scope_key(agent_run_id: str | None) -> str | None:
    """実行の識別子を返す。識別できないときは None（冪等化しない）。

    ``agent_run_id`` は呼び出し側が捕捉した現在の Agent Run ID（Job Attempt では Attempt ID）。
    """
    if agent_run_id:
        return f"run:{agent_run_id}"
    from ...services.turn_context import get_turn_context

    context = get_turn_context()
    if context.attempt_id:
        return f"attempt:{context.attempt_id}"
    # Agent Run を持たない通常チャットのターンは、そのターンのメッセージで区別する。
    turn_message = context.message_id or context.client_message_id
    if turn_message:
        return f"turn:{context.session_id or ''}:{turn_message}"
    return None


def _normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.split())


def _id_list(value: Any) -> list[str]:
    parts = (_normalize_text(item) for item in str(value or "").split(","))
    return sorted(part for part in parts if part)


def fingerprint(
    *,
    title: str,
    description: str,
    project_ref: str,
    parent_task_id: str | None,
    due_date: str,
    start_at: str,
    end_at: str,
    all_day: bool,
    auto_close_on_due: bool,
    priority: str,
    assignee_ids: str,
    tag_ids: str,
    tag_names: str,
    recurrence_rrule: str,
    recurrence_timezone: str,
    user_specified_fields: str,
) -> str:
    """create_task の引数の内容から、空白・全半角・列挙順に依存しない識別子を作る。"""
    canonical = {
        "title": _normalize_text(title),
        "description": _normalize_text(description),
        "project": _normalize_text(project_ref).casefold(),
        "parent_task_id": _normalize_text(parent_task_id).casefold(),
        "due_date": _normalize_text(due_date),
        "start_at": _normalize_text(start_at),
        "end_at": _normalize_text(end_at),
        "all_day": bool(all_day),
        "auto_close_on_due": bool(auto_close_on_due),
        "priority": _normalize_text(priority or "medium").casefold(),
        "assignee_ids": [item.casefold() for item in _id_list(assignee_ids)],
        "tag_ids": [item.casefold() for item in _id_list(tag_ids)],
        "tag_names": _id_list(tag_names),
        "recurrence_rrule": _normalize_text(recurrence_rrule),
        "recurrence_timezone": _normalize_text(recurrence_timezone),
        "user_specified_fields": [item.casefold() for item in _id_list(user_specified_fields)],
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _prune_locked(now: float) -> None:
    cutoff = now - _ENTRY_TTL_SECONDS
    for key in [key for key, record in _entries.items() if record.created_at < cutoff]:
        del _entries[key]
    while len(_entries) > _MAX_ENTRIES:
        _entries.popitem(last=False)
    live_scopes = {scope for scope, _ in _entries}
    for scope, (lock, used_at) in list(_scope_locks.items()):
        if scope not in live_scopes and used_at < cutoff and not lock.locked():
            del _scope_locks[scope]


@contextmanager
def scope_guard(scope: str) -> Iterator[None]:
    """同じ実行の create_task を直列化する（並列ツール呼び出しの競合を防ぐ）。"""
    with _registry_lock:
        lock, _ = _scope_locks.get(scope) or (threading.Lock(), 0.0)
        _scope_locks[scope] = (lock, time.monotonic())
    with lock:
        yield


def lookup(scope: str, digest: str) -> CreatedTaskRecord | None:
    with _registry_lock:
        return _entries.get((scope, digest))


def forget(scope: str, digest: str) -> None:
    with _registry_lock:
        _entries.pop((scope, digest), None)


def record(scope: str, digest: str, *, task_id: str, result: dict[str, Any]) -> None:
    now = time.monotonic()
    with _registry_lock:
        _entries[(scope, digest)] = CreatedTaskRecord(
            task_id=str(task_id), result=dict(result), created_at=now,
        )
        _entries.move_to_end((scope, digest))
        _prune_locked(now)


def reset_for_tests() -> None:
    with _registry_lock:
        _entries.clear()
        _scope_locks.clear()
