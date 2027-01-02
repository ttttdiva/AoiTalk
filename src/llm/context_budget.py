"""Context-window based prompt budgeting for AoiTalk model runtimes."""

from __future__ import annotations

import json
import logging
import math
import os
import time
import urllib.request
from dataclasses import dataclass
from typing import Any

from .model_context_registry import registered_context_window_tokens
from .openai_model_context_registry import openai_model_context_window_tokens

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_CONTEXT_WINDOW_TOKENS = 8192
DEFAULT_REMOTE_CONTEXT_WINDOW_TOKENS = 32768
DEFAULT_RESPONSE_TOKENS = 1024
DEFAULT_CHARS_PER_TOKEN = 1.15
MIN_CONTEXT_WINDOW_TOKENS = 1024
# Keep the bound at the largest currently documented value.  The previous
# one-MiB cap silently rounded GPT-5.6's official 1,050,000-token window down
# to 1,048,576.
MAX_CONTEXT_WINDOW_TOKENS = 1_050_000
PROBE_CACHE_TTL_SECONDS = 60.0
PROBE_TIMEOUT_SECONDS = 0.2

_CONTEXT_FIELD_NAMES = {
    "n_ctx",
    "ctx_size",
    "context_size",
    "context_length",
    "context_window",
    "context_window_tokens",
    "max_context_length",
    "max_model_len",
    "max_position_embeddings",
    "num_ctx",
}
_PROBE_CACHE: dict[tuple[str, str, str], tuple[float, int | None, str]] = {}


@dataclass(frozen=True)
class ContextBudget:
    context_window_tokens: int
    source: str
    response_tokens: int
    input_tokens: int
    message_budget_chars: int
    context_bundle_chars: int
    tool_hint_context_chars: int
    tool_result_chars: int
    history_messages: int
    history_message_chars: int
    suppress_parent_tools_after_tool_hints: bool


def gemini_pool_limits(config: Any, model: str) -> tuple[int | None, int | None]:
    """Named pools pin a single row; the built-in caps and that row both apply."""
    # edition:personal begin free-team
    from .gemini_free_models import BY_MODEL
    from ..services.free_team_service import free_team_profile
    from ..memory import database
    from ..memory.models.free_team import FreeTeamCandidateModel

    spec = BY_MODEL.get(model)
    if not spec:
        return None, None
    rows = [
        free_team_profile()["candidates"][spec.candidate_id],
    ]
    manager = database._db_manager
    if manager is not None and (manager.is_initialized() or manager._existing_only):
        with manager.get_sync_session() as session:
            row = session.get(FreeTeamCandidateModel, spec.candidate_id)
            if row and row.provider == "gemini" and row.model == model:
                rows.append({"max_input_tokens": row.max_input_tokens, "max_output_tokens": row.max_output_tokens})

    def cap(key):
        return min((n for row in rows if (n := _parse_int(row.get(key)))), default=None)

    return cap("max_input_tokens"), cap("max_output_tokens")
    # edition:personal end free-team
    return None, None


def resolve_context_budget(
    *, config: Any, provider_key: str, base_url: str, model_name: str | None,
    api_key: str | None = None, requested_max_tokens: int | None = None,
    override_context_window_tokens: int | None = None, response_tokens_override: int | None = None,
    pool_limits: tuple[int | None, int | None] | None = None,
) -> ContextBudget:
    model = str(model_name or "").removeprefix("models/")
    caps = []
    if provider_key == "routing-profile":
        from .gemini_free_models import BY_MODEL
        if model in BY_MODEL:
            pool_cap, _ = pool_limits or gemini_pool_limits(config, model)
            if pool_cap:
                caps.append((pool_cap, "free-pool-candidate"))
            if configured := _configured_context_window_tokens(config, provider_key):
                caps.append((configured, "config"))
            provider_key, model_name = "gemini", model
    if override_context_window_tokens:
        caps.append((override_context_window_tokens, "adaptive-overflow"))
    if explicit := _configured_context_window_tokens(config, provider_key):
        caps.append((explicit, "config"))
    budget = _model_budget(config=config, provider_key=provider_key, base_url=base_url,
                           model_name=model_name, api_key=api_key, requested_max_tokens=requested_max_tokens,
                           response_tokens_override=response_tokens_override)
    if not caps:
        return budget
    if budget.source not in {"fallback", "provider-default"}:
        caps.append((budget.context_window_tokens, budget.source))
    window, source = min(caps, key=lambda item: item[0])
    return build_context_budget(context_window_tokens=window, source=source, config=config,
                                provider_key=provider_key, requested_max_tokens=requested_max_tokens,
                                response_tokens_override=response_tokens_override)


