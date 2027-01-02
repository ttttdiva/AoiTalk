"""Client settings: a plain dict (e.g. a ``decision:`` YAML branch) plus environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .types import JEV_MODEL

DEFAULT_GATEWAY_URL = "http://127.0.0.1:3000"


def _base_dir(env: Mapping[str, str]) -> Path:
    # A caller-supplied ``env`` carries credentials; the platform locations still come from
    # the process when it does not name them.
    if os.name == "nt":
        local = env.get("LOCALAPPDATA") or os.environ.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / "AoiTalk"
    state = env.get("XDG_STATE_HOME") or os.environ.get("XDG_STATE_HOME")
    return (Path(state) if state else Path.home() / ".local" / "state") / "aoitalk"


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get("AOITALK_DECISION_STATE_DIR", "").strip()
    return Path(override) if override else _base_dir(env) / "decision"


def gateway_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get("AOITALK_DECISION_GATEWAY_DIR", "").strip()
    return Path(override) if override else _base_dir(env) / "decision-gateway"


def _branch(config: Any) -> Mapping[str, Any]:
    if not isinstance(config, Mapping):
        return {}
    inner = config.get("decision")
    return inner if isinstance(inner, Mapping) else config


def _section(branch: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = branch.get(name)
    return value if isinstance(value, Mapping) else {}


def _flag(value: Any, default: bool) -> bool:
    return value if type(value) is bool else default


def _natural(value: Any, default: int) -> int:
    return value if type(value) is int and value >= 0 else default


def _seconds(value: Any, default: float, *, maximum: float = 3600.0) -> float:
    if type(value) in (int, float) and 0 < value <= maximum:
        return float(value)
    return default


@dataclass(frozen=True)
class Settings:
    gateway_enabled: bool = True
    gateway_url: str = ""
    token_file: str = ""
    connect_timeout_s: float = 0.75
    external_allowed: bool = True
    jev_enabled: bool = True
    jev_model: str = JEV_MODEL
    openai_enabled: bool = False
    openai_complimentary_daily_tokens: int = 0
    openai_allow_paid: bool = False
    openai_paid_daily_request_cap: int = 0
    gemini_enabled: bool = True
    gemini_billing_expectation: str = "free"
    gemini_rpm_cap: int = 180
    gemini_tpm_cap: int = 45_000
    gemini_daily_request_cap: int = 9_000
    torchcast_enabled: bool = True
    torchcast_url: str = ""
    torchcast_autostart: bool = True
    torchcast_startup_timeout_s: float = 900.0
    standalone_only: bool = False
    state_dir: Path = Path(".")
    gateway_dir: Path = Path(".")

    @classmethod
    def load(cls, config: Any = None, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        branch = _branch(config)
        gateway = _section(branch, "gateway")
        jev = _section(branch, "jev")
        openai = _section(branch, "openai")
        gemini = _section(branch, "gemini")
        torchcast = _section(branch, "torchcast")
        url = str(gateway.get("url") or env.get("AOITALK_DECISION_GATEWAY_URL", "")).strip()
        model = jev.get("model")
        return cls(
            gateway_enabled=_flag(gateway.get("enabled"), True),
            gateway_url=url.rstrip("/"),
            token_file=str(gateway.get("token_file") or "").strip(),
            connect_timeout_s=_seconds(gateway.get("connect_timeout_s"), 0.75, maximum=10.0),
            external_allowed=_flag(branch.get("external_allowed"), True),
            jev_enabled=_flag(jev.get("enabled"), True),
            jev_model=model if isinstance(model, str) and model.startswith("jev-") else JEV_MODEL,
            openai_enabled=_flag(openai.get("enabled"), False),
            openai_complimentary_daily_tokens=_natural(openai.get("complimentary_daily_tokens"), 0),
            openai_allow_paid=_flag(openai.get("allow_paid"), False),
            openai_paid_daily_request_cap=_natural(openai.get("paid_daily_request_cap"), 0),
            gemini_enabled=_flag(gemini.get("enabled"), True),
            gemini_billing_expectation=str(gemini.get("billing_expectation") or "free"),
            gemini_rpm_cap=_natural(gemini.get("rpm_cap"), 180),
            gemini_tpm_cap=_natural(gemini.get("tpm_cap"), 45_000),
            gemini_daily_request_cap=_natural(gemini.get("daily_request_cap"), 9_000),
            torchcast_enabled=_flag(torchcast.get("enabled"), True),
            torchcast_url=str(torchcast.get("url") or "").strip().rstrip("/"),
            torchcast_autostart=_flag(torchcast.get("autostart"), True),
            torchcast_startup_timeout_s=_seconds(torchcast.get("startup_timeout_s"), 900.0),
            standalone_only=env.get("AOITALK_DECISION_STANDALONE_ONLY", "").strip() in {"1", "true", "yes"},
            state_dir=state_dir(env),
            gateway_dir=gateway_dir(env),
        )


def read_key(env: Mapping[str, str], *names: str) -> str:
    """First configured credential among ``names``; an unusable value counts as absent."""
    for name in names:
        value = str(env.get(name, "")).strip()
        if value and value.isascii() and not any(ord(c) <= 32 or ord(c) == 127 for c in value):
            return value
    return ""
