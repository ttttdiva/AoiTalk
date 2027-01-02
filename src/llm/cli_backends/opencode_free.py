"""Official OpenCode CLI free route; never use the Console or Go HTTP API."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import sys
from typing import Any

from src.runtime_paths import SOURCE_ROOT
from .base import CLIBackendBase

PROVIDER = "opencode-free-cli"
EXECUTOR = "opencode_free"
DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
#: What OpenCode offers free of charge now: label, context, output. ``src.jobs.opencode_models`` reads the list from
#: OpenCode itself and keeps it here. This one stands until the first reading.
MODELS = {
    DEFAULT_MODEL: ("DeepSeek V4.1 Flash 1214 Free", 200000, 32000),
}
SOURCE = "https://opencode.ai/docs/console/models/"
MODELS_FILE = "models.json"
#: Its own tools that change nothing.
LOOKS = frozenset({"read", "glob", "grep", "list", "webfetch", "websearch", "todowrite", "todoread", "skill"})
# Last whole millisecond representable by datetime in UTC.
MAX_RETRY_AT_MS = 253_402_300_799_999


def state_dir() -> Path:
    if configured := os.environ.get("AOITALK_OPENCODE_FREE_STATE"):
        return Path(configured)
    from src.services.agent_storage import data_root

    return data_root() / "agents" / "internal" / "opencode-free"


def known_models() -> list[dict[str, Any]]:
    """Every free model OpenCode has offered, as last read. ``live`` ones are offered now."""
    try:
        rows = json.loads((state_dir() / MODELS_FILE).read_text("utf-8"))["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [row for row in rows if isinstance(row, dict) and row.get("id")] if isinstance(rows, list) else []


def use_models(rows: list[dict[str, Any]]) -> None:
    if live := {row["id"]: (row["label"], row["context"], row["output"]) for row in rows if row.get("live")}:
        MODELS.update(live)
        for ident in MODELS.keys() - live.keys():
            del MODELS[ident]
        catalog_models()


def retry_file(profile: Path | None = None) -> Path:
    return (profile or state_dir()) / "free-retry-at-ms"


def retry_at_ms(profile: Path | None = None) -> int | None:
    """When OpenCode takes free requests again, as the runner recorded it. Its limit is one for all free models."""
    try:
        with retry_file(profile).open("rb") as stream:
            raw = stream.read(33)
    except OSError:
        return None
    value = raw.strip()
    if len(raw) > 32 or not value.isdigit() or len(value) > 15:
        return None
    deadline = int(value)
    return deadline if 0 < deadline <= MAX_RETRY_AT_MS else None


def executable() -> str:
    for name in ("opencode.exe", "opencode"):
        candidate = shutil.which(name)
        if candidate and Path(candidate).suffix.lower() not in {".cmd", ".bat", ".ps1"}:
            return candidate
    if os.name == "nt" and os.getenv("APPDATA"):
        native = Path(os.environ["APPDATA"]) / "npm" / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        if native.is_file():
            return str(native)
    return ""


def available(config=None) -> bool:
    from ..route_billing import _get
    if _get(config, "opencode_free.enabled", True) is False:
        return False
    if os.getenv("OPENCODE_DISABLE_FREE_MODELS", "").lower() in {"1", "true"}:
        return False
    return bool(executable())


_LISTED: list[dict[str, Any]] = []


def catalog_models():
    """One list, renewed in place: the settings and the chat keep hold of it."""
    _LISTED[:] = [{"id": ident, "label": name, "context_window": ctx,
                   "max_output_tokens": out, "supports_tools": True}
                  for ident, (name, ctx, out) in MODELS.items()]
    return _LISTED


def parse_events(raw: str) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    text = []
    usage = {}
    error = None
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        part = event.get("part")
        part = part if isinstance(part, dict) else {}
        # In a coding session only text after the last tool result is final.
        if event.get("type") == "tool_use":
            text.clear()
        if event.get("type") == "text" and isinstance(part.get("text"), str):
            text.append(part["text"])
        if event.get("type") == "step_finish" and isinstance(part.get("tokens"), dict):
            tokens = part["tokens"]
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
            for target, value in (("input_tokens", tokens.get("input")), ("output_tokens", tokens.get("output")),
                                  ("output_tokens", tokens.get("reasoning")),
                                  ("cache_read_input_tokens", cache.get("read"))):
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    usage[target] = usage.get(target, 0) + value
        if event.get("type") == "error":
            error = event.get("error") if isinstance(event.get("error"), dict) else {}
    return "\n".join(text), usage, error


def tool_call(part: dict[str, Any]) -> tuple[str, dict[str, Any], bool, str, int | None]:
    """One finished call: the tool, its arguments, whether it worked, what it said, and a command's exit code."""
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    args = state.get("input") if isinstance(state.get("input"), dict) else {}
    ok = state.get("status") == "completed"
    facts = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
    facts = facts.get("metadata") if isinstance(facts.get("metadata"), dict) else facts
    code = facts.get("exit")
    return (str(part.get("tool") or "tool"), args, ok, str(state.get("output" if ok else "error") or ""),
            code if type(code) is int else None)


_MODEL_GONE_KINDS = frozenset({
    "provider.model-not-found",
    "provider.no-route",
    "model_not_found",
    "model_deprecated",
    "model_retired",
})
_MODEL_GONE_MARKERS = (
    "not found",
    "not offered",
    "not available",
    "no longer",
    "deprecated",
    "retired",
    "discontinued",
    "unsupported",
    "unknown model",
    "does not exist",
)


