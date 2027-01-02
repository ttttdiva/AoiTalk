from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

from src.runtime_paths import HOME_ROOT
from src.llm.cli_backends.antigravity import AntigravityCLIBackend
from src.llm.cli_backends.base import _windows_hidden_creationflags

log = logging.getLogger(__name__)
_PROVIDERS = {"antigravity-cli", "grok-cli"}
_lock = threading.Lock()
_running: set[str] = set()
_last_attempt: dict[str, float] = {}


def parse_agy_models(text: str) -> list[dict]:
    models = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and re.fullmatch(r"[\w][\w.-]*", parts[0].strip()) and parts[1].strip():
            models.append({"id": parts[0].strip(), "label": parts[1].strip()})
    return models


def parse_grok_models(text: str) -> list[dict]:
    models = []
    for line in text.splitlines():
        match = re.match(r"^\s*[*-]\s+([\w][\w.-]*)(?:\s+.*)?$", line)
        if match:
            models.append({"id": match.group(1), "label": match.group(1)})
    return models


def _path(provider: str) -> Path:
    if provider not in _PROVIDERS:
        raise ValueError("unknown CLI provider")
    root = Path(os.environ.get("AOITALK_CLI_MODELS_DIR") or HOME_ROOT / "cache" / "cli_models")
    return root / f"{provider}.json"


def _read(provider: str):
    try:
        data = json.loads(_path(provider).read_text(encoding="utf-8"))
        models = data["models"]
        if not isinstance(models, list) or not models or any(not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"].strip() or not isinstance(m.get("label"), str) or not m["label"].strip() for m in models):
            return None
        if not isinstance(data.get("fetched_at"), (int, float)):
            return None
        return data
    except (OSError, ValueError, TypeError, KeyError):
        return None


def account_models(provider: str) -> list[dict] | None:
    data = _read(provider)
    return data["models"] if data else None


def refresh_account_models(provider: str, *, runner=None) -> bool:
    temp_name = None
    try:
        path = _path(provider)
        binary = AntigravityCLIBackend._agy_bin(None) if provider == "antigravity-cli" else os.getenv("GROK_BIN", "grok")
        command = [shutil.which(binary) or binary, "models"]
        result = (runner or subprocess.run)(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=_windows_hidden_creationflags(), check=False)
        if result.returncode != 0:
            return False
        models = (parse_agy_models if provider == "antigravity-cli" else parse_grok_models)(result.stdout)
        if not models:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temp_name = handle.name
            json.dump({"fetched_at": time.time(), "models": models}, handle, ensure_ascii=False)
        os.replace(temp_name, path)
        return True
    except Exception:
        return False
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def schedule_refresh_if_stale(provider: str, *, max_age_seconds=6 * 3600):
    try:
        data = _read(provider)
        now = time.time()
        if data and now - data["fetched_at"] < max_age_seconds:
            return
        with _lock:
            if provider in _running or now - _last_attempt.get(provider, float("-inf")) < 600:
                return
            _running.add(provider)
            _last_attempt[provider] = now
        def refresh():
            try:
                if not refresh_account_models(provider):
                    log.warning("CLI model refresh failed for %s", provider)
            except Exception as exc:
                log.warning("CLI model refresh failed for %s: %s", provider, exc)
            finally:
                with _lock:
                    _running.discard(provider)
        try:
            threading.Thread(target=refresh, daemon=True).start()
        except Exception:
            with _lock:
                _running.discard(provider)
            raise
    except Exception as exc:
        log.warning("CLI model refresh scheduling failed for %s: %s", provider, exc)
