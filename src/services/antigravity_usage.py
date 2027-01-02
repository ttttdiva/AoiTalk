"""Read Antigravity's documented statusLine quota payload in a prompt-free session."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

_SOURCE = "Antigravity CLI statusLine"
_BUCKET = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\Z")


def _number(value):
    return (value if type(value) in (int, float) and math.isfinite(value) else None)


def _windows(quota, observed):
    from src.services.provider_usage_adapters import _window

    windows = []
    if not isinstance(quota, dict):
        return windows
    for key, raw in quota.items():
        if not isinstance(key, str) or not _BUCKET.fullmatch(key) or not isinstance(raw, dict):
            continue
        if raw.get("disabled"):
            continue
        fraction = _number(raw.get("remaining_fraction"))
        if fraction is None or not 0 <= fraction <= 1:
            # A remaining_amount has no documented unit or total on this interface.
            continue
        reset = None
        try:
            absolute = datetime.fromisoformat(raw.get("reset_time", "").replace("Z", "+00:00"))
            if absolute.tzinfo and absolute > observed:
                reset = absolute.astimezone(timezone.utc).isoformat()
        except (AttributeError, ValueError, TypeError, OverflowError):
            pass
        seconds = _number(raw.get("reset_in_seconds"))
        if reset is None and seconds is not None and 0 < seconds <= 366 * 86400:
            reset = (observed + timedelta(seconds=seconds)).isoformat()
        duration = 604800 if key.endswith("-weekly") else 18000 if key.endswith("-5h") else None
        windows.append(_window(key, key, round(100 * (1 - fraction), 6), reset, duration))
    return windows


def _capture_hook(destination):
    # Executed by agy. Account details, paths, titles and conversation data never go to disk.
    data = json.loads(sys.stdin.buffer.read(1024 * 1024))
    quota = data.get("quota")
    if not isinstance(quota, dict) or not quota:
        return
    fields = ("remaining_fraction", "reset_time", "reset_in_seconds", "disabled")
    kept = {key: {f: row[f] for f in fields if f in row}
            for key, row in quota.items() if isinstance(key, str) and _BUCKET.fullmatch(key)
            and isinstance(row, dict)}
    pending = destination.with_suffix(f".{os.getpid()}.tmp")
    pending.write_text(json.dumps(kept), encoding="utf-8")
    pending.replace(destination)


def detect_plan_from_models(models) -> str | None:
    """Infer Antigravity contract plan from the CLI's available model IDs.

    Confirmed behavior: free Antigravity exposes Helium and Hydrogen only (no Neon).
    """
    names = [str(m or "").strip().lower() for m in models if str(m or "").strip()]
    if not names:
        return None
    if any(re.fullmatch(r"gemini-4-neon-(?:low|medium|high|xhigh)", name) for name in names):
        return "paid"
    if any(re.fullmatch(r"gemini-(?:helium|4-hydrogen)-(?:low|medium|high|xhigh)", name) for name in names):
        return "free"
    return None


def _read_usage():
    from src.services.provider_usage_adapters import _result
    from src.services.quota_terminal import terminal_process

    executable = shutil.which("agy")
    if not executable:
        return _result("antigravity", "not_configured", _SOURCE, "Antigravity CLI が見つかりません")
    try:
        from src.services.agent_storage import agent_path

        owned = agent_path("internal", "antigravity-usage")
        owned.mkdir(parents=True, exist_ok=True)
        for left in owned.glob("capture-*"):
            shutil.rmtree(left, ignore_errors=True)
        # A process of the CLI can hold the folder a little longer than itself. That must not cost the reading.
        with tempfile.TemporaryDirectory(prefix="capture-", dir=owned, ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            destination = root / "quota.json"
            command = [sys.executable, str(Path(__file__).resolve()), str(destination)]
            hook = subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)
            settings = json.dumps({"statusLine": {"type": "command", "command": hook, "enabled": True}})
            with terminal_process([executable, "--settings", settings], cwd=root) as proc:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if destination.is_file():
                        try:
                            raw = json.loads(destination.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            raw = None
                        windows = _windows(raw, datetime.now(timezone.utc))
                        if windows:
                            return _result("antigravity", "ok", _SOURCE, None, windows)
                    if proc.poll() is not None:
                        break
                    time.sleep(.12)
    except (OSError, subprocess.SubprocessError):
        return _result("antigravity", "error", _SOURCE, "Antigravity CLI の使用量取得に失敗しました")
    return _result("antigravity", "unavailable", _SOURCE, "CLI から使用量が届きません。agy のログイン状態を確認してください")


def _detect_and_record_plan(observed_at):
    try:
        from src.jobs.provider_plans import record_plan
        from src.services.cli_account_models import account_models, refresh_account_models

        if not refresh_account_models("antigravity-cli"):
            return  # A cached list is not a fresh contract observation.
        model_ids = [m["id"] for m in account_models("antigravity-cli") or ()]
        if plan := detect_plan_from_models(model_ids):
            record_plan("antigravity", plan, source="agy-models", models=model_ids,
                        observed_at=datetime.fromisoformat(observed_at))
    except (OSError, ValueError):
        return


async def fetch_antigravity_usage():
    from src.jobs.provider_plans import is_free_plan

    result = await asyncio.to_thread(_read_usage)
    if result.get("status") == "ok":
        await asyncio.to_thread(_detect_and_record_plan, result["observed_at"])
        if is_free_plan("antigravity"):
            result["windows"] = [w for w in result["windows"] if w["key"] in {"gemini-5h", "gemini-weekly"}]
    return result


if __name__ == "__main__":
    _capture_hook(Path(sys.argv[1]))
