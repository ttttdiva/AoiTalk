"""
CLI-based LLM Client (supports Antigravity CLI, Claude Code, Codex CLI, Grok Build CLI)

CLI（Antigravity/Claude/Codex/Grok Build）をLLMバックエンドとして使用するクライアント実装。
AgentLLMClientと互換のインターフェースを提供する。
"""

import asyncio
import contextvars
import inspect
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import replace
from enum import Enum
from pathlib import Path
from typing import Optional, List, Dict, Any, Union, Generator
from src.llm.codex_models import CODEX_DEFAULT_MODEL
from .generation_error import CLIExecutionFailed, cli_failure_code


def _cli_model_not_supported(message: str) -> str | None:
    match = re.search(r"The '([^']{1,160})' model is not supported when using Codex", message, re.IGNORECASE)
    if match:
        return match.group(1)
    if re.search(r"model is not supported|model_not_found|unknown model", message, re.IGNORECASE):
        match = re.search(r"(['\"])([^'\"]{1,160})\1", message)
        if match:
            return match.group(2)
    return None


def _frozen_cli_failure(message: str):
    """Classify only known CLI failures before any framework tool runs."""
    from ..jobs.executors.failure import classify_failure
    from ..jobs.types import FailureClass
    from ..services.agent_route_fallback_policy import RoutePreflightFailure
    if _cli_model_not_supported(message):
        failure = RoutePreflightFailure("model_unavailable")
        failure.account_unsupported_model = True
        return failure
    kind = classify_failure(message)
    code = {FailureClass.QUOTA_EXHAUSTED: "quota_exhausted",
            FailureClass.RATE_LIMITED: "rate_limited",
            FailureClass.AUTHENTICATION: "provider_unavailable",
            FailureClass.UNAVAILABLE: "provider_unavailable",
            FailureClass.TIMEOUT_PRE_EFFECT: "connect_timeout"}.get(kind)
    return RoutePreflightFailure(code) if code else None

from ..config import Config
from ..persona_slot import current as persona
from ..features import Features
from ..services.project_context import (
    ProjectContextResolver,
    format_minimal_project_context_for_chat_prompt,
    get_runtime_project_context,
    project_context_enabled_for_client,
    reset_runtime_project_context,
    sanitize_project_context_for_chat,
    set_runtime_project_context,
)
from ..services.context_builder import ContextBuilder, ContextBundle
from ..services.agent_run_service import get_current_agent_run_id
from .manager_parts.context_building import strip_project_context_bundle
from ..services.turn_context import (
    AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
    get_turn_context,
    usage_ledger_suppressed,
)
from ..services.outbound_privacy_service import (
    EgressDescriptor,
    OutboundPrivacyGateway,
    PrivacyError,
)
from .context_snapshot import (
    capture_context_manifest_before_context_clear,
    component,
    context_manifest_metadata,
    context_bundle_components,
    reconcile_snapshot,
    sanitized_snapshot_series,
    snapshot,
)
from .cli_backends.base import CLIBackendBase, CLISessionCapabilities
from .cli_backends.claude import (
    WINDOWS_TEXT_LANE_ARGS, claude_windows_text_lane, claude_windows_text_lane_for_client,
)
from .cli_sessions import (
    CLINativeSessionScope,
    CLISessionBusyError,
    CLISessionLease,
    CLISessionStore,
    fingerprint_settings,
    mask_native_session_id,
    resolve_branch_key,
)
from .prompts import build_unified_instructions
from .agent_runtime import (
    OpenAIToolCallRecord,
    build_tool_hint_context_sync,
    combined_final_response_check,
    compose_tool_hint_user_message,
    guard_tool_execution_claims,
    project_context_required_read_tool_names,
)
from .cli_native_capabilities import (
    CLI_NATIVE_EDIT_TOOL_NAMES,
    cli_native_duplicate_tool_names,
    mcp_servers_for_cli_backend,
    registry_without_names,
)
from .cli_tool_context import build_cli_tool_context
from .context_budget import clip_text
from .unified_turn_runtime import (
    CLI_TOOL_LOOP_FAILURE_MESSAGE,
    ToolNoProgressGuard,
    activate_tool_no_progress_guard,
    current_tool_no_progress_guard,
    run_cli_tool_call_loop,
)

# Memory management
from ..memory.manager import ConversationMemoryManager
from ..memory.config import MemoryConfig
from ..memory.history import HistoryManager

# Reasoning support
from ..reasoning import ReasoningManager

# Unified tool registry and adapters
from ..tools.adapters import CLIAdapter, OpenAIAPIAdapter
from ..tools.registry import ToolRegistry
from .generation_policy import (
    DEFAULT_GENERATION_POLICY,
    GenerationProfile,
    get_client_generation_policy,
    reset_current_generation_policy,
    set_current_generation_policy,
)
from .generation_cancellation import (
    GenerationCancelled,
    GenerationInterrupted,
    get_current_generation_cancellation,
    register_generation_cancellation,
    raise_if_generation_interrupted,
    release_generation_cancellation,
    reset_current_generation_cancellation,
    set_current_generation_cancellation,
    cli_backend_call_scope,
    run_owned_cli_worker,
)
from .generation_budget import current_generation_budget
from .runtime_tool_registry import (
    build_runtime_tool_registry,
    build_runtime_tool_registry_for_client,
)
from .tool_packs import ensure_load_tool_pack_tool
from .tool_exposure import (
    effective_tool_pack_session,
    filter_tools_for_client,
    filtered_registry_for_client,
    is_review_generation,
)
from .tool_policy import (
    looks_like_managed_workspace_request,
    reset_current_user_input,
    set_current_user_input,
)
from ..services.user_settings_service import get_user_custom_instructions_sync

logger = logging.getLogger(__name__)


class _NativeGuardReason(Enum):
    INITIAL_CONTROLS_UNAVAILABLE = "initial_controls_unavailable"
    STRICT_MCP_CONTROLS_UNAVAILABLE = "strict_mcp_controls_unavailable"


def _guard_native_invocation_controls(controls, ensure_strict):
    from .cli_native_capabilities import _NativeGuardStage, _native_guard_run_id, _native_guard_stage_scope
    if controls is None:
        reason = _NativeGuardReason.INITIAL_CONTROLS_UNAVAILABLE
        stage = _NativeGuardStage.INITIAL_CONTROLS
    else:
        with _native_guard_stage_scope(_NativeGuardStage.STRICT_CONTROLS):
            controls = ensure_strict(controls)
        if controls is not None:
            return controls
        reason = _NativeGuardReason.STRICT_MCP_CONTROLS_UNAVAILABLE
        stage = _NativeGuardStage.STRICT_CONTROLS
    run_id = _native_guard_run_id()
    logger.warning("CLI native capability guard rejected: %s run_id=%s stage=%s", reason.value, run_id, stage.value,
                   extra={"native_guard_run_id": run_id, "native_guard_stage": stage.value})
    return None


def _initial_native_invocation_controls(factory, *args, **kwargs):
    from .cli_native_capabilities import _NativeGuardStage, _native_guard_stage_scope
    with _native_guard_stage_scope(_NativeGuardStage.INITIAL_CONTROLS):
        return factory(*args, **kwargs)

_CLI_STAGE_STARTED_AT: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "cli_stage_started_at", default=None
)
_CLI_STAGE_WORKER_ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "cli_stage_worker_active", default=False
)

DEFAULT_CLI_TOOL_RESULT_MAX_CHARS = 8000
MAX_CLI_TOOL_RESULT_MAX_CHARS = 16000
# CLI-native tool loops need a bounded budget, but chat turns still need enough
# rounds for context lookup -> search -> read -> write -> verify (plus retries).
# Keeping the chat default at 8 stays within MAX_CLI_TOOL_ROUND_LIMIT (12) and
# well below runtime.agent_run_max_tool_calls (24).
DEFAULT_CLI_TOOL_ROUND_LIMIT = 8
DEFAULT_CLI_WORK_TOOL_ROUND_LIMIT = 12
MAX_CLI_TOOL_ROUND_LIMIT = 12
CLI_PLAIN_TEXT_LOCK_POLL_SECONDS = 0.05
CLI_TOOL_LOOP_EXHAUSTED_MESSAGE = (
    "ツール実行回数の上限に達したため、処理を完了できませんでした。"
    "未完了の操作は実行していないため、内容を確認してから再実行してください。"
)
CLI_TOOL_LOOP_SUCCESS_REASONS = frozenset(
    {
        "final",
        "redundant_tool_call_suppressed",
        "redundant_tool_call_repeated",
    }
)
CLI_REVIEW_ISOLATION_UNAVAILABLE = (
    "REVIEW用途では、選択中のCLI providerが内蔵ツールとMCPを"
    "陽性リストへ確実に限定できないため、モデル実行を停止しました。"
    "REVIEW対応のAPIまたはローカルproviderを選択してください。"
)
CLI_HELP_ISOLATION_UNAVAILABLE = (
    "AoiTalk Helpは、選択中のCLI providerが内蔵ツール・MCP・"
    "ネイティブセッションを完全に無効化できることを確認できないため利用できません。"
    "APIまたは検証済みのツール無効化対応ローカルproviderを選択してください。"
)

_PLAIN_TEXT_MODEL_OVERRIDE_UNSET = object()
_TOKEN_USAGE_OPTIONAL_CLI_PROVIDERS = frozenset(
    {"antigravity-cli", "claude-code", "codex-cli", "grok-build-cli"}
)


def _allowed_codex_mcp_server_names(extra_args: Any) -> tuple[str, ...]:
    """Read enabled MCP names from the final per-invocation Codex overrides."""

    if not isinstance(extra_args, (list, tuple)):
        return ()
    enabled_by_name: dict[str, bool] = {}
    for index, argument in enumerate(extra_args[:-1]):
        if argument != "-c":
            continue
        setting = extra_args[index + 1]
        if not isinstance(setting, str):
            continue
        key, separator, value = setting.partition("=")
        prefix = "mcp_servers."
        if not separator or not key.startswith(prefix):
            continue
        server_name, dot, field_name = key[len(prefix):].rpartition(".")
        if (
            not dot
            or field_name != "enabled"
            or not server_name
            or len(server_name) > 128
        ):
            continue
        if not all(
            character.isascii()
            and (character.isalnum() or character in "_.-")
            for character in server_name
        ):
            continue
        enabled_by_name[server_name] = value.strip().casefold() == "true"
    return tuple(sorted(name for name, enabled in enabled_by_name.items() if enabled))


def _is_codex_model_unavailable(value: Any) -> bool:
    """Return whether Codex rejected the configured model for this account."""
    lowered = str(value or "").lower()
    if "usage limit" in lowered or "rate limit" in lowered:
        return False
    if "not supported when using codex with a chatgpt account" in lowered:
        return True
    if "model" not in lowered:
        return False
    return any(
        phrase in lowered
        for phrase in (
            "not supported",
            "unsupported",
            "does not support",
            "unknown model",
            "invalid model",
        )
    )


def _truncate_cli_output_to_token_cap(value: str, max_tokens: Optional[int]) -> str:
    """Tokenizer非依存でtoken上限を超えないUTF-8 byte上限を適用する。"""

    if not max_tokens:
        return value
    encoded = str(value or "").encode("utf-8")
    limit = max(1, int(max_tokens))
    if len(encoded) <= limit:
        return str(value or "")
    return encoded[:limit].decode("utf-8", errors="ignore")


