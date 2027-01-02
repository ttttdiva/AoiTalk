"""外部の担当が使った道具の記録。引数と結果を要約し、秘密値は入れない。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

#: 保存する 1 件の上限（引数・結果の要約文字数）。
ARGS_CHARS = 400
RESULT_CHARS = 1200
#: 1 Attempt / 1 Step に残す記録の最大件数（操作の受領を優先）。
MAX_ATTEMPT_RECORDS = 40
#: モデルへ渡す文書の上限（記録が多いときは古いものから省く）。
DOCUMENT_CHARS = 14000
_RENDER_ARGS_CHARS = 300
_RENDER_RESULT_CHARS = 700
#: 作業記憶（dossier）の Step ごとの要約。
DOSSIER_RECORDS = 12
_DOSSIER_ARGS_CHARS = 100
_DOSSIER_RESULT_CHARS = 180

_STRING_VALUE_CHARS = 160

def _redact(value: Any) -> Any:
    """秘密値だけを伏せる（通常の作業データはそのまま）。失敗したら内容を残さない。"""
    try:
        from src.services.outbound_privacy_service import redact_secret_for_local_display
        return redact_secret_for_local_display(value)
    except Exception:  # noqa: BLE001 - 秘匿できないものは記録に入れない
        return "[秘匿のため省略]"


def _clip(text: str, limit: int) -> str:
    """長い文字列は先頭と末尾を残し、省略した文字数を示す。"""
    if len(text) <= limit:
        return text
    tail = max(0, limit // 4)
    head = limit - tail
    omitted = len(text) - head - tail
    return f"{text[:head]}…（{omitted}文字省略）…{text[len(text) - tail:] if tail else ''}"


def _shrink(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return _clip(value, _STRING_VALUE_CHARS)
    if depth >= 4:
        return _clip(str(value), _STRING_VALUE_CHARS)
    if isinstance(value, Mapping):
        return {str(key): _shrink(item, depth + 1) for key, item in list(value.items())[:24]}
    if isinstance(value, (list, tuple)):
        return [_shrink(item, depth + 1) for item in list(value)[:16]]
    return value


def summarize_args(args: Any) -> str:
    """引数の要約文。秘密値は伏せ、長い値は切り詰める。"""
    try:
        shrunk = _shrink(_redact(dict(args) if isinstance(args, Mapping) else args))
        text = json.dumps(shrunk, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = "[引数を要約できませんでした]"
    return _clip(text, ARGS_CHARS)


def summarize_result(result: Any) -> str:
    """結果の要約文。秘密値は伏せ、大きな結果は先頭と末尾だけ残す。"""
    try:
        if isinstance(result, (Mapping, list, tuple)):
            text = json.dumps(_redact(result), ensure_ascii=False, default=str)
        else:
            text = str(_redact(str(result)))
    except Exception:  # noqa: BLE001
        text = "[結果を要約できませんでした]"
    return _clip(text, RESULT_CHARS)


#: 抑止された重複呼び出しの注記（記録に残し、レビュー・要約が実行回数に数えないための目印）。
DEDUPLICATED_NOTE = "重複のため再実行していない（前の結果を再利用）"
#: 重複の抑止を結果の JSON で知らせるツール側のフラグ（reused、already_answered、create_task の duplicate_create_suppressed）。
_DEDUPLICATION_FLAGS = ("reused", "already_answered", "duplicate_create_suppressed", "deduplicated")


def is_deduplicated_result(result: Any) -> bool:
    """ツールの結果が「同じ呼び出しを再実行せず、前の結果を返した」ことを示しているか。"""
    value = result
    if isinstance(result, str):
        text = result.strip()
        if not text.startswith("{"):
            return False
        try:
            value = json.loads(text)
        except ValueError:
            return False
    return isinstance(value, Mapping) and any(value.get(flag) is True for flag in _DEDUPLICATION_FLAGS)


def result_succeeded(result: Any) -> bool:
    """Tool execution can return an explicit failure without raising."""
    if isinstance(result, str) and result.lstrip().startswith("{"):
        try:
            result = json.loads(result)
        except ValueError:
            return True
    return not isinstance(result, Mapping) or (
        result.get("success") is not False and result.get("exit_code", result.get("return_code", 0)) in (0, None)
    )


def browser_stop_facts(name: str, value: Any, *, executed: bool | None) -> dict[str, Any]:
    """Preserve the first-party browser's stop facts without archiving page contents."""
    if (name != "browser_agent" or executed is not True or not isinstance(value, Mapping)
            or value.get("success") is not False or value.get("status") != "failed"
            or value.get("reason") != "browser_step_budget_exceeded"):
        return {}
    metrics = value.get("metrics")
    steps = metrics.get("steps") if isinstance(metrics, Mapping) else None
    if type(steps) is not int or not 0 <= steps <= 10_000:
        return {}
    return {"browser_stop": {"code": "browser_step_budget_exceeded", "steps": steps}}


