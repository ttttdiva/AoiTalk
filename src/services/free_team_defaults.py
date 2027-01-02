"""Free Teamの候補、quota、pool。設定ファイルには保存しない。

Free Team は Agent の topology を所有しない。credential・quota・候補は
初回にここから DB へ入り、以降は DB の行が正になる。pool はここが正である。
役割から pool への解決は ``model_roles`` が所有する。
"""

from __future__ import annotations

import copy
from typing import Any

from src.llm.codex_models import CODEX_DEFAULT_MODEL
from ..llm.gemini_model_contract import (
    GEMINI_NEON_CANDIDATE_ID,
    GEMINI_NEON_HIGH_EFFORT,
    GEMINI_NEON_LEASE_OUTPUT_LIMIT,
    GEMINI_NEON_MODEL,
    GEMINI_SYNCHRONOUS_OUTPUT_LIMITS,
)


OPENROUTER_FREE_DAILY_LIMIT = 1000
OPENROUTER_SAFETY_MARGIN_REQUESTS = 2


_GEMINI_FLASH = [f"gemini-free-model:{name}" for name in ("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash")]
_GEMINI_LITE = [f"gemini-free-model:{name}" for name in (
    "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemma-4-31b-it", "gemma-4-26b-a4b-it")]

_PROFILE_TEMPLATE: dict[str, Any] = {
    "display_name": "無料Team",
    "max_fallbacks": 6,
    "credential_profiles": {
        "openai-complimentary": {
            "display_name": "OpenAI共有キー参照（legacy FK）",
            "provider": "openai",
            "authentication_type": "api_key",
            "billing_mode": "complimentary",
            "privacy_class": "standard",
            "enabled": False,
        },
        "gemini-free": {
            "display_name": "Gemini Free Tier",
            "provider": "gemini",
            "authentication_type": "api_key",
            "environment_variable": "GEMINI_FREE_API_KEY",
            "billing_mode": "free_tier",
            "privacy_class": "standard",
        },
        "openrouter-free": {
            "display_name": "OpenRouter Free",
            "provider": "openrouter",
            "authentication_type": "api_key",
            "environment_variable": "OPENROUTER_API_KEY",
            "base_url": "https://openrouter.ai/api/v1",
            "billing_mode": "free_tier",
            "privacy_class": "standard",
        },
        "gemini-promo": {
            "display_name": "Gemini プロモーションクレジット",
            "provider": "gemini",
            "authentication_type": "api_key",
            "environment_variable": "GEMINI_PROMO_API_KEY",
            "billing_mode": "promo_credit",
            "privacy_class": "standard",
        },
        "mistral-vibe-cli": {
            "display_name": "Mistral Vibe CLI (subscription)",
            "provider": "mistral-vibe-cli",
            "authentication_type": "cli",
            "cli_auth_reference": "vibe",
            "billing_mode": "subscription_cli",
            "privacy_class": "local_cli",
        },
        "mistral-pro-api": {
            "display_name": "Mistral Pro API (included usage)",
            "provider": "mistral",
            "authentication_type": "api_key",
            "environment_variable": "MISTRAL_FREE_API_KEY",
            "base_url": "https://api.mistral.ai/v1",
            "billing_mode": "subscription_api",
            "privacy_class": "standard",
        },
        "codex-spark": {
            "display_name": "Codex CLI / Spark",
            "provider": "codex-cli",
            "authentication_type": "cli",
            "cli_auth_reference": "codex",
            "billing_mode": "subscription_cli",
            "privacy_class": "local_cli",
        },
        "antigravity-cli": {
            "display_name": "Antigravity CLI",
            "provider": "antigravity-cli",
            "authentication_type": "cli",
            "cli_auth_reference": "agy",
            "billing_mode": "subscription_cli",
            "privacy_class": "local_cli",
        },
        "grok-cli": {
            "display_name": "Grok Build CLI",
            "provider": "grok-cli",
            "authentication_type": "cli",
            "cli_auth_reference": "grok",
            "billing_mode": "subscription_cli",
            "privacy_class": "local_cli",
        },
    },
    "quota_pools": {
        "openai-sol-daily": {"credential_profile_id": "openai-complimentary", "metric_type": "total_tokens", "limit": 1_000_000, "safety_margin_units": 0, "reset_policy": {"kind": "daily", "timezone": "UTC", "hour": 0}},
        "openai-luna-daily": {"credential_profile_id": "openai-complimentary", "metric_type": "total_tokens", "limit": 10_000_000, "safety_margin_units": 30_000, "reset_policy": {"kind": "daily", "timezone": "UTC", "hour": 0}},
        "openrouter-free-rpm": {"credential_profile_id": "openrouter-free", "metric_type": "rpm", "limit": 20, "reset_policy": {"kind": "minute"}},
        "openrouter-free-rpd": {"credential_profile_id": "openrouter-free", "metric_type": "rpd", "limit": 1000, "safety_margin_units": 2, "reset_policy": {"kind": "daily", "timezone": "UTC", "hour": 0}},
        "gemini-promo-monthly-usd": {"credential_profile_id": "gemini-promo", "metric_type": "usd", "limit": 10, "safety_margin_ratio": 0.01, "reset_policy": {"kind": "monthly", "timezone": "UTC", "day": 1, "hour": 0}},
        # Monthly spend is verified by the official MCP before each API send.
        "mistral-api-local": {"credential_profile_id": "mistral-pro-api", "metric_type": "concurrency", "limit": 1, "reset_policy": {"kind": "none"}},
        "mistral-vibe-local": {"credential_profile_id": "mistral-vibe-cli", "metric_type": "concurrency", "limit": 1, "reset_policy": {"kind": "none"}},
        "codex-spark-local": {"credential_profile_id": "codex-spark", "metric_type": "concurrency", "limit": 1, "reset_policy": {"kind": "none"}},
        "antigravity-local": {"credential_profile_id": "antigravity-cli", "metric_type": "concurrency", "limit": 1, "reset_policy": {"kind": "none"}},
        "grok-local": {"credential_profile_id": "grok-cli", "metric_type": "concurrency", "limit": 1, "reset_policy": {"kind": "none"}},
    },
    "candidates": {
        "openai-luna": {"credential_profile_id": "openai-complimentary", "provider": "openai", "model": "gpt-5.6-luna", "effort": "max", "priority": 10, "quota_pool_ids": ["openai-luna-daily"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "heavy", "max_input_tokens": 196000, "max_output_tokens": 4096, "tool_call_policy": {"complimentary_tool_calls_allowed": False}},
        "openai-sol": {"credential_profile_id": "openai-complimentary", "provider": "openai", "model": "gpt-6.1-sol", "effort": "high", "priority": 11, "quota_pool_ids": ["openai-sol-daily"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "heavy", "max_input_tokens": 196000, "max_output_tokens": 4096, "tool_call_policy": {"complimentary_tool_calls_allowed": False}},
        "openrouter-free-router": {"credential_profile_id": "openrouter-free", "provider": "openrouter", "model": "openrouter/free", "priority": 30, "quota_pool_ids": ["openrouter-free-rpm", "openrouter-free-rpd"], "capabilities": ["text", "tools", "coding"], "quality_class": "standard", "max_input_tokens": 32000, "max_output_tokens": 2048, "provider_options": {"max_price": 0, "allow_fallbacks": False, "require_free": True}},
        "gemini-promo-3-flash": {"credential_profile_id": "gemini-promo", "provider": "gemini", "model": "gemini-3-flash-preview", "priority": 38, "quota_pool_ids": ["gemini-promo-monthly-usd"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "standard", "max_input_tokens": 100000, "max_output_tokens": GEMINI_SYNCHRONOUS_OUTPUT_LIMITS["gemini-3-flash-preview"]},
        "gemini-promo-3.1-flash-lite": {"credential_profile_id": "gemini-promo", "provider": "gemini", "model": "gemini-3.1-flash-lite", "priority": 39, "quota_pool_ids": ["gemini-promo-monthly-usd"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "light", "max_input_tokens": 100000, "max_output_tokens": GEMINI_SYNCHRONOUS_OUTPUT_LIMITS["gemini-3.1-flash-lite"]},
        "gemini-promo-3.5-flash-lite": {"credential_profile_id": "gemini-promo", "provider": "gemini", "model": "gemini-3.5-flash-lite", "priority": 37, "quota_pool_ids": ["gemini-promo-monthly-usd"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "light", "max_input_tokens": 100000, "max_output_tokens": GEMINI_SYNCHRONOUS_OUTPUT_LIMITS["gemini-3.5-flash-lite"]},
        "gemini-promo-3.8-flash": {"credential_profile_id": "gemini-promo", "provider": "gemini", "model": "gemini-3.8-flash", "priority": 36, "quota_pool_ids": ["gemini-promo-monthly-usd"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "standard", "max_input_tokens": 100000, "max_output_tokens": GEMINI_SYNCHRONOUS_OUTPUT_LIMITS["gemini-3.8-flash"]},
        GEMINI_NEON_CANDIDATE_ID: {"credential_profile_id": "gemini-promo", "provider": "gemini", "model": GEMINI_NEON_MODEL, "effort": GEMINI_NEON_HIGH_EFFORT, "priority": 41, "quota_pool_ids": ["gemini-promo-monthly-usd"], "capabilities": ["text", "tools", "structured_output", "coding", "long_context"], "quality_class": "heavy", "max_input_tokens": 100000, "max_output_tokens": GEMINI_NEON_LEASE_OUTPUT_LIMIT},
        "gemini-promo-4-argon": {"credential_profile_id": "gemini-promo", "provider": "gemini", "model": "gemini-4-argon", "priority": 42, "quota_pool_ids": ["gemini-promo-monthly-usd"], "capabilities": ["text", "structured_output", "coding", "long_context"], "quality_class": "heavy", "max_input_tokens": 100000, "max_output_tokens": GEMINI_SYNCHRONOUS_OUTPUT_LIMITS["gemini-4-argon"]},
        "mistral-vibe-large": {"credential_profile_id": "mistral-vibe-cli", "provider": "mistral-vibe-cli", "model": "mistral-large-4-0", "priority": 80, "quota_pool_ids": ["mistral-vibe-local"], "capabilities": ["text", "tools", "coding", "long_context"], "quality_class": "standard", "max_input_tokens": 100000, "max_output_tokens": 4096},
        "mistral-vibe-deepseek": {"credential_profile_id": "mistral-vibe-cli", "provider": "mistral-vibe-cli", "model": "deepseek-v4-1-flash-1017", "priority": 81, "quota_pool_ids": ["mistral-vibe-local"], "capabilities": ["text", "tools", "coding", "long_context"], "quality_class": "standard", "max_input_tokens": 100000, "max_output_tokens": 4096},
        "mistral-vibe-glm": {"credential_profile_id": "mistral-vibe-cli", "provider": "mistral-vibe-cli", "model": "zai-glm-5-3-flash", "priority": 82, "quota_pool_ids": ["mistral-vibe-local"], "capabilities": ["text", "tools", "coding", "long_context"], "quality_class": "standard", "max_input_tokens": 100000, "max_output_tokens": 4096},
        "mistral-pro-api-deepseek-flash": {"credential_profile_id": "mistral-pro-api", "provider": "mistral", "model": "deepseek-v4-1-flash-1017", "priority": 90, "quota_pool_ids": ["mistral-api-local"], "capabilities": ["text", "tools", "coding"], "quality_class": "standard", "max_input_tokens": 32768, "max_output_tokens": 4096, "provider_options": {"input_usd_per_million": "0.30", "output_usd_per_million": "1.20"}},
        "mistral-pro-api-glm-flash": {"credential_profile_id": "mistral-pro-api", "provider": "mistral", "model": "zai-glm-5-3-flash", "priority": 91, "quota_pool_ids": ["mistral-api-local"], "capabilities": ["text", "tools", "coding"], "quality_class": "standard", "max_input_tokens": 32768, "max_output_tokens": 4096, "provider_options": {"input_usd_per_million": "0.15", "output_usd_per_million": "0.50"}},
        "codex-spark": {"credential_profile_id": "codex-spark", "provider": "codex-cli", "model": CODEX_DEFAULT_MODEL, "priority": 50, "quota_pool_ids": ["codex-spark-local"], "capabilities": ["text", "tools", "coding", "long_context"], "quality_class": "coding", "max_input_tokens": 100000, "max_output_tokens": 4096},
        "antigravity": {"credential_profile_id": "antigravity-cli", "provider": "antigravity-cli", "model": "default", "priority": 60, "quota_pool_ids": ["antigravity-local"], "capabilities": ["text", "tools", "coding"], "quality_class": "standard", "max_input_tokens": 64000, "max_output_tokens": 4096},
        "grok-build": {"credential_profile_id": "grok-cli", "provider": "grok-cli", "model": "grok-4.7", "priority": 70, "quota_pool_ids": ["grok-local"], "capabilities": ["text", "tools", "coding"], "quality_class": "unstable", "max_input_tokens": 32000, "max_output_tokens": 2048},
    },
    "pools": {
        "mistral-api": {"tool_mode": "disabled", "candidate_ids": ["mistral-pro-api-*"]},
        "coordinator": {"tool_mode": "auto", "candidate_ids": ["openai-luna", "openai-sol", *_GEMINI_FLASH, "openrouter-free-*", "gemini-promo-4-neon-high", "codex-spark", "antigravity", "grok-build"]},
        "heavy": {"tool_mode": "disabled", "candidate_ids": ["openai-sol", "openai-luna", *_GEMINI_FLASH, "openrouter-free-*", "gemini-promo-4-neon-high", "codex-spark"]},
        "light": {"tool_mode": "required", "candidate_ids": [*_GEMINI_LITE, *_GEMINI_FLASH, "openrouter-free-*", "openai-luna", "codex-spark", "antigravity", "grok-build"]},
        "coding": {"tool_mode": "required", "candidate_ids": ["openrouter-free-*", *_GEMINI_FLASH, "codex-spark", "antigravity", "grok-build"]},
        "tool-executor": {"tool_mode": "required", "candidate_ids": [*_GEMINI_FLASH, "openrouter-free-*", "codex-spark", "antigravity", "grok-build"]},
        "vision": {"tool_mode": "required", "candidate_ids": [*_GEMINI_FLASH]},
        "gemini-free": {"tool_mode": "disabled", "candidate_ids": [*_GEMINI_FLASH, *_GEMINI_LITE]},
    },
}


def free_team_profile() -> dict[str, Any]:
    """呼び出し側が安全に編集できる写しを返す。"""

    from ..llm.gemini_free_models import MODELS, FREE_INPUT_LIMIT
    profile = copy.deepcopy(_PROFILE_TEMPLATE)
    for index, item in enumerate(MODELS):
        for metric, quota_id in zip(("rpm", "tpm", "rpd"), item.quota_ids):
            # RPM/TPM are enforced by Google (an agent turn may book eight
            # sends); RPD is additionally bounded in our shared ledger.
            policy = {"kind": "minute" if metric != "rpd" else "daily"}
            if metric == "rpd":
                policy.update(timezone="America/Los_Angeles", hour=0)
            else:
                policy["local_cap_mode"] = "provider"
            profile["quota_pools"][quota_id] = {
                "credential_profile_id": "gemini-free", "metric_type": metric,
                "limit": {"rpm": item.rpm, "tpm": 0, "rpd": item.rpd}[metric], "reset_policy": policy,
            }
        profile["candidates"][item.candidate_id] = {
            "credential_profile_id": "gemini-free", "provider": "gemini", "model": item.id,
            "priority": 20 + index, "quota_pool_ids": list(item.quota_ids),
            "capabilities": ["text", "tools", "structured_output", "coding", "long_context", "vision"],
            "quality_class": "standard" if index < 4 else "light", "max_input_tokens": FREE_INPUT_LIMIT,
            "max_output_tokens": item.output, "provider_options": {"concurrency_limit": 1 if index < 4 else 2},
        }
        profile["pools"][item.pool_id] = {"tool_mode": "auto", "candidate_ids": [item.candidate_id]}
    return profile