def _model_budget(
    *,
    config: Any,
    provider_key: str,
    base_url: str,
    model_name: str | None,
    api_key: str | None = None,
    requested_max_tokens: int | None = None,
    response_tokens_override: int | None = None,
) -> ContextBudget:
    """Resolve the active context window and convert it to character budgets."""
    managed_context = _managed_llama_cpp_context_window_tokens(
        config=config,
        provider_key=provider_key,
        model_name=model_name,
    )
    if managed_context:
        return build_context_budget(
            context_window_tokens=managed_context,
            source="config",
            config=config,
            provider_key=provider_key,
            requested_max_tokens=requested_max_tokens,
            response_tokens_override=response_tokens_override,
        )

    basalt_context = _managed_basalt_context_window_tokens(
        provider_key=provider_key,
        model_name=model_name,
    )
    if basalt_context:
        return build_context_budget(
            context_window_tokens=basalt_context,
            source="config",
            config=config,
            provider_key=provider_key,
            requested_max_tokens=requested_max_tokens,
            response_tokens_override=response_tokens_override,
        )

    strata_context = _managed_strata_context_window_tokens(
        config=config,
        provider_key=provider_key,
        model_name=model_name,
    )
    if strata_context:
        return build_context_budget(
            context_window_tokens=strata_context,
            source="config",
            config=config,
            provider_key=provider_key,
            requested_max_tokens=requested_max_tokens,
            response_tokens_override=response_tokens_override,
        )

    # The official OpenAI model API does not return context limits.  Consult
    # our exact-match documentation registry before attempting a provider
    # probe, and never infer a value for an unknown model ID.
    if provider_key == "openai":
        official = openai_model_context_window_tokens(model_name)
        if official:
            return build_context_budget(
                context_window_tokens=official,
                source="official-registry",
                config=config,
                provider_key=provider_key,
                requested_max_tokens=requested_max_tokens,
                response_tokens_override=response_tokens_override,
            )

    if provider_key == "gemini":
        from .gemini_model_contract import GEMINI_INPUT_TOKEN_LIMITS

        official = GEMINI_INPUT_TOKEN_LIMITS.get(str(model_name or "").removeprefix("models/"))
        if official:
            return build_context_budget(
                context_window_tokens=official,
                source="official-registry",
                config=config,
                provider_key=provider_key,
                requested_max_tokens=requested_max_tokens,
                response_tokens_override=response_tokens_override,
            )

    if provider_key == "openrouter":
        catalog_window = _openrouter_catalog_context_window(config, base_url, model_name)
        if catalog_window:
            return build_context_budget(
                context_window_tokens=catalog_window,
                source="provider-catalog",
                config=config,
                provider_key=provider_key,
                requested_max_tokens=requested_max_tokens,
                response_tokens_override=response_tokens_override,
            )

    # edition:personal begin free-team
    # The free-cloud allowlist already records exact model context limits.
    # Do not replace known provider capacities with the generic 32k fallback.
    from .provider_extensions import provider_spec
    free_provider = provider_spec(provider_key)
    free_model = next((item for item in free_provider.models if item.id == model_name), None) if free_provider else None
    if free_model is not None:
        return build_context_budget(
            context_window_tokens=free_model.context, source="free-cloud-catalog",
            config=config, provider_key=provider_key, requested_max_tokens=requested_max_tokens,
            response_tokens_override=response_tokens_override,
        )
    # edition:personal end free-team

    # Exact provider + endpoint + model entries only (see model_context_registry).
    # A relay or proxy endpoint never inherits the vendor's value; it stays
    # unknown and reaches the observed-limit path through the fallback source.
    registered = registered_context_window_tokens(
        provider_key, model_name,
        base_url or _config_get(config, f"{provider_key}.base_url"),
    )
    if registered:
        return build_context_budget(
            context_window_tokens=registered, source="official-registry",
            config=config, provider_key=provider_key, requested_max_tokens=requested_max_tokens,
            response_tokens_override=response_tokens_override,
        )

    if model_name and provider_key not in {"routing-profile", "openai_compatible_local", "sglang"}:
        from src.services.llm_model_catalog import STATIC_MODEL_CATALOG, cached_provider_models, load_model_catalog_cache

        items = STATIC_MODEL_CATALOG.get(provider_key, []) if provider_key != "openrouter" else []
        if provider_key != "openrouter" and (not base_url or base_url == _config_get(config, f"{provider_key}.base_url")):
            items = [*cached_provider_models(provider_key, load_model_catalog_cache()), *items]
        for item in items:
            if item.get("id") == model_name:
                limit = _parse_int(item.get("context_window_tokens")) or _parse_int(item.get("context_length"))
                if limit:
                    return build_context_budget(
                        context_window_tokens=limit, source="provider-catalog", config=config,
                        provider_key=provider_key, requested_max_tokens=requested_max_tokens,
                        response_tokens_override=response_tokens_override,
                    )

    if _probe_enabled(config, provider_key) and base_url:
        probed_tokens, probed_source = _probe_context_window_tokens(
            base_url=base_url,
            model_name=model_name,
            api_key=api_key,
            provider_key=provider_key,
        )
        if probed_tokens:
            return build_context_budget(
                context_window_tokens=probed_tokens,
                source=probed_source,
                config=config,
                provider_key=provider_key,
                requested_max_tokens=requested_max_tokens,
                response_tokens_override=response_tokens_override,
            )

    return build_context_budget(
        context_window_tokens=_fallback_context_window_tokens(provider_key),
        source=("provider-default" if provider_key in {"deepseek", "deepinfra"} else "fallback"),
        config=config,
        provider_key=provider_key,
        requested_max_tokens=requested_max_tokens,
        response_tokens_override=response_tokens_override,
    )


