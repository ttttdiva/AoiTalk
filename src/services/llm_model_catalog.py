"""LLM model catalog helpers for settings UI."""

from __future__ import annotations

import errno
import json
import math
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Mapping
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.llm.codex_models import CODEX_DEFAULT_MODEL
from src.services.model_purpose import model_purposes
from src.services import cli_account_models

from src.llm.provider_mode_adapters import (
    FAST_THINKING_MODE_OPTIONS,
    ollama_mode_options_for_model,
)
from src.llm.provider_capabilities import ProviderCapabilities
from src.services.provider_runtime_ownership import (
    enrich_provider_payload,
    provider_runtime_ownership,
)
from src.services.local_llm_runtime_manager import ManagedLocalRuntimeManager
from src.services.local_llm_paths import (
    canonicalize_llama_cpp_model_root_override,
    resolve_llama_cpp_model_root,
)
from src.llm.deployment_resolver import is_retired_model, resolve_llm_deployment
from src.llm.sglang_url import enterprise_sglang_model, resolve_sglang_base_url
from src.llm.basalt_profile import basalt_model_options, basalt_pack, basalt_pack_key, is_basalt_model
from src.llm.openai_compatible_local_profiles import (
    FREETOKEN_DEFAULT_HOST,
    FREETOKEN_DEFAULT_PORT,
    freetoken_model_profile,
    freetoken_model_profiles,
    strata_model_profile,
    strata_model_profiles,
    managed_local_runtime_for_model,
    LLAMA_CPP_DEFAULT_CONTEXT_SIZE,
    LLAMA_CPP_DEFAULT_GPU_LAYERS,
    LLAMA_CPP_DEFAULT_HOST,
    LLAMA_CPP_DEFAULT_PORT,
    LLAMA_CPP_DEFAULT_READINESS_TIMEOUT,
    LLAMA_CPP_QWEN4_MODEL_ALIAS,
    # edition:personal begin personal
    STRATA_QWEN4_UD_MODEL_ID,
    # edition:personal end personal
    STRATA_QWEN4_UNBOUND_MODEL_ID,
    llama_cpp_model_profile,
    llama_cpp_profile_capabilities,
    llama_cpp_model_profiles,
    llama_cpp_profile_legacy_kind,
    llama_cpp_reasoning_effort_default,
    llama_cpp_reasoning_effort_metadata,
    llama_cpp_reasoning_effort_options,
    llama_cpp_thinking_mode,
    llama_cpp_runtime_declared,
    macos_openai_compatible_local_model_options,
    local_api_key_for_url,
    local_server_profile_for_model,
    openai_compatible_local_base_url,
    openai_compatible_local_discovery_base_urls,
)
from src.llm.openai_model_context_registry import (
    openai_model_context_spec,
)
from ..llm.opencode_go import catalog_models as opencode_go_catalog_models
from ..llm.cli_backends.opencode_free import catalog_models as opencode_free_catalog_models
from ..llm import provider_extensions

LLM_PROVIDER_LABELS = {
    "gemini": "Gemini API",
    "openai": "OpenAI API",
    "openrouter": "OpenRouter",
    "deepseek": "DeepSeek API",
    "deepinfra": "DeepInfra",
    # edition:personal begin free-team
    "hiapi": "HiAPI",
    # edition:personal end free-team
    "opencode-go": "OpenCode Go",
    "mistral": "Mistral API (included usage)",
    "kimi": "Kimi API",
    # edition:personal begin free-team
    **{pid: spec.label for pid, spec in provider_extensions.PROVIDERS.items()},
    # edition:personal end free-team
    "ollama": "Ollama",
    "sglang": "SGLang",
    "openai_compatible_local": "ローカルLLM",
    "codex-cli": "Codex CLI",
    "claude-cli": "Claude Code",
    "antigravity-cli": "Antigravity CLI",
    "grok-cli": "Grok Build CLI",
    "mistral-vibe-cli": "Mistral Vibe CLI",
    "opencode-free-cli": "OpenCode Free CLI",
    # edition:personal begin personal-ai
    "grok-bot": "Grok Bot",
    # edition:personal end personal-ai
}

LLM_ENGINE_OPTIONS = [
    {
        "provider": "gemini",
        "model": "gemini-3-flash-preview",
        "label": "Gemini 3 Flash Preview",
    },
    {
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "label": "Gemini 2.5 Flash",
    },
    {
        "provider": "gemini",
        "model": "gemini-2.5-pro",
        "label": "Gemini 2.5 Pro",
    },
    {"provider": "openai", "model": "gpt-4o", "label": "GPT-4o"},
    {"provider": "openai", "model": "gpt-5.5", "label": "GPT-5.5"},
]

PROVIDER_MODEL_CONFIG_KEYS = {
    "gemini": ("gemini.model", "gemini_model"),
    "openai": ("openai.model", "openai_model"),
    "openrouter": ("openrouter.model", "openrouter_model"),
    "deepseek": ("deepseek.model", "deepseek_model"),
    "deepinfra": ("deepinfra.model", "deepinfra_model"),
    # edition:personal begin free-team
    "hiapi": ("hiapi.model", "hiapi_model"),
    # edition:personal end free-team
    "opencode-go": ("opencode-go.model",),
    "mistral": ("mistral.model",),
    "kimi": ("kimi.model", "kimi_model"),
    # edition:personal begin free-team
    **{pid: (spec.model_config,) for pid, spec in provider_extensions.PROVIDERS.items()},
    # edition:personal end free-team
    "ollama": ("ollama.model", "ollama_model"),
    "sglang": ("sglang.model", "sglang_model"),
    "openai_compatible_local": (
        "openai_compatible_local.model",
        "openai_compatible_local_model",
    ),
    "codex-cli": ("codex_cli.model", "codex_model"),
    "claude-cli": ("claude_cli.model", "claude_model"),
    "antigravity-cli": ("antigravity_cli.model", "antigravity_cli_model"),
    "grok-cli": ("grok_cli.model", "grok_cli_model"),
    "mistral-vibe-cli": ("mistral_vibe.model",),
    "opencode-free-cli": ("opencode_free.model",),
}

PROVIDER_ORDER = [
    "openai",
    "gemini",
    "openrouter",
    "deepseek",
    "deepinfra",
    # edition:personal begin free-team
    "hiapi",
    # edition:personal end free-team
    "opencode-go",
    "mistral",
    "kimi",
    # edition:personal begin free-team
    *provider_extensions.PROVIDER_IDS,
    # edition:personal end free-team
    "ollama",
    "sglang",
    "openai_compatible_local",
    "codex-cli",
    "claude-cli",
    "antigravity-cli",
    "grok-cli",
    "mistral-vibe-cli",
    "opencode-free-cli",
]

# These providers have names users expect to find in Chat, but no supported
# ordinary-Chat send/history adapter is currently connected. Keep them in a
# separate status projection so settings/model discovery does not treat them
# as configured LLM engines.
CHAT_PROVIDER_STATUS_CATALOG = (
    # edition:personal begin personal-ai
    {
        "id": "gpt-dots",
        "label": "GPT dots",
        "chat_status": {
            "state": "unavailable",
            "label": "未接続",
            "selectable": False,
            "message": (
                "GPT dotsはAoiDotsのカンバンの担当としてだけ使えます。通常Chatから送る経路はありません。"
            ),
            "required_configuration": (
                "承認済みのChat送信経路と、このChatの所有者確認済みbindingが必要です。"
            ),
        },
    },
    {
        "id": "grok-bot",
        "label": "Grok Bot",
        "chat_status": {
            "state": "unavailable",
            "label": "Chat未接続",
            "selectable": False,
            "message": (
                "Grok BotはGrok Build CLIとは別サービスです。通常Chat向けのGrok Bot bindingが有効ではありません。"
            ),
            "required_configuration": (
                "設定 grok_bot_chat に、対象Grok Bot・所有者別generationのbindingが必要です。"
            ),
        },
    },
    {
        "id": "muse-remote",
        "label": "Muse",
        "chat_status": {
            "state": "unavailable",
            "label": "Chat route 未設定",
            "selectable": False,
            "message": (
                "Museのremote接続は、AgentRevisionのchat役割に設定されたMuse routeと、"
                "所有者別の通常Chat adapterが必要です。"
            ),
            "required_configuration": (
                "Chat会話に結び付いた所有者別Museセッションadapterが必要です。"
            ),
        },
    },
    # edition:personal end personal-ai
)



# edition:personal begin personal-ai
def _grok_bot_chat_projection(
    cfg: Any, deployment: Any
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Grok Botを有効bindingがある時だけ選択可能providerとして返す。

    戻り値は ``(provider_payload, chat_status)`` のどちらか一方。bindingが
    無効な場合はproviderを出さず、理由付きのChat statusだけを返す。
    """

    base = next(
        entry for entry in CHAT_PROVIDER_STATUS_CATALOG if entry["id"] == "grok-bot"
    )
    status = dict(base["chat_status"])
    if deployment is not None:
        status["reason_code"] = "DEPLOYMENT_UNSUPPORTED"
        status["message"] = (
            f"{status['message']} Enterprise deployment構成ではGrok Bot Chatを使用しません。"
        )
        return None, status
    try:
        from .grok_bot_chat_service import MODEL_ID, grok_bot_chat_catalog_status

        bound, problem = grok_bot_chat_catalog_status(cfg)
    except Exception:
        bound, problem = False, None
    if not bound:
        status["reason_code"] = problem.code if problem else "BINDING_CHECK_FAILED"
        detail = problem.message if problem else "Grok Bot bindingを確認できませんでした。"
        status["message"] = f"{status['message']} {detail}"
        return None, status
    option = model_option(
        MODEL_ID,
        "Grok Bot",
        description="AoiTalk のネイティブ連携で既存のGrok Botへ送信する通常Chat",
    )
    message = (
        "Grok BotへAoiTalk のネイティブ連携で送信します。処理はGrok Bot側(remote)で行われ、"
        "remoteの完了状態取得と取消には対応していません（取消はAoiTalk側の待機のみ）。"
    )
    payload = {
        "id": "grok-bot",
        "label": "Grok Bot",
        "models": [dict(option)],
        "chat_models": [dict(option)],
        "available_models": [dict(option)],
        "availability": {"state": "available", "error": None},
        "configured_model": MODEL_ID,
        "supports_custom_model": False,
        "capabilities": ProviderCapabilities(
            supports_stream=False,
            supports_tools=False,
            supports_response_format=False,
            supports_model_pull=False,
            supports_model_delete=False,
            supports_extra_body=False,
        ).to_dict(),
        "settings": {},
        "source": "grok_bot_gateway",
        "refreshed": False,
        "cached_at": None,
        "error": None,
        "available": True,
        "unavailable": False,
        "disabled": False,
        "availability_reason": None,
        "chat_status": {
            "state": "available",
            "label": "Gateway接続",
            "selectable": True,
            "message": message,
            "required_configuration": "",
            "reason_code": None,
            "remote_terminal": "unsupported",
            "remote_cancel": "unsupported",
        },
    }
    return payload, None
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _muse_chat_projection(
    cfg: Any, deployment: Any
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Museを通常Chat設定が揃った時だけ選択可能providerとして返す。

    ``(provider_payload, chat_status)`` のどちらか一方。条件不足時は
    providerを出さず、不足設定キー名付きのdisabled statusだけを返す。
    """

    base = next(
        entry for entry in CHAT_PROVIDER_STATUS_CATALOG if entry["id"] == "muse-remote"
    )
    status = dict(base["chat_status"])
    status["required_configuration"] = (
        "cli_development_sessions.enabled、feature remote_server_view、remote_targets.muse の "
        "enabled / egress_enabled / allowed_owner_ids / 認証参照(credential_ref か owner_credential_refs)、"
        "Chat用Agent (chat_agent_id か allowed_agent_ids 1件)、およびそのAgentRevisionのchat routeが必要です。"
    )
    if deployment is not None:
        status["reason_code"] = "DEPLOYMENT_UNSUPPORTED"
        status["message"] = "Enterprise deployment構成ではMuse Chatを使用しません。"
        return None, status
    try:
        from .muse_chat_service import MODEL_ID, muse_chat_catalog_status

        ready, problem = muse_chat_catalog_status(cfg)
    except Exception:
        ready, problem = False, None
    if not ready:
        status["label"] = "Chat未設定"
        status["reason_code"] = problem.code if problem else "CONFIG_CHECK_FAILED"
        status["message"] = (
            "Muse通常Chat adapterは実装済みですが、設定条件を満たしていません。 "
            + (problem.message if problem else "Muse設定を確認できませんでした。")
        )
        return None, status
    option = model_option(
        MODEL_ID,
        "Muse",
        description="所有者専用のMuse side sessionへ自然文で送信する通常Chat",
    )
    payload = {
        "id": "muse-remote",
        "label": "Muse",
        "models": [dict(option)],
        "chat_models": [dict(option)],
        "available_models": [dict(option)],
        "availability": {"state": "available", "error": None},
        "configured_model": MODEL_ID,
        "supports_custom_model": False,
        "capabilities": ProviderCapabilities(
            supports_stream=False,
            supports_tools=False,
            supports_response_format=False,
            supports_model_pull=False,
            supports_model_delete=False,
            supports_extra_body=False,
        ).to_dict(),
        "settings": {},
        "source": "muse_remote_chat",
        "refreshed": False,
        "cached_at": None,
        "error": None,
        "available": True,
        "unavailable": False,
        "disabled": False,
        "availability_reason": None,
        "chat_status": {
            "state": "available",
            "label": "Chat接続",
            "selectable": True,
            "message": (
                "Museへ自然文で送信し、返信をこのChatの履歴に保存します。処理はMuse側(remote)で行われ、"
                "取消はAoiTalk側の待機のみです。開発用tool loopは別機能です。"
            ),
            "required_configuration": "",
            "reason_code": None,
        },
    }
    return payload, None
# edition:personal end personal-ai


def model_supports_vision(provider: str, model: str) -> bool | None:
    """Return known vision support for a provider/model pair.

    True/False is reserved for known cloud model families. None means unknown,
    which callers should treat as requiring the recognition route.
    """
    provider_id = str(provider or "").strip().lower()
    model_id = str(model or "").strip().lower()
    if not provider_id or not model_id:
        return None
    if is_retired_model(model_id):
        return None
    # The makers mark the models that take images with "VL".
    if re.search(r"(^|[-_./])vl([-_.:]|$)", model_id) and provider_id not in {"sglang", "ollama", "openai_compatible_local"}:
        return True
    if provider_id == "openai_compatible_local":
        capabilities = llama_cpp_profile_capabilities(model_id)
        media = capabilities.get("media") if isinstance(capabilities, dict) else None
        if isinstance(media, dict) and isinstance(media.get("image"), bool):
            return media["image"]
        return None
    if provider_id in {"sglang", "ollama"}:
        return None
    if provider_id == "gemini" or provider_id == "routing-profile" and model_id.startswith("gemini-free:"):
        return True
    # CLI backends use file attachments rather than the app's native image
    # payload, so let the media-recognition route prepare the attachment.
    if provider_id in {"codex-cli", "antigravity-cli"}:
        return None
    if provider_id == "openai":
        if model_id == "gpt-6.1-sol" or model_id.startswith(("gpt-4o", "gpt-4.1", "gpt-5", "o3", "o4")):
            return True
        return False
    if provider_id == "openrouter":
        if any(part in model_id for part in ("gpt-4o", "gpt-4.1", "gpt-5", "gemini", "claude-3", "claude-sonnet", "claude-opus")):
            return True
        return None
    if provider_id == "kimi":
        return model_id == "kimi-k3"
    if provider_id == "deepseek":
        return False
    if provider_id == "deepinfra":
        # DeepInfra exposes heterogeneous hosted models.  Keep the answer
        # unknown here and let per-model API metadata decide media support.
        return None
    if provider_id == "claude":
        if "claude-3" in model_id or "sonnet" in model_id or "opus" in model_id:
            return True
        return None
    if provider_id == "grok":
        if "vision" in model_id or "grok-2" in model_id or "grok-4" in model_id:
            return True
        return None
    return None

STATIC_MODEL_CATALOG = {
    "gemini": [
        {
            "id": "gemini-3.1-pro-preview",
            "label": "Gemini 3.1 Pro Preview",
            "description": "複雑な推論・コーディング向け",
        },
        {
            "id": "gemini-3-flash-preview",
            "label": "Gemini 3 Flash Preview",
            "description": "高性能・低コストの汎用モデル",
        },
        {
            "id": "gemini-3.1-flash-lite",
            "label": "Gemini 3.1 Flash-Lite",
            "description": "高速・低コスト",
        },
        {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
        {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
        {
            "id": "gemini-2.5-flash-lite",
            "label": "Gemini 2.5 Flash-Lite",
        },
    ],
    "openai": [
        {"id": "gpt-6.1-sol", "label": "GPT-6.1 Sol"},
        {"id": "gpt-5.6-sol", "label": "GPT-5.6 Sol"},
        {"id": "gpt-5.6-terra", "label": "GPT-5.6 Terra"},
        {"id": "gpt-5.6-luna", "label": "GPT-5.6 Luna"},
        {"id": "gpt-5.5", "label": "GPT-5.5"},
        {"id": "gpt-5.5-pro", "label": "GPT-5.5 pro"},
        {"id": "gpt-5.4", "label": "GPT-5.4"},
        {"id": "gpt-5.4-mini", "label": "GPT-5.4 mini"},
        {"id": "gpt-5.4-nano", "label": "GPT-5.4 nano"},
        {"id": "gpt-5-mini", "label": "GPT-5 mini"},
        {"id": "gpt-4.1", "label": "GPT-4.1"},
    ],
    "openrouter": [
        {"id": "openai/gpt-5.5", "label": "OpenAI: GPT-5.5"},
        {"id": "openai/gpt-5.4", "label": "OpenAI: GPT-5.4"},
        {
            "id": "anthropic/claude-opus-4.1",
            "label": "Anthropic: Claude Opus 4.1",
        },
        {
            "id": "anthropic/claude-sonnet-4.5",
            "label": "Anthropic: Claude Sonnet 4.5",
        },
        {
            "id": "google/gemini-3.1-pro-preview",
            "label": "Google: Gemini 3.1 Pro Preview",
        },
        {
            "id": "google/gemini-2.5-flash",
            "label": "Google: Gemini 2.5 Flash",
        },
        {
            "id": "deepseek/deepseek-v4-flash",
            "label": "DeepSeek V4 Flash (OpenRouter)",
        },
        {
            "id": "deepseek/deepseek-v4.1-flash-1017",
            "label": "DeepSeek V4.1 Flash 1017 (OpenRouter)",
            "context_length": 1048576,
            "supports_tools": True,
        },
    ],
    # edition:personal begin free-team
    "hiapi": [
        {"id": "deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash (HiAPI)"},
        {"id": "deepseek-v4-flash", "label": "DeepSeek V4 Flash (HiAPI)"},
    ],
    # edition:personal end free-team
    "opencode-go": opencode_go_catalog_models(),
    # edition:personal begin free-team
    **{pid: provider_extensions.catalog_models(pid) for pid in provider_extensions.PROVIDER_IDS},
    # edition:personal end free-team
    "mistral": [
        {"id": "deepseek-v4-1-flash-1017", "label": "DeepSeek V4.1 Flash 1017 (Mistral)", "supports_tools": True},
        {"id": "zai-glm-5-3-flash", "label": "GLM 5.3 Flash (Mistral)", "supports_tools": True},
    ],
    "kimi": [
        {
            "id": "kimi-k3",
            "label": "Kimi K3",
            "description": "Moonshot AI公式APIの長文・推論・画像対応モデル",
            "context_length": 1048576,
            "supports_reasoning": True,
            "media": {"image": True, "audio": False},
        },
    ],
    "deepseek": [
        {
            "id": "deepseek-flash",
            "label": "DeepSeek V4.1 Flash",
            "description": "DeepSeek公式APIの高速・低コスト推論モデル",
            "context_length": 1048576,
            "supports_reasoning": True,
            "media": {"image": False, "audio": False},
        },
        {
            "id": "deepseek-v4-pro",
            "label": "DeepSeek V4 Pro",
            "description": "DeepSeek公式APIの高性能推論モデル",
            "context_length": 1048576,
            "supports_reasoning": True,
            "media": {"image": False, "audio": False},
        },
    ],
    "deepinfra": [
        {
            "id": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
            "label": "DeepSeek V4.1 Flash 1017 (DeepInfra)",
            "description": "DeepInfra公式APIの既定推論モデル",
            "context_length": 1048576,
            "supports_reasoning": True,
            "media": {"image": True},
        },
        {
            "id": "deepseek-ai/DeepSeek-V4-Flash",
            "label": "DeepSeek V4 Flash (DeepInfra)",
            "description": "DeepInfra公式APIの高速・低コスト推論モデル",
            "context_length": 1048576,
            "supports_reasoning": True,
            "media": {"image": False, "audio": False},
        },
        {
            "id": "deepseek-ai/DeepSeek-V4-Pro",
            "label": "DeepSeek V4 Pro (DeepInfra)",
            "description": "DeepInfra公式APIの高性能推論モデル",
            "context_length": 1048576,
            "supports_reasoning": True,
            "media": {"image": False, "audio": False},
        },
    ],
    "ollama": [
        {"id": "gpt-oss:20b", "label": "gpt-oss:20b"},
        {"id": "gpt-oss:120b", "label": "gpt-oss:120b"},
        {"id": "deepseek-r1:14b", "label": "deepseek-r1:14b"},
        {"id": "llama3.2:3b", "label": "llama3.2:3b"},
        {"id": "gemma3:12b", "label": "gemma3:12b"},
        {"id": "gemma4:e4b", "label": "gemma4:e4b"},
    ],
    "sglang": [
        {
            "id": "google/gemma-4-E4B-it",
            "label": "Gemma 4 E4B IT",
            "description": "Linux/WSLの初期SGLangモデル（BF16）",
            "context_length": 32768,
            "supports_reasoning": True,
            "media": {"image": True, "audio": False},
        },
        {"id": "openai/gpt-oss-20b", "label": "openai/gpt-oss-20b"},
        {"id": "openai/gpt-oss-120b", "label": "openai/gpt-oss-120b"},
        {"id": "deepseek-ai/DeepSeek-R1", "label": "DeepSeek-R1"},
        {"id": "meta-llama/Llama-3.3-70B-Instruct", "label": "Llama 3.3 70B Instruct"},
        {"id": "default", "label": "default"},
    ],
    "openai_compatible_local": [
        {
            "id": "local-model",
            "label": "カスタムローカルサーバー",
            "description": "AoiTalkでは自動起動せず、Base URLに入力した起動済みOpenAI互換サーバーへ接続",
        },
    ],
    "codex-cli": [
        {"id": "gpt-6.3-astra", "label": "GPT-6.3 Astra", "context_length": 1050000, "max_output_tokens": 128000},
    ],
    "claude-cli": [
        {
            "id": "default",
            "label": "default",
            "description": "Claude Code の既定モデルを使う alias",
        },
        {
            "id": "opus",
            "label": "opus",
            "description": "最新Opusを追従する alias（Anthropic APIでは Opus 5.6。Claude Code v2.1.354 以降）",
        },
        {
            "id": "claude-opus-5-6",
            "label": "Claude Opus 5.6",
            "description": "Opus 5.6 を明示指定（Claude Code v2.1.354 以降）",
            "context_length": 1000000,
            "max_output_tokens": 128000,
        },
        {
            "id": "sonnet",
            "label": "sonnet",
            "description": "最新Sonnetを追従する alias",
        },
        {
            "id": "claude-sonnet-5-6",
            "label": "Claude Sonnet 5.6",
            "description": "Sonnet 5.6 を明示指定",
        },
        {
            "id": "claude-sonnet-5",
            "label": "Claude Sonnet 5",
            "description": "Sonnet 5 を明示指定（Claude Code v2.1.197 以降）",
        },
        {"id": "haiku", "label": "haiku", "description": "Claude Code alias"},
    ],
    "antigravity-cli": [
        {
            "id": "default",
            "label": "default",
            "description": "Antigravity CLI の既定モデルを使用します。",
        },
        # Official CLI slugs (`agy models`), not Gemini API model IDs or display labels.
        {"id": "gemini-4-carbon-low", "label": "Gemini 4 Carbon (Low)", "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。"},
        {"id": "gemini-4-carbon-medium", "label": "Gemini 4 Carbon (Medium)", "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。"},
        {"id": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)", "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。"},
        # https://antigravity.google/docs/cli/headless/
        {
            "id": "gemini-4-neon-high",
            "label": "Gemini 4 Neon (High)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-4-neon-xhigh",
            "label": "Gemini 4 Neon (XHigh)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-4-neon-medium",
            "label": "Gemini 4 Neon (Medium)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-4-neon-low",
            "label": "Gemini 4 Neon (Low)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-4-argon-medium",
            "label": "Gemini 4 Argon (Medium)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-4-argon-high",
            "label": "Gemini 4 Argon (High)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-4-argon-low",
            "label": "Gemini 4 Argon (Low)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-helium-high",
            "label": "Gemini Helium (High)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-helium-xhigh",
            "label": "Gemini Helium (XHigh)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-helium-medium",
            "label": "Gemini Helium (Medium)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-helium-low",
            "label": "Gemini Helium (Low)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-pro-orchestrator-neon",
            "label": "Orchestrator (Neon)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-pro-orchestrator-g1-pro",
            "label": "Orchestrator (Argon)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-3.8-flash-high",
            "label": "Gemini 3.8 Flash (High)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-3.8-flash-medium",
            "label": "Gemini 3.8 Flash (Medium)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
        {
            "id": "gemini-3.8-flash-low",
            "label": "Gemini 3.8 Flash (Low)",
            "description": "Antigravity CLI 公式モデル候補。実際の利用可否はCLIのバージョンとアカウントに依存します。",
        },
    ],
    "opencode-free-cli": opencode_free_catalog_models(),
    "mistral-vibe-cli": [
        {"id": "mistral-large-4-0", "label": "Mistral Large 4 (Vibe)"},
        {"id": "deepseek-v4-1-flash-1017", "label": "DeepSeek V4.1 Flash 1017 (Vibe)"},
        {"id": "zai-glm-5-3-flash", "label": "GLM 5.3 Flash (Vibe)"},
    ],
    "grok-cli": [
        {"id": "grok-4.7", "label": "Grok 4.7"},
        {"id": "grok-4.7-build-fast", "label": "Grok 4.7 Build Fast（2倍消費）"},
        {"id": "grok-4.6", "label": "grok-4.6"},
        {"id": "grok-4.5", "label": "grok-4.5"},
    ],
}


def _llama_cpp_model_catalog_entries() -> List[Dict[str, Any]]:
    """Convert registered llama.cpp profiles into provider model options."""

    entries: List[Dict[str, Any]] = []
    for profile in llama_cpp_model_profiles():
        runtime_profile = dict(profile)
        model_id = str(runtime_profile.get("id") or runtime_profile.get("served_alias") or "").strip()
        label = str(runtime_profile.get("label") or model_id)
        description = str(runtime_profile.get("description") or "").strip()
        native_context = runtime_profile.get("native_context_size")
        # Keep legacy descriptive fields outside runtime_profile for older UI
        # clients; the canonical runtime_profile remains schema-stable.
        details = dict(runtime_profile)
        details.pop("id", None)
        details.pop("label", None)
        details.pop("description", None)
        if runtime_profile.get("gguf_filename"):
            details.update(
                {
                    "official_filename": runtime_profile["gguf_filename"],
                    "model_filename": runtime_profile["gguf_filename"],
                    "filename": runtime_profile["gguf_filename"],
                }
            )
        capabilities = runtime_profile.get("capabilities")
        if isinstance(capabilities, dict):
            details.update(
                {
                    "supports_reasoning": bool(capabilities.get("reasoning")),
                    "supports_tools": bool(capabilities.get("tools")),
                    "supports_media": bool(
                        isinstance(capabilities.get("media"), dict)
                        and any(capabilities["media"].values())
                    ),
                }
            )
        # MTP is profile-owned metadata.  Keep the nested shape intact so the
        # settings UI can distinguish capability/default/artifact contracts
        # without hard-coding Qwen model IDs.  The runtime settings projection
        # below adds canonical availability/status for the active selection.
        mtp_metadata = runtime_profile.get("mtp")
        entry: Dict[str, Any] = {
            "id": model_id,
            "label": label,
            "description": description,
            "details": details,
            "runtime_profile": runtime_profile,
            "base_url": f"http://{LLAMA_CPP_DEFAULT_HOST}:{LLAMA_CPP_DEFAULT_PORT}/v1",
            "runtime": "llama_cpp",
            "runtime_distribution": runtime_profile.get("runtime_distribution", "stock"),
            "source_repository": runtime_profile.get("source_repository"),
            "quantization": runtime_profile.get("quantization"),
            "default_context_size": runtime_profile.get("default_context_size"),
            "native_context_size": runtime_profile.get("native_context_size"),
            "auxiliary_artifacts": list(runtime_profile.get("auxiliary_artifacts") or []),
            "sampling_defaults": dict(runtime_profile.get("sampling_defaults") or {}),
        }
        for key in (
            "gguf_filenames",
            "gguf_shard_count",
            "gguf_repository_subdir",
            "default_gpu_layers",
            "required_llama_cpp_commit",
            "minimum_llama_cpp_build",
        ):
            if key in runtime_profile:
                value = runtime_profile[key]
                entry[key] = (
                    list(value)
                    if key == "gguf_filenames" and isinstance(value, (list, tuple))
                    else value
                )
        if isinstance(mtp_metadata, dict):
            entry["mtp"] = dict(mtp_metadata)
        effort_metadata = llama_cpp_reasoning_effort_metadata(profile=runtime_profile)
        if effort_metadata:
            entry["reasoning_effort_options"] = list(effort_metadata["options"])
            entry["reasoning_effort_default"] = effort_metadata["default"]
            entry["reasoning_effort_supports_disable"] = bool(
                effort_metadata["supports_disable"]
            )
            entry["reasoning_effort_wire"] = (
                dict(effort_metadata["wire"])
                if isinstance(effort_metadata.get("wire"), dict)
                else None
            )
        if native_context:
            entry["context_length"] = native_context
        if isinstance(capabilities, dict):
            entry["supports_reasoning"] = bool(capabilities.get("reasoning"))
            entry["supports_tools"] = bool(capabilities.get("tools"))
            media = capabilities.get("media")
            if isinstance(media, dict):
                entry["media"] = dict(media)
                entry["image"] = bool(media.get("image"))
                entry["audio"] = bool(media.get("audio"))
            entry["reasoning"] = bool(capabilities.get("reasoning"))
            entry["tools"] = bool(capabilities.get("tools"))
        entries.append(entry)
    return entries


def _strata_model_catalog_entries() -> List[Dict[str, Any]]:
    return [{
        "id": profile["id"], "label": profile["label"],
        "description": profile["description"], "runtime": "strata",
        "runtime_profile": profile, "supports_reasoning": True,
        "supports_tools": True, "media": {"image": False, "audio": False},
        # Strata exposes the shared transport's response modes. Keep this
        # separate from llama.cpp profile-owned reasoning_effort metadata so
        # low/medium/xhigh contracts cannot leak into exact Strata selections.
        "reasoning_effort_options": list(FAST_THINKING_MODE_OPTIONS),
        "reasoning_effort_default": FAST_THINKING_MODE_OPTIONS[0],
        "reasoning_effort_kind": "response_mode",
    } for profile in strata_model_profiles()]


def _freetoken_model_catalog_entries() -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for profile in freetoken_model_profiles():
        runtime_profile = dict(profile)
        model_id = str(runtime_profile.get("id") or "").strip()
        capabilities = runtime_profile.get("capabilities")
        entry: Dict[str, Any] = {
            "id": model_id,
            "label": str(runtime_profile.get("label") or model_id),
            "description": str(runtime_profile.get("description") or "").strip(),
            "details": {
                key: value
                for key, value in runtime_profile.items()
                if key not in {"id", "label", "description"}
            },
            "runtime_profile": runtime_profile,
            "runtime": "freetoken",
            "base_url": (
                f"http://{FREETOKEN_DEFAULT_HOST}:{FREETOKEN_DEFAULT_PORT}/v1"
            ),
        }
        if isinstance(capabilities, dict):
            entry["supports_reasoning"] = bool(capabilities.get("reasoning"))
            entry["supports_tools"] = bool(capabilities.get("tools"))
            media = capabilities.get("media")
            if isinstance(media, dict):
                entry["media"] = dict(media)
        entries.append(entry)
    return entries


PROVIDER_CAPABILITIES = {
    "openai": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=True,
    ),
    "openrouter": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=False,
        supports_extra_body=True,
    ),
    # edition:personal begin free-team
    "hiapi": ProviderCapabilities(supports_stream=True, supports_tools=True),
    # edition:personal end free-team
    "opencode-go": ProviderCapabilities(supports_stream=True, supports_tools=True),
    "mistral": ProviderCapabilities(supports_stream=True, supports_tools=True),
    # edition:personal begin free-team
    **{pid: ProviderCapabilities(supports_stream=True, supports_tools=True) for pid in provider_extensions.PROVIDER_IDS},
    # edition:personal end free-team
    "kimi": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=False,
    ),
    "deepseek": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=True,
        supports_extra_body=True,
    ),
    "deepinfra": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=True,
        supports_extra_body=True,
    ),
    "gemini": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=True,
    ),
    "ollama": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=True,
        supports_model_pull=True,
        supports_model_delete=True,
    ),
    "sglang": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_extra_body=True,
    ),
    "openai_compatible_local": ProviderCapabilities(
        supports_stream=True,
        supports_tools=True,
        supports_response_format=True,
        supports_extra_body=True,
    ),
    "codex-cli": ProviderCapabilities(),
    "claude-cli": ProviderCapabilities(),
    "antigravity-cli": ProviderCapabilities(),
    "grok-cli": ProviderCapabilities(),
    "mistral-vibe-cli": ProviderCapabilities(supports_tools=True),
    "opencode-free-cli": ProviderCapabilities(supports_tools=True),
}

