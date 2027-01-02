"""Official Vibe Code subscription CLI, separate from Studio API.

AoiTalk owns the conversation and its granted tool registry. Vibe performs
inference through its documented headless CLI; AoiTalk executes text-protocol
tool calls through the same bridge as other text-loop CLI providers.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from .base import CLIBackendBase

PROVIDER = "mistral-vibe-cli"
MODELS = {
    "mistral-large-4-0": ("Mistral Large 4", 1000000, 4096),
    "deepseek-v4-1-flash-1017": ("DeepSeek V4.1 Flash 1017", 1000000, 4096),
    "zai-glm-5-3-flash": ("GLM 5.3 Flash", 1000000, 4096),
}
DEFAULT_MODEL = "mistral-large-4-0"


def vibe_home() -> Path:
    return Path(os.getenv("AOITALK_VIBE_HOME") or Path.home() / ".aoitalk" / "vibe")


def vibe_executable() -> str:
    return shutil.which("vibe") or str(Path.home() / ".local" / "bin" / ("vibe.exe" if os.name == "nt" else "vibe"))


def available(config=None) -> bool:
    # Owner opts in after signing into the official CLI and confirming
    # subscription PAYG is off. An API key alone cannot activate Vibe.
    from ..route_billing import _get
    selection = _get(config, "mistral_vibe.enabled", None)
    if selection is False:
        return False
    selected = selection is True
    marker = vibe_home() / "aoitalk-enabled"
    enabled = selected or os.getenv("MISTRAL_VIBE_ENABLED", "").lower() in {"1", "true"} or marker.is_file()
    return bool(enabled and Path(vibe_executable()).is_file())


def account_env(source: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if source is None else source)
    # No Studio API key, custom console or provider override may leak into
    # the official account-authenticated CLI. Leave unrelated vars intact.
    for name in list(env):
        upper = name.upper()
        if upper in {"MISTRAL_API_KEY", "MISTRAL_FREE_API_KEY"} or upper.startswith("VIBE_"):
            env.pop(name, None)
    env["VIBE_HOME"] = str(vibe_home())
    env["VIBE_CLI_OIDC_ENABLED"] = "1"
    env["VIBE_ENABLE_UPDATE_CHECKS"] = "false"
    return env


def catalog_models() -> list[dict[str, Any]]:
    return [{"id": model, "label": label + " (Vibe)", "context_window": context,
             "max_output_tokens": output, "supports_tools": True}
            for model, (label, context, output) in MODELS.items()]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content
                       if isinstance(part, dict) and part.get("type") in {"text", "output_text"})
    return ""


def parse_messages(raw: str) -> tuple[str, dict[str, Any]]:
    """Handle documented JSON message array and streaming JSONL messages."""
    try:
        decoded = json.loads(raw)
        events = decoded if isinstance(decoded, list) else [decoded]
    except (ValueError, TypeError):
        events = []
        for line in raw.splitlines():
            try:
                events.append(json.loads(line))
            except (ValueError, TypeError):
                continue
    final = ""
    usage: dict[str, Any] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        message = event.get("message", event)
        if isinstance(message, dict) and (message.get("role") == "assistant" or event.get("type") == "assistant"):
            text = _text(message.get("content"))
            if text.strip():
                final = text
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
    return final, usage


class MistralVibeCLIBackend(CLIBackendBase):
    # Always send full prompt via stdin, including system context. Do not
    # put prompts or credentials on the command line.
    prompt_stdin_supported = True
    direct_prompt_max_length = 0
    supports_scoped_run = False
    supports_isolated_chat_lane = True

    def __init__(self, model=None):
        self._model = model or DEFAULT_MODEL
        super().__init__()

    def get_provider_name(self):
        return "Mistral Vibe CLI"

    def supports_isolated_tool_free_invocation(self):
        return True

    def get_cli_command(self, prompt):
        options = self.get_invocation_options()
        model = (options.model if options and options.model else self._model)
        if model not in MODELS:
            raise ValueError("Unknown Vibe subscription model")
        cmd = [vibe_executable(), "--model", model, "--output", "streaming",
               "--agent", "ask", "--disabled-tools", "*", "--enabled-tools", "re:^$",
               "--max-turns", "1", "--prompt"]
        if prompt:
            cmd.append(prompt)
        return cmd

    def get_cwd_args(self, cwd):
        # No project-local CLI config or native filesystem tools: AoiTalk
        # passes the actual authorized workspace via its own tool bridge.
        scratch = vibe_home() / "runtime"
        scratch.mkdir(parents=True, exist_ok=True)
        return ["--workdir", str(scratch)]

    def get_subprocess_env(self):
        env = account_env(super().get_subprocess_env())
        # Vibe config schema 3.1.5 exposes a model alias -> preset map.
        # Pin requested aliases to the official built-in Mistral provider.
        env["VIBE_MODELS"] = json.dumps({
            alias: {"alias": alias, "name": alias, "provider": "mistral",
                    "max_output_tokens": cap}
            for alias, (_, _, cap) in MODELS.items()
        })
        env["VIBE_SESSION_LOGGING__GENERATE_TITLES"] = "false"
        return env

    def is_available(self):
        return available()

    def get_mcp_args(self, mcp_servers):
        # Existing AoiTalk registry runs tool calls, including MCP, instead
        # of allowing a user-level Vibe connector to bypass Job tool grants.
        return []

    def parse_output(self, raw_output):
        text, usage = parse_messages(raw_output)
        if usage:
            normalized = self.normalize_usage(usage)
            if normalized:
                self.set_last_usage(normalized)
        return text

    def validate_success_output(self, raw_output, stderr):
        if not parse_messages(raw_output)[0].strip():
            return "Vibe returned no final assistant message"
        return None