def make_record(seq: int, name: str, args: Any, *, ok: bool, result: Any = None, error: Any = None,
                executed: bool | None = True, side_effects: str | None = None, at: datetime | None = None) -> dict[str, Any]:
    """ツール呼び出し 1 件の記録。``executed`` が False のものは、実行していない呼び出し。

    None は実行されたか確定できないことを表す。

    ツールが重複を抑止して前の結果を返したとき（``is_deduplicated_result``）は、成功の記録に
    ``deduplicated: True`` と注記を付ける。実行回数には数えない。
    """
    if ok and not result_succeeded(result):
        ok, error = False, result
    moment = at or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    record: dict[str, Any] = {"n": int(seq), "tool": str(name)[:120], "args": summarize_args(args), "ok": bool(ok),
                              "at": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if executed is not True:
        record["executed"] = executed
    if side_effects is not None:
        record["side_effects"] = side_effects
    if ok:
        record["result"] = summarize_result(result)
        if executed and is_deduplicated_result(result):
            record["deduplicated"] = True
            record["note"] = DEDUPLICATED_NOTE
    else:
        record["error"] = summarize_result(error)
        record.update(browser_stop_facts(name, error, executed=executed))
        if isinstance(error, Mapping) and error.get("permission_outcome") in (
            "denied", "timeout", "unavailable"
        ):
            record["permission_outcome"] = error["permission_outcome"]
            seconds = error.get("permission_wait_seconds")
            if type(seconds) in (int, float) and 0 <= seconds < 86_400:
                record["permission_wait_seconds"] = seconds
    return record


def _handoff_priority(record: Mapping[str, Any]) -> int:
    """Protect effect receipts before the first copy of the bounded journal."""
    executed = record.get("executed", True)
    if executed is False:
        return 0
    effect = record.get("side_effects")
    # Explicit reads can have a call ID, target ID, or archived result too.
    # A lookup receipt cannot displace a known or possible mutation.
    receipt = effect != "none" and bool(record.get("operation_ids"))
    if (effect == "unknown" or record.get("record_kind") == "command_records_unavailable"
            or (executed is None and (effect == "possible" or receipt))):
        return 3
    if effect == "possible" or receipt:
        return 2
    return int(record.get("operation_status") == "outcome_unknown")


def limit_records(records: Sequence[Mapping[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep bounded operation evidence; prefer newer records within each class."""
    if limit <= 0:
        return []
    values = [dict(item) for item in records if isinstance(item, Mapping)]
    if len(values) <= limit:
        return values
    # Stable ordering selects the newest within a priority class; present the
    # survivors in source order, not grouped by side effect.
    priority_order = sorted(range(len(values)), key=lambda i: _handoff_priority(values[i]))
    return [values[i] for i in sorted(priority_order[-limit:])]


def _work_evidence(records: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [record for record in records if isinstance(record, Mapping)]


def _public_browser_stop(item: Mapping[str, Any]) -> dict[str, Any] | None:
    stop = item.get("browser_stop")
    if (item.get("tool") != "browser_agent" or item.get("ok") is not False
            or item.get("executed", True) is not True or not isinstance(stop, Mapping)
            or stop.get("code") != "browser_step_budget_exceeded"
            or type(stop.get("steps")) is not int or not 0 <= stop["steps"] <= 10_000):
        return None
    return {"code": "browser_step_budget_exceeded", "steps": stop["steps"]}


def compact(records: Sequence[Mapping[str, Any]], limit: int = DOSSIER_RECORDS, *,
            result_chars: int = _DOSSIER_RESULT_CHARS, args_chars: int = _DOSSIER_ARGS_CHARS) -> list[dict[str, Any]]:
    """作業記憶（dossier）へ入れる短い形。"""
    rows = []
    for item in limit_records(_work_evidence(records), limit):
        row = {"tool": item.get("tool"), "ok": bool(item.get("ok")), "args": _clip(str(item.get("args") or ""), args_chars)}
        body = item.get("result") if item.get("ok") else item.get("error")
        if body:
            row["result" if item.get("ok") else "error"] = _clip(str(body), result_chars)
        if "executed" in item and (item["executed"] is None or type(item["executed"]) is bool):
            row["executed"] = item["executed"]
        if item.get("side_effects") in ("none", "possible", "unknown"):
            row["side_effects"] = item["side_effects"]
        if item.get("record_kind"):
            row["record_kind"] = item["record_kind"]
        if item.get("deduplicated"):
            row["deduplicated"] = True
        for key in ("result_ref", "result_bytes", "operation_ids"):
            if key in item:
                row[key] = item[key]
        if (stop := _public_browser_stop(item)) is not None:
            row["browser_stop"] = stop
        rows.append(row)
    return rows


def _line(item: Mapping[str, Any]) -> str:
    if item.get("record_kind") == "command_records_unavailable" or item.get("tool") == "command_evidence":
        state = "コマンド記録なし（実行の有無は不明）"
    elif item.get("executed") is False:
        state = "未実行（利用できないツール）"
    elif item.get("deduplicated"):
        state = f"成功（{item.get('note') or DEDUPLICATED_NOTE}。実行回数には数えない）"
    else:
        state = "成功" if item.get("ok") else "失敗"
    when = f"（{item['at']}）" if item.get("at") else ""
    attempt = f" 試行{item['attempt']}" if item.get("attempt") is not None else ""
    lines = [f"- {item.get('tool')} → {state}{when}{attempt}"]
    if item.get("args"):
        lines.append(f"  引数: {_clip(str(item['args']), _RENDER_ARGS_CHARS)}")
    body = item.get("result") if item.get("ok") else item.get("error")
    if body:
        lines.append(f"  {'結果' if item.get('ok') else '内容'}: {_clip(str(body), _RENDER_RESULT_CHARS)}")
    if (stop := _public_browser_stop(item)) is not None:
        lines.append(f"  確定停止理由: browser_step_budget_exceeded / 操作数: {stop['steps']}")
    if item.get("result_ref"):
        lines.append(f"  保存済み結果: {item['result_ref']}")
    if item.get("operation_ids"):
        lines.append(f"  操作の証跡: {_clip(str(item['operation_ids']), _RENDER_RESULT_CHARS)}")
    return "\n".join(lines)


def render(groups: Sequence[tuple[str, Sequence[Mapping[str, Any]]]], limit: int = DOCUMENT_CHARS) -> str:
    """工程ごとの記録を、モデルが読む本文にする。上限を超えるときは古い記録から省く。"""
    blocks: list[tuple[str, list[str]]] = []
    for label, records in groups:
        blocks.append((label, [_line(item) for item in records if isinstance(item, Mapping)]))
    total = sum(len(label) + 4 + sum(len(line) + 1 for line in lines) for label, lines in blocks)
    omitted = 0
    while total > limit:
        # 最も古い記録（先頭の工程の先頭）から落とす。
        index = next((i for i, (_, lines) in enumerate(blocks) if lines), None)
        if index is None:
            break
        label, lines = blocks[index]
        total -= len(lines[0]) + 1
        del lines[0]
        omitted += 1
        if not lines:
            total -= len(label) + 4
    out = []
    if omitted:
        out.append(f"（古い記録 {omitted} 件は省略しました）")
    for label, lines in blocks:
        if lines:
            out.append(f"■ {label}")
            out.extend(lines)
    return "\n".join(out)


def unconfirmed_effect(record: Mapping[str, Any]) -> bool:
    """Whether an operation may have happened although nothing confirmed it."""
    kind, effects = record.get("record_kind"), record.get("side_effects")
    if record.get("executed") is False:
        return False
    unknown = kind == "command_records_unavailable" or effects == "unknown" or ("executed" in record and record["executed"] is None)
    return bool(unknown and (effects != "none" or record.get("operation_ids") or kind == "command_records_unavailable"))
