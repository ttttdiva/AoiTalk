"""``run_native_agent_once`` に渡す接続先（モデル提供元ごとの鍵とエンドポイント）を解決する。"""
from __future__ import annotations

import os
from typing import Any

from .deployment_resolver import is_retired_model
from .openai_compatible_local_profiles import openai_compatible_local_base_url
from .sglang_url import resolve_sglang_base_url


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, dict):
        if key in config:
            return config.get(key, default)
        current: Any = config
        for part in key.split("."):
            if not isinstance(current, dict) or part not in current:
                return default
            current = current[part]
        return current
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except Exception:
            return default
    return default


def _first_config_value(
    config: Any,
    keys: tuple[str, ...],
    *,
    env_keys: tuple[str, ...] = (),
    default: Any = None,
) -> Any:
    """Resolve a non-empty provider setting without exposing its value.

    ``Config.get`` already supports dotted paths, while test and legacy
    callers commonly pass a plain dictionary.  Keeping the lookup in this
    small helper makes the transport resolver below follow the same
    persisted-config/environment precedence used by the regular LLM factory.
    """

    for key in keys:
        value = _config_get(config, key)
        if value is not None and (
            not isinstance(value, str) or value.strip()
        ):
            return value
    for env_key in env_keys:
        value = os.getenv(env_key)
        if value is not None and (
            not isinstance(value, str) or value.strip()
        ):
            return value
    return default


def _ensure_v1_base_url(value: Any, default: str) -> str:
    clean = str(value or default).strip().rstrip("/")
    if not clean.endswith("/v1"):
        clean = f"{clean}/v1"
    return clean


def _normalized_model(value: Any) -> str:
    """Normalize Character/Main model strings before transport selection."""

    return str(value or "").strip()


# ``native_runtime`` implements chat-completions for these provider labels.
_NATIVE_GROUP_PROVIDERS = frozenset(
    {
        "openai",
        "gemini",
        "openrouter",
        "deepseek",
        "deepinfra",
        "kimi",
        "ollama",
        "sglang",
        "openai_compatible_local",
    }
)