class CLILLMClient:
    """
    CLI-based LLM client (supports Antigravity/Claude/Codex/Grok Build)

    AgentLLMClientと互換性のあるインターフェースを提供し、
    外部CLIツールを通じて推論・応答生成を行う。
    """

    def __init__(self, config: Optional[Config] = None, cli_backend: Optional[CLIBackendBase] = None):
        if config is None:
            raise ValueError("Config is required for CLILLMClient")

        self.config = config
        self._lightweight_ephemeral_client = bool(
            config.get("runtime.lightweight_ephemeral_client", False)
        )
        self._target_tools_enabled = (
            not self._lightweight_ephemeral_client
            and config.get("runtime.target_enable_tools", True) is not False
        )
        self._privacy_gateway = OutboundPrivacyGateway(config)
        self.character_name = (
            "Assistant"
            if self._lightweight_ephemeral_client
            else config.default_character
        )
        self.model_name = config.get('llm_model', 'cli')

        # CLI backend (Antigravity/Claude/Codex/Grok Build)
        if cli_backend is None:
            from .cli_backends.antigravity import AntigravityCLIBackend
            self.cli_backend = AntigravityCLIBackend()
        else:
            self.cli_backend = cli_backend

        # Serialize plain-text jobs on this client so backend stream/usage
        # state cannot race with another plain-text request.
        self._plain_text_lock = threading.Lock()
        # The backend keeps per-invocation stream/usage fields, so all CLI
        # invocations on a shared runtime client must be serialized.
        self._cli_execution_lock = threading.RLock()

        logger.info(f"[CLILLMClient] Using {self.cli_backend.get_provider_name()}")

        # Character configuration
        if self._lightweight_ephemeral_client or not str(self.character_name or "").strip():
            self.character_config = {}
        else:
            try:
                self.character_config = config.get_character_config(self.character_name)
            except FileNotFoundError:
                self.character_config = {}

        # Session context
        self.session_user_id: str = "default_user"
        self.session_metadata: Dict[str, Any] = {}
        self._privacy_session_context: Dict[str, Any] = {}
        self._privacy_project_metadata: Dict[str, Any] = {}
        self.current_session_id: Optional[str] = None
        self.current_project_id: Optional[str] = None
        self.generation_policy = DEFAULT_GENERATION_POLICY
        self.current_edit_message_id: Optional[str] = None
        self.current_assistant_message_id: Optional[str] = None
        self._current_context_bundle: Optional[ContextBundle] = None
        self._last_context_snapshots: list[dict[str, Any]] = []
        self._last_cli_usage: dict[str, Any] = {}
        self._agent_run_usage: dict[str, int] = {}
        self._isolated_system_prompt_override = ""
        self._last_turn_tool_rounds_exhausted = False
        self._last_turn_tool_loop_failed = False
        self._last_generation_failure = None
        self._cli_native_session_reset_requested = False
        self._cli_native_session_info: dict[str, Any] = {
            "mode": "stateless",
            "recreated": False,
            "native_session_id_masked": None,
        }

        # History manager (HistoryManager を使用、独自リストではなく)
        self.history_manager = HistoryManager()
        self._summarize_batch_size = 10
        self._summarize_threshold = 20

        # Custom system prompt
        self.custom_system_prompt: Optional[str] = None

        # LLM mode
        self._current_llm_mode = 'fast'

        # Config helper
        def get_config_value(key, default=None):
            if hasattr(config, 'get'):
                return config.get(key, default)
            return default

        # Memory manager (ConversationMemoryManager)
        self.memory_manager = None
        # Only the explicit Project Overview lightweight contract suppresses
        # the normal CLI runtime initialization. A request-local/session
        # client is otherwise the same CLI client as before this workstream.
        self._memory_enabled = (
            False
            if self._lightweight_ephemeral_client
            else get_config_value('memory', {}).get('enabled', True)
        )

        if self._memory_enabled:
            try:
                memory_config = MemoryConfig()
                memory_config.llm_provider = get_config_value(
                    'llm_provider', memory_config.llm_provider
                )
                memory_config.llm_model = get_config_value(
                    'llm_model', memory_config.llm_model
                )
                memory_settings = get_config_value('memory', {})
                memory_config.enable_search = memory_settings.get(
                    'enable_search', memory_config.enable_search
                )
                self.memory_manager = ConversationMemoryManager(memory_config, app_config=config)
                logger.info("[CLILLMClient] ConversationMemoryManager初期化完了")
            except Exception as e:
                logger.warning(f"[CLILLMClient] Memory manager initialization failed: {e}")

        # MCP: CLIネイティブ委譲（MCPPluginは使用しない）
        # Claude Code: --mcp-config で実行時渡し
        # Antigravity CLI / Codex CLI: 各CLIの設定ファイルで事前設定が必要
        self._mcp_servers: dict = {}
        if (
            self._target_tools_enabled
            and not Features.is_enterprise()
            and config.get('mcp_enabled', False)
        ):
            # Bundled filesystem/shell MCP servers duplicate the CLI's own
            # native tools; AoiTalk-specific and user-added servers are kept.
            self._mcp_servers, skipped_mcp = mcp_servers_for_cli_backend(
                config.get('mcp', {}).get('servers', {}),
                self.cli_backend,
            )
            if skipped_mcp:
                logger.info(
                    "[CLILLMClient] MCP: skipped %s (duplicates %s native tools)",
                    ", ".join(sorted(skipped_mcp)),
                    self.cli_backend.get_provider_name(),
                )
            if self._mcp_servers:
                mcp_args = self.cli_backend.get_mcp_args(self._mcp_servers)
                if mcp_args:
                    logger.info(
                        f"[CLILLMClient] MCP: {len(self._mcp_servers)} server(s) will be "
                        f"passed via CLI args ({self.cli_backend.get_provider_name()})"
                    )
                else:
                    logger.info(
                        f"[CLILLMClient] MCP: {len(self._mcp_servers)} server(s) in config, "
                        f"but {self.cli_backend.get_provider_name()} requires native settings file"
                    )

        # Reasoning manager
        self.reasoning_manager = None
        reasoning_config = get_config_value('reasoning', {})
        if (
            not self._lightweight_ephemeral_client
            and reasoning_config.get('enabled', False)
        ):
            self.reasoning_manager = ReasoningManager(self, reasoning_config)
            logger.info(
                f"[CLILLMClient] 推論モード初期化完了 "
                f"(閾値: {reasoning_config.get('complexity_threshold', 0.6)})"
            )

        # Tool registry
        if self._target_tools_enabled:
            self._tool_registry = build_runtime_tool_registry_for_client(
                build_runtime_tool_registry,
                self.config,
                client=self,
            )
            ensure_load_tool_pack_tool(self._tool_registry, self)
        else:
            self._tool_registry = ToolRegistry()
        logger.info(
            f"[CLILLMClient] Initialized: character={self.character_name}, "
            f"backend={self.cli_backend.get_provider_name()}, "
            f"tools={len(self._tool_registry)}"
        )

    # ------------------------------------------------------------------
    # Session / Character management
    # ------------------------------------------------------------------

    def set_session_context(
        self, user_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None
    ):
        # TerminalMode can bind turn identity after installing an isolated
        # Agent prompt. Keep that prompt independent from ordinary user state.
        if user_id:
            self.session_user_id = str(user_id)
        if metadata:
            sanitized = {k: str(v) for k, v in metadata.items() if v is not None}
            self.session_metadata = {**self.session_metadata, **sanitized}
            if "privacy_mode" in metadata:
                self._privacy_session_context["privacy_mode"] = str(
                    metadata.get("privacy_mode") or ""
                )

    def _get_session_user_id(self) -> str:
        # Lightweight test doubles and legacy embeddings may construct the
        # client without running the full initializer.  Keep the privacy
        # boundary fail-closed while still giving those callers a stable
        # default actor instead of raising during gateway synchronization.
        return str(getattr(self, "session_user_id", None) or "default_user")

    def _sync_privacy_gateway(self) -> OutboundPrivacyGateway:
        """Keep the CLI egress gate aligned with the active session/turn."""

        user_id = str(self._get_session_user_id() or "default_user")
        session_id = str(getattr(self, "current_session_id", None) or "")
        gateway = getattr(self, "_privacy_gateway", None)
        turn = get_turn_context()
        if bool(getattr(turn, "suppress_automatic_context", False)):
            # Direct CLI callers may invoke this synchronizer after the outer
            # generation method has installed a fresh Help gateway.  Keep that
            # isolated alias table instead of replacing it with the client's
            # ordinary session/project policy.
            isolated_user_id = str(
                getattr(turn, "user_id", None) or user_id
            )
            isolated_session_id = str(
                getattr(turn, "session_id", None) or session_id
            )
            if (
                not bool(getattr(gateway, "_aoitalk_help_isolated", False))
                or not isinstance(gateway, OutboundPrivacyGateway)
                or gateway.user_id != isolated_user_id
                or gateway.session_id != isolated_session_id
            ):
                gateway = OutboundPrivacyGateway(
                    getattr(self, "config", None),
                    user_id=isolated_user_id,
                    session_id=isolated_session_id,
                    session_context={},
                    project_metadata={},
                )
                setattr(gateway, "_aoitalk_help_isolated", True)
                self._privacy_gateway = gateway
            else:
                gateway.update_policy_context(
                    session_context={},
                    project_metadata={},
                )
            return gateway
        if (
            gateway is None
            or gateway.user_id != user_id
            or gateway.session_id != session_id
        ):
            self._privacy_gateway = OutboundPrivacyGateway(
                getattr(self, "config", None),
                user_id=user_id,
                session_id=session_id,
                session_context=getattr(self, "_privacy_session_context", None),
                project_metadata=getattr(self, "_privacy_project_metadata", None),
            )
        else:
            gateway.update_policy_context(
                session_context=getattr(self, "_privacy_session_context", None),
                project_metadata=getattr(self, "_privacy_project_metadata", None),
            )
        return self._privacy_gateway

    def set_character(self, character_name: str):
        self.character_name = character_name
        self.character_config = self.config.get_character_config(character_name)
        # 担当の変更後に起動時の古いプロンプトを再利用しない。
        # _build_system_context は custom_system_prompt を最優先するため、
        # ここを残すとヘッダーで選択した担当が実生成へ反映されない。
        self.custom_system_prompt = None
        self._isolated_system_prompt_override = ""
        self._cli_native_session_reset_requested = True
        logger.info(f"[CLILLMClient] Character changed to: {character_name}")

    def update_character(self, yaml_filename: str):
        if self.config:
            new_config = self.config.get_character_config(yaml_filename)
            if new_config:
                self.character_name = new_config.get('name', yaml_filename)
                self.character_config = new_config
                # update_character はヘッダー切替からも呼ばれるため、
                # set_character と同じく旧担当のプロンプトを破棄する。
                self.custom_system_prompt = None
                self._isolated_system_prompt_override = ""
                self.clear_history()
                self._cli_native_session_reset_requested = True
                logger.info(f"[CLILLMClient] 担当の更新: {self.character_name} (会話履歴クリア済み)")
            else:
                logger.warning(f"[CLILLMClient] 担当の設定が見つかりません: {yaml_filename}")

    def set_system_prompt(self, prompt: str):
        self._isolated_system_prompt_override = ""
        self.custom_system_prompt = prompt
        self._cli_native_session_reset_requested = True
        logger.info(f"[CLILLMClient] Custom system prompt set: {prompt[:50]}...")

    def set_isolated_system_prompt(self, prompt: str) -> None:
        """Set a request-local prompt without replacing the ambient prompt."""

        self._isolated_system_prompt_override = str(prompt or "").strip()
        self._cli_native_session_reset_requested = True
        logger.info("[CLILLMClient] Isolated system prompt set")

    def set_llm_mode(self, mode: str):
        if mode not in ['fast', 'thinking']:
            logger.warning(f"[CLILLMClient] Invalid mode '{mode}', defaulting to 'fast'")
            mode = 'fast'
        self._current_llm_mode = mode
        logger.info(f"[CLILLMClient] LLM mode set to: {mode}")

    def get_llm_mode(self) -> str:
        return self._current_llm_mode

    # ------------------------------------------------------------------
    # History management
    # ------------------------------------------------------------------

    def clear_history(self):
        self.history_manager.clear()
        self._cli_native_session_reset_requested = True
        logger.info("[CLILLMClient] Conversation history cleared")

    def _get_cli_session_capabilities(self) -> CLISessionCapabilities:
        if not isinstance(self.cli_backend, CLIBackendBase):
            return CLISessionCapabilities()
        try:
            from ..security.agent_run_scope import get_current_run_scope

            if get_current_run_scope() is not None:
                # Provider capability probes invoke the host CLI's ``--help``
                # command.  A trusted repository run must stay entirely on
                # the WSL+bwrap lane, so scoped turns use stateless mode.
                return CLISessionCapabilities()
        except Exception:
            pass
        try:
            capabilities = self.cli_backend.get_session_capabilities()
        except Exception:
            logger.warning("[CLILLMClient] CLI session capability probe failed", exc_info=True)
            return CLISessionCapabilities()
        return capabilities if isinstance(capabilities, CLISessionCapabilities) else CLISessionCapabilities()

    def _native_chat_session_allowed(self) -> bool:
        # Provider-managed continuations can retain native shell/apply-patch/
        # MCP state outside AoiTalk's registry.  A Chat Agent may use such a
        # session only when an already-issued finite repository scope is
        # bound; otherwise stay stateless and let the invocation gate choose
        # an attested tool-free lane (or deny before the provider starts).
        try:
            agent_turn = bool(
                getattr(get_turn_context(), "agent_execution_binding", None) is not None
                or getattr(self, "_agent_native_scope_required", False)
            )
        except Exception:
            agent_turn = bool(getattr(self, "_agent_native_scope_required", False))
        if agent_turn:
            try:
                from ..security.agent_run_scope import get_current_run_scope

                current_scope = get_current_run_scope()
                proof = getattr(self, "_agent_native_scope_proof", None)
                if current_scope is None or proof is None:
                    return False
                proof.assert_lease()
                if current_scope is not proof.scope:
                    return False
            except Exception:
                return False
        # Reserved controller turns such as AoiTalk Help must always receive
        # the full stateless bootstrap.  Resuming a provider-managed native
        # lease would replace that bootstrap with a continuation context and
        # could replay prior user/project history outside AoiTalk's filters.
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return False
        capabilities = self._get_cli_session_capabilities()
        if not (
            capabilities.native_sessions
            and capabilities.supports_resume
            and capabilities.supports_follow_up
        ):
            return False
        if not capabilities.fallback_to_stateless:
            return False
        if not self.current_session_id:
            return False
        if get_client_generation_policy(self).profile != GenerationProfile.CHAT:
            return False
        if is_review_generation(self):
            return False
        settings = self.config.get("cli_native_sessions", {})
        if isinstance(settings, dict) and settings.get("enabled") is False:
            return False
        return True

    def _build_cli_session_scope(self, cwd: Path) -> CLINativeSessionScope:
        provider = self.cli_backend.get_provider_name().lower().replace(" ", "-")
        model = str(
            getattr(self, "current_response_model", None)
            or getattr(self.cli_backend, "_model", None)
            or self.model_name
            or "cli"
        )
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            user_custom_instructions = None
        else:
            try:
                user_custom_instructions = get_user_custom_instructions_sync(
                    self._get_session_user_id()
                )
            except Exception:
                user_custom_instructions = None
        policy = get_client_generation_policy(self)
        proof = getattr(self, "_agent_native_scope_proof", None)
        binding = getattr(self, "_agent_execution_binding", None)
        current_mcp_servers = self._current_mcp_servers()
        # The formal MCP context contains a rotated lease token. Keep the
        # server/policy shape in continuation fingerprints while excluding
        # per-run bearer material so same-conversation fresh runs can resume
        # only when the actual policy remains stable.
        fingerprint_mcp_servers = {
            str(name): {
                key: value
                for key, value in settings.items()
                if key != "_aoitalk_formal_agent_context"
            }
            if isinstance(settings, dict)
            else settings
            for name, settings in current_mcp_servers.items()
        }
        policy_fingerprint = fingerprint_settings(
            {
                "profile": str(policy.profile),
                "permission_policy": str(policy.permission_policy),
                "mcp_servers": fingerprint_mcp_servers,
                "native_tools": getattr(self, "_native_tools_enabled", None),
            }
        )
        fingerprint = fingerprint_settings(
            {
                "provider": provider,
                "model": model,
                "character_name": self.character_name,
                "character_config": self.character_config or {},
                "custom_system_prompt": self.custom_system_prompt or "",
                "user_custom_instructions": user_custom_instructions or "",
                "generation_profile": str(policy.profile),
                "permission_policy": str(policy.permission_policy),
                "sandbox": {
                    key: os.getenv(key, "")
                    for key in (
                        "CODEX_SANDBOX",
                        "CODEX_APPROVAL_POLICY",
                        "AGY_SANDBOX",
                        "AGY_AUTO_APPROVE",
                        "CLAUDE_ALLOWED_TOOLS",
                    )
                },
                "mcp_servers": fingerprint_mcp_servers,
                "tool_surface": OpenAIAPIAdapter.convert_all(self._cli_tool_registry().get_all()),
                "include_project_context": self.current_include_project_context,
                "agent_revision_id": (
                    getattr(proof, "agent_revision_id", None)
                    or getattr(binding, "agent_revision_id", None)
                ),
                "binding_snapshot_hash": getattr(proof, "binding_snapshot_hash", None),
                "capability_manifest_digest": getattr(
                    proof, "capability_manifest_digest", None
                ),
                "authority_digest": getattr(proof, "authority_digest", None),
                "policy_fingerprint": policy_fingerprint,
            }
        )
        project_key = str(self.current_project_id or "none")
        return CLINativeSessionScope(
            chat_session_id=str(self.current_session_id),
            branch_key="pending",
            provider=provider,
            model=model,
            project_key=project_key,
            working_directory=str(cwd.resolve()),
            fingerprint=fingerprint,
            agent_run_id=getattr(proof, "run_id", None),
            agent_revision_id=(
                getattr(proof, "agent_revision_id", None)
                or getattr(binding, "agent_revision_id", None)
            ),
            binding_snapshot_hash=getattr(proof, "binding_snapshot_hash", None),
            capability_manifest_digest=getattr(
                proof, "capability_manifest_digest", None
            ),
            authority_digest=getattr(proof, "authority_digest", None),
            policy_fingerprint=policy_fingerprint if proof is not None else None,
            provider_cache_root=getattr(proof, "provider_cache_root", None),
        )

    def _build_cli_continuation_context(
        self,
        *,
        project_context_read_block: str,
        tool_hint_context: str,
        max_tokens: Optional[int],
    ) -> str:
        """Build only per-turn context for an already resumed CLI session."""
        parts = ["# AoiTalk dynamic context for this turn"]
        if project_context_read_block:
            parts.extend(["", "Project context update:", project_context_read_block])
        # ``compose_tool_hint_user_message`` places the current hint in the
        # user prompt. Keep one copy only; static tool definitions remain in
        # the provider-managed native session.
        if max_tokens:
            parts.extend(
                [
                    "",
                    f"Keep the final response within {max(1, int(max_tokens))} tokens.",
                ]
            )
        return "\n".join(parts) if len(parts) > 1 else ""

    def _build_native_follow_up_prompt(
        self,
        original_input: str,
        initial_response: str,
        tool_results_text: str,
    ) -> str:
        """Return only new tool results for a provider-managed conversation."""
        task_instruction = "ツール結果に基づいて、ユーザーへ自然な最終回答を返してください。"
        return "\n".join(
            [
                "# AoiTalk tool result",
                "ツール結果を受け取った後は、要求が満たされたか判定してください。",
                "満たされている場合は追加のツール呼び出しをせず、直ちに最終回答してください。",
                "追加のツール呼び出しは、エラー・不完全な結果・未完了の別タスク、または変更後検証が必要な場合だけ許可されます。",
                "",
                tool_results_text,
                "",
                "# Final response",
                task_instruction,
                "\nAssistant:",
            ]
        )

    @staticmethod
    def _sanitize_cli_session_error(value: Any, session_ids: list[Any]) -> str:
        """Prevent provider continuation handles from reaching chat errors."""
        text = str(value or "")
        for session_id in session_ids:
            candidate = str(session_id or "").strip()
            if candidate:
                text = text.replace(candidate, "[CLI session]")
        return text
    def get_history(self) -> List[Dict[str, Any]]:
        return self.history_manager.get_all()

    def _get_cli_execution_lock(self) -> threading.RLock:
        lock = getattr(self, "_cli_execution_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._cli_execution_lock = lock
        return lock

    def _cli_stage_provider_model(self) -> tuple[str, str]:
        backend = getattr(self, "cli_backend", None)
        try:
            provider = str(backend.get_provider_name() or "cli")
        except Exception:
            provider = "cli"
        provider = provider.strip().lower().replace(" ", "-") or "cli"
        model = (
            getattr(backend, "_model", None)
            or getattr(self, "model_name", None)
            or "cli"
        )
        return provider, str(model or "cli").strip() or "cli"

    def _observe_cli_stage(self, stage: str, *, pid: int | None = None) -> None:
        """Record safe CLI boundary timing without request or response text."""
        started_at = _CLI_STAGE_STARTED_AT.get()
        if started_at is None:
            started_at = time.monotonic()
        provider, model = self._cli_stage_provider_model()
        if "grok" not in provider:
            return
        try:
            observed_pid = int(pid if pid is not None else os.getpid())
        except (TypeError, ValueError, OSError):
            observed_pid = int(os.getpid())
        elapsed_ms = max(0, int((time.monotonic() - started_at) * 1000))
        logger.info(
            "[CLILLMClient] stage=%s provider=%s model=%s elapsed_ms=%d pid=%d",
            str(stage),
            provider,
            model,
            elapsed_ms,
            observed_pid,
        )

    def _begin_cli_stage_observation(self, stage: str = "session_dispatch_enter"):
        token = _CLI_STAGE_STARTED_AT.set(time.monotonic())
        try:
            self._observe_cli_stage(stage)
        except BaseException:
            _CLI_STAGE_STARTED_AT.reset(token)
            raise
        return token

    def _finish_cli_stage_observation(self) -> None:
        _CLI_STAGE_STARTED_AT.set(None)

    def _observe_cli_process_stage(self, stage: str, process: Any = None) -> None:
        """Observe Grok spawn boundaries without retaining process state."""

        pid = None
        if process is not None:
            try:
                pid = int(getattr(process, "pid", 0) or 0)
            except (TypeError, ValueError):
                pid = 0
        self._observe_cli_stage(stage, pid=pid if pid and pid > 0 else None)

    def _ensure_cli_privacy_direct(self) -> None:
        """Refresh the central CLI boundary before every invocation.

        Older code rejected protected mode because it had no masking seam.
        The tracked invocation below now performs the full transaction, so a
        protected/local-only policy is evaluated there rather than bypassed
        or silently downgraded at this compatibility guard.
        """

        self._sync_privacy_gateway()

    def _execute_prompt_tracked(self, *args: Any, **kwargs: Any):
        """Serialize access to the mutable CLI backend/runtime state."""
        with self._get_cli_execution_lock():
            return self._execute_prompt_tracked_locked(*args, **kwargs)

    def _ensure_agent_strict_mcp_controls(self, controls: dict | None) -> dict | None:
        """Fence every Agent CLI invocation against ambient MCP discovery."""

        if controls is None:
            return None
        try:
            agent_invocation = bool(
                getattr(get_turn_context(), "agent_execution_binding", None) is not None
                or getattr(self, "_agent_native_scope_required", False)
            )
        except Exception:
            agent_invocation = bool(getattr(self, "_agent_native_scope_required", False))
        if not agent_invocation:
            return controls
        # Isolated chat lanes run in an ephemeral empty directory with
        # caller extra_args dropped and backend-owned tool/permission restrictions.
        if (
            controls.get("disable_native_tools") is True
            and getattr(self.cli_backend, "supports_isolated_chat_lane", None) is True
        ):
            return controls
        from .cli_native_capabilities import (
            _NativeControlBranch,
            _log_native_control_branch,
        )

        supports_strict = getattr(
            self.cli_backend,
            "formal_mcp_configuration_supported",
            None,
        )
        if not callable(supports_strict) or not bool(supports_strict()):
            _log_native_control_branch(_NativeControlBranch.STRICT_MCP_UNSUPPORTED)
            return None
        extra = [str(item) for item in (controls.get("extra_args") or [])]
        extra = self._clear_formal_mcp_provider_env(extra)
        if "--strict-mcp-config" in extra:
            return {**controls, "extra_args": extra}
        # Remove any caller/config supplied MCP JSON before adding the
        # explicit empty configuration. This applies only to Agent turns;
        # ordinary users retain their configured external MCP behavior.
        filtered: list[str] = []
        index = 0
        while index < len(extra):
            item = extra[index]
            if item == "--mcp-config":
                index += 1
                while index < len(extra) and not extra[index].startswith("--"):
                    index += 1
                continue
            filtered.append(item)
            index += 1
        filtered.extend(("--mcp-config", '{"mcpServers":{}}', "--strict-mcp-config"))
        return {
            **controls,
            "extra_args": self._clear_formal_mcp_provider_env(filtered),
        }

    @staticmethod
    def _clear_formal_mcp_provider_env(extra_args: list[str]) -> list[str]:
        """Make formal MCP children start with empty provider auth env names."""

        from src.mcp_server_entry import bundled_args

        cleared_names = (
            "CLAUDE_CODE_OAUTH_TOKEN",
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            # edition:personal begin personal-ai
            "GPT_DOTS_SLACK_USER_TOKEN",
            # edition:personal end personal-ai
            "GOOGLE_API_KEY",
            "GEMINI_API_KEY",
            "XAI_API_KEY",
            "OPENROUTER_API_KEY",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "GITHUB_TOKEN",
            "HF_TOKEN",
            "HUGGING_FACE_HUB_TOKEN",
        )
        result = list(extra_args)
        for index, item in enumerate(result[:-1]):
            if item != "--mcp-config":
                continue
            try:
                payload = json.loads(result[index + 1])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            servers = payload.get("mcpServers") if isinstance(payload, dict) else None
            if not isinstance(servers, dict):
                continue
            changed = False
            for name, server in servers.items():
                if not isinstance(server, dict):
                    continue
                args = server.get("args")
                if args != bundled_args(str(name)):
                    continue
                env = dict(server.get("env") or {})
                for env_name in cleared_names:
                    env[env_name] = ""
                server["env"] = env
                changed = True
            if changed:
                result[index + 1] = json.dumps(payload, ensure_ascii=False)
        return result

    def _collect_codex_native_tool_calls(self) -> None:
        consume = getattr(self.cli_backend, "consume_last_native_tool_calls", None)
        if not callable(consume):
            return
        try:
            calls = consume()
        except Exception:
            logger.debug("Codex MCP tool receipt collection failed", exc_info=True)
            return
        if not isinstance(calls, list) or not calls:
            return
        current = getattr(self, "_last_tool_calls", None)
        if not isinstance(current, list):
            current = []
            self._last_tool_calls = current
        current.extend(item for item in calls if isinstance(item, dict))

    def _execute_prompt_tracked_locked(self, *args: Any, **kwargs: Any):
        return self._execute_prompt_tracked_bound(*args, **kwargs)

    def _execute_prompt_tracked_bound(self, *args: Any, **kwargs: Any):
        """CLI実行と、その構造化usageの永続化を一体で行う。"""
        self._observe_cli_stage("privacy_transaction_start")
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        self._ensure_cli_privacy_direct()
        # A trusted coding run must not let a lightweight/custom backend skip
        # the CLIBackendBase WSL+bwrap seam.  Ordinary (unscoped) chat keeps
        # the historical backend compatibility path below.
        try:
            from ..security.agent_run_scope import get_current_run_scope

            active_scope = get_current_run_scope()
        except Exception:
            active_scope = None
        if active_scope is not None:
            if not isinstance(self.cli_backend, CLIBackendBase):
                raise RuntimeError(
                    "active AgentRunScope requires a scope-capable CLI backend"
                )
            if not bool(getattr(self.cli_backend, "supports_scoped_run", False)):
                raise RuntimeError(
                    "CLI backend does not support the active AgentRunScope"
                )
            if (
                type(self.cli_backend).execute_prompt is not CLIBackendBase.execute_prompt
                and not bool(
                    getattr(self.cli_backend, "scoped_execution_delegate", False)
                )
            ):
                raise RuntimeError(
                    "custom CLI override must delegate to the verified WSL2/bwrap seam"
                )
        started = time.monotonic()
        if not hasattr(self, "_last_context_snapshots"):
            self._last_context_snapshots = []
        budget_timeout_supplier = kwargs.pop("_budget_timeout_supplier", None)
        if budget_timeout_supplier is not None and not callable(budget_timeout_supplier):
            raise TypeError("CLI budget timeout supplier must be callable")
        snapshot_components = list(kwargs.pop("_snapshot_components", []) or [])
        native_mode = str(kwargs.pop("_native_session_mode", "stateless") or "stateless")
        native_recreated = bool(kwargs.pop("_native_session_recreated", False))
        native_id_for_snapshot = kwargs.pop("_native_session_id_for_snapshot", None)
        snapshot_model = kwargs.pop("_snapshot_model", None)
        prompt = kwargs.get("prompt", args[0] if args else "")
        system_context = kwargs.get("system_context", "")
        from .cli_native_capabilities import native_cli_capability_gate_error, native_cli_invocation_controls

        reset_scoped_provider_env = getattr(
            self.cli_backend,
            "reset_scoped_provider_env",
            None,
        )
        if callable(reset_scoped_provider_env):
            reset_scoped_provider_env()

        text_lane = claude_windows_text_lane_for_client(self)
        if text_lane:
            controls = {"extra_args": list(WINDOWS_TEXT_LANE_ARGS)}
        else:
            controls = _initial_native_invocation_controls(
                native_cli_invocation_controls,
                self.cli_backend, getattr(self, "config", None),
                self._native_feature_gate_args(self._disabled_native_features()),
                kwargs.get("extra_args"),
                client=self,
            )
            controls = _guard_native_invocation_controls(controls, self._ensure_agent_strict_mcp_controls)
        if controls is None:
            # No subprocess was started. A frozen Chat chain can safely try
            # its next provider, while non-frozen callers retain the existing
            # diagnostic. Never bypass the native authority boundary here.
            from .frozen_candidate_transport import current_frozen_transport
            if (current_frozen_transport() is not None and current_frozen_transport().chat):
                from ..services.agent_route_fallback_policy import RoutePreflightFailure
                raise RoutePreflightFailure("provider_unavailable")
            return False, native_cli_capability_gate_error(
                self.cli_backend,
                getattr(self, "config", None),
                client=self,
            )
        kwargs.update(controls)
        mcp_args = kwargs.get("extra_args") or []
        parts = []
        # Mirror prompt construction's OFF projection in the trace as well;
        # a retained bundle from a previous Project turn must not appear in a
        # later user/session-only request snapshot.
        rendered_bundle, bundle_parts = context_bundle_components(
            self._context_bundle_for_turn()
        )
        reduced_system_context = str(system_context)
        if rendered_bundle:
            reduced_system_context = reduced_system_context.replace(rendered_bundle, "", 1)
        for traced in snapshot_components:
            traced_text = str(traced.pop("_text", "") or "")
            if traced_text:
                reduced_system_context = reduced_system_context.replace(traced_text, "", 1)
        if reduced_system_context.strip():
            parts.append(component("system_instructions", "System instructions", reduced_system_context, source="CLI system_context"))
        # A resumed native session receives only the delta context. Do not
        # claim that the full ContextBundle was transmitted in its snapshot.
        if rendered_bundle and rendered_bundle in str(system_context):
            parts.extend(bundle_parts)
        parts.extend(snapshot_components)
        if prompt:
            parts.append(component("current_user_message", "Current user message", prompt, source="CLI prompt/stdin"))
        if mcp_args:
            parts.append(component("cli_tool_descriptions", "CLI tool descriptions", source="CLI MCP arguments", measurement="unavailable", preview=f"MCP設定を渡しました（{len(self._mcp_servers)} server）"))
        parts.append(
            component(
                "provider_managed",
                "Provider-managed context",
                source=self.cli_backend.get_provider_name(),
                measurement="unavailable",
                preview=(
                    "CLI内部の管理対象コンテキスト（AoiTalkから今回送信した履歴には含めない）"
                    if native_mode in {"new", "resumed"}
                    else "CLI内部のsystem prompt・組み込みtoolは詳細取得不能"
                ),
            )
        )
        parts.append(
            component(
                "cli_native_session",
                "CLI native session",
                source=self.cli_backend.get_provider_name(),
                measurement="unavailable",
                preview=(
                    f"mode={native_mode}; session={mask_native_session_id(native_id_for_snapshot) or 'none'}; "
                    f"recreated={str(native_recreated).lower()}"
                ),
            )
        )
        if not suppress_automatic_context:
            self._cli_native_session_info = {
                "provider": self.cli_backend.get_provider_name(),
                "mode": native_mode,
                "recreated": native_recreated,
                "native_session_id_masked": mask_native_session_id(native_id_for_snapshot),
            }
        request_snapshot = snapshot(
            provider=self.cli_backend.get_provider_name().lower().replace(" ", "-"),
            model=str(
                snapshot_model
                if snapshot_model is not None
                else getattr(self.cli_backend, "_model", None)
                or getattr(self, "model_name", "cli")
            ),
            components=parts,
            request_index=len(self._last_context_snapshots),
            request_kind="cli.execute_prompt",
        )
        if not suppress_automatic_context:
            self._last_context_snapshots.append(request_snapshot)
            self._last_context_snapshots = self._last_context_snapshots[-8:]
        consume_usage = getattr(self.cli_backend, "consume_last_usage", None)
        success = False
        output = ""
        usage: Optional[dict[str, Any]] = None
        request_started = False
        run_budget = None
        from .agent_run_budget import (
            AgentRunBudgetStop,
            budget_failure_generation_failure,
            get_agent_run_budget,
        )

        run_budget = get_agent_run_budget(self, config=self.config)
        provider_name = str(
            self.cli_backend.get_provider_name() or "cli"
        ).strip().lower().replace(" ", "-")
        token_usage_optional = (
            provider_name in _TOKEN_USAGE_OPTIONAL_CLI_PROVIDERS
        )
        try:
            gateway = self._sync_privacy_gateway()
            request_payload = {
                "prompt": str(prompt or ""),
                "system_context": str(system_context or ""),
                "extra_args": list(mcp_args) if isinstance(mcp_args, (list, tuple)) else [],
            }

            def send_cli_request(final_payload: Any):
                nonlocal request_started
                if not isinstance(final_payload, dict):
                    raise PrivacyError("CLI outbound payload is malformed")
                final_prompt = final_payload.get("prompt")
                final_system_context = final_payload.get("system_context")
                final_extra_args = final_payload.get("extra_args")
                if not isinstance(final_prompt, str) or not isinstance(final_system_context, str):
                    raise PrivacyError("CLI prompt payload is malformed")
                if not isinstance(final_extra_args, list) or not all(
                    isinstance(item, str) for item in final_extra_args
                ):
                    raise PrivacyError("CLI extra arguments are malformed")
                call_kwargs = dict(kwargs)
                call_args = list(args)
                if call_args:
                    # The tracked helper accepts both a positional prompt and
                    # a keyword prompt for legacy callers.  Replace the
                    # positional value instead of passing duplicate prompt
                    # arguments into the backend.
                    call_args[0] = final_prompt
                    call_kwargs.pop("prompt", None)
                else:
                    call_kwargs["prompt"] = final_prompt
                call_kwargs["system_context"] = final_system_context
                call_kwargs["extra_args"] = final_extra_args
                if budget_timeout_supplier is not None:
                    call_kwargs["timeout"] = budget_timeout_supplier()
                # Tell provider-specific wrappers (Claude legacy format,
                # transient retry loops, etc.) that this is already inside a
                # single privacy transaction.  They must not emit a hidden
                # second provider request after approval.
                had_marker = hasattr(self.cli_backend, "_aoitalk_egress_transaction")
                previous_marker = getattr(
                    self.cli_backend, "_aoitalk_egress_transaction", False
                )
                setattr(self.cli_backend, "_aoitalk_egress_transaction", True)
                stage_observer_had_attr = False
                stage_observer_previous = None
                stage_observer_installed = False
                try:
                    if "grok" in provider_name:
                        stage_observer_had_attr = hasattr(
                            self.cli_backend, "_aoitalk_stage_observer"
                        )
                        stage_observer_previous = getattr(
                            self.cli_backend, "_aoitalk_stage_observer", None
                        )
                        try:
                            setattr(
                                self.cli_backend,
                                "_aoitalk_stage_observer",
                                self._observe_cli_process_stage,
                            )
                            stage_observer_installed = True
                        except Exception:
                            # Stage observation is diagnostic only; never weaken
                            # the provider privacy or execution boundary because
                            # a legacy backend rejects an observer attribute.
                            stage_observer_installed = False
                    with cli_backend_call_scope():
                        if run_budget is not None and not run_budget.begin_provider_request():
                            failure = run_budget.failure
                            if failure is not None:
                                raise AgentRunBudgetStop(failure)
                        request_started = True
                        self._observe_cli_stage("privacy_gate_passed")

                        def execute_backend_prompt():
                            self._observe_cli_stage("backend_execute_entry")
                            try:
                                with claude_windows_text_lane(text_lane):
                                    return self.cli_backend.execute_prompt(
                                        *call_args,
                                        **call_kwargs,
                                    )
                            finally:
                                self._observe_cli_stage("backend_execute_exit")

                        result = execute_backend_prompt()
                        self._collect_codex_native_tool_calls()
                        return result
                finally:
                    try:
                        if stage_observer_installed:
                            if stage_observer_had_attr:
                                setattr(
                                    self.cli_backend,
                                    "_aoitalk_stage_observer",
                                    stage_observer_previous,
                                )
                            else:
                                delattr(self.cli_backend, "_aoitalk_stage_observer")
                    except Exception as exc:
                        logger.debug(
                            "CLI process stage observer restoration failed; exception_type=%s",
                            type(exc).__name__,
                        )
                    finally:
                        if had_marker:
                            setattr(self.cli_backend, "_aoitalk_egress_transaction", previous_marker)
                        else:
                            try:
                                delattr(self.cli_backend, "_aoitalk_egress_transaction")
                            except AttributeError:
                                pass

            if budget_timeout_supplier is not None:
                budget_timeout_supplier()
            try:
                success, output = gateway.execute_sync(
                    request_payload,
                    provider=provider_name,
                    descriptor=EgressDescriptor(
                        action="model.generate",
                        transport="cli.subprocess",
                        destination=provider_name,
                        provider=provider_name,
                        tool="llm.cli",
                        model=str(
                            snapshot_model
                            or getattr(self.cli_backend, "_model", None)
                            or getattr(self, "model_name", "cli")
                        ),
                    ),
                    base_url=None,
                    source_kind="cli_prompt",
                    model=str(
                        snapshot_model
                        or getattr(self.cli_backend, "_model", None)
                        or getattr(self, "model_name", "cli")
                    ),
                    sender=send_cli_request,
                )
            except AgentRunBudgetStop as exc:
                failure = budget_failure_generation_failure(exc.failure)
                self._last_generation_failure = failure
                success = False
                output = failure.user_message if failure else exc.failure.code
            if isinstance(output, str):
                output = gateway.restore(output)
        finally:
            self._observe_cli_stage("privacy_transaction_exit")
            try:
                usage = consume_usage() if callable(consume_usage) else None
            except Exception:
                logger.warning(
                    "[CLILLMClient] CLI usageの取得に失敗しました",
                    exc_info=True,
                )
                usage = None

            if request_started and run_budget is not None:
                budget_failure = run_budget.record_provider_response(
                    usage,
                    token_usage_optional=token_usage_optional,
                    usage_incomplete=bool(getattr(self.cli_backend, "_native_tracking", False) and getattr(self.cli_backend, "_native_usage_incomplete", False)),
                )
                if budget_failure is not None:
                    self._last_generation_failure = budget_failure_generation_failure(
                        budget_failure
                    )

            if (request_started and getattr(self.cli_backend, "_native_tracking", False)
                    and (usage is None or getattr(self.cli_backend, "_native_usage_incomplete", False))):
                self._agent_native_usage_unknown = True
            if not suppress_automatic_context:
                self._last_cli_usage = dict(usage or {})
            if usage and not suppress_automatic_context:
                if getattr(self.cli_backend, "_native_tracking", False):
                    numeric = ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens", "total_tokens")
                    meta = ("output_includes_reasoning", "total_tokens_source")
                    if not self._agent_run_usage:
                        self._agent_run_usage = {k: usage[k] for k in numeric + meta if k in usage}
                    else:
                        for key in numeric:
                            if key in self._agent_run_usage and key in usage:
                                self._agent_run_usage[key] += usage[key]
                            else:
                                self._agent_run_usage.pop(key, None)
                        for key in meta:
                            if self._agent_run_usage.get(key) != usage.get(key):
                                self._agent_run_usage.pop(key, None)
                else:
                    if not self._agent_run_usage:
                        self._agent_run_usage = {
                            key: int(value)
                            for key, value in usage.items()
                            if key in {
                                "input_tokens",
                                "output_tokens",
                                "cached_tokens",
                                "total_tokens",
                            }
                        }
                    else:
                        for key in (
                            "input_tokens",
                            "output_tokens",
                            "cached_tokens",
                            "total_tokens",
                        ):
                            self._agent_run_usage[key] = int(
                                self._agent_run_usage.get(key, 0)
                            ) + int(usage.get(key, 0))
                self._last_context_snapshots[-1] = reconcile_snapshot(
                    request_snapshot, usage.get("input_tokens")
                )

            if (success and usage and not usage_ledger_suppressed(suppressed=suppress_automatic_context)
                    and "input_tokens" in usage and "output_tokens" in usage):
                try:
                    from ..services.token_tracking_service import get_token_tracking_service

                    def _uuid_or_none(value: Any):
                        try:
                            return uuid.UUID(str(value)) if value else None
                        except (TypeError, ValueError, AttributeError):
                            return None

                    cli_model = str(
                        snapshot_model
                        if snapshot_model is not None
                        else getattr(self.cli_backend, "_model", None) or self.model_name
                    )
                    # Capture trusted task-local provenance before handing the
                    # coroutine to the dedicated event loop.
                    agent_run_id = get_current_agent_run_id()

                    async def _record() -> None:
                        await get_token_tracking_service().record_usage(
                            provider=self.cli_backend.get_provider_name().lower().replace(" ", "-"),
                            model=cli_model,
                            requested_model=cli_model,
                            input_tokens=usage["input_tokens"],
                            output_tokens=usage["output_tokens"],
                            cached_tokens=usage.get("cached_tokens", 0),
                            cache_read_tokens=usage.get(
                                "cache_read_tokens", usage.get("cached_tokens", 0)
                            ),
                            cache_write_tokens=usage.get("cache_write_tokens", 0),
                            reasoning_tokens=usage.get("reasoning_tokens", 0),
                            prompt_eval_tokens=usage.get("prompt_eval_tokens", 0),
                            prompt_eval_ms=usage.get("prompt_eval_ms", 0),
                            session_id=_uuid_or_none(self.current_session_id),
                            user_id=self._get_session_user_id(),
                            project_id=_uuid_or_none(self.current_project_id),
                            agent_run_id=agent_run_id,
                            agent_name=self.character_name,
                            request_type="cli",
                            latency_ms=int((time.monotonic() - started) * 1000),
                        )

                    self._run_async_in_new_loop(_record())
                except Exception:
                    logger.warning(
                        "[CLILLMClient] CLI usageの保存に失敗しました",
                        exc_info=True,
                    )
        return success, output

    def get_generation_metadata(self) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {}
        if self._last_context_snapshots:
            bounded_snapshot = sanitized_snapshot_series(
                self._last_context_snapshots
            )
            if bounded_snapshot:
                metadata["context_snapshot"] = bounded_snapshot
        if self._last_cli_usage:
            metadata["cache_usage"] = dict(self._last_cli_usage)
        if getattr(self, "_agent_native_usage_unknown", False):
            metadata["agent_run_usage"] = {"usage_state": "unknown"}
            if self._agent_run_usage:
                metadata["agent_run_known_usage"] = dict(self._agent_run_usage)
        elif self._agent_run_usage:
            metadata["agent_run_usage"] = dict(self._agent_run_usage)
        if self._cli_native_session_info:
            metadata["cli_native_session"] = dict(self._cli_native_session_info)
        manifest = context_manifest_metadata(
            self,
            allow_snapshot_only=True,
        )
        if manifest is not None:
            metadata["context_manifest"] = manifest
        return metadata

    def check_and_summarize_history(self, history_manager=None) -> None:
        hm = history_manager or self.history_manager
        if len(hm.history) > self._summarize_threshold:
            hm.pop_oldest(self._summarize_batch_size)
            logger.info(f"[CLILLMClient] History truncated to {len(hm.history)} messages")

    # ------------------------------------------------------------------
    # Response generation (sync)
    # ------------------------------------------------------------------

    def generate_response(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        image_data: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> Union[str, Generator[str, None, None]]:
        stage_token = self._begin_cli_stage_observation("generation_dispatch_enter")
        try:
            return self._generate_response_impl(
                user_input,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
                image_data=image_data,
                **kwargs,
            )
        finally:
            _CLI_STAGE_STARTED_AT.reset(stage_token)

    def _generate_response_impl(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        image_data: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> Union[str, Generator[str, None, None]]:
        logger.info(f"[CLILLMClient] Generating response for: {user_input[:50]}...")
        stream_callback = kwargs.get("stream_callback")

        try:
            response = self._generate_sync(
                user_input,
                image_data=image_data,
                stream_callback=stream_callback,
                max_tokens=max_tokens,
            )
        except GenerationCancelled:
            raise
        except GenerationInterrupted:
            # ResponseHandler owns the same-run retry contract.  Do not turn
            # a steering interrupt into a fallback response here.
            raise
        except Exception as e:
            if isinstance(e, CLIExecutionFailed):
                raise
            logger.error(f"[CLILLMClient] Error: {e}", exc_info=True)
            if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
                # Help answers must be grounded in the Guide; a character or
                # CLI fallback would fabricate content after a provider error.
                raise
            # edition:personal begin free-team
            if self.config.get("free_team.propagate_errors", False):
                raise
            # edition:personal end free-team
            personality = self.character_config.get('personality', {}) if self.character_config else {}
            response = personality.get('fallbackReply', 'エラーが発生しました')
            self._emit_stream_event_sync(
                stream_callback,
                "stream_end",
                {"content": response},
            )

        response = _truncate_cli_output_to_token_cap(response, max_tokens)

        if stream:
            def response_generator():
                yield response
            return response_generator()
        return response

    def _generate_sync(
        self,
        user_input: str,
        image_data: Optional[Dict[str, Any]] = None,
        stream_callback: Any = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Serialize a complete CLI turn, including native-session bookkeeping."""
        with self._get_cli_execution_lock():
            return self._generate_sync_locked(
                user_input,
                image_data=image_data,
                stream_callback=stream_callback,
                max_tokens=max_tokens,
            )

    def _generate_sync_locked(
        self,
        user_input: str,
        image_data: Optional[Dict[str, Any]] = None,
        stream_callback: Any = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Core synchronous generation logic"""
        self._observe_cli_stage("generation_entry")
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            capability = getattr(
                self.cli_backend,
                "supports_isolated_tool_free_invocation",
                False,
            )
            try:
                capability = capability() if callable(capability) else capability
            except Exception:
                capability = False
            if not bool(capability):
                # Fail closed before provider/session/tool setup.  In
                # particular, do not let a CLI-native MCP config or user-level
                # plugin observe the trusted Guide prompt.
                raise RuntimeError(CLI_HELP_ISOLATION_UNAVAILABLE)
        isolated_generation_state: dict[str, Any] = {}
        if suppress_automatic_context:
            # This method is also callable without TerminalMode.  Preserve
            # compatibility metadata that the normal outer snapshot would
            # otherwise roll back for a reused client.
            for name in (
                "_last_context_snapshots",
                "_last_cli_usage",
                "_last_tool_calls",
                "_agent_run_usage",
                "_agent_native_usage_unknown",
                "_last_turn_tool_rounds_exhausted",
                "_last_turn_tool_loop_failed",
                "_cli_native_session_info",
                "_current_context_bundle",
                "_privacy_project_metadata",
                "_isolated_system_prompt_override",
            ):
                if not hasattr(self, name):
                    continue
                value = getattr(self, name)
                if isinstance(value, list):
                    isolated_generation_state[name] = list(value)
                elif isinstance(value, dict):
                    isolated_generation_state[name] = dict(value)
                else:
                    isolated_generation_state[name] = value
        provider_name = str(self.cli_backend.get_provider_name() or "").strip().lower()
        # Allocated below only for a reply that owns generated media. A stale
        # identity would bind the next turn's reply to this one.
        self.current_assistant_message_id = None
        self._last_context_snapshots = []
        self._last_cli_usage = {}
        self._last_tool_calls = []
        self._agent_run_usage = {}
        self._agent_native_usage_unknown = False
        # A shared CLI client can serve consecutive sessions.  Never carry a
        # previous turn's exhaustion state into a successful new turn.
        self._last_turn_tool_rounds_exhausted = False
        self._last_turn_tool_loop_failed = False
        if is_review_generation(self):
            logger.warning(
                "[CLILLMClient] REVIEW generation blocked because native CLI "
                "tool isolation cannot be guaranteed"
            )
            if suppress_automatic_context:
                # This early compatibility rejection happens before the main
                # try/finally below.  Restore the ordinary direct-call
                # diagnostics that were snapshotted above before returning.
                for name, value in isolated_generation_state.items():
                    try:
                        setattr(self, name, value)
                    except Exception:
                        continue
            return CLI_REVIEW_ISOLATION_UNAVAILABLE
        isolated_privacy_gateway_previous = None
        isolated_privacy_gateway = None
        if suppress_automatic_context:
            # Direct CLI callers do not pass through TerminalMode's provider
            # snapshot.  Use a fresh alias table for this Guide-only request;
            # the exact ordinary gateway is restored in the method finally.
            isolated_privacy_gateway_previous = getattr(
                self, "_privacy_gateway", None
            )
            try:
                turn = get_turn_context()
                isolated_privacy_gateway = OutboundPrivacyGateway(
                    getattr(self, "config", None),
                    user_id=(
                        str(getattr(turn, "user_id", None) or "")
                        or str(getattr(self, "session_user_id", None) or "")
                    ),
                    session_id=(
                        str(getattr(turn, "session_id", None) or "")
                        or str(getattr(self, "current_session_id", None) or "")
                    ),
                    session_context={},
                    project_metadata={},
                )
                setattr(isolated_privacy_gateway, "_aoitalk_help_isolated", True)
                self._privacy_gateway = isolated_privacy_gateway
            except Exception as exc:
                # Help is a hard privacy boundary.  Never continue with the
                # ordinary CLI gateway if the isolated alias table cannot be
                # constructed; native tools/MCP must not observe this turn.
                raise RuntimeError(CLI_HELP_ISOLATION_UNAVAILABLE) from exc
        self._ensure_cli_privacy_direct()
        project_token = None
        tool_policy_token = set_current_user_input(user_input)
        generation_policy_token = set_current_generation_policy(
            get_client_generation_policy(self)
        )
        event_callback = self._make_stream_event_callback(stream_callback)
        cancellation_handle = get_current_generation_cancellation()
        image_cleanup = None
        native_store: Optional[CLISessionStore] = None
        native_lease: Optional[CLISessionLease] = None
        native_scope: Optional[CLINativeSessionScope] = None
        native_active_session_id: Optional[str] = None
        native_usable = False
        native_recreated = False
        native_usage_baseline = None
        native_generation_complete = False
        no_progress_guard_scope = activate_tool_no_progress_guard(
            current_tool_no_progress_guard() or ToolNoProgressGuard()
        )
        no_progress_guard_scope.__enter__()

        try:
            self._observe_cli_stage("context_or_retrieval_start")
            try:
                project_context = self._resolve_project_context_sync()
                project_token = set_runtime_project_context(project_context)
                self._privacy_project_metadata = (
                    dict((project_context or {}).get("metadata") or {})
                    if isinstance(project_context, dict)
                    and isinstance((project_context or {}).get("metadata"), dict)
                    else {}
                )
                self._current_context_bundle = self._build_context_bundle_sync(
                    user_input, project_context
                )
            except Exception:
                self._observe_cli_stage("context_or_retrieval_failed")
                raise
            else:
                self._observe_cli_stage("context_or_retrieval_complete")

            # Reasoning mode check
            # Reserved controller turns (notably AoiTalk Help) must not enter
            # the legacy reasoning manager.  That manager may issue nested
            # provider calls through this client and would reintroduce
            # ordinary history/tools outside the isolated Help contract.
            if self.reasoning_manager and not suppress_automatic_context:
                try:
                    if self.reasoning_manager.is_reasoning_required(
                        user_input, self._get_available_tools()
                    ):
                        logger.info("[CLILLMClient] Using reasoning mode")
                        return self._run_reasoning(user_input)
                except GenerationCancelled:
                    raise
                except Exception as e:
                    logger.warning(f"[CLILLMClient] Reasoning check failed: {e}")

            # Attach image if provided and backend supports it
            prompt = user_input
            if image_data:
                attachment = self.cli_backend.prepare_image_attachment(image_data, cwd=Path.cwd())
                if attachment:
                    suffix, image_cleanup = attachment
                    prompt = user_input + suffix
                    logger.info(f"[CLILLMClient] 画像添付あり: {image_data.get('name', 'unknown')}")
                else:
                    logger.warning(
                        f"[CLILLMClient] {self.cli_backend.get_provider_name()} は画像入力未対応"
                    )

            cli_cwd = self._agent_cli_execution_cwd(user_input)
            if cli_cwd is None:
                cli_cwd = Path.cwd()

            # Native session acquisition is deliberately centralized here. A
            # provider is resumed only when the branch/settings fingerprint
            # matches and the conversation row lease is available.
            if self._native_chat_session_allowed():
                try:
                    branch_key = self._run_async_in_new_loop(
                        resolve_branch_key(
                            str(self.current_session_id),
                            current_edit_message_id=self.current_edit_message_id,
                        )
                    )
                    native_scope = replace(
                        self._build_cli_session_scope(cli_cwd),
                        branch_key=branch_key,
                    )
                    session_settings = self.config.get("cli_native_sessions", {})
                    lease_seconds = (
                        session_settings.get("lease_seconds", 45 * 60)
                        if isinstance(session_settings, dict)
                        else 45 * 60
                    )
                    native_store = CLISessionStore(lease_seconds=int(lease_seconds))
                    native_lease = self._run_async_in_new_loop(
                        native_store.acquire(
                            native_scope,
                            force_new=bool(self._cli_native_session_reset_requested),
                        )
                    )
                    self._cli_native_session_reset_requested = False
                    native_active_session_id = native_lease.native_session_id
                    native_usage_baseline = getattr(native_lease, "usage_baseline", None)
                    native_usable = True
                    native_recreated = native_lease.recreated
                    logger.info(
                        "[CLILLMClient] CLI native session %s (%s)",
                        "resumed" if native_lease.action == "resume" else "started",
                        mask_native_session_id(native_active_session_id) or "pending",
                    )
                except CLISessionBusyError:
                    raise
                except Exception:
                    # Persistence outages must not take down the existing CLI
                    # chat path. The provider then receives the full context.
                    logger.warning(
                        "[CLILLMClient] Native CLI session state unavailable; using stateless mode",
                        exc_info=True,
                    )
                    native_store = None
                    native_lease = None
                    native_scope = None

            # Bootstrap context contains the complete AoiTalk-side contract.
            # It is sent only for a new/recreated native session or a stateless
            # provider; resumed calls use the delta context below.
            bootstrap_system_context = self._build_system_context(user_input=user_input)
            if max_tokens:
                bootstrap_system_context = (
                    f"{bootstrap_system_context}\n\n"
                    f"Keep the final response within {max(1, int(max_tokens))} tokens."
                )
            project_context_read_block = self._run_project_context_read_before_cli(
                user_input,
                event_callback=event_callback,
            )
            if project_context_read_block:
                bootstrap_system_context = f"{bootstrap_system_context}\n\n{project_context_read_block}"
            # Help/controller turns are grounded only by the server-verified
            # Guide.  Do not derive vocabulary or tool hints from the user
            # utterance (even with an empty registry), because that helper can
            # surface Docs/Inbox/Workspace names outside the Guide subtree.
            tool_hint_context = (
                ""
                if suppress_automatic_context
                else build_tool_hint_context_sync(
                    user_input=user_input,
                    registry=self._cli_tool_registry(),
                    policy=get_client_generation_policy(self),
                    log_prefix="CLILLMClient",
                )
            )
            prompt = compose_tool_hint_user_message(
                prompt,
                tool_hint_context,
            )
            continuation_system_context = self._build_cli_continuation_context(
                project_context_read_block=project_context_read_block or "",
                tool_hint_context=tool_hint_context or "",
                max_tokens=max_tokens,
            )
            system_context = (
                continuation_system_context
                if native_lease is not None and native_lease.action == "resume"
                else bootstrap_system_context
            )
            snapshot_components = []
            get_all_history = getattr(self.history_manager, "get_all", None)
            history = (
                []
                if suppress_automatic_context
                else (
                    get_all_history()
                    if callable(get_all_history)
                    else list(getattr(self.history_manager, "history", []) or [])
                )
            )
            if history and not (
                native_lease is not None and native_lease.action == "resume"
            ):
                history_text = "\n".join(str(item.get("content") or "") for item in history)
                snapshot_components.append({**component("conversation_history", "Conversation history", history_text, source="CLI history manager"), "_text": history_text})
            if project_context_read_block:
                snapshot_components.append({**component("project_context", "Project context", project_context_read_block, source="CLI project pre-read"), "_text": project_context_read_block})
            if tool_hint_context and not (
                native_lease is not None and native_lease.action == "resume"
            ):
                snapshot_components.append({**component("tool_hints", "Tool hints", tool_hint_context, source="CLI tool hint context"), "_text": tool_hint_context})
            if image_data:
                snapshot_components.append(component("attachments", "添付ファイル・画像由来の入力", source="CLI image attachment", measurement="unavailable", preview="画像入力（バイナリ・パスは保存しません）"))

            # MCP args (CLI-native delegation)
            current_mcp_servers = self._current_mcp_servers()
            mcp_args = (
                self.cli_backend.get_mcp_args(current_mcp_servers)
                if (
                    current_mcp_servers
                    and not suppress_automatic_context
                    and not is_review_generation(self)
                )
                else None
            )

            self._emit_stream_event_sync(
                stream_callback,
                "stream_start",
                {"message": "CLI generation started"},
            )
            self._emit_stream_event_sync(
                stream_callback,
                "status_update",
                {
                    "status": "cli_backend_started",
                    "message": f"{self.cli_backend.get_provider_name()} is running",
                },
            )

            # Execute via CLI: system_context → stdin, prompt → -p
            if max_tokens:
                system_context = (
                    f"{system_context}\n\n# Strict final response budget\n"
                    f"The final response must not exceed {max(1, int(max_tokens))} "
                    "UTF-8 bytes. Keep the answer concise and stop before this limit."
                )
            def _record_native_result() -> None:
                nonlocal native_active_session_id, native_usable
                if native_lease is None or native_store is None or not native_usable:
                    return
                consume_session_id = getattr(
                    self.cli_backend,
                    "consume_last_native_session_id",
                    None,
                )
                observed_id = consume_session_id() if callable(consume_session_id) else None
                if observed_id:
                    native_active_session_id = str(observed_id)
                    try:
                        self._run_async_in_new_loop(
                            native_store.record_native_session(
                                native_lease,
                                native_active_session_id,
                            )
                        )
                    except Exception:
                        logger.warning(
                            "[CLILLMClient] CLI native session ID could not be persisted",
                            exc_info=True,
                        )
                    return
                if not native_active_session_id:
                    # A provider advertised native support but did not return
                    # a stable handle. Never persist a dummy ID.
                    try:
                        self._run_async_in_new_loop(
                            native_store.record_native_session(native_lease, None)
                        )
                    except Exception:
                        logger.warning(
                            "[CLILLMClient] CLI native session unsupported result could not be persisted",
                            exc_info=True,
                        )
                    native_usable = False

            def _execute_cli_invocation(
                invocation_prompt: str,
                invocation_system_context: str,
                *,
                invocation_snapshot_components: Optional[list[dict[str, Any]]] = None,
                initial_invocation: bool = False,
            ) -> tuple[bool, str]:
                nonlocal native_lease, native_scope, native_active_session_id
                nonlocal native_usable, native_recreated, native_usage_baseline
                native_action = "stateless"
                native_mode = "stateless"
                native_kwargs: dict[str, Any] = {}
                if native_lease is not None and native_usable:
                    native_action = "resume" if native_active_session_id else "start"
                    native_mode = "resumed" if native_action == "resume" else "new"
                    native_kwargs = {
                        "native_session_action": native_action,
                        "native_session_id": native_active_session_id,
                        "ephemeral": False,
                    }
                configure = getattr(self.cli_backend, "configure_native_usage_baseline", None)
                clear = getattr(self.cli_backend, "clear_native_usage_baseline", None)
                take = getattr(self.cli_backend, "take_native_usage_baseline_result", None)
                if native_action != "stateless" and callable(configure):
                    checked_out = native_usage_baseline
                    native_usage_baseline = None
                    configure(native_action, native_active_session_id, checked_out)
                try:
                    success, output = self._execute_prompt_tracked(
                    prompt=invocation_prompt,
                    cwd=cli_cwd,
                    timeout=self._cli_execution_timeout(user_input),
                    extra_args=mcp_args,
                    system_context=invocation_system_context,
                    event_callback=event_callback,
                    _snapshot_components=invocation_snapshot_components or [],
                    _native_session_mode=native_mode,
                    _native_session_recreated=native_recreated,
                    _native_session_id_for_snapshot=native_active_session_id,
                    **native_kwargs,
                    )
                finally:
                    if callable(clear):
                        clear()
                _record_native_result()
                if native_action != "stateless" and callable(take):
                    result = take()
                    native_usage_baseline = result if success else None
                self._cli_native_session_info = {
                    "provider": self.cli_backend.get_provider_name(),
                    "mode": native_mode,
                    "recreated": native_recreated,
                    "native_session_id_masked": mask_native_session_id(
                        native_active_session_id
                    ),
                }
                resume_failed = bool(
                    native_action == "resume"
                    and getattr(
                        self.cli_backend,
                        "was_native_session_resume_failure",
                        lambda: False,
                    )()
                )
                if success or not resume_failed or native_store is None or native_scope is None:
                    return success, output

                # The provider rejected only the old continuation handle. It
                # is safe to invalidate that association and retry the same
                # request once with a complete AoiTalk bootstrap.
                try:
                    self._run_async_in_new_loop(
                        native_store.invalidate(native_lease, reason="native_session_resume_failed")
                    )
                    native_lease = self._run_async_in_new_loop(
                        native_store.acquire(native_scope, force_new=True)
                    )
                    native_active_session_id = None
                    native_usage_baseline = None
                    native_recreated = True
                    native_usable = True
                except Exception:
                    logger.warning(
                        "[CLILLMClient] Native session recreation failed; falling back to stateless execution",
                        exc_info=True,
                    )
                    native_lease = None
                    native_scope = None
                    native_usable = False

                retry_prompt = invocation_prompt
                if not initial_invocation:
                    retry_prompt = f"元のユーザー発話:\n{user_input}\n\n{invocation_prompt}"
                retry_mode = "new" if native_usable else "stateless"
                retry_kwargs: dict[str, Any] = {}
                if native_usable:
                    retry_kwargs = {
                        "native_session_action": "start",
                        "native_session_id": None,
                        "ephemeral": False,
                    }
                if native_usable and callable(configure):
                    configure("start", None, None)
                try:
                    retry_success, retry_output = self._execute_prompt_tracked(
                    prompt=retry_prompt,
                    cwd=cli_cwd,
                    timeout=self._cli_execution_timeout(user_input),
                    extra_args=mcp_args,
                    system_context=bootstrap_system_context,
                    event_callback=event_callback,
                    _snapshot_components=(
                        invocation_snapshot_components if initial_invocation else []
                    ),
                    _native_session_mode=retry_mode,
                    _native_session_recreated=True,
                    _native_session_id_for_snapshot=None,
                    **retry_kwargs,
                    )
                finally:
                    if callable(clear):
                        clear()
                _record_native_result()
                if native_usable and callable(take):
                    result = take()
                    native_usage_baseline = result if retry_success else None
                self._cli_native_session_info = {
                    "provider": self.cli_backend.get_provider_name(),
                    "mode": retry_mode,
                    "recreated": True,
                    "native_session_id_masked": mask_native_session_id(
                        native_active_session_id
                    ),
                }
                return retry_success, retry_output

            success, cli_output = _execute_cli_invocation(
                prompt,
                system_context,
                invocation_snapshot_components=snapshot_components,
                initial_invocation=True,
            )

            if cancellation_handle and cancellation_handle.cancel_requested.is_set():
                raise GenerationCancelled("CLI generation cancelled")
            if not success:
                from .frozen_candidate_transport import current_frozen_transport
                if (current_frozen_transport() is not None and current_frozen_transport().chat):
                    failure = _frozen_cli_failure(str(cli_output or ""))
                    if failure is not None:
                        raise failure
                model = _cli_model_not_supported(str(cli_output or ""))
                if model:
                    from .generation_error import provider_label_for_id
                    provider = self.cli_backend.get_provider_name()
                    label = provider_label_for_id(provider) or provider
                    text = f"選んだモデル（{label} · {model}）は、いまのアカウントでは使えません。モデルの選択で別のモデルを選んでください。"
                    self._emit_stream_event_sync(stream_callback, "stream_end", {
                        "content": text, "status": "failed", "message": text,
                        "error": "model_not_supported",
                    })
                    # edition:personal begin free-team
                    if self.config.get("free_team.propagate_errors", False):
                        raise RuntimeError(text)
                    # edition:personal end free-team
                    return text
                safe_cli_output = self._sanitize_cli_session_error(
                    cli_output,
                    [
                        native_active_session_id,
                        getattr(self.cli_backend, "_active_native_session_id", None),
                    ],
                )
                logger.error(f"[CLILLMClient] CLI execution failed: {safe_cli_output}")
                if current_frozen_transport() is not None and current_frozen_transport().chat:
                    self._emit_stream_event_sync(stream_callback, "stream_end", {
                        "status": "failed", "message": "CLI execution failed", "error": safe_cli_output,
                    })
                    raise CLIExecutionFailed(
                        safe_cli_output or "CLI execution failed",
                        provider=self.cli_backend.get_provider_name(),
                        model=str(getattr(self.cli_backend, "_model", None) or getattr(self, "model_name", "") or ""),
                        code=cli_failure_code(safe_cli_output),
                    )
                self._emit_stream_event_sync(
                    stream_callback,
                    "stream_end",
                    {
                        "content": f"CLI error: {safe_cli_output}",
                        "status": "failed",
                        "message": "CLI execution failed",
                        "error": safe_cli_output,
                    },
                )
                # edition:personal begin free-team
                if self.config.get("free_team.propagate_errors", False):
                    raise RuntimeError(safe_cli_output or "CLI execution failed")
                # edition:personal end free-team
                return f"エラーが発生しました: {safe_cli_output}"

            # Reserved controller turns (notably AoiTalk Help) are a single
            # provider call.  Never feed a provider-emitted tool marker into
            # the CLI tool-loop parser: an unknown marker could otherwise
            # trigger follow-up provider calls despite the empty registry.
            if suppress_automatic_context:
                response = str(cli_output or "")
                self._last_turn_tool_rounds_exhausted = False
                self._last_turn_tool_loop_failed = False
                self._emit_stream_event_sync(
                    stream_callback,
                    "stream_end",
                    {"content": response},
                )
                logger.info(f"[CLILLMClient] Response generated: {len(response)} chars")
                return response

            turn_result = run_cli_tool_call_loop(
                original_input=user_input,
                initial_output=cli_output,
                registry=self._cli_tool_registry(),
                parse_tool_calls=self.cli_backend.parse_tool_calls,
                execute_follow_up=lambda follow_up: _execute_cli_invocation(
                    follow_up,
                    (
                        continuation_system_context
                        if native_usable
                        else system_context
                    ),
                    invocation_snapshot_components=[],
                    initial_invocation=False,
                ),
                build_follow_up_prompt=(
                    self._build_native_follow_up_prompt
                    if native_usable
                    else self._build_follow_up_prompt
                ),
                log_prefix="CLILLMClient",
                max_rounds=self._cli_tool_round_limit(user_input),
                max_tool_result_chars=self._cli_tool_result_max_chars(),
                config=self.config,
                client=self,
                user_input=user_input,
                event_callback=event_callback,
                final_response_check=combined_final_response_check(
                    user_input=user_input,
                    require_project_context_read=(
                        self._requires_cli_project_context_read(user_input)
                        and not bool(project_context_read_block)
                    ),
                ),
                should_cancel=(
                    cancellation_handle.cancel_requested.is_set
                    if cancellation_handle
                    else None
                ),
            )
            if turn_result.stopped_reason == "cancelled":
                raise GenerationCancelled("CLI generation cancelled")
            tool_loop_stop_reason = turn_result.stopped_reason
            if turn_result.generation_failure is not None:
                self._last_generation_failure = turn_result.generation_failure
            tool_rounds_exhausted = tool_loop_stop_reason == "max_rounds"
            tool_loop_failed = (
                tool_loop_stop_reason not in CLI_TOOL_LOOP_SUCCESS_REASONS
            )
            self._last_turn_tool_rounds_exhausted = tool_rounds_exhausted
            self._last_turn_tool_loop_failed = tool_loop_failed
            audit_results = (
                turn_result.audit_tool_results
                or turn_result.tool_results
            )
            tool_call_records: list[OpenAIToolCallRecord] = [
                OpenAIToolCallRecord(
                    tool=tool_result.call.tool,
                    arguments=dict(tool_result.call.arguments),
                    result=tool_result.model_output,
                    # The model-facing result text is not the status
                    # authority.  Carry the router's explicit outcome so a
                    # blocked call with an empty legacy error cannot become a
                    # successful AgentRun record downstream.
                    success=bool(tool_result.success),
                    blocked_reason=(
                        str(getattr(tool_result, "blocked_reason", "") or "").strip()
                        or None
                    ),
                )
                for tool_result in audit_results
            ]
            self._last_tool_calls.extend(tool_call_records)
            if tool_loop_failed:
                # A failed loop can carry a provider marker from the last
                # attempted round.  Never persist/display that marker: it may
                # describe a tool call which was not executed.
                logger.warning(
                    "[CLILLMClient] CLI tool loop stopped (%s) after %s rounds",
                    tool_loop_stop_reason,
                    turn_result.rounds,
                )
                response = (
                    CLI_TOOL_LOOP_EXHAUSTED_MESSAGE
                    if tool_rounds_exhausted
                    else CLI_TOOL_LOOP_FAILURE_MESSAGE
                )
            else:
                response = guard_tool_execution_claims(
                    turn_result.final_output,
                    tool_call_records,
                )
                if not suppress_automatic_context:
                    response = persona().finalize_response(
                        self, response, stream_callback, user_input
                    )
            if event_callback:
                event_callback(
                    "agentic_review",
                    {
                        "round": 0,
                        "status": "failed" if tool_loop_failed else "done",
                        "reason": (
                            (
                                "CLI tool loop stopped before a final answer; "
                                "the pending tool marker was not executed."
                                f" reason={tool_loop_stop_reason}"
                            )
                            if tool_loop_failed
                            else (
                                "CLI completion was decided from the primary tool loop; "
                                "a second tool-capable CLI verifier was not started."
                            )
                        ),
                        "review_response": "",
                    },
                )
            self._emit_stream_event_sync(
                stream_callback,
                "stream_end",
                {
                    "content": response,
                    **(
                        {
                            "status": "failed",
                            "message": response,
                            "error": (
                                "CLI tool loop exceeded max rounds"
                                if tool_rounds_exhausted
                                else f"CLI tool loop stopped: {tool_loop_stop_reason}"
                            ),
                        }
                        if tool_loop_failed
                        else {}
                    ),
                },
            )

            # Update history
            if not suppress_automatic_context:
                self.history_manager.add_message("user", user_input)
                self.history_manager.add_message("assistant", response)
                self.check_and_summarize_history()

            # Save to memory (async operations run in a new loop)
            self._save_to_memory(user_input, response)

            logger.info(f"[CLILLMClient] Response generated: {len(response)} chars")
            native_generation_complete = True
            return response
        finally:
            self._observe_cli_stage("generation_return")
            if not _CLI_STAGE_WORKER_ACTIVE.get():
                self._finish_cli_stage_observation()
            no_progress_guard_scope.__exit__(None, None, None)
            if native_store is not None and native_lease is not None:
                try:
                    release = native_store.release
                    can_save = False
                    if native_generation_complete and native_usage_baseline is not None and hasattr(native_lease, "usage_baseline"):
                        try:
                            inspect.signature(release).bind(native_lease, usage_baseline=native_usage_baseline)
                            can_save = True
                        except (TypeError, ValueError):
                            # Unknown or legacy signature: release without a receipt.
                            pass
                    if can_save:
                        self._run_async_in_new_loop(release(native_lease, usage_baseline=native_usage_baseline))
                    else:
                        self._run_async_in_new_loop(release(native_lease))
                except Exception:
                    logger.warning(
                        "[CLILLMClient] CLI native session lease release failed",
                        exc_info=True,
                    )
            reset_current_generation_policy(generation_policy_token)
            reset_current_user_input(tool_policy_token)
            if project_token is not None:
                reset_runtime_project_context(project_token)
            capture_context_manifest_before_context_clear(self)
            self._current_context_bundle = None
            if image_cleanup is not None:
                image_cleanup()
            if isolated_privacy_gateway is not None:
                self._privacy_gateway = isolated_privacy_gateway_previous
            for name, value in isolated_generation_state.items():
                try:
                    setattr(self, name, value)
                except Exception:
                    continue

    def _run_streamed_with_callback(self, *args, **kwargs):
        """Capability marker: CLI clients emit progress through stream_callback."""
        raise NotImplementedError(
            "CLILLMClient uses generate_response(..., stream_callback=...)"
        )

    def _run_agentic_review_once(
        self,
        prompt: str,
        *,
        system_context: str,
        event_callback: Any,
        user_input: str,
    ) -> str:
        # Help/controller turns must not start a second (review) provider call.
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return ""
        success, cli_output = self._execute_prompt_tracked(
            prompt=prompt,
            cwd=self._agent_cli_execution_cwd(user_input),
            timeout=self._cli_execution_timeout(user_input),
            system_context=system_context,
            event_callback=event_callback,
        )
        if not success:
            logger.error(f"[CLILLMClient] agentic review CLI execution failed: {cli_output}")
            return f"エラーが発生しました: {cli_output}"

        turn_result = run_cli_tool_call_loop(
            original_input=user_input,
            initial_output=cli_output,
            registry=self._cli_tool_registry(),
            parse_tool_calls=self.cli_backend.parse_tool_calls,
            execute_follow_up=lambda follow_up: self._execute_prompt_tracked(
                follow_up,
                cwd=self._agent_cli_execution_cwd(user_input),
                timeout=self._cli_execution_timeout(user_input),
                system_context=system_context,
                event_callback=event_callback,
            ),
            build_follow_up_prompt=self._build_follow_up_prompt,
            log_prefix="CLILLMClient",
            max_rounds=self._cli_tool_round_limit(user_input),
            max_tool_result_chars=self._cli_tool_result_max_chars(),
            config=self.config,
            client=self,
            user_input=user_input,
            event_callback=event_callback,
            final_response_check=combined_final_response_check(
                user_input=user_input,
                require_project_context_read=False,
            ),
            should_cancel=(
                get_current_generation_cancellation().cancel_requested.is_set
                if get_current_generation_cancellation()
                else None
            ),
        )
        if turn_result.stopped_reason == "cancelled":
            raise GenerationCancelled("CLI generation cancelled")
        tool_loop_stop_reason = turn_result.stopped_reason
        if turn_result.generation_failure is not None:
            self._last_generation_failure = turn_result.generation_failure
        tool_rounds_exhausted = tool_loop_stop_reason == "max_rounds"
        tool_loop_failed = (
            tool_loop_stop_reason not in CLI_TOOL_LOOP_SUCCESS_REASONS
        )
        self._last_turn_tool_rounds_exhausted = tool_rounds_exhausted
        self._last_turn_tool_loop_failed = tool_loop_failed
        audit_results = (
            turn_result.audit_tool_results
            or turn_result.tool_results
        )
        tool_call_records: list[OpenAIToolCallRecord] = [
            OpenAIToolCallRecord(
                tool=tool_result.call.tool,
                arguments=dict(tool_result.call.arguments),
                result=tool_result.model_output,
                success=bool(tool_result.success),
                blocked_reason=(
                    str(getattr(tool_result, "blocked_reason", "") or "").strip()
                    or None
                ),
            )
            for tool_result in audit_results
        ]
        if tool_loop_failed:
            response = (
                CLI_TOOL_LOOP_EXHAUSTED_MESSAGE
                if tool_rounds_exhausted
                else CLI_TOOL_LOOP_FAILURE_MESSAGE
            )
            if event_callback:
                event_callback(
                    "agentic_review",
                    {
                        "round": 0,
                        "status": "failed",
                        "reason": (
                            "CLI tool loop stopped before a review answer; "
                            "the pending tool marker was not executed."
                            f" reason={tool_loop_stop_reason}"
                        ),
                        "review_response": "",
                    },
                )
            return response
        return guard_tool_execution_claims(turn_result.final_output, tool_call_records)

    def _cli_tool_result_max_chars(self) -> int:
        configured = None
        if hasattr(self.config, "get"):
            configured = self.config.get("cli.tool_result_max_chars", None)
            if configured is None:
                configured = self.config.get("llm_cli.tool_result_max_chars", None)
        try:
            value = int(configured) if configured is not None else DEFAULT_CLI_TOOL_RESULT_MAX_CHARS
        except (TypeError, ValueError):
            value = DEFAULT_CLI_TOOL_RESULT_MAX_CHARS
        return max(1000, min(value, MAX_CLI_TOOL_RESULT_MAX_CHARS))

    def _agent_cli_execution_cwd(self, user_input: str | None) -> Path:
        """Use the active run scope for CLI execution."""
        return self._cli_execution_cwd(user_input)

    def _agent_cli_plain_text_cwd(self) -> Path:
        """Use the active run scope for tool-free CLI execution."""
        return self._cli_plain_text_cwd()

    @staticmethod
    def _cli_execution_cwd(user_input: str | None) -> Path:
        """Keep trusted workspace-operation turns outside the source repo."""

        # An active AgentRunScope is the authoritative repository boundary.
        # Do not replace it with the historical neutral/temp cwd: the CLI
        # backend must receive the selected root so its WSL+bwrap lane can
        # mount exactly that checkout.
        try:
            from ..security.agent_run_scope import get_current_run_scope

            scoped = get_current_run_scope()
        except Exception:
            scoped = None
        if scoped is not None:
            return Path(scoped.canonical_root)

        if not looks_like_managed_workspace_request(user_input or ""):
            return Path.cwd()
        neutral = Path(tempfile.gettempdir()) / "aoitalk-cli-managed-runtime"
        neutral.mkdir(parents=True, exist_ok=True)
        return neutral

    @staticmethod
    def _cli_plain_text_cwd() -> Path:
        """Use a neutral directory for tool-free provider generations."""

        try:
            from ..security.agent_run_scope import get_current_run_scope

            scoped = get_current_run_scope()
        except Exception:
            scoped = None
        if scoped is not None:
            return Path(scoped.canonical_root)

        neutral = Path(tempfile.gettempdir()) / "aoitalk-cli-plain-runtime"
        neutral.mkdir(parents=True, exist_ok=True)
        return neutral

    def _configured_cli_plain_text_timeout(self) -> int | None:
        """Return the optional provider timeout configured for plain text."""

        configured = None
        config = getattr(self, "config", None)
        if hasattr(config, "get"):
            configured = config.get("llm_cli.plain_text_timeout_seconds", None)
        try:
            value = int(configured) if configured is not None else None
        except (TypeError, ValueError, OverflowError):
            # Preserve the historical fallback as an explicit ceiling when a
            # deployment supplies a malformed value.
            return 120
        if value is None:
            return None
        return max(15, min(value, 600))

    def _cli_plain_text_timeout(self) -> int:
        """Bound provider calls so a hung CLI cannot hold ingest forever."""

        configured = self._configured_cli_plain_text_timeout()
        return configured if configured is not None else 120

    def _cli_execution_timeout(self, user_input: str | None) -> int | None:
        if not looks_like_managed_workspace_request(user_input or ""):
            return None
        try:
            value = int(self.config.get("llm_cli.managed_workspace_timeout_seconds", 120))
        except (TypeError, ValueError):
            value = 120
        return max(15, min(value, 600))

    def _cli_tool_round_limit(self, user_input: str | None) -> int:
        """Resolve a bounded CLI tool budget for the active generation profile.

        ``agentic_completion.*_max_rounds`` is the API/native runtime budget
        and may be 120.  Applying that value directly to a CLI backend would
        start an unbounded sequence of provider processes, so CLI keeps a
        separate, smaller profile budget.  The legacy managed-workspace
        setting remains the fallback only when a trusted workspace capability
        or verified attachment metadata is active.
        """

        policy = get_client_generation_policy(self)
        profile = getattr(policy, "profile", GenerationProfile.CHAT)
        profile_name = getattr(profile, "value", str(profile)).strip().lower()
        if profile_name == GenerationProfile.REVIEW.value:
            default = 2
        elif profile_name in {
            GenerationProfile.ASSISTED_WORK.value,
            GenerationProfile.AUTONOMOUS_WORK.value,
        }:
            default = DEFAULT_CLI_WORK_TOOL_ROUND_LIMIT
        else:
            default = DEFAULT_CLI_TOOL_ROUND_LIMIT

        configured = None
        config = getattr(self, "config", None)
        if hasattr(config, "get"):
            configured = config.get(
                f"llm_cli.{profile_name}_max_tool_rounds",
                None,
            )
            # Reuse the existing generation-profile setting when no CLI-only
            # override is present, but still apply the strict CLI cap below.
            # This keeps a customized profile budget effective without ever
            # importing the native 120-round ceiling verbatim.
            if configured is None and profile_name in {
                GenerationProfile.ASSISTED_WORK.value,
                GenerationProfile.AUTONOMOUS_WORK.value,
                GenerationProfile.REVIEW.value,
            }:
                configured = config.get(
                    f"agentic_completion.{profile_name}_max_rounds",
                    None,
                )
            # Keep the old chat/workspace knob compatible for existing users;
            # it is consulted only for trusted workspace-operation turns.
            if (
                configured is None
                and profile_name == GenerationProfile.CHAT.value
                and looks_like_managed_workspace_request(user_input or "")
            ):
                configured = config.get(
                    "llm_cli.managed_workspace_max_tool_rounds",
                    None,
                )
            if configured is None:
                configured = config.get("llm_cli.max_tool_rounds", None)
        try:
            value = int(configured) if configured is not None else default
        except (TypeError, ValueError):
            value = default
        value = max(1, min(value, MAX_CLI_TOOL_ROUND_LIMIT))
        return max(1, value)

    def _should_include_cli_project_context(self, user_input: str | None) -> bool:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return False
        return project_context_enabled_for_client(self, default=False)

    def _requires_cli_project_context_read(self, user_input: str | None) -> bool:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return False
        return (
            project_context_enabled_for_client(self, default=False)
            and bool(self.current_project_id or self.current_session_id)
        )

    def _run_project_context_read_before_cli(
        self,
        user_input: str | None,
        *,
        event_callback: Any,
    ) -> str:
        if not self._requires_cli_project_context_read(user_input):
            return ""

        for tool_name in project_context_required_read_tool_names(self._tool_registry):
            args: dict[str, Any] = {}
            if tool_name == "list_project_information" and self.current_project_id:
                args["project_id"] = str(self.current_project_id)

            self._emit_cli_tool_event(
                event_callback,
                "tool_start",
                tool_name=tool_name,
                args=args,
                message=f"Running {tool_name}",
            )
            try:
                result = self._tool_registry.execute(tool_name, **args)
            except Exception as exc:
                self._emit_cli_tool_event(
                    event_callback,
                    "tool_end",
                    tool_name=tool_name,
                    args=args,
                    message=f"Failed {tool_name}",
                    output="",
                    error=str(exc),
                )
                logger.warning(
                    "[CLILLMClient] project context pre-read failed: %s: %s",
                    tool_name,
                    exc,
                )
                continue

            output = str(result)
            self._emit_cli_tool_event(
                event_callback,
                "tool_end",
                tool_name=tool_name,
                args=args,
                message=f"Completed {tool_name}",
                output=output,
                error="",
            )
            clipped = clip_text(output, self._cli_tool_result_max_chars())
            return (
                "## Project Context DB Read Result\n"
                f"- `{tool_name}` was executed before the model response because "
                "Project context is enabled.\n"
                "- Treat this tool result as grounding evidence. Decide normally "
                "whether additional reads or project DB mutation tools are needed.\n\n"
                f"```text\n{clipped}\n```"
            )

        return ""

    def _emit_cli_tool_event(
        self,
        event_callback: Any,
        event_type: str,
        *,
        tool_name: str,
        args: dict[str, Any],
        message: str,
        output: str | None = None,
        error: str = "",
    ) -> None:
        if not event_callback:
            return
        payload: dict[str, Any] = {
            "tool": tool_name,
            "tool_args": dict(args),
            "message": message,
        }
        if event_type == "tool_end":
            payload["tool_result"] = {
                "tool": tool_name,
                "arguments": dict(args),
                "output": output or "",
                "error": error,
            }
        try:
            event_callback(event_type, payload)
        except GenerationInterrupted:
            raise
        except Exception:
            logger.debug(
                "[CLILLMClient] project context pre-read event callback failed",
                exc_info=True,
            )

    def _run_reasoning(self, user_input: str) -> str:
        """Run reasoning mode synchronously"""
        cancellation_handle = get_current_generation_cancellation()
        if cancellation_handle and cancellation_handle.cancel_requested.is_set():
            raise GenerationCancelled("CLI generation cancelled")
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        context_bundle = (
            None if suppress_automatic_context else self._context_bundle_for_turn()
        )
        context = {
            'available_tools': [] if suppress_automatic_context else self._get_available_tools(),
            'conversation_history': (
                [] if suppress_automatic_context else self.history_manager.get_all()
            ),
            'character_name': self.character_name,
            'project_context': sanitize_project_context_for_chat(
                get_runtime_project_context()
            )
            if not suppress_automatic_context
            and self._should_include_cli_project_context(user_input)
            else None,
            'runtime_context': (
                context_bundle.render_for_prompt()
                if context_bundle
                else ""
            ),
        }
        return self._run_async_in_new_loop(
            self.reasoning_manager.execute_reasoning_mode(
                user_input=user_input,
                context=context,
            )
        )

    def _context_bundle_for_turn(self) -> ContextBundle | None:
        """Hide stale selected-Project layers when Project Context is OFF."""

        bundle = getattr(self, "_current_context_bundle", None)
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return None
        if bundle is None or project_context_enabled_for_client(self):
            return bundle
        return strip_project_context_bundle(bundle)

    def _run_async_in_new_loop(self, coro):
        """Run a coroutine in a new event loop (thread-safe)"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def cancellation_aware_result():
            task = asyncio.create_task(coro)
            while not task.done():
                await asyncio.wait({task}, timeout=0.1)
                cancellation_handle = get_current_generation_cancellation()
                if (
                    cancellation_handle
                    and cancellation_handle.cancel_requested.is_set()
                    and not task.done()
                ):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise GenerationCancelled("CLI generation cancelled")
                if (
                    cancellation_handle
                    and cancellation_handle.interrupt_requested.is_set()
                    and not task.done()
                ):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise_if_generation_interrupted()
            return await task

        try:
            return loop.run_until_complete(cancellation_aware_result())
        finally:
            # ``coro`` may create owned background work (conversation-memory
            # indexing/summarization is one example).  A short-lived loop must
            # not be closed with pending tasks still attached: cancellation
            # is requested and every task is awaited while the loop is alive,
            # so task finalizers and exception retrieval complete deterministically.
            if not loop.is_closed():
                pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:
                    logger.debug(
                        "[CLILLMClient] Ephemeral loop async-generator shutdown failed",
                        exc_info=True,
                    )
                loop.close()
            asyncio.set_event_loop(None)

    def _get_current_scene_state(self) -> Optional[dict]:
        """現在のセッションのシーン状態（衣装・状態タグ等）を取得する。"""
        session_id = getattr(self, "current_session_id", None)
        if not session_id:
            return None
        try:
            return self._run_async_in_new_loop(persona().load_scene_state(session_id))
        except Exception:
            return None

    def _make_stream_event_callback(self, stream_callback: Any):
        if stream_callback is None:
            return None

        def _callback(event_type: str, data: dict[str, Any]) -> None:
            if event_type == "assistant_text":
                assistant_text = str(
                    data.get("text")
                    or data.get("content")
                    or data.get("message")
                    or ""
                )
                if "[tool_call:" in assistant_text.casefold():
                    # Codex/other CLI stream handlers may expose an
                    # intermediate agent message before the provider's tool
                    # item is executed.  That marker is an instruction, not
                    # user-facing text, so never forward it as assistant_text.
                    logger.warning(
                        "[CLILLMClient] Suppressed pending CLI tool marker from assistant_text"
                    )
                    return
            cancellation_handle = get_current_generation_cancellation()
            if cancellation_handle and cancellation_handle.cancel_requested.is_set():
                return
            raise_if_generation_interrupted()
            self._emit_stream_event_sync(stream_callback, event_type, data)

        return _callback

    def _emit_stream_event_sync(
        self,
        stream_callback: Any,
        event_type: str,
        data: dict[str, Any],
    ) -> None:
        if stream_callback is None:
            return
        try:
            result = stream_callback(event_type, data)
            if inspect.isawaitable(result):
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(result)
                else:
                    running_loop.create_task(result)
        except GenerationInterrupted:
            raise
        except Exception:
            logger.debug(
                "[CLILLMClient] Stream callback failed for %s",
                event_type,
                exc_info=True,
            )

    def _save_to_memory(self, user_input: str, response: str):
        """Save conversation to memory manager (runs async in background)"""
        # Trusted turn boundaries such as Help and Project Steward deliberately
        # suppress automatic context. Never copy their hidden prompt or answer
        # into the global/no-session memory store, even if a legacy caller did
        # not set ``external_persistence_enabled`` on the client first.
        if get_turn_context().suppress_automatic_context:
            return
        if getattr(self, "external_persistence_enabled", False):
            return
        if not self.memory_manager:
            return

        try:
            user_id = self.session_user_id
            character_name = self.character_name
            assistant_metadata: Dict[str, Any] = {}
            manifest = context_manifest_metadata(self)
            if manifest is not None:
                assistant_metadata["context_manifest"] = manifest

            async def _save():
                if not self.memory_manager.is_initialized():
                    await self.memory_manager.initialize()
                if self.current_session_id:
                    await self.memory_manager.add_message_to_session(
                        session_id=self.current_session_id,
                        role="user",
                        content=user_input,
                        metadata=self.session_metadata.copy(),
                        branch_from_message_id=self.current_edit_message_id,
                    )
                    await self.memory_manager.add_message_to_session(
                        session_id=self.current_session_id,
                        role="assistant",
                        content=response,
                        metadata=assistant_metadata or None,
                        message_id=getattr(self, "current_assistant_message_id", None),
                    )
                else:
                    await self.memory_manager.add_message(
                        user_id=user_id,
                        character_name=character_name,
                        role="user",
                        content=user_input,
                        metadata=self.session_metadata.copy(),
                        llm_client=self,
                    )
                    await self.memory_manager.add_message(
                        user_id=user_id,
                        character_name=character_name,
                        role="assistant",
                        content=response,
                        metadata=assistant_metadata or None,
                        llm_client=self,
                    )

            self._run_async_in_new_loop(_save())
        except Exception as e:
            logger.warning(f"[CLILLMClient] Failed to save memory: {e}")

    # ------------------------------------------------------------------
    # Response generation (async)
    # ------------------------------------------------------------------

    async def generate_response_async(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs,
    ) -> str:
        stage_token = self._begin_cli_stage_observation()
        try:
            from ..services.session_llm_generation import run_session_aware_generation


            return await run_session_aware_generation(
                self,
                # Lightweight/internal clients (and cancellation tests) may be
                # constructed without the full config object.  The session-aware
                # dispatcher already treats a missing config as no overrides;
                # avoid turning that valid direct-generation path into an
                # AttributeError before the provider is invoked.
                getattr(self, "config", None),
                user_input,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        finally:
            self._observe_cli_stage("session_dispatch_exit")
            _CLI_STAGE_STARTED_AT.reset(stage_token)

    async def _generate_response_async_impl(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs,
    ) -> str:
        # edition:personal begin free-team
        from ..services import aoidots_chat

        own_session = aoidots_chat.cli_route(self, image=kwargs.get("image_data"))
        if own_session is not None:
            return await aoidots_chat.run_cli_turn(self, own_session, user_input, stream_callback=kwargs.get("stream_callback"),
                                                   steering_callback=kwargs.get("steering_callback"))
        # edition:personal end free-team
        self._observe_cli_stage("worker_submit")
        # worker thread から、返信後の画像生成をこのループへ投入できるようにする。
        self._reply_event_loop = asyncio.get_running_loop()
        worker_token = _CLI_STAGE_WORKER_ACTIVE.set(True)
        try:
            def run_worker() -> str:
                self._observe_cli_stage("worker_entry")
                return self.generate_response(
                    user_input, temperature=temperature, max_tokens=max_tokens,
                    stream=False, **kwargs
                )

            return await run_owned_cli_worker(run_worker)
        finally:
            self._observe_cli_stage("worker_return")
            _CLI_STAGE_WORKER_ACTIVE.reset(worker_token)

    async def generate_plain_text_async(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
    ) -> str:
        return await self._generate_isolated_cli_async(prompt, system_prompt=system_prompt)

    async def _generate_isolated_cli_async(
        self, prompt: str, *, system_prompt: Optional[str] = None,
    ) -> str:
        """Run one tracked CLI request without chat history or tool parsing."""
        system = system_prompt or "Follow the requested format in plain text."
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            # Low-level plain/title helpers can be called directly during a
            # trusted Help turn.  Do not let a caller-supplied instruction (or
            # a stale provider prompt) become a second authority beside the
            # canonical Guide system prompt.
            system = AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        # Check before creating a worker so a protected/local-only call cannot
        # even enter the CLI execution queue.  The tracked seam repeats this
        # guard for direct/internal callers.
        budget = current_generation_budget.get()

        def checkpoint_budget() -> float | None:
            if budget is not None:
                return budget.checkpoint()
            cancellation_handle = get_current_generation_cancellation()
            if (
                cancellation_handle is not None
                and cancellation_handle.cancel_requested.is_set()
            ):
                raise GenerationCancelled("CLI generation cancelled")
            return None

        checkpoint_budget()
        self._ensure_cli_privacy_direct()
        checkpoint_budget()
        prompt_text = str(prompt or "")
        provider_name = str(self.cli_backend.get_provider_name() or "").lower()
        is_codex = "codex" in provider_name
        isolated_antigravity = (
            "antigravity" in provider_name
            and getattr(self.cli_backend, "supports_isolated_chat_lane", False) is True
        )
        config = getattr(self, "config", None)
        desk_plain = config is not None and config.get("runtime.aoidots_desk_text_only", False) is True
        desk_disable_tools = False
        if desk_plain and not claude_windows_text_lane_for_client(self):
            if getattr(self.cli_backend, "supports_isolated_chat_lane", False) is not True:
                raise RuntimeError("Desk text-only invocation unavailable")
            # Some backends always launch without tools. Others opt into their
            # isolated lane through the per-invocation disable_native_tools flag.
            desk_disable_tools = not self.cli_backend.supports_isolated_tool_free_invocation()
        finite_budget = budget is not None and budget.timeout_seconds is not None

        def remaining_timeout(
            deadline: float,
            provider_timeout: int,
            *,
            for_lock: bool = False,
        ) -> float:
            budget_remaining = checkpoint_budget()
            remaining_deadline = deadline - time.monotonic()
            if not finite_budget:
                if for_lock:
                    return max(0.0, remaining_deadline)
                # Keep the legacy provider timeout unchanged when no finite
                # request budget is active.  The deadline above still bounds
                # lock acquisition, as it did before budget propagation.
                return float(provider_timeout)

            if budget_remaining is None:
                effective = remaining_deadline
            else:
                effective = min(remaining_deadline, budget_remaining)
            if effective <= 0:
                # ``checkpoint_budget`` above raises the request's canonical
                # timeout error when the caller budget itself expired.  This
                # branch covers a configured provider ceiling expiring while
                # the request budget still has time left.
                raise RuntimeError(
                    "CLI plain-text generation timed out waiting for another request"
                    if for_lock
                    else "CLI plain-text generation timed out before provider invocation"
                )
            return effective

        def acquire_plain_lock(
            lock: Any,
            deadline: float,
            provider_timeout: int,
        ) -> bool:
            """Wait cooperatively so cancelled budget workers can drain."""

            poll_mode = (
                budget is not None
                or get_current_generation_cancellation() is not None
            )
            while True:
                wait_timeout = remaining_timeout(
                    deadline,
                    provider_timeout,
                    for_lock=True,
                )
                if wait_timeout <= 0:
                    return False
                if poll_mode:
                    wait_timeout = min(
                        wait_timeout,
                        CLI_PLAIN_TEXT_LOCK_POLL_SECONDS,
                    )
                if lock.acquire(timeout=wait_timeout):
                    return True
                if not poll_mode:
                    return False

        def invoke(
            model_override: object = _PLAIN_TEXT_MODEL_OVERRIDE_UNSET,
            *,
            timeout_supplier: Any,
        ):
            user_input_token = set_current_user_input(prompt_text)
            generation_policy_token = set_current_generation_policy(
                get_client_generation_policy(self)
            )
            try:
                cwd = self._agent_cli_plain_text_cwd()
                kwargs: dict[str, Any] = {
                    "prompt": prompt_text,
                    "cwd": cwd,
                    "timeout": timeout_supplier(),
                    "_budget_timeout_supplier": timeout_supplier,
                    # Plain generation must not inherit configured MCP servers.
                    "extra_args": [],
                    "system_context": system,
                    "event_callback": None,
                    "_snapshot_components": [],
                    "_native_session_mode": "stateless",
                }
                if model_override is not _PLAIN_TEXT_MODEL_OVERRIDE_UNSET:
                    # Only CodexCLIBackend implements this optional keyword.
                    kwargs["model_override"] = model_override
                    kwargs["_snapshot_model"] = model_override
                if is_codex or isolated_antigravity or desk_disable_tools:
                    kwargs["disable_native_tools"] = True
                return self._execute_prompt_tracked(**kwargs)
            finally:
                reset_current_generation_policy(generation_policy_token)
                reset_current_user_input(user_input_token)

        def _run_locked(deadline: float, provider_timeout: int) -> str:
            self._last_context_snapshots = []
            self._last_cli_usage = {}
            self._agent_run_usage = {}
            self._agent_native_usage_unknown = False
            timeout_supplier = lambda: remaining_timeout(deadline, provider_timeout)
            success, output = invoke(
                timeout_supplier=timeout_supplier
            )
            checkpoint_budget()
            config = getattr(self, "config", None)
            # An explicit Team/Agent target must retain its exact model. An
            # account-default retry would make the pinned route audit false.
            explicit_target = bool(config is not None and config.get("runtime.target_model", ""))
            if (not success and is_codex and not explicit_target
                    and getattr(self.cli_backend, "_model", None) != CODEX_DEFAULT_MODEL
                    and _is_codex_model_unavailable(output)):
                logger.warning(
                    "[CLILLMClient] Codex model is unavailable for the current "
                    "account; retrying plain generation with %s", CODEX_DEFAULT_MODEL
                )
                success, output = invoke(
                    CODEX_DEFAULT_MODEL,
                    timeout_supplier=timeout_supplier,
                )
                checkpoint_budget()
            if not success:
                raise RuntimeError(str(output or "CLI plain-text generation failed"))
            result = str(output or "").strip()
            if not result:
                raise RuntimeError("CLI plain-text generation returned no output")
            return result

        def run() -> str:
            if budget is not None:
                budget.worker_pending.set()
            try:
                provider_timeout = self._cli_plain_text_timeout()
                budget_remaining = checkpoint_budget()
                configured_timeout = self._configured_cli_plain_text_timeout()
                if finite_budget and budget_remaining is not None:
                    if configured_timeout is None:
                        initial_timeout = float(budget_remaining)
                    else:
                        initial_timeout = min(
                            float(configured_timeout),
                            float(budget_remaining),
                        )
                else:
                    initial_timeout = float(provider_timeout)
                deadline = time.monotonic() + initial_timeout

                if not acquire_plain_lock(
                    self._plain_text_lock,
                    deadline,
                    provider_timeout,
                ):
                    checkpoint_budget()
                    raise RuntimeError(
                        "CLI plain-text generation timed out waiting for another request"
                    )
                execution_lock = self._get_cli_execution_lock()
                try:
                    if not acquire_plain_lock(
                        execution_lock,
                        deadline,
                        provider_timeout,
                    ):
                        checkpoint_budget()
                        raise RuntimeError(
                            "CLI plain-text generation timed out waiting for another request"
                        )
                    try:
                        return _run_locked(deadline, provider_timeout)
                    finally:
                        execution_lock.release()
                finally:
                    self._plain_text_lock.release()
            finally:
                if budget is not None:
                    budget.worker_pending.clear()

        cancellation_handle = get_current_generation_cancellation()
        owned_cancellation_handle = None
        owned_cancellation_token = None
        if cancellation_handle is None and budget is not None:
            owned_cancellation_handle = register_generation_cancellation(
                f"cli-plain-{uuid.uuid4()}"
            )
            if owned_cancellation_handle is not None:
                owned_cancellation_token = set_current_generation_cancellation(
                    owned_cancellation_handle
                )
                cancellation_handle = owned_cancellation_handle
        try:
            return await run_owned_cli_worker(run, on_cancel=budget.cancelled.set if budget is not None else None)
        finally:
            if owned_cancellation_token is not None:
                reset_current_generation_cancellation(owned_cancellation_token)
            if owned_cancellation_handle is not None:
                release_generation_cancellation(owned_cancellation_handle)

    def generate(self, prompt: str) -> str:
        """Generate a synchronous response for reasoning workflows."""
        return self.generate_response(prompt, stream=False)

    async def generate_async(self, prompt: str) -> str:
        """Generate an async response for reasoning workflows."""
        return await self.generate_response_async(prompt)

    # ------------------------------------------------------------------
    # MCP (CLIネイティブ委譲)
    # ------------------------------------------------------------------

    def is_mcp_available(self) -> bool:
        """MCP availability check

        CLI backends delegate MCP to the CLI tool itself.
        Returns True if MCP servers are configured and the backend supports
        runtime MCP args (currently only Claude Code).
        """
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return False
        servers = self._current_mcp_servers()
        return bool(servers) and (
            bool(self.cli_backend.get_mcp_args(servers))
        )

    def _current_mcp_servers(self) -> dict:
        """Revalidate forwarded MCP servers before each CLI invocation."""
        from .cli_native_capabilities import current_cli_mcp_servers

        # MCP is a provider-owned surface and can include host/native-session
        # servers outside AoiTalk's configured list.  Chat Agent turns may
        # only use MCP through an explicit provider-side finite gate; the
        # native invocation policy supplies that gate where supported.
        try:
            agent_turn = bool(
                getattr(get_turn_context(), "agent_execution_binding", None) is not None
                or getattr(self, "_agent_native_scope_required", False)
            )
        except Exception:
            agent_turn = bool(getattr(self, "_agent_native_scope_required", False))
        return current_cli_mcp_servers(
            getattr(self, "config", None), self.cli_backend, getattr(self, "_mcp_servers", {}),
            client=self,
        )

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    async def cleanup(self):
        if self.memory_manager:
            try:
                await self.memory_manager.cleanup()
                logger.info("[CLILLMClient] Memory manager cleaned up")
            except Exception as e:
                logger.warning(f"[CLILLMClient] Memory cleanup error: {e}")

    # ------------------------------------------------------------------
    # Prompt building
    # ------------------------------------------------------------------

    def _agent_prompt_active(self) -> bool:
        """Return whether this request is an exact Agent turn.

        The client marker is copied onto isolated Agent clients at the
        adapter boundary.  It remains authoritative when a provider worker
        loses its task-local TurnContext; a missing marker keeps legacy
        Character behaviour unchanged.
        """

        marker = bool(getattr(self, "_agent_native_scope_required", False))
        try:
            return marker or (
                getattr(get_turn_context(), "agent_execution_binding", None)
                is not None
            )
        except Exception:
            return marker

    def _build_system_context(self, user_input: str | None = None) -> str:
        """Build system context for stdin (instructions + history + tools)

        システムプロンプト・会話履歴・ツール情報をまとめて返す。
        各CLI backendが対応する入力形式へ変換して渡す。
        """
        parts = []
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        agent_turn = self._agent_prompt_active()

        # System instructions (セクションヘッダなし — Geminiが誤解しないように)
        isolated_system_prompt = str(
            getattr(self, "_isolated_system_prompt_override", "") or ""
        ).strip()
        if isolated_system_prompt:
            parts.append(isolated_system_prompt)
        elif suppress_automatic_context:
            parts.append(AOITALK_HELP_ISOLATED_SYSTEM_PROMPT)
        elif self.custom_system_prompt and not suppress_automatic_context:
            parts.append(self.custom_system_prompt)
        else:
            instructions = build_unified_instructions(
                character_name=self.character_name,
                config=self.config,
                include_mcp_info=False,
                include_static_tool_reference=False,
                available_tool_names=self._cli_tool_registry().get_names(),
                scene_state=self._get_current_scene_state(),
                # Help is grounded only by the server-verified Guide. Do not
                # read or inject mutable per-user custom instructions here.
                custom_instructions=(
                    None
                    if suppress_automatic_context
                    else get_user_custom_instructions_sync(self.session_user_id)
                ),
            )
            parts.append(instructions)

        if not suppress_automatic_context:
            parts.append(
                "External native CLI commands that use shared CPU or adb devices must run "
                "through `python scripts/shared_resources.py run cpu:local -- <command>` "
                "or `python scripts/shared_resources.py run device:<serial> -- adb -s <serial> ...` "
                "with the appropriate resource and "
                "the complete command; the wrapper owns acquisition until the process exits. "
                "Do not rely on a separate manual release to guarantee completion."
            )

        context_bundle = self._context_bundle_for_turn()
        context_builder_block = (
            context_bundle.render_for_prompt()
            if not suppress_automatic_context and context_bundle
            else ""
        )
        if context_builder_block:
            parts.append(f"\n{context_builder_block}")

        include_project_context = (
            False
            if suppress_automatic_context
            else self._should_include_cli_project_context(user_input)
        )
        project_context = (
            None
            if suppress_automatic_context or not include_project_context
            else get_runtime_project_context()
        )
        if project_context and not context_builder_block:
            parts.append(
                f"\n{format_minimal_project_context_for_chat_prompt(project_context)}"
            )

        # Conversation history
        context_text = (
            ""
            if suppress_automatic_context
            else self.history_manager.get_context_as_text()
        )
        if context_text:
            parts.append(f"\n会話履歴:\n{context_text}")

        # Tool information.  A reserved controller turn gets no tool-context
        # selection at all; an empty registry is not enough because selection
        # can still inspect the utterance and loaded-pack state.
        tool_prompt = (
            ""
            if suppress_automatic_context
            else build_cli_tool_context(
                user_input=user_input,
                registry=self._cli_tool_registry(),
                force_project_tools=include_project_context,
                loaded_pack_ids=effective_tool_pack_session(self).loaded,
            )
        )
        if tool_prompt:
            parts.append(f"\n{tool_prompt}")

        # Final response instruction for the current user utterance.
        parts.append(
            "\n---\n"
            + (
                "以下のユーザー発話に、このAgentRevisionの職務と運用指示に従って直接答えてください。"
                if agent_turn
                else f"以下のユーザー発話に、{persona().noun}として直接答えてください。"
            )
        )

        if not suppress_automatic_context:
            parts.append(self._build_tool_execution_contract_prompt())
        return "\n".join(parts)

    def _cli_tool_registry(self):
        """Exposure/execution registry without CLI-native duplicates.

        Generic repository primitives are hidden only while the CLI provably
        owns the same capability on the same root (trusted repository scope);
        AoiTalk high-level bridges are never removed here.
        """
        return registry_without_names(
            filtered_registry_for_client(self, self._tool_registry),
            self._current_native_duplicate_tool_names(),
        )

    def _disabled_native_features(self) -> frozenset[str]:
        from .cli_native_capabilities import disabled_cli_native_features

        return disabled_cli_native_features(getattr(self, "config", None))

    def _native_feature_gate_args(self, disabled_features):
        from .cli_native_capabilities import native_cli_feature_gate_args

        return native_cli_feature_gate_args(
            self.cli_backend, getattr(self, "config", None), disabled_features,
            getattr(self, "_mcp_servers", {}),
            client=self,
        )

    def _current_native_duplicate_tool_names(self):
        if claude_windows_text_lane_for_client(self):
            return frozenset()
        disabled = self._disabled_native_features()
        if "filesystem" in disabled or self._native_feature_gate_args(disabled) is None:
            # A tool-free fallback cannot own native primitives. Keep enabled
            # AoiTalk bridges available instead of advertising lost native tools.
            return frozenset()
        return cli_native_duplicate_tool_names(self.cli_backend)

    def _build_tool_execution_contract_prompt(self) -> str:
        from .tool_policy import _runtime_capability_for_tool

        if _runtime_capability_for_tool("calculate", config=getattr(self, "config", None)) is not None:
            return ""
        native = self._current_native_duplicate_tool_names()
        native_note: list[str] = []
        if native:
            native_scope = (
                "ファイル検索・読み取り・編集"
                if native & CLI_NATIVE_EDIT_TOOL_NAMES
                else "ファイル検索・読み取り"
            )
            native_note.append(
                f"- リポジトリ内の{native_scope}は、あなた自身（CLI）の標準ツールで行ってください。"
                "AoiTalkツールは一覧にある操作に使います。"
            )
        return "\n".join(
            [
                "\nツール実行形式:",
                *native_note,
                "- ツールが必要な場合は通常回答ではなく `[TOOL_CALL: tool_name(key=value)]` 形式で出力してください。",
                "- 引数が不要な場合は `[TOOL_CALL: tool_name()]` 形式で出力してください。",
                "- 外部状態を確認・変更した事実は、ツール結果だけを根拠にしてください。",
                "- 追加確認が必要な場合は、最終回答に進まず次のツール呼び出しを出力してください。",
            ]
        )

    def _build_prompt_with_tools(self, user_input: str) -> str:
        """Build combined prompt (fallback for non-stdin backends)"""
        system_context = self._build_system_context(user_input=user_input)
        return f"{system_context}\n\nUser: {user_input}\nAssistant:"

    def _build_follow_up_prompt(
        self, original_input: str, initial_response: str, tool_results_text: str
    ) -> str:
        parts = [
            "# ツール実行結果",
        ]
        task_instruction = "上記のツール結果に基づいて、ユーザーに自然に回答してください。"
        final_reminder = (
            "AgentRevisionの職務・運用指示と現在の権限範囲を維持してください。"
            if self._agent_prompt_active()
            else f"{persona().noun}としての応答を維持してください: {self.character_name}"
        )
        parts.extend([
            "ツール結果を受け取った後は、まず元のユーザー要求がすでに満たされたかを判定してください。",
            "満たされている場合は、追加の `[TOOL_CALL: ...]` を出さず、直ちに最終回答してください。",
            "追加の `[TOOL_CALL: tool_name(key=value)]` が許されるのは、直前の結果がエラー、空、不完全、不整合、古い、元の要求に未完了の別サブタスクが残っている、直前の結果で新しい確認対象が発生した、または変更系作業で変更後の検証が未完了の場合だけです。",
            "「念のため」「もう一度確認」だけを理由に、成功したツール結果を再確認しないでください。",
            "同じツールの再実行は、変更後検証、変更されたファイルの確認、エラー解消、未完了サブタスクの処理など、具体的な新しい理由がある場合だけ許可されます。",
            "",
            "元のユーザー発話:",
            original_input,
            "",
            "直前の出力:",
            initial_response,
            "",
            "ツール結果:",
            tool_results_text,
            "",
            "# 最終回答",
            task_instruction,
            final_reminder,
            "\nAssistant:",
        ])
        return "\n".join(parts)

    def _build_context_bundle_sync(
        self, user_input: str, project_context: Optional[dict[str, Any]]
    ) -> Optional[ContextBundle]:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return None
        include_project_context = self._should_include_cli_project_context(user_input)
        try:
            try:
                context_builder = ContextBuilder(manifest_config=self.config)
            except TypeError:
                context_builder = ContextBuilder()
            return self._run_async_in_new_loop(
                context_builder.build_context(
                    user_id=self._get_session_user_id(),
                    message=user_input,
                    project_id=self.current_project_id if include_project_context else None,
                    task_id=get_turn_context().task_id,
                    session_id=self.current_session_id,
                    project_context=project_context if include_project_context else None,
                    include_project_context=include_project_context,
                    include_project_information=False,
                    include_task_context=False,
                    project_context_mode="minimal",
                )
            )
        except Exception as e:
            logger.warning(
                f"[CLILLMClient] ContextBuilder failed; fallback to basic context: {e}"
            )
            return None

    def _resolve_project_context_sync(self) -> Optional[dict[str, Any]]:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return None
        if not self.current_project_id and not self.current_session_id:
            return None

        resolver = ProjectContextResolver()
        try:
            return self._run_async_in_new_loop(
                resolver.resolve_context(
                    project_id=self.current_project_id,
                    session_id=self.current_session_id,
                    user_id=self._get_session_user_id(),
                )
            )
        except Exception as e:
            logger.warning(f"[CLILLMClient] Failed to resolve project context: {e}")
            return None

    def _get_available_tools(self) -> List[str]:
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            return []
        return filter_tools_for_client(self, self._tool_registry.get_names())