def classify_error(raw: str) -> dict[str, Any] | None:
    """Classify an OpenCode JSONL error event without conflating shared free-limit with 429/402/404."""
    _, _, error = parse_events(raw)
    if error is None:
        return None
    data = error.get("data") if isinstance(error.get("data"), dict) else {}
    status = error.get("status")
    if status is None:
        status = data.get("statusCode")
    kind = str(error.get("type") or error.get("name") or data.get("errorName") or "").strip().lower()
    code = error.get("code")
    message = str(error.get("message") or data.get("message") or "").lower()
    raw_retry = error.get("retryAfterMs")
    retry_ms = math.ceil(raw_retry) if type(raw_retry) in (int, float) and 0 < raw_retry < 2**53 else None

    if kind == "provider.free-limit":
        return {"kind": "rate_limited", "retry_ms": retry_ms, "shared_pool": True, "route_not_found": False}
    if status == 429 or kind in ("provider.rate-limit", "rate_limit", "rate_limit_exceeded"):
        return {"kind": "rate_limited", "retry_ms": retry_ms, "shared_pool": False, "route_not_found": False}
    if status in (401, 403) or kind in ("provider.auth", "authentication_error", "auth_error"):
        return {"kind": "authentication", "retry_ms": None, "shared_pool": False, "route_not_found": False}
    if status == 402:
        # Bare 402 is not proof of shared free-pool depletion or numeric quota; never fall back to paid.
        return {"kind": "unavailable", "retry_ms": None, "shared_pool": False, "route_not_found": False}
    confirmed_gone = (
        kind in _MODEL_GONE_KINDS
        or status == 410
        or ((status == 404 or code == -32602) and "model" in message and any(m in message for m in _MODEL_GONE_MARKERS))
    )
    return {"kind": "unavailable", "retry_ms": None, "shared_pool": False, "route_not_found": confirmed_gone}


def error_kind(raw: str):
    info = classify_error(raw)
    if info is None:
        return None, None
    return info["kind"], info["retry_ms"]


class OpenCodeFreeCLIBackend(CLIBackendBase):
    prompt_stdin_supported = True
    direct_prompt_max_length = 0
    supports_scoped_run = False
    supports_isolated_chat_lane = True

    def __init__(self, model=None):
        self._model = model or DEFAULT_MODEL
        super().__init__()

    def get_provider_name(self):
        return "OpenCode Free CLI"

    def supports_isolated_tool_free_invocation(self):
        return True

    def get_cli_command(self, prompt):
        options = self.get_invocation_options()
        model = options.model if options and options.model else self._model
        if model not in MODELS:
            raise ValueError("OpenCode does not offer this model free of charge")
        script = SOURCE_ROOT / "scripts" / "opencode_free_run.py"
        cmd = [sys.executable, str(script), "--model", model]
        if prompt:
            cmd.extend(["--prompt", prompt])
        return cmd

    def get_subprocess_env(self):
        env = super().get_subprocess_env()
        # The wrapper must be able to resolve the same npm installation as
        # available(). Its child_environment replaces APPDATA before inference.
        if os.name == "nt" and os.getenv("APPDATA"):
            env["APPDATA"] = os.environ["APPDATA"]
        for name in tuple(env):
            if name.upper() in {"OPENCODE_API_KEY", "OPENCODE_GO_API_KEY"}:
                env.pop(name)
        from src.services.agent_storage import data_root
        env["AOITALK_OPENCODE_FREE_STATE"] = str(data_root() / "agents" / "internal" / "opencode-free")
        return env

    def extract_native_session_id(self, raw_output):
        for line in str(raw_output or "").splitlines():
            if '"sessionID"' in line:
                try:
                    return str(json.loads(line)["sessionID"])
                except (ValueError, KeyError, TypeError):
                    continue
        return None

    def handle_stream_output_line(self, line, event_callback):
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            return
        part = event.get("part") if isinstance(event, dict) else None
        if not isinstance(part, dict):
            return
        if event.get("type") == "text" and part.get("text"):
            event_callback("assistant_text", {"text": part["text"]})
        elif event.get("type") == "tool_use":
            name, args, ok, output, code = tool_call(part)
            result = {"tool": name, "arguments": args, "output" if ok else "error": output,
                      **({"exit_code": code} if code is not None else {})}
            told = {"tool": name, "tool_args": args, "operation_id": str(part.get("id") or "")}
            event_callback("tool_start", told)
            event_callback("tool_end", {**told, "tool_result": result})

    def get_cwd_args(self, cwd):
        return []

    def get_mcp_args(self, mcp_servers):
        return []

    def is_available(self):
        return available()

    def parse_output(self, raw_output):
        text, usage, _ = parse_events(raw_output)
        if usage:
            normalized = self.normalize_usage(usage)
            if normalized:
                self.set_last_usage(normalized)
        return text

    def validate_success_output(self, raw_output, stderr):
        text, _, error = parse_events(raw_output)
        if error is not None:
            kind, _ = error_kind(raw_output)
            return {"rate_limited": "OpenCode free usage limit reached (429)",
                    "authentication": "OpenCode authentication failed (403)"}.get(kind, "OpenCode provider unavailable")
        return None if text.strip() else "OpenCode returned no final assistant message"