STATIC_SOURCE_BY_PROVIDER = {
    "codex-cli": ("cli-suggested", "CLI候補"),
    "claude-cli": ("cli-suggested", "CLI候補"),
    "antigravity-cli": ("cli-suggested", "CLI候補"),
    "grok-cli": ("cli-suggested", "CLI候補"),
    "ollama": ("pull-suggested", "Pull候補"),
}

CACHEABLE_REMOTE_PROVIDERS = {
    "openai",
    "gemini",
    "openrouter",
    "deepseek",
    "deepinfra",
    "kimi",
    "sglang",
    "openai_compatible_local",
}

REMOTE_MODEL_SOURCES = {"provider-api", "service-api"}

DEFAULT_MODEL_CATALOG_CACHE_PATH = Path("cache") / "llm_model_catalog.json"

# The public DeepInfra model registry is intentionally cached for a short
# period.  The settings route uses these values to avoid making the anonymous
# registry request for every metadata read while still picking up newly
# published models without an app release.
DEEPINFRA_MODEL_CATALOG_TTL_SECONDS = 15 * 60
DEEPINFRA_MODEL_CATALOG_RETRY_SECONDS = 30
DEEPINFRA_MODEL_CATALOG_ERROR = (
    "DeepInfraのモデル一覧を取得できませんでした。"
    "前回の候補と現在の選択を保持しています。"
)

CODEX_REASONING_EFFORT_OPTIONS = ["low", "medium", "high", "xhigh"]
CODEX_GPT56_SOL_REASONING_EFFORT_OPTIONS = [
    *CODEX_REASONING_EFFORT_OPTIONS,
    "max",
    "ultra",
]
CODEX_GPT56_LUNA_REASONING_EFFORT_OPTIONS = [
    *CODEX_REASONING_EFFORT_OPTIONS,
    "max",
]
CODEX_GPT6_LUNA_REASONING_EFFORT_OPTIONS = [
    *CODEX_REASONING_EFFORT_OPTIONS,
    "max",
]
CLAUDE_REASONING_EFFORT_OPTIONS = ["low", "medium", "high", "xhigh", "max"]
OPENAI_FULL_REASONING_EFFORT_OPTIONS = ["none", "low", "medium", "high", "xhigh"]
OPENAI_GPT56_REASONING_EFFORT_OPTIONS = [
    "none",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
]
OPENAI_GPT5_REASONING_EFFORT_OPTIONS = ["minimal", "low", "medium", "high"]
OPENAI_GPT51_REASONING_EFFORT_OPTIONS = ["none", "low", "medium", "high"]
OPENAI_GPT52_PRO_REASONING_EFFORT_OPTIONS = ["medium", "high", "xhigh"]
OPENAI_STANDARD_REASONING_EFFORT_OPTIONS = ["low", "medium", "high"]
OPENAI_CODEX_REASONING_EFFORT_OPTIONS = ["low", "medium", "high", "xhigh"]

LLM_MODE_LABELS = {
    "fast": "Fast",
    "thinking": "Thinking",
    "always": "Always thinking",
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
    "ultra": "Ultra",
}

OLLAMA_INCOMPATIBLE_MODEL_IDS = {
    "hf.co/jackrong/qwopus3.6-35b-a3b-v1-gguf:q4_k_m",
}


LOCAL_MODEL_LABELS: dict[str, str] = {}


def _safe_model_id(value: Any) -> str:
    """Normalize a model ID and drop the retired OpenAI mini family."""

    normalized = str(value or "").strip()
    return "" if is_retired_model(normalized) else normalized


