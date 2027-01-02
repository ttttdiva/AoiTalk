"""Free Teamのターン固定・安全フォールバック対応LLM proxy。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
from contextlib import nullcontext
from decimal import Decimal, ROUND_CEILING
import inspect
import json
import time
from typing import Any, Awaitable, Callable, Dict, Generator, Optional

from ..memory.history import HistoryManager
from ..services.free_team_service import (
    FreeTeamCooldownWait,
    FreeTeamCreditAdmissionWait,
    FreeTeamQuotaExhausted,
    FreeTeamUnavailableError,
    RequestBudgetInsufficient,
    acquire_route_lease,
    finalize_route_lease,
    free_team_profile,
    main_route_intent,
    CLI_PROVIDERS,
)
from ..services.turn_context import (
    AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
    plain_generation_requires_help_prompt,
    get_turn_context,
    override_turn_context,
    reset_turn_context,
)
from .context_snapshot import validate_context_manifest_metadata
from .provider_capabilities import ProviderCapabilities
from .generation_cancellation import cli_lease_termination_scope
from .target_messages import (
    _call_target_messages,
    _call_target_method,
    _cleanup_client,
    _resolve_target_messages,
    _resolve_target_method,
    _split_role_messages,
    disable_target_tools,
)


StreamCallback = Callable[[str, Dict[str, Any]], Awaitable[None]]
SteeringCallback = Callable[[], Awaitable[list[str]]]

# Plain clip planning is intentionally restricted to Codex CLI when a route
# lease selects a CLI candidate.  The other CLI providers do not expose a
# verified tool-disable mode, so untrusted page text must not reach them.
_UNVERIFIED_PLAIN_CLI_PROVIDERS = {
    "antigravity-cli",
    "claude-cli",
    "grok-cli",
}

def _error_class(exc: BaseException) -> str:
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    text = str(exc).lower()
    if status in {401, 403} or "unauthorized" in text or "authentication" in text:
        return "auth"
    if status == 402 or "payment required" in text or "credit" in text and "limit" in text:
        return "402"
    if status == 429 or "429" in text or "rate limit" in text or "quota" in text:
        return "429"
    if status and 500 <= int(status) < 600:
        return "5xx"
    if "timeout" in text or isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    if "connect" in text or "network" in text:
        return "connection"
    return "error"


def _usage_from_client(client: Any) -> dict[str, Any]:
    getter = getattr(client, "get_generation_metadata", None)
    if not callable(getter):
        return {}
    metadata = getter() or {}
    usage = metadata.get("cache_usage")
    if not isinstance(usage, dict):
        return {}
    return {
        key: value
        for key, value in usage.items()
        if key
        in {
            "input_tokens",
            "output_tokens",
            "reasoning_tokens",
            "total_tokens",
            "requests",
            "usd",
            "cached_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "cache_provider",
            "metrics_source",
        }
        and value is not None
    }


def _settle_guarded_gemini_usage(lease: Any, guard: Any, usage: dict[str, Any]) -> bool:
    """Supply a conservative catalog charge only for a fully measured promo send."""
    if lease.billing_mode != "promo_credit":
        return False
    usage.pop("usd", None)
    if (
        guard.requests != 1 or usage.get("requests") != 1
        or usage.get("metrics_source") != "gemini.usage_metadata"
    ):
        return False
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    total_tokens = usage.get("total_tokens")
    reasoning_tokens = usage.get("reasoning_tokens", 0)
    if any(type(value) is not int or value < 0 for value in (
        input_tokens, output_tokens, total_tokens, reasoning_tokens,
    )) or not input_tokens or total_tokens < input_tokens + output_tokens:
        return False
    options = lease.provider_options
    try:
        input_rate = Decimal(str(options["input_usd_per_million"]))
        output_rate = Decimal(str(options["output_usd_per_million"]))
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return False
    if any(not rate.is_finite() or rate <= 0 for rate in (input_rate, output_rate)):
        return False
    # Older SDKs omit thought counts. Any otherwise unattributed provider
    # total is charged at the output rate, and implicit cache gets no discount.
    billed_output = max(output_tokens + reasoning_tokens, total_tokens - input_tokens)
    usage["usd"] = (
        (input_tokens * input_rate + billed_output * output_rate) / Decimal("1000000")
    ).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    return input_tokens > guard.input_limit or billed_output > guard.billed_output_limit


def _target_generation_metadata(target: Any) -> dict[str, Any]:
    getter = getattr(target, "get_generation_metadata", None)
    try:
        raw = getter() if callable(getter) else {}
    except Exception:
        raw = {}
    metadata = dict(raw) if isinstance(raw, dict) else {}
    manifest = validate_context_manifest_metadata(
        metadata.get("context_manifest")
    )
    if manifest is not None:
        metadata["context_manifest"] = manifest
        return metadata
    metadata.pop("context_manifest", None)

    memory_getter = getattr(target, "_get_memory_metadata", None)
    if not callable(memory_getter):
        return metadata
    try:
        memory_metadata = memory_getter() or {}
    except Exception:
        return metadata
    if not isinstance(memory_metadata, dict):
        return metadata
    manifest = validate_context_manifest_metadata(
        memory_metadata.get("context_manifest")
    )
    if manifest is not None:
        metadata["context_manifest"] = manifest
    return metadata


def _target_supports_stream_callback(target: Any, method_name: str) -> bool:
    method = getattr(target, method_name, None)
    if not callable(method):
        method = getattr(target, "generate_response_async", None)
    if not callable(method):
        return False
    parameters = inspect.signature(method).parameters
    return "stream_callback" in parameters or any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def project_free_team_target_config(config: Any, lease: Any) -> tuple[Any, dict[str, Any]]:
    """Project one Free Team lease onto a request-scoped provider config."""

    from .manager import TargetConfig

    provider = str(getattr(lease, "provider", "") or "").strip().lower()
    options = {
        **dict(getattr(lease, "provider_options", {}) or {}),
        **({"max_output_tokens": int(getattr(lease, "max_output_tokens", 1) or 1)}
           if not getattr(lease, "provider_default_output", False) else {}),
    }
    target_config = TargetConfig(config, {"route_billing.paid_route": None, "openai.billing_mode": "complimentary", "openrouter.billing_mode": "free"})
    if provider == "openrouter":
        options["_free_team_openrouter_request"] = True

    if provider == "gemini":
        from .gemini_engine import GEMINI_FREE_TEAM_WIRE_CONFIG, GeminiFreeTeamWireGuard

        api_key = str(getattr(lease, "api_key", "") or "").strip()
        if not api_key:
            raise FreeTeamUnavailableError("free_team_gemini_credential_missing")
        guard = GeminiFreeTeamWireGuard(lease)
        target_config = TargetConfig(target_config, {
            "gemini_api_key": api_key,
            "gemini.base_url": "https://generativelanguage.googleapis.com",
            "memory.enabled": False,
            GEMINI_FREE_TEAM_WIRE_CONFIG: guard,
        })
        if not guard.allow_functions:
            options["enable_tools"] = False
    return target_config, options


def _set_isolated_prompt_on_target(target: Any, prompt: str) -> None:
    """Apply the dedicated prompt channel without falling back to ambient state."""

    setter = getattr(target, "set_isolated_system_prompt", None)
    if callable(setter):
        result = setter(prompt)
        if inspect.isawaitable(result):
            # ``_sync_to_target`` is deliberately synchronous.  Close a
            # coroutine returned by a malformed/async target setter before
            # failing closed so Python does not emit an unawaited-coroutine
            # warning while the caller reports the routing error.
            close = getattr(result, "close", None)
            if callable(close):
                close()
            raise RuntimeError(
                "Free Team isolated system prompt setter must be synchronous"
            )
        return
    # A target with an effective builder but no dedicated setter cannot be
    # proven safe here: assigning a raw field could still leave the builder's
    # ambient path active.  Project Steward will fail closed rather than
    # silently downgrade the isolation guarantee.
    if any(
        callable(getattr(target, name, None))
        for name in ("_build_effective_instructions", "_build_effective_system_prompt")
    ):
        raise RuntimeError(
            "Free Team target cannot install an isolated system prompt"
        )
    # SGLang-like legacy targets expose the final system field directly but
    # no dedicated setter.  Assign it after character synchronization so the
    # strict prompt wins without invoking the ambient regular setter.
    if hasattr(target, "system_prompt"):
        if hasattr(target, "_isolated_system_prompt_override"):
            target._isolated_system_prompt_override = prompt
        target.system_prompt = prompt
        return
    raise RuntimeError("Free Team target cannot install an isolated system prompt")


def _reservation_prompt(
    prompt: str,
    *,
    system_prompt: str = "",
    messages: list[dict[str, Any]] | None = None,
    summary: str = "",
    session_metadata: dict[str, Any] | None = None,
    tool_registry: Any = None,
) -> str:
    """実requestに含まれ得る入力を保守的に文字列化して予約量へ含める。"""

    parts: list[Any] = []
    if system_prompt:
        parts.append({"system": system_prompt})
    if summary:
        parts.append({"conversation_summary": summary})
    if messages:
        parts.append({"messages": messages})
    if session_metadata:
        parts.append({"session_context": session_metadata})
    if tool_registry is not None and hasattr(tool_registry, "get_all"):
        tools = []
        for tool in tool_registry.get_all():
            tools.append(
                {
                    "name": getattr(tool, "name", ""),
                    "description": getattr(tool, "description", ""),
                    "parameters": tool.to_json_schema()
                    if hasattr(tool, "to_json_schema")
                    else {},
                }
            )
        if tools:
            parts.append({"tools": tools})
    parts.append({"user": prompt or ""})
    return json.dumps(parts, ensure_ascii=False, default=str)


class FreeTeamRoutingClient:
    """各ターンの開始前にRouteLeaseを取り、終了時に台帳を確定する。"""

    provider_label = "routing-profile"
    model_name = "free-team"

    def __init__(self, config: Any):
        self.config = config
        self._lightweight_ephemeral_client = bool(
            config
            and config.get("runtime.lightweight_ephemeral_client", False)
        )
        self.capabilities = ProviderCapabilities(
            supports_stream=True,
            supports_tools=not self._lightweight_ephemeral_client,
            supports_response_format=True,
            supports_model_pull=False,
            supports_model_delete=False,
            supports_extra_body=False,
        )
        self.character_name = (
            "Assistant"
            if self._lightweight_ephemeral_client
            else getattr(config, "default_character", "Assistant")
        )
        self.history_manager = HistoryManager()
        self.memory_manager = None
        self.current_session_id: str | None = None
        self.current_project_id: str | None = None
        self.current_edit_message_id: str | None = None
        self.current_response_model: Any = None
        self.current_include_project_context: bool | None = None
        self.current_command_capabilities: tuple[str, ...] = ()
        self.current_tool_required: bool | None = None
        self.external_persistence_enabled = False
        self.session_user_id = "default_user"
        self.session_metadata: dict[str, Any] = {}
        self.generation_policy: Any = None
        self.system_prompt = ""
        self._active_client: Any = None
        self._last_client: Any = None
        self._last_route_metadata: dict[str, Any] = {}
        self._last_generation_metadata: dict[str, Any] = {}
        self._model_transcript: list[dict[str, Any]] = []
        self._last_model_transcript: list[dict[str, Any]] = []
        self._provider_state = {"previous_response_id": None, "fingerprint": None}
        self._provider_state_mode = "stateless"
        # Project Automation uses a dedicated prompt channel.  Keep it
        # separate from the regular character/system prompt so a routed child
        # provider cannot accidentally replace the strict prompt with its
        # ambient character instructions during target synchronization.
        self._isolated_system_prompt_override = ""

    def enable_adapter_memory(self, app_config: Any) -> None:
        # WebUI owns persistence externally, but standalone chat adapters
        # need a durable ConversationSession before a routed provider exists.
        if self.memory_manager is not None or self._lightweight_ephemeral_client:
            return
        if not app_config.get("memory.enabled", True):
            return
        from ..memory.config import MemoryConfig
        from ..memory.manager import ConversationMemoryManager

        memory_config = MemoryConfig()
        self.memory_manager = ConversationMemoryManager(
            memory_config, app_config=app_config
        )

    def _strict_complimentary_only(self) -> bool:
        from src.services.turn_context import get_turn_context

        from ..services.chat_free_models import GEMINI_CHAT_POOLS
        return bool(get_turn_context().job_id or self.config.get("runtime.free_team_strict_complimentary_only", False)
                    or self.config.get("free_team.pool_id") in GEMINI_CHAT_POOLS)

    def set_session_context(self, user_id: str = "default_user", metadata: Any = None) -> None:
        self._isolated_system_prompt_override = ""
        self.session_user_id = user_id
        self.session_metadata = dict(metadata or {})

    def set_system_prompt(self, prompt: str) -> None:
        self._isolated_system_prompt_override = ""
        self.system_prompt = str(prompt or "")
        if self._active_client and hasattr(self._active_client, "set_system_prompt"):
            self._active_client.set_system_prompt(self.system_prompt)

    def set_isolated_system_prompt(self, prompt: str) -> None:
        """Install a prompt that must survive Free Team target selection."""

        isolated_prompt = str(prompt or "").strip()
        self._isolated_system_prompt_override = isolated_prompt
        # ``system_prompt`` is retained as the proxy's observable outgoing
        # field for legacy callers and for the fail-closed Project Steward
        # assertion.  The dedicated field remains the source of precedence.
        self.system_prompt = isolated_prompt
        target = self._active_client
        if target is None:
            return
        _set_isolated_prompt_on_target(target, isolated_prompt)

    def set_character(self, character_name: str) -> None:
        self._isolated_system_prompt_override = ""
        self.character_name = character_name
        # キャラクター切替後は起動時キャラの system prompt を再利用せず、
        # 次のルーティング先へ選択キャラの統合プロンプトを渡す。
        self.system_prompt = ""

    def update_character(self, character_name: str) -> None:
        self.set_character(character_name)

    def clear_history(self) -> None:
        self.history_manager.clear()
        self._model_transcript = []
        self._last_model_transcript = []
        self._provider_state = {"previous_response_id": None, "fingerprint": None}

    def set_llm_mode(self, mode: str) -> None:
        # effortは候補またはプール設定から決まり、通常モデルのmodeは転用しない。
        return None

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "free-team", "label": "Free Team"}]

    def health_check(self) -> dict[str, Any]:
        return {"ok": True, "provider": self.provider_label, "model": self.model_name}

    def _sync_to_target(self, target: Any, *, plain_system_prompt: str | None = None) -> None:
        isolated_controller_turn = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        isolated_system = (plain_system_prompt if plain_system_prompt
                           and not plain_generation_requires_help_prompt()
                           else AOITALK_HELP_ISOLATED_SYSTEM_PROMPT)
        for field in (
            "current_session_id",
            "current_project_id",
            "current_edit_message_id",
            "current_response_model",
            "current_include_project_context",
            "current_command_capabilities",
            "current_tool_required",
            "external_persistence_enabled",
            "session_user_id",
            "session_metadata",
            "generation_policy",
            "system_prompt",
        ):
            if hasattr(target, field):
                value = getattr(self, field)
                if isolated_controller_turn and field == "system_prompt":
                    value = isolated_system
                elif isolated_controller_turn and field == "session_metadata":
                    value = {}
                setattr(target, field, value)
        if not self._lightweight_ephemeral_client:
            if hasattr(target, "set_character"):
                target.set_character(self.character_name)
            elif hasattr(target, "character_name"):
                target.character_name = self.character_name
        elif hasattr(target, "character_name"):
            # Do not call a setter that may rebuild Character/system state.
            target.character_name = "Assistant"
        if hasattr(target, "history_manager"):
            if isolated_controller_turn:
                # Free Team creates a fresh provider target, but its proxy
                # history can still contain the preceding ordinary turn.  A
                # target-local blank manager makes the Guide-only boundary
                # hold even for providers whose direct prompt helper does not
                # consult the turn ContextVar.
                try:
                    target.history_manager = HistoryManager(
                        max_history_length=int(
                            getattr(self.history_manager, "max_history_length", 20)
                        ),
                        context_window_size=int(
                            getattr(self.history_manager, "context_window_size", 10)
                        ),
                    )
                except Exception:
                    target.history_manager = HistoryManager()
            else:
                target.history_manager = self.history_manager
        if isolated_controller_turn:
            # These caches are provider-local equivalents of history/context
            # and are not necessarily covered by every provider's message
            # builder.  Clear them on the ephemeral target as a final seam.
            for field, empty in (
                ("conversation_history", []),
                ("_current_context_bundle", None),
                ("_current_dynamic_context", []),
                ("_current_dynamic_context_metadata", {}),
                ("_last_tool_loop_messages", []),
            ):
                if hasattr(target, field):
                    try:
                        setattr(target, field, empty)
                    except Exception:
                        pass
        if hasattr(target, "_model_transcript"):
            target._model_transcript = (
                []
                if isolated_controller_turn
                else [dict(item) for item in self._model_transcript]
            )
        isolated_prompt = str(
            getattr(self, "_isolated_system_prompt_override", "") or ""
        ).strip()
        if isolated_controller_turn:
            if plain_system_prompt and not plain_generation_requires_help_prompt():
                isolated_prompt = isolated_system
            elif not isolated_prompt:
                isolated_prompt = AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        if isolated_prompt:
            _set_isolated_prompt_on_target(target, isolated_prompt)
        elif self.system_prompt and hasattr(target, "set_system_prompt"):
            target.set_system_prompt(self.system_prompt)

    def _sync_from_target(self, target: Any) -> None:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            # The target is an ephemeral Help provider.  Never replace the
            # proxy's ordinary history/transcript objects with its blank
            # target-local state on a direct routed call.
            return
        if hasattr(target, "history_manager"):
            self.history_manager = target.history_manager
        self._model_transcript = [
            dict(item) for item in getattr(target, "_model_transcript", [])
        ]
        self._last_model_transcript = [
            dict(item) for item in getattr(target, "_last_model_transcript", [])
        ]

    async def _execute(
        self,
        method_name: str,
        prompt: str,
        *,
        image_data: dict | None = None,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
        system_prompt: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        job_tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        from .manager import create_llm_client_for_target

        # ``chat`` answers caller-owned role messages (a Job Attempt owns its
        # system prompt, transcript and text tool loop).  It never reads or
        # writes the proxy's character, history or system prompt state.
        native_job_turn = method_name == "job_native"
        messages_turn = method_name == "chat" or native_job_turn
        isolated_controller_turn = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        isolated_proxy_state: dict[str, Any] | None = None
        if isolated_controller_turn and not messages_turn:
            isolated_proxy_state = {
                "active_client": self._active_client,
                "last_client": self._last_client,
                "last_route_metadata": dict(self._last_route_metadata),
                "last_generation_metadata": dict(self._last_generation_metadata),
                "model_transcript": [dict(item) for item in self._model_transcript],
                "last_model_transcript": [
                    dict(item) for item in self._last_model_transcript
                ],
            }
        else:
            self._last_generation_metadata = {}
        intent = main_route_intent(self.config)
        if intent.kind != "pool":
            raise FreeTeamUnavailableError("Free Teamのルーティング設定が無効です")
        # Native Job calls are only supported on a pinned dedicated free
        # Gemini candidate, never on a generic or paid/promo fallback pool.
        if native_job_turn:
            from .gemini_free_models import BY_POOL
            pinned = BY_POOL.get(intent.pool_id)
            if (pinned is None or not pinned.id.startswith("gemini-")
                    or tuple(intent.candidate_ids) != (pinned.candidate_id,)):
                raise FreeTeamUnavailableError("gemini_native_job_pool_unverified")
        required = {"text"}
        if image_data:
            required.add("vision")
        tool_registry = None
        tools_enabled = (
            method_name == "generate_response_async"
            and bool(self.config.get("use_tools", True))
            and not isolated_controller_turn
        )
        if tools_enabled:
            try:
                from .runtime_tool_registry import build_runtime_tool_registry

                tool_registry = build_runtime_tool_registry(self.config)
            except Exception:
                tool_registry = None
        # 自然文keywordでは判定せず、poolの明示tool intentを優先する。
        tool_mode = str(intent.tool_mode or "auto").lower()
        explicit_tool_required = getattr(self, "current_tool_required", None)
        tools_required = False
        if method_name == "generate_response_async":
            tools_required = (
                False
                if isolated_controller_turn
                else bool(explicit_tool_required)
                if isinstance(explicit_tool_required, bool)
                else tools_enabled and tool_mode != "disabled"
            )
        if tools_required:
            required.add("tools")
        max_fallbacks = free_team_profile()["max_fallbacks"]
        excluded: set[str] = set()
        last_error: BaseException | None = None
        isolated_controller_turn = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        model_messages = (
            []
            if isolated_controller_turn
            else self.history_manager.get_model_messages()
        )
        if self._model_transcript:
            model_messages = (
                []
                if isolated_controller_turn
                else [dict(item) for item in self._model_transcript]
            )
        reservation_prompt = _reservation_prompt(
            prompt,
            messages=[dict(item) for item in messages or []],
        ) if messages_turn else _reservation_prompt(
            prompt,
            system_prompt=(
                AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
                if isolated_controller_turn and (
                    method_name != "generate_plain_text_async" or plain_generation_requires_help_prompt())
                else system_prompt or self.system_prompt
            ),
            messages=model_messages,
            summary="" if isolated_controller_turn else self.history_manager.summary,
            session_metadata=(
                {} if isolated_controller_turn else self.session_metadata
            ),
            tool_registry=(
                None if isolated_controller_turn else tool_registry if tools_required else None
            ),
        )

        provider_request_started_any = False
        dedicated_attempted = False
        for fallback_count in range(max_fallbacks + 1):
            history_snapshot = {
                "history": [dict(item) for item in self.history_manager.history],
                "model_history": (
                    None
                    if self.history_manager.model_history is None
                    else [dict(item) for item in self.history_manager.model_history]
                ),
                "summary": self.history_manager.summary,
                "summary_version": self.history_manager.summary_version,
                "summary_checkpoint": self.history_manager.summary_checkpoint,
                "model_transcript": [dict(item) for item in self._model_transcript],
                "last_model_transcript": [
                    dict(item) for item in self._last_model_transcript
                ],
            }
            try:
                lease = await acquire_route_lease(
                    intent,
                    prompt=reservation_prompt,
                    required_capabilities=required,
                    excluded_candidate_ids=excluded,
                    fallback_count=fallback_count,
                    config=self.config,
                    meter_per_request=True,
                    strict_complimentary_only=dedicated_attempted or self._strict_complimentary_only(),
                    allow_gemini_promo=(
                        not dedicated_attempted and bool(get_turn_context().job_id)
                        and self.config.get("runtime.free_team_job_allow_gemini_promo") is True
                    ),
                )
            except (FreeTeamQuotaExhausted, FreeTeamCooldownWait, FreeTeamCreditAdmissionWait) as exc:
                from ..services.chat_free_models import GEMINI_CHAT_POOLS
                if intent.pool_id in GEMINI_CHAT_POOLS and not provider_request_started_any:
                    from ..services.agent_route_fallback_policy import RoutePreflightFailure
                    raise RoutePreflightFailure("quota_exhausted") from exc
                if provider_request_started_any:
                    if last_error is not None and _error_class(last_error) == "429":
                        # Preserve an explicit 429 so task-level retry policy
                        # can recheck candidate cooldowns before its next Run.
                        raise last_error
                    raise FreeTeamUnavailableError(
                        "free_team_quota_changed_after_provider_attempt"
                    ) from None
                raise
            except FreeTeamUnavailableError as exc:
                from ..services.chat_free_models import GEMINI_CHAT_POOLS
                if intent.pool_id in GEMINI_CHAT_POOLS and not provider_request_started_any:
                    from ..services.agent_route_fallback_policy import RoutePreflightFailure
                    raise RoutePreflightFailure("provider_unavailable") from exc
                raise
            excluded.add(lease.candidate_id)
            dedicated = getattr(lease, "gemini_dedicated_free_key", False) is True
            dedicated_attempted |= dedicated
            target: Any = None
            side_effect_started = False
            output_started = False
            side_effect_observable = False
            provider_request_started = False
            termination_receipt = None
            gemini_wire = None
            lease_finalized = False

            async def monitored_callback(event_type: str, data: Dict[str, Any]) -> None:
                nonlocal side_effect_started, output_started
                normalized = str(event_type or "").lower()
                if normalized == "stream_token":
                    output_started = True
                if "tool" in normalized and (
                    "start" in normalized or "call" in normalized or "execut" in normalized
                ):
                    side_effect_started = True
                if stream_callback:
                    await stream_callback(event_type, data)

            started = time.perf_counter()
            try:
                self._last_route_metadata = lease.safe_metadata()
                await self._publish_route_metadata(lease)
                if (
                    method_name in {"generate_plain_text_async", "chat"}
                    and str(lease.provider or "").strip().lower()
                    in _UNVERIFIED_PLAIN_CLI_PROVIDERS
                ):
                    raise FreeTeamUnavailableError(
                        "CLIクリップ取り込みは、ツール無効化を検証済みのCodex CLIでのみ利用できます"
                    )

                target_config, target_provider_options = project_free_team_target_config(
                    self.config, lease
                )
                if isolated_controller_turn:
                    # Help is a server-grounded, tool-free controller turn.
                    # Disable tools before constructing the routed target so
                    # provider constructors do not build a full runtime
                    # registry (or briefly expose mutation-capable tools)
                    # before the post-construction safety shim runs.
                    target_provider_options["enable_tools"] = False
                    target_provider_options["lightweight_client"] = True
                if method_name in {
                    "generate_plain_text_async",
                    "generate_memory_extraction_async",
                    "chat",
                    "job_native",
                }:
                    target_provider_options["enable_tools"] = False
                    if messages_turn:
                        target_provider_options["lightweight_client"] = True
                else:
                    target_enable_tools = self.config.get(
                        "runtime.target_enable_tools",
                        None,
                    )
                    if isinstance(target_enable_tools, bool):
                        target_provider_options["enable_tools"] = target_enable_tools
                if self.config.get("runtime.ephemeral_session_client", False):
                    target_provider_options["ephemeral_session_client"] = True
                if self._lightweight_ephemeral_client:
                    target_provider_options["lightweight_client"] = True
                if lease.provider == "gemini":
                    from .gemini_engine import GEMINI_FREE_TEAM_WIRE_CONFIG

                    gemini_wire = target_config.get(GEMINI_FREE_TEAM_WIRE_CONFIG)
                    if not gemini_wire.allow_functions:
                        target_provider_options["enable_tools"] = False

                target = create_llm_client_for_target(
                    target_config,
                    provider=lease.provider,
                    model=lease.model,
                    effort=lease.effort,
                    base_url=lease.base_url,
                    api_key=lease.api_key,
                    provider_options=target_provider_options,
                    # A revision's factory fallback may switch to a paid main
                    # route. All replacement targets need their own pool lease.
                    allow_construction_fallback=False,
                )
                if gemini_wire is not None and getattr(target, "_wire_guard", None) is not gemini_wire:
                    raise FreeTeamUnavailableError("gemini_wire_client_unverified")
                # Missing history-free APIs prove this request was never
                # sent. Detect them before marking the provider as started;
                # exceptions inside an available method still retain holds.
                if native_job_turn:
                    # The executor owns function dispatch; this client sends
                    # declarations only. No target runtime tools are enabled.
                    if (lease.provider != "gemini" or lease.model != pinned.id
                            or not gemini_wire or not gemini_wire.allow_functions
                            or getattr(lease, "billing_mode", None) != "free_tier"
                            or getattr(lease, "credential_profile_id", None) != "gemini-free"
                            or not callable(getattr(target, "generate_job_native_async", None))):
                        raise FreeTeamUnavailableError("gemini_native_job_lease_unverified")
                elif messages_turn:
                    _resolve_target_messages(target)
                else:
                    _resolve_target_method(target, method_name)
                    self._sync_to_target(target, plain_system_prompt=(
                        system_prompt if method_name == "generate_plain_text_async" else None))
                if not tools_required:
                    disable_target_tools(target)
                self._active_client = target
                side_effect_observable = _target_supports_stream_callback(
                    target, method_name
                )
                from .route_billing import explicit_output_limit
                wire_limit = explicit_output_limit(
                    max_tokens, None if getattr(lease, "provider_default_output", False)
                    else lease.max_output_tokens,
                )
                kwargs: dict[str, Any] = {}
                if method_name == "generate_response_async":
                    kwargs = {
                        "max_tokens": wire_limit,
                        "image_data": image_data,
                        "stream_callback": monitored_callback,
                        "steering_callback": steering_callback,
                    }
                elif method_name in {"generate_plain_text_async", "generate_memory_extraction_async"}:
                    kwargs = {
                        "system_prompt": system_prompt or self.system_prompt,
                        "max_tokens": wire_limit,
                        **({"image_data": image_data} if image_data else {}),
                    }
                previous_provider_request_started_any = provider_request_started_any
                if gemini_wire is None:
                    provider_request_started = True
                    provider_request_started_any = True
                reservation_context_token = override_turn_context(
                    quota_reservation_id=str(lease.reservation_id),
                    billing_scope_id=(
                        str(getattr(lease, "billing_scope_id", "") or "").strip()
                        or None
                    ),
                )
                try:
                    with (cli_lease_termination_scope(lease) if lease.provider in CLI_PROVIDERS else nullcontext(None)) as termination_receipt:
                        response = await asyncio.wait_for(
                            target.generate_job_native_async(
                                list(messages or []), tools=list(job_tools or []), max_tokens=wire_limit,
                            ) if native_job_turn else (
                                _call_target_messages(
                                    target,
                                    list(messages or []),
                                    max_tokens=wire_limit,
                                ) if messages_turn else _call_target_method(target, method_name, prompt, **kwargs)
                            ),
                            timeout=max(1, lease.timeout_seconds),
                        )
                finally:
                    reset_turn_context(reservation_context_token)
                    if gemini_wire is not None:
                        gemini_wire.close()
                        provider_request_started = gemini_wire.requests > 0
                        provider_request_started_any |= provider_request_started
                latency_ms = (time.perf_counter() - started) * 1000
                usage = _usage_from_client(target)
                over_reservation = (
                    gemini_wire is not None
                    and _settle_guarded_gemini_usage(lease, gemini_wire, usage)
                )
                await finalize_route_lease(
                    lease,
                    actual_usage=usage,
                    success=not over_reservation,
                    latency_ms=latency_ms,
                    termination_receipt=termination_receipt,
                    **({
                        "consume_reserved_on_failure": True,
                        "error_class": "gemini_usage_exceeded_reservation",
                    } if over_reservation else {}),
                )
                lease_finalized = True
                if over_reservation:
                    raise FreeTeamUnavailableError("gemini_usage_exceeded_reservation")
                if messages_turn:
                    # The target is request-scoped; keep its metadata and let
                    # the finally block clean it up.
                    self._last_route_metadata = lease.safe_metadata()
                    self._last_generation_metadata = {
                        **dict(_target_generation_metadata(target) or {}),
                        "free_team_route": self._last_route_metadata,
                    }
                    return response if native_job_turn else str(response)
                if not isolated_controller_turn:
                    self._sync_from_target(target)
                target_metadata = _target_generation_metadata(target)
                if not isolated_controller_turn:
                    self._last_route_metadata = lease.safe_metadata()
                    self._last_generation_metadata = {
                        **dict(target_metadata or {}),
                        "free_team_route": self._last_route_metadata,
                    }
                previous_client = self._last_client
                # A trusted controller turn (notably Help) uses an ephemeral
                # provider target.  Keep the ordinary target alive and
                # authoritative so a legacy no-session transcript is not
                # replaced or cleaned up by this one-turn request.  The
                # caller's provider-state snapshot restores the proxy's
                # history after the target finishes.
                if not isolated_controller_turn:
                    self._last_client = target
                if (
                    previous_client is not None
                    and previous_client is not target
                    and not isolated_controller_turn
                ):
                    await _cleanup_client(previous_client)
                return str(response)
            except asyncio.CancelledError:
                # thread/external CLIはcancel後も継続し得るため、最大予約を消費し
                # fallbackせず、shieldして台帳だけは必ず閉じる。
                await asyncio.shield(
                    finalize_route_lease(
                        lease,
                        success=False,
                        consume_reserved_on_failure=provider_request_started,
                        error_class="cancelled",
                        termination_receipt=termination_receipt,
                        latency_ms=(time.perf_counter() - started) * 1000,
                    )
                )
                raise
            except Exception as exc:
                last_error = exc
                request_budget_denied = isinstance(exc, RequestBudgetInsufficient)
                error_class = (
                    "request_budget_insufficient"
                    if request_budget_denied
                    else _error_class(exc)
                )
                if request_budget_denied and not side_effect_started and not output_started:
                    provider_request_started = False
                    provider_request_started_any = previous_provider_request_started_any
                if gemini_wire is not None and dedicated and provider_request_started:
                    # google.api_core reports HTTP status through .code.
                    from ..services.provider_failure_metadata import extract_provider_failure
                    status = (extract_provider_failure(exc) or {}).get("http_status")
                    if status in (401, 403, 404, 429):
                        error_class = str(int(status))
                    elif status and 500 <= status < 600:
                        error_class = "5xx"
                    from .gemini_free_models import BY_MODEL, rate_limit_scope
                    if error_class == "429":
                        lease.gemini_limited_models, lease.gemini_retry_after = rate_limit_scope(lease.model, exc)
                    elif error_class in {"401", "403", "auth"}:
                        lease.gemini_limited_models = frozenset(BY_MODEL)
                    excluded.update(BY_MODEL[m].candidate_id for m in lease.gemini_limited_models)
                reported_side_effect = getattr(
                    exc, "free_team_side_effect_started", None
                )
                if reported_side_effect is not None:
                    side_effect_started = bool(reported_side_effect)
                    side_effect_observable = True
                if not lease_finalized:
                    failure_usage = {}
                    if gemini_wire is not None and target is not None and provider_request_started:
                        try:
                            failure_usage = _usage_from_client(target)
                            _settle_guarded_gemini_usage(lease, gemini_wire, failure_usage)
                        except Exception:
                            failure_usage = {}
                    await finalize_route_lease(
                        lease,
                        actual_usage=failure_usage or None,
                        success=False,
                        consume_reserved_on_failure=provider_request_started,
                        error_class=error_class,
                        termination_receipt=termination_receipt,
                        latency_ms=(time.perf_counter() - started) * 1000,
                    )
                retryable = (
                    error_class in {"429", "402", "5xx", "timeout", "connection"}
                    or (request_budget_denied and not side_effect_started and not output_started)
                )
                if dedicated and provider_request_started and error_class in {"401", "403", "auth", "404", "429", "5xx"}:
                    from .frozen_candidate_transport import current_frozen_transport
                    from .gemini_free_models import BY_POOL
                    if intent.pool_id in BY_POOL:
                        # A pinned pool has no second model. Preserve the provider
                        # failure for Jobs; only a rejected first Chat send can
                        # move on to the next frozen, non-paid candidate.
                        transport = current_frozen_transport()
                        if (transport and transport.chat and transport.permits_preflight_fallback()
                                and gemini_wire.requests == 1 and not side_effect_started
                                and not getattr(exc, "_aoitalk_output_already_emitted", False)
                                and not output_started and not lease_finalized):
                            from ..services.agent_route_fallback_policy import GeminiFreeRejection
                            code = {"429": "rate_limited", "404": "model_unavailable"}.get(
                                error_class, "provider_unavailable")
                            raise GeminiFreeRejection(code, lease.gemini_limited_models) from exc
                        raise
                    retryable = True
                tools_may_have_run_unobserved = (
                    "tools" in required and not side_effect_observable
                )
                if (
                    side_effect_started
                    or (dedicated and (output_started or lease_finalized))
                    or tools_may_have_run_unobserved
                    or error_class == "timeout"
                    or not retryable
                    or fallback_count >= max_fallbacks
                ):
                    raise
                self.history_manager.history = history_snapshot["history"]
                self.history_manager.model_history = history_snapshot["model_history"]
                self.history_manager.summary = history_snapshot["summary"]
                self.history_manager.summary_version = history_snapshot["summary_version"]
                self.history_manager.summary_checkpoint = history_snapshot[
                    "summary_checkpoint"
                ]
                self._model_transcript = history_snapshot["model_transcript"]
                self._last_model_transcript = history_snapshot[
                    "last_model_transcript"
                ]
            finally:
                if gemini_wire is not None:
                    gemini_wire.close()
                self._active_client = None
                if target is not None and target is not self._last_client:
                    await _cleanup_client(target)
                if isolated_proxy_state is not None:
                    self._active_client = isolated_proxy_state["active_client"]
                    self._last_client = isolated_proxy_state["last_client"]
                    self._last_route_metadata = isolated_proxy_state[
                        "last_route_metadata"
                    ]
                    self._last_generation_metadata = isolated_proxy_state[
                        "last_generation_metadata"
                    ]
                    self._model_transcript = isolated_proxy_state["model_transcript"]
                    self._last_model_transcript = isolated_proxy_state[
                        "last_model_transcript"
                    ]

        if last_error:
            raise last_error
        raise FreeTeamUnavailableError("Free Teamの利用可能枠がありません")

    async def _publish_route_metadata(self, lease: Any) -> None:
        """実候補をroot Agent Runへ安全なmetadataとして反映する。"""

        try:
            from ..services.agent_run_service import (
                AgentRunService,
                get_current_agent_run_id,
            )

            run_id = get_current_agent_run_id()
            if run_id:
                route_metadata = lease.safe_metadata()
                await AgentRunService().mark_running(
                    run_id,
                    metadata={"free_team_route": route_metadata},
                    provider=lease.provider,
                    model=lease.model,
                )
                await AgentRunService().record_event(
                    run_id,
                    "route.selected",
                    status="running",
                    message="Free Teamの実行候補を選択しました",
                    payload=route_metadata,
                )
        except Exception:
            # Timeline記録失敗で生成結果を失敗扱いにしない。
            return

    async def generate_response_async(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        image_data: dict | None = None,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
    ) -> str:
        from ..services.session_llm_generation import run_session_aware_generation

        return await run_session_aware_generation(
            self,
            self.config,
            user_input,
            temperature=temperature,
            max_tokens=max_tokens,
            image_data=image_data,
            stream_callback=stream_callback,
            steering_callback=steering_callback,
        )

    async def _generate_response_async_impl(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        image_data: dict | None = None,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
    ) -> str:
        return await self._execute(
            "generate_response_async",
            user_input,
            image_data=image_data,
            stream_callback=stream_callback,
            steering_callback=steering_callback,
        )

    async def generate_plain_text_async(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        image_data: dict | None = None,
    ) -> str:
        return await self._execute(
            "generate_plain_text_async",
            prompt,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            image_data=image_data,
        )

    async def generate_memory_extraction_async(
        self, prompt: str, *, system_prompt: str
    ) -> str:
        return await self._execute(
            "generate_memory_extraction_async", prompt, system_prompt=system_prompt
        )

    async def generate_async(self, prompt: str) -> str:
        return await self.generate_response_async(prompt)

    def generate_response(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        image_data: dict | None = None,
        stream_callback: Optional[StreamCallback] = None,
    ) -> str | Generator[str, None, None]:
        # The worker thread does not inherit ContextVars.  Preserve the
        # trusted Help turn (or the ordinary request scope) explicitly so a
        # synchronous compatibility call cannot silently fall back to the
        # shared history/tools gateway.
        execution_context = contextvars.copy_context()

        def run() -> str:
            return asyncio.run(
                self.generate_response_async(
                    user_input,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    image_data=image_data,
                    stream_callback=stream_callback,
                )
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(execution_context.run, run).result()
        if stream:
            return iter((result,))
        return result

    def generate(self, prompt: str) -> str:
        return str(self.generate_response(prompt, stream=False))

    async def generate_job_native_async(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]],
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        return await self._execute("job_native", "", messages=messages, job_tools=tools, max_tokens=max_tokens)

    async def chat_async(self, messages: list[dict[str, Any]], *, max_tokens: int | None = None) -> str:
        return await self._execute("chat", "", messages=messages, max_tokens=max_tokens)

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Generate one routed, tool-free completion from role messages.

        This is the ``LLMProvider.chat`` contract used by Job Attempts: the
        caller owns the system prompt, transcript and any text tool loop.  The
        Free Team route (candidate selection, quota reservation, fallback and
        ledger finalization) is the same as a chat turn, but no Character,
        history or session-aware generation is involved.  ``temperature`` is
        accepted for protocol compatibility and is not sent.
        """
        execution_context = contextvars.copy_context()
        role_messages = [dict(item) for item in messages]

        def run() -> str:
            return asyncio.run(self.chat_async(role_messages, max_tokens=max_tokens))

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(execution_context.run, run).result()

    def stream_chat(self, messages: list[dict[str, Any]], **kwargs: Any):
        # Capture the caller's context at stream creation; the generator may
        # be consumed after the outer request has reset its Help token.
        stream_context = contextvars.copy_context()

        def _deferred():
            yield stream_context.run(self.chat, messages, **kwargs)

        return _deferred()

    def get_generation_metadata(self) -> dict[str, Any]:
        return dict(self._last_generation_metadata)

    def _get_memory_metadata(self) -> dict[str, Any]:
        return {"free_team_route": dict(self._last_route_metadata)}

    async def cleanup(self) -> None:
        clients = [self._active_client, self._last_client]
        seen: set[int] = set()
        for client in clients:
            if client is None or id(client) in seen:
                continue
            seen.add(id(client))
            await _cleanup_client(client)
        if self.memory_manager is not None:
            await self.memory_manager.cleanup()
            self.memory_manager = None
