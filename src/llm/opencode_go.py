from __future__ import annotations

"""OpenCode Go: subscription-only, OpenAI-compatible coding-agent transport."""

import hashlib
import os
import uuid
from collections.abc import Mapping

import httpx

from .route_billing import _get

PROVIDER = "opencode-go"
BASE_URL = "https://opencode.ai/inference/go/openai/v1"
USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
MODELS_URL = "https://opencode.ai/inference/go/v1/models"
USER_AGENT = "AoiTalk/1.0"
DEFAULT_MODEL = "glm-5.3"

# Public Go catalog verified 2026-11-29. Include only paid Go text models
# with tools and no training on request data. Provider remains authoritative.
MODELS = (
    ("glm-5.3", "GLM-5.3", 200, 1000000, 131072),
    ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash 1017", 100, 1000000, 384000),
    ("glm-5.3-flash", "GLM-5.3 Flash", 60, 1000000, 131072),
    ("mimo-v2.6-flash", "MiMo-V2.6-Flash", 60, 1048576, 131072),
    ("kimi-k2.7-code", "Kimi K2.7 Code", 60, 262144, 262144),
    ("kimi-k3.1-pro", "Kimi K3.1 Pro", 60, 1048576, 1048576),
    ("minimax-m3", "MiniMax M3", 60, 1000000, 131072),
    ("qwen3.7-plus", "Qwen3.7 Plus", 60, 1000000, 65536),
    ("hy4", "Hy4", 60, 1048576, 65536),
    ("hy3", "Hy3", 60, 256000, 128000),
    ("longcat-2.5", "LongCat 2.5", 60, 1000000, 262144),
    ("qwen3.8-flash", "Qwen3.8 Flash", 30, 1000000, 131072),
    ("minimax-m3.1-flash", "MiniMax M3.1 Flash", 20, 1000000, 512000),
    ("deepseek-v4-pro", "DeepSeek V4 Pro", 15, 1000000, 384000),
    ("gpt-6-luna", "GPT-6 Luna", 15, 1050000, 128000),
    ("gpt-5.6-luna", "GPT-5.6 Luna", 15, 1050000, 128000),
    ("grok-4.7", "Grok 4.7", 15, 500000, 500000),
    ("claude-haiku-5-5", "Claude Haiku 5.5", 15, 1000000, 128000),
    ("kimi-k3", "Kimi K3", 15, 1048576, 1048576),
    ("mimo-v2.6-pro", "MiMo-V2.6-Pro", 15, 1048576, 131072),
    ("qwen3.8-max", "Qwen3.8 Max", 15, 1000000, 131072),
    ("qwen4-max", "Qwen4 Max", 15, 1000000, 262144),
)
MODEL_IDS = frozenset(row[0] for row in MODELS)
PREFERRED_MODELS = ("glm-5.3", "deepseek-v4.1-flash", "glm-5.3-flash")


def configured_key(config) -> str:
    # Official OpenCode environment key; old AoiTalk name remains compatible.
    return next((value.strip() for value in (
        str(_get(config, "opencode_go_api_key") or ""),
        os.getenv("OPENCODE_API_KEY", ""),
        os.getenv("OPENCODE_GO_API_KEY", ""),
    ) if value.strip()), "")


def available(config) -> bool:
    return bool(configured_key(config))


def catalog_models():
    # The context budget reads context_window_tokens / context_length. Without
    # them every Go model fell back to the generic 32k window.
    return [
        {"id": ident, "label": f"{name} (Go / up to ${monthly}/mo included)", "context_window": context,
         "context_window_tokens": context, "context_length": context,
         "max_output_tokens": output, "supports_tools": True}
        for ident, name, monthly, context, output in MODELS
    ]