def model_option(model_id: str, label: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    model_id_text = str(model_id)
    option = {
        "id": model_id_text,
        "label": label or LOCAL_MODEL_LABELS.get(model_id_text) or model_id_text,
    }
    option.update(extra)
    return option


def dedupe_models(models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    result = []
    for model in models:
        model_id = str(model.get("id") or model.get("model") or "").strip()
        if not model_id or is_retired_model(model_id) or model_id in seen:
            continue
        seen.add(model_id)
        next_model = dict(model)
        next_model["id"] = model_id
        next_model.setdefault("label", model_id)
        next_model.setdefault("source", "static-suggested")
        next_model.setdefault("source_label", "候補")
        result.append(next_model)
    return result


_OPENAI_GPT_VERSION_RE = re.compile(r"^gpt-(\d+)(?:\.(\d+))?(?:-|$)")
_DATED_MODEL_RE = re.compile(r"-\d{4}-\d{2}-\d{2}(?:-|$)")
_OPENAI_VARIANT_ORDER = {
    "": 0,
    "sol": 1,
    "terra": 2,
    "luna": 3,
    "pro": 4,
    "mini": 5,
    "nano": 6,
    "codex": 7,
}


def _openai_model_sort_key(model: Dict[str, Any]) -> Tuple[Any, ...]:
    """Put recent numbered GPT families first while preserving unrelated API order."""

    model_id = str(model.get("id") or "").strip().lower()
    match = _OPENAI_GPT_VERSION_RE.match(model_id)
    if not match:
        return (1,)

    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    suffix = model_id[match.end() :]
    variant = suffix.split("-", 1)[0] if suffix else ""
    if re.fullmatch(r"\d{4}", variant):
        variant = ""
    variant_order = _OPENAI_VARIANT_ORDER.get(variant, 50)
    is_dated_snapshot = bool(_DATED_MODEL_RE.search(model_id))
    return (
        0,
        -major,
        -minor,
        is_dated_snapshot,
        variant_order,
        model_id,
    )


def sort_provider_models(
    provider: str,
    models: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if provider != "openai":
        return models
    return sorted(models, key=_openai_model_sort_key)


def enrich_model_reasoning_options(
    provider: str,
    models: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    result = []
    for model in models:
        next_model = dict(model)
        provider_id = str(provider or "").strip().lower()
        model_id = str(next_model.get("id") or "")
        supports_reasoning = next_model.get("supports_reasoning")
        explicit_options = next_model.get("reasoning_effort_options")
        if provider_id == "deepinfra" and supports_reasoning is False:
            options = []
        elif provider_id == "deepinfra" and isinstance(explicit_options, list):
            options = [
                str(option).strip()
                for option in explicit_options
                if str(option).strip()
            ]
        else:
            options = reasoning_effort_options_for_model(provider, model_id)
        # Even [] is authoritative: clients must not borrow the currently
        # running model's Fast/Thinking control for a different selection.
        next_model["reasoning_effort_options"] = options
        if supports_reasoning is False:
            next_model["reasoning_effort_default"] = None
        else:
            existing_default = next_model.get("reasoning_effort_default")
            next_model["reasoning_effort_default"] = (
                existing_default
                if existing_default in options
                else reasoning_effort_default_for_model(provider, model_id)
                or (default_llm_mode_for_options(options) if options else None)
            )
        next_model["reasoning_effort_kind"] = (
            "response_mode"
            if provider_id == "deepinfra" and supports_reasoning is False
            else llm_mode_kind_for_provider(provider, model_id)
        )
        result.append(next_model)
    return result


def _normalize_positive_token_limit(value: Any) -> int | None:
    """Return a finite positive integer token limit, or ``None``.

    Provider metadata is external input.  Treat booleans, zero/negative
    values, NaN/Inf, fractional limits, and non-numeric values as absent
    rather than allowing them to leak into the public catalog or raise while
    building it.
    """

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer() or value <= 0:
            return None
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = float(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(parsed) or not parsed.is_integer() or parsed <= 0:
            return None
        return int(parsed)
    return None


_OPENAI_CONTEXT_METADATA_KEYS = (
    "context_window_tokens",
    "context_length",
    "max_context_length",
    "context_window",
    "max_output_tokens",
)


def _sanitize_openai_context_metadata(model: Dict[str, Any]) -> None:
    """Normalize or remove untrusted provider context metadata in-place."""

    for key in _OPENAI_CONTEXT_METADATA_KEYS:
        if key not in model:
            continue
        normalized = _normalize_positive_token_limit(model.get(key))
        if normalized is None:
            model.pop(key, None)
        else:
            model[key] = normalized


def enrich_openai_model_context_metadata(
    provider: str,
    models: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Supplement OpenAI catalog entries from the official context registry.

    OpenAI's model-list endpoint does not publish context limits.  For an
    exact registry ID we add the documented value, while preserving any
    context metadata already supplied by a provider/proxy or a cached entry.
    Unknown IDs are intentionally left untouched.  ``context_length`` is kept
    as a compatibility alias for the existing settings UI; the canonical API
    field is ``context_window_tokens``.
    """

    if str(provider or "").strip().casefold() != "openai":
        return models

    enriched: List[Dict[str, Any]] = []
    for model in models:
        next_model = dict(model)
        # Unknown model IDs must not leak NaN/Inf or other non-JSON metadata
        # into the public catalog.  Sanitizing before registry lookup also
        # makes the known-ID precedence below operate on one safe type.
        _sanitize_openai_context_metadata(next_model)
        raw_model_id = next_model.get("id")
        if raw_model_id is None:
            raw_model_id = next_model.get("model")
        # ``dedupe_models`` keeps the provider label while canonicalizing the
        # display ``id``.  For OpenAI API/cache entries a label that differs
        # only by surrounding whitespace is the raw ID returned by the
        # provider; use it to avoid attaching registry data to that
        # non-exact identifier without mistaking a human display label for an
        # ID.
        if next_model.get("source") in {"provider-api", "provider-cache"}:
            raw_label = next_model.get("label")
            display_id = next_model.get("id")
            if (
                isinstance(raw_label, str)
                and isinstance(display_id, str)
                and raw_label != display_id
                and raw_label.strip() == display_id
            ):
                raw_model_id = raw_label
        model_id = raw_model_id if isinstance(raw_model_id, str) else ""
        spec = openai_model_context_spec(model_id)
        if spec is not None:
            # ``provider_models`` and ``build_model_catalog`` both run this
            # supplement in their respective public paths.  Preserve the
            # provenance marker emitted by an earlier pass instead of
            # reclassifying the official value as provider metadata merely
            # because the canonical field is now populated.
            already_official = (
                next_model.get("context_window_source") == "official-registry"
                and next_model.get("context_window_source_url") == spec.source_url
                and next_model.get("context_window_registry_snapshot")
                == spec.snapshot
            )
            # A valid canonical provider value wins over the compatibility
            # alias, which wins over legacy max_context_length.  Invalid
            # provider values are treated as absent and replaced by the
            # official registry value.
            canonical_window = _normalize_positive_token_limit(
                next_model.get("context_window_tokens")
            )
            alias_window = _normalize_positive_token_limit(
                next_model.get("context_length")
            )
            legacy_window = _normalize_positive_token_limit(
                next_model.get("max_context_length")
            )
            compat_window = _normalize_positive_token_limit(
                next_model.get("context_window")
            )
            provider_window = (
                None
                if already_official
                else canonical_window
                or alias_window
                or legacy_window
                or compat_window
            )
            window = provider_window or spec.context_window_tokens
            next_model["context_window_tokens"] = window
            next_model["context_length"] = window
            if provider_window is None:
                next_model["context_window_source"] = "official-registry"
                next_model["context_window_source_url"] = spec.source_url
                next_model["context_window_registry_snapshot"] = spec.snapshot
            else:
                next_model["context_window_source"] = "provider-api"
                next_model.pop("context_window_source_url", None)
                next_model.pop("context_window_registry_snapshot", None)
            output_tokens = _normalize_positive_token_limit(
                next_model.get("max_output_tokens")
            )
            next_model["max_output_tokens"] = (
                output_tokens
                if output_tokens is not None
                else spec.max_output_tokens
            )
        enriched.append(next_model)
    return enriched


def load_model_catalog_cache(
    cache_path: Path | str = DEFAULT_MODEL_CATALOG_CACHE_PATH,
) -> Dict[str, Any]:
    path = Path(cache_path)
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_model_catalog_cache(
    cache: Dict[str, Any],
    cache_path: Path | str = DEFAULT_MODEL_CATALOG_CACHE_PATH,
) -> None:
    path = Path(cache_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _cache_entry(cache: Optional[Dict[str, Any]], provider: str) -> Dict[str, Any]:
    if provider not in CACHEABLE_REMOTE_PROVIDERS:
        return {}
    providers = cache.get("providers") if isinstance(cache, dict) else None
    if not isinstance(providers, dict):
        return {}
    entry = providers.get(provider)
    return entry if isinstance(entry, dict) else {}


def cached_provider_models(
    provider: str,
    cache: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    entry = _cache_entry(cache, provider)
    raw_models = entry.get("models")
    if not isinstance(raw_models, list):
        return []

    models: List[Dict[str, Any]] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or item.get("model") or "").strip()
        if not model_id:
            continue
        # Cached rows only feed the settings catalog. Chat visibility for
        # local models requires live discovery or on-disk installation
        # proof (see _cached_local_inventory), so a stale cache snapshot
        # can never resurrect deleted weights there.
        next_item = dict(item)
        next_item["id"] = model_id
        next_item.setdefault("label", item.get("label") or model_id)
        next_item["source"] = "provider-cache"
        next_item["source_label"] = "前回取得"
        models.append(next_item)
    return dedupe_models(models)


def cached_provider_updated_at(
    provider: str,
    cache: Optional[Dict[str, Any]],
) -> Optional[str]:
    updated_at = _cache_entry(cache, provider).get("updated_at")
    return str(updated_at) if updated_at else None


def cached_provider_age_seconds(
    provider: str,
    cache: Optional[Dict[str, Any]],
    *,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """Return the age of a provider cache entry, or ``None`` when unknown.

    Cache timestamps are persisted as ISO-8601 strings.  Treat malformed
    timestamps as unknown so callers fail closed and refresh.  A legacy naive
    timestamp is interpreted as UTC, matching the writer's timezone.
    """

    raw_updated_at = cached_provider_updated_at(provider, cache)
    if not raw_updated_at:
        return None
    try:
        updated_at = datetime.fromisoformat(raw_updated_at.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age = (current - updated_at).total_seconds()
    # A clock-skewed future timestamp must not make an entry fresh forever.
    return age if age >= 0 else None


def cached_provider_is_fresh(
    provider: str,
    cache: Optional[Dict[str, Any]],
    *,
    ttl_seconds: float,
    now: Optional[datetime] = None,
) -> bool:
    """Return whether a provider cache entry is usable without refreshing."""

    try:
        ttl = float(ttl_seconds)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(ttl) or ttl < 0:
        return False
    age = cached_provider_age_seconds(provider, cache, now=now)
    return age is not None and age <= ttl


def cached_provider_has_snapshot(
    provider: str,
    cache: Optional[Dict[str, Any]],
) -> bool:
    """Return whether a cache entry contains a complete model-list snapshot."""

    return isinstance(_cache_entry(cache, provider).get("models"), list)


def update_model_catalog_cache(
    cache: Optional[Dict[str, Any]],
    provider: str,
    models: List[Dict[str, Any]],
    *,
    allow_empty_remote: bool = False,
) -> Dict[str, Any]:
    if provider not in CACHEABLE_REMOTE_PROVIDERS:
        return cache if isinstance(cache, dict) else {}

    remote_models = [
        {key: value for key, value in model.items() if key != "disabled_by"}
        for model in models
        if str(model.get("source") or "") in REMOTE_MODEL_SOURCES
    ]
    if not remote_models and not (
        provider == "deepinfra" and allow_empty_remote
    ):
        return cache if isinstance(cache, dict) else {}

    next_cache = dict(cache or {})
    providers = next_cache.get("providers")
    if not isinstance(providers, dict):
        providers = {}
    else:
        providers = dict(providers)
    next_cache["version"] = 1
    next_cache["providers"] = providers
    providers[provider] = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "models": dedupe_models(remote_models),
    }
    if provider == "deepinfra":
        # An empty successful registry response is meaningful: it supersedes
        # the previous dynamic snapshot until the next refresh.  Keep the
        # marker separate from the public model list so an empty list cannot be
        # confused with a cache miss.
        providers[provider]["authoritative"] = True
    return next_cache


def default_fetch_json(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 4.0,
) -> Dict[str, Any]:
    request = urllib.request.Request(url)
    for name, value in (headers or {}).items():
        if name.lower() == "authorization":
            request.add_unredirected_header(name, value)
        else:
            request.add_header(name, value)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _connection_refused_error(exc: BaseException) -> bool:
    """Return whether *exc* proves that the target port has no listener."""

    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        return isinstance(reason, BaseException) and _connection_refused_error(reason)
    if isinstance(exc, ConnectionRefusedError):
        return True
    return isinstance(exc, OSError) and (
        exc.errno == errno.ECONNREFUSED or getattr(exc, "winerror", None) == 10061
    )


def _loopback_endpoint_unreachable(
    url: str,
    *,
    timeout: float = 0.2,
) -> bool:
    """Fail fast for a dead local runtime before the HTTP timeout elapses.

    Windows can leave a closed loopback port in a SYN-timeout state.  The
    normal discovery timeout is intentionally long enough for a healthy model
    server, but paying it for every dead local candidate starves metadata
    requests.  Only loopback hosts are probed here; remote endpoints retain
    the normal HTTP timeout and custom fetchers used by tests are unaffected.
    """

    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").strip().lower()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            return False
        port = parsed.port
        if port is None:
            port = 443 if parsed.scheme.lower() == "https" else 80
        connection = socket.create_connection((host, port), timeout=timeout)
        connection.close()
        return False
    except (OSError, ValueError) as exc:
        return _connection_refused_error(exc)


def _personal_compose_sglang_endpoint(url: str) -> bool:
    """Return whether a Docker-only SGLang hostname is inactive in Personal.

    The Enterprise compose overlay owns the ``sglang`` service name.  On a
    Personal host that name is not resolvable, and Windows can spend several
    seconds in DNS retry before the HTTP timeout fires.  Do not suppress an
    explicitly configured IP/FQDN or an Enterprise runtime.
    """

    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.hostname or "").strip().lower() != "sglang":
            return False
        from ..features import Features

        return Features.profile_name() != "enterprise"
    except Exception:
        return False


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    getter = getattr(config, "get", None)
    if callable(getter):
        missing = object()
        try:
            value = getter(key, missing)
        except TypeError:
            value = missing
        if value is not missing:
            return value
    if isinstance(config, dict):
        value = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value
    return default


# Cache only the last observed file version; missing files are checked again.
_codex_cli_account_cache = None


def codex_cli_account_models() -> list[dict] | None:
    from src.llm.codex_task_completion import _default_codex_home

    global _codex_cli_account_cache
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    path = (Path(codex_home) if codex_home else _default_codex_home(os.environ)) / "models_cache.json"
    try:
        stat = path.stat()
        key = (path, stat.st_mtime_ns, stat.st_size)
        if _codex_cli_account_cache is not None and _codex_cli_account_cache[0] == key:
            return _codex_cli_account_cache[1]
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("models") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            result = None
        else:
            valid = [entry for entry in entries if isinstance(entry, dict)
                     and entry.get("visibility") == "list"
                     and isinstance(entry.get("slug"), str) and entry["slug"].strip()
                     and not is_retired_model(entry["slug"])]
            valid.sort(key=lambda entry: entry.get("priority") if isinstance(entry.get("priority"), (int, float)) else float("inf"))
            result = []
            for entry in valid:
                slug = entry["slug"]
                label = entry.get("display_name")
                description = entry.get("description")
                levels = entry.get("supported_reasoning_levels")
                options = [level["effort"] for level in levels if isinstance(level, dict) and isinstance(level.get("effort"), str)] if isinstance(levels, list) else []
                default = entry.get("default_reasoning_level")
                modalities = entry.get("input_modalities")
                context = entry.get("context_window")
                result.append(model_option(
                    slug, label if isinstance(label, str) and label else slug,
                    description=description[:200] if isinstance(description, str) else None,
                    reasoning_effort_options=options,
                    reasoning_effort_default=default if default in options else None,
                    media={"image": isinstance(modalities, list) and "image" in modalities, "audio": False},
                    context_length=context if isinstance(context, int) and not isinstance(context, bool) else None,
                    source="cli-account", source_label="CLIの一覧",
                ))
            result = result or None
        _codex_cli_account_cache = (key, result)
        return result
    except (OSError, UnicodeError, ValueError):
        return None


def codex_astra_63_efforts() -> tuple[str, ...]:
    """Only the active CLI account can confirm a rollout, never the suggested chat models."""
    return tuple(dict.fromkeys(
        effort for model in codex_cli_account_models() or () if model["id"] == "gpt-6.3-astra"
        for effort in model.get("reasoning_effort_options") or ()
        if isinstance(effort, str) and effort.strip()
    ))


def codex_astra_63_available(effort: str | None = None) -> bool:
    available = codex_astra_63_efforts()
    return bool(available) if effort is None else effort in available


def codex_cli_account_model_ids() -> frozenset[str] | None:
    models = codex_cli_account_models()
    return frozenset(model["id"] for model in models) if models is not None else None


def _static_models(provider: str) -> List[Dict[str, Any]]:
    source, source_label = STATIC_SOURCE_BY_PROVIDER.get(
        provider,
        ("static-suggested", "候補"),
    )
    catalog_items = list(STATIC_MODEL_CATALOG.get(provider, []))
    if provider == "openai_compatible_local":
        catalog_items = (
            macos_openai_compatible_local_model_options()
            + catalog_items
            + _llama_cpp_model_catalog_entries()
            + _freetoken_model_catalog_entries()
            + _strata_model_catalog_entries()
            + basalt_model_options()
        )

    models = []
    for item in catalog_items:
        extra = {
            key: value
            for key, value in item.items()
            if key not in {"id", "model", "label"}
        }
        item_source = extra.pop("source", source)
        item_source_label = extra.pop("source_label", source_label)
        models.append(
            model_option(
                item.get("id") or item.get("model"),
                item.get("label"),
                **extra,
                source=item_source,
                source_label=item_source_label,
            )
        )
    return models


def _is_ollama_incompatible_model(model_id: Optional[str]) -> bool:
    return str(model_id or "").strip().lower() in OLLAMA_INCOMPATIBLE_MODEL_IDS


def _openrouter_models(fetch_json: Callable[..., Dict[str, Any]]) -> List[Dict[str, Any]]:
    data = fetch_json("https://openrouter.ai/api/v1/models", timeout=5.0)
    models = []
    for item in data.get("data", []):
        model_id = item.get("id")
        if not model_id:
            continue
        models.append(
            model_option(
                model_id,
                item.get("name") or model_id,
                context_length=item.get("context_length"),
                source="provider-api",
                source_label="API取得",
                **({"architecture": item["architecture"]} if isinstance(item.get("architecture"), dict) else {}),
            )
        )
    return models


def _kimi_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    api_key = _config_get(cfg, "kimi_api_key") or os.environ.get("MOONSHOT_API_KEY")
    if not api_key:
        return []
    base_url = str(
        _config_get(cfg, "kimi_base_url")
        or os.environ.get("MOONSHOT_BASE_URL")
        or _config_get(cfg, "kimi.base_url", "https://api.moonshot.ai/v1")
        or "https://api.moonshot.ai/v1"
    ).rstrip("/")
    data = fetch_json(
        f"{base_url}/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=5.0,
    )
    models: List[Dict[str, Any]] = []
    for item in data.get("data", []):
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        models.append(
            model_option(
                model_id,
                model_id,
                source="provider-api",
                source_label="API取得",
                context_length=item.get("context_length"),
                supports_reasoning=bool(item.get("supports_reasoning", False)),
                supports_video_in=bool(item.get("supports_video_in", False)),
                media={
                    "image": bool(item.get("supports_image_in", False)),
                    "audio": False,
                },
            )
        )
    return models


def _deepseek_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    api_key = _config_get(cfg, "deepseek_api_key") or os.environ.get(
        "DEEPSEEK_API_KEY"
    )
    if not api_key:
        return []
    base_url = str(
        _config_get(cfg, "deepseek_base_url")
        or os.environ.get("DEEPSEEK_BASE_URL")
        or _config_get(cfg, "deepseek.base_url", "https://api.deepseek.com")
        or "https://api.deepseek.com"
    ).rstrip("/")
    data = fetch_json(
        f"{base_url}/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=5.0,
    )
    models: List[Dict[str, Any]] = []
    for item in data.get("data", []):
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        models.append(
            model_option(
                model_id,
                item.get("name") or model_id,
                source="provider-api",
                source_label="API取得",
                context_length=item.get("context_length") or 1048576,
                supports_reasoning=bool(item.get("supports_reasoning", True)),
                media={"image": False, "audio": False},
            )
        )
    return models


DEEPINFRA_CHAT_BASE_URL = "https://api.deepinfra.com/v1/openai"
DEEPINFRA_MODELS_URL = "https://api.deepinfra.com/v1/models"
DEEPINFRA_RICH_MODELS_URL = "https://api.deepinfra.com/models/list"


def _deepinfra_models_url(cfg: Any) -> str:
    """Resolve the model-list endpoint without blindly appending to chat base."""

    explicit = str(
        _config_get(cfg, "deepinfra.models_url")
        or os.environ.get("DEEPINFRA_MODELS_URL")
        or ""
    ).strip()
    if explicit:
        return explicit.rstrip("/")

    chat_base = str(
        _config_get(cfg, "deepinfra.base_url")
        or _config_get(cfg, "deepinfra_base_url")
        or os.environ.get("DEEPINFRA_BASE_URL")
        or DEEPINFRA_CHAT_BASE_URL
    ).rstrip("/")
    if chat_base.endswith("/openai"):
        return f"{chat_base[:-len('/openai')]}/models"
    # The official base is sometimes configured as ``/v1`` rather than the
    # chat-completions ``/v1/openai`` path.  Keep that supported while still
    # refusing to invent a list endpoint for an arbitrary proxy.
    try:
        parsed = urllib.parse.urlsplit(chat_base)
        if (
            (parsed.hostname or "").strip().lower() == "api.deepinfra.com"
            and parsed.path.rstrip("/").endswith("/v1")
        ):
            return f"{chat_base}/models"
    except ValueError:
        pass
    # Never send a custom proxy token to the official endpoint.  A custom
    # deployment must opt into its own list endpoint explicitly.
    return ""


def _deepinfra_metadata_text(
    item: Dict[str, Any],
    metadata: Dict[str, Any],
    *keys: str,
) -> str:
    values: List[str] = []
    for key in keys:
        value = item.get(key)
        if value is None:
            value = metadata.get(key)
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, (list, tuple, set)):
            values.extend(str(part) for part in value if part is not None)
        elif isinstance(value, dict):
            values.extend(str(part) for part in value.keys())
    return " ".join(values).strip().lower()


def _deepinfra_bool(item: Dict[str, Any], metadata: Dict[str, Any], *keys: str) -> Optional[bool]:
    for container in (item, metadata):
        for key in keys:
            value = container.get(key)
            if value is None:
                capabilities = container.get("capabilities")
                if isinstance(capabilities, dict):
                    value = capabilities.get(key)
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return bool(value)
    return None


def _deepinfra_string_list(
    item: Dict[str, Any],
    metadata: Dict[str, Any],
    *keys: str,
) -> Optional[List[str]]:
    for key in keys:
        value = item.get(key)
        if value is None:
            value = metadata.get(key)
        if isinstance(value, str):
            values = [part.strip() for part in re.split(r"[,\s]+", value) if part.strip()]
            if values:
                return values
        elif isinstance(value, (list, tuple, set)):
            values = [str(part).strip() for part in value if str(part).strip()]
            if values:
                return values
    return None


def _deepinfra_tags(item: Dict[str, Any], metadata: Dict[str, Any]) -> set[str]:
    raw_tags = item.get("tags")
    if raw_tags is None:
        raw_tags = metadata.get("tags")
    if isinstance(raw_tags, str):
        raw_values = re.split(r"[,\s]+", raw_tags)
    elif isinstance(raw_tags, (list, tuple, set)):
        raw_values = raw_tags
    else:
        raw_values = []
    return {
        str(value).strip().casefold()
        for value in raw_values
        if str(value).strip()
    }


def _deepinfra_declared_type(
    item: Dict[str, Any],
    metadata: Dict[str, Any],
) -> str:
    values: List[str] = []
    for key in (
        "reported_type",
        "task",
        "task_type",
        "type",
    ):
        value = item.get(key)
        if value is None:
            value = metadata.get(key)
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, (list, tuple, set)):
            values.extend(str(part) for part in value if part is not None)
    return " ".join(values).strip().casefold()


def _deepinfra_is_chat_model(
    item: Dict[str, Any],
    metadata: Dict[str, Any],
    tags: set[str],
    *,
    model_id: str = "",
    allow_unknown: bool = False,
) -> bool:
    """Return whether provider metadata describes a chat/text model.

    The model ID is deliberately absent from this decision.  DeepInfra's
    registry includes embeddings, image generation, speech and video models
    beside chat models, so a name-based allowlist would silently break when a
    new model family is published.
    """

    declared_type = _deepinfra_declared_type(item, metadata)
    non_text_pattern = re.compile(
        r"(?:embedding|image|audio|speech|video|tts|stt|whisper|moderation|rerank|transcrib)",
        re.IGNORECASE,
    )
    if declared_type and non_text_pattern.search(declared_type):
        return False
    if "chat" in tags:
        return True
    if declared_type:
        return any(
            token in declared_type
            for token in ("text", "chat", "generation", "causal")
        )
    # The official v1 registry has tags for every item.  Unknown records are
    # fail-closed there so a future non-chat entry cannot become selectable
    # merely because it happened to contain an ID.  Existing custom proxies
    # historically returned id-only text models, so retain that compatibility
    # while still excluding their obvious non-chat slugs.
    if not allow_unknown:
        return False
    return not non_text_pattern.search(str(model_id or ""))


def _deepinfra_public_registry_endpoint(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return False
    return (
        parsed.scheme.lower() == "https"
        and (parsed.hostname or "").strip().lower() == "api.deepinfra.com"
        and parsed.path.rstrip("/") in {"/v1/models", "/models/list"}
    )


def _deepinfra_deprecated(item: Dict[str, Any], metadata: Dict[str, Any]) -> bool:
    """Interpret the registry's boolean and timestamp deprecation forms.

    ``deprecated=True`` is the only boolean marker that is authoritative.
    The richer ``/models/list`` feed additionally publishes a Unix timestamp;
    a plausible timestamp is considered retired only after it has elapsed.
    Numeric flags such as ``0``/``1`` and arbitrary strings remain untouched.
    """

    value = item.get("deprecated")
    if value is None:
        value = metadata.get("deprecated")
    if value is True:
        return True
    if isinstance(value, bool):
        return False
    timestamp: Optional[float] = None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        timestamp = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if text and re.fullmatch(r"\d+(?:\.\d+)?", text):
            try:
                timestamp = float(text)
            except (TypeError, ValueError, OverflowError):
                timestamp = None
    # Unix timestamps before 2001 are not a meaningful DeepInfra deprecation
    # date and are likely a boolean-like or malformed provider value.
    return timestamp is not None and timestamp >= 1_000_000_000 and timestamp <= datetime.now(timezone.utc).timestamp()


class _DeepInfraModelsResult(list):
    """List-compatible DeepInfra result with fetch/shape provenance."""

    def __init__(
        self,
        models: Optional[List[Dict[str, Any]]] = None,
        *,
        fetched: bool = False,
        valid_payload: bool = False,
    ) -> None:
        super().__init__(models or [])
        self.fetched = bool(fetched)
        self.valid_payload = bool(valid_payload)

    @property
    def success(self) -> bool:
        return self.fetched and self.valid_payload


def _deepinfra_rich_model_items(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("data", "models"):
            items = data.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
    return []


def _deepinfra_enrich_from_rich_models(
    models: List[Dict[str, Any]],
    rich_data: Any,
) -> None:
    """Merge metadata-only capabilities from the public rich registry feed."""

    rich_items = _deepinfra_rich_model_items(rich_data)
    if not rich_items:
        return
    by_id = {
        str(model.get("id") or "").strip(): model
        for model in models
        if str(model.get("id") or "").strip()
    }
    for item in rich_items:
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if _deepinfra_deprecated(item, metadata):
            continue
        model_id = str(
            item.get("id")
            or item.get("model")
            or item.get("model_name")
            or item.get("name")
            or ""
        ).strip()
        if not model_id:
            continue
        tags = _deepinfra_tags(item, metadata)
        if not _deepinfra_is_chat_model(item, metadata, tags):
            continue
        existing = by_id.get(model_id)
        context_length = _normalize_positive_token_limit(
            item.get("max_tokens")
            or metadata.get("max_tokens")
            or item.get("context_length")
            or metadata.get("context_length")
        )
        supports_reasoning = (
            True
            if {"reasoning", "reasoning_effort"} & tags
            else None
        )
        reasoning_options = _deepinfra_string_list(
            item,
            metadata,
            "reasoning_effort_options",
            "reasoning_options",
            "supported_reasoning_efforts",
        )
        if supports_reasoning is None and reasoning_options:
            supports_reasoning = True
        supports_tools = (
            True
            if {"tools", "tool-calling", "tool_calling"} & tags
            else None
        )
        supports_response_format = (
            True
            if {
                "structured-output",
                "structured_output",
                "json",
                "json-schema",
                "json_schema",
            }
            & tags
            else None
        )
        supports_image = (
            True
            if {"vision", "vlm", "multimodal"} & tags
            else None
        )
        if existing is None:
            extra: Dict[str, Any] = {}
            if supports_reasoning is not None:
                extra["supports_reasoning"] = supports_reasoning
            if supports_tools is not None:
                extra["supports_tools"] = supports_tools
            if supports_response_format is not None:
                extra["supports_response_format"] = supports_response_format
            if reasoning_options is not None:
                extra["reasoning_effort_options"] = reasoning_options
            reasoning_default = item.get("reasoning_effort_default")
            if reasoning_default is None:
                reasoning_default = metadata.get("reasoning_effort_default")
            if isinstance(reasoning_default, str) and reasoning_default.strip():
                extra["reasoning_effort_default"] = reasoning_default.strip()
            if context_length is not None:
                extra["context_length"] = context_length
                extra["context_window_tokens"] = context_length
            if supports_image is not None:
                extra["media"] = {"image": supports_image}
            description = item.get("description") or metadata.get("description")
            if isinstance(description, str) and description.strip():
                extra["description"] = description.strip()
            replaced_by = item.get("replaced_by") or metadata.get("replaced_by")
            if isinstance(replaced_by, str) and replaced_by.strip():
                extra["replaced_by"] = replaced_by.strip()
            existing = model_option(
                model_id,
                item.get("display_name")
                or item.get("label")
                or item.get("name")
                or model_id,
                source="provider-api",
                source_label="API取得",
                **extra,
            )
            models.append(existing)
            by_id[model_id] = existing
            continue
        if existing.get("supports_reasoning") is None and supports_reasoning is not None:
            existing["supports_reasoning"] = supports_reasoning
        if (
            "reasoning_effort_options" not in existing
            and reasoning_options is not None
        ):
            existing["reasoning_effort_options"] = reasoning_options
        if existing.get("supports_tools") is None and supports_tools is not None:
            existing["supports_tools"] = supports_tools
        if (
            existing.get("supports_response_format") is None
            and supports_response_format is not None
        ):
            existing["supports_response_format"] = supports_response_format
        if context_length is not None and not existing.get("context_length"):
            existing["context_length"] = context_length
            existing["context_window_tokens"] = context_length
        if supports_image is not None:
            media = existing.get("media")
            if not isinstance(media, dict):
                media = {}
                existing["media"] = media
            media.setdefault("image", supports_image)
        replaced_by = item.get("replaced_by") or metadata.get("replaced_by")
        if isinstance(replaced_by, str) and replaced_by.strip():
            existing.setdefault("replaced_by", replaced_by.strip())


def _deepinfra_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    api_key = _config_get(cfg, "deepinfra_api_key") or os.environ.get("DEEPINFRA_TOKEN")
    models_url = _deepinfra_models_url(cfg)
    if not models_url:
        return _DeepInfraModelsResult()

    # The official registry is public and works without credentials.  A
    # custom endpoint remains opt-in and keeps the existing secret boundary.
    if not api_key and not _deepinfra_public_registry_endpoint(models_url):
        return _DeepInfraModelsResult()

    # A token saved for a custom proxy must never be forwarded to the official
    # DeepInfra host, even when a stale models_url override points there.
    # The public registry is intentionally anonymous.  Existing credentials
    # are used only for explicitly configured custom endpoints.
    send_api_key = bool(api_key) and not _deepinfra_public_registry_endpoint(models_url)
    headers = {"Authorization": f"Bearer {api_key}"} if send_api_key else {}

    data = fetch_json(
        models_url,
        headers=headers,
        timeout=5.0,
    )
    # The public v1 endpoint is a dict whose model array is under data.  The
    # richer /models/list endpoint is a top-level array, and compatible
    # providers may wrap either form under models.
    raw_items = data if isinstance(data, list) else data.get("data") if isinstance(data, dict) else None
    if not isinstance(raw_items, list) and isinstance(data, dict):
        raw_items = data.get("models")
    if not isinstance(raw_items, list):
        return _DeepInfraModelsResult(fetched=True, valid_payload=False)

    models: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        model_id = str(
            item.get("id")
            or item.get("model")
            or item.get("model_name")
            or item.get("name")
            or ""
        ).strip()
        if not model_id:
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if _deepinfra_deprecated(item, metadata):
            continue
        tags = _deepinfra_tags(item, metadata)
        if not _deepinfra_is_chat_model(
            item,
            metadata,
            tags,
            model_id=model_id,
            allow_unknown=not _deepinfra_public_registry_endpoint(models_url),
        ):
            continue

        capability_text = _deepinfra_metadata_text(
            item,
            metadata,
            "tags",
            "capabilities",
            "supported_tasks",
        )
        supports_reasoning = _deepinfra_bool(item, metadata, "supports_reasoning", "reasoning")
        reasoning_options = _deepinfra_string_list(
            item,
            metadata,
            "reasoning_effort_options",
            "reasoning_options",
            "supported_reasoning_efforts",
        )
        if supports_reasoning is None and reasoning_options:
            supports_reasoning = True
        if supports_reasoning is None and re.search(r"(?:reasoning|think|thinking)", capability_text):
            supports_reasoning = True
        supports_image = _deepinfra_bool(
            item,
            metadata,
            "supports_image_in",
            "supports_image",
            "vision",
            "supports_vision",
        )
        supports_audio = _deepinfra_bool(
            item,
            metadata,
            "supports_audio_in",
            "supports_audio",
        )
        media = {}
        if supports_image is not None:
            media["image"] = supports_image
        elif re.search(r"(?:vision|visual|multimodal|image-understanding|ocr)", capability_text):
            media["image"] = True
        if supports_audio is not None:
            media["audio"] = supports_audio
        elif re.search(r"(?:audio|speech|whisper|transcrib)", capability_text):
            media["audio"] = True
        supports_tools = _deepinfra_bool(item, metadata, "supports_tools", "tools", "tool_calling")
        if supports_tools is None and {"tools", "tool-calling", "tool_calling"} & tags:
            supports_tools = True
        supports_response_format = _deepinfra_bool(
            item,
            metadata,
            "supports_response_format",
            "structured_output",
            "json_schema",
        )
        if supports_response_format is None and {
            "structured-output",
            "structured_output",
            "json",
            "json-schema",
            "json_schema",
        } & tags:
            supports_response_format = True
        context_length = next(
            (
                _normalize_positive_token_limit(value)
                for value in (
                    item.get("context_window_tokens"),
                    item.get("context_length"),
                    item.get("max_context_length"),
                    metadata.get("context_window_tokens"),
                    metadata.get("context_length"),
                    metadata.get("max_context_length"),
                    item.get("max_tokens"),
                    metadata.get("max_tokens"),
                )
                if _normalize_positive_token_limit(value) is not None
            ),
            None,
        )
        extra: Dict[str, Any] = {}
        if supports_tools is not None:
            extra["supports_tools"] = supports_tools
        if supports_response_format is not None:
            extra["supports_response_format"] = supports_response_format
        if reasoning_options is not None:
            extra["reasoning_effort_options"] = reasoning_options
        reasoning_default = item.get("reasoning_effort_default")
        if reasoning_default is None:
            reasoning_default = metadata.get("reasoning_effort_default")
        if isinstance(reasoning_default, str) and reasoning_default.strip():
            extra["reasoning_effort_default"] = reasoning_default.strip()
        if context_length is not None:
            extra["context_length"] = context_length
            extra["context_window_tokens"] = context_length
        description = item.get("description") or metadata.get("description")
        if isinstance(description, str) and description.strip():
            extra["description"] = description.strip()
        replaced_by = item.get("replaced_by")
        if replaced_by is None:
            replaced_by = metadata.get("replaced_by")
        if isinstance(replaced_by, str) and replaced_by.strip():
            extra["replaced_by"] = replaced_by.strip()
        models.append(
            model_option(
                model_id,
                item.get("display_name")
                or item.get("label")
                or item.get("name")
                or metadata.get("display_name")
                or model_id,
                supports_reasoning=supports_reasoning,
                media=media,
                source="provider-api",
                source_label="API取得",
                **extra,
            )
        )
    # v1/models is the stable default and remains the primary availability
    # source.  Its compact metadata omits tools/structured-output and some
    # newer model records, so enrich official responses with the public rich
    # feed when available.  This secondary anonymous request is never made
    # for a custom proxy endpoint.
    try:
        parsed_models_url = urllib.parse.urlsplit(models_url)
        is_primary_v1 = _deepinfra_public_registry_endpoint(models_url) and (
            parsed_models_url.path.rstrip("/") == "/v1/models"
        )
    except ValueError:
        is_primary_v1 = False
    if is_primary_v1 and isinstance(data, dict):
        try:
            rich_data = fetch_json(
                DEEPINFRA_RICH_MODELS_URL,
                headers={},
                timeout=5.0,
            )
        except Exception:
            rich_data = None
        _deepinfra_enrich_from_rich_models(models, rich_data)
    return _DeepInfraModelsResult(models, fetched=True, valid_payload=True)


def _openai_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    api_key = _config_get(cfg, "openai_api_key") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return []
    data = fetch_json(
        "https://api.openai.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=5.0,
    )
    allowed_prefixes = ("gpt-", "o3", "o4", "codex")
    models: List[Dict[str, Any]] = []
    raw_items = data.get("data", []) if isinstance(data, dict) else []
    if not isinstance(raw_items, list):
        raw_items = []
    for item in raw_items:
        if (
            not isinstance(item, dict)
            or not item.get("id")
            or not str(item["id"]).startswith(allowed_prefixes)
        ):
            continue
        # The official endpoint currently omits these fields, but compatible
        # proxies and cached responses may provide them.  Preserve that
        # metadata so the registry supplement does not overwrite an explicit
        # provider value.
        extra = {
            key: item[key]
            for key in (
                "context_window_tokens",
                "context_length",
                "max_context_length",
                "context_window",
                "max_output_tokens",
            )
            if item.get(key) is not None
        }
        models.append(
            model_option(
                item["id"],
                source="provider-api",
                source_label="API取得",
                **extra,
            )
        )
    return models


def _gemini_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    api_key = (
        _config_get(cfg, "gemini_api_key")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
    )
    if not api_key:
        return []
    query = urllib.parse.urlencode({"key": api_key})
    data = fetch_json(
        f"https://generativelanguage.googleapis.com/v1beta/models?{query}",
        timeout=5.0,
    )
    models = []
    for item in data.get("models", []):
        name = str(item.get("name") or "")
        if not name.startswith("models/"):
            continue
        model_id = name.split("/", 1)[1]
        methods = item.get("supportedGenerationMethods") or []
        if methods and "generateContent" not in methods:
            continue
        models.append(
            model_option(
                model_id,
                item.get("displayName") or model_id,
                source="provider-api",
                source_label="API取得",
            )
        )
    return models


def _sglang_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    base_url = resolve_sglang_base_url(cfg)
    try:
        data = fetch_json(f"{base_url}/models", timeout=1.5)
    except Exception:
        return []
    return [
        model_option(item.get("id"), source="service-api", source_label="API取得")
        for item in data.get("data", [])
        if isinstance(item, dict) and item.get("id")
    ]


def _enterprise_sglang_model(cfg: Any) -> str:
    """Return the single model that the Enterprise SGLang service serves."""
    try:
        from src.llm.sglang_url import enterprise_sglang_model

        return enterprise_sglang_model(cfg)
    except RuntimeError:
        # The central Enterprise/profile boundary could not be established;
        # do not advertise arbitrary SGLang models from a failed lookup.
        raise


def _openai_compatible_local_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    return _discover_openai_compatible_local_models(cfg, fetch_json).models


@dataclass(frozen=True)
class _ModelDiscoveryResult:
    """Runtime model discovery result used by chat-facing projections."""

    models: List[Dict[str, Any]]
    state: str
    error: Optional[str] = None
    # Every endpoint failure was "nothing is listening" (as opposed to a
    # timeout, HTTP error or malformed reply from a running server).
    endpoint_offline: bool = False


MANAGED_RUNTIME_STANDBY_MESSAGE = "停止中（送信時に自動起動）"


def _endpoint_offline_error(exc: BaseException) -> bool:
    """Return whether a discovery failure means the server is not running.

    A timeout or HTTP status comes from a process that owns the port (for
    example a model that is still loading) and stays a real discovery error.
    """

    return _connection_refused_error(exc)


def _discovered_openai_compatible_model(
    model_id: str,
    base_url: str,
) -> Dict[str, Any]:
    """Build metadata for one ID returned by an OpenAI-compatible server.

    Profile metadata is enrichment only.  The ID itself is accepted solely
    because the server returned it from ``/v1/models``.
    """

    # A served ID may belong to either managed local runtime. Keep the
    # profile-owned metadata attached to the discovery result so a normal
    # model selection can resolve the same runtime/profile contract as a
    # static catalog entry. This matters for Strata IQ variants: without it,
    # an active /models response would temporarily look like an untyped
    # external model until the next catalog refresh.
    strata_profile = strata_model_profile(model_id)
    llama_profile = llama_cpp_model_profile(model_id)
    profile = local_server_profile_for_model(model_id) or {}
    server_meta = {
        key: value
        for key, value in profile.items()
        if key in {"server", "server_label"}
    }
    profile_metadata: Dict[str, Any] = {}
    if is_basalt_model(model_id):
        profile_metadata = {
            "supports_reasoning": True, "supports_tools": True,
            "supports_media": True, "media": {"image": True, "audio": False},
            "image": True, "context_length": basalt_pack(basalt_pack_key(model_id))["context_length"],
        }
    elif strata_profile:
        profile_metadata = {
            "runtime": "strata",
            "runtime_profile": strata_profile,
            "details": dict(strata_profile),
        }
        capabilities = strata_profile.get("capabilities")
        if isinstance(capabilities, dict):
            profile_metadata.update(
                {
                    "supports_reasoning": bool(capabilities.get("reasoning")),
                    "supports_tools": bool(capabilities.get("tools")),
                    "supports_media": bool(
                        isinstance(capabilities.get("media"), dict)
                        and any(capabilities["media"].values())
                    ),
                }
            )
            media = capabilities.get("media")
            if isinstance(media, dict):
                profile_metadata["media"] = dict(media)
    elif llama_profile:
        profile_metadata = {
            "runtime": "llama_cpp",
            "runtime_profile": llama_profile,
            "details": dict(llama_profile),
        }
        if isinstance(llama_profile.get("mtp"), dict):
            profile_metadata["mtp"] = dict(llama_profile["mtp"])
        capabilities = llama_cpp_profile_capabilities(profile=llama_profile)
        if isinstance(capabilities, dict):
            profile_metadata.update(
                {
                    "supports_reasoning": bool(capabilities.get("reasoning")),
                    "supports_tools": bool(capabilities.get("tools")),
                    "supports_media": bool(
                        isinstance(capabilities.get("media"), dict)
                        and any(capabilities["media"].values())
                    ),
                }
            )
            media = capabilities.get("media")
            if isinstance(media, dict):
                profile_metadata["media"] = dict(media)
    return model_option(
        model_id,
        source="service-api",
        source_label="API取得",
        base_url=base_url,
        **profile_metadata,
        **server_meta,
    )


def _discover_openai_compatible_local_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> _ModelDiscoveryResult:
    """Discover models from the effective local runtime, fail-closed.

    A successful response (including an empty ``data`` array) is authoritative
    for the runtime.  If every endpoint fails or returns malformed data, the
    result is an error with no models; static/profile/cache entries are never
    substituted here.
    """

    urls = openai_compatible_local_discovery_base_urls(cfg)

    def probe(base_url: str) -> Any:
        models_url = f"{base_url.rstrip('/')}/models"
        if fetch_json is default_fetch_json and _loopback_endpoint_unreachable(models_url):
            return ConnectionRefusedError()
        try:
            api_key = local_api_key_for_url(cfg, base_url)
            return fetch_json(
                models_url,
                headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                timeout=1.5,
            )
        except Exception as exc:
            return exc

    models: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    successful_response = False
    errors: List[str] = []
    endpoint_offline = True
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="aoi-local-probe") as executor:
        responses = list(executor.map(probe, urls))
    for base_url, data in zip(urls, responses):
        if isinstance(data, Exception):
            errors.append(type(data).__name__)
            endpoint_offline = endpoint_offline and _endpoint_offline_error(data)
            continue
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            errors.append("invalid_response")
            endpoint_offline = False
            continue
        successful_response = True
        served_ids = [str(item.get("id") or "").strip() for item in data["data"] if isinstance(item, dict)]
        prepared_ids = [STRATA_QWEN4_UNBOUND_MODEL_ID]
        # edition:personal begin personal
        prepared_ids.append(STRATA_QWEN4_UD_MODEL_ID)
        # edition:personal end personal
        internal_ids = {
            strata_model_profile(profile_id)["canonical_model"]
            for profile_id in prepared_ids
            if profile_id in served_ids
        }
        for model_id in served_ids:
            if not model_id or model_id in seen_ids or model_id in internal_ids:
                continue
            # ID is the persisted routing key. Only the endpoint inference
            # would actually use may advertise it, regardless of probe order.
            if openai_compatible_local_base_url(cfg, model=model_id).rstrip("/") != base_url.rstrip("/"):
                continue
            seen_ids.add(model_id)
            models.append(_discovered_openai_compatible_model(model_id, base_url))
    if successful_response:
        return _ModelDiscoveryResult(
            models=dedupe_models(models),
            state="available" if models else "empty",
            error=None,
        )
    return _ModelDiscoveryResult(
        models=[],
        state="error",
        error="OpenAI互換runtimeのモデル一覧を取得できませんでした"
        + (f" ({', '.join(errors[:3])})" if errors else ""),
        endpoint_offline=bool(errors) and endpoint_offline,
    )


def _discover_sglang_models(
    cfg: Any,
    fetch_json: Callable[..., Dict[str, Any]],
) -> _ModelDiscoveryResult:
    """Discover the models actually served by SGLang."""

    try:
        models_url = f"{resolve_sglang_base_url(cfg).rstrip('/')}/models"
        if fetch_json is default_fetch_json and _personal_compose_sglang_endpoint(models_url):
            raise OSError("inactive_personal_sglang_endpoint")
        if (
            fetch_json is default_fetch_json
            and _loopback_endpoint_unreachable(models_url)
        ):
            raise OSError("endpoint_unreachable")
        data = fetch_json(
            models_url,
            timeout=1.5,
        )
    except Exception as exc:
        return _ModelDiscoveryResult(
            models=[],
            state="error",
            error=f"SGLangモデル一覧を取得できませんでした ({type(exc).__name__})",
        )
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return _ModelDiscoveryResult(
            models=[],
            state="error",
            error="SGLangモデル一覧の応答形式が不正です",
        )
    models = [
        model_option(item.get("id"), source="service-api", source_label="API取得")
        for item in data["data"]
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]
    return _ModelDiscoveryResult(
        models=dedupe_models(models),
        state="available" if models else "empty",
        error=None,
    )


def _global_hidden_provider_ids(cfg: Any) -> List[str]:
    raw = _config_get(cfg, "llm_provider_visibility.hidden_provider_ids", [])
    if isinstance(raw, str):
        values = raw.split(",")
    elif isinstance(raw, (list, tuple, set)):
        values = raw
    else:
        values = []
    result: List[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").strip().lower()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _chat_available_models(
    provider: str,
    cfg: Any,
    catalog_models: List[Dict[str, Any]],
    *,
    ollama_model_manager: Any = None,
    ollama_installed_models: Optional[Dict[str, Any]] = None,
    fetch_json: Callable[..., Dict[str, Any]] = default_fetch_json,
) -> Tuple[List[Dict[str, Any]], Dict[str, Optional[str]]]:
    """Return models safe for chat selection and their discovery state."""

    if provider == "openai_compatible_local":
        result = _discover_openai_compatible_local_models(cfg, fetch_json)
        return result.models, {"state": result.state, "error": result.error}
    if provider == "sglang":
        result = _discover_sglang_models(cfg, fetch_json)
        return result.models, {"state": result.state, "error": result.error}
    if provider == "ollama":
        if ollama_model_manager is None and ollama_installed_models is None:
            return [], {"state": "error", "error": "Ollamaモデル一覧を確認できません"}
        try:
            installed = ollama_installed_models
            if installed is None:
                installed = ollama_model_manager.list_models()
            models = [
                model_option(
                    model_info.get("name") or model_info.get("model"),
                    str(model_info.get("name") or model_info.get("model")),
                    installed=True,
                    size=model_info.get("size"),
                    details=model_info.get("details"),
                    source="installed",
                    source_label="インストール済み",
                )
                for model_info in installed.get("models", [])
                if isinstance(model_info, dict)
                and not _is_ollama_incompatible_model(
                    model_info.get("name") or model_info.get("model")
                )
                and str(model_info.get("name") or model_info.get("model") or "").strip()
            ]
            models = dedupe_models(models)
            return models, {"state": "available" if models else "empty", "error": None}
        except Exception as exc:
            return [], {
                "state": "error",
                "error": f"Ollamaモデル一覧を取得できませんでした ({type(exc).__name__})",
            }
    # Cloud/CLI providers retain their existing provider-specific catalog
    # semantics.  Their catalog entries are the established source of truth.
    return catalog_models, {"state": "catalog", "error": None}


_LOCAL_SERVER_LABELS = {
    "llama_cpp": "llama.cpp",
    "strata": "Strata",
    "freetoken": "freetoken",
    "external": "外部OpenAI互換サーバー（手動設定）",
}


def _project_local_server(cfg: Any, item: Dict[str, Any], *, fixed: bool) -> Dict[str, Any]:
    model_id = item["id"]
    profile = {} if fixed else local_server_profile_for_model(model_id) or {}
    server = "external" if fixed else (
        profile.get("server") or managed_local_runtime_for_model(cfg, model_id) or "external"
    )
    server_label = profile.get("server_label") or _LOCAL_SERVER_LABELS[server]
    label = str(item.get("label") or model_id)
    if server == "basalt":
        label = basalt_pack(basalt_pack_key(model_id))["label"]
    elif not fixed and label == model_id:
        known = (
            llama_cpp_model_profile(model_id)
            or strata_model_profile(model_id)
            or freetoken_model_profile(model_id)
            or {}
        )
        label = known.get("label") or label
    return {
        **item,
        "server": server,
        "server_label": server_label,
        "label": label.removeprefix(f"{server_label} / ").removesuffix(" / FreeToken"),
    }


def _launchable_llama_cpp_models(
    cfg: Any,
    catalog_models: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Advertise installed, auto-startable targets even while llama-server is off.

    Endpoint discovery alone creates a cold-start deadlock: Chat cannot select
    the model whose first turn would start the server. Use the same read-only
    runtime resolver as session preflight; static names or cached models alone
    never prove that a target can be launched. Manual/external endpoints still
    require successful server discovery.
    """
    from src.service_manager import resolve_llama_cpp_runtime

    candidates = {str(profile["id"]) for profile in llama_cpp_model_profiles()}
    candidates.update(str(profile["id"]) for profile in strata_model_profiles())
    candidates.update(str(profile["id"]) for profile in freetoken_model_profiles())
    saved_model = provider_saved_model("openai_compatible_local", cfg)
    if saved_model:
        candidates.add(saved_model)
    def inspect_option(option: Dict[str, Any]) -> Dict[str, Any] | None:
        model_id = str(option.get("id") or "").strip()
        if is_basalt_model(model_id):
            from .llm_engine_switch_service import local_selection_state

            state = local_selection_state(cfg, model_id, start=False)
            if state == "not_installed":
                return None
            return {
                **option,
                "source": "managed-local",
                "source_label": "インストール済み（選択時に自動起動）",
                "installed": True,
                "managed_runtime": True,
                "runtime_state": state,
            }
        # An explicitly supplied compatibility profile may be absent from
        # the public registry. The resolver still owns that route.
        runtime = managed_local_runtime_for_model(cfg, model_id)
        if runtime not in {"strata", "freetoken", "llama_cpp"} and model_id not in candidates:
            return None
        if not provider_runtime_ownership(
            "openai_compatible_local", cfg, model=model_id
        ).managed_runtime:
            return None
        if runtime in {"strata", "freetoken"}:
            if not ManagedLocalRuntimeManager(cfg).status(model_id, runtime).get("prepared"):
                return None
        else:
            resolved = resolve_llama_cpp_runtime(cfg, model=model_id)
            if not (resolved.get("managed") and resolved.get("auto_start") and resolved.get("state") == "ready"):
                return None
        return {
            **option,
            "source": "managed-local",
            "source_label": "インストール済み（送信時に自動起動）",
            "installed": True,
            "managed_runtime": True,
        }
    # Independent, read-only filesystem validations previously incurred a
    # serial realpath/status cost for every local profile on the first model
    # catalogue request. map() keeps the established stable catalogue order.
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="aoi-local-inventory") as executor:
        return [item for item in executor.map(inspect_option, catalog_models) if item is not None]


def _strata_static_catalog_settings(cfg: Any, model: str) -> Dict[str, Any]:
    """Project Strata settings without touching prepared artifact paths.

    The settings catalog is also read while a model is loading.  Static
    profile/config values are enough for that screen; artifact validation is
    owned by the explicit runtime status/setup paths.
    """

    from src.services.strata_runtime import strata_config_key, strata_external

    profile = strata_model_profile(model)
    if profile is None:
        raise ValueError("未対応のStrata profileです")
    raw = _config_get(cfg, strata_config_key(model), {})
    raw = raw if isinstance(raw, dict) else {}
    ownership = provider_runtime_ownership(
        "openai_compatible_local", cfg, model=model
    )
    operator_only = strata_external(cfg)

    def _bool_value(value: Any, default: bool) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    default_port = profile.get("default_port", 8080)
    try:
        port = int(raw.get("port", default_port))
    except (TypeError, ValueError):
        port = default_port
    if not 1 <= port <= 65535:
        port = default_port
    deepseek = str(profile.get("setup_family") or "").casefold() == "deepseek41"
    try:
        context_size = int(
            profile.get("default_context_size", 32768)
            if deepseek
            else raw.get("context_size", profile.get("default_context_size", 32768))
        )
    except (TypeError, ValueError):
        context_size = int(profile.get("default_context_size", 32768))
    try:
        readiness_timeout = float(raw.get("readiness_timeout", 600))
    except (TypeError, ValueError):
        readiness_timeout = 600.0
    host = str(raw.get("host") or "127.0.0.1")
    vision = "none" if deepseek or profile.get("setup_family") == "qwen4-35b-a3b" else str(raw.get("vision") or "none")
    if profile.get("offline_prepare"):
        vision = str(raw.get("vision") or profile["default_vision"])
    auto_start = _bool_value(
        os.getenv("STRATA_AUTO_START", raw.get("auto_start")),
        True,
    ) and bool(ownership.managed_runtime)
    base_url = openai_compatible_local_base_url(cfg, model=model)
    runtime_state = "unknown" if ownership.managed_runtime else "external"
    return {
        "host": host,
        "port": port,
        "context_size": context_size,
        "vision": vision,
        "vision_enabled": vision != "none",
        **({"mtp_enabled": raw.get("mtp_enabled", profile.get("default_mtp_enabled")) is True} if profile.get("offline_prepare") else {}),
        "auto_start": auto_start,
        "readiness_timeout": readiness_timeout,
        "runtime": "strata",
        "server_profile": "strata",
        "runtime_profile": profile,
        "base_url": base_url,
        "process_owner": ownership.process_owner,
        "managed_runtime": ownership.managed_runtime,
        "operator_only": operator_only,
        "ownership": ownership.to_dict(),
        "runtime_state": runtime_state,
        "runtime_status": runtime_state,
        "runtime_installed": None,
        "model_installed": None,
        "prepared": None,
        "prepare_supported": bool(ownership.managed_runtime),
    }


def _strata_catalog_settings(
    cfg: Any,
    model: str,
    *,
    include_runtime_status: bool = True,
) -> Dict[str, Any]:
    if not include_runtime_status:
        return _strata_static_catalog_settings(cfg, model)
    from src.services.strata_runtime import strata_settings, strata_prepared_config, strata_vision_enabled

    settings = strata_settings(cfg, model=model)
    ownership = provider_runtime_ownership("openai_compatible_local", cfg, model=model)
    try:
        status = ManagedLocalRuntimeManager(cfg).status(model, "strata")
    except Exception:
        status = {"status": "unavailable", "prepare_supported": False}
    profile = strata_model_profile(model)
    context = settings["context_size"]
    vision = False
    if status.get("prepared"):
        try:
            prepared = strata_prepared_config(settings)
            vision = strata_vision_enabled(settings, prepared)
            args = prepared.get("args", [])
            for flag in ("--max-context", "--max-ctx", "--ctx-size", "-c", "--context"):
                if flag in args and args.index(flag) + 1 < len(args):
                    context = int(args[args.index(flag) + 1])
                    break
        except (OSError, ValueError):
            pass
    if profile:
        profile["capabilities"]["media"]["image"] = vision
    return {
        **{key: settings[key] for key in ("host", "port", "context_size", "vision", "auto_start", "readiness_timeout")},
        "runtime": "strata", "server_profile": "strata", "runtime_profile": profile,
        "base_url": openai_compatible_local_base_url(cfg, model=model),
        "context_size": context, "vision_enabled": vision,
        "process_owner": ownership.process_owner, "managed_runtime": ownership.managed_runtime,
        "ownership": ownership.to_dict(),
        **{key: status.get(key) for key in ("runtime_installed", "model_installed", "prepared", "prepare_supported")},
        "runtime_state": status.get("status"), "runtime_status": status.get("status"),
    }


def _freetoken_catalog_settings(
    cfg: Any,
    model: str,
    *,
    include_runtime_status: bool = True,
) -> Dict[str, Any]:
    profile = freetoken_model_profile(model)
    selected_model = str((profile or {}).get("id") or model or "").strip()
    ownership = provider_runtime_ownership(
        "openai_compatible_local", cfg, model=selected_model
    )
    raw = _config_get(cfg, "openai_compatible_local.freetoken", {})
    raw = raw if isinstance(raw, dict) else {}
    host = str(
        os.environ.get("FREETOKEN_HOST")
        or raw.get("host")
        or FREETOKEN_DEFAULT_HOST
    ).strip() or FREETOKEN_DEFAULT_HOST
    try:
        port = int(
            os.environ.get("FREETOKEN_PORT")
            or raw.get("port", FREETOKEN_DEFAULT_PORT)
        )
    except (TypeError, ValueError):
        port = FREETOKEN_DEFAULT_PORT
    if not (1 <= port <= 65535):
        port = FREETOKEN_DEFAULT_PORT

    status = {}
    if include_runtime_status:
        try:
            status = ManagedLocalRuntimeManager(cfg).status(
                selected_model,
                "freetoken",
            )
        except Exception:
            status = {}
    runtime_status = str(status.get("status") or "unknown")
    return {
        "runtime": "freetoken",
        "server_profile": "freetoken",
        "runtime_profile": profile,
        "base_url": openai_compatible_local_base_url(
            cfg,
            model=selected_model,
        ),
        "host": host,
        "port": port,
        "auto_start": ownership.managed_runtime,
        "runtime_state": (
            runtime_status if ownership.managed_runtime else "external"
        ),
        "runtime_status": runtime_status,
        "runtime_installed": bool(status.get("runtime_installed")),
        "model_installed": bool(status.get("model_installed")),
        "prepared": bool(status.get("prepared")),
        "prepare_supported": bool(status.get("prepare_supported", False)),
        "process_owner": ownership.process_owner,
        "managed_runtime": ownership.managed_runtime,
        "server_state": ownership.server_state,
        "ownership": ownership.to_dict(),
    }


def _enrich_freetoken_catalog_models(
    cfg: Any,
    models: List[Dict[str, Any]],
    *,
    include_runtime_status: bool = True,
) -> List[Dict[str, Any]]:
    enriched: List[Dict[str, Any]] = []
    for model in models:
        model_id = str(model.get("id") or "").strip()
        if strata_model_profile(model_id):
            settings = _strata_catalog_settings(
                cfg,
                model_id,
                include_runtime_status=include_runtime_status,
            )
            enriched.append({**model, **{key: settings[key] for key in (
                "runtime", "runtime_state", "runtime_status", "process_owner", "managed_runtime", "ownership", "runtime_profile")},
                "context_length": settings["context_size"],
                "media": {"image": settings["vision_enabled"], "audio": False}})
            continue
        if managed_local_runtime_for_model(cfg, model_id) != "freetoken":
            enriched.append(model)
            continue
        if model.get("runtime") == "freetoken" and "runtime_state" in model:
            enriched.append(model)
            continue
        settings = _freetoken_catalog_settings(
            cfg,
            model_id,
            include_runtime_status=include_runtime_status,
        )
        next_model = dict(model)
        for key in (
            "runtime",
            "runtime_state",
            "runtime_status",
            "host",
            "port",
            "process_owner",
            "managed_runtime",
            "ownership",
        ):
            next_model[key] = settings[key]
        next_model["runtime_profile"] = freetoken_model_profile(model_id)
        enriched.append(next_model)
    return enriched


def _local_profile_for_model(model_id: str) -> tuple[str | None, Dict[str, Any] | None]:
    if is_basalt_model(model_id):
        key = basalt_pack_key(model_id)
        return "basalt", dict(basalt_pack(key)) if key else None
    profile = strata_model_profile(model_id)
    if profile is not None:
        return "strata", profile
    profile = freetoken_model_profile(model_id)
    if profile is not None:
        return "freetoken", profile
    profile = llama_cpp_model_profile(model_id)
    if profile is not None:
        return "llama_cpp", profile
    return None, None


def _annotate_local_model_management(
    cfg: Any,
    models: List[Dict[str, Any]],
    *,
    checked: bool,
    launchable_ids: set[str],
) -> List[Dict[str, Any]]:
    """Annotate settings rows with installation/management state.

    ``installed`` is True/False only when the filesystem inventory was
    actually checked (or for Basalt, whose pinned receipt is cheap);
    otherwise it is None (unknown, inventory pending) rather than a
    guessed False. ``installable``/``deletable`` drive the settings UI
    buttons; the delete/prepare APIs re-validate everything server-side.
    """
    def annotate(item: Dict[str, Any]) -> Dict[str, Any]:
        model_id = str(item.get("id") or "").strip()
        runtime, profile = _local_profile_for_model(model_id)
        if runtime is None or profile is None:
            return {
                **item,
                "local_managed": False,
                "installed": (
                    None if item.get("source") == "provider-cache"
                    else item.get("installed")
                ),
                "downloadable": False,
                "installable": False,
                "deletable": False,
            }
        downloadable = bool(
            runtime in {"llama_cpp", "freetoken", "strata"}
            and (profile.get("source_repository") or profile.get("model_repository"))
            and (runtime != "llama_cpp" or profile.get("gguf_filename"))
        )
        manual_note = ""
        if runtime == "basalt":
            manual_note = "Basaltパックは手動配置です（設定からのダウンロードは未対応）。"
        elif runtime == "llama_cpp" and not downloadable:
            manual_note = "配布元が登録されていないため、GGUFの手動配置が必要です。"
        elif profile.get("offline_prepare"):
            manual_note = str(profile.get("setup_notice") or "配置済みファイルから生成します。")
        installed: bool | None = None
        runtime_state = item.get("runtime_state")
        prepare_supported = downloadable or runtime == "strata"
        managed = True
        if runtime == "basalt":
            # Basalt state was already resolved from its pinned receipt.
            if isinstance(item.get("installed"), bool):
                installed = bool(item["installed"])
            elif checked:
                installed = model_id in launchable_ids
        elif checked:
            try:
                managed = provider_runtime_ownership(
                    "openai_compatible_local", cfg, model=model_id
                ).managed_runtime
            except Exception:
                managed = False
            try:
                status = ManagedLocalRuntimeManager(cfg).status_for_poll(
                    model_id, runtime
                )
            except Exception:
                status = {}
            installed = bool(status.get("model_installed")) or model_id in launchable_ids
            runtime_state = status.get("status") or runtime_state
            if isinstance(status.get("prepare_supported"), bool):
                prepare_supported = bool(status["prepare_supported"])
        return {
            **item,
            "runtime": runtime,
            "local_managed": True,
            "managed_runtime": managed,
            "installed": installed,
            "runtime_state": runtime_state or ("not_installed" if installed is False else runtime_state),
            "downloadable": bool(downloadable and installed is not True),
            "installable": bool(
                downloadable and prepare_supported and managed
                and installed is False
            ),
            "deletable": bool(installed is True and managed),
            "prepare_supported": bool(prepare_supported),
            "manual_install_note": manual_note,
            "download_gb": profile.get("download_gb"),
        }

    if checked and len(models) > 1:
        with ThreadPoolExecutor(
            max_workers=8, thread_name_prefix="aoi-local-management"
        ) as executor:
            return list(executor.map(annotate, models))
    return [annotate(item) for item in models]


def remove_model_from_catalog_cache(
    model_id: str,
    cache_path: Path | str = DEFAULT_MODEL_CATALOG_CACHE_PATH,
) -> bool:
    """Drop one local model from the persisted catalog cache, if present."""
    cache = load_model_catalog_cache(cache_path)
    providers = cache.get("providers") if isinstance(cache, dict) else None
    if not isinstance(providers, dict):
        return False
    changed = False
    for provider in ("openai_compatible_local", "ollama"):
        entry = providers.get(provider)
        if not isinstance(entry, dict) or not isinstance(entry.get("models"), list):
            continue
        kept = [
            item for item in entry["models"]
            if not (
                isinstance(item, dict)
                and str(item.get("id") or item.get("model") or "").strip().casefold()
                == str(model_id or "").strip().casefold()
            )
        ]
        if len(kept) != len(entry["models"]):
            entry["models"] = kept
            changed = True
    if changed:
        save_model_catalog_cache(cache, cache_path)
    return changed


def _cached_local_inventory(
    cfg: Any, models: List[Dict[str, Any]], *, check_installation: bool = True,
) -> List[Dict[str, Any]]:
    """Cache alone never proves a local model is available.

    Chat visibility for local models comes only from live endpoint
    discovery or on-disk installation proof (_launchable_llama_cpp_models).
    A months-old catalog cache entry for deleted weights must not
    resurrect the model in chat, for managed and external endpoints alike.
    The cached rows still feed the settings catalog, where installation
    state is annotated separately.
    """
    return []


def _verified_cached_local_models(
    models: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Keep only models verified by an earlier explicit local discovery."""

    cached: List[Dict[str, Any]] = []
    for model in models:
        if str(model.get("source") or "") != "provider-cache":
            continue
        next_model = dict(model)
        model_id = str(next_model.get("id") or "").strip()
        strata_profile = strata_model_profile(model_id)
        freetoken_profile = freetoken_model_profile(model_id)
        llama_profile = llama_cpp_model_profile(model_id)
        profile = strata_profile or freetoken_profile or llama_profile
        if profile is not None:
            next_model.setdefault("runtime_profile", profile)
            next_model.setdefault("runtime", profile.get("runtime"))
            capabilities = profile.get("capabilities")
            if isinstance(capabilities, dict):
                next_model.setdefault(
                    "supports_reasoning", bool(capabilities.get("reasoning"))
                )
                next_model.setdefault("supports_tools", bool(capabilities.get("tools")))
                media = capabilities.get("media")
                if isinstance(media, dict):
                    next_model.setdefault("media", dict(media))
        cached.append(next_model)
    return dedupe_models(cached)


def provider_models(
    provider: str,
    cfg: Any,
    *,
    include_remote: bool = False,
    cached_models: Optional[List[Dict[str, Any]]] = None,
    cached_authoritative: bool = False,
    remote_state: Optional[Dict[str, str]] = None,
    ollama_model_manager: Any = None,
    ollama_installed_models: Optional[Dict[str, Any]] = None,
    fetch_json: Callable[..., Dict[str, Any]] = default_fetch_json,
    include_runtime_status: bool = True,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    if isinstance(remote_state, dict):
        remote_state["status"] = "not_requested"
    if provider == "codex-cli":
        # Account metadata wins when Astra is also in the CLI listing.
        models = dedupe_models((codex_cli_account_models() or []) + _static_models(provider))
    elif provider == "deepinfra" and cached_authoritative:
        models = dedupe_models(cached_models or [])
    else:
        models = dedupe_models((cached_models or []) + _static_models(provider))
    if provider in {"antigravity-cli", "grok-cli"}:
        cli_account_models.schedule_refresh_if_stale(provider)
        discovered = cli_account_models.account_models(provider)
        if discovered is not None:
            static = _static_models(provider)
            by_id = {item["id"]: item for item in static}
            template = next((item for item in static if item["id"] != "default"), {})
            models = [dict(by_id["default"])] if provider == "antigravity-cli" else []
            for item in discovered:
                if item["id"] == "default" and provider == "antigravity-cli":
                    continue
                merged = dict(by_id.get(item["id"], template))
                merged.update(item)
                models.append(merged)
            models = dedupe_models(models)
    remote_error = None

    if include_remote:
        try:
            if provider == "openrouter":
                remote_models = _openrouter_models(fetch_json)
                if remote_models:
                    models = dedupe_models(remote_models + _static_models(provider))
            elif provider == "kimi":
                models = dedupe_models(_kimi_models(cfg, fetch_json) + models)
            elif provider == "deepseek":
                models = dedupe_models(_deepseek_models(cfg, fetch_json) + models)
            elif provider == "deepinfra":
                remote_models = _deepinfra_models(cfg, fetch_json)
                if (
                    isinstance(remote_models, _DeepInfraModelsResult)
                    and not remote_models.fetched
                ):
                    if isinstance(remote_state, dict):
                        remote_state["status"] = "not_fetched"
                    raise ValueError("deepinfra model list is not configured")
                if (
                    isinstance(remote_models, _DeepInfraModelsResult)
                    and remote_models.fetched
                    and not remote_models.valid_payload
                ):
                    raise ValueError("deepinfra model list payload is invalid")
                if (
                    isinstance(remote_models, _DeepInfraModelsResult)
                    and remote_models.success
                ):
                    if isinstance(remote_state, dict):
                        remote_state["status"] = "success"
                    # A valid empty response is authoritative too; it clears
                    # stale IDs until the next successful registry snapshot.
                    models = dedupe_models(remote_models)
                    if models and cached_authoritative:
                        cached_by_id = {
                            str(item.get("id") or "").strip(): item
                            for item in (cached_models or [])
                            if str(item.get("id") or "").strip()
                        }
                        for model in models:
                            cached = cached_by_id.get(model.get("id"))
                            if not cached:
                                continue
                            for key in (
                                "supports_reasoning",
                                "supports_tools",
                                "supports_response_format",
                                "reasoning_effort_options",
                                "reasoning_effort_default",
                                "context_length",
                                "context_window_tokens",
                                "description",
                                "replaced_by",
                            ):
                                if model.get(key) is None and cached.get(key) is not None:
                                    model[key] = cached[key]
                            cached_media = cached.get("media")
                            model_media = model.get("media")
                            if isinstance(cached_media, dict):
                                merged_media = dict(cached_media)
                                if isinstance(model_media, dict):
                                    merged_media.update(model_media)
                                model["media"] = merged_media
                elif remote_models:
                    if isinstance(remote_state, dict):
                        remote_state["status"] = "success"
                    # A successful registry response is authoritative.  Do
                    # not resurrect removed IDs from an older cache/static
                    # seed; the configured current model is reinserted by the
                    # catalog builder below when necessary.
                    models = dedupe_models(remote_models)
            elif provider == "openai":
                models = dedupe_models(_openai_models(cfg, fetch_json) + models)
            elif provider == "gemini":
                models = dedupe_models(_gemini_models(cfg, fetch_json) + models)
            elif provider == "sglang":
                models = dedupe_models(_sglang_models(cfg, fetch_json) + models)
            elif provider == "openai_compatible_local":
                models = dedupe_models(
                    _openai_compatible_local_models(cfg, fetch_json) + models
                )
            # CLI providers intentionally do not reuse generic provider APIs.
        except Exception as exc:
            if isinstance(remote_state, dict) and provider == "deepinfra":
                remote_state["status"] = "error"
            remote_error = (
                DEEPINFRA_MODEL_CATALOG_ERROR
                if provider == "deepinfra"
                else str(exc)
            )

    if provider == "ollama" and ollama_model_manager is not None:
        try:
            installed = ollama_installed_models
            if installed is None:
                installed = ollama_model_manager.list_models()
            installed_models = []
            for model_info in installed.get("models", []):
                name = model_info.get("name") or model_info.get("model")
                if _is_ollama_incompatible_model(name):
                    continue
                if name:
                    installed_models.append(
                        model_option(
                            name,
                            str(name),
                            installed=True,
                            size=model_info.get("size"),
                            details=model_info.get("details"),
                            source="installed",
                            source_label="インストール済み",
                        )
                    )
            models = dedupe_models(installed_models + models)
        except Exception as exc:
            remote_error = str(exc)

    if provider == "sglang":
        enterprise_model = _enterprise_sglang_model(cfg)
        enterprise_model = _safe_model_id(enterprise_model)
        if enterprise_model:
            models = [
                model
                for model in models
                if str(model.get("id") or model.get("model") or "").strip()
                == enterprise_model
            ]
            if not models:
                models = [
                    model_option(
                        enterprise_model,
                        enterprise_model,
                        source="provider-configured",
                        source_label="Enterprise設定",
                    )
                ]

    if provider == "openai_compatible_local" and include_runtime_status:
        models = _enrich_freetoken_catalog_models(
            cfg,
            models,
            include_runtime_status=True,
        )

    media_capabilities = {
        "openai": {"image": True, "audio": False},
        "gemini": {"image": True, "audio": True},
        "deepseek": {"image": False, "audio": False},
        # DeepInfra hosts heterogeneous models; dynamic per-model metadata is
        # merged below.  Static seed entries still carry their known media flags.
        "deepinfra": {},
        "codex-cli": {"image": True, "audio": False},
        "antigravity-cli": {"image": True, "audio": True},
        "claude": {"image": True, "audio": False},
        "grok": {"image": True, "audio": False},
    }.get(provider, {"image": False, "audio": False})
    annotated_models = [
        {
            **model,
            "media": {
                **media_capabilities,
                **(model.get("media") if isinstance(model.get("media"), dict) else {}),
            },
        }
        for model in dedupe_models(models)
    ]
    if provider == "openrouter":
        for model in annotated_models:
            # Previous catalog versions persisted provider-wide false defaults.
            # They are not evidence about an individual cached model.
            media = dict(model.get("media") or {})
            media.pop("image", None)
            media.pop("audio", None)
            architecture = model.get("architecture")
            modalities = None
            if isinstance(architecture, dict):
                inputs = architecture.get("input_modalities")
                if isinstance(inputs, list):
                    modalities = {str(value).strip().lower() for value in inputs}
                elif isinstance(architecture.get("modality"), str) and "->" in architecture["modality"]:
                    modalities = {value.strip().lower() for value in architecture["modality"].split("->", 1)[0].split("+")}
            if modalities is not None:
                media.update({kind: kind in modalities for kind in ("image", "audio")})
                if "video" in media:
                    media["video"] = "video" in modalities
            elif "video" in media:
                media.pop("video")
            model["media"] = media
    annotated_models = enrich_openai_model_context_metadata(provider, annotated_models)
    return sort_provider_models(provider, annotated_models), remote_error


_MTP_RUNTIME_FIELDS = (
    "mtp_enabled",
    "mtp_model_path",
    "mtp_supported",
    "mtp_available",
    "mtp_status",
    "mtp_reason",
    "mtp_artifact_path",
    "mtp_resolved_model_path",
    "mtp_variant_model_path",
    "mtp_mode",
)


def _llama_cpp_mtp_projection(
    canonical_runtime: Any,
    canonical_settings: Any,
    profile: Optional[Dict[str, Any]],
    *,
    external: bool = False,
) -> Dict[str, Any]:
    """Merge profile MTP metadata with the resolver's canonical state.

    Runtime versions may expose the computed fields at the top-level result,
    inside ``settings``, or (during a rolling upgrade) only expose the profile
    contract.  Prefer explicit resolver values, preserving ``False`` and
    empty-string clears, then fall back to profile defaults without making
    artifact availability a prerequisite for the base runtime.
    """

    runtime = canonical_runtime if isinstance(canonical_runtime, dict) else {}
    settings = canonical_settings if isinstance(canonical_settings, dict) else {}
    profile_mtp = profile.get("mtp") if isinstance(profile, dict) else None
    profile_mtp = profile_mtp if isinstance(profile_mtp, dict) else {}

    def _pick(key: str, default: Any = None) -> Any:
        for source in (runtime, settings):
            if key in source and source[key] is not None:
                return source[key]
        return default

    if external:
        external_status = str(runtime.get("mtp_status") or "not_applicable")
        external_reason = str(runtime.get("mtp_reason") or "").strip()
        return {
            "mtp_enabled": False,
            "mtp_model_path": "",
            "mtp_supported": False,
            "mtp_available": False,
            "mtp_status": external_status,
            "mtp_reason": external_reason
            or "local-modelは外部OpenAI互換serverのため、AoiTalkはMTPを管理しません。",
            "mtp_artifact_path": "",
            "mtp_resolved_model_path": "",
            "mtp_variant_model_path": "",
            "mtp_mode": "unavailable",
        }

    supported_value = _pick("mtp_supported", profile_mtp.get("supported", False))
    supported = bool(supported_value)
    default_enabled = bool(profile_mtp.get("default_enabled", False))
    enabled_value = _pick("mtp_enabled", default_enabled if supported else False)
    enabled = bool(enabled_value)
    artifact_path = _pick("mtp_artifact_path", None)
    if artifact_path is None:
        artifact_path = _pick("mtp_model_path", "")
    artifact_path = str(artifact_path or "")
    resolved_artifact_path = _pick("mtp_resolved_model_path", artifact_path)
    resolved_artifact_path = str(resolved_artifact_path or "")
    variant_model_path = str(_pick("mtp_variant_model_path", "") or "")
    mode = str(_pick("mtp_mode", profile_mtp.get("mode", "unavailable")) or "unavailable")
    model_path = _pick("mtp_model_path", "")
    model_path = str(model_path or "")
    # A stale user path is not meaningful for embedded or explicitly
    # unavailable profiles. Keep it out of the catalog/UI projection so a
    # Qwen profile switch cannot make an incompatible artifact look selected.
    if not supported or mode != "companion":
        model_path = ""
        if mode != "companion":
            artifact_path = ""
            resolved_artifact_path = ""
    if not supported or mode != "embedded":
        variant_model_path = ""

    available_value = _pick("mtp_available", None)
    status_value = _pick("mtp_status", None)
    reason_value = _pick("mtp_reason", None)
    available = bool(available_value) if available_value is not None else False
    if available_value is None:
        status_text = str(status_value or "").strip().lower()
        available = status_text in {"available", "ready", "enabled"}
        if artifact_path and enabled and supported and not status_text:
            # A resolver that predates explicit availability can still expose
            # a resolved artifact path as an affirmative signal.
            available = True

    status = str(status_value or "").strip()
    if not status:
        if not supported:
            status = "unsupported"
        elif not enabled:
            status = "disabled"
        elif available:
            status = "available"
        else:
            status = "unavailable"

    # A discovered path is useful only while the embedded variant is actually
    # available. Do not expose a stale absolute path after a failed nested
    # runtime/CLI compatibility check or a partial bundle.
    if not available:
        variant_model_path = ""

    reason = reason_value
    if reason is None or str(reason).strip() == "":
        reason = profile_mtp.get("reason") or profile_mtp.get("ui_notice")
    reason = str(reason).strip() if reason is not None else None
    return {
        "mtp_enabled": enabled,
        "mtp_model_path": model_path,
        "mtp_supported": supported,
        "mtp_available": available,
        "mtp_status": status,
        "mtp_reason": reason,
        "mtp_artifact_path": artifact_path,
        "mtp_resolved_model_path": resolved_artifact_path,
        "mtp_variant_model_path": variant_model_path,
        "mtp_mode": mode,
    }


def _llama_cpp_catalog_settings(cfg: Any, model: Optional[str] = None) -> Dict[str, Any]:
    """Expose the persisted llama.cpp contract to the settings UI."""

    # Keep catalog/UI metadata on the same resolver contract used by engine
    # switching and session targets.  The import is intentionally lazy to
    # avoid coupling the service-manager package to catalog construction at
    # module import time.
    from src.service_manager._local_llm_servers import resolve_llama_cpp_runtime

    canonical_runtime = resolve_llama_cpp_runtime(cfg, model=model)
    canonical_settings = canonical_runtime.get("settings")
    canonical_settings = (
        canonical_settings if isinstance(canonical_settings, dict) else {}
    )

    raw = _config_get(cfg, "openai_compatible_local.llama_cpp", {})
    raw = dict(raw) if isinstance(raw, dict) else {}
    try:
        model_root_resolution = resolve_llama_cpp_model_root(cfg, settings=raw)
    except ValueError:
        # Catalog reads must remain available when an older persisted setting
        # is malformed or points through a rejected path.  The dedicated
        # model-root endpoint still reports the validation error and accepts
        # an empty reset; rendering the UI against the repository-local
        # default keeps that recovery action reachable.
        model_root_resolution = resolve_llama_cpp_model_root(
            cfg,
            explicit="",
        )
    try:
        model_root_override = canonicalize_llama_cpp_model_root_override(
            raw.get("model_root"),
            create=False,
        )
    except ValueError:
        # Keep catalog construction deterministic for a stale invalid setting;
        # the dedicated settings endpoint still rejects that value on write.
        model_root_override = None
    selected_model = str(
        model
        or _config_get(cfg, "openai_compatible_local.model", "")
        or _config_get(cfg, "llm_model", "")
        or ""
    ).strip()
    model_profile = llama_cpp_model_profile(selected_model)
    external_local_model = selected_model.casefold() == "local-model"
    # A registered profile describes request capabilities and launch defaults,
    # but it does not by itself establish process ownership.  In particular,
    # an Enterprise operator-owned router deliberately selects a known Qwen or
    # Gemma profile while setting ``auto_start=false``.  Keep ownership on the
    # central provider/runtime contract so catalog projections cannot redirect
    # the configured endpoint to llama.cpp's managed host/port.
    ownership = provider_runtime_ownership(
        "openai_compatible_local",
        cfg,
        model=selected_model,
    )
    managed_runtime = bool(ownership.managed_runtime)
    runtime_declared = bool(
        not external_local_model and llama_cpp_runtime_declared(raw)
    )
    if external_local_model:
        # ``local-model`` is an operator-owned endpoint.  Keep stale managed
        # keys out of the catalog/UI projection so a profile switch cannot
        # make the external server look launchable by AoiTalk.
        canonical_settings = {
            **canonical_settings,
            "model_path": "",
            "model_alias": "",
            "executable": "",
        }

    # Preserve explicit persisted input values when talking to an older
    # resolver that has not yet added the MTP fields to its canonical result.
    # The current resolver wins whenever it supplies a field, including an
    # explicit ``False`` or an empty artifact path.
    mtp_resolution_settings = dict(canonical_settings)
    # Only the toggle is user-persisted. The artifact path is resolver output
    # and must not be resurrected from stale raw configuration.
    for key in ("mtp_enabled",):
        if key in raw:
            mtp_resolution_settings[key] = raw[key]
    mtp_projection = _llama_cpp_mtp_projection(
        canonical_runtime,
        mtp_resolution_settings,
        model_profile,
        external=external_local_model,
    )

    def _value(key: str, default: Any) -> Any:
        env_names = {
            "executable": ("LLAMA_CPP_EXECUTABLE", "LLAMA_SERVER_EXE"),
            "model_path": ("LLAMA_CPP_MODEL_PATH",),
            "model_alias": ("LLAMA_CPP_MODEL_ALIAS",),
            "host": ("LLAMA_CPP_HOST",),
            "port": ("LLAMA_CPP_PORT",),
            "context_size": ("LLAMA_CPP_CONTEXT_SIZE",),
            "gpu_layers": ("LLAMA_CPP_GPU_LAYERS",),
            "extra_args": ("LLAMA_CPP_EXTRA_ARGS",),
            "auto_start": ("LLAMA_CPP_AUTO_START",),
            "readiness_timeout": ("LLAMA_CPP_READINESS_TIMEOUT",),
        }.get(key, ())
        if key == "model_path" and llama_cpp_profile_legacy_kind(model_profile) == "muse-glimmer":
            env_names = (*env_names, "MUSE_GLIMMER_MODEL_PATH")
        env_value = next(
            (
                os.getenv(name)
                for name in env_names
                if os.getenv(name) is not None and str(os.getenv(name)).strip() != ""
            ),
            None,
        )
        if env_value is not None:
            return env_value
        raw_value = raw.get(key)
        if raw_value is None or (isinstance(raw_value, str) and raw_value.strip() == ""):
            return default
        return raw_value

    host = str(_value("host", LLAMA_CPP_DEFAULT_HOST) or LLAMA_CPP_DEFAULT_HOST)
    base_host = "127.0.0.1" if host in {"0.0.0.0", "::", "[::]", "::0"} else host
    try:
        port = int(_value("port", LLAMA_CPP_DEFAULT_PORT))
    except (TypeError, ValueError):
        port = LLAMA_CPP_DEFAULT_PORT
    if not (1 <= port <= 65535):
        port = LLAMA_CPP_DEFAULT_PORT
    base_host_for_url = (
        base_host if ":" not in base_host or base_host.startswith("[") else f"[{base_host}]"
    )
    base_url = f"http://{base_host_for_url}:{port}/v1"
    if not managed_runtime or (not model_profile and not runtime_declared):
        # A local-model selection is an external OpenAI-compatible endpoint;
        # preserve its configured URL instead of exposing the llama.cpp
        # host/port defaults merely because the nested mapping has ``None``
        # placeholders left by a profile switch.  The same rule applies to a
        # known profile attached to an operator-owned router (auto_start=false)
        # because profile metadata must never imply process ownership.
        base_url = openai_compatible_local_base_url(cfg, model=selected_model)
    context_size = _value(
        "context_size",
        int(model_profile.get("default_context_size"))
        if model_profile and model_profile.get("default_context_size")
        else LLAMA_CPP_DEFAULT_CONTEXT_SIZE,
    )
    gpu_layers_default = (
        model_profile.get("default_gpu_layers")
        if model_profile and model_profile.get("default_gpu_layers") is not None
        else LLAMA_CPP_DEFAULT_GPU_LAYERS
    )
    gpu_layers = _value("gpu_layers", gpu_layers_default)
    timeout = _value("readiness_timeout", LLAMA_CPP_DEFAULT_READINESS_TIMEOUT)
    try:
        context_size = int(context_size)
    except (TypeError, ValueError):
        context_size = LLAMA_CPP_DEFAULT_CONTEXT_SIZE
    if isinstance(gpu_layers, str) and gpu_layers.strip().casefold() == "auto":
        gpu_layers = "auto"
    else:
        try:
            gpu_layers = int(gpu_layers)
        except (TypeError, ValueError):
            gpu_layers = (
                "auto"
                if str(gpu_layers_default).strip().casefold() == "auto"
                else LLAMA_CPP_DEFAULT_GPU_LAYERS
            )
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = LLAMA_CPP_DEFAULT_READINESS_TIMEOUT
    auto_start = _value("auto_start", True)
    if isinstance(auto_start, str):
        auto_start = auto_start.strip().lower() in {"1", "true", "yes", "on"}
    else:
        auto_start = bool(auto_start)
    extra_args = _value(
        "extra_args",
        list(model_profile.get("default_args") or []) if model_profile else [],
    )
    if isinstance(extra_args, str):
        extra_args = [extra_args]
    elif not isinstance(extra_args, list):
        extra_args = list(extra_args) if isinstance(extra_args, tuple) else []
    model_alias = str(
        _value(
            "model_alias",
            str(model_profile.get("served_alias") or selected_model)
            if model_profile
            else selected_model,
        )
        or (str(model_profile.get("served_alias") or selected_model) if model_profile else selected_model)
    )
    profile_details = dict(model_profile or {})
    effort_metadata = llama_cpp_reasoning_effort_metadata(profile=model_profile)
    effective_effort = (
        str(canonical_settings.get("reasoning_effort") or "").strip().lower()
        if effort_metadata
        else ""
    )
    if effort_metadata and effective_effort not in effort_metadata["options"]:
        effective_effort = str(effort_metadata["default"])
    legacy_kind = llama_cpp_profile_legacy_kind(model_profile)
    return {
        "runtime": "llama_cpp"
        if managed_runtime and (model_profile or runtime_declared)
        else "external",
        "server_profile": "llama.cpp" if (model_profile or runtime_declared) else "custom",
        "process_owner": ownership.process_owner,
        "managed_runtime": managed_runtime,
        "ownership": ownership.to_dict(),
        "runtime_profile": model_profile,
        "reasoning_effort": effective_effort or None,
        "reasoning_effort_options": list(effort_metadata["options"])
        if effort_metadata
        else [],
        "reasoning_effort_default": effort_metadata["default"]
        if effort_metadata
        else None,
        "reasoning_effort_supports_disable": bool(effort_metadata["supports_disable"])
        if effort_metadata
        else False,
        "reasoning_effort_wire": (
            dict(effort_metadata["wire"])
            if effort_metadata and isinstance(effort_metadata.get("wire"), dict)
            else None
        ),
        "runtime_state": str(canonical_runtime.get("state") or "unmanaged"),
        "runtime_error": canonical_runtime.get("error"),
        "model_path_source": str(canonical_runtime.get("model_path_source") or "missing"),
        "model_path_status": str(canonical_runtime.get("model_path_status") or "not_applicable"),
        "executable_status": str(canonical_runtime.get("executable_status") or "not_applicable"),
        "minimum_build": canonical_runtime.get("minimum_build"),
        "base_url": base_url,
        "executable": str(canonical_settings.get("executable", _value("executable", "")) or ""),
        "model_path": str(canonical_settings.get("model_path", _value("model_path", "")) or ""),
        "model_root": str(model_root_resolution.path),
        "model_root_default": str(model_root_resolution.default),
        "model_root_override": str(model_root_override or ""),
        "model_root_source": model_root_resolution.source,
        "model_alias": str(canonical_settings.get("model_alias", model_alias) or model_alias),
        "host": str(canonical_settings.get("host", host) or host),
        "port": canonical_settings.get("port", port),
        "context_size": canonical_settings.get("context_size", context_size),
        "gpu_layers": canonical_settings.get("gpu_layers", gpu_layers),
        "extra_args": [str(item) for item in canonical_settings.get("extra_args", extra_args)],
        "auto_start": bool(canonical_settings.get("auto_start", auto_start)),
        "readiness_timeout": canonical_settings.get("readiness_timeout", timeout),
        "readiness_timeout_seconds": canonical_settings.get("readiness_timeout", timeout),
        **mtp_projection,
        "profile_id": str(profile_details.get("id") or ""),
        "served_alias": str(profile_details.get("served_alias") or ""),
        "mtp": (
            dict(profile_details.get("mtp"))
            if isinstance(profile_details.get("mtp"), dict)
            else None
        ),
        "alias_locked": bool(profile_details.get("alias_locked")),
        "official_filename": str(
            profile_details.get("gguf_filename")
            or profile_details.get("official_filename")
            or ""
        ),
        "model_filename": str(
            profile_details.get("gguf_filename")
            or profile_details.get("model_filename")
            or ""
        ),
        "filename": str(
            profile_details.get("gguf_filename")
            or profile_details.get("filename")
            or ""
        ),
        "quantization": profile_details.get("quantization"),
        "native_context_length": profile_details.get("native_context_size")
        or profile_details.get("native_context_length"),
        "native_context_size": profile_details.get("native_context_size"),
        "gguf_filename": profile_details.get("gguf_filename"),
        "gguf_filenames": (
            list(profile_details.get("gguf_filenames"))
            if isinstance(profile_details.get("gguf_filenames"), (list, tuple))
            else []
        ),
        "gguf_shard_count": profile_details.get("gguf_shard_count"),
        "gguf_repository_subdir": profile_details.get("gguf_repository_subdir"),
        "default_gpu_layers": profile_details.get("default_gpu_layers"),
        "required_llama_cpp_commit": profile_details.get(
            "required_llama_cpp_commit"
        ),
        "source_repository": profile_details.get("source_repository"),
        "source_url": profile_details.get("source_url"),
        "minimum_llama_cpp_build": profile_details.get("minimum_llama_cpp_build"),
        "reasoning_tools_minimum_llama_cpp_build": profile_details.get(
            "reasoning_tools_minimum_llama_cpp_build"
        ),
        "required_args": list(profile_details.get("required_args") or []),
        "jinja_required": bool(profile_details.get("jinja_required")),
        "supports_reasoning": bool(
            profile_details.get("supports_reasoning")
            if "supports_reasoning" in profile_details
            else (
                profile_details.get("capabilities", {}).get("reasoning")
                if isinstance(profile_details.get("capabilities"), dict)
                else False
            )
        ),
        "supports_tools": bool(
            profile_details.get("supports_tools")
            if "supports_tools" in profile_details
            else (
                profile_details.get("capabilities", {}).get("tools")
                if isinstance(profile_details.get("capabilities"), dict)
                else False
            )
        ),
        "supports_media": bool(
            profile_details.get("supports_media")
            if "supports_media" in profile_details
            else (
                any(profile_details.get("capabilities", {}).get("media", {}).values())
                if isinstance(profile_details.get("capabilities", {}).get("media"), dict)
                else False
            )
        ),
        # Legacy names remain readable for existing clients only when the
        # corresponding profile exists; never leak those values to another ID.
        # edition:personal begin personal-ai
        "muse_model_filename": (
            str(
                profile_details.get("gguf_filename")
                or profile_details.get("filename")
                or ""
            )
            if legacy_kind == "muse-glimmer"
            else ""
        ),
        "muse_minimum_llama_cpp_build": (
            profile_details.get("minimum_llama_cpp_build")
            if legacy_kind == "muse-glimmer"
            else None
        ),
        # edition:personal end personal-ai
    }


def provider_settings(
    provider: str,
    cfg: Any,
    model: Optional[str] = None,
    *,
    include_runtime_status: bool = True,
) -> Dict[str, Any]:
    if provider == "openai_compatible_local":
        api_key = (
            _config_get(cfg, "openai_compatible_local.api_key")
            or _config_get(cfg, "openai_compatible_local_api_key")
            or os.environ.get("OPENAI_COMPATIBLE_LOCAL_API_KEY")
            or ""
        )
        selected_runtime_model = str(
            model
            or _config_get(cfg, "openai_compatible_local.model", "")
            or _config_get(cfg, "llm_model", "")
            or ""
        ).strip().casefold()
        runtime_identity = managed_local_runtime_for_model(
            cfg,
            selected_runtime_model,
        )
        if is_basalt_model(selected_runtime_model):
            runtime_identity = "basalt"
            runtime_settings = {
                "runtime": runtime_identity,
                "server_profile": runtime_identity,
                "base_url": openai_compatible_local_base_url(cfg, model=selected_runtime_model),
            }
            selected_profile = None
        elif runtime_identity == "strata":
            if include_runtime_status:
                runtime_settings = _strata_catalog_settings(
                    cfg,
                    model or selected_runtime_model,
                )
            else:
                runtime_settings = _strata_catalog_settings(
                    cfg,
                    model or selected_runtime_model,
                    include_runtime_status=False,
                )
            selected_profile = runtime_settings["runtime_profile"]
        elif runtime_identity == "freetoken":
            runtime_settings = _freetoken_catalog_settings(
                cfg,
                selected_runtime_model,
                include_runtime_status=include_runtime_status,
            )
            selected_profile = freetoken_model_profile(selected_runtime_model)
        else:
            runtime_settings = _llama_cpp_catalog_settings(cfg, model)
            selected_profile = llama_cpp_model_profile(
                model or selected_runtime_model
            )
        ownership = provider_runtime_ownership(
            "openai_compatible_local",
            cfg,
            model=model or selected_runtime_model,
        )
        # ``managed_runtime`` is the sole lifecycle/endpoint ownership gate.
        # A known profile remains useful for capability and request metadata,
        # even when its endpoint is owned by an external router.
        runtime_owned = bool(ownership.managed_runtime)
        effort_metadata = llama_cpp_reasoning_effort_metadata(profile=selected_profile)
        always_thinking = (
            llama_cpp_thinking_mode(profile=selected_profile) == "always"
        )
        response_mode_options = (
            list(reasoning_effort_options_for_model(
                "openai_compatible_local",
                model or selected_runtime_model,
            ))
            if runtime_identity == "strata"
            else []
        )
        response_mode = str(
            _config_get(cfg, "llm_runtime_mode", "") or ""
        ).strip().lower()
        if response_mode not in response_mode_options:
            response_mode = response_mode_options[0] if response_mode_options else ""
        configured_tools = bool(
            _config_get(cfg, "openai_compatible_local.enable_tools", False)
        )
        profile_capabilities = (
            selected_profile.get("capabilities")
            if isinstance(selected_profile, dict)
            else None
        )
        if runtime_identity == "freetoken":
            configured_tools = bool(
                configured_tools
                and isinstance(profile_capabilities, dict)
                and profile_capabilities.get("tools")
            )
        elif _llama_cpp_profile_capability(
            model or selected_runtime_model,
            "tools",
        ) is False:
            configured_tools = False
        return {
            "base_url": runtime_settings["base_url"]
            if runtime_owned
            else openai_compatible_local_base_url(cfg, model=model),
            "api_key_configured": bool(api_key),
            "api_key_placeholder": "dummy" if not api_key else "設定済み",
            "enable_tools": configured_tools,
            "enable_response_format": bool(
                _config_get(
                    cfg, "openai_compatible_local.enable_response_format", False
                )
            ),
            "enable_extra_body": bool(
                _config_get(cfg, "openai_compatible_local.enable_extra_body", False)
            ),
            "runtime": runtime_settings["runtime"],
            "runtime_settings": runtime_settings,
            "llama_cpp": (
                runtime_settings if runtime_identity not in {"freetoken", "strata", "basalt"} else {}
            ),
            "strata": runtime_settings if runtime_identity == "strata" else {},
            "freetoken": (
                runtime_settings if runtime_identity == "freetoken" else {}
            ),
            "runtime_profile": selected_profile,
            "process_owner": ownership.process_owner,
            "managed_runtime": runtime_owned,
            "ownership": ownership.to_dict(),
            **(
                {
                    key: runtime_settings.get(key)
                    for key in (
                        "runtime_state",
                        "runtime_status",
                        "runtime_installed",
                        "model_installed",
                        "prepared",
                        "prepare_supported",
                    )
                }
                if runtime_identity in {"freetoken", "strata"}
                else {}
            ),
            # Keep the active selection's MTP projection available both in
            # the canonical llama_cpp settings object and at provider level
            # for clients that do not recursively inspect runtime_settings.
            "mtp": (
                dict(runtime_settings.get("mtp"))
                if isinstance(runtime_settings.get("mtp"), dict)
                else None
            ),
            **{
                key: runtime_settings.get(key)
                for key in _MTP_RUNTIME_FIELDS
            },
            "reasoning_effort": (
                runtime_settings.get("reasoning_effort")
                if effort_metadata
                else ("always" if always_thinking else response_mode or None)
            ),
            "reasoning_effort_options": list(effort_metadata["options"])
            if effort_metadata
            else (["always"] if always_thinking else response_mode_options),
            "reasoning_effort_default": effort_metadata["default"]
            if effort_metadata
            else (
                "always"
                if always_thinking
                else (response_mode_options[0] if response_mode_options else None)
            ),
            "reasoning_effort_kind": (
                "reasoning_effort"
                if effort_metadata
                else (
                    "reasoning_effort"
                    if always_thinking
                    else ("response_mode" if response_mode_options else None)
                )
            ),
            "reasoning_effort_supports_disable": bool(effort_metadata["supports_disable"])
            if effort_metadata
            else False,
            "reasoning_effort_wire": (
                dict(effort_metadata["wire"])
                if effort_metadata and isinstance(effort_metadata.get("wire"), dict)
                else None
            ),
        }
    if provider == "ollama":
        return {
            "base_url": _config_get(cfg, "ollama.base_url", "http://127.0.0.1:11434/v1"),
            "api_key_configured": bool(_config_get(cfg, "ollama.api_key", "")),
            "api_key_placeholder": "ollama",
            "enable_tools": bool(_config_get(cfg, "ollama.enable_tools", False)),
        }
    if provider == "openrouter":
        api_key = _config_get(cfg, "openrouter_api_key") or os.environ.get(
            "OPENROUTER_API_KEY", ""
        )
        return {
            "base_url": _config_get(
                cfg, "openrouter.base_url", "https://openrouter.ai/api/v1"
            ),
            "api_key_configured": bool(api_key),
            "api_key_placeholder": "設定済み" if api_key else "",
            "enable_tools": True,
        }
    if provider == "deepseek":
        api_key = _config_get(cfg, "deepseek_api_key") or os.environ.get(
            "DEEPSEEK_API_KEY", ""
        )
        return {
            "base_url": (
                _config_get(cfg, "deepseek_base_url")
                or os.environ.get("DEEPSEEK_BASE_URL")
                or _config_get(cfg, "deepseek.base_url", "https://api.deepseek.com")
                or "https://api.deepseek.com"
            ),
            "api_key_configured": bool(api_key),
            "api_key_placeholder": "設定済み" if api_key else "",
            "reasoning_effort": _config_get(cfg, "deepseek.reasoning_effort", "high"),
            "reasoning_effort_options": ["none", "high", "max"],
            "enable_tools": True,
        }
    if provider == "deepinfra":
        api_key = _config_get(cfg, "deepinfra_api_key") or os.environ.get(
            "DEEPINFRA_TOKEN", ""
        )
        return {
            "base_url": (
                _config_get(cfg, "deepinfra.base_url")
                or _config_get(cfg, "deepinfra_base_url")
                or os.environ.get("DEEPINFRA_BASE_URL")
                or DEEPINFRA_CHAT_BASE_URL
            ),
            "api_key_configured": bool(api_key),
            "api_key_placeholder": "設定済み" if api_key else "",
            "reasoning_effort": _config_get(cfg, "deepinfra.reasoning_effort", "high"),
            "reasoning_effort_options": ["none", "low", "medium", "high"],
            "enable_tools": True,
        }
    # edition:personal begin free-team
    if provider in provider_extensions.PROVIDERS:
        state = provider_extensions.setup_state(cfg, provider)
        return {"base_url": provider_extensions.resolved_base_url(cfg, provider),
                "api_key_configured": bool(state["key_configured"]),
                "api_key_placeholder": "設定済み" if state["key_configured"] else "",
                "enable_tools": True, "subscription_ready": state["available"],
                "free_only": True, "key_required": state["key_required"],
                "unavailable_reason": state["reason"], "limits": state["limits"],
                "signup_url": state["signup_url"]}
    # edition:personal end free-team
    if provider == "mistral":
        from ..llm.mistral_subscription import BASE_URL, available, configured_key
        return {"base_url": BASE_URL, "api_key_configured": bool(configured_key(cfg)),
                "api_key_placeholder": "configured" if configured_key(cfg) else "",
                "enable_tools": True, "subscription_ready": available(cfg)}
    if provider == "opencode-go":
        from ..llm.opencode_go import BASE_URL, available, configured_key
        return {"base_url": BASE_URL, "api_key_configured": bool(configured_key(cfg)),
                "api_key_placeholder": "設定済み" if configured_key(cfg) else "",
                "enable_tools": True, "subscription_ready": available(cfg)}
    # edition:personal begin free-team
    if provider == "hiapi":
        api_key = _config_get(cfg, "hiapi_api_key") or os.environ.get("HIAPI_API_KEY", "")
        return {"base_url": _config_get(cfg, "hiapi.base_url") or _config_get(cfg, "hiapi_base_url") or "https://api.hiapi.ai/v1",
                "model": model or _config_get(cfg, "hiapi.model") or "deepseek-v4.1-flash",
                "api_key_configured": bool(api_key), "api_key_placeholder": "設定済み" if api_key else "", "enable_tools": True}
    # edition:personal end free-team
    if provider == "kimi":
        api_key = _config_get(cfg, "kimi_api_key") or os.environ.get(
            "MOONSHOT_API_KEY", ""
        )
        return {
            "base_url": _config_get(
                cfg, "kimi_base_url"
            ) or os.environ.get("MOONSHOT_BASE_URL") or _config_get(
                cfg, "kimi.base_url", "https://api.moonshot.ai/v1"
            ),
            "api_key_configured": bool(api_key),
            "api_key_placeholder": "設定済み" if api_key else "",
            "reasoning_effort": "max",
            "reasoning_effort_options": ["max"],
            "enable_tools": True,
        }
    if provider == "sglang":
        sglang_base_url = resolve_sglang_base_url(cfg)
        return {
            "base_url": sglang_base_url,
            "api_key_configured": bool(_config_get(cfg, "sglang_api_key", "")),
            "api_key_placeholder": "dummy",
            "enable_tools": True,
        }
    if provider == "codex-cli":
        selected_model = str(
            model
            or _config_get(cfg, "codex_cli.model", "")
            or CODEX_DEFAULT_MODEL
        )
        return {
            "reasoning_effort": _config_get(
                cfg, "codex_cli.reasoning_effort", "medium"
            ),
            "reasoning_effort_options": reasoning_effort_options_for_model(
                provider, selected_model
            ),
        }
    if provider == "claude-cli":
        return {
            "reasoning_effort": _config_get(
                cfg, "claude_cli.reasoning_effort", "medium"
            ),
            "reasoning_effort_options": CLAUDE_REASONING_EFFORT_OPTIONS,
        }
    if provider == "grok-cli":
        return {
            "api_key_configured": bool(os.environ.get("XAI_API_KEY")),
        }
    return {}


def _normalize_model_id_for_effort(model: str) -> str:
    value = str(model or "").strip().lower()
    if "/" in value and value.startswith("openai/"):
        value = value.split("/", 1)[1]
    return value


def _llama_cpp_profile_capability(
    model: str,
    capability: str,
) -> Optional[bool]:
    """Return an explicitly declared capability for a known llama profile.

    ``None`` is intentionally distinct from ``False``: an unknown/external
    local endpoint, and legacy profiles without a capability declaration,
    must retain the provider's historical behaviour.  Only an explicit
    profile value can disable a generic feature.
    """

    capabilities = llama_cpp_profile_capabilities(model)
    if not isinstance(capabilities, dict) or capability not in capabilities:
        return None
    return bool(capabilities.get(capability))


def _gpt5_minor_version(model_id: str) -> Optional[int]:
    match = re.match(r"^gpt-5\.(\d+)(?:[-.]|$)", model_id)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None
def _is_gpt5_pro_model(model_id: str) -> bool:
    return bool(re.search(r"-pro(?:-|$)", model_id))


def reasoning_effort_options_for_model(
    provider: str,
    model: str,
    config: Any = None,
) -> List[str]:
    """Return user-selectable effort values for the active provider/model."""

    provider_id = str(provider or "").strip().lower()
    model_id = _normalize_model_id_for_effort(model)

    if provider_id == "codex-cli":
        for account_model in codex_cli_account_models() or []:
            if _normalize_model_id_for_effort(account_model["id"]) == model_id and account_model["reasoning_effort_options"]:
                return account_model["reasoning_effort_options"]
        if model_id == "gpt-6.3-astra":
            return ["low", "medium", "high", "xhigh", "max"]
        if model_id == "gpt-5.6-sol" or model_id.startswith("gpt-5.6-sol-"):
            return CODEX_GPT56_SOL_REASONING_EFFORT_OPTIONS
        if model_id == "gpt-5.6-luna" or model_id.startswith("gpt-5.6-luna-"):
            return CODEX_GPT56_LUNA_REASONING_EFFORT_OPTIONS
        if model_id == "gpt-6-luna" or model_id.startswith("gpt-6-luna-"):
            return CODEX_GPT6_LUNA_REASONING_EFFORT_OPTIONS
        return CODEX_REASONING_EFFORT_OPTIONS
    if provider_id == "claude-cli":
        return CLAUDE_REASONING_EFFORT_OPTIONS
    if provider_id == "deepseek":
        return ["none", "high", "max"]
    if provider_id == "deepinfra":
        return ["none", "low", "medium", "high"]
    if provider_id == "kimi" and model_id == "kimi-k3":
        return ["max"]
    if provider_id == "openai":
        if model_id == "gpt-6.1-sol":
            return ["low", "medium", "high", "xhigh", "max"]
        if "-codex" in model_id or model_id.startswith("codex"):
            return OPENAI_CODEX_REASONING_EFFORT_OPTIONS
        minor = _gpt5_minor_version(model_id)
        if _is_gpt5_pro_model(model_id):
            if model_id.startswith("gpt-5-pro"):
                return ["high"]
            if minor is not None and minor >= 2:
                return OPENAI_GPT52_PRO_REASONING_EFFORT_OPTIONS
        if minor == 6:
            return OPENAI_GPT56_REASONING_EFFORT_OPTIONS
        if model_id == "gpt-5.1":
            return OPENAI_GPT51_REASONING_EFFORT_OPTIONS
        if minor is not None and minor >= 2:
            return OPENAI_FULL_REASONING_EFFORT_OPTIONS
        if model_id == "gpt-5" or model_id.startswith("gpt-5-"):
            return OPENAI_GPT5_REASONING_EFFORT_OPTIONS
        if model_id.startswith("gpt-oss"):
            return OPENAI_STANDARD_REASONING_EFFORT_OPTIONS
    if provider_id == "ollama":
        return ollama_mode_options_for_model(model)
    if provider_id == "openai_compatible_local":
        # A known profile may explicitly declare that it has no reasoning
        # contract.  Do not expose the generic local fast/thinking fallback
        # for that profile; unknown external ``local-model`` keeps it.
        if _llama_cpp_profile_capability(model, "reasoning") is False:
            return []
        if llama_cpp_thinking_mode(model) == "always":
            # The official template always opens a thinking turn.  Keep a
            # single explicit option so settings/chat clients cannot expose a
            # generic fast/non-thinking branch for this profile.
            return ["always"]
        managed_options = llama_cpp_reasoning_effort_options(model)
        return managed_options or FAST_THINKING_MODE_OPTIONS
    if provider_id in {"gemini", "sglang"}:
        return FAST_THINKING_MODE_OPTIONS
    return []


def llm_mode_kind_for_provider(
    provider: str,
    model: str,
    config: Any = None,
) -> str:
    provider_id = str(provider or "").strip().lower()
    if provider_id in {"codex-cli", "claude-cli"}:
        return "reasoning_effort"
    if provider_id in {
        "openai",
        "deepseek",
        "deepinfra",
        "kimi",
    } and reasoning_effort_options_for_model(provider, model, config=config):
        return "reasoning_effort"
    if provider_id == "openai_compatible_local":
        if _llama_cpp_profile_capability(model, "reasoning") is False:
            return "response_mode"
        if llama_cpp_thinking_mode(model) == "always":
            return "reasoning_effort"
        if llama_cpp_reasoning_effort_metadata(model=model):
            return "reasoning_effort"
    return "response_mode"


def default_llm_mode_for_options(options: List[str]) -> str:
    if "medium" in options:
        return "medium"
    if "fast" in options:
        return "fast"
    return options[0] if options else "fast"


def reasoning_effort_default_for_model(provider: str, model: str) -> Optional[str]:
    """Return a profile/catalog default without changing persisted config."""

    if str(provider or "").strip().lower() == "openai_compatible_local":
        if _llama_cpp_profile_capability(model, "reasoning") is False:
            return None
        if llama_cpp_thinking_mode(model) == "always":
            return "always"
        return llama_cpp_reasoning_effort_default(model)
    return None


def build_llm_mode_state(
    cfg: Any,
    *,
    client: Any = None,
) -> Dict[str, Any]:
    provider = str(_config_get(cfg, "llm_provider", "openai") or "openai")
    default_model = CODEX_DEFAULT_MODEL if provider == "codex-cli" else "gpt-4o"
    model = str(_config_get(cfg, "llm_model", "") or default_model)
    deployment = resolve_llm_deployment(cfg)
    if deployment is not None:
        provider = deployment.effective_provider
        model = deployment.effective_model
    options = reasoning_effort_options_for_model(provider, model, config=cfg)
    local_reasoning_disabled = (
        provider.strip().lower() == "openai_compatible_local"
        and _llama_cpp_profile_capability(model, "reasoning") is False
    )
    if not options and not local_reasoning_disabled:
        options = FAST_THINKING_MODE_OPTIONS

    kind = llm_mode_kind_for_provider(provider, model, config=cfg)
    if provider == "codex-cli":
        current = _config_get(cfg, "codex_cli.reasoning_effort", None)
    elif provider == "claude-cli":
        current = _config_get(cfg, "claude_cli.reasoning_effort", None)
    elif provider == "openai" and kind == "reasoning_effort":
        current = _config_get(cfg, "openai.reasoning_effort", None)
    elif provider == "deepseek" and kind == "reasoning_effort":
        current = _config_get(cfg, "deepseek.reasoning_effort", "high")
    elif provider == "deepinfra" and kind == "reasoning_effort":
        current = _config_get(cfg, "deepinfra.reasoning_effort", "high")
    elif provider == "openai_compatible_local" and kind == "reasoning_effort":
        current = _config_get(
            cfg,
            "openai_compatible_local.llama_cpp.reasoning_effort",
            None,
        )
    elif client is not None and hasattr(client, "get_llm_mode"):
        current = client.get_llm_mode()
    else:
        current = None

    mode = str(current or "").strip()
    if local_reasoning_disabled:
        # Keep the state explicit rather than inventing ``fast`` for a model
        # whose profile declares no reasoning/thinking capability.
        mode = ""
    elif mode not in options:
        mode = reasoning_effort_default_for_model(provider, model) or default_llm_mode_for_options(options)

    state = {
        "mode": mode,
        "available_modes": options,
        "labels": {value: LLM_MODE_LABELS.get(value, value) for value in options},
        "kind": kind,
        "provider": provider,
        "model": model,
    }
    if deployment is not None:
        state["deployment"] = deployment.metadata()
    return state


def _provider_source(models: List[Dict[str, Any]], refreshed: bool) -> str:
    sources = {str(model.get("source") or "") for model in models}
    if "provider-api" in sources or "service-api" in sources:
        return "remote"
    if "provider-cache" in sources:
        return "cached"
    if "installed" in sources:
        return "installed"
    if "cli-suggested" in sources:
        return "cli-suggested"
    if "platform-suggested" in sources:
        return "platform-suggested"
    return "static" if not refreshed else "static-suggested"


def provider_saved_model(provider: str, cfg: Any) -> Optional[str]:
    current_p = _config_get(cfg, "llm_provider", "openai")
    current_m = _config_get(cfg, "llm_model", "" if provider == "codex-cli" else "gpt-4o")
    if provider == current_p and current_m:
        candidate = str(current_m).strip()
        if candidate and not is_retired_model(candidate):
            return candidate

    for key in PROVIDER_MODEL_CONFIG_KEYS.get(provider, ()):
        value = _config_get(cfg, key)
        if value:
            candidate = str(value).strip()
            if candidate and not is_retired_model(candidate):
                return candidate

    return None


def model_role_models_by_provider(cfg: Any) -> Dict[str, List[Dict[str, str]]]:
    """Project only the saved, concrete routes of independently configured tasks."""
    result: Dict[str, List[Dict[str, str]]] = {}
    roles = _config_get(cfg, "model_roles.roles", {})
    if not isinstance(roles, Mapping):
        return result
    for role in ("summarize", "code", "review", "research", "title"):
        block = roles.get(role)
        if not isinstance(block, Mapping) or not isinstance(block.get("routes"), list):
            continue
        for index, route in enumerate(block["routes"]):
            if not isinstance(route, Mapping):
                continue
            if str(route.get("kind") or "").strip().lower() == "pool":
                continue
            provider = str(route.get("provider") or "").strip().lower()
            model = str(route.get("model") or "").strip()
            if (
                not provider
                or not model
                or is_retired_model(model)
                or (provider == "ollama" and _is_ollama_incompatible_model(model))
            ):
                continue
            result.setdefault(provider, []).append(
                {
                    "role": role,
                    "route_index": str(index),
                    "model": model,
                }
            )
    return result


def build_model_catalog(
    cfg: Any,
    *,
    ollama_model_manager: Any = None,
    include_remote: bool = False,
    refresh_provider: Optional[str] = None,
    cached_catalog: Optional[Dict[str, Any]] = None,
    fetch_json: Callable[..., Dict[str, Any]] = default_fetch_json,
    include_runtime_models: bool = False,
    include_installed_local_models: bool = False,
) -> Dict[str, Any]:
    current_p = _config_get(cfg, "llm_provider", "openai")
    current_m = _config_get(cfg, "llm_model", CODEX_DEFAULT_MODEL if current_p == "codex-cli" else "gpt-4o")
    current_m = "" if is_retired_model(current_m) else str(current_m or "").strip()
    deployment = resolve_llm_deployment(cfg)
    role_models = model_role_models_by_provider(cfg)
    providers = []
    refresh_target = (refresh_provider or "").strip() or None

    # Runtime discovery is synchronous by design (the public catalog builder
    # is also used by CLI callers), but local/SGLang probes must not be
    # serialized. A dead loopback endpoint otherwise costs one timeout per
    # provider (~1.5s each), making metadata requests exceed the browser
    # timeout even when the selected provider is a cloud model. The probes are
    # read-only and independent, so run both network checks in parallel and
    # consume their results in the stable provider order below.
    runtime_discovery_results: dict[str, _ModelDiscoveryResult] = {}
    ollama_installed_models: Optional[Dict[str, Any]] = None
    if include_runtime_models:
        probe_functions: dict[str, Callable[..., Any]] = {
            "sglang": _discover_sglang_models,
            "openai_compatible_local": _discover_openai_compatible_local_models,
        }
        if ollama_model_manager is not None:
            probe_functions["ollama"] = (
                lambda _cfg, _fetch: ollama_model_manager.list_models()
            )
        probe_targets: list[tuple[str, Callable[..., Any]]] = []
        for runtime_provider, probe in probe_functions.items():
            provider_available = True
            if deployment is not None:
                provider_available, _ = deployment.provider_available(runtime_provider)
            fixed_provider = bool(
                deployment is not None
                and deployment.fixed
                and runtime_provider == deployment.effective_provider
            )
            if provider_available and not fixed_provider:
                probe_targets.append((runtime_provider, probe))

        if probe_targets:
            with ThreadPoolExecutor(
                max_workers=len(probe_targets),
                thread_name_prefix="aoi-llm-discovery",
            ) as executor:
                futures = {
                    provider: executor.submit(probe, cfg, fetch_json)
                    for provider, probe in probe_targets
                }
                for provider, future in futures.items():
                    try:
                        result = future.result()
                        if provider == "ollama":
                            ollama_installed_models = result
                        else:
                            runtime_discovery_results[provider] = result
                    except Exception as exc:
                        # Individual helpers are fail-closed, but preserve
                        # that contract for custom fetchers/test doubles that
                        # raise outside the helper itself.
                        if provider == "ollama":
                            ollama_installed_models = {
                                "success": False,
                                "models": [],
                            }
                        else:
                            runtime_discovery_results[provider] = _ModelDiscoveryResult(
                                models=[],
                                state="error",
                                error=f"{provider}モデル一覧を取得できませんでした ({type(exc).__name__})",
                            )

    for provider in PROVIDER_ORDER:
        provider_available = True
        availability_reason: Optional[str] = None
        if deployment is not None:
            provider_available, availability_reason = deployment.provider_available(provider)

        should_refresh = (
            provider_available
            and include_remote
            and (refresh_target is None or refresh_target == provider)
        )
        fixed_provider = bool(
            deployment is not None
            and deployment.fixed
            and provider == deployment.effective_provider
        )
        runtime_discovery = runtime_discovery_results.get(provider)
        remote_state: Dict[str, str] = {}
        if not provider_available:
            # Do not even call provider_models for blocked providers.  This is
            # important for an Enterprise deployment where stale ``sglang``
            # configuration must not result in a /models request.
            models, error = [], None
        elif fixed_provider:
            models, error = [
                model_option(
                    deployment.effective_model,
                    deployment.effective_model,
                    source="deployment-configured",
                    source_label="Enterprise deployment",
                    provider_configured=True,
                )
            ], None
            should_refresh = False
        else:
            provider_cache = _cache_entry(cached_catalog, provider)
            models, error = provider_models(
                provider,
                cfg,
                # The runtime probe already supplies the authoritative model
                # list for strict providers. Avoid issuing the same /models
                # request a second time on an explicit catalog refresh.
                include_remote=should_refresh and runtime_discovery is None,
                cached_models=cached_provider_models(provider, cached_catalog),
                cached_authoritative=(
                    provider == "deepinfra"
                    and isinstance(provider_cache.get("models"), list)
                ),
                remote_state=remote_state,
                # A static first response must not probe the Ollama daemon.
                # The background inventory and explicit refresh do so later.
                ollama_model_manager=ollama_model_manager if (include_runtime_models or include_installed_local_models) else None,
                ollama_installed_models=ollama_installed_models,
                fetch_json=fetch_json,
                include_runtime_status=False,
            )
            if runtime_discovery is not None and provider in {
                "openai_compatible_local",
                "sglang",
            }:
                models = dedupe_models(
                    runtime_discovery.models + models
                )
                if runtime_discovery.error and not error:
                    error = runtime_discovery.error
        # ``models`` is the settings/download catalog and intentionally keeps
        # static profiles, cached suggestions and saved selections.  Chat
        # must use a separate projection that represents what the runtime can
        # serve right now; local discovery failures are therefore fail-closed.
        if not provider_available:
            chat_models: List[Dict[str, Any]] = []
            availability: Dict[str, Optional[str]] = {
                "state": "blocked",
                "error": availability_reason,
            }
        elif fixed_provider:
            # A fixed deployment is the runtime authority even though its
            # endpoint is intentionally not probed.
            chat_models = [dict(model) for model in models]
            chat_models = enrich_openai_model_context_metadata(provider, chat_models)
            chat_models = enrich_model_reasoning_options(provider, chat_models)
            if provider == "openai_compatible_local":
                chat_models = _enrich_freetoken_catalog_models(
                    cfg,
                    chat_models,
                    include_runtime_status=include_runtime_models,
                )
            availability = {"state": "available", "error": None}
        elif not include_runtime_models and provider in {
            "openai_compatible_local",
            "ollama",
            "sglang",
        }:
            # Settings callers can opt into runtime probing, but the default
            # catalog build remains side-effect-free and preserves the full
            # static/download catalog for configuration screens.
            if provider == "openai_compatible_local":
                chat_models = _cached_local_inventory(
                    cfg, models, check_installation=include_installed_local_models,
                )
            else:
                chat_models = []
            availability = (
                {"state": "available", "error": None}
                if chat_models
                else {"state": "not_checked", "error": None}
            )
        elif provider in runtime_discovery_results:
            discovery = runtime_discovery_results[provider]
            chat_models = discovery.models
            availability = {
                "state": discovery.state,
                "error": discovery.error,
            }
            chat_models = enrich_openai_model_context_metadata(provider, chat_models)
            chat_models = enrich_model_reasoning_options(provider, chat_models)
            if provider == "openai_compatible_local":
                chat_models = _enrich_freetoken_catalog_models(
                    cfg,
                    chat_models,
                    include_runtime_status=include_runtime_models,
                )
        else:
            chat_models, availability = _chat_available_models(
                provider,
                cfg,
                models,
                ollama_model_manager=ollama_model_manager,
                ollama_installed_models=ollama_installed_models,
                fetch_json=fetch_json,
            )
            chat_models = enrich_openai_model_context_metadata(provider, chat_models)
            chat_models = enrich_model_reasoning_options(provider, chat_models)
            if provider == "openai_compatible_local":
                chat_models = _enrich_freetoken_catalog_models(
                    cfg,
                    chat_models,
                    include_runtime_status=include_runtime_models,
                )
        saved_model = provider_saved_model(provider, cfg) if provider_available else None
        enterprise_model = (
            enterprise_sglang_model(cfg)
            if provider == "sglang" and deployment is None
            else ""
        )
        if fixed_provider and deployment is not None:
            saved_model = deployment.effective_model
            enterprise_model = ""
        saved_model = _safe_model_id(saved_model)
        if enterprise_model:
            # Stale DB/team values must never be reinserted after the provider
            # list has been narrowed to the model actually served by SGLang.
            saved_model = _safe_model_id(enterprise_model)
        if provider == "ollama" and _is_ollama_incompatible_model(saved_model):
            saved_model = None
        # Settings ``models`` lists every registered local profile (plus
        # cached/saved rows) with installation state annotated below.
        # ``chat_models`` only carries live discovery plus launchable
        # on-disk proof, added further down. A saved selection pointing at
        # a not-installed model is kept verbatim and shown as such.
        # Keep the saved selection visible as configured_model without
        # turning stale Codex settings into selectable account models.
        if provider != "codex-cli" and saved_model and not any(m["id"] == saved_model for m in models):
            server_profile = (
                local_server_profile_for_model(saved_model)
                if provider == "openai_compatible_local"
                else None
            ) or {}
            models.insert(
                0,
                model_option(
                    saved_model,
                    saved_model,
                    **server_profile,
                    custom_current=provider == current_p,
                    provider_configured=True,
                    source="provider-configured",
                    source_label="現在の設定" if provider == current_p else "保存済み設定",
                ),
            )
        configured_role_models = (
            []
            if provider == "codex-cli" or enterprise_model or fixed_provider or not provider_available
            else role_models.get(provider, [])
        )
        for configured_role in reversed(configured_role_models):
            configured_model = configured_role["model"]
            if any(m["id"] == configured_model for m in models):
                continue
            role_name = str(configured_role.get("role") or "chat").strip()
            models.insert(
                0,
                model_option(
                    configured_model,
                    configured_model,
                    custom_current=True,
                    source="model-role-configured",
                    source_label=f"Model role: {role_name}",
                ),
            )
        configured_provider_model = saved_model
        if not configured_provider_model and provider == "codex-cli":
            configured_provider_model = CODEX_DEFAULT_MODEL
        if not configured_provider_model and models:
            configured_provider_model = str(models[0]["id"])
        models = dedupe_models(models)
        models = enrich_openai_model_context_metadata(provider, models)
        models = enrich_model_reasoning_options(provider, models)
        if provider == "openai_compatible_local":
            models = _enrich_freetoken_catalog_models(
                cfg,
                models,
                include_runtime_status=include_runtime_models,
            )
            models = [_project_local_server(cfg, item, fixed=fixed_provider) for item in models]
            chat_models = [_project_local_server(cfg, item, fixed=fixed_provider) for item in chat_models]
            launchable_ids: set[str] = set()
            if provider_available and not fixed_provider:
                # Chat consumes the very first response, before the heavier
                # installed-model scan finishes. A pinned receipt is cheap.
                inventory = models if include_runtime_models or include_installed_local_models else [
                    item for item in models
                    if item["server"] == "basalt"
                    # The configured/current local model must be selectable
                    # in the very first (static) response too; checking its
                    # pinned receipt is as cheap as the Basalt rows. Without
                    # this a llama.cpp current model (e.g. edama) only
                    # appears after the background inventory snapshot.
                    or item["id"] == configured_provider_model
                ]
                launchable = _launchable_llama_cpp_models(cfg, inventory) if inventory else []
                launchable_ids = {str(item["id"]) for item in launchable}
                basalt_states = {
                    item["id"]: item["runtime_state"]
                    for item in launchable if is_basalt_model(item["id"])
                }
                for item in chat_models + models:
                    if item["server"] == "basalt":
                        state = basalt_states.get(item["id"], "not_installed")
                        item["installed"] = state != "not_installed"
                        item["runtime_state"] = state
                # /models may list the alias before weights finish loading.
                # Only a verified pack can pass the broker's preparation gate.
                chat_models = [
                    item for item in chat_models
                    if item["server"] != "basalt" or item["installed"]
                ]
                if not chat_models and availability["state"] == "available":
                    availability = {"state": "empty", "error": None}
                if launchable:
                    # Keep served metadata authoritative for duplicates, while
                    # retaining other installed models for an on-demand switch.
                    chat_models = dedupe_models(chat_models + launchable)
                    availability = {"state": "available", "error": None}
                    if (
                        runtime_discovery is not None
                        and runtime_discovery.state == "error"
                        and runtime_discovery.endpoint_offline
                        and any(
                            item["id"] == configured_provider_model
                            for item in launchable
                        )
                    ):
                        # The configured model is prepared and auto-started
                        # on the next turn, so its stopped endpoint is the
                        # expected idle state rather than a discovery error.
                        availability = {
                            "state": "standby",
                            "error": None,
                            "message": (
                                "停止中（選択時に自動起動）"
                                if is_basalt_model(configured_provider_model)
                                else MANAGED_RUNTIME_STANDBY_MESSAGE
                            ),
                        }
                        if error == runtime_discovery.error:
                            error = None
            models = _annotate_local_model_management(
                cfg,
                models,
                checked=bool(include_runtime_models or include_installed_local_models),
                launchable_ids=launchable_ids,
            )
        if provider not in {"openai_compatible_local", "ollama", "sglang"}:
            # Cloud/CLI providers retain the established catalog semantics,
            # including explicitly configured custom models and model role
            # routes inserted above.  Only local runtime-bound providers use
            # the strict discovery projection.
            chat_models = [dict(model) for model in models]
            availability = {"state": "catalog", "error": None}
        settings = provider_settings(
            provider,
            cfg,
            configured_provider_model,
            include_runtime_status=include_runtime_models,
        )
        if fixed_provider and deployment is not None:
            settings = dict(settings)
            settings.update(
                {
                    "base_url": deployment.effective_base_url,
                    "server_profile": deployment.server_profile,
                    "enable_tools": deployment.tool_capability,
                }
            )
        provider_source = _provider_source(models, should_refresh)
        # edition:personal begin free-team
        if provider == "hiapi":
            provider_source = "static"
        # edition:personal end free-team
        if (
            provider == "deepinfra"
            and should_refresh
            and remote_state.get("status") == "success"
        ):
            # A successful empty response is still a remote snapshot and must
            # be distinguishable from a no-fetch/static fallback for cache
            # persistence.
            provider_source = "remote"
        provider_payload = {
            "id": provider,
            "label": LLM_PROVIDER_LABELS.get(provider, provider),
            "models": models,
            # Served or locally launchable models for chat/re-generation. Keep
            # the settings catalog above unchanged for download/configuration.
            "chat_models": chat_models,
            "available_models": chat_models,
            "availability": availability,
            "configured_model": configured_provider_model or "",
            "supports_custom_model": not (
                (provider == "sglang" and bool(enterprise_model))
                or fixed_provider
                or not provider_available
            ),
            "capabilities": PROVIDER_CAPABILITIES.get(
                provider, ProviderCapabilities()
            ).to_dict(),
            "settings": settings,
            "source": provider_source,
            "refreshed": should_refresh,
            "cached_at": cached_provider_updated_at(provider, cached_catalog),
            "error": error,
        }
        if deployment is not None:
            provider_payload.update(
                {
                    "available": provider_available,
                    "unavailable": not provider_available,
                    "availability_reason": availability_reason,
                }
            )
        ollama_status = None
        if provider == "ollama" and ollama_model_manager is not None and (include_runtime_models or include_installed_local_models):
            status_getter = getattr(ollama_model_manager, "status", None)
            if callable(status_getter):
                try:
                    ollama_status = status_getter()
                except Exception:
                    ollama_status = None
        provider_payload = enrich_provider_payload(
            provider_payload,
            cfg,
            ollama_status=ollama_status,
        )
        providers.append(provider_payload)
    virtual_providers: list[dict] = []
    # edition:personal begin free-team
    routing_provider_payload = {
        "id": "routing-profile",
        "label": "AoiTalk",
        "disabled": False,
        "selection_kind": "routing_profile",
        "models": [
            model_option(
                "free-team",
                "Free Team",
                description="複数の無料API枠・プロモーションクレジット・CLI枠を安全に自動使用します",
                selection_kind="routing_profile",
                routing_profile_id="free-team",
            ),
        ],
        # Multi-model profiles are available for work, never for chat.
        "chat_models": [],
        "available_models": [],
        "availability": {"state": "available", "error": None},
        "configured_model": "free-team",
        "supports_custom_model": False,
        "capabilities": ProviderCapabilities(
            supports_stream=True,
            supports_tools=True,
            supports_response_format=True,
            supports_model_pull=False,
            supports_model_delete=False,
            supports_extra_body=False,
        ).to_dict(),
        "settings": {},
        "source": "virtual",
        "refreshed": False,
        "cached_at": None,
        "error": None,
    }
    if deployment is not None:
        routing_available, routing_reason = deployment.provider_available("routing-profile")
        routing_provider_payload.update(
            {
                "available": routing_available,
                "unavailable": not routing_available,
                "availability_reason": routing_reason,
            }
        )
    virtual_providers.append(routing_provider_payload)
    # edition:personal end free-team
    # edition:personal begin personal-ai
    grok_bot_payload, grok_bot_status = _grok_bot_chat_projection(cfg, deployment)
    if grok_bot_payload is not None:
        providers.append(grok_bot_payload)
    muse_payload, muse_status = _muse_chat_projection(cfg, deployment)
    if muse_payload is not None:
        providers.append(muse_payload)
    # edition:personal end personal-ai
    # Copy the public projections; cached provider records retain architecture.
    from ..jobs.harness_routes import executor_id_for_provider
    from ..jobs.model_ledger import route_disabled_by
    from .llm_engine_switch_service import local_selection_error

    for entry in providers + virtual_providers:
        executor = executor_id_for_provider(entry["id"])
        entry["disabled_by"] = route_disabled_by(cfg, executor, entry["id"], None)
        for key in ("models", "chat_models", "available_models"):
            if isinstance(entry.get(key), list):
                enriched = []
                for model in entry[key]:
                    option = dict(model)
                    option["purposes"] = model_purposes(entry["id"], option)
                    option["disabled_by"] = entry["disabled_by"] or route_disabled_by(
                        cfg, executor, entry["id"], option["id"])
                    if option.get("server") == "basalt" and option.get("runtime_state") == "failed":
                        option["runtime_error"] = local_selection_error(option["id"])
                    enriched.append(option)
                entry[key] = enriched
    projected_status = {
        # edition:personal begin personal-ai
        "grok-bot": grok_bot_status,
        "muse-remote": muse_status,
        # edition:personal end personal-ai
    }
    providers[:0] = virtual_providers
    result = {
        "current": {"provider": current_p, "model": current_m},
        "providers": providers,
        "chat_providers": [
            {
                "id": entry["id"],
                "label": entry["label"],
                "available": False,
                "disabled": True,
                "unavailable": True,
                "availability_reason": entry["chat_status"]["message"],
                "models": [],
                "chat_models": [],
                "available_models": [],
                "availability": {
                    "state": "unavailable",
                    "error": entry["chat_status"]["message"],
                    "message": entry["chat_status"]["message"],
                },
                "chat_status": dict(entry["chat_status"]),
            }
            for entry in (
                {**item, "chat_status": projected_status[item["id"]]}
                if item["id"] in projected_status
                else item
                for item in CHAT_PROVIDER_STATUS_CATALOG
                if item["id"] not in projected_status
                or projected_status[item["id"]] is not None
            )
        ],
        "provider_visibility": {
            "hidden_provider_ids": _global_hidden_provider_ids(cfg),
        },
    }
    if deployment is not None:
        result["deployment"] = deployment.metadata()
    return result


def _has_provider_key(cfg: Any, provider: str) -> bool:
    key_map = {
        "gemini": ("gemini_api_key", "GEMINI_API_KEY"),
        "openai": ("openai_api_key", "OPENAI_API_KEY"),
        "openrouter": ("openrouter_api_key", "OPENROUTER_API_KEY"),
        "deepseek": ("deepseek_api_key", "DEEPSEEK_API_KEY"),
        "deepinfra": ("deepinfra_api_key", "DEEPINFRA_TOKEN"),
        # edition:personal begin free-team
        "hiapi": ("hiapi_api_key", "HIAPI_API_KEY"),
        # edition:personal end free-team
        "kimi": ("kimi_api_key", "MOONSHOT_API_KEY"),
    }
    if provider == "opencode-free-cli":
        from ..llm.cli_backends.opencode_free import available
        return available(cfg)
    if provider == "mistral-vibe-cli":
        from ..llm.cli_backends.mistral_vibe import available
        return available(cfg)
    if provider == "mistral":
        from ..llm.mistral_subscription import available
        return available(cfg)
    # edition:personal begin free-team
    if provider in provider_extensions.PROVIDERS:
        return provider_extensions.available(cfg, provider)
    # edition:personal end free-team
    if provider == "opencode-go":
        from ..llm.opencode_go import available
        return available(cfg)
    config_key, env_key = key_map.get(provider, ("", ""))
    if not config_key:
        return True
    return bool(_config_get(cfg, config_key) or os.environ.get(env_key, ""))


def configured_provider_model(
    provider: str,
    cfg: Any,
    models: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Return the one model currently assigned to a provider for header switching."""

    current_p = _config_get(cfg, "llm_provider", "openai")
    current_m = _config_get(cfg, "llm_model", "" if provider == "codex-cli" else "gpt-4o")
    if provider == current_p and current_m:
        current_model = _safe_model_id(current_m)
        if not current_model:
            return ""
        if provider == "ollama" and _is_ollama_incompatible_model(current_model):
            return ""
        return current_model

    for key in PROVIDER_MODEL_CONFIG_KEYS.get(provider, ()):
        value = _config_get(cfg, key)
        if value:
            configured_model = _safe_model_id(value)
            if not configured_model:
                continue
            if provider == "ollama" and _is_ollama_incompatible_model(configured_model):
                continue
            return configured_model

    if provider == "codex-cli":
        return CODEX_DEFAULT_MODEL

    for model in models or []:
        model_id = _safe_model_id(model.get("id") or model.get("model"))
        if model_id:
            return model_id

    return "default"


def header_engine_label(provider: str, model: str) -> str:
    # edition:personal begin free-team
    if provider == "routing-profile" and model == "free-team":
        return "Free Team"
    # edition:personal end free-team
    # edition:personal begin personal-ai
    if provider == "grok-bot" and model == "grok-bot":
        return "Grok Bot"
    if provider == "muse-remote" and model == "muse-chat":
        return "Muse"
    # edition:personal end personal-ai
    provider_label = LLM_PROVIDER_LABELS.get(provider, provider)
    return f"{provider_label} ({model})" if model else provider_label


def build_engine_options(
    cfg: Any,
    *,
    ollama_model_manager: Any = None,
) -> List[Dict[str, str]]:
    """Build compact header options: one selectable item per provider."""

    catalog = build_model_catalog(
        cfg,
        ollama_model_manager=ollama_model_manager,
        include_remote=False,
        include_runtime_models=True,
    )
    hidden_provider_ids = set(_global_hidden_provider_ids(cfg))
    current_p = str(_config_get(cfg, "llm_provider", "") or "").strip().lower()
    current_m = _safe_model_id(_config_get(cfg, "llm_model", ""))
    deployment = resolve_llm_deployment(cfg)
    result = []

    for provider in catalog["providers"]:
        provider_id = provider["id"]
        if str(provider_id).strip().lower() in hidden_provider_ids:
            # Global provider visibility is a presentation preference only.
            # It affects the compact engine choices, never route/API
            # authorization or the underlying catalog/configuration data.
            continue
        if deployment is not None:
            available, availability_reason = deployment.provider_available(provider_id)
            if not available:
                # Header options are actionable choices, not diagnostics.  A
                # blocked provider remains visible in the full catalog with an
                # availability reason, but must not be selectable here.
                continue
        if (provider_id in {
            "openai",
            "gemini",
            "openrouter",
            "deepseek",
            "deepinfra",
            # edition:personal begin free-team
            "hiapi",
            # edition:personal end free-team
            "kimi",
            "opencode-go",
            "mistral",
            "mistral-vibe-cli",
            "opencode-free-cli",
        }
                or provider_id in provider_extensions.PROVIDERS) and not _has_provider_key(
            cfg,
            provider_id,
        ):
            continue

        models = provider.get("chat_models")
        if not isinstance(models, list):
            # Compatibility with older catalog payloads.  New responses
            # always include chat_models, including an explicit empty list.
            models = provider.get("models") or []
        if not models:
            # An unavailable runtime must not become a selectable engine just
            # because its settings catalog contains static/profile entries.
            continue
        model_id = configured_provider_model(provider_id, cfg, models)
        if not any(
            str(item.get("id") or item.get("model") or "").strip() == model_id
            for item in models
            if isinstance(item, dict)
        ):
            # A provider may expose a newly served model while its persisted
            # model is stale.  Do not silently switch that route to another
            # model in the compact engine list; the user must explicitly
            # reselect one of the runtime-served options.
            explicit_model = current_m if provider_id == current_p else ""
            if not explicit_model:
                for key in PROVIDER_MODEL_CONFIG_KEYS.get(provider_id, ()):
                    candidate = _safe_model_id(_config_get(cfg, key, ""))
                    if candidate:
                        explicit_model = candidate
                        break
            if explicit_model or provider_id == "codex-cli":
                continue
            first_model = models[0] if isinstance(models[0], dict) else {}
            model_id = str(first_model.get("id") or first_model.get("model") or "").strip()
        if not model_id:
            continue
        row = next((item for item in models if item.get("id") == model_id), {})
        reason = row.get("disabled_by")
        if reason and (provider_id, model_id) != (current_p, current_m):
            continue
        label = header_engine_label(provider_id, model_id)
        if provider_id == "openai_compatible_local":
            if row.get("server_label"):
                label = f"{LLM_PROVIDER_LABELS[provider_id]} / {row.get('label') or model_id} ({row['server_label']})"
        option = {"provider": provider_id, "model": model_id, "label": label}
        if reason:
            option["disabled_by"] = reason
            option["label"] += "（無効になっています）"
        if deployment is not None:
            option["available"] = True
            option["availability_reason"] = None
        result.append(option)

    # Do not prepend a persisted/current model that the runtime did not
    # advertise.  Keeping the value in config is fine; presenting it as a
    # usable engine would be a silent fallback and would reintroduce stale
    # local/profile models into the chat UI.

    return result
