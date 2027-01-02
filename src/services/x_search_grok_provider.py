"""Grok Build and Bot adapters for public X search."""
from __future__ import annotations

import asyncio
import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import threading

from src.runtime_paths import HOME_ROOT
from src.services.turn_context import get_turn_context
from src.services.x_search_types import XSearchResult, grok_search_prompt, x_post_sources
from src.utils.subprocess_env import build_aoitalk_subprocess_env


def _result(text: str, max_results: int) -> XSearchResult:
    sources = x_post_sources(text, max_results)
    return XSearchResult(status="results" if sources else "uncited", summary=text, sources=sources)


def _failure(text: str) -> str:
    text = text.lower()
    if any(s in text for s in ("rate limit", "quota", "usage limit", "too many requests", "limit reached")):
        return "rate_limited"
    if any(s in text for s in ("not logged in", "unauthenticated", "authentication required", "grok login")):
        return "auth_required"
    return "unavailable"


def _parse_stream(raw: bytes, max_results: int) -> XSearchResult:
    chunks: list[str] = []
    successful_x_calls: set[str] = set()
    x_calls: set[str] = set()
    ended = False
    errors: list[str] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "text" and isinstance(event.get("data"), str):
            chunks.append(event["data"])
        elif kind == "tool_call":
            chunks.clear()  # discard progress before the last tool call
            if isinstance(event.get("rawInput"), dict) and event["rawInput"].get("variant") == "XSearch":
                x_calls.add(str(event.get("toolCallId") or ""))
        elif kind == "tool_call_update":
            output = event.get("rawOutput")
            if (str(event.get("toolCallId") or "") in x_calls and event.get("status") == "completed"
                    and isinstance(output, dict) and str(output.get("name", "")).startswith("x_")):
                successful_x_calls.add(str(event.get("toolCallId")))
        elif kind == "end":
            ended = event.get("stopReason") == "end_turn"
        elif kind in {"error", "failed"}:
            errors.append(str(event.get("message") or event.get("data") or ""))
    if errors:
        return XSearchResult(status=_failure(" ".join(errors)), detail="Grok Build の実行に失敗しました。")
    if not ended or not successful_x_calls:
        return XSearchResult(status="unavailable", detail="Grok Build の X 検索完了を確認できませんでした。")
    text = "".join(chunks).strip()
    if not text:
        return XSearchResult(status="unavailable", detail="Grok Build の最終回答がありません。")
    result = _result(text, max_results)
    return XSearchResult(status=result.status, summary=result.summary, sources=result.sources,
                         detail="投稿 URL は Grok の回答に記載されたもので、検索イベントから独立に照合できていません。")


async def search_grok_build(query: str, *, max_results: int, timeout_seconds: float, config, user_id=None, mode=None) -> XSearchResult:
    del config, user_id, mode
    executable = shutil.which(os.environ.get("GROK_BIN", "grok"))
    if not executable:
        return XSearchResult(status="unavailable", detail="Grok Build CLI が見つかりません。")
    root = HOME_ROOT / "temp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="x-search-build-", dir=root) as work:
        env = build_aoitalk_subprocess_env(
            inherit_keys=("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "GROK_HOME",
                          "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN"),
            extra_env={"TEMP": work, "TMP": work, "TMPDIR": work},
        )
        args = [executable, "--no-auto-update", "--cwd", work, "--output-format", "streaming-json",
                "--tools", "", "--deny", "*", "--no-subagents", "--no-memory",
                "--permission-mode", "dontAsk", "-p", grok_search_prompt(query, max_results)]
        try:
            proc = await asyncio.create_subprocess_exec(*args, cwd=work, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=max(1.0, timeout_seconds))
            except BaseException:
                if proc.returncode is None:
                    if os.name == "nt":
                        killer = await asyncio.create_subprocess_exec(
                            "taskkill", "/PID", str(proc.pid), "/T", "/F",
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        await killer.wait()
                    else:
                        proc.kill()
                    await proc.communicate()
                raise
        except asyncio.TimeoutError:
            return XSearchResult(status="timeout", detail="Grok Build の応答が時間内に完了しませんでした。")
        except OSError:
            return XSearchResult(status="unavailable", detail="Grok Build CLI を起動できませんでした。")
        if proc.returncode:
            return XSearchResult(status=_failure((stderr + stdout).decode("utf-8", errors="replace")), detail="Grok Build の実行に失敗しました。")
        return _parse_stream(stdout, max_results)


def _bot_identity(query: str, max_results: int):
    turn = get_turn_context()
    session = str(turn.session_id or "").strip()
    message = str(turn.client_message_id or turn.message_id or "").strip()
    if not session or not message:
        return None
    prompt = grok_search_prompt(query, max_results)
    identity = hashlib.sha256(
        json.dumps([session, message, prompt], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    # The service includes previous Chat turns when composing a new prompt.
    # Isolate each approved search, while preserving the scope for a replay.
    return "x-search-" + identity, "x-search-" + identity


def _bot_turn(query: str, max_results: int, config, user_id, identity, cancel_event: threading.Event):
    from src.services.grok_bot_chat_service import GrokBotChatService, resolve_grok_bot_chat_settings
    settings, _ = resolve_grok_bot_chat_settings(config)
    if settings is None or not user_id or settings.binding_for(str(user_id)) is None:
        return XSearchResult(status="unavailable", detail="Grok Bot の所有者設定を確認できません。")
    service = GrokBotChatService(settings)
    try:
        chat_id, turn_key = identity
        result = service.send_turn(
            str(user_id), chat_id, turn_key, grok_search_prompt(query, max_results), cancel_event=cancel_event,
        )
    finally:
        service.close()
    if result.state != "replied" or result.completion_status != "completed" or result.response_truncated:
        return XSearchResult(status="unavailable", detail="Grok Bot の完了返信を確認できませんでした。再送はしていません。")
    if not result.text.strip():
        return XSearchResult(status="unavailable", detail="Grok Bot の完了返信が空でした。")
    return _result(result.text, max_results)


async def search_grok_bot(query: str, *, max_results: int, timeout_seconds: float, config, user_id=None, mode=None) -> XSearchResult:
    del mode
    identity = _bot_identity(query, max_results)
    if identity is None:
        return XSearchResult(status="unavailable", detail="Grok Bot の再送照合に必要な会話・メッセージ ID がありません。")
    cancel_event = threading.Event()
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_bot_turn, query, max_results, config, user_id, identity, cancel_event),
            max(1.0, timeout_seconds),
        )
    except asyncio.TimeoutError:
        cancel_event.set()
        return XSearchResult(status="timeout", detail="Grok Bot の返信待ちが時間切れです。再送はしていません。")
    except asyncio.CancelledError:
        cancel_event.set()
        raise
    except Exception:
        return XSearchResult(status="unavailable", detail="Grok Bot を利用できませんでした。")