def validate_usage(payload) -> dict:
    meters = payload.get("usage") if isinstance(payload, Mapping) else None
    if not isinstance(meters, Mapping):
        raise ValueError("OpenCode Go usage is unavailable")
    result = {}
    for name in ("rolling", "weekly", "monthly"):
        meter = meters.get(name)
        if (not isinstance(meter, Mapping) or meter.get("status") not in {"ok", "rate-limited"}
                or type(meter.get("percent")) not in {int, float} or not 0 <= meter["percent"] <= 100):
            raise ValueError("OpenCode Go usage meter is invalid")
        result[name] = dict(meter)
    return result


def coding_routes():
    return [{"kind": "llm", "provider": PROVIDER, "model": model} for model in PREFERRED_MODELS]


def setup_changes(config):
    from ..app_config_store import APP_CONFIG_MISSING

    marker = _get(config, "opencode_go.setup_applied", APP_CONFIG_MISSING)
    if marker is True or not available(config):
        return {}, {}
    changes = {"opencode_go.setup_applied": True}
    expected = {"opencode_go.setup_applied": marker}
    raw = config.get("model_roles")
    if isinstance(raw, dict):
        code = (raw.get("roles") or {}).get("code")
        if isinstance(code, dict) and isinstance(code.get("routes"), list) and code["routes"]:
            selected = coding_routes()
            identities = {(r["provider"], r["model"]) for r in selected}
            selected += [r for r in code["routes"] if
                         (r.get("provider"), r.get("model")) not in identities]
            changes["model_roles.roles.code.routes"] = selected
            changes["model_roles.version"] = int(raw.get("version", 0)) + 1
            expected["model_roles.version"] = raw.get("version", APP_CONFIG_MISSING)
            expected["model_roles.roles.code.routes"] = code["routes"]
    return changes, expected


def apply_pending_setup(config):
    # Called only after normal application configuration loading. No independent
    # DB migration, no inference and no modification of an existing Chat role.
    import logging
    from ..app_config_store import update_app_config_keys_sync

    try:
        changes, expected = setup_changes(config)
        if not changes:
            return config
        if not update_app_config_keys_sync(changes, expected_values=expected):
            logging.getLogger(__name__).warning("Go setup deferred: configuration changed or could not be saved")
            return config
        import copy
        result = copy.deepcopy(config)
        for path, value in changes.items():
            parts = path.split(".")
            target = result
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value
        return result
    except Exception:
        logging.getLogger(__name__).warning("Go setup deferred; check configuration", exc_info=True)
        return config


class OpenCodeGoTransport(httpx.AsyncBaseTransport):
    """Preserve a conversation's cache identity and never switch to PAYG URLs."""

    def __init__(self, config, *, api_key: str, transport=None):
        self.config = config
        self.api_key = api_key
        self.transport = transport or httpx.AsyncHTTPTransport(retries=0, limits=httpx.Limits(max_keepalive_connections=0))
        self._fallback_session = uuid.uuid4().hex

    def _session_id(self) -> str:
        from ..services.turn_context import get_turn_context
        context = get_turn_context()
        # Do not expose internal session or user IDs directly to OpenCode.
        if context.session_id:
            identity = ("chat", context.user_id or "", context.session_id)
        elif context.job_id:
            identity = ("job", context.user_id or "", context.job_id, context.step_id or "")
        else:
            identity = ("client", self._fallback_session)
        return "aoi_" + hashlib.sha256("\0".join(map(str, identity)).encode()).hexdigest()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (request.method != "POST" or str(request.url) != BASE_URL + "/chat/completions"
                or request.headers.get("authorization") != f"Bearer {self.api_key}"
                or not self.api_key):
            raise RuntimeError("OpenCode Go requires its own key and Go URL")
        import json
        body = json.loads(await request.aread())
        if not isinstance(body, dict) or body.get("model") not in MODEL_IDS:
            raise RuntimeError("Unknown OpenCode Go subscription model")
        request.headers["User-Agent"] = USER_AGENT
        request.headers["x-opencode-session"] = self._session_id()
        return await self.transport.handle_async_request(request)

    async def aclose(self):
        await self.transport.aclose()
