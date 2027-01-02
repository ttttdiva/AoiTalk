"""Local, bounded access to EventMonitor's version 1 roster CLI."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path


class EventMonitorRosterError(Exception):
    def __init__(self, code: str, message: str, status_code: int):
        super().__init__(message)
        self.code, self.message, self.status_code = code, message, status_code


_ARGUMENTS = {
    "status": set(), "search": {"query", "platform", "monitored", "limit", "offset"},
    "get_account": {"account_id"}, "get_identity": {"identity_id"},
    "unresolved": {"limit", "offset"}, "changes": {"since", "limit"},
    "operation_status": {"operation_id"},
    "upsert_note": {"operation_id", "account_id", "expected_revision", "text", "url", "quote", "note_id", "source_date", "state"},
    "rename_identity": {"operation_id", "identity_id", "expected_revision", "display_name"},
    "link_account": {"operation_id", "account_id", "target_id", "expected_revision", "target_revision", "quote", "url", "kind", "resolve_relation_id"},
    "unlink_account": {"operation_id", "account_id", "expected_revision", "display_name"},
    "reject_relation": {"operation_id", "relation_id", "expected_revision"},
    "adopt_csv_name": {"operation_id", "identity_id", "expected_revision", "display_name"},
}
_MUTATIONS = { "upsert_note", "rename_identity", "link_account", "unlink_account", "reject_relation", "adopt_csv_name"}
_MAX_REQUEST = 1_000_000
_MAX_RESPONSE = 4_000_000
_TIMEOUT_SECONDS = 30


def _error(code: str) -> EventMonitorRosterError:
    messages = {
        "disabled": ("EventMonitor 名簿連携は無効です。", 503),
        "unavailable": ("EventMonitor 名簿を利用できません。", 503),
        "invalid_request": ("名簿リクエストが不正です。", 400),
        "conflict": ("名簿が更新されています。再取得してください。", 409),
        "not_found": ("対象が見つかりません。", 404),
        "unknown_outcome": ("更新結果を確認できません。操作状態を確認してください。", 503),
        "instance_mismatch": ("EventMonitor のインスタンスが変更されています。", 409),
    }
    message, status = messages[code]
    return EventMonitorRosterError(code, message, status)


def _location() -> tuple[Path, Path]:
    if os.environ.get("EVENT_MONITOR_ROSTER_ENABLED", "").lower() not in {"1", "true", "yes", "on"}:
        raise _error("disabled")
    raw = os.environ.get("EVENT_MONITOR_PATH", "")
    root = Path(raw)
    if not raw or not root.is_absolute():
        raise _error("unavailable")
    try:
        root = root.resolve(strict=True)
        python = (root / "venv" / "Scripts" / "python.exe").resolve(strict=True)
        cli = (root / "src" / "roster_cli.py").resolve(strict=True)
        if not root.is_dir() or not python.is_file() or not cli.is_file() or not python.is_relative_to(root) or not cli.is_relative_to(root):
            raise _error("unavailable")
    except (OSError, RuntimeError):
        raise _error("unavailable") from None
    return root, python


async def _invoke(root: Path, python: Path, action: str, args: dict) -> dict:
    mutation = action in _MUTATIONS
    try:
        payload = json.dumps({"schema_version": 1, "action": action, "args": args}, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise _error("invalid_request") from None
    if len(payload) > _MAX_REQUEST:
        raise _error("invalid_request")
    try:
        process = await asyncio.create_subprocess_exec(
            str(python), "-m", "src.roster_cli", "request", cwd=str(root),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, ValueError):
        raise _error("unavailable") from None
    try:
        async def exchange():
            process.stdin.write(payload)
            await process.stdin.drain()
            process.stdin.close()
            chunks = []
            size = 0
            while True:
                chunk = await process.stdout.read(min(65536, _MAX_RESPONSE + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > _MAX_RESPONSE:
                    raise ValueError("response too large")
            await process.wait()
            return b"".join(chunks)
        output = await asyncio.wait_for(exchange(), timeout=_TIMEOUT_SECONDS)
        response = json.loads(output.decode("utf-8"))
        if (not isinstance(response, dict) or response.get("schema_version") != 1
                or type(response.get("ok")) is not bool or set(response) != {"schema_version", "ok", "data", "error"}):
            raise ValueError("invalid response")
        if response["ok"]:
            if process.returncode != 0 or response["error"] is not None:
                raise ValueError("invalid success")
            return response["data"]
        if not isinstance(response["error"], dict):
            raise ValueError("invalid error")
        code = response["error"].get("code")
        if code not in {"invalid_request", "conflict", "not_found", "unavailable"} or process.returncode != {"invalid_request": 2, "conflict": 3, "not_found": 4, "unavailable": 1}[code]:
            raise ValueError("invalid error")
        raise _error("unknown_outcome" if mutation and code == "unavailable" else code)
    except EventMonitorRosterError:
        raise
    except (TimeoutError, OSError, ValueError, UnicodeError, json.JSONDecodeError):
        raise _error("unknown_outcome" if mutation else "unavailable") from None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def request_event_monitor_roster(action: str, args: dict, *, expected_instance_id: str | None = None) -> object:
    if not isinstance(action, str) or action not in _ARGUMENTS or not isinstance(args, dict) or not set(args).issubset(_ARGUMENTS[action]):
        raise _error("invalid_request")
    if action != "status" and expected_instance_id is None:
        raise _error("invalid_request")
    if expected_instance_id is not None and (not isinstance(expected_instance_id, str) or not expected_instance_id):
        raise _error("invalid_request")
    root, python = _location()
    if expected_instance_id is not None:
        status = await _invoke(root, python, "status", {})
        if not isinstance(status, dict) or status.get("instance_id") != expected_instance_id:
            raise _error("instance_mismatch")
        if action == "status":
            return status
    return await _invoke(root, python, action, args)
