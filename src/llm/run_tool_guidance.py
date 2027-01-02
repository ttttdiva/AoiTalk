"""Small, bounded per-run record used to guide repeated tool calls."""
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import json
import threading
from typing import Any, Mapping

SEARCH_TOOLS = frozenset({"docs_search", "media_search", "bm25_search", "search_task_candidates", "search_past_chats", "semantic_memory_search", "knowledge_search", "search_files"})
BUDGET_NOTICE_AT = (6, 2)
READ_TOOLS = frozenset({"docs_read", "media_read"})

@dataclass
class _State:
    reads: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    failures: int = 0
    mutations: list[str] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    notices_sent: set[str] = field(default_factory=set)

_states: OrderedDict[str, _State] = OrderedDict()
_lock = threading.Lock()

def _run_id() -> str | None:
    from ..services.agent_run_service import get_current_agent_run_id
    return get_current_agent_run_id()

def _state(run_id: str) -> _State:
    if run_id not in _states:
        _states[run_id] = _State()
        if len(_states) > 512:
            _states.popitem(last=False)
    return _states[run_id]

def _object(result: Any) -> Any:
    if isinstance(result, str):
        try:
            return json.loads(result)
        except (ValueError, TypeError):
            return None
    return result

def _walk(value: Any):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key, child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)

def _digest(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()

def after_tool(tool_name: str, arguments: Mapping, result: Any, *, succeeded: bool, side_effect: str | None) -> Any:
    run_id = _run_id()
    if not run_id:
        return result
    try:
        obj = _object(result)
        notices: dict[str, Any] = {}
        from .agent_run_budget import peek_agent_run_budget
        ledger = peek_agent_run_budget(run_id)
        usage = ledger.usage_state() if ledger else None
        with _lock:
            state = _state(run_id)
            state.counts[tool_name] = state.counts.get(tool_name, 0) + 1
            failed = not succeeded or (isinstance(obj, dict) and (any(obj.get(k) is False for k in ("accepted", "executed", "success")) or bool(obj.get("error_code") or obj.get("reason_code"))))
            if failed:
                state.failures += 1
            if tool_name in READ_TOOLS:
                key, digest = _digest(arguments), _digest(result)
                if state.reads.get(key) == digest:
                    notices["already_read"] = "この実行で、同じ対象を同じ引数で既に読んでいます（内容は変わっていません）。読み直さずに、次へ進んでください。"
                state.reads[key] = digest
            if tool_name in READ_TOOLS or tool_name in SEARCH_TOOLS:
                if isinstance(obj, dict):
                    place = next((v[:40] for k, v in _walk(obj) if k in {"title", "root_title", "name"} and isinstance(v, str) and v), None)
                    if place and place not in state.places and len(state.places) < 5:
                        state.places.append(place)
            if succeeded and side_effect not in (None, "", "none", "read") and not (isinstance(obj, dict) and any(obj.get(k) is False for k in ("accepted", "executed", "success"))):
                if len(state.mutations) < 20:
                    state.mutations.append(tool_name)
            if usage is not None and isinstance(result, (dict, str)):
                remaining = max(0, int(usage["tool_call_limit"]) - int(usage["tool_call_count"]))
                for threshold in BUDGET_NOTICE_AT:
                    key = f"budget{threshold}"
                    if remaining <= threshold and key not in state.notices_sent:
                        if usage.get("tool_progress_window"):
                            notices["budget_notice"] = (
                                "進捗を確認できない操作が続いています。既存の結果を活用し、別の手順を選んでください。"
                                "結果が不明な書き込みは再送せず、保存先を照合してください。"
                            )
                        else:
                            notices["budget_notice"] = f"この実行で使える道具の呼び出しは残り {remaining} 回です。書き込みが要る依頼なら、いま書き込んでください。足りない場合は、ここまでに分かったことと、やり残しを答えてください。"
                        state.notices_sent.add(key)
                        break
        if not notices:
            return result
        if isinstance(result, dict):
            return {**result, **notices}
        if isinstance(result, str):
            if isinstance(obj, dict):
                return json.dumps({**obj, **notices}, ensure_ascii=False)
            return result + "".join(f"\n\n[{key}] {value}" for key, value in notices.items())
    except Exception:
        return result
    return result

def stop_summary(run_id: str | None) -> str | None:
    if not run_id:
        return None
    from .agent_run_budget import peek_agent_run_budget
    ledger = peek_agent_run_budget(run_id)
    if ledger is None:
        return None
    usage = ledger.usage_state()
    limit = usage["tool_call_limit"]
    with _lock:
        state = _states.get(run_id)
        if state is None:
            state = _State()
        reads = sum(state.counts.get(name, 0) for name in READ_TOOLS)
        searches = sum(state.counts.get(name, 0) for name in SEARCH_TOOLS)
        missing = max(0, int(usage["tool_call_count"]) - sum(state.counts.values()))
        other = sum(state.counts.values()) - searches - reads + missing
        other_text = f"、そのほか {other} 回"
        failures = state.failures + missing
        if usage.get("tool_progress_window"):
            return (
                "新しい実行結果を確認できないまま継続枠を使い切りました。"
                f"検索 {searches} 回、読み取り {reads} 回、その他の呼び出し {other} 回を受け付けました。"
                "再開時は完了済みの手順を省き、結果が不明な操作は保存先を照合してから進めてください。"
            )
        failure_text = f"、うち失敗・実行しなかったもの {failures} 回" if failures else ""
        changes = "次の書き込みを行いました: " + "、".join(state.mutations) + "。" if state.mutations else "行っていません。"
        places = "・見つかった場所: " + "、".join(state.places) + "。\n" if state.places else ""
        return f"道具の呼び出しの上限（{limit} 回）に達したため、ここで止めました。\n・行ったこと: 検索 {searches} 回、読み取り {reads} 回{other_text}{failure_text}。\n・変更: {changes}\n{places}続けるには「続けて」と送ってください。書き込み先が決まっている場合は、場所を添えて送ると確実です。"

def discard(run_id: str | None) -> None:
    with _lock:
        _states.pop(run_id, None)

def reset_for_tests() -> None:
    with _lock:
        _states.clear()
