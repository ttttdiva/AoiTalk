"""仕事の試行の途中経過（担当の発言・ツール・思考・状態）の保存と読み出し。

保存先は ``agent_run_events``（``run_id`` = 試行の ``agent_runs.id``）。チャットの CLI 実行と同じ ``cli.*`` の
event_type を使い、payload に ``source = "job_transcript"`` と本文を持つ。

* 変換: 各 CLI backend の ``stream_line_events``（チャットの ``handle_stream_output_line`` と同じ正規化）で
  stdout の 1 行を出来事に変え、``TranscriptRecorder`` が保存用の形（長さの上限つき）にまとめる。
* 書き込み: ``TranscriptRecorder`` が 2 秒ごと・50 件ごとに束ね、エンジンの進捗の書き込み（リースが有効な間だけ）
  が ``append_events`` で保存する。1 試行 3,000 件を超えたら先頭 1,000 件と末尾 2,000 件を残し、間に「省略」を 1 件置く。
* 読み出し: ``transcript_items`` が API の 1 行ずつ（発言・コマンド・ツール・思考・状態）にする。保存していない古い
  試行は ``progress_json.output_tail`` を同じ変換にかける（``source = tail_only``）。
* 保持: 仕事が終わってから 90 日（途中経過）・30 日（渡した全文）。``prune_expired`` が消す。
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence

logger = logging.getLogger(__name__)

#: 保存の単位と上限（design.md §5.3）。
MESSAGE_LIMIT = 16 * 1024
THINKING_LIMIT = 4 * 1024
ARGS_LIMIT = 2 * 1024
RESULT_HEAD_LIMIT = 2 * 1024
RESULT_TAIL_LIMIT = 1024
STATUS_LIMIT = 512
FLUSH_SECONDS = 2.0
FLUSH_COUNT = 50


#: Shell 系のツール名（コマンドとして見せる物）。
_SHELL_TOOLS = {"bash", "powershell", "shell", "run_command", "command", "command_execution", "exec_command",
                "shell_command", "local_shell", "terminal", "run_shell_command"}
_COMMAND_KEYS = ("command", "CommandLine", "cmd", "commandLine", "script")
_TARGET_KEYS = ("file_path", "Path", "path", "AbsolutePath", "TargetFile", "filePath", "notebook_path", "pattern", "url", "query")


def _clip(value: Any, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "…"


def _head_tail(value: Any) -> tuple[str, str, int]:
    text = str(value or "")
    if len(text) <= RESULT_HEAD_LIMIT + RESULT_TAIL_LIMIT:
        return text, "", len(text)
    return text[:RESULT_HEAD_LIMIT], text[-RESULT_TAIL_LIMIT:], len(text)


def _clip_args(args: Any) -> dict[str, Any]:
    """引数を先頭 2KB に収める（文字列の値を順に削る）。"""
    if not isinstance(args, Mapping):
        return {}
    budget = ARGS_LIMIT
    result: dict[str, Any] = {}
    for key, value in list(args.items())[:32]:
        if budget <= 0:
            result["_truncated"] = True
            break
        if isinstance(value, (dict, list)):
            text = json.dumps(value, ensure_ascii=False, default=str)
            value = _clip(text, budget)
        elif isinstance(value, str):
            value = _clip(value, budget)
        elif not isinstance(value, (int, float, bool)) and value is not None:
            value = _clip(value, budget)
        result[str(key)[:64]] = value
        budget -= len(str(value))
    return result


_EXIT_CODE_RE = re.compile(r"(?i)(?:exited with code|exit code[:\s]*|終了コード)\s*(-?\d+)")


def _exit_code(result: Mapping[str, Any], output: str) -> int | None:
    value = result.get("exit_code")
    if isinstance(value, bool):
        value = None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    match = _EXIT_CODE_RE.search(output[:600] if output else "")
    return int(match.group(1)) if match else None


# --------------------------------------------------------------------------- #
# backend の出来事 → 保存用の 1 件
# --------------------------------------------------------------------------- #

def normalize_backend_event(event_type: str, data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """``stream_line_events`` が返した 1 件を保存用の形にする（トークン断片・内部の通知は ``None``）。"""
    data = dict(data or {})
    if event_type == "assistant_text":
        text = str(data.get("text") or "").strip()
        return {"kind": "message", "text": _clip(text, MESSAGE_LIMIT)} if text else None
    if event_type == "thinking":
        text = str(data.get("text") or "").strip()
        return {"kind": "thinking", "text": _clip(text, THINKING_LIMIT)} if text else None
    if event_type in {"tool_start", "tool_end"}:
        tool = str(data.get("tool") or "tool")[:120]
        args = data.get("tool_args") if isinstance(data.get("tool_args"), Mapping) else {}
        item: dict[str, Any] = {"kind": event_type, "tool": tool, "operation_id": str(data.get("operation_id") or "")[:200],
                                "args": _clip_args(args)}
        command = command_of(tool, args)
        if command:
            item["command"] = _clip(command, ARGS_LIMIT)
        target = target_of(args)
        if target:
            item["target"] = _clip(target, 512)
        if event_type == "tool_end":
            result = data.get("tool_result") if isinstance(data.get("tool_result"), Mapping) else {}
            output = result.get("output")
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False, default=str) if output not in (None, "") else ""
            error = result.get("error") or ""
            if not isinstance(error, str):
                error = json.dumps(error, ensure_ascii=False, default=str)
            head, tail, total = _head_tail(output or error)
            item.update({"ok": not bool(error), "result_head": head, "result_tail": tail, "result_chars": total})
            code = _exit_code(result, output)
            if code is not None:
                item["exit_code"] = code
                if code != 0:
                    item["ok"] = False
            duration = data.get("duration_ms")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                item["duration_ms"] = int(duration)
            if error:
                item["error"] = _clip(error, RESULT_HEAD_LIMIT)
        return item
    if event_type == "status_update":
        status = str(data.get("status") or "")
        lowered = status.lower()
        if lowered.endswith("text_delta") or not status:
            return None
        if any(marker in lowered for marker in ("error", "limit", "auth", "cancel", "quota", "denied", "warning")):
            text = str(data.get("message") or status)
            return {"kind": "status", "code": _clip(status, 64), "text": _clip(text, STATUS_LIMIT)}
        return None
    if event_type in {"permission_required", "input_required"}:
        label = "許可を待っています" if event_type == "permission_required" else "入力を待っています"
        return {"kind": "status", "code": event_type, "text": label}
    return None


def response_reasoning(response: Any) -> str:
    """API の応答に思考（要約を含む）が入っていれば返す。返さないモデルでは空文字。"""
    if not isinstance(response, Mapping):
        return ""
    parts: list[str] = []
    direct = response.get("reasoning_content")
    if isinstance(direct, str):
        parts.append(direct)
    elif isinstance(response.get("responses_items"), list):
        for item in response["responses_items"]:
            if isinstance(item, Mapping) and item.get("type") == "reasoning":
                parts.extend(str(row.get("text") or "") for row in item.get("summary") or () if isinstance(row, Mapping))
    elif isinstance(response.get("gemini_parts"), list):
        parts.extend(str(row.get("text") or "") for row in response["gemini_parts"]
                     if isinstance(row, Mapping) and row.get("thought") is True)
    text = "\n\n".join(part.strip() for part in parts if part.strip())
    return _clip(text, THINKING_LIMIT)


def _raw_status(line: str) -> dict[str, Any] | None:
    """backend が出来事にしない行のうち、人に見せる状態（使用上限の警告など）。"""
    if "rate_limit_event" not in line:
        return None
    try:
        event = json.loads(line)
    except (TypeError, ValueError):
        return None
    info = event.get("rate_limit_info") if isinstance(event, dict) else None
    if isinstance(info, dict) and str(info.get("status") or "").lower() not in {"", "allowed"}:
        return {"kind": "status", "code": "rate_limit_warning", "text": "使用上限に近づいています"}
    return None


class LineConverter:
    """CLI の stdout を 1 行ずつ出来事に変える（backend の ``stream_line_events`` を使う）。"""

    def __init__(self, backend: Any, *, clock: Callable[[], float] = time.time) -> None:
        self.backend = backend
        self.clock = clock
        self._buffer = ""
        self._started: dict[str, float] = {}

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        self._buffer += chunk
        lines = self._buffer.split("\n")
        self._buffer = lines.pop()
        items: list[dict[str, Any]] = []
        for line in lines:
            items.extend(self.line(line))
        return items

    def finish(self) -> list[dict[str, Any]]:
        rest, self._buffer = self._buffer, ""
        items = self.line(rest) if rest.strip() else []
        flush = getattr(self.backend, "flush_stream_events", None)
        if callable(flush):
            try:
                flushed = flush()
            except Exception:
                logger.debug("CLI stream flush failed", exc_info=True)
                flushed = []
            for event_type, data in flushed:
                item = normalize_backend_event(event_type, data)
                if item is not None:
                    items.append(item)
        return items

    def line(self, line: str) -> list[dict[str, Any]]:
        stripped = line.strip()
        if not stripped:
            return []
        items: list[dict[str, Any]] = []
        try:
            events = self.backend.stream_line_events(stripped)
        except Exception:
            logger.debug("CLI stream line could not be converted", exc_info=True)
            events = []
        now = self.clock()
        for event_type, data in events:
            item = normalize_backend_event(event_type, data)
            if item is None:
                continue
            key = item.get("operation_id") or item.get("tool") or ""
            if item["kind"] == "tool_start":
                self._started[key] = now
            elif item["kind"] == "tool_end" and "duration_ms" not in item and key in self._started:
                item["duration_ms"] = int((now - self._started.pop(key)) * 1000)
            items.append(item)
        status = _raw_status(stripped)
        if status:
            items.append(status)
        return items


# --------------------------------------------------------------------------- #
# 記録係（cli_base が持つ）
# --------------------------------------------------------------------------- #

@dataclass
class TranscriptRecorder:
    """CLI の出力から出来事を作り、2 秒ごと・50 件ごとに束ねて渡す。"""

    backend: Any | None
    clock: Callable[[], float] = time.monotonic
    wall_clock: Callable[[], float] = time.time
    flush_seconds: float = FLUSH_SECONDS
    flush_count: int = FLUSH_COUNT
    _pending: list[dict[str, Any]] = field(default_factory=list)
    _last_flush: float | None = None
    _messages: list[str] = field(default_factory=list)
    _converter: LineConverter | None = None

    def __post_init__(self) -> None:
        self._converter = LineConverter(self.backend, clock=self.wall_clock) if self.backend is not None else None
        self._last_flush = self.clock()

    def feed(self, chunk: str) -> None:
        if self._converter is None:
            return
        for item in self._converter.feed(chunk):
            self._add(item)

    def _add(self, item: dict[str, Any]) -> None:
        item.setdefault("at", datetime.utcfromtimestamp(self.wall_clock()).isoformat())
        if item["kind"] == "message":
            self._messages.append(item["text"])
        self._pending.append(item)

    def add_final(self, text: str | None) -> None:
        """最終の本文（backend が「最終回答」として保留する物）を発言として足す。"""
        if self._converter is not None:
            for item in self._converter.finish():
                self._add(item)
        value = str(text or "").strip()
        if value and (not self._messages or self._messages[-1].strip() != _clip(value, MESSAGE_LIMIT).strip()):
            self._add({"kind": "message", "text": _clip(value, MESSAGE_LIMIT), "final": True})

    def take(self, *, force: bool = False) -> tuple[dict[str, Any], ...]:
        if not self._pending:
            return ()
        now = self.clock()
        if not force and len(self._pending) < self.flush_count and now - (self._last_flush or now) < self.flush_seconds:
            return ()
        batch, self._pending = tuple(self._pending), []
        self._last_flush = now
        return batch


# --------------------------------------------------------------------------- #
# 保存（エンジンの進捗の書き込みから呼ぶ）
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# 読み出し（API の 1 行ずつ）
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# 保持期間
# --------------------------------------------------------------------------- #


def prompt_manifest(sections: Sequence[tuple[str, str]], *, trimmed: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """渡した全文の構成の目録（区分名とバイト数、削った区分）。"""
    manifest = {"sections": [{"name": name, "bytes": len(str(text or "").encode("utf-8"))}
                             for name, text in sections if str(text or "").strip()]}
    manifest["total_bytes"] = sum(item["bytes"] for item in manifest["sections"])
    if trimmed:
        manifest["trimmed"] = {key: trimmed[key] for key in ("prompt_bytes", "prompt_original_bytes") if key in trimmed}
    return manifest


_LAST_PRUNE_AT: float = 0.0


def command_of(tool: str, args: Mapping[str, Any] | None) -> str | None:
    """シェル系ツールの実行コマンド（無ければ None）。"""
    args = args or {}
    for key in _COMMAND_KEYS:
        value = args.get(key)
        if isinstance(value, list):
            value = " ".join(str(part) for part in value)
        if isinstance(value, str) and value.strip():
            return value
    if str(tool or "").strip().lower() in _SHELL_TOOLS:
        return None
    return None


def target_of(args: Mapping[str, Any] | None) -> str | None:
    args = args or {}
    for key in _TARGET_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None
