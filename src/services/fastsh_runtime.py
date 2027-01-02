"""The fastsh shell of ``execute_command``: whether it is here and switched on."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Any


_DISABLED_VALUES = {"0", "false", "no", "off"}


def _config_setting(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if isinstance(config, dict):
        if key in config:
            return config[key]
        cur: Any = config
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            value = getter(key, default)
            if value is not None:
                return value
        except TypeError:
            pass
    return default


def fastsh_env_override() -> bool | None:
    env_raw = os.environ.get("AOITALK_FASTSH_ENABLED")
    if env_raw is not None and env_raw.strip() != "":
        return env_raw.strip().lower() not in _DISABLED_VALUES
    return None


def configured_fastsh_enabled(config: Any = None) -> bool:
    cfg_val = _config_setting(config, "agent_jobs.fastsh_enabled", True)
    if isinstance(cfg_val, bool):
        return cfg_val
    return str(cfg_val).strip().lower() not in _DISABLED_VALUES


def is_fastsh_enabled(config: Any = None) -> bool:
    override = fastsh_env_override()
    return override if override is not None else configured_fastsh_enabled(config)


def detect_fastsh_binary() -> str | None:
    env_path = os.environ.get("AOITALK_FASTSH_PATH", "").strip()
    if env_path:
        p = Path(env_path).expanduser()
        return str(p) if p.is_file() else None
    found = shutil.which("fastsh")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidate = Path(local_app_data) / "fastsh" / "fastsh.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def find_fastsh_binary(config: Any = None) -> str | None:
    return detect_fastsh_binary() if is_fastsh_enabled(config) else None


def fastsh_status(config: Any = None) -> dict[str, Any]:
    enabled = is_fastsh_enabled(config)
    exe = detect_fastsh_binary()
    version = None
    if exe:
        try:
            result = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                    timeout=3, check=False,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode == 0:
                version = result.stdout.strip().splitlines()[0] if result.stdout.strip() else None
        except (OSError, UnicodeError, subprocess.SubprocessError):
            pass
    return {
        "enabled": enabled,
        "configured_enabled": configured_fastsh_enabled(config),
        "env_override": fastsh_env_override(),
        "available": bool(exe),
        "version": version,
    }