def _resolve_native_transport(
    config: Any,
    provider: str,
    *,
    model: str,
    char_data: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Resolve the exact OpenAI-compatible transport used by native runtime.

    ``run_native_agent_once`` defaults to the official OpenAI transport.  The
    group-chat path must therefore provide provider-specific credentials and
    endpoint explicitly; otherwise an OpenRouter/DeepSeek (or local) request
    would be sent to OpenAI while being billed as the configured provider.
    Returned credentials are consumed only by the SDK call and are never put
    in usage metadata or logs.
    """

    char_data = char_data or {}
    if not _normalized_model(model) or is_retired_model(model):
        raise ValueError(
            "A safe model must be resolved before constructing a native transport"
        )
    requested = str(provider or "openai").strip().lower() or "openai"
    # ``native_runtime`` implements chat-completions for these provider labels.
    # Unknown/CLI labels cannot be dispatched by this function, so use the
    # actual default OpenAI transport and persist that effective label instead
    # of claiming that a CLI/backend request was made.
    if requested not in _NATIVE_GROUP_PROVIDERS:
        raise ValueError(
            f"Unsupported group-chat provider '{requested}'; refusing to "
            "fall back to the official OpenAI transport."
        )
    effective = requested

    # Character-level endpoint/key overrides are accepted for deployments
    # that attach provider settings to the character record.  They are read
    # only for transport construction and never persisted.
    char_api_key = char_data.get("api_key")
    char_base_url = char_data.get("base_url")

    if effective == "openrouter":
        api_key = char_api_key or _first_config_value(
            config,
            ("openrouter_api_key",),
            env_keys=("OPENROUTER_API_KEY",),
        )
        base_url = char_base_url or _first_config_value(
            config,
            ("openrouter.base_url", "openrouter_base_url"),
            env_keys=("OPENROUTER_BASE_URL",),
            default="https://openrouter.ai/api/v1",
        )
        site_url = _first_config_value(
            config,
            ("openrouter.site_url", "openrouter_site_url"),
            env_keys=("OPENROUTER_SITE_URL", "OPENROUTER_HTTP_REFERER"),
        )
        app_name = _first_config_value(
            config,
            ("openrouter.app_name", "openrouter_app_name"),
            env_keys=("OPENROUTER_APP_NAME",),
            default="AoiTalk",
        )
        headers: dict[str, str] = {}
        if site_url:
            headers["HTTP-Referer"] = str(site_url)
        if app_name:
            headers["X-Title"] = str(app_name)
        return effective, {
            "api_key": api_key or "dummy",
            "base_url": str(base_url).rstrip("/"),
            "default_headers": headers or None,
        }

    if effective == "deepseek":
        base_url = char_base_url or _config_get(config, "deepseek_base_url")
        if not base_url:
            base_url = os.getenv("DEEPSEEK_BASE_URL")
        if not base_url:
            base_url = _config_get(config, "deepseek.base_url")
        return effective, {
            "api_key": char_api_key
            or _first_config_value(
                config,
                ("deepseek_api_key",),
                env_keys=("DEEPSEEK_API_KEY",),
                default="dummy",
            ),
            "base_url": str(base_url or "https://api.deepseek.com").rstrip("/"),
            "default_headers": None,
        }

    if effective == "deepinfra":
        return effective, {
            "api_key": char_api_key
            or _first_config_value(
                config,
                ("deepinfra_api_key",),
                env_keys=("DEEPINFRA_TOKEN",),
                default="dummy",
            ),
            "base_url": str(
                char_base_url
                or _first_config_value(
                    config,
                    ("deepinfra.base_url", "deepinfra_base_url"),
                    env_keys=("DEEPINFRA_BASE_URL",),
                    default="https://api.deepinfra.com/v1/openai",
                )
            ).rstrip("/"),
            "default_headers": None,
        }

    if effective == "kimi":
        base_url = char_base_url or _config_get(config, "kimi_base_url")
        if not base_url:
            base_url = os.getenv("MOONSHOT_BASE_URL")
        if not base_url:
            base_url = _config_get(config, "kimi.base_url")
        return effective, {
            "api_key": char_api_key
            or _first_config_value(
                config,
                ("kimi_api_key",),
                env_keys=("MOONSHOT_API_KEY",),
                default="dummy",
            ),
            "base_url": str(base_url or "https://api.moonshot.ai/v1").rstrip("/"),
            "default_headers": None,
        }

    if effective == "gemini":
        raise ValueError("gemini_wire_lease_unverified")

    if effective == "ollama":
        base_url = char_base_url or _config_get(config, "runtime.target_base_url")
        if not base_url:
            base_url = os.getenv("OLLAMA_BASE_URL")
        if not base_url:
            base_url = _config_get(config, "ollama_base_url")
        if not base_url:
            base_url = _config_get(config, "ollama.base_url")
        api_key = char_api_key or _config_get(config, "runtime.target_api_key")
        if not api_key:
            api_key = os.getenv("OLLAMA_API_KEY")
        if not api_key:
            api_key = _config_get(config, "ollama_api_key")
        if not api_key:
            api_key = _config_get(config, "ollama.api_key")
        return effective, {
            "api_key": api_key or "ollama",
            "base_url": _ensure_v1_base_url(
                base_url, "http://127.0.0.1:11434/v1"
            ),
            "default_headers": None,
        }

    if effective == "sglang":
        base_url = char_base_url or _first_config_value(
            config,
            ("runtime.target_base_url", "sglang_base_url", "sglang.base_url"),
            env_keys=("SGLANG_BASE_URL",),
        )
        return effective, {
            "api_key": char_api_key
            or _first_config_value(
                config,
                ("runtime.target_api_key", "sglang_api_key"),
                env_keys=("SGLANG_API_KEY",),
                default="dummy",
            ),
            "base_url": (
                _ensure_v1_base_url(base_url, "http://127.0.0.1:30000/v1")
                if base_url
                else resolve_sglang_base_url(config)
            ),
            "default_headers": None,
        }

    if effective == "openai_compatible_local":
        base_url = char_base_url or _config_get(config, "runtime.target_base_url")
        if not base_url:
            base_url = openai_compatible_local_base_url(config, model=model)
        from .openai_compatible_local_profiles import local_api_key_for_url

        return effective, {
            "api_key": char_api_key or local_api_key_for_url(config, base_url) or "dummy",
            "base_url": _ensure_v1_base_url(
                base_url, "http://127.0.0.1:8080/v1"
            ),
            "default_headers": None,
        }

    # Official OpenAI.  The SDK itself also understands OPENAI_API_KEY, but
    # passing the resolved value avoids accidentally using a different
    # provider key when a custom base URL is configured.
    return effective, {
        "api_key": char_api_key
        or _first_config_value(
            config,
            ("openai_api_key",),
            env_keys=("OPENAI_API_KEY",),
        ),
        "base_url": char_base_url
        or _first_config_value(
            config,
            ("openai.base_url", "openai_base_url"),
            env_keys=("OPENAI_BASE_URL",),
        ),
        "default_headers": None,
    }
