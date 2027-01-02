from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
import math
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import tempfile
import time
from typing import Any

import httpx

from src.runtime_paths import HOME_ROOT
from src.security.claude_provider_credentials import (
    ClaudeProviderCredentialUnavailable,
    resolve_claude_oauth_token,
)

_LABELS = {
    "codex": "Codex",
    "claude_code": "Claude Code",
    # edition:personal begin personal-ai
    "claude_duet": "Claude Duet",
    # edition:personal end personal-ai
    "grok_build": "Grok Build",
    # edition:personal begin personal-ai
    "grok_bot": "Grok Bot",
    # edition:personal end personal-ai
    "antigravity": "Antigravity",
    # edition:personal begin personal-ai
    "gemini_web": "Gemini Web",
    "muse": "Muse",
    "gpt_dots": "GPT dots",
    # edition:personal end personal-ai
    "mistral_vibe": "Mistral Vibe",
    "mistral": "Mistral API",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _result(provider_id: str, status: str, source: str | None, message: str | None, windows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"id": provider_id, "label": _LABELS[provider_id], "status": status,
            "source": source, "observed_at": _now(), "detail_message": message,
            "windows": windows or []}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _window(key: str, label: str, percent: Any, resets: Any, duration: int | None = None) -> dict[str, Any]:
    value = _number(percent)
    if value is not None:
        value = min(100.0, max(0.0, value))
    if isinstance(resets, (int, float)) and not isinstance(resets, bool):
        try:
            resets = datetime.fromtimestamp(resets, timezone.utc).isoformat()
        except (ValueError, OSError, OverflowError):
            resets = None
    if not isinstance(resets, str):
        resets = None
    return {"key": key, "label": label, "used_percent": value, "used": value,
            "limit": 100.0 if value is not None else None,
            "remaining": 100.0 - value if value is not None else None,
            "unit": "percent", "resets_at": resets, "window_duration_seconds": duration, "note": None}


def _normalize_codex(result: dict[str, Any]) -> list[dict[str, Any]]:
    limits = result.get("rateLimits") or {}
    if not isinstance(limits, dict):
        return []
    windows = []
    for key in ("primary", "secondary"):
        raw = limits.get(key)
        if not isinstance(raw, dict):
            continue
        mins = _number(raw.get("windowDurationMins"))
        duration = int(mins * 60) if mins is not None and 0 < mins < 1_000_000 else None
        label = "5時間枠" if duration == 18000 else "週枠" if duration == 604800 else (f"{int(mins)}分枠" if duration else key)
        windows.append(_window(key, label, raw.get("usedPercent"), raw.get("resetsAt"), duration))
    return windows


def _codex_sync() -> dict[str, Any]:
    executable = shutil.which("codex.exe") or shutil.which("codex")
    if not executable:
        return _result("codex", "not_configured", "Codex app-server", "Codex CLI が見つかりません")
    if Path(executable).suffix.lower() in {".cmd", ".bat", ".ps1"}:
        return _result("codex", "unavailable", "Codex app-server", "Codex 実行ファイルが見つかりません")
    process = subprocess.Popen(
        [executable, "app-server"], cwd=HOME_ROOT,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    messages: queue.Queue[Any] = queue.Queue()
    def read() -> None:
        try:
            while True:
                line = process.stdout.readline(1024 * 1024 + 1)
                if not line or len(line) > 1024 * 1024:
                    break
                value = json.loads(line)
                if isinstance(value, dict):
                    messages.put(value)
        except (OSError, ValueError):
            pass
        finally:
            messages.put(None)
    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + 10
    try:
        def send(message: dict[str, Any]) -> None:
            process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            process.stdin.flush()
        def rpc(request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
            send({"id": request_id, "method": method, "params": params})
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                try:
                    response = messages.get(timeout=remaining)
                except queue.Empty:
                    raise TimeoutError() from None
                if response is None:
                    raise ValueError("Codex connection closed")
                if response.get("id") == request_id:
                    if "error" in response or not isinstance(response.get("result"), dict):
                        raise ValueError("Codex RPC failed")
                    return response["result"]
        rpc(1, "initialize", {"clientInfo": {"name": "aoitalk", "version": "1"}})
        send({"method": "initialized"})
        result = rpc(2, "account/rateLimits/read", {})
        windows = _normalize_codex(result)
        return _result("codex", "ok" if windows else "unavailable", "Codex app-server", None if windows else "利用枠の情報がありません", windows)
    finally:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
        process.stdin.close()
        process.stdout.close()


def _normalize_grok(payload: Any) -> list[dict[str, Any]]:
    # Only consume explicitly named percentage fields; unknown response shapes
    # are not interpreted as zero usage or passed through to clients.
    if not isinstance(payload, dict):
        return []
    raw_windows = payload.get("windows")
    if not isinstance(raw_windows, list):
        return []
    windows = []
    for index, raw in enumerate(raw_windows):
        if not isinstance(raw, dict):
            continue
        percent = _number(raw.get("usedPercent"))
        if percent is None or not 0 <= percent <= 100:
            continue
        # Remote names may contain account details; use fixed generic labels.
        duration = _number(raw.get("windowDurationMins"))
        seconds = int(duration * 60) if duration is not None and 0 < duration < 1_000_000 else None
        label = "5時間枠" if seconds == 18000 else "週枠" if seconds == 604800 else f"利用枠 {index + 1}"
        windows.append(_window(str(index), label, percent, raw.get("resetsAt"), seconds))
    return windows


def _grok_build_sync() -> dict[str, Any]:
    from src.llm.cli_backends.grok import last_usage_limit_at

    def add_detection(result: dict[str, Any]) -> dict[str, Any]:
        timestamp = last_usage_limit_at()
        if timestamp is not None:
            observed = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
            prior = result.get("detail_message") or ""
            result["detail_message"] = (prior + " " if prior else "") + f"枠超過を検知: {observed}（サーバー稼働中のみ保持）"
        return result

    executable = shutil.which("grok.exe") or shutil.which("grok")
    if not executable:
        return add_detection(_result("grok_build", "not_configured", "Grok CLI", "Grok CLI が見つかりません"))
    if Path(executable).suffix.lower() in {".cmd", ".bat", ".ps1"}:
        return add_detection(_result("grok_build", "unavailable", "Grok CLI", "Grok 実行ファイルが見つかりません"))
    try:
        completed = subprocess.run(
            [executable, "usage", "--json"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=False,
            cwd=HOME_ROOT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        if completed.returncode != 0 or len(completed.stdout) > 1024 * 1024:
            raise ValueError("unavailable")
        windows = _normalize_grok(json.loads(completed.stdout))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        windows = []
    source = "Grok CLI usage --json"
    # edition:personal begin personal-ai
    if not windows:
        from .grok_build_quota import read_usage_panel

        try:
            weekly = read_usage_panel(executable, HOME_ROOT)
        except (OSError, subprocess.SubprocessError):
            weekly = None
        if weekly:
            percent, resets = weekly
            windows = [_window("weekly", "週枠", percent, resets, 7 * 86400)]
            source = "Grok Build /usage"
    # edition:personal end personal-ai
    return add_detection(_result("grok_build", "ok" if windows else "unavailable", source,
                                 None if windows else "Grok Build の /usage から利用枠を取得できません", windows))


def _normalize_claude(payload: dict[str, Any]) -> list[dict[str, Any]]:
    labels = {"five_hour": ("5時間枠", 18000), "seven_day": ("週枠", 604800),
              "seven_day_opus": ("Opus 週枠", 604800), "seven_day_sonnet": ("Sonnet 週枠", 604800)}
    return [_window(key, label, raw.get("utilization"), raw.get("resets_at"), duration)
            for key, (label, duration) in labels.items()
            if isinstance((raw := payload.get(key)), dict)]


_claude_refresh_lock = threading.Lock()
_claude_refresh_last = float("-inf")


def _refresh_claude_native_login() -> bool:
    """Let the authenticated subscription CLI renew its expired access token.

    Do not invoke an API-key route, grant tools, persist a conversation or
    extract refresh credentials. A bounded request is only attempted after
    access-token expiration, and concurrent/failed polls are rate limited.
    """
    global _claude_refresh_last
    if os.name != "nt":
        return False
    with _claude_refresh_lock:
        now = time.monotonic()
        if now - _claude_refresh_last < 1800:
            return False
        _claude_refresh_last = now
        executable = shutil.which("claude")
        if not executable or Path(executable).suffix.lower() != ".exe":
            return False
        env = dict(os.environ)
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                    "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL",
                    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                    "CLAUDE_CODE_USE_FOUNDRY"):
            env.pop(key, None)
        root = HOME_ROOT / "temp"
        try:
            root.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="claude-usage-refresh-", dir=root) as cwd:
                common = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                auth = subprocess.run([executable, "auth", "status"], timeout=8, **common)
                state = json.loads(auth.stdout) if auth.returncode == 0 else {}
                if not (state.get("loggedIn") is True and state.get("authMethod") == "claude.ai"
                        and state.get("apiProvider") == "firstParty"
                        and state.get("subscriptionType") in {"pro", "max", "team", "enterprise"}):
                    return False
                # The native CLI owns OAuth renewal; never handle its refresh token.
                subprocess.run([executable, "--print", "--model", "sonnet", "--tools", "",
                                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                                "--setting-sources", "", "--no-session-persistence",
                                "--output-format", "json", "Reply with OK only."],
                               timeout=45, **common)
                # Renewal can succeed even if the provider's quota is exhausted.
                resolve_claude_oauth_token()
                return True
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError,
                ClaudeProviderCredentialUnavailable):
            return False


async def _claude() -> dict[str, Any]:
    try:
        token = await asyncio.to_thread(resolve_claude_oauth_token)
    except ClaudeProviderCredentialUnavailable as exc:
        # Expired access tokens do not mean the native CLI has logged out.
        if "access token is expired" not in str(exc):
            return _result("claude_code", "auth_required", "Claude Code OAuth", "Claude Code に再ログインしてください")
        await asyncio.to_thread(_refresh_claude_native_login)
        try:
            token = await asyncio.to_thread(resolve_claude_oauth_token)
        except ClaudeProviderCredentialUnavailable:
            return _result("claude_code", "unavailable", "Claude Code OAuth",
                           "利用枠の確認用アクセストークンを更新できませんでした")
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            response = await client.get("https://api.anthropic.com/api/oauth/usage", headers={
                "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"})
        if response.status_code in (401, 403):
            return _result("claude_code", "auth_required", "Claude Code OAuth", "Claude Code に再ログインしてください")
        response.raise_for_status()
        payload = response.json()
        windows = _normalize_claude(payload) if isinstance(payload, dict) else []
        return _result("claude_code", "ok" if windows else "unavailable", "Claude Code OAuth usage", None if windows else "利用枠の情報がありません", windows)
    except (httpx.HTTPError, ValueError):
        return _result("claude_code", "error", "Claude Code OAuth usage", "利用枠を取得できませんでした")


async def fetch_provider(provider_id: str, *, config: Any = None) -> dict[str, Any]:
    if provider_id in {"mistral", "mistral_vibe"}:
        from ..llm.mistral_subscription import configured_key
        from .mistral_quota import SOURCE, fetch_usage, usage_window
        key = configured_key(config)
        if not key:
            return _result(provider_id, "not_configured", SOURCE, "Mistral API key not configured")
        try:
            observation = await fetch_usage(key)
            window = usage_window(observation, "vibe" if provider_id == "mistral_vibe" else "api")
        except Exception:
            return _result(provider_id, "error", SOURCE, "Mistral usage observation unavailable")
        if window is None:
            return _result(provider_id, "unavailable", SOURCE, "No recognized included allowance")
        return _result(provider_id, "ok", SOURCE, None, [window])
    if provider_id == "codex":
        return await asyncio.to_thread(_codex_sync)
    # edition:personal begin personal-ai
    if provider_id == "claude_duet":
        from .claude_duet_transport import fetch_usage
        return await fetch_usage(config)
    # edition:personal end personal-ai
    if provider_id == "claude_code":
        return await _claude()
    # edition:personal begin personal-ai
    if provider_id == "grok_bot":
        from .grok_bot_quota import collect_grok_bot_quota
        observation = await collect_grok_bot_quota()
        if observation["status"] in {"auth_required", "not_configured"}:
            from .provider_quota_browser import fetch_browser_usage
            return await fetch_browser_usage(provider_id)
        return observation
    # edition:personal end personal-ai
    if provider_id == "grok_build":
        return await asyncio.to_thread(_grok_build_sync)
    # edition:personal begin personal-ai
    if provider_id == "gemini_web":
        from .provider_quota_browser import fetch_gemini_web_usage
        return await fetch_gemini_web_usage(config)
    # edition:personal end personal-ai
    if provider_id == "antigravity":
        from .antigravity_usage import fetch_antigravity_usage
        return await fetch_antigravity_usage()
    # edition:personal begin personal-ai
    if provider_id == "muse":
        from .provider_quota_browser import fetch_browser_usage
        return await fetch_browser_usage(provider_id)
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    if provider_id == "gpt_dots":
        from .provider_quota_browser import fetch_dots_usage
        return await fetch_dots_usage(config)
    # edition:personal end personal-ai
    raise ValueError("unknown provider")