def build_context_budget(
    *,
    context_window_tokens: int,
    source: str,
    config: Any = None,
    provider_key: str = "openai_compatible_local",
    requested_max_tokens: int | None = None,
    response_tokens_override: int | None = None,
) -> ContextBudget:
    window = _bounded_context_tokens(context_window_tokens)
    response_tokens = _response_tokens(
        config=config,
        provider_key=provider_key,
        requested_max_tokens=requested_max_tokens,
        context_window_tokens=window,
        response_tokens_override=response_tokens_override,
    )
    safety_tokens = max(384, int(window * 0.06))
    input_tokens = max(1024, window - response_tokens - safety_tokens)
    chars_per_token = _chars_per_token(
        config,
        provider_key,
        context_window_tokens=window,
    )
    input_chars = max(2048, int(input_tokens * chars_per_token))

    context_bundle_chars = _clamp_int(int(input_chars * 0.36), 2500, 48000)
    tool_hint_chars = _clamp_int(int(input_chars * 0.42), 3000, 64000)
    tool_chars = _clamp_int(int(input_chars * 0.42), 3000, 64000)
    history_messages = _clamp_int(window // 2048, 2, 24)
    history_message_chars = _clamp_int(int(input_chars * 0.13), 1000, 8000)
    suppress_parent_tools = window <= 16384 or input_chars <= 32000

    return ContextBudget(
        context_window_tokens=window,
        source=source,
        response_tokens=response_tokens,
        input_tokens=input_tokens,
        message_budget_chars=input_chars,
        context_bundle_chars=context_bundle_chars,
        tool_hint_context_chars=tool_hint_chars,
        tool_result_chars=tool_chars,
        history_messages=history_messages,
        history_message_chars=history_message_chars,
        suppress_parent_tools_after_tool_hints=suppress_parent_tools,
    )


TOOL_GENERATION_ALLOWANCE_TOKENS = 16384


def completion_allowance_tokens(
    budget: ContextBudget,
    prompt_tokens: int,
    *,
    ceiling: int | None = None,
) -> int:
    """Completion tokens that fit after the actual prompt, bounded by ``ceiling``.

    ``budget.response_tokens`` is only the prompt-planning reserve.  This is
    the wire allowance: the real payload (messages + tool schemas), this
    allowance and the safety margin must fit the context window.  There is no
    floor: an overfull prompt yields 0 so the caller can compact or fail
    before sending instead of overrunning the window.
    """
    safety_tokens = max(384, int(budget.context_window_tokens * 0.06))
    available = budget.context_window_tokens - safety_tokens - max(0, prompt_tokens)
    if ceiling is None:
        # Scale with the window: 4096 at 32k, up to 16384 on a 262k local
        # model, instead of one fixed cap for every context size.
        ceiling = min(
            TOOL_GENERATION_ALLOWANCE_TOKENS,
            max(4096, budget.context_window_tokens // 8),
        )
    return max(0, min(ceiling, available))


def clip_text(text: str, max_chars: int | None) -> str:
    if not max_chars or max_chars <= 0:
        return text
    if len(text) <= max_chars:
        return text
    suffix = "\n... (truncated to fit the local model context budget)"
    keep = max(0, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


def clip_text_preserve_tail(text: str, max_chars: int | None) -> str:
    if not max_chars or max_chars <= 0 or len(text) <= max_chars:
        return text
    marker = "\n... (middle truncated to fit the local model context budget) ...\n"
    keep = max(0, max_chars - len(marker))
    head = max(0, int(keep * 0.6))
    tail = max(0, keep - head)
    return text[:head].rstrip() + marker + text[-tail:].lstrip()


def reduced_context_window_after_overflow(current_tokens: int) -> int:
    return max(MIN_CONTEXT_WINDOW_TOKENS, int(current_tokens * 0.75))


def extract_context_window_tokens(
    payload: Any,
    model_name: str | None = None,
) -> int | None:
    """Extract a context window from common OpenAI-compatible metadata shapes."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            model_payload = _matching_model_payload(data, model_name)
            if model_payload is not None:
                found = _find_context_field(model_payload)
                if found:
                    return found
            return None
        return _find_context_field(payload)
    if isinstance(payload, list):
        model_payload = _matching_model_payload(payload, model_name)
        if model_payload is not None:
            found = _find_context_field(model_payload)
            if found:
                return found
    return None


def _openrouter_catalog_context_window(config: Any, base_url: str, model_name: str | None) -> int | None:
    """Use the public catalog for the exact routed ID at the official endpoint."""
    endpoint = (base_url or _config_get(config, "openrouter.base_url")
                or _config_get(config, "openrouter_base_url") or os.getenv("OPENROUTER_BASE_URL")
                or "https://openrouter.ai/api/v1")
    if not model_name or str(endpoint).rstrip("/") != "https://openrouter.ai/api/v1":
        return None

    from src.services.llm_model_catalog import cached_provider_models, load_model_catalog_cache

    for item in cached_provider_models("openrouter", load_model_catalog_cache()):
        if item.get("id") == model_name:
            return _parse_int(item.get("context_window_tokens")) or _parse_int(item.get("context_length"))
    return None


def _configured_context_window_tokens(config: Any, provider_key: str) -> int | None:
    env_keys = [
        f"{provider_key.upper()}_CONTEXT_WINDOW_TOKENS",
        f"{provider_key.upper()}_CONTEXT_WINDOW",
        f"{provider_key.upper()}_CTX_SIZE",
    ]
    if provider_key == "openai_compatible_local":
        env_keys.extend(
            [
                "OPENAI_COMPATIBLE_LOCAL_CONTEXT_WINDOW_TOKENS",
                "OPENAI_COMPATIBLE_LOCAL_CONTEXT_WINDOW",
                "OPENAI_COMPATIBLE_LOCAL_CTX_SIZE",
            ]
        )
    for key in dict.fromkeys(env_keys):
        value = _parse_int(os.getenv(key))
        if value:
            return _bounded_context_tokens(value)

    config_keys = [
        f"{provider_key}.context_window_tokens",
        f"{provider_key}.context_window",
        f"{provider_key}.ctx_size",
        f"{provider_key}.context_size",
        f"{provider_key}.max_context_tokens",
        f"{provider_key}.context_budget.tokens",
        f"{provider_key}.context_budget.context_window_tokens",
        f"{provider_key}.context_budget.context_window",
    ]
    if provider_key == "sglang":
        config_keys.append("sglang.max_model_len")
    for key in config_keys:
        value = _parse_int(_config_get(config, key))
        if value:
            return _bounded_context_tokens(value)
    return None


def _managed_llama_cpp_context_window_tokens(
    *,
    config: Any,
    provider_key: str,
    model_name: str | None,
) -> int | None:
    """Resolve the effective context for a known, AoiTalk-managed llama.cpp target.

    ``resolve_context_budget`` runs before a managed server is guaranteed to be
    online.  Keep this path pure: it only reads the same environment, nested
    settings, and trusted profile metadata used by the launch resolver.  A
    known model ID alone is insufficient because the same OpenAI-compatible
    provider can point at an operator-owned endpoint.
    """
    if provider_key != "openai_compatible_local":
        return None

    configured_provider = str(
        _config_get(config, "llm_provider", "") or ""
    ).strip().casefold()
    if configured_provider and configured_provider != provider_key:
        return None

    selected_model = str(
        model_name
        or _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()
    if not selected_model or selected_model.casefold() == "local-model":
        return None

    # Import lazily so the generic budget helper remains usable in lightweight
    # provider paths without eagerly constructing any runtime state.
    from .openai_compatible_local_profiles import (
        llama_cpp_model_profile,
        managed_local_runtime_for_model,
    )

    profile = llama_cpp_model_profile(selected_model)
    if (
        not profile
        or managed_local_runtime_for_model(config, selected_model) != "llama_cpp"
    ):
        return None

    raw = _config_get(config, "openai_compatible_local.llama_cpp", {})
    if not isinstance(raw, dict):
        raw = {}
    if not _llama_cpp_auto_start_enabled(raw):
        return None
    if _external_local_deployment(config):
        return None

    profile_default = _parse_int(profile.get("default_context_size"))
    if not profile_default:
        return None

    # Match _llama_cpp_settings: a non-empty environment value takes
    # precedence, and an invalid value falls back to the profile default.
    env_value = os.getenv("LLAMA_CPP_CONTEXT_SIZE")
    if env_value is not None and str(env_value).strip():
        return _bounded_context_tokens(
            _parse_int(env_value) or profile_default
        )

    nested_value = raw.get("context_size")
    if nested_value is not None and str(nested_value).strip():
        return _bounded_context_tokens(
            _parse_int(nested_value) or profile_default
        )

    return _bounded_context_tokens(profile_default)


def _managed_basalt_context_window_tokens(
    *,
    provider_key: str,
    model_name: str | None,
) -> int | None:
    """Use the pinned Basalt pack context instead of probing a loading server.

    Basalt packs are AoiTalk-managed loopback endpoints with a fixed
    ``context_length`` in the pack definition.  Probing ``/props`` while the
    model is still loading used to fall back to 8192 and silently shrink the
    tool catalog for that turn (and, via the negative probe cache, the next
    minute of turns).
    """
    if provider_key != "openai_compatible_local":
        return None
    selected_model = str(model_name or "").strip()
    if not selected_model:
        return None
    from .basalt_profile import BASALT_PACKS, basalt_pack_key

    key = basalt_pack_key(selected_model)
    if key is None:
        return None
    context_length = _parse_int(BASALT_PACKS[key].get("context_length"))
    return _bounded_context_tokens(context_length) if context_length else None


def _managed_strata_context_window_tokens(
    *,
    config: Any,
    provider_key: str,
    model_name: str | None,
) -> int | None:
    """Use the Strata runtime's configured context for a known Strata model.

    Strata serves a fixed ``--max-context``; without this the budget fell back
    to the 8192 default and clipped every tool result to a few lines even
    though the loaded model had a 32k window.
    """
    if provider_key != "openai_compatible_local":
        return None
    selected_model = str(model_name or "").strip()
    if not selected_model:
        return None
    from .openai_compatible_local_profiles import (
        managed_local_runtime_for_model,
        strata_model_profile,
    )

    profile = strata_model_profile(selected_model)
    if profile is None:
        return None
    if managed_local_runtime_for_model(config, selected_model) != "strata":
        return None
    config_key = "openai_compatible_local.strata"
    default_context = 32768
    if profile.get("offline_prepare"):
        from src.services.strata_runtime import strata_config_key

        config_key = strata_config_key(selected_model)
        default_context = profile["default_context_size"]
    raw = _config_get(config, config_key, {})
    configured = _parse_int(raw.get("context_size")) if isinstance(raw, dict) else None
    return _bounded_context_tokens(configured or default_context)


def _llama_cpp_auto_start_enabled(settings: dict[str, Any]) -> bool:
    """Mirror llama.cpp launch resolution for the auto-start ownership flag."""
    value = os.getenv("LLAMA_CPP_AUTO_START")
    if value is None or not str(value).strip():
        value = settings.get("auto_start", True)
    return _config_bool(value, True)


def _external_local_deployment(config: Any) -> bool:
    """Reuse the deployment contract before applying a local profile default."""
    if str(_config_get(config, "runtime.target_base_url", "") or "").strip():
        return True
    try:
        from .deployment_resolver import resolve_llm_deployment

        deployment = resolve_llm_deployment(config)
    except Exception:
        # An unresolved deployment is not safe evidence of AoiTalk ownership.
        return True
    return bool(
        deployment
        and deployment.backend == "external"
        and deployment.effective_provider == "openai_compatible_local"
    )


def _probe_context_window_tokens(
    *,
    base_url: str,
    model_name: str | None,
    api_key: str | None,
    provider_key: str,
) -> tuple[int | None, str]:
    normalized_base = str(base_url or "").rstrip("/")
    cache_key = (provider_key, normalized_base, str(model_name or ""))
    cached = _PROBE_CACHE.get(cache_key)
    now = time.monotonic()
    if cached and now - cached[0] < PROBE_CACHE_TTL_SECONDS:
        return cached[1], cached[2]

    for endpoint_name, url in _probe_urls(normalized_base):
        try:
            payload = _read_json(url, api_key=api_key)
        except Exception as exc:
            logger.debug("[ContextBudget] Probe %s failed: %s", url, exc)
            continue
        tokens = extract_context_window_tokens(payload, model_name=model_name)
        if tokens:
            bounded = _bounded_context_tokens(tokens)
            result = (bounded, f"server:{endpoint_name}")
            _PROBE_CACHE[cache_key] = (now, result[0], result[1])
            return result

    # A loading local server must not pin the 8192 fallback for a minute:
    # cache failures only briefly so the next turn re-probes.
    _PROBE_CACHE[cache_key] = (now - PROBE_CACHE_TTL_SECONDS + 2.0, None, "server:unavailable")
    return None, "server:unavailable"


def _probe_urls(base_url: str) -> list[tuple[str, str]]:
    if not base_url:
        return []
    root = base_url[:-3] if base_url.endswith("/v1") else base_url
    return [
        ("props", f"{root}/props"),
        (
            "models",
            f"{base_url}/models"
            if base_url.endswith("/v1")
            else f"{base_url}/v1/models",
        ),
    ]


def _read_json(url: str, *, api_key: str | None) -> Any:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _probe_enabled(config: Any, provider_key: str) -> bool:
    if provider_key not in {"openai_compatible_local", "sglang"}:
        return False
    value = _config_get(config, f"{provider_key}.context_budget.probe_server", True)
    return _config_bool(value, True)


def _response_tokens(
    *,
    config: Any,
    provider_key: str,
    requested_max_tokens: int | None,
    context_window_tokens: int,
    response_tokens_override: int | None = None,
) -> int:
    configured = _parse_int(
        _config_get(config, f"{provider_key}.context_budget.response_reserve_tokens")
    )
    requested = _parse_int(requested_max_tokens)
    # The reserve is a prompt-planning value, not a reason to cap a
    # 262k-context local model at 1024 output tokens.  Scale the floor with
    # the window so tool-result listings can actually be written out.
    window_floor = min(8192, max(DEFAULT_RESPONSE_TOKENS, context_window_tokens // 16))
    raw = requested or max(configured or 0, window_floor)
    scoped_upper = _parse_int(response_tokens_override)
    upper = max(
        256,
        min(
            scoped_upper if scoped_upper is not None else 4096,
            int(context_window_tokens * 0.35),
        ),
    )
    return _clamp_int(raw, 256, upper)


def _chars_per_token(
    config: Any,
    provider_key: str,
    *,
    context_window_tokens: int,
) -> float:
    value = _config_get(config, f"{provider_key}.context_budget.chars_per_token")
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = DEFAULT_CHARS_PER_TOKEN
    bounded = min(4.0, max(1.0, parsed))
    if provider_key in {"openai_compatible_local", "sglang"}:
        if context_window_tokens <= 16384:
            return min(bounded, DEFAULT_CHARS_PER_TOKEN)
        if context_window_tokens <= 32768:
            return min(bounded, 1.4)
    return bounded


def _fallback_context_window_tokens(provider_key: str) -> int:
    if provider_key in {"deepseek", "deepinfra"}:
        return 1048576
    if provider_key in {"openai_compatible_local", "sglang"}:
        return DEFAULT_LOCAL_CONTEXT_WINDOW_TOKENS
    return DEFAULT_REMOTE_CONTEXT_WINDOW_TOKENS


def _matching_model_payload(items: list[Any], model_name: str | None) -> Any | None:
    if not model_name:
        return items[0] if items else None
    normalized = str(model_name).casefold()
    for item in items:
        if not isinstance(item, dict):
            continue
        candidate = str(item.get("id") or item.get("name") or item.get("model") or "")
        if candidate.casefold() == normalized:
            return item
    return None


def _find_context_field(value: Any) -> int | None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).casefold() in _CONTEXT_FIELD_NAMES:
                parsed = _parse_int(item)
                if parsed:
                    return _bounded_context_tokens(parsed)
        for item in value.values():
            found = _find_context_field(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_context_field(item)
            if found:
                return found
    return None


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, dict):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value
    if hasattr(config, "get"):
        return config.get(key, default)
    return default


def _config_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() not in {"0", "false", "no", "off"}


def _parse_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, float) and (
        not math.isfinite(value) or not value.is_integer()
    ):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed > 0 else None


def _bounded_context_tokens(value: int) -> int:
    return _clamp_int(value, MIN_CONTEXT_WINDOW_TOKENS, MAX_CONTEXT_WINDOW_TOKENS)


def _clamp_int(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(int(value), maximum))
