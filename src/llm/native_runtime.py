"""AoiTalk-native agent runtime.

The runtime owns the model/tool loop instead of delegating it to a provider SDK.
Provider clients are transport details; tools, retries, and callback events stay
inside AoiTalk.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Iterable, Mapping, Optional
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx
from openai import (
    APIConnectionError, APIStatusError, AsyncOpenAI, ContentFilterFinishReasonError,
    DefaultAsyncHttpxClient, LengthFinishReasonError,
)

from ..tools.core import ToolDefinition, ensure_tool_definition, safe_argument_rejection
from ..tools.registry import ToolRegistry
from .context_compression import model_tool_result_payload
from .conversation_context import (
    PromptMessages,
    ProviderState,
    normalize_usage,
    prompt_text,
    stable_cache_key,
    stable_tool_schemas,
)
from .agentic_completion import (
    DETERMINISTIC_TASK_MUTATION_TOOLS,
    _simple_task_has_unexpected_successful_mutation,
    _simple_task_request_is_explicit,
    requested_deterministic_task_mutation_tools,
    simple_task_mutation_completion_state,
    SimpleTaskMutationCompletionState,
)
from .context_budget import resolve_context_budget
from .turn_context_shaping import WithinTurnContextShaper, tools_payload_chars
from .context_snapshot import (
    component,
    last_role_contains_text,
    message_components,
    reconcile_snapshot,
    snapshot,
    tool_components,
    without_text_from_last_role,
)
from .openrouter_provider_routing import enforce_openrouter_zero_price, merge_provider_options_into_extra_body
from .chat_stream_normalizer import ChatStreamNormalizer, normalize_outbound_message_roles
from .turn_stream_events import thinking_text_from_message
from .read_stagnation import current_read_stagnation_policy
from .unified_turn_runtime import (
    RegistryToolRouter,
    ToolNoProgressGuard,
    UnifiedToolCall,
    current_tool_no_progress_guard,
    observable_tool_name,
)
from .call_observation import (
    observe_attempt_finished,
    observe_attempt_started,
    observe_cooldown_waited,
    observe_http_429,
    observe_terminal,
)
from .generation_error import (
    GenerationErrorKind,
    GenerationFailure,
    ModelOutputIncompleteError,
    classify_generation_error,
    empty_response_failure,
)
from .agent_run_budget import (
    AgentRunBudgetStop,
    budget_failure_generation_failure,
    get_agent_run_budget,
    local_work_rounds,
)
from .provider_terminal import (
    FAILED_TERMINAL_STATES,
    protocol_error_terminal,
    interrupted_terminal,
    normalize_chat_terminal,
    normalize_responses_terminal,
)
from .generation_cancellation import (
    PlanningInteractionTerminated,
)
from ..services.runtime_policy_utils import ToolFailureCircuitBreaker
from ..services.provider_failure_metadata import extract_provider_failure
from ..services.outbound_privacy_service import (
    EgressDescriptor,
    ExternalProviderBlocked,
    OutboundPrivacyGateway,
)
from .planning_policy import (
    PlanningRunPhase,
    get_current_planning_run_state,
)

logger = logging.getLogger(__name__)

StreamCallback = Callable[[str, dict[str, Any]], Awaitable[None]]



_NATIVE_TIMING_ID: ContextVar[str | None] = ContextVar(
    "aoitalk_native_timing_id",
    default=None,
)


def begin_timing_id() -> Any:
    """Bind one request id so preparation and provider rounds correlate."""

    current = _NATIVE_TIMING_ID.get()
    return _NATIVE_TIMING_ID.set(current or uuid.uuid4().hex)


def reset_timing_id(token: Any) -> None:
    _NATIVE_TIMING_ID.reset(token)


def _timing_request_stats(value: Any) -> dict[str, int]:
    """Return bounded input diagnostics without exposing prompt text."""

    try:
        if isinstance(value, list):
            input_chars = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            message_count = len(value)
        else:
            input_chars = len(str(value or ""))
            message_count = 1 if value else 0
    except Exception:
        return {}
    return {
        "input_chars": max(0, int(input_chars)),
        "message_count": max(0, int(message_count)),
    }


async def emit_timing_event(
    callback: StreamCallback | None,
    stage: str,
    phase: str,
    *,
    started_at: float | None = None,
    **details: Any,
) -> None:
    """Emit the shared load/input/generation/tool timing projection."""

    if callback is None:
        return
    payload: dict[str, Any] = {
        "stage": str(stage),
        "phase": str(phase),
        "request_id": _NATIVE_TIMING_ID.get(),
    }
    if started_at is not None:
        payload["elapsed_ms"] = max(
            0,
            int(round((time.monotonic() - started_at) * 1000)),
        )
    for key, value in details.items():
        if value is not None:
            payload[key] = value
    try:
        await _emit(callback, "llm_timing", payload)
    except Exception:
        # Timing is diagnostic-only and must never turn a successful provider
        # request into a failed generation.
        logger.debug("native timing event emission failed", exc_info=True)


def _help_turn_is_isolated() -> bool:
    """Return whether the current low-level native turn is Guide-only."""

    try:
        from ..services.turn_context import get_turn_context

        return bool(getattr(get_turn_context(), "suppress_automatic_context", False))
    except Exception:
        # A missing/legacy turn context is an ordinary native call, not an
        # authorization signal for the restricted Help mode.
        return False


def _simple_task_unexpected_mutation_execution_blocked(
    user_input: str | None,
    tool_name: str,
    records: list["ToolExecutionRecord"],
) -> bool:
    """Keep the simple-create native tool surface to search -> create.

    A model batch can contain several function calls.  Waiting until the
    later ``create_task`` call to reject an unexpected update/delete would
    still commit that first side effect.  Block the call before dispatch and
    stop the rest of the batch; failed/synthetic audit records remain visible.
    """

    if not _simple_task_request_is_explicit(str(user_input or "")):
        return False
    if requested_deterministic_task_mutation_tools(user_input) != {"create_task"}:
        return False
    unexpected = DETERMINISTIC_TASK_MUTATION_TOOLS - {"create_task"}
    if str(tool_name or "").strip().casefold() not in unexpected:
        return False
    return not any(
        record.tool.casefold() == "create_task" and record.successful
        for record in records
    )


# ``planning_runtime`` imports the provider-neutral LLM package during normal
# application startup.  Keep this bridge lazy so importing that service first
# cannot cycle through manager -> Gemini -> native_runtime -> planning_runtime.
def get_approved_action_directive():
    from ..services.planning_runtime import get_approved_action_directive as resolve

    return resolve()


def bind_approved_action_call(*args, **kwargs):
    from ..services.planning_runtime import bind_approved_action_call as bind

    return bind(*args, **kwargs)


@contextmanager
def cloud_advisor_parent_scope(
    *,
    origin: Any | None = None,
    assessment: Any | None = None,
):
    """Bind trusted Cloud Advisor invocation metadata for a parent turn.

    This is a deliberately small bridge between request/controller code and
    the canonical ``consult_cloud_advisor`` tool.  Trigger origin and
    automatic-escalation assessment live in a task-local ContextVar owned by
    ``cloud_advisor_service``; they are never accepted as model tool
    arguments.  Invalid/missing values fail closed to Main-agent + an empty
    semantic assessment.  child Job denial remains enforced by the
    service/tool-policy boundary.

    Callers that already bind the metadata through ``set_turn_context`` may
    omit both arguments.  The context is inherited by asynchronous work in
    the parent turn and restored on exit, so concurrent sessions cannot leak
    origin or assessment state.
    """

    from ..services.cloud_advisor_service import (
        CloudAdvisorEscalationAssessment,
        CloudAdvisorTriggerOrigin,
        cloud_advisor_invocation_scope,
        get_cloud_advisor_invocation_context,
    )
    from ..services.turn_context import get_turn_context

    turn = get_turn_context()
    current = get_cloud_advisor_invocation_context()

    effective_origin = origin
    if effective_origin is None:
        effective_origin = getattr(turn, "cloud_advisor_origin", None)
    if effective_origin is None:
        effective_origin = current.origin
    try:
        if not isinstance(effective_origin, CloudAdvisorTriggerOrigin):
            effective_origin = CloudAdvisorTriggerOrigin(
                str(effective_origin).strip().casefold()
            )
    except (TypeError, ValueError):
        effective_origin = CloudAdvisorTriggerOrigin.MAIN_AGENT

    effective_assessment = assessment
    if effective_assessment is None:
        effective_assessment = getattr(
            turn,
            "cloud_advisor_assessment",
            None,
        )
    if not isinstance(effective_assessment, CloudAdvisorEscalationAssessment):
        # Never coerce arbitrary mappings/booleans into escalation authority.
        effective_assessment = (
            current.assessment
            if isinstance(current.assessment, CloudAdvisorEscalationAssessment)
            else CloudAdvisorEscalationAssessment()
        )

    with cloud_advisor_invocation_scope(
        origin=effective_origin,
        assessment=effective_assessment,
    ):
        yield


async def get_approved_action_receipt(*args, **kwargs):
    from ..services.planning_runtime import get_approved_action_receipt as read

    return await read(*args, **kwargs)


async def accept_approved_action_receipt(*args, **kwargs):
    from ..services.planning_runtime import accept_approved_action_receipt as accept

    return await accept(*args, **kwargs)


async def persist_and_accept_approved_action_result(*args, **kwargs):
    from ..services.planning_runtime import (
        persist_and_accept_approved_action_result as persist,
    )

    return await persist(*args, **kwargs)


async def fail_approved_action(*args, **kwargs):
    from ..services.planning_runtime import fail_approved_action as fail

    return await fail(*args, **kwargs)


def _normalized_usage(
    usage: Any,
    *,
    provider: str = "",
    resolved_model: str | None = None,
    require_wire_proof: bool = False,
) -> dict[str, Any] | None:
    from .agent_run_budget import invalid_provider_output_usage, complete_provider_usage

    invalid_output = invalid_provider_output_usage(usage, require_wire_proof=require_wire_proof)
    normalized = normalize_usage(
        usage, provider=provider, resolved_model=resolved_model
    )
    if not normalized:
        return None
    if (
        normalized.get("input_tokens") is None
        and normalized.get("output_tokens") is None
        and normalized.get("total_tokens") is None
    ):
        return None
    # Keep the long-standing compact shape for SDK payloads that only expose
    # prompt/completion tokens.  Rich fields are included when the provider
    # actually reported them, so diagnostics remain lossless without breaking
    # downstream callers that compare the legacy shape.
    result = {
        key: normalized.get(key)
        for key in ("input_tokens", "output_tokens", "cached_tokens")
        if normalized.get(key) is not None
    }
    if complete_provider_usage(usage):
        result["_complete_provider_usage"] = True
    if invalid_output:
        result["output_usage_invalid"] = True
    for key in (
        "reasoning_tokens",
        "cache_read_tokens",
        "prompt_eval_tokens",
        "prompt_eval_ms",
        "cache_hit_rate",
        "cache_evictions",
        "cache_provider",
        "cache_mode",
        "cache_key",
        "cache_supported",
        "cache_active",
        "metrics_source",
    ):
        raw_value = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        if key == "reasoning_tokens" and normalized.get(key) is not None:
            # Reasoning may only be present in nested output details.
            result[key] = normalized[key]
        elif raw_value is not None and normalized.get(key) is not None:
            result[key] = normalized[key]
    # normalize_usage が入れ子（prompt_tokens_details 等）からしか拾えない、あるいは
    # 実際に報告されたときだけ追加する課金情報は正規化結果の有無だけで判定する。
    for key in (
        "cache_write_tokens",
        "provider_reported_cost",
        "provider_reported_cost_details",
        "resolved_model",
        "tool_invocations",
        "quota_reservation_id",
        "billing_scope_id",
    ):
        value = normalized.get(key)
        if value is not None:
            result[key] = value
    raw_total = (
        usage.get("total_tokens")
        if isinstance(usage, dict)
        else getattr(usage, "total_tokens", None)
    )
    for key in ("output_includes_reasoning", "total_tokens_source"):
        value = normalized.get(key)
        if value is not None and (
            key == "output_includes_reasoning"
            or raw_total is not None
            or normalized.get("reasoning_tokens") is not None
        ):
            result[key] = value
    if normalized.get("total_tokens") is not None and (
        raw_total is not None or normalized.get("reasoning_tokens")
    ):
        result["total_tokens"] = normalized["total_tokens"]
    return result


@dataclass(frozen=True)
class Reasoning:
    effort: Optional[str] = None


@dataclass(frozen=True)
class NativeModelSettings:
    tool_choice: Optional[str] = None
    reasoning: Optional[Reasoning] = None


@dataclass
class AgentDefinition:
    name: str
    instructions: str
    model: str
    tools: list[ToolDefinition] = field(default_factory=list)
    model_settings: NativeModelSettings = field(default_factory=NativeModelSettings)

    def __post_init__(self) -> None:
        self.tools = [ensure_tool_definition(tool) for tool in self.tools]


@dataclass(frozen=True)
class ToolExecutionRecord:
    tool: str
    arguments: dict[str, Any]
    result: str
    tool_call_id: str = ""
    # Framework-owned execution provenance.  Provider/model output cannot
    # manufacture an executed/not-executed receipt by echoing JSON.
    executed: bool = True
    synthetic: bool = False
    # Server-authored schema-rejection provenance (fixed code and argument
    # digests only; see ``UnifiedToolResult.tool_end_argument_rejection``).
    argument_rejection: dict[str, str] | None = None
    # Classified failure code, structured outcome, and system-fault flag.
    error_code: str = ""
    outcome: str = ""
    system_failure: bool | None = None

    @property
    def successful(self) -> bool:
        if self.error_code:
            return False
        lowered = self.result.strip().lower()
        if lowered.startswith(("{", "[")):
            try:
                payload = json.loads(self.result)
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = None
            if isinstance(payload, dict):
                marker = payload.get("success")
                if marker is not None and str(marker).strip().casefold() not in {
                    "1",
                    "true",
                    "yes",
                    "ok",
                    "success",
                    "succeeded",
                }:
                    return False
                if str(payload.get("error") or "").strip():
                    return False
        return not (
            lowered.startswith("tool not found:")
            or lowered.startswith("error:")
            or bool(re.match(r"^error\s*\([a-z][a-z0-9_]{2,63}\):", lowered))
            or lowered.startswith("tool execution error:")
        )


@dataclass(frozen=True)
class NativeRunResult:
    final_output: str
    messages: list[dict[str, Any]]
    tool_calls: list[ToolExecutionRecord] = field(default_factory=list)
    usage_records: list[dict[str, Any]] = field(default_factory=list)
    context_snapshots: list[dict[str, Any]] = field(default_factory=list)
    # ツールループ上限に達して最終応答を作れないまま打ち切ったか。
    # True の run は成功扱いにせず failed として記録する。
    tool_rounds_exhausted: bool = False
    # A failed native turn may carry the same structured failure classification
    # used by ResponseHandler.  Normal successful results keep this ``None``.
    generation_failure: GenerationFailure | None = None
    # Framework-owned tool outcomes such as an approval wait may stop the
    # current turn without being a transport generation failure.
    stopped_reason: str = ""
    # Content-free terminal receipt, retained even without a stream callback.
    provider_terminal: dict[str, Any] | None = None
    # Bounded HTTP status / Retry-After / allowlisted category of the provider
    # failure that interrupted this run; ``None`` when the exception carried none.
    provider_failure: dict[str, Any] | None = None


def _bounded_interruption_reason(error: Exception) -> str | None:
    from .generation_cancellation import GenerationCancelled

    reason = getattr(error, "interruption_reason", None)
    if isinstance(error, GenerationCancelled) and reason == "request_limit":
        return "request_limit"
    if isinstance(error, TimeoutError) and reason == "budget_deadline":
        return "budget_deadline"
    return None


def _safe_observed_value(value: Any, *, limit: int = 240) -> str:
    """Render provider fields for diagnostics without assuming a schema."""

    if value is None:
        return ""
    try:
        if isinstance(value, (dict, list, tuple)):
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        else:
            rendered = str(value)
    except Exception:
        rendered = repr(value)
    rendered = rendered.replace("\n", " ").strip()
    return rendered[:limit]


def _empty_response_failure(
    *,
    transport: str,
    response: Any,
    finish_reason: Any = None,
    choice: Any = None,
    output_items: Iterable[Any] | None = None,
) -> GenerationFailure:
    """Build an ``EMPTY_RESPONSE`` failure from fields actually present.

    Responses and Chat Completions expose different optional metadata.  Read
    both through generic attribute/dict access and record observed values; do
    not infer a provider-specific cause from ``status``/``finish_reason``.
    """

    base = empty_response_failure()
    observed: list[str] = [f"transport={transport}"]

    def read(obj: Any, key: str) -> Any:
        if obj is None:
            return None
        if isinstance(obj, dict):
            return obj.get(key)
        return getattr(obj, key, None)

    for key in ("status", "incomplete_details", "incomplete", "output_text"):
        rendered = _safe_observed_value(read(response, key))
        if rendered:
            observed.append(f"{key}={rendered}")
    rendered_finish = _safe_observed_value(finish_reason)
    if rendered_finish:
        observed.append(f"finish_reason={rendered_finish}")
    for key in ("index", "refusal"):
        rendered = _safe_observed_value(read(choice, key))
        if rendered:
            observed.append(f"choice.{key}={rendered}")
    if output_items is not None:
        item_types = [
            _safe_observed_value(
                item.get("type") if isinstance(item, dict) else getattr(item, "type", None)
            )
            for item in output_items
        ]
        item_types = [item_type for item_type in item_types if item_type]
        if item_types:
            observed.append(f"output_types={item_types[:16]}")
        else:
            observed.append("output_types=[]")
    return GenerationFailure(
        kind=base.kind,
        user_message=base.user_message,
        technical_detail=(
            "Assistant generation returned no response (empty final content); "
            + "; ".join(observed)
        ),
    )


# ツールループの既定上限。少なすぎるとモデルが仕事を終える前に打ち切られるため、
# 設定 `agentic_completion.max_tool_rounds` が無い場合はこの値を使う。
DEFAULT_MAX_TOOL_ROUNDS = 24

# The shared budget lease is per physical sender invocation.  Keep hidden SDK
# retries disabled so transport failures remain attributable to that lease.
OPENAI_SDK_MAX_RETRIES = 0
# The SDK/httpx default is 5 seconds.  Keep the provider pool's idle lifetime
# below the observed short inter-request gaps so stale sockets are discarded.
OPENAI_KEEPALIVE_EXPIRY_SECONDS = 1.0
OPENAI_MAX_CONNECTIONS = 1000
OPENAI_MAX_KEEPALIVE_CONNECTIONS = 100

# A provider stream that goes silent must fail fast enough for the frozen
# candidate fallback to answer instead. The SDK default read timeout is
# 600 seconds, which left a stalled free route hanging for about five
# minutes before OpenRouter reported its own upstream timeout. Reasoning
# routes stream reasoning deltas, so the first chunk normally arrives long
# before this bound; loopback (local model) endpoints are exempt because a
# cold local model legitimately takes minutes to load.
STREAM_FIRST_CHUNK_TIMEOUT_SECONDS = 60.0
STREAM_IDLE_TIMEOUT_SECONDS = 60.0


class StreamIdleTimeoutError(TimeoutError):
    """The provider stream produced no chunk within its deadline."""

    code = "provider_unavailable"


def _resolve_stream_timeout(config: Any | None, key: str, default: float) -> float:
    value: Any = None
    if config is not None and hasattr(config, "get"):
        try:
            value = config.get(key, None)
        except Exception:  # noqa: BLE001
            value = None
    try:
        resolved = float(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    if resolved <= 0:
        return 0.0
    return min(max(resolved, 5.0), 600.0)


async def _stream_with_deadlines(stream: Any, *, first_timeout: float, idle_timeout: float):
    """Yield stream items, failing when the provider goes silent.

    A timeout of 0 disables that deadline. Cancellation of the pending
    ``__anext__`` closes the underlying HTTP response via the caller's
    ``finally`` block.
    """
    iterator = stream.__aiter__()
    deadline = first_timeout
    waiting_for_first = True
    while True:
        try:
            if deadline > 0:
                item = await asyncio.wait_for(iterator.__anext__(), deadline)
            else:
                item = await iterator.__anext__()
        except StopAsyncIteration:
            return
        except (asyncio.TimeoutError, TimeoutError) as exc:
            which = "first chunk" if waiting_for_first else "next chunk"
            raise StreamIdleTimeoutError(
                f"provider stream timed out waiting for {which} ({deadline:.0f}s)"
            ) from exc
        waiting_for_first = False
        deadline = idle_timeout
        yield item


def _resolve_max_tool_rounds(explicit: int | None, config: Any | None) -> int:
    """ツールループ上限を解決する。明示値 > 設定 > 既定値 の順。"""
    if explicit is not None:
        try:
            return max(1, int(explicit))
        except (TypeError, ValueError):
            return DEFAULT_MAX_TOOL_ROUNDS

    value: Any = None
    if config is not None and hasattr(config, "get"):
        try:
            value = config.get("agentic_completion.max_tool_rounds", None)
        except Exception:  # noqa: BLE001
            value = None
        if value is None:
            try:
                section = config.get("agentic_completion", None)
            except Exception:  # noqa: BLE001
                section = None
            if isinstance(section, dict):
                value = section.get("max_tool_rounds")

    if value is None:
        return DEFAULT_MAX_TOOL_ROUNDS
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOOL_ROUNDS


def _new_native_turn_failure_breaker(
    config: Any | None,
) -> ToolFailureCircuitBreaker | None:
    """Create the one breaker shared by all routers in one native turn.

    Tool failure accounting belongs to the native turn boundary.  Delegate
    is an ordinary v2 tool now, so the breaker must not be
    gated by the retired Team configuration section.
    """

    del config
    return ToolFailureCircuitBreaker(max_same_failure=2, failed_tool_budget=8)


def _observe_read_stagnation(
    tool: str,
    arguments: Mapping[str, Any],
    executed: bool,
    success: bool,
    output: Any,
) -> tuple[str, GenerationFailure | None]:
    """有効化された実装タスクだけで、読取のみの停滞を通知・停止する。"""

    policy = current_read_stagnation_policy()
    if policy is None:
        return "", None
    return policy.observe(
        tool_name=tool,
        arguments=arguments,
        executed=executed,
        success=success,
        output=output,
    )


def _native_not_executed_tool_result(reason: str) -> str:
    """Return a bounded synthetic result for an unexecuted provider call."""

    return json.dumps(
        {
            "success": False,
            "error_code": "not_executed",
            "retryable": False,
            "error": reason,
        },
        ensure_ascii=False,
    )


def _native_terminal_skip_reason(reason: str) -> str:
    normalized = str(reason or "").strip().lower()
    if normalized == "approval_already_pending":
        return "Not executed: approval is already pending."
    if normalized == "planning_not_active":
        return "Not executed: planning is not active."
    if normalized == "tool_failure_circuit_open":
        return "Not executed: tool failure circuit opened."
    if normalized == "read_stagnation":
        return "Not executed: reads stopped yielding new information."
    return "Not executed: the framework stopped this turn."


def _native_terminal_skip_message(reason: str) -> str:
    normalized = str(reason or "").strip().lower()
    if normalized == "approval_already_pending":
        return "承認待ちのため未実行です"
    if normalized == "planning_not_active":
        return "計画が有効でないため未実行です"
    if normalized == "tool_failure_circuit_open":
        return "同じツール失敗の反復停止により未実行です"
    if normalized == "read_stagnation":
        return "読取の停滞停止により未実行です"
    return "処理停止により未実行です"


async def _emit_native_not_executed_tool(
    stream_callback: Optional[StreamCallback],
    *,
    tool: str,
    call_id: str,
    output: str,
    reason: str,
    message: str,
) -> None:
    """Emit the terminal-batch receipt without inventing a tool start."""

    await _emit(
        stream_callback,
        "tool_end",
        {
            "tool": tool,
            "tool_args": {},
            "operation_id": call_id,
            "tool_call_id": call_id,
            "tool_result": {
                "tool": tool,
                "arguments": {},
                "output": output,
                "error": reason,
                "success": False,
                "executed": False,
                "synthetic": True,
                "not_executed_reason": reason,
                "tool_call_id": call_id,
            },
            "message": message,
            "executed": False,
            "synthetic": True,
            "not_executed_reason": reason,
        },
    )


def _native_approved_skip_reason() -> str:
    return "Not executed: approved actions start on the next server-controlled round."


def _native_approved_skip_message() -> str:
    return "承認済み操作は次の管理下ラウンドまで未実行です"


async def _record_native_chat_skipped_call(
    *,
    stream_callback: Optional[StreamCallback],
    tool_records: list[ToolExecutionRecord],
    messages: list[dict[str, Any]],
    registry: ToolRegistry,
    skipped: Any,
    reason: str,
    message: str,
) -> None:
    call_id = _tool_call_id(skipped)
    tool_name = observable_tool_name(registry, _tool_call_name(skipped))
    output = _native_not_executed_tool_result(reason)
    tool_records.append(
        ToolExecutionRecord(
            tool=tool_name,
            arguments={},
            result=output,
            tool_call_id=call_id,
            executed=False,
            synthetic=True,
        )
    )
    messages.append(
        {
            "role": "tool",
            "tool_call_id": call_id,
            "content": output,
        }
    )
    await _emit_native_not_executed_tool(
        stream_callback,
        tool=tool_name,
        call_id=call_id,
        output=output,
        reason=reason,
        message=message,
    )


async def _record_native_responses_skipped_call(
    *,
    stream_callback: Optional[StreamCallback],
    tool_records: list[ToolExecutionRecord],
    input_items: list[dict[str, Any]],
    stateless_input_items: list[dict[str, Any]],
    chat_messages: list[dict[str, Any]],
    registry: ToolRegistry,
    skipped: Any,
    reason: str,
    message: str,
) -> None:
    call_id = _responses_call_id(skipped)
    tool_name = observable_tool_name(registry, _responses_call_name(skipped))
    output = _native_not_executed_tool_result(reason)
    input_item = {
        "type": "function_call_output",
        "call_id": call_id,
        "output": output,
    }
    input_items.append(input_item)
    stateless_input_items.append(dict(input_item))
    chat_messages.append(
        {
            "role": "tool",
            "tool_call_id": call_id,
            "content": output,
        }
    )
    tool_records.append(
        ToolExecutionRecord(
            tool=tool_name,
            arguments={},
            result=output,
            tool_call_id=call_id,
            executed=False,
            synthetic=True,
        )
    )
    await _emit_native_not_executed_tool(
        stream_callback,
        tool=tool_name,
        call_id=call_id,
        output=output,
        reason=reason,
        message=message,
    )


def _observable_tool_arguments(
    registry: ToolRegistry,
    tool_name: str,
    arguments: Any,
) -> dict[str, Any]:
    """Return only arguments accepted by the canonical tool contract.

    Provider/model arguments are untrusted. Tool events and audit records must
    not publish unknown keys which RegistryToolRouter will reject, and
    compatibility aliases such as Docs ``project_id`` must be represented by
    their canonical key.
    """

    try:
        definition = registry.get(str(tool_name or ""))
    except Exception:
        definition = None
    if definition is None:
        return {}
    return _observable_arguments_for_definition(definition, arguments)


def _observable_arguments_for_definition(
    definition: ToolDefinition | None,
    arguments: Any,
) -> dict[str, Any]:
    """Normalize one trusted definition for provider/audit observations."""

    if definition is None:
        return {}
    normalizer = getattr(definition, "normalize_arguments", None)
    if not callable(normalizer):
        return {}
    try:
        normalized = normalizer(
            arguments if isinstance(arguments, dict) else {}
        )
    except Exception:
        # Observation must never leak the rejected raw arguments or interfere
        # with the router's authoritative failure result.
        return {}
    normalized = dict(normalized or {})
    # Hidden arguments are trusted wrapper inputs (for example a bound Story
    # conversation id), not provider-visible or audit-visible fields.
    for name in getattr(definition, "hidden_argument_names", ()) or ():
        normalized.pop(str(name), None)
    if str(getattr(definition, "name", "") or "").rsplit(".", 1)[-1].casefold() == "bm25_search":
        return {}
    return normalized



async def _begin_provider_request_without_blocking_loop(run_budget: Any, payload: dict[str, Any]) -> None:
    """Keep synchronous reservation I/O off the async provider/HTTP event loop.

    The existing ledger owns its lock, limits and lease fence. to_thread copies
    ContextVars, and the sender still waits for admission before any API call.
    """
    if run_budget is not None and not await asyncio.to_thread(run_budget.begin_provider_request, payload):
        failure = run_budget.failure
        if failure is not None:
            raise AgentRunBudgetStop(failure)


class AgentTurnRunner:
    """Run a single AoiTalk agent turn with OpenAI-compatible chat completions."""

    def __init__(
        self,
        *,
        client: AsyncOpenAI,
        provider_label: str = "openai",
        max_tool_rounds: int | None = None,
        max_tool_result_chars: int = 12000,
        config: Any | None = None,
        privacy_gateway: OutboundPrivacyGateway | None = None,
        session_id: str | None = None,
        user_id: str | None = None,
    ) -> None:
        self.client = client
        self.provider_label = provider_label
        self.max_tool_rounds = _resolve_max_tool_rounds(max_tool_rounds, config)
        self._default_tool_rounds = max_tool_rounds is None
        self.max_tool_result_chars = max_tool_result_chars
        self.config = config
        self.privacy_gateway = privacy_gateway or OutboundPrivacyGateway(
            config,
            session_id=session_id,
            user_id=user_id,
        )
        self.conversation_state_mode = "stateless"
        self.provider_state = ProviderState()
        self.prompt_cache_key: str | None = None
        self.prompt_cache_retention: str | None = None
        # reasoning summary を要求するか。非対応モデルで弾かれた時だけ False へ落とす。
        self.reasoning_summary_enabled = True
        self.context_budget = None
        # Keep the historical eager resolution for configured/probed local
        # runtimes, then refresh it with the actual AgentDefinition model at
        # turn start.  The refresh is essential for exact OpenAI registry
        # entries (the runner itself is constructed before an agent is chosen).
        self._refresh_context_budget(None)

    def _configured_max_output_tokens(self) -> int | None:
        """Read the native request's configured output-token limit."""

        if self.config is None:
            return None
        value: Any = None
        if hasattr(self.config, "get"):
            try:
                value = self.config.get("runtime.target_max_output_tokens", None)
            except Exception:  # noqa: BLE001
                value = None
        if value is None or not value:
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        # Match the existing request builder's ``max(1, int(value))``
        # semantics exactly, including a truthy negative setting.
        return max(1, parsed)

    def _snapshot_response_tokens(
        self,
        request_kwargs: dict[str, Any] | None = None,
    ) -> int | None:
        """Return the output limit actually requested on the native wire.

        ``ContextBudget.response_tokens`` is intentionally a conservative
        prompt-budget reserve (historically capped at 4096).  The native
        request builder forwards its max-output field as configured, so
        snapshots inspect the already-built request and report that actual
        reservation without changing existing prompt-budget or wire semantics.
        """

        if isinstance(request_kwargs, dict):
            for key in ("max_output_tokens", "max_completion_tokens", "max_tokens"):
                if key not in request_kwargs:
                    continue
                try:
                    return max(1, int(request_kwargs[key]))
                except (TypeError, ValueError, OverflowError):
                    break
        configured = self._configured_max_output_tokens()
        if configured is not None:
            return configured
        return self.context_budget.response_tokens if self.context_budget else None

    def _refresh_context_budget(self, model_name: str | None) -> None:
        """Resolve the active budget for the selected model.

        ``fallback`` is a conservative internal budget, not a claim about an
        OpenAI model's maximum.  Keep it out of snapshots so unknown OpenAI
        IDs continue to report an unknown window.
        """

        try:
            resolved_budget = resolve_context_budget(
                config=self.config,
                provider_key=self.provider_label,
                base_url=str(getattr(self.client, "base_url", "") or ""),
                model_name=model_name,
                api_key=getattr(self.client, "api_key", None),
                requested_max_tokens=self._configured_max_output_tokens(),
            )
            self.context_budget = (
                resolved_budget
                if resolved_budget.source != "fallback"
                else None
            )
        except Exception:
            self.context_budget = None

    def _within_turn_context_shaper(self, label: str) -> WithinTurnContextShaper:
        """Create the per-turn outgoing-context shaper from config and budget."""

        budget_chars = (
            getattr(self.context_budget, "message_budget_chars", None)
            if self.context_budget is not None
            else None
        )
        try:
            return WithinTurnContextShaper.from_config(
                self.config,
                message_budget_chars=budget_chars,
                label=label,
            )
        except Exception:  # noqa: BLE001 - shaping must never block a turn
            logger.warning("within-turn context shaper unavailable", exc_info=True)
            return WithinTurnContextShaper(enabled=False, label=label)

    def _model_egress_descriptor(
        self,
        *,
        transport: str,
        model: str | None = None,
    ) -> EgressDescriptor:
        """Describe a native provider request for the privacy transaction.

        ``OutboundPrivacyGateway.execute`` owns the protect/review/send
        transaction.  Keeping descriptor construction here means every
        native round (including tool-loop continuations and retries) carries
        the same auditable provider identity and destination.
        """

        base_url = str(getattr(self.client, "base_url", "") or "")
        return EgressDescriptor(
            action="model.generate",
            transport=transport,
            destination=base_url,
            provider=str(self.provider_label or ""),
            model=str(model or ""),
        )

    @staticmethod
    def _safe_transport_causes(error: BaseException) -> list[dict[str, Any]]:
        known = {
            "APIConnectionError", "APITimeoutError", "ReadError", "WriteError",
            "ConnectError", "CloseError", "RemoteProtocolError", "LocalProtocolError",
            "ReadTimeout", "WriteTimeout", "ConnectTimeout", "PoolTimeout",
            "ConnectionError", "ConnectionResetError", "ConnectionAbortedError",
            "BrokenPipeError", "TimeoutError", "OSError", "SSLError",
        }
        result, seen = [], set()
        current: BaseException | None = error
        while current is not None and id(current) not in seen and len(result) < 4:
            seen.add(id(current))
            name = type(current).__name__
            entry: dict[str, Any] = {"type": name if name in known else "OtherError"}
            for key in ("errno", "winerror"):
                number = getattr(current, key, None)
                if type(number) is int and -(2**31) <= number < 2**31:
                    entry[key] = number
            result.append(entry)
            current = current.__cause__
        return result

    @staticmethod
    def _connection_establishment_cause(error: BaseException) -> BaseException | None:
        """Return an HTTPX connect failure, if the cause chain proves one."""

        try:
            import httpx
        except Exception:
            return None
        current = error.__cause__
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if type(current) in {httpx.ConnectError, httpx.ConnectTimeout}:
                return current
            # A different concrete HTTPX transport failure is the operative
            # stage; do not reinterpret an inner cause as a connect proof.
            if isinstance(current, httpx.RequestError):
                return None
            current = current.__cause__
        return None

    @staticmethod
    def _response_read_failure_cause(error: BaseException) -> BaseException | None:
        """Return the HTTPX failure when the connection dropped before a full response."""

        try:
            import httpx
        except Exception:
            return None
        current = error.__cause__
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if type(current) in {httpx.ReadError, httpx.RemoteProtocolError}:
                return current
            if isinstance(current, httpx.RequestError):
                return None
            current = current.__cause__
        return None

    def _stream_deadlines(self) -> tuple[float, float]:
        from .provider_rate_governor import is_loopback_endpoint

        if is_loopback_endpoint(getattr(self.client, "base_url", "")):
            return 0.0, 0.0
        return (
            _resolve_stream_timeout(
                self.config, "llm.stream_first_chunk_timeout_seconds",
                STREAM_FIRST_CHUNK_TIMEOUT_SECONDS),
            _resolve_stream_timeout(
                self.config, "llm.stream_idle_timeout_seconds",
                STREAM_IDLE_TIMEOUT_SECONDS),
        )

    def _single_attempt_client(self) -> Any:
        """Client whose SDK never retries a governed endpoint on its own.

        SDK retries would multiply the governor's physical-attempt bound and
        skip the privacy gateway and request budget.
        """
        from .provider_rate_governor import is_loopback_endpoint

        from .frozen_candidate_transport import current_frozen_transport

        client = self.client
        with_options = getattr(client, "with_options", None)
        if callable(with_options) and (
            current_frozen_transport() is not None
            or not is_loopback_endpoint(getattr(client, "base_url", ""))
        ):
            single_attempt = with_options(max_retries=OPENAI_SDK_MAX_RETRIES)
            try:
                single_attempt._aoitalk_httpx_transport_retries = getattr(
                    client, "_aoitalk_httpx_transport_retries", None
                )
            except Exception:
                pass
            return single_attempt
        return client

    def _responses_tool_followup_streaming_enabled(self) -> bool:
        """Read the opt-out for streaming Responses follow-ups after tools."""

        setting_key = "runtime.openai_tool_followup_streaming_enabled"
        value: Any = True
        if isinstance(self.config, Mapping):
            if setting_key in self.config:
                value = self.config[setting_key]
            else:
                nested: Any = self.config
                for part in setting_key.split("."):
                    if not isinstance(nested, Mapping) or part not in nested:
                        nested = None
                        break
                    nested = nested[part]
                if nested is not None:
                    value = nested
        getter = getattr(self.config, "get", None)
        if callable(getter) and value is True:
            try:
                value = getter(setting_key, True)
            except Exception:
                value = True
        if type(value) is bool:
            return value
        if type(value) is int and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"false", "off", "no", "0"}:
                return False
            if normalized in {"true", "on", "yes", "1"}:
                return True
        return True

    def _should_stream_responses_tool_followup(self, base_url: Any) -> bool:
        """Restrict the opt-in to official, non-loopback OpenAI Responses."""

        if str(self.provider_label or "").strip().casefold() != "openai":
            return False
        if not self._responses_tool_followup_streaming_enabled():
            return False
        from .provider_rate_governor import is_loopback_endpoint

        endpoint = str(base_url or "")
        if is_loopback_endpoint(endpoint):
            return False
        try:
            parsed = urlsplit(endpoint)
        except ValueError:
            return False
        return (
            parsed.scheme.casefold() == "https"
            and (parsed.hostname or "").casefold() == "api.openai.com"
        )

    @staticmethod
    def _responses_stream_bytes_received(stream: Any) -> int:
        """Read HTTPX's raw download counter from the pinned SDK stream."""

        try:
            raw_stream = getattr(stream, "_raw_stream", None)
            response = getattr(raw_stream, "response", None)
            received = getattr(response, "num_bytes_downloaded", 0)
            if type(received) is int and received >= 0:
                return received
        except Exception:
            pass
        return 0

    @staticmethod
    def _safe_responses_stream_event_type(event: Any) -> str | None:
        raw = getattr(event, "type", None)
        if not isinstance(raw, str):
            return None
        value = raw[:80]
        if not value or any(
            not (character.isascii() and (character.isalnum() or character in "._-"))
            for character in value
        ):
            return "unknown"
        return value

    async def _stream_responses_tool_followup(
        self,
        request_kwargs: dict[str, Any],
        *,
        stream_callback: StreamCallback | None,
        model: str,
        round_index: int,
    ) -> Any:
        """Buffer one streamed tool follow-up into the SDK's Response object.

        The SDK's stream wrapper assembles ``response.completed`` (including
        usage) into a ParsedResponse consumed by the existing native pipeline.
        Its HTTPX response counter records body bytes without retaining body
        text or exposing exception messages.
        """

        started_at = time.monotonic()
        response_stream: Any = None
        events_received = 0
        last_event_type: str | None = None
        completed = False
        protocol_incomplete = False
        terminal_response: Any = None
        pending_text = ""

        async def emit_text(text: str, *, final: bool = False) -> None:
            # Keep a possible alias prefix until the next delta so aliases split
            # across provider events are restored before reaching the user.
            nonlocal pending_text
            pending_text += text
            aliases = tuple(getattr(self.privacy_gateway, "_alias_to_raw", {}))
            retained = 0
            if not final:
                for alias in aliases:
                    for size in range(1, min(len(alias) - 1, len(pending_text)) + 1):
                        if pending_text.endswith(alias[:size]):
                            retained = max(retained, size)
            ready = pending_text[:-retained] if retained else pending_text
            pending_text = pending_text[-retained:] if retained else ""
            if ready:
                restored = str(self.privacy_gateway.restore_aliases(ready))
                await _emit(stream_callback, "stream_token", {"content": restored})
        from .agent_run_budget import output_usage_client
        client = output_usage_client(self._single_attempt_client(), get_agent_run_budget(self, config=self.config))
        try:
            async with client.responses.stream(**request_kwargs) as response_stream:
                first_timeout, idle_timeout = self._stream_deadlines()
                async for event in _stream_with_deadlines(
                        response_stream, first_timeout=first_timeout, idle_timeout=idle_timeout):
                    events_received += 1
                    event_type = self._safe_responses_stream_event_type(event)
                    last_event_type = event_type
                    if event_type == "response.output_text.delta":
                        delta = getattr(event, "delta", "")
                        if isinstance(delta, str) and delta:
                            await emit_text(delta)
                    if event_type == "response.completed":
                        completed = True
                    elif event_type in {"response.incomplete", "response.failed"}:
                        terminal_response = getattr(event, "response", None)

                await emit_text("", final=True)
                if not completed and terminal_response is not None:
                    result = terminal_response
                else:
                    protocol_incomplete = not completed
                    result = await response_stream.get_final_response()
            await emit_timing_event(
                stream_callback,
                "generation_transport",
                "stream_end",
                model=model,
                round=round_index,
                bytes_received=self._responses_stream_bytes_received(response_stream),
                events_received=events_received,
                last_event_type=last_event_type or "none",
            )
            return result
        except Exception as error:
            if not protocol_incomplete and not isinstance(
                error, (APIConnectionError, httpx.RequestError)
            ):
                raise
            connect_cause = self._connection_establishment_cause(error)
            details = {
                "bytes_received": self._responses_stream_bytes_received(response_stream),
                "events_received": events_received,
                "last_event_type": last_event_type or "none",
                "elapsed_ms": max(0, int((time.monotonic() - started_at) * 1000)),
                "retry_eligible": False,
                "retry_proof": "connect_failure" if connect_cause is not None else "unproved",
                "request_sent": False if connect_cause is not None else None,
                "cause_chain": self._safe_transport_causes(error),
            }
            try:
                await emit_timing_event(
                    stream_callback,
                    "generation_transport",
                    "error",
                    model=model,
                    round=round_index,
                    **details,
                )
            except Exception:
                # Diagnostics must not replace the transport exception.
                pass
            raise

    async def _execute_model_request(
        self, payload: dict[str, Any], *, allow_connection_retry: bool = True,
        transport_failure_callback: Any = None,
        response_replay_safe: Any = None,
        **options: Any,
    ) -> Any:
        """Retry a request whose response never arrived, at most once.

        A connection-establishment failure proves nothing was sent.  A dropped
        read is unproved, but a model request has no side effect of its own:
        tools only run after a complete response, so sending it again can cost
        tokens and cannot repeat a tool.  One short network drop must not end
        the Run, even after earlier tools in the same turn.
        """
        from .openai_admission import credential_identity as openai_credential_identity
        from .generation_budget import current_generation_budget
        from .agent_run_budget import get_agent_run_budget, is_http_429_error
        from .provider_rate_governor import (
            GOVERNOR, MAX_PHYSICAL_ATTEMPTS, budget_exhausted_after_429, governor_key,
            is_loopback_endpoint, should_retry_429,
        )

        from .frozen_candidate_transport import (
            classify_frozen_transport_failure, current_frozen_transport, quota_failure_code,
        )

        frozen_attempt = current_frozen_transport()
        first_frozen_request = frozen_attempt is not None and frozen_attempt.requests == 0
        if frozen_attempt is not None:
            frozen_attempt.requests += 1

        def frozen_failure(error: BaseException, *, proven_single_transport: bool = False):
            if frozen_attempt.chat and first_frozen_request and not frozen_attempt.side_effect_started:
                # Ordinary complimentary Chat routes also reject exhausted
                # allowances before send. Keep their fallback retry-safe.
                from ..services.agent_route_fallback_policy import complimentary_sol_preflight_failure
                if not callable(response_replay_safe) or response_replay_safe():
                    preflight = complimentary_sol_preflight_failure(error)
                    if preflight is not None:
                        return preflight
            return classify_frozen_transport_failure(
                error, first_request=first_frozen_request,
                proven_single_transport=proven_single_transport, chat=frozen_attempt.chat,
                replay_safe=not frozen_attempt.side_effect_started,
            )

        identity = openai_credential_identity(self.client, self.config)
        base_url = str(getattr(self.client, "base_url", "") or "")
        key = governor_key(self.provider_label, base_url, options.get("model"), identity.get("api_key_sha256"))
        governed = not is_loopback_endpoint(base_url)

        def checkpoint() -> float | None:
            budget = current_generation_budget.get()
            return budget.checkpoint() if budget is not None else None

        image_attempt_state = options.pop('_image_cost_attempt_state', None)
        original_sender = options.get("sender") or options.get("send")
        attribution_consumer_id = options.pop("provider_key_consumer_id", None)
        attribution_identity = getattr(
            self.client, "_aoitalk_provider_key_identity", None
        )
        attribution_consumer_id = (
            attribution_consumer_id
            or getattr(self.client, "_aoitalk_provider_key_consumer_id", None)
            or "base_model:openai"
        )
        attempt_state: dict[str, Any] = {}
        request_sends = [0]  # sends of THIS request so far: a send after the first is a re-send (observation only)
        run_budget = get_agent_run_budget(self, config=self.config)

        def settle_failed_attempt(error: BaseException, *, rejected_without_usage: bool = False) -> None:
            if run_budget is None:
                return
            cause = error
            seen = set()
            rejected = False
            while cause is not None and id(cause) not in seen:
                seen.add(id(cause))
                quota_rejection = bool(quota_failure_code(cause))
                # edition:personal begin free-team
                quota_rejection = quota_rejection or (
                    type(cause).__name__ == "FreeTeamUnavailableError"
                    and str(cause).startswith("openai_provider_blocked:"))
                # edition:personal end free-team
                if quota_rejection:
                    rejected = True
                    break
                cause = cause.__cause__
            if rejected:
                request_count_before = attempt_state.get("budget_request_count_before")
                if (attempt_state.get("entered") and isinstance(request_count_before, int)
                        and run_budget.request_count > request_count_before):
                    reservation_key = image_attempt_state.get('reservation_key') if isinstance(image_attempt_state, dict) else None
                    run_budget.record_provider_response(
                        {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_micros": 0},
                        cost_reservation_key=reservation_key,
                    )
                    if isinstance(image_attempt_state, dict):
                        image_attempt_state['begun'] = False
                return
            if isinstance(image_attempt_state, dict) and image_attempt_state.get('begun'):
                image_attempt_state['begun'] = False
                if image_attempt_state.get('sent'):
                    run_budget.mark_provider_usage_unknown()
                else:
                    run_budget.abort_provider_request()
                return
            request_count_before = attempt_state.get("budget_request_count_before")
            if (
                not isinstance(request_count_before, int)
                or run_budget.request_count <= request_count_before
            ):
                return
            if rejected_without_usage or is_http_429_error(error):
                run_budget.record_provider_response({"total_tokens": 0})
            else:
                run_budget.mark_token_usage_unavailable()

        if callable(original_sender):
            async def guarded_sender(final_payload: Any) -> Any:
                checkpoint()
                lease = await GOVERNOR.acquire_async(key, checkpoint) if governed else None
                try:
                    attempt_state["entered"] = True
                    attempt_state["started"] = time.monotonic()
                    observe_attempt_started(resend=request_sends[0] > 0)
                    request_sends[0] += 1
                    if attribution_identity is not None:
                        from ..services.provider_key_attribution_service import (
                            call_with_provider_key_attribution,
                        )

                        response = await call_with_provider_key_attribution(
                            lambda: original_sender(final_payload),
                            identity=attribution_identity,
                            consumer_id=attribution_consumer_id,
                        )
                    else:
                        sent = original_sender(final_payload)
                        response = await sent if inspect.isawaitable(sent) else sent
                    attempt_state["response_returned"] = True
                    return response
                finally:
                    observe_attempt_finished(returned=bool(attempt_state.get("response_returned")))
                    if lease is not None:
                        lease.release()

            options = {k: v for k, v in options.items() if k not in {"sender", "send"}}
            options["sender"] = guarded_sender

        physical = 0
        connection_retried = False
        prior_429: BaseException | None = None
        while True:
            checkpoint()
            physical += 1
            attempt_state.clear()
            if isinstance(image_attempt_state, dict):
                image_attempt_state.clear()
            attempt_state["budget_request_count_before"] = (
                run_budget.request_count if run_budget is not None else 0
            )
            attempt_started = time.monotonic()
            try:
                if governed:
                    cooldown_started = time.monotonic()
                    try:
                        await GOVERNOR.wait_cooldown_async(key, checkpoint)
                    finally:
                        # also a wait that is cancelled or fails: the time already waited is on record
                        observe_cooldown_waited(time.monotonic() - cooldown_started)
                attempt_client = self._single_attempt_client()
                attempt_state["sdk_max_retries"] = getattr(
                    attempt_client, "max_retries", None
                )
                attempt_state["httpx_transport_retries"] = getattr(
                    attempt_client, "_aoitalk_httpx_transport_retries", None
                )
                single_attempt_client = (
                    attempt_client
                    if str(self.provider_label or "").lower() == "openai"
                    else None
                )
                counter = getattr(getattr(getattr(single_attempt_client, "responses", None), "input_tokens", None), "count", None)
                counter_options = {"input_counter": counter} if callable(counter) else {}
                response = await self.privacy_gateway.execute(payload, **options, **counter_options,
                    credential_identity=identity,
                    sdk_max_retries=getattr(single_attempt_client, "max_retries", None),
                    httpx_transport_retries=getattr(
                        single_attempt_client, "_aoitalk_httpx_transport_retries", None
                    ))
                if frozen_attempt is not None:
                    frozen_attempt.response_completed = True
                return response
            except APIConnectionError as error:
                cause = error.__cause__
                connect_cause = self._connection_establishment_cause(error)
                read_failure = self._response_read_failure_cause(error) is not None
                sdk_single_attempt = (
                    type(attempt_state.get("sdk_max_retries")) is int
                    and attempt_state.get("sdk_max_retries") == OPENAI_SDK_MAX_RETRIES
                )
                retry_contract = (
                    sdk_single_attempt
                    and type(attempt_state.get("httpx_transport_retries")) is int
                    and attempt_state.get("httpx_transport_retries") == 0
                )
                retry = (
                    (
                        (read_failure and sdk_single_attempt)
                        or (
                            allow_connection_retry
                            and connect_cause is not None
                            and retry_contract
                        )
                    )
                    and not attempt_state.get("response_returned", False)
                    and frozen_attempt is None
                    and not connection_retried
                    and physical < MAX_PHYSICAL_ATTEMPTS
                )
                settle_failed_attempt(
                    error,
                    rejected_without_usage=(
                        (retry and (run_budget is None or run_budget.output_token_limit is None))
                        or (
                            connect_cause is not None
                            and retry_contract
                            and not attempt_state.get("response_returned", False)
                        )
                    ),
                )
                connection_retried = connection_retried or retry
                logger.warning(
                    "Native model transport failed: provider=%s model=%s "
                    "exception_type=%s cause_type=%s retry=%s",
                    self.provider_label,
                    options.get("model", ""),
                    type(error).__name__,
                    type(cause).__name__ if cause is not None else "none",
                    retry,
                )
                details = {
                    "physical_attempt": physical,
                    "cause_chain": self._safe_transport_causes(error),
                    "elapsed_ms": max(0, int((time.monotonic() - attempt_state.get("started", attempt_started)) * 1000)),
                    "retry_eligible": retry,
                    "retry_proof": (
                        "connect_failure"
                        if connect_cause is not None and retry_contract
                        else "read_failure"
                        if read_failure and sdk_single_attempt
                        else "unproved"
                    ),
                    "request_sent": False if connect_cause is not None and retry_contract else None,
                    "response_bytes": 0 if connect_cause is not None and retry_contract else None,
                    "retry_contract": retry_contract,
                    "response_returned": bool(attempt_state.get("response_returned")),
                }
                if callable(transport_failure_callback):
                    await transport_failure_callback(details)
                if not retry:
                    if frozen_attempt is not None:
                        failure = frozen_failure(error, proven_single_transport=retry_contract)
                        if failure is not None:
                            raise failure from error
                    raise
                remaining = checkpoint()
                if remaining is not None and remaining <= 0.5:
                    raise
                await asyncio.sleep(0.5)
                checkpoint()
            except Exception as error:
                quota_code = quota_failure_code(error)
                if quota_code and not isinstance(error, APIStatusError) and str(self.provider_label or "").casefold() == "openai":
                    from ..services.openai_provider_circuit import trip_openai_provider_circuit
                    trip_openai_provider_circuit(self.config, {"http_status": 200, "code": quota_code})
                if callable(response_replay_safe) and not response_replay_safe():
                    error._aoitalk_output_already_emitted = True
                observe_http_429(error)  # every 429 that arrives, retried or not (observation only)
                # Temporary 429 only: raised by the handshake, so no response
                # output exists. The shared cooldown is waited at the loop top.
                if budget_exhausted_after_429(error, prior_429):
                    raise prior_429 from None
                if isinstance(error, AgentRunBudgetStop):
                    raise
                settle_failed_attempt(error)
                if frozen_attempt is not None:
                    failure = frozen_failure(error)
                    if (failure is not None and failure.code == "quota_exhausted"
                            and callable(response_replay_safe) and not response_replay_safe()):
                        failure = None
                    if failure is not None:
                        raise failure from error
                    raise
                if not (governed and should_retry_429(error, physical, key, checkpoint)):
                    raise
                prior_429 = error
                logger.warning(
                    "Native model request rate limited: provider=%s model=%s attempt=%d; retrying",
                    self.provider_label, options.get("model", ""), physical,
                )
            except BaseException as error:
                settle_failed_attempt(error)
                raise

    async def run(
        self,
        agent: AgentDefinition,
        user_input: str | list[dict[str, Any]],
        *,
        stream_callback: Optional[StreamCallback] = None,
        tools_provider: Callable[[AgentDefinition], Iterable[ToolDefinition]] | None = None,
        tool_free: bool = False,
        tool_result_completion_check: Callable[[ToolExecutionRecord], str | None] | None = None,
        cloud_advisor_origin: Any | None = None,
        cloud_advisor_assessment: Any | None = None,
    ) -> NativeRunResult:
        """Run one turn, optionally resolving tools before each model round.

        ``load_tool_pack`` changes the effective tool set during a turn.  A
        caller that owns the session (the normal ``AgentLLMClient`` path)
        can provide a resolver so the next model request receives the newly
        loaded function schemas.  Direct callers retain the historical static
        ``agent.tools`` behavior when no resolver is supplied.  ``tool_free``
        is an explicit verifier boundary that suppresses both sources and
        permits only the initial model request.
        """
        # Help is a trusted, Guide-only controller turn.  Enforce the
        # stateless boundary here as a final guard for direct native callers
        # as well as the normal AgentLLMClient path, then restore the ordinary
        # provider state even when transport or tool execution fails.
        isolated_state: tuple[Any, Any, Any, Any, Any] | None = None
        isolated_privacy_gateway: OutboundPrivacyGateway | None = None
        isolated_privacy_gateway_previous: OutboundPrivacyGateway | None = None
        from ..services.turn_context import (
            AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
            get_turn_context,
        )

        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        effective_agent = (
            replace(
                agent,
                instructions=AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
            )
            if suppress_automatic_context
            else agent
        )
        if suppress_automatic_context:
            isolated_state = (
                self.conversation_state_mode,
                self.provider_state,
                self.prompt_cache_key,
                self.prompt_cache_retention,
                self.reasoning_summary_enabled,
            )
            self.conversation_state_mode = "stateless"
            self.provider_state = ProviderState(mode="stateless")
            self.prompt_cache_key = None
            self.prompt_cache_retention = None
            # Direct AgentTurnRunner callers do not pass through TerminalMode's
            # provider snapshot.  Give the controller turn a fresh alias scope
            # so a prior ordinary request can never restore an old secret-shaped
            # marker in the Guide answer.  Restore the exact gateway object on
            # every exit, including transport/tool failures.
            isolated_privacy_gateway_previous = self.privacy_gateway
            try:
                turn = get_turn_context()
                isolated_privacy_gateway = OutboundPrivacyGateway(
                    self.config,
                    session_id=(
                        str(getattr(turn, "session_id", None) or "")
                        or str(getattr(isolated_privacy_gateway_previous, "session_id", "") or "")
                    ),
                    user_id=(
                        str(getattr(turn, "user_id", None) or "")
                        or str(getattr(isolated_privacy_gateway_previous, "user_id", "") or "")
                    ),
                    session_context={},
                    project_metadata={},
                )
                self.privacy_gateway = isolated_privacy_gateway
            except Exception as exc:
                # A Help turn must never fall back to the ordinary gateway.  A
                # construction failure would otherwise re-enable aliases or
                # outbound policy inherited from the preceding user turn.
                raise RuntimeError(
                    "AoiTalk Help isolated privacy gateway is unavailable"
                ) from exc

        timing_id_token = begin_timing_id()
        try:
            # AgentTurnRunner is created before the per-turn AgentDefinition is
            # assembled.  Resolve again here so the official model registry sees
            # the model that will actually be sent over the wire.
            self._refresh_context_budget(effective_agent.model)
            # Bind the parent-owned Cloud Advisor metadata only for the duration of
            # this native turn.  The default scope is Main-agent + empty semantic
            # assessment, so existing callers remain unchanged and automatic mode
            # cannot escalate from input length/regexes/model-controlled flags.
            with cloud_advisor_parent_scope(
                origin=cloud_advisor_origin,
                assessment=cloud_advisor_assessment,
            ):
                return await self._run_core(
                    effective_agent,
                    user_input,
                    stream_callback=stream_callback,
                    tools_provider=tools_provider,
                    tool_free=tool_free,
                    tool_result_completion_check=tool_result_completion_check,
                )
        finally:
            _NATIVE_TIMING_ID.reset(timing_id_token)
            if isolated_privacy_gateway is not None:
                self.privacy_gateway = isolated_privacy_gateway_previous
            if isolated_state is not None:
                (
                    self.conversation_state_mode,
                    self.provider_state,
                    self.prompt_cache_key,
                    self.prompt_cache_retention,
                    self.reasoning_summary_enabled,
                ) = isolated_state

    async def _run_core(
        self,
        agent: AgentDefinition,
        user_input: str | list[dict[str, Any]],
        *,
        stream_callback: Optional[StreamCallback] = None,
        tools_provider: Callable[[AgentDefinition], Iterable[ToolDefinition]] | None = None,
        tool_free: bool = False,
        tool_result_completion_check: Callable[[ToolExecutionRecord], str | None] | None = None,
    ) -> NativeRunResult:
        # local_only changes the execution deployment, not just the payload.
        # Resolve the configured privacy sidecar explicitly and fail closed
        # when no trusted local model is available; never fall back to cloud.
        current_base_url = str(getattr(self.client, "base_url", "") or "")
        if (
            self.privacy_gateway.mode == "local_only"
            and self.privacy_gateway.provider_class(
                self.provider_label, current_base_url
            )
            != "local"
        ):
            return await self._run_local_only(
                agent,
                user_input,
                stream_callback=stream_callback,
                tools_provider=tools_provider,
                tool_free=tool_free,
                tool_result_completion_check=tool_result_completion_check,
            )
        # The verified image cost contract is for Chat Completions; other
        # official OpenAI turns continue using Responses as before.
        from .image_budget import current_image_price

        if self.provider_label == "openai" and current_image_price() is None:
            return await self._run_core_responses(
                agent,
                user_input,
                stream_callback=stream_callback,
                tools_provider=tools_provider,
                tool_free=tool_free,
                tool_result_completion_check=tool_result_completion_check,
            )
        return await self._run_core_chat(
            agent,
            user_input,
            stream_callback=stream_callback,
            tools_provider=tools_provider,
            tool_free=tool_free,
            tool_result_completion_check=tool_result_completion_check,
        )

    async def _run_core_chat(
        self,
        agent: AgentDefinition,
        user_input: str | list[dict[str, Any]],
        *,
        stream_callback: Optional[StreamCallback] = None,
        tools_provider: Callable[[AgentDefinition], Iterable[ToolDefinition]] | None = None,
        tool_free: bool = False,
        tool_result_completion_check: Callable[[ToolExecutionRecord], str | None] | None = None,
    ) -> NativeRunResult:
        await _emit(stream_callback, "stream_start", {"message": "応答を生成しています"})
        suppress_automatic_context = _help_turn_is_isolated()

        seed_messages = (
            _prompt_messages_for_isolated_help(user_input)
            if suppress_automatic_context
            else _prompt_messages_or_user(user_input)
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": agent.instructions or ""},
            *seed_messages,
        ]
        plain_user_input = prompt_text(
            seed_messages[-1].get("content") if seed_messages else ""
        ) if suppress_automatic_context else prompt_text(user_input)
        tool_records: list[ToolExecutionRecord] = []
        usage_records: list[dict[str, int]] = []
        context_snapshots: list[dict[str, Any]] = []
        active_tools = _resolve_runtime_tools(
            agent,
            tools_provider,
            tool_free=tool_free,
        )
        tools_payload = _tool_specs(active_tools)
        requested_tool_choice = _normalize_tool_choice(
            agent.model_settings.tool_choice,
            has_tools=bool(tools_payload),
        )
        current_tool_choice = requested_tool_choice
        final_output = ""
        completion_ack: str | None = None
        failure_breaker = _new_native_turn_failure_breaker(self.config)
        no_progress_guard = (
            current_tool_no_progress_guard() or ToolNoProgressGuard()
        )
        hard_stop = False
        authoritative_task_complete = False
        terminal_generation_failure: GenerationFailure | None = None
        terminal_reason = ""
        terminal_status_message = ""
        context_shaper = self._within_turn_context_shaper("native.chat")

        max_tool_rounds = self._turn_tool_rounds(tool_free)
        visible_chat_text = False
        for round_index in range(max_tool_rounds + 1):
            # A tool call can load a deferred pack.  Resolve the effective
            # registry and schemas again before the next provider request so
            # the newly loaded tools are callable as native functions.
            if round_index:
                active_tools = _resolve_runtime_tools(
                    agent,
                    tools_provider,
                    tool_free=tool_free,
                )
                tools_payload = _tool_specs(active_tools)
                if authoritative_task_complete:
                    active_tools = []
                    tools_payload = []
                    current_tool_choice = None
            approved_directive = (
                None
                if tool_free or suppress_automatic_context
                else get_approved_action_directive()
            )
            while approved_directive is not None:
                existing_receipt = await get_approved_action_receipt(
                    approved_directive
                )
                if existing_receipt is None:
                    break
                receipt_output = str(existing_receipt.get("result") or "")
                receipt_arguments = dict(existing_receipt.get("arguments") or {})
                receipt_definition = next(
                    (
                        tool
                        for tool in active_tools
                        if tool.name == approved_directive.tool
                    ),
                    None,
                )
                observed_receipt_arguments = _observable_arguments_for_definition(
                    receipt_definition,
                    receipt_arguments,
                )
                provider_call_id = approved_directive.call_id
                messages.extend(
                    [
                        {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": provider_call_id,
                                    "type": "function",
                                    "function": {
                                        "name": approved_directive.tool,
                                        "arguments": json.dumps(
                                            observed_receipt_arguments,
                                            ensure_ascii=False,
                                            sort_keys=True,
                                        ),
                                    },
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": provider_call_id,
                            "content": receipt_output,
                        },
                    ]
                )
                tool_records.append(
                    ToolExecutionRecord(
                        tool=approved_directive.tool,
                        arguments=observed_receipt_arguments,
                        result=receipt_output,
                        tool_call_id=approved_directive.call_id,
                    )
                )
                await accept_approved_action_receipt(
                    approved_directive,
                    existing_receipt,
                )
                approved_directive = (
                    None
                    if suppress_automatic_context
                    else get_approved_action_directive()
                )

            planning_state = (
                None
                if suppress_automatic_context
                else get_current_planning_run_state()
            )
            if planning_state is not None and planning_state.phase == PlanningRunPhase.COMPLETED:
                active_tools = []
                tools_payload = []
                current_tool_choice = None
            elif approved_directive is not None:
                approved_tools = [
                    tool for tool in active_tools if tool.name == approved_directive.tool
                ]
                if len(approved_tools) != 1:
                    await fail_approved_action(
                        approved_directive,
                        reason="approved_action_tool_unavailable",
                    )
                active_tools = approved_tools
                tools_payload = _tool_specs(active_tools)
                current_tool_choice = "required"
            if round_index == 0:
                validate_final = getattr(tools_provider, "_validate_final_tools", None)
                if callable(validate_final):
                    validate_final(active_tools)
            tool_registry = ToolRegistry()
            for tool in active_tools:
                tool_registry.register(tool)
            tool_router = RegistryToolRouter(
                tool_registry,
                run_budget=get_agent_run_budget(self, config=self.config),
                log_prefix=f"NativeAgentTurnRunner:{agent.name}",
                config=self.config,
                # A delegated specialist runs inside the parent task's
                # contextvar scope.  Pass its own request explicitly so the
                # root user's role-routing words (for example
                # ``Docs操作エージェント``) do not leak into the child and
                # block the specialist's direct Docs tools.
                user_input=plain_user_input,
                failure_breaker=failure_breaker,
                no_progress_guard=no_progress_guard,
                # Actual route identity from the AgentLLMClient, never a model guess.
                provider_label=self.provider_label,
            )
            # ``messages`` stays the canonical turn transcript; only the
            # outgoing copy has older tool results deterministically reduced.
            kwargs = self._build_completion_kwargs(
                agent=agent,
                messages=context_shaper.shape_chat_messages(
                    messages,
                    reserved_chars=tools_payload_chars(tools_payload),
                ),
                tools_payload=tools_payload,
                tool_choice=current_tool_choice,
            )
            observed_messages = kwargs.get("messages", [])
            excluded_texts = list(
                getattr(self, "snapshot_excluded_texts", []) or []
            )
            if not excluded_texts:
                excluded_texts = [
                    getattr(self, "snapshot_rendered_bundle", "")
                ]
            for excluded_text in excluded_texts:
                observed_messages = without_text_from_last_role(
                    observed_messages,
                    excluded_text,
                    role="user",
                )
            request_snapshot = None
            try:
                request_snapshot = snapshot(
                    provider=self.provider_label,
                    model=agent.model,
                    components=[
                        *message_components(observed_messages),
                        *list(getattr(self, "snapshot_bundle_components", []) or []),
                        *list(getattr(self, "snapshot_dynamic_components", []) or []),
                        *tool_components(kwargs.get("tools", []), source="chat.completions tools payload"),
                    ],
                    request_index=len(context_snapshots),
                    request_kind="chat.completions",
                    context_window_tokens=self.context_budget.context_window_tokens if self.context_budget else None,
                    response_tokens=self._snapshot_response_tokens(kwargs),
                    window_source=self.context_budget.source if self.context_budget else None,
                )
                context_snapshots.append(request_snapshot)
            except Exception:
                logger.warning(
                    "chat.completions context observation failed; continuing",
                    exc_info=True,
                )
            base_url = str(getattr(self.client, "base_url", "") or "")
            descriptor = self._model_egress_descriptor(
                transport="openai.chat.completions",
                model=agent.model,
            )
            generation_started_at = time.monotonic()
            first_token_at: float | None = None
            await emit_timing_event(
                stream_callback,
                "generation",
                "start",
                model=agent.model,
                round=round_index,
                tool_count=len(tools_payload),
                **_timing_request_stats(kwargs.get("messages")),
            )

            image_cost_reservation = None
            image_attempt_state: dict[str, bool] = {}
            streamed_chat_text = False
            async def send_chat_request(outbound_kwargs: dict[str, Any]) -> Any:
                if self.provider_label == "openrouter":
                    outbound_kwargs = dict(outbound_kwargs)
                    outbound_kwargs["extra_body"] = enforce_openrouter_zero_price(outbound_kwargs.get("extra_body"), self.config, outbound_kwargs.get("model"))
                nonlocal image_cost_reservation, streamed_chat_text, visible_chat_text
                from .generation_budget import record_bounded_model_request
                record_bounded_model_request(outbound_kwargs)
                run_budget = get_agent_run_budget(self, config=self.config)
                await _begin_provider_request_without_blocking_loop(run_budget, outbound_kwargs)
                from .image_budget import current_image_cost_limit, current_image_price, quote_image_cost_micros

                image_limit = current_image_cost_limit()
                if image_limit is not None:
                    if run_budget is not None:
                        image_attempt_state['begun'] = True
                    from .openai_admission import image_cost_exceeded, request_budget_estimate
                    if run_budget is None or image_limit <= 0:
                        raise image_cost_exceeded()
                    estimate = request_budget_estimate(outbound_kwargs)
                    quote = quote_image_cost_micros(
                        current_image_price(), input_tokens=int(estimate['input_tokens']),
                        output_tokens=int(estimate['output_tokens']),
                    )
                    run_budget.tighten(cost_limit_micros=image_limit)
                    reservation_key = f"image-provider:{uuid.uuid4().hex}"
                    remaining = run_budget.reserve_delegation_cost_micros(reservation_key, quote)
                    if remaining is None:
                        raise image_cost_exceeded()
                    image_cost_reservation = (run_budget, reservation_key)
                    image_attempt_state['reservation_key'] = reservation_key
                # The sender is intentionally nested inside the gateway
                # transaction.  It can therefore receive only the final
                # reviewed payload and cannot accidentally send ``kwargs``
                # captured before redaction.
                if image_limit is not None:
                    image_attempt_state['sent'] = True
                from .agent_run_budget import output_usage_client
                client = output_usage_client(self._single_attempt_client(), run_budget)
                create_method = client.chat.completions.create
                if stream_callback is not None and image_limit is None and callable(create_method):
                    pending = ""
                    first_delta = True

                    async def emit_delta(text: str, *, final: bool = False) -> None:
                        nonlocal pending, first_delta, streamed_chat_text, visible_chat_text, first_token_at
                        pending += text
                        retained = 0
                        if not final:
                            for alias in getattr(self.privacy_gateway, "_alias_to_raw", {}):
                                for size in range(1, min(len(alias) - 1, len(pending)) + 1):
                                    if pending.endswith(alias[:size]):
                                        retained = max(retained, size)
                        ready = pending[:-retained] if retained else pending
                        if ready and first_token_at is None:
                            first_token_at = time.monotonic()
                        pending = pending[-retained:] if retained else ""
                        if ready:
                            if first_delta and visible_chat_text:
                                await _emit(stream_callback, "stream_start", {
                                    "status": "provider_continuation",
                                    "message": "応答を更新しています",
                                })
                            first_delta = False
                            streamed_chat_text = True
                            visible_chat_text = True
                            await _emit(stream_callback, "stream_token", {
                                "content": str(self.privacy_gateway.restore_aliases(ready)),
                            })

                    # The SDK's higher-level stream() requires strict function
                    # schemas. Raw create(stream=True) supports ordinary tools.
                    from openai.lib.streaming.chat._completions import ChatCompletionStreamState

                    stream_kwargs = {**outbound_kwargs, "stream": True,
                                     "stream_options": {"include_usage": True}}
                    header_timeout, _ = self._stream_deadlines()

                    async def open_stream() -> Any:
                        # Bound the wait for response headers too; the SDK
                        # default would otherwise hang for 600 seconds.
                        if header_timeout <= 0:
                            return await create_method(**stream_kwargs)
                        try:
                            return await asyncio.wait_for(
                                create_method(**stream_kwargs), header_timeout + 30)
                        except (asyncio.TimeoutError, TimeoutError) as exc:
                            raise StreamIdleTimeoutError(
                                "provider stream timed out waiting for response headers "
                                f"({header_timeout + 30:.0f}s)"
                            ) from exc

                    try:
                        response_stream = await open_stream()
                    except Exception as exc:
                        message = str(exc).lower()
                        if not (_bad_request_status(exc) and "stream_options" in message
                                and any(hint in message for hint in
                                        ("unsupported", "not supported", "unknown", "unrecognized"))):
                            raise
                        stream_kwargs.pop("stream_options")
                        response_stream = await open_stream()
                    # Some provider adapters ignore the streaming flag and
                    # return a completed response instead of an iterator.
                    if not hasattr(response_stream, "__aiter__"):
                        return response_stream
                    state = ChatCompletionStreamState()
                    # The SDK concatenates every string field of each delta.
                    # Providers that repeat ``role`` or a tool call's id / name
                    # in every chunk would otherwise yield ``assistantassistant``
                    # and an unusable tool call on the next request.
                    stream_normalizer = ChatStreamNormalizer()
                    wire_usage = None
                    first_timeout, idle_timeout = self._stream_deadlines()
                    try:
                        async for chunk in _stream_with_deadlines(
                                response_stream, first_timeout=first_timeout, idle_timeout=idle_timeout):
                            if chunk.usage is not None:
                                wire_usage = chunk.usage
                            for choice in chunk.choices:
                                delta = getattr(choice.delta, "content", None)
                                if isinstance(delta, str) and delta:
                                    await emit_delta(delta)
                            stream_normalizer.normalize_chunk(chunk)
                            state.handle_chunk(chunk)
                    finally:
                        await response_stream.close()
                    await emit_delta("", final=True)
                    try:
                        completion = state.get_final_completion()
                    except (LengthFinishReasonError, ContentFilterFinishReasonError):
                        # The SDK parser treats terminal truncation as an exception;
                        # our terminal normalizer needs the accumulated response.
                        completion = state.current_completion_snapshot
                    # SDK parsing recreates usage and drops request-local proof
                    # attributes. Preserve the verified wire receipt itself.
                    if wire_usage is not None:
                        completion.usage = wire_usage
                    return completion
                return await client.chat.completions.create(**outbound_kwargs)

            async def record_transport_failure(details: dict[str, Any]) -> None:
                await emit_timing_event(
                    stream_callback, "generation_transport", "error",
                    model=agent.model, round=round_index, **details,
                )

            try:
                response = await self._execute_model_request(
                    kwargs,
                    allow_connection_retry=not bool(tool_records),
                    transport_failure_callback=record_transport_failure,
                    provider=self.provider_label,
                    descriptor=descriptor,
                    sender=send_chat_request,
                    base_url=base_url,
                    source_kind="model_request",
                    model=agent.model,
                    _image_cost_attempt_state=image_attempt_state,
                )
            except Exception as error:
                if isinstance(error, AgentRunBudgetStop):
                    failure = budget_failure_generation_failure(error.failure)
                    await _emit(
                        stream_callback,
                        "stream_end",
                        {"content": failure.user_message if failure else ""},
                    )
                    return NativeRunResult(
                        final_output=failure.user_message if failure else "",
                        messages=list(messages),
                        tool_calls=list(tool_records),
                        usage_records=list(usage_records),
                        context_snapshots=list(context_snapshots),
                        generation_failure=failure,
                        stopped_reason=error.failure.code,
                    )
                await emit_timing_event(
                    stream_callback,
                    "generation",
                    "error",
                    started_at=generation_started_at,
                    model=agent.model,
                    round=round_index,
                    tool_count=len(tools_payload),
                    error_code=type(error).__name__,
                    **_timing_request_stats(kwargs.get("messages")),
                )
                if not tool_records and not usage_records:
                    raise
                classified = classify_generation_error(
                    error, provider=self.provider_label
                )
                user_message = (
                    classified.user_message
                    if classified.kind != GenerationErrorKind.UNKNOWN
                    else "モデルの応答が正常に完了しなかったため、自動処理を停止しました。途中の結果と保存状態を確認してください。"
                )
                failure = replace(
                    classified,
                    user_message=user_message,
                    interruption_reason=_bounded_interruption_reason(error),
                )
                provider_terminal = interrupted_terminal("chat.completions")
                await _emit(
                    stream_callback, "stream_end",
                    {"content": "", "provider_terminal": provider_terminal},
                )
                return NativeRunResult(
                    final_output="",
                    messages=list(messages),
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    provider_terminal=provider_terminal,
                    provider_failure=extract_provider_failure(error),
                )
            run_budget = get_agent_run_budget(self, config=self.config)
            usage = _normalized_usage(
                getattr(response, "usage", None),
                provider=self.provider_label,
                resolved_model=getattr(response, "model", None),
                require_wire_proof=run_budget is not None and run_budget.output_token_limit is not None,
            )
            from .image_budget import current_image_price, normalize_openai_image_response

            image_price = current_image_price()
            if image_price is not None:
                # The verified image receipt carries the actual price through
                # the native OpenAI collector to the existing Run ledger.
                image_usage = normalize_openai_image_response(response, image_price)
                usage = {**(usage or {}), **image_usage} if image_usage is not None else None
            run_budget = get_agent_run_budget(self, config=self.config)
            budget_failure = (
                run_budget.record_provider_response(
                    usage,
                    **({'cost_reservation_key': image_cost_reservation[1]}
                       if image_cost_reservation is not None else {}),
                )
                if run_budget is not None
                else None
            )
            if usage:
                usage["duration_ms"] = max(
                    0, int((time.monotonic() - generation_started_at) * 1000))
                if first_token_at is not None:
                    usage["ttft_ms"] = max(
                        0, int((first_token_at - generation_started_at) * 1000))
                usage_records.append(usage)
                if request_snapshot is not None:
                    context_snapshots[-1] = reconcile_snapshot(
                        request_snapshot,
                        usage.get("input_tokens"),
                    )
            if budget_failure is not None:
                failure = budget_failure_generation_failure(budget_failure)
                message = response.choices[0].message
                calls = list(getattr(message, "tool_calls", None) or [])
                if calls and run_budget is not None:
                    run_budget.count_unexecuted_tool_calls(len(calls))
                terminal_content = failure.user_message if failure else ""
                await _emit(
                    stream_callback,
                    "stream_end",
                    {"content": terminal_content},
                )
                return NativeRunResult(
                    final_output=terminal_content,
                    messages=list(messages),
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    stopped_reason=budget_failure.code,
                )
            await emit_timing_event(
                stream_callback,
                "generation",
                "end",
                started_at=generation_started_at,
                model=agent.model,
                round=round_index,
                tool_count=len(tools_payload),
                input_tokens=usage.get("input_tokens") if usage else None,
                output_tokens=usage.get("output_tokens") if usage else None,
                **_timing_request_stats(kwargs.get("messages")),
            )
            provider_terminal = normalize_chat_terminal(response)
            observe_terminal(
                finish_reason=provider_terminal.get("finish_reason"),
                usage=usage,
                model=getattr(response, "model", None),
            )
            choice = response.choices[0]
            message = choice.message
            if provider_terminal["state"] == "continuation" and not getattr(message, "tool_calls", None):
                provider_terminal = protocol_error_terminal(
                    provider_terminal, reason="missing_tool_calls"
                )
            if provider_terminal["state"] in FAILED_TERMINAL_STATES:
                content = str(self.privacy_gateway.restore_aliases(
                    str(getattr(message, "content", "") or "")
                ))
                failure = classify_generation_error(
                    ModelOutputIncompleteError(
                        provider_terminal.get("protocol_error")
                        or provider_terminal["finish_reason"]
                        or provider_terminal["state"],
                        transport="chat.completions",
                    )
                )
                failure = replace(
                    failure,
                    user_message="モデルの応答が正常に完了しなかったため、自動処理を停止しました。途中の結果と保存状態を確認してください。",
                )
                await _emit(
                    stream_callback, "stream_end",
                    {"content": content, "provider_terminal": provider_terminal},
                )
                return NativeRunResult(
                    final_output=content,
                    messages=[*messages, _assistant_message_payload(message, registry=tool_registry)],
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    provider_terminal=provider_terminal,
                )
            thinking_text = thinking_text_from_message(message)
            if thinking_text:
                await _emit(
                    stream_callback,
                    "thinking",
                    {"text": thinking_text, "kind": "raw", "round": round_index},
                )
            content = str(getattr(message, "content", "") or "")
            final_output = content
            tool_calls = list(getattr(message, "tool_calls", None) or [])
            assistant_payload = _assistant_message_payload(
                message,
                registry=tool_registry,
            )

            if tool_free and tool_calls:
                run_budget = get_agent_run_budget(self, config=self.config)
                if run_budget is not None:
                    overflow = False
                    for _ in tool_calls:
                        if not run_budget.record_tool_call():
                            overflow = True
                    if overflow:
                        failure = budget_failure_generation_failure(
                            run_budget.failure
                        )
                        terminal_content = failure.user_message if failure else ""
                        return NativeRunResult(
                            final_output=terminal_content,
                            messages=list(messages),
                            tool_calls=list(tool_records),
                            usage_records=list(usage_records),
                            context_snapshots=list(context_snapshots),
                            generation_failure=failure,
                            stopped_reason=(
                                run_budget.failure.code
                                if run_budget.failure
                                else "run_budget_exceeded:tool_calls"
                            ),
                        )

            if tool_free and tool_calls:
                content = str(self.privacy_gateway.restore_aliases(content))
                failure = classify_generation_error(
                    ModelOutputIncompleteError(
                        "tool_call_in_tool_free_run",
                        transport="chat.completions",
                    )
                )
                terminal = protocol_error_terminal(
                    provider_terminal,
                    reason="review_tool_calls",
                )
                await _emit(
                    stream_callback,
                    "stream_end",
                    {"content": content, "provider_terminal": terminal},
                )
                return NativeRunResult(
                    final_output=content,
                    messages=[*messages, assistant_payload],
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    provider_terminal=terminal,
                )

            if approved_directive is not None:
                if not tool_calls:
                    await fail_approved_action(
                        approved_directive,
                        reason="approved_action_plain_final_rejected",
                    )
                if len(tool_calls) != 1:
                    await fail_approved_action(
                        approved_directive,
                        reason="approved_action_multiple_calls_rejected",
                    )

            if not tool_calls:
                if not content.strip():
                    failure = _empty_response_failure(
                        transport="chat.completions",
                        response=response,
                        choice=choice,
                        finish_reason=getattr(choice, "finish_reason", None),
                    )
                    partial_result = NativeRunResult(
                        final_output="",
                        messages=[*messages, assistant_payload],
                        tool_calls=list(tool_records),
                        usage_records=list(usage_records),
                        context_snapshots=list(context_snapshots),
                        generation_failure=failure,
                        provider_terminal=provider_terminal,
                    )
                    await _emit(
                        stream_callback, "stream_end",
                        {"content": "", "provider_terminal": provider_terminal},
                    )
                    return partial_result
                if content:
                    content = str(self.privacy_gateway.restore_aliases(content))
                    if not streamed_chat_text:
                        if visible_chat_text:
                            await _emit(stream_callback, "stream_start", {
                                "status": "provider_continuation", "message": "応答を更新しています",
                            })
                        await _emit(stream_callback, "stream_token", {"content": content})
                        visible_chat_text = True
                await _emit(
                    stream_callback, "stream_end",
                    {"content": content, "provider_terminal": provider_terminal},
                )
                result = NativeRunResult(
                    final_output=content,
                    messages=[
                        *messages,
                        assistant_payload,
                    ],
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    provider_terminal=provider_terminal,
                )
                return result

            messages.append(assistant_payload)
            if content:
                # ツール呼び出しを伴うラウンドの通常テキストは途中経過として配信する。
                # 最終ラウンドは stream_token 側で配信するためここでは発行しない。
                await _emit(
                    stream_callback,
                    "assistant_text",
                    {"text": content, "round": round_index},
                )
            for tool_call_index, tool_call in enumerate(tool_calls):
                tool_name = _tool_call_name(tool_call)
                observable_name = observable_tool_name(tool_registry, tool_name)
                provider_call_id = _tool_call_id(tool_call)
                run_budget = get_agent_run_budget(self, config=self.config)
                if run_budget is not None and not run_budget.record_tool_call():
                    run_budget.count_unexecuted_tool_calls(
                        len(tool_calls) - tool_call_index - 1
                    )
                    budget_failure = run_budget.failure
                    failure = budget_failure_generation_failure(budget_failure)
                    terminal_content = failure.user_message if failure else ""
                    await _emit(
                        stream_callback,
                        "tool_end",
                        {
                            "tool": "run_budget_exceeded",
                            "tool_call_id": "run_budget_exceeded_tool_calls",
                            "tool_args": {},
                            "tool_result": {
                                "tool": "run_budget_exceeded",
                                "tool_call_id": "run_budget_exceeded_tool_calls",
                                "arguments": {},
                                "output": json.dumps(
                                    {
                                        "success": False,
                                        "error_code": (
                                            budget_failure.code
                                            if budget_failure
                                            else "run_budget_exceeded:tool_calls"
                                        ),
                                        "budget_exceeded": (
                                            budget_failure.to_dict()
                                            if budget_failure
                                            else {}
                                        ),
                                    },
                                    ensure_ascii=False,
                                    sort_keys=True,
                                ),
                                "error": (
                                    budget_failure.code
                                    if budget_failure
                                    else "run_budget_exceeded:tool_calls"
                                ),
                                "success": False,
                                "executed": False,
                                "synthetic": True,
                            },
                            "message": "Run全体のツール呼び出し上限に達しました",
                            "executed": False,
                            "synthetic": True,
                        },
                    )
                    await _emit(
                        stream_callback,
                        "stream_end",
                        {"content": terminal_content},
                    )
                    return NativeRunResult(
                        final_output=terminal_content,
                        messages=list(messages),
                        tool_calls=list(tool_records),
                        usage_records=list(usage_records),
                        context_snapshots=list(context_snapshots),
                        generation_failure=failure,
                        stopped_reason=(
                            budget_failure.code
                            if budget_failure
                            else "run_budget_exceeded:tool_calls"
                        ),
                    )
                call_id = (
                    approved_directive.call_id
                    if approved_directive is not None
                    else provider_call_id
                )
                args, parse_error = _tool_call_arguments(tool_call)
                if not parse_error and approved_directive is not None:
                    args = self.privacy_gateway.restore_tool_arguments(
                        args,
                        tool_name=tool_name,
                    )
                if approved_directive is not None:
                    if parse_error:
                        await fail_approved_action(
                            approved_directive,
                            reason="approved_action_arguments_invalid",
                            detail=parse_error,
                        )
                    try:
                        args = bind_approved_action_call(
                            approved_directive,
                            tool_name=tool_name,
                            proposed_arguments=args,
                        )
                    except PlanningInteractionTerminated as exc:
                        await fail_approved_action(
                            approved_directive,
                            reason=exc.reason,
                        )
                event_args = (
                    {}
                    if parse_error
                    else _observable_tool_arguments(
                        tool_registry, tool_name, args
                    )
                )
                await _emit(
                    stream_callback,
                    "tool_start",
                    {
                        "tool": observable_name,
                        "tool_args": event_args,
                        "operation_id": call_id,
                        "tool_call_id": call_id,
                        "message": f"{observable_name} を実行しています",
                    },
                )
                tool_started_at = time.monotonic()
                await emit_timing_event(
                    stream_callback,
                    "tool",
                    "start",
                    tool=observable_name,
                    tool_call_id=call_id,
                    round=round_index,
                )
                execution_success = False
                execution_error = parse_error or ""
                audit_args = dict(event_args)
                tool_ui_message = ""
                tool_generation_failure: GenerationFailure | None = None
                tool_turn_terminal = False
                tool_executed = False
                tool_synthetic = False
                tool_argument_rejection: dict[str, str] = {}
                tool_authority_denial: dict[str, Any] = {}
                tool_error_code = ""
                tool_outcome = ""
                tool_system_failure: bool | None = None
                if parse_error:
                    result_text = f"Error: invalid JSON arguments: {parse_error}"
                    tool_error_code = "invalid_json"
                    if no_progress_guard is not None:
                        tool_generation_failure = no_progress_guard.observe_failure(
                            tool_name=observable_name,
                            arguments={},
                            error_code="invalid_json",
                        )
                elif _simple_task_unexpected_mutation_execution_blocked(
                    plain_user_input,
                    tool_name,
                    tool_records,
                ):
                    hard_stop = True
                    result_text = json.dumps(
                        {
                            "success": False,
                            "error_code": "unexpected_task_mutation",
                            "error": (
                                "simple task creation permits only duplicate search "
                                "followed by create_task"
                            ),
                        },
                        ensure_ascii=False,
                    )
                    execution_error = "unexpected_task_mutation"
                    tool_error_code = "unexpected_task_mutation"
                else:
                    if approved_directive is None:
                        args = self.privacy_gateway.restore_tool_arguments(
                            args,
                            tool_name=tool_name,
                        )
                    tool_result = await tool_router.execute_async(
                        UnifiedToolCall(
                            tool=tool_name,
                            arguments=args,
                            call_id=call_id,
                        )
                    )
                    result_text = tool_result.model_output
                    execution_success = tool_result.success
                    execution_error = tool_result.error or ""
                    tool_generation_failure = tool_result.generation_failure
                    tool_ui_message = tool_result.status_message
                    tool_turn_terminal = tool_result.turn_terminal
                    tool_executed = tool_result.executed
                    tool_synthetic = tool_result.synthetic
                    tool_error_code = str(getattr(tool_result, "error_code", "") or "")
                    if not execution_success and tool_error_code == "unexpected_tool_error":
                        tool_error_code = "tool_execution_failed"
                    tool_outcome = str(getattr(tool_result, "outcome", "") or "")
                    raw_sf = getattr(tool_result, "system_failure", None)
                    tool_system_failure = raw_sf if isinstance(raw_sf, bool) else None
                    tool_argument_rejection = safe_argument_rejection(
                        getattr(tool_result, "tool_end_argument_rejection", None)
                    )
                    tool_authority_denial = tool_result.tool_end_authority_denial
                    if tool_turn_terminal:
                        terminal_reason = tool_result.terminal_reason
                        terminal_status_message = tool_result.status_message
                    if run_budget is not None:
                        run_budget.record_tool_outcome(
                            observable_name,
                            bool(execution_success),
                            result=tool_result,
                        )
                        circuit_failure = run_budget.failure
                        if (
                            getattr(circuit_failure, "kind", "")
                            == "tool_failure_circuit_open"
                        ):
                            if tool_generation_failure is None:
                                tool_generation_failure = (
                                    budget_failure_generation_failure(
                                        circuit_failure
                                    )
                                )
                            terminal_reason = "tool_failure_circuit_open"
                            terminal_status_message = (
                                tool_generation_failure.user_message
                                if tool_generation_failure is not None
                                else "ツールの連続失敗を検出したため停止しました"
                            )
                    audit_args = _observable_tool_arguments(
                        tool_registry,
                        tool_name,
                        tool_result.call.arguments,
                    )

                model_payload = model_tool_result_payload(
                    tool_name=observable_name,
                    output=result_text,
                    user_input=plain_user_input,
                    max_chars=self.max_tool_result_chars,
                    config=self.config,
                    legacy_clip=_clip_text,
                )
                stagnation_notice, stagnation_failure = _observe_read_stagnation(
                    observable_name,
                    audit_args,
                    tool_executed,
                    execution_success,
                    result_text,
                )
                if stagnation_notice:
                    model_payload = replace(
                        model_payload,
                        text=f"{model_payload.text}\n\n{stagnation_notice}",
                    )
                if tool_generation_failure is None:
                    tool_generation_failure = stagnation_failure
                tool_records.append(
                    ToolExecutionRecord(
                        tool=observable_name,
                        arguments=dict(audit_args),
                        result=result_text,
                        tool_call_id=call_id,
                        executed=tool_executed,
                        synthetic=tool_synthetic,
                        argument_rejection=tool_argument_rejection or None,
                        error_code=tool_error_code,
                        outcome=tool_outcome,
                        system_failure=tool_system_failure,
                    )
                )
                if tool_name == "create_task" and _simple_task_request_is_explicit(
                    plain_user_input
                ):
                    if (
                        simple_task_mutation_completion_state(
                            plain_user_input,
                            tool_records,
                        )
                        is SimpleTaskMutationCompletionState.COMPLETE
                    ):
                        authoritative_task_complete = True
                    else:
                        # A create that did not produce an authoritative
                        # receipt is terminal for this native attempt.  Do
                        # not retry a potentially committed mutation and risk
                        # a duplicate row; the outer controller will surface
                        # the fail-closed result.
                        hard_stop = True
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": provider_call_id,
                        "content": model_payload.text,
                    }
                )
                await _emit(
                    stream_callback,
                    "tool_end",
                    {
                        "tool": observable_name,
                        "tool_args": audit_args,
                        "operation_id": call_id,
                        "tool_call_id": call_id,
                        "tool_result": {
                            "tool": observable_name,
                            "arguments": audit_args,
                            "output": result_text,
                            "error": None if execution_success else (execution_error or result_text),
                            "success": bool(execution_success),
                            "executed": bool(tool_executed),
                            "synthetic": bool(tool_synthetic),
                            "mutation_confirmed": bool(
                                approved_directive is not None and execution_success
                            ),
                            "tool_call_id": call_id,
                            **(
                                {"authority_denial": tool_authority_denial}
                                if tool_authority_denial
                                else {}
                            ),
                            **(
                                {"argument_rejection": tool_argument_rejection}
                                if tool_argument_rejection
                                else {}
                            ),
                            **(
                                {"error_code": tool_error_code}
                                if tool_error_code
                                else {}
                            ),
                            **(
                                {"outcome": tool_outcome}
                                if tool_outcome
                                else {}
                            ),
                            **(
                                {"system_failure": False}
                                if tool_system_failure is False
                                and (not execution_success or tool_outcome)
                                else {}
                            ),
                        },
                        "message": tool_ui_message
                        or (
                            "ツール実行が完了しました"
                            if execution_success
                            else "ツール実行に失敗しました"
                        ),
                        "executed": bool(tool_executed),
                        "synthetic": bool(tool_synthetic),
                    },
                )
                await emit_timing_event(
                    stream_callback,
                    "tool",
                    "end",
                    started_at=tool_started_at,
                    tool=observable_name,
                    tool_call_id=call_id,
                    round=round_index,
                    success=execution_success,
                    error_code=tool_error_code or execution_error or None,
                )
                if tool_generation_failure is not None or tool_turn_terminal:
                    # The breaker owns this terminal decision. Preserve every
                    # provider call ID in the same batch as a synthetic receipt
                    # without executing or retrying the remaining calls.
                    terminal_generation_failure = tool_generation_failure
                    if not terminal_reason:
                        terminal_reason = (
                            tool_generation_failure.kind
                            if tool_generation_failure is not None
                            else "tool_terminal"
                        )
                    if not terminal_status_message:
                        terminal_status_message = (
                            tool_generation_failure.user_message
                            if tool_generation_failure is not None
                            else tool_ui_message
                            or "ツール実行を停止しました"
                        )
                    skip_reason = _native_terminal_skip_reason(terminal_reason)
                    if run_budget is not None:
                        run_budget.count_unexecuted_tool_calls(
                            len(tool_calls) - tool_call_index - 1
                        )
                    for skipped in tool_calls[tool_call_index + 1 :]:
                        skipped_id = _tool_call_id(skipped)
                        skipped_name = observable_tool_name(
                            tool_registry,
                            _tool_call_name(skipped),
                        )
                        skipped_result = _native_not_executed_tool_result(
                            skip_reason
                        )
                        tool_records.append(
                            ToolExecutionRecord(
                                tool=skipped_name,
                                arguments={},
                                result=skipped_result,
                                tool_call_id=skipped_id,
                                executed=False,
                                synthetic=True,
                            )
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": skipped_id,
                                "content": skipped_result,
                            }
                        )
                        await _emit_native_not_executed_tool(
                            stream_callback,
                            tool=skipped_name,
                            call_id=skipped_id,
                            output=skipped_result,
                            reason=skip_reason,
                            message=_native_terminal_skip_message(terminal_reason),
                        )
                    hard_stop = True
                if approved_directive is not None:
                    await persist_and_accept_approved_action_result(
                        approved_directive,
                        arguments=audit_args,
                        result=result_text,
                        success=execution_success,
                    )
                elif (
                    tool_name == "submit_plan_for_approval"
                    and (state := get_current_planning_run_state()) is not None
                    and state.phase == PlanningRunPhase.EXECUTING
                ):
                    # Provider batches are proposals, not authority.  Once an
                    # approval response activates execution, every remaining
                    # call in that same batch is acknowledged as not executed;
                    # the next provider round receives only action[0].
                    if run_budget is not None:
                        run_budget.count_unexecuted_tool_calls(
                            len(tool_calls) - tool_call_index - 1
                        )
                    for skipped in tool_calls[tool_call_index + 1 :]:
                        await _record_native_chat_skipped_call(
                            stream_callback=stream_callback,
                            tool_records=tool_records,
                            messages=messages,
                            registry=tool_registry,
                            skipped=skipped,
                            reason=_native_approved_skip_reason(),
                            message=_native_approved_skip_message(),
                        )
                    break

                if (
                    tool_result_completion_check is not None
                    and tool_executed and not tool_synthetic and execution_success
                    and not hard_stop and not terminal_reason
                    and terminal_generation_failure is None
                    and tool_generation_failure is None
                ):
                    completion_ack = tool_result_completion_check(tool_records[-1])
                    if completion_ack:
                        if run_budget is not None:
                            run_budget.count_unexecuted_tool_calls(
                                len(tool_calls) - tool_call_index - 1
                            )
                        for skipped in tool_calls[tool_call_index + 1 :]:
                            await _record_native_chat_skipped_call(
                                stream_callback=stream_callback, tool_records=tool_records,
                                messages=messages, registry=tool_registry, skipped=skipped,
                                reason="workflow_complete", message="ワークフローは受理済みです。",
                            )
                        final_output = completion_ack
                        break

                if hard_stop or authoritative_task_complete:
                    if terminal_generation_failure is not None or terminal_reason:
                        break
                    if run_budget is not None:
                        run_budget.count_unexecuted_tool_calls(
                            len(tool_calls) - tool_call_index - 1
                        )
                    for skipped in tool_calls[tool_call_index + 1 :]:
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": _tool_call_id(skipped),
                                "content": (
                                    "Not executed: the deterministic task mutation "
                                    "was already terminal (or duplicate search failed)."
                                ),
                            }
                        )
                    break

            if round_index == 0 and current_tool_choice == "required":
                current_tool_choice = "auto"
            if hard_stop or completion_ack:
                break

        if completion_ack and terminal_generation_failure is None and not terminal_reason:
            await _emit(stream_callback, "stream_token", {"content": completion_ack})
            await _emit(stream_callback, "stream_end", {"content": completion_ack})
            return NativeRunResult(
                final_output=completion_ack,
                messages=[*messages, {"role": "assistant", "content": completion_ack}],
                tool_calls=list(tool_records), usage_records=list(usage_records),
                context_snapshots=list(context_snapshots), provider_terminal=provider_terminal,
                stopped_reason="final",
            )

        if terminal_generation_failure is not None or terminal_reason:
            terminal_output = str(
                self.privacy_gateway.restore_aliases(
                    terminal_generation_failure.user_message
                    if terminal_generation_failure is not None
                    else terminal_status_message
                )
            )
            await _emit(
                stream_callback,
                "stream_token",
                {"content": terminal_output},
            )
            await _emit(
                stream_callback,
                "stream_end",
                {"content": terminal_output},
            )
            return NativeRunResult(
                final_output=terminal_output,
                messages=list(messages),
                tool_calls=list(tool_records),
                usage_records=list(usage_records),
                context_snapshots=list(context_snapshots),
                generation_failure=terminal_generation_failure,
                stopped_reason=terminal_reason,
            )

        fallback = str(
            self.privacy_gateway.restore_aliases(
                final_output or "ツール実行後の最終応答を生成できませんでした。"
            )
        )
        await _emit(stream_callback, "stream_token", {"content": fallback})
        await _emit(stream_callback, "stream_end", {"content": fallback})
        logger.warning("Native agent turn exceeded max tool rounds: %s", agent.name)
        result = NativeRunResult(
            final_output=fallback,
            messages=[
                *messages,
                {"role": "assistant", "content": fallback},
            ],
            tool_calls=list(tool_records),
            usage_records=list(usage_records),
            context_snapshots=list(context_snapshots),
            tool_rounds_exhausted=True,
        )
        return result

    async def _run_local_only(
        self,
        agent: AgentDefinition,
        user_input: str | list[dict[str, Any]],
        *,
        stream_callback: Optional[StreamCallback] = None,
        tools_provider: Callable[[AgentDefinition], Iterable[ToolDefinition]] | None = None,
        tool_free: bool = False,
        tool_result_completion_check: Callable[[ToolExecutionRecord], str | None] | None = None,
    ) -> NativeRunResult:
        settings = self.privacy_gateway.settings
        provider = settings.local_provider
        base_url = ""
        api_key = ""
        if self.config is not None and hasattr(self.config, "get"):
            base_url = str(
                self.config.get(f"{provider}.base_url", "")
                or self.config.get("sglang_base_url", "")
                or ""
            )
            api_key = str(self.config.get(f"{provider}.api_key", "") or "")
        if not base_url:
            import os as _os

            env_names = {
                "ollama": "OLLAMA_BASE_URL",
                "sglang": "SGLANG_BASE_URL",
                "openai_compatible_local": "OPENAI_COMPATIBLE_LOCAL_BASE_URL",
            }
            base_url = _os.getenv(env_names.get(provider, ""), "")
        if not base_url:
            if provider == "ollama":
                base_url = "http://127.0.0.1:11434/v1"
            elif provider == "sglang":
                base_url = "http://127.0.0.1:30000/v1"
            else:
                raise ExternalProviderBlocked(
                    "local_only requires a configured trusted local privacy model endpoint"
                )
        if (
            provider_class := self.privacy_gateway.provider_class(provider, base_url)
        ) != "local":
            raise ExternalProviderBlocked(
                f"privacy local endpoint is not trusted ({provider}: {base_url})"
            )
        model = settings.local_model
        if not model and self.config is not None and hasattr(self.config, "get"):
            model = str(self.config.get(f"{provider}.model", "") or "")
        if not model:
            raise ExternalProviderBlocked(
                "local_only requires external_model_privacy.local_model or a configured local model"
            )
        local_agent = AgentDefinition(
            name=agent.name,
            instructions=agent.instructions,
            model=model,
            tools=agent.tools,
            model_settings=agent.model_settings,
        )
        local_runner = AgentTurnRunner(
            client=create_async_openai_client(api_key=api_key, base_url=base_url),
            provider_label=provider,
            max_tool_rounds=self.max_tool_rounds,
            max_tool_result_chars=self.max_tool_result_chars,
            config=self.config,
            privacy_gateway=self.privacy_gateway,
            session_id=self.privacy_gateway.session_id,
            user_id=self.privacy_gateway.user_id,
        )
        return await local_runner.run(
            local_agent,
            user_input,
            stream_callback=stream_callback,
            tools_provider=tools_provider,
            tool_free=tool_free,
            tool_result_completion_check=tool_result_completion_check,
        )

    def _turn_tool_rounds(self, tool_free: bool) -> int:
        if tool_free:
            return 0
        if self._default_tool_rounds and self.max_tool_rounds == DEFAULT_MAX_TOOL_ROUNDS:
            return local_work_rounds(self, self.max_tool_rounds)
        return self.max_tool_rounds

    async def _run_core_responses(
        self,
        agent: AgentDefinition,
        user_input: str | list[dict[str, Any]],
        *,
        stream_callback: Optional[StreamCallback] = None,
        tools_provider: Callable[[AgentDefinition], Iterable[ToolDefinition]] | None = None,
        tool_free: bool = False,
        tool_result_completion_check: Callable[[ToolExecutionRecord], str | None] | None = None,
    ) -> NativeRunResult:
        """公式 OpenAI Responses API でエージェントターンを実行する。

        gpt-5.6-terra 系は chat.completions では function tools と reasoning_effort を
        併用できないため、function tools を使う経路はすべて Responses API に寄せる。
        会話状態はサーバー保存に依存せず、毎ラウンド input を全量送信する（store=False）。
        """
        suppress_automatic_context = _help_turn_is_isolated()
        await _emit(stream_callback, "stream_start", {"message": "応答を生成しています"})

        # Responses API へ渡す input items（毎ラウンド全量送信する状態）。
        seed_messages = (
            _prompt_messages_for_isolated_help(user_input)
            if suppress_automatic_context
            else _prompt_messages_or_user(user_input)
        )
        plain_user_input = (
            prompt_text(seed_messages[-1].get("content") if seed_messages else "")
            if suppress_automatic_context
            else prompt_text(user_input)
        )
        request_seed_messages = seed_messages
        if (
            self.conversation_state_mode == "provider-managed"
            and self.provider_state.previous_response_id
        ):
            request_seed_messages = [
                message
                for message in reversed(seed_messages)
                if message.get("role") == "user"
            ][:1]
            request_seed_messages.reverse()
        input_items: list[dict[str, Any]] = _responses_input_items(request_seed_messages)
        stateless_input_items: list[dict[str, Any]] = list(
            _responses_input_items(seed_messages)
        )
        # 外部消費用の従来 chat 形式メッセージ履歴。
        chat_messages: list[dict[str, Any]] = [
            {"role": "system", "content": agent.instructions or ""},
            *seed_messages,
        ]

        tool_records: list[ToolExecutionRecord] = []
        usage_records: list[dict[str, int]] = []
        context_snapshots: list[dict[str, Any]] = []
        active_tools = _resolve_runtime_tools(
            agent,
            tools_provider,
            tool_free=tool_free,
        )
        tools_payload = _responses_tool_specs(active_tools)
        requested_tool_choice = _normalize_tool_choice(
            agent.model_settings.tool_choice,
            has_tools=bool(tools_payload),
        )
        current_tool_choice = requested_tool_choice
        effort = getattr(agent.model_settings.reasoning, "effort", None)
        final_output = ""
        completion_ack: str | None = None
        failure_breaker = _new_native_turn_failure_breaker(self.config)
        no_progress_guard = (
            current_tool_no_progress_guard() or ToolNoProgressGuard()
        )
        hard_stop = False
        authoritative_task_complete = False
        terminal_generation_failure: GenerationFailure | None = None
        terminal_reason = ""
        terminal_status_message = ""
        context_shaper = self._within_turn_context_shaper("native.responses")

        def build_request_snapshot(
            request_kwargs: dict[str, Any],
            *,
            request_kind: str,
            include_provider_context: bool = True,
        ) -> dict[str, Any]:
            request_input = request_kwargs.get("input") or []
            snapshot_excluded_texts = list(
                getattr(self, "snapshot_excluded_texts", []) or []
            )

            injected_on_wire = any(
                text
                and last_role_contains_text(
                    request_input,
                    text,
                    role="user",
                )
                for text in snapshot_excluded_texts
            )
            observed_input = request_input
            if isinstance(request_input, list):
                excluded_texts = list(snapshot_excluded_texts)
                if not excluded_texts:
                    excluded_texts = [
                        getattr(self, "snapshot_rendered_bundle", "")
                    ]
                for excluded_text in excluded_texts:
                    observed_input = without_text_from_last_role(
                        observed_input,
                        excluded_text,
                        role="user",
                    )
            request_components = [
                component(
                    "system_instructions",
                    "System instructions",
                    request_kwargs.get("instructions"),
                    source="responses instructions",
                ),
            ]
            observed_items = (
                observed_input
                if isinstance(observed_input, list)
                else [observed_input]
            )
            user_indices = [
                index
                for index, item in enumerate(observed_items)
                if str(_responses_item_get(item, "role") or "") == "user"
            ]
            last_user_index = user_indices[-1] if user_indices else None
            for index, item in enumerate(observed_items):
                item_type = _responses_item_type(item)
                role = str(_responses_item_get(item, "role") or "")
                if item_type == "function_call_output":
                    category, label = "tool_results", "Tool results"
                elif role == "user" and index == last_user_index:
                    category, label = (
                        "current_user_message",
                        "Current user message",
                    )
                else:
                    category, label = (
                        "conversation_history",
                        "Conversation history",
                    )
                request_components.append(
                    component(
                        category,
                        label,
                        item,
                        source=f"responses input[{index}]",
                    )
                )
                if _responses_item_contains_image(item):
                    request_components.append(
                        component(
                            "attachments",
                            "添付ファイル・画像由来の入力",
                            source=f"responses input[{index}] image parts",
                            measurement="unavailable",
                            preview="画像入力（バイナリ・URLは保存しません）",
                        )
                    )
            request_components.extend(
                [
                    *(
                        list(
                            getattr(
                                self,
                                "snapshot_bundle_components",
                                [],
                            )
                            or []
                        )
                        if injected_on_wire
                        else []
                    ),
                    *(
                        list(
                            getattr(
                                self,
                                "snapshot_dynamic_components",
                                [],
                            )
                            or []
                        )
                        if injected_on_wire
                        else []
                    ),
                    *tool_components(
                        request_kwargs.get("tools", []),
                        source="responses tools payload",
                    ),
                ]
            )
            if (
                include_provider_context
                and "previous_response_id" in request_kwargs
            ):
                request_components.append(
                    component(
                        "provider_managed",
                        "Provider-managed context",
                        source="responses encrypted reasoning",
                        measurement="unavailable",
                        preview="暗号化されたreasoning itemの詳細は取得不能",
                    )
                )
            return snapshot(
                provider=self.provider_label,
                model=agent.model,
                components=request_components,
                request_index=len(context_snapshots),
                request_kind=request_kind,
                context_window_tokens=(
                    self.context_budget.context_window_tokens
                    if self.context_budget
                    else None
                ),
                response_tokens=self._snapshot_response_tokens(request_kwargs),
                window_source=self.context_budget.source if self.context_budget else None,
            )

        def safe_build_request_snapshot(
            request_kwargs: dict[str, Any],
            **options: Any,
        ) -> dict[str, Any] | None:
            try:
                return build_request_snapshot(request_kwargs, **options)
            except Exception:
                logger.warning(
                    "responses context observation failed; continuing",
                    exc_info=True,
                )
                return None

        streamed_text = False
        visible_streamed_text = False

        async def create_response(request_kwargs: dict[str, Any]) -> Any:
            """Responses API を呼ぶ。summary 非対応モデルだけ 1 回だけ外して再試行する。"""
            nonlocal streamed_text
            streamed_text = False
            base_url = str(getattr(self.client, "base_url", "") or "")
            descriptor = self._model_egress_descriptor(
                transport="openai.responses",
                model=agent.model,
            )

            async def send_response_request(outbound_kwargs: dict[str, Any]) -> Any:
                from .generation_budget import record_bounded_model_request
                record_bounded_model_request(outbound_kwargs)
                run_budget = get_agent_run_budget(self, config=self.config)
                await _begin_provider_request_without_blocking_loop(run_budget, outbound_kwargs)
                # Keep the provider sender inside the privacy transaction so
                # approval/redaction is applied to the exact request sent.
                if (tool_records or stream_callback is not None) and self._should_stream_responses_tool_followup(
                    base_url
                ):
                    first_delta = True

                    async def forward_stream(kind: str, payload: dict[str, Any]) -> None:
                        nonlocal streamed_text, visible_streamed_text, first_delta, first_token_at
                        if kind == "stream_token":
                            if first_token_at is None:
                                first_token_at = time.monotonic()
                            if first_delta and visible_streamed_text:
                                await _emit(stream_callback, "stream_start", {
                                    "status": "provider_continuation",
                                    "message": "応答を更新しています",
                                })
                            first_delta = False
                            streamed_text = True
                            visible_streamed_text = True
                        await _emit(stream_callback, kind, payload)

                    response = await self._stream_responses_tool_followup(
                        outbound_kwargs,
                        stream_callback=forward_stream,
                        model=agent.model,
                        round_index=round_index,
                    )
                else:
                    from .agent_run_budget import output_usage_client
                    client = output_usage_client(self._single_attempt_client(), run_budget)
                    response = await client.responses.create(**outbound_kwargs)
                if _responses_item_get(response, "status") == "failed":
                    from .frozen_candidate_transport import ResponseFailureError, quota_failure_code
                    error = ResponseFailureError(_responses_item_get(response, "error"))
                    quota_code = quota_failure_code(error)
                    if quota_code:
                        from .frozen_candidate_transport import current_frozen_transport
                        attempt = current_frozen_transport()
                        if str(self.provider_label or "").casefold() == "openai":
                            from ..services.openai_provider_circuit import trip_openai_provider_circuit
                            trip_openai_provider_circuit(self.config, {"http_status": 200, "code": quota_code})
                        if attempt is not None and attempt.chat and not visible_streamed_text and not tool_records:
                            raise error
                return response

            try:
                return await self._execute_model_request(
                    request_kwargs,
                    allow_connection_retry=not bool(tool_records),
                    response_replay_safe=lambda: not visible_streamed_text and not tool_records,
                    provider=self.provider_label,
                    descriptor=descriptor,
                    sender=send_response_request,
                    base_url=base_url,
                    source_kind="model_request",
                    model=agent.model,
                )
            except Exception as exc:  # noqa: BLE001
                if not (
                    self.reasoning_summary_enabled
                    and _has_reasoning_summary(request_kwargs)
                    and _is_reasoning_summary_error(exc)
                ):
                    raise
                # 以降のラウンドでも summary を付けないようランナー単位で無効化する。
                self.reasoning_summary_enabled = False
                logger.warning(
                    "reasoning summary 非対応のため summary なしで再試行します: %s",
                    agent.model,
                )
                retry_kwargs = _without_reasoning_summary(request_kwargs)
                return await self._execute_model_request(
                    retry_kwargs,
                    allow_connection_retry=not bool(tool_records),
                    response_replay_safe=lambda: not visible_streamed_text and not tool_records,
                    provider=self.provider_label,
                    descriptor=descriptor,
                    sender=send_response_request,
                    base_url=str(getattr(self.client, "base_url", "") or ""),
                    source_kind="model_request",
                    model=agent.model,
                )

        max_tool_rounds = self._turn_tool_rounds(tool_free)
        for round_index in range(max_tool_rounds + 1):
            # See the chat-completions path above.  Keep the provider payload
            # and execution registry in lockstep with the session's current
            # deferred-pack state on every round.
            if round_index:
                active_tools = _resolve_runtime_tools(
                    agent,
                    tools_provider,
                    tool_free=tool_free,
                )
                tools_payload = _responses_tool_specs(active_tools)
                if authoritative_task_complete:
                    active_tools = []
                    tools_payload = []
                    current_tool_choice = None
            approved_directive = (
                None
                if tool_free or suppress_automatic_context
                else get_approved_action_directive()
            )
            while approved_directive is not None:
                existing_receipt = await get_approved_action_receipt(
                    approved_directive
                )
                if existing_receipt is None:
                    break
                receipt_output = str(existing_receipt.get("result") or "")
                receipt_arguments = dict(existing_receipt.get("arguments") or {})
                receipt_definition = next(
                    (
                        tool
                        for tool in active_tools
                        if tool.name == approved_directive.tool
                    ),
                    None,
                )
                observed_receipt_arguments = _observable_arguments_for_definition(
                    receipt_definition,
                    receipt_arguments,
                )
                synthetic_call = {
                    "type": "function_call",
                    "id": f"fc_{approved_directive.call_id}",
                    "call_id": approved_directive.call_id,
                    "name": approved_directive.tool,
                    "arguments": json.dumps(
                        observed_receipt_arguments,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                }
                synthetic_output = {
                    "type": "function_call_output",
                    "call_id": approved_directive.call_id,
                    "output": receipt_output,
                }
                input_items.extend([synthetic_call, synthetic_output])
                stateless_input_items.extend([synthetic_call, synthetic_output])
                chat_messages.extend(
                    [
                        {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": approved_directive.call_id,
                                    "type": "function",
                                    "function": {
                                        "name": approved_directive.tool,
                                        "arguments": synthetic_call["arguments"],
                                    },
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": approved_directive.call_id,
                            "content": receipt_output,
                        },
                    ]
                )
                tool_records.append(
                    ToolExecutionRecord(
                        tool=approved_directive.tool,
                        arguments=observed_receipt_arguments,
                        result=receipt_output,
                        tool_call_id=approved_directive.call_id,
                    )
                )
                await accept_approved_action_receipt(
                    approved_directive,
                    existing_receipt,
                )
                approved_directive = (
                    None
                    if suppress_automatic_context
                    else get_approved_action_directive()
                )

            planning_state = (
                None
                if suppress_automatic_context
                else get_current_planning_run_state()
            )
            if planning_state is not None and planning_state.phase == PlanningRunPhase.COMPLETED:
                active_tools = []
                tools_payload = []
                current_tool_choice = None
            elif approved_directive is not None:
                approved_tools = [
                    tool for tool in active_tools if tool.name == approved_directive.tool
                ]
                if len(approved_tools) != 1:
                    await fail_approved_action(
                        approved_directive,
                        reason="approved_action_tool_unavailable",
                    )
                active_tools = approved_tools
                tools_payload = _responses_tool_specs(active_tools)
                current_tool_choice = "required"
            if round_index == 0:
                validate_final = getattr(tools_provider, "_validate_final_tools", None)
                if callable(validate_final):
                    validate_final(active_tools)
            tool_registry = ToolRegistry()
            for tool in active_tools:
                tool_registry.register(tool)
            tool_router = RegistryToolRouter(
                tool_registry,
                run_budget=get_agent_run_budget(self, config=self.config),
                log_prefix=f"NativeAgentTurnRunner:{agent.name}",
                config=self.config,
                user_input=plain_user_input,
                failure_breaker=failure_breaker,
                no_progress_guard=no_progress_guard,
                # Actual route identity from the AgentLLMClient, never a model guess.
                provider_label=self.provider_label,
            )
            kwargs: dict[str, Any] = {
                "model": agent.model,
                "input": input_items,
                "instructions": agent.instructions or "",
                "store": self.conversation_state_mode == "provider-managed",
                # store=False では reasoning item を ID 参照で再送できないため、
                # encrypted_content を受け取って次ラウンドの input に含める。
                "include": ["reasoning.encrypted_content"],
            }
            if tools_payload:
                kwargs["tools"] = tools_payload
            if current_tool_choice:
                kwargs["tool_choice"] = current_tool_choice
            if effort:
                reasoning_kwargs: dict[str, Any] = {"effort": effort}
                if self.reasoning_summary_enabled:
                    # 推論サマリーを受け取り thinking イベントとして配信する。
                    reasoning_kwargs["summary"] = "auto"
                kwargs["reasoning"] = reasoning_kwargs
            # Only an explicit target limit goes on the wire; none is injected.
            max_output_tokens = self._configured_max_output_tokens()
            if max_output_tokens:
                kwargs["max_output_tokens"] = max_output_tokens
            if self.prompt_cache_key:
                kwargs["prompt_cache_key"] = self.prompt_cache_key
            if self.prompt_cache_retention:
                kwargs["prompt_cache_retention"] = self.prompt_cache_retention

            from ..aoidots.cache_policy import apply_responses_cache_policy

            apply_responses_cache_policy(
                kwargs, provider=self.provider_label,
                base_url=str(getattr(self.client, "base_url", "") or ""),
            )

            previous_response_id = self.provider_state.previous_response_id
            if (
                self.conversation_state_mode == "provider-managed"
                and previous_response_id
            ):
                kwargs["previous_response_id"] = previous_response_id
            else:
                # Stateless requests resend the whole turn.  Send a shaped
                # copy; ``input_items``/``stateless_input_items`` stay
                # canonical.  Provider-managed requests carry only new items.
                kwargs["input"] = context_shaper.shape_responses_input(
                    input_items,
                    reserved_chars=len(kwargs.get("instructions") or "")
                    + tools_payload_chars(tools_payload),
                )

            request_snapshot = safe_build_request_snapshot(
                kwargs,
                request_kind="responses",
            )
            if request_snapshot is not None:
                context_snapshots.append(request_snapshot)
            generation_started_at = time.monotonic()
            first_token_at: float | None = None
            await emit_timing_event(
                stream_callback,
                "generation",
                "start",
                model=agent.model,
                round=round_index,
                tool_count=len(tools_payload),
                **_timing_request_stats(kwargs.get("input")),
            )

            async def _partial_result_after_provider_failure(
                error: Exception,
            ) -> NativeRunResult:
                """Preserve tool evidence and usage when a follow-up fails.

                Reads and arbitrary mutations are evidence too. Dropping them
                hides partial work and can cause a subsequent retry to repeat
                an already committed operation. The failure marker prevents
                this partial result from being reported as a completed turn.
                Turns with no evidence retain the historical exception path.
                """

                if isinstance(error, AgentRunBudgetStop):
                    failure = budget_failure_generation_failure(error.failure)
                    await _emit(
                        stream_callback,
                        "stream_end",
                        {"content": failure.user_message if failure else ""},
                    )
                    return NativeRunResult(
                        final_output=failure.user_message if failure else "",
                        messages=list(chat_messages),
                        tool_calls=list(tool_records),
                        usage_records=list(usage_records),
                        context_snapshots=list(context_snapshots),
                        generation_failure=failure,
                        stopped_reason=error.failure.code,
                    )
                if not tool_records and not usage_records:
                    raise error
                classified = classify_generation_error(
                    error, provider=self.provider_label
                )
                user_message = (
                    classified.user_message
                    if classified.kind != GenerationErrorKind.UNKNOWN
                    else "モデルの応答が正常に完了しなかったため、自動処理を停止しました。途中の結果と保存状態を確認してください。"
                )
                failure = replace(
                    classified,
                    user_message=user_message,
                    interruption_reason=_bounded_interruption_reason(error),
                )
                provider_terminal = interrupted_terminal("responses")
                await _emit(
                    stream_callback, "stream_end",
                    {"content": "", "provider_terminal": provider_terminal},
                )
                return NativeRunResult(
                    final_output="",
                    messages=list(chat_messages),
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    provider_terminal=provider_terminal,
                    provider_failure=extract_provider_failure(error),
                )

            try:
                response = await create_response(kwargs)
            except Exception as first_error:
                from ..services.agent_route_fallback_policy import RoutePreflightFailure
                if isinstance(first_error, RoutePreflightFailure):
                    raise
                await emit_timing_event(
                    stream_callback,
                    "generation",
                    "error",
                    started_at=generation_started_at,
                    model=agent.model,
                    round=round_index,
                    tool_count=len(tools_payload),
                    error_code=type(first_error).__name__,
                    **_timing_request_stats(kwargs.get("input")),
                )
                if tool_records:
                    # Any executed tool may have side effects. A failed follow-up
                    # cannot safely replay the canonical tool history, so retain
                    # its evidence and stop this attempt without a fallback call.
                    if self.conversation_state_mode == "provider-managed":
                        self.conversation_state_mode = "stateless"
                        self.provider_state.reset()
                    return await _partial_result_after_provider_failure(first_error)
                if self.conversation_state_mode != "provider-managed":
                    return await _partial_result_after_provider_failure(first_error)
                # Provider state may expire or be unavailable after a server
                # restart.  Rebuild from AoiTalk's canonical transcript.
                logger.warning("provider-managed stateを破棄してstatelessへフォールバック", exc_info=True)
                self.conversation_state_mode = "stateless"
                self.provider_state.reset()
                retry_kwargs = dict(kwargs)
                retry_kwargs.pop("previous_response_id", None)
                retry_kwargs["store"] = False
                retry_kwargs["input"] = context_shaper.shape_responses_input(
                    list(stateless_input_items),
                    reserved_chars=len(retry_kwargs.get("instructions") or "")
                    + tools_payload_chars(tools_payload),
                )
                request_snapshot = safe_build_request_snapshot(
                    retry_kwargs,
                    request_kind="responses.stateless_retry",
                    include_provider_context=False,
                )
                if request_snapshot is not None:
                    context_snapshots.append(request_snapshot)
                try:
                    response = await create_response(retry_kwargs)
                except Exception as retry_error:
                    return await _partial_result_after_provider_failure(retry_error)
            run_budget = get_agent_run_budget(self, config=self.config)
            usage = _normalized_usage(
                getattr(response, "usage", None),
                provider=self.provider_label,
                resolved_model=getattr(response, "model", None),
                require_wire_proof=run_budget is not None and run_budget.output_token_limit is not None,
            )
            run_budget = get_agent_run_budget(self, config=self.config)
            from .frozen_candidate_transport import ResponseFailureError, quota_failure_code
            rejected_quota = (
                _responses_item_get(response, "status") == "failed"
                and quota_failure_code(ResponseFailureError(_responses_item_get(response, "error")))
            )
            budget_usage = ({"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_micros": 0}
                            if rejected_quota else usage)
            budget_failure = (
                run_budget.record_provider_response(budget_usage)
                if run_budget is not None
                else None
            )
            if usage:
                usage["duration_ms"] = max(
                    0, int((time.monotonic() - generation_started_at) * 1000))
                if first_token_at is not None:
                    usage["ttft_ms"] = max(
                        0, int((first_token_at - generation_started_at) * 1000))
                usage_records.append(usage)
                if request_snapshot is not None:
                    context_snapshots[-1] = reconcile_snapshot(
                        request_snapshot,
                        usage.get("input_tokens"),
                    )
            if budget_failure is not None:
                failure = budget_failure_generation_failure(budget_failure)
                output_items = list(_responses_item_get(response, "output") or [])
                requested_calls = _responses_function_calls(output_items)
                if requested_calls and run_budget is not None:
                    run_budget.count_unexecuted_tool_calls(len(requested_calls))
                terminal_content = failure.user_message if failure else ""
                await _emit(
                    stream_callback,
                    "stream_end",
                    {"content": terminal_content},
                )
                return NativeRunResult(
                    final_output=terminal_content,
                    messages=list(chat_messages),
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    stopped_reason=budget_failure.code,
                )
            await emit_timing_event(
                stream_callback,
                "generation",
                "end",
                started_at=generation_started_at,
                model=agent.model,
                round=round_index,
                tool_count=len(tools_payload),
                input_tokens=usage.get("input_tokens") if usage else None,
                output_tokens=usage.get("output_tokens") if usage else None,
                **_timing_request_stats(kwargs.get("input")),
            )
            provider_terminal = normalize_responses_terminal(response)
            output_items = list(_responses_item_get(response, "output") or [])
            function_calls = _responses_function_calls(output_items)
            content = responses_output_text(response, output_items)
            final_output = content
            if tool_free and function_calls:
                run_budget = get_agent_run_budget(self, config=self.config)
                if run_budget is not None:
                    overflow = False
                    for _ in function_calls:
                        if not run_budget.record_tool_call():
                            overflow = True
                    if overflow:
                        failure = budget_failure_generation_failure(
                            run_budget.failure
                        )
                        terminal_content = failure.user_message if failure else ""
                        return NativeRunResult(
                            final_output=terminal_content,
                            messages=list(chat_messages),
                            tool_calls=list(tool_records),
                            usage_records=list(usage_records),
                            context_snapshots=list(context_snapshots),
                            generation_failure=failure,
                            stopped_reason=(
                                run_budget.failure.code
                                if run_budget.failure
                                else "run_budget_exceeded:tool_calls"
                            ),
                        )
            if provider_terminal["state"] in {"incomplete", "interrupted"}:
                content = str(self.privacy_gateway.restore_aliases(content))
                failure = classify_generation_error(
                    ModelOutputIncompleteError(
                        provider_terminal["incomplete_reason"]
                        or provider_terminal["response_status"]
                        or provider_terminal["state"],
                        transport="responses",
                    )
                )
                failure = replace(
                    failure,
                    user_message="モデルの応答が正常に完了しなかったため、自動処理を停止しました。途中の結果と保存状態を確認してください。",
                )
                await _emit(
                    stream_callback, "stream_end",
                    {"content": content, "provider_terminal": provider_terminal},
                )
                return NativeRunResult(
                    final_output=content,
                    messages=[*chat_messages, {"role": "assistant", "content": content}],
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    provider_terminal=provider_terminal,
                )
            if tool_free and function_calls:
                content = str(self.privacy_gateway.restore_aliases(content))
                failure = classify_generation_error(
                    ModelOutputIncompleteError(
                        "tool_call_in_tool_free_run",
                        transport="responses",
                    )
                )
                terminal = protocol_error_terminal(
                    provider_terminal,
                    reason="review_tool_calls",
                )
                await _emit(
                    stream_callback,
                    "stream_end",
                    {"content": content, "provider_terminal": terminal},
                )
                return NativeRunResult(
                    final_output=content,
                    messages=[*chat_messages, {"role": "assistant", "content": content}],
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    generation_failure=failure,
                    provider_terminal=terminal,
                )
            if approved_directive is not None:
                if not function_calls:
                    await fail_approved_action(
                        approved_directive,
                        reason="approved_action_plain_final_rejected",
                    )
                if len(function_calls) != 1:
                    await fail_approved_action(
                        approved_directive,
                        reason="approved_action_multiple_calls_rejected",
                    )
            for summary_text in _responses_reasoning_summaries(output_items):
                # 推論サマリーは中間・最終どちらのラウンドでもそのまま配信する。
                await _emit(
                    stream_callback,
                    "thinking",
                    {
                        "text": summary_text,
                        "kind": "summary",
                        "round": round_index,
                    },
                )
            response_id = getattr(response, "id", None)
            if response_id is None and isinstance(response, dict):
                response_id = response.get("id")
            if (
                self.conversation_state_mode == "provider-managed"
                and response_id
            ):
                self.provider_state.previous_response_id = str(response_id)

            if not function_calls:
                if not content.strip():
                    failure = _empty_response_failure(
                        transport="responses",
                        response=response,
                        output_items=output_items,
                    )
                    partial_result = NativeRunResult(
                        final_output="",
                        messages=[
                            *chat_messages,
                            {"role": "assistant", "content": content},
                        ],
                        tool_calls=list(tool_records),
                        usage_records=list(usage_records),
                        context_snapshots=list(context_snapshots),
                        generation_failure=failure,
                        provider_terminal=provider_terminal,
                    )
                    await _emit(
                        stream_callback, "stream_end",
                        {"content": "", "provider_terminal": provider_terminal},
                    )
                    return partial_result
                if content:
                    content = str(self.privacy_gateway.restore_aliases(content))
                    if not streamed_text:
                        if visible_streamed_text:
                            await _emit(stream_callback, "stream_start", {
                                "status": "provider_continuation", "message": "応答を更新しています",
                            })
                        await _emit(stream_callback, "stream_token", {"content": content})
                        visible_streamed_text = True
                await _emit(
                    stream_callback, "stream_end",
                    {"content": content, "provider_terminal": provider_terminal},
                )
                if content:
                    chat_messages.append({"role": "assistant", "content": content})
                return NativeRunResult(
                    final_output=content,
                    messages=list(chat_messages),
                    tool_calls=list(tool_records),
                    usage_records=list(usage_records),
                    context_snapshots=list(context_snapshots),
                    provider_terminal=provider_terminal,
                )

            # reasoning item を含む前ラウンドの output をそのまま次の input に引き継ぐ。
            # reasoning を落とすと terra 系でエラーや品質劣化の恐れがあるため全量保持する。
            serialized_output_items = _serialize_responses_output_items(
                output_items,
                registry=tool_registry,
            )
            stateless_input_items.extend(serialized_output_items)
            if self.conversation_state_mode == "provider-managed":
                # The provider already owns the previous response.  Only the
                # new function outputs belong in the next request.
                input_items = []
            else:
                input_items.extend(serialized_output_items)
            chat_messages.append(
                {
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": [
                        _responses_call_to_chat_tool_call(
                            fc,
                            registry=tool_registry,
                        )
                        for fc in function_calls
                    ],
                }
            )
            if content:
                # function_call を伴うラウンドの通常テキストは途中経過として配信する。
                # 最終ラウンドは stream_token 側で配信するためここでは発行しない。
                await _emit(
                    stream_callback,
                    "assistant_text",
                    {"text": content, "round": round_index},
                )

            for function_call_index, function_call in enumerate(function_calls):
                tool_name = _responses_call_name(function_call)
                observable_name = observable_tool_name(tool_registry, tool_name)
                provider_call_id = _responses_call_id(function_call)
                run_budget = get_agent_run_budget(self, config=self.config)
                if run_budget is not None and not run_budget.record_tool_call():
                    run_budget.count_unexecuted_tool_calls(
                        len(function_calls) - function_call_index - 1
                    )
                    budget_failure = run_budget.failure
                    failure = budget_failure_generation_failure(budget_failure)
                    terminal_content = failure.user_message if failure else ""
                    await _emit(
                        stream_callback,
                        "tool_end",
                        {
                            "tool": "run_budget_exceeded",
                            "tool_call_id": "run_budget_exceeded_tool_calls",
                            "tool_args": {},
                            "tool_result": {
                                "tool": "run_budget_exceeded",
                                "tool_call_id": "run_budget_exceeded_tool_calls",
                                "arguments": {},
                                "output": json.dumps(
                                    {
                                        "success": False,
                                        "error_code": (
                                            budget_failure.code
                                            if budget_failure
                                            else "run_budget_exceeded:tool_calls"
                                        ),
                                        "budget_exceeded": (
                                            budget_failure.to_dict()
                                            if budget_failure
                                            else {}
                                        ),
                                    },
                                    ensure_ascii=False,
                                    sort_keys=True,
                                ),
                                "error": (
                                    budget_failure.code
                                    if budget_failure
                                    else "run_budget_exceeded:tool_calls"
                                ),
                                "success": False,
                                "executed": False,
                                "synthetic": True,
                            },
                            "message": "Run全体のツール呼び出し上限に達しました",
                            "executed": False,
                            "synthetic": True,
                        },
                    )
                    await _emit(
                        stream_callback,
                        "stream_end",
                        {"content": terminal_content},
                    )
                    return NativeRunResult(
                        final_output=terminal_content,
                        messages=list(chat_messages),
                        tool_calls=list(tool_records),
                        usage_records=list(usage_records),
                        context_snapshots=list(context_snapshots),
                        generation_failure=failure,
                        stopped_reason=(
                            budget_failure.code
                            if budget_failure
                            else "run_budget_exceeded:tool_calls"
                        ),
                    )
                call_id = (
                    approved_directive.call_id
                    if approved_directive is not None
                    else provider_call_id
                )
                args, parse_error = _responses_call_arguments(function_call)
                if not parse_error and approved_directive is not None:
                    args = self.privacy_gateway.restore_tool_arguments(
                        args,
                        tool_name=tool_name,
                    )
                if approved_directive is not None:
                    if parse_error:
                        await fail_approved_action(
                            approved_directive,
                            reason="approved_action_arguments_invalid",
                            detail=parse_error,
                        )
                    try:
                        args = bind_approved_action_call(
                            approved_directive,
                            tool_name=tool_name,
                            proposed_arguments=args,
                        )
                    except PlanningInteractionTerminated as exc:
                        await fail_approved_action(
                            approved_directive,
                            reason=exc.reason,
                        )
                event_args = (
                    {}
                    if parse_error
                    else _observable_tool_arguments(
                        tool_registry, tool_name, args
                    )
                )
                await _emit(
                    stream_callback,
                    "tool_start",
                    {
                        "tool": observable_name,
                        "tool_args": event_args,
                        "operation_id": call_id,
                        "tool_call_id": call_id,
                        "message": f"{observable_name} を実行しています",
                    },
                )
                tool_started_at = time.monotonic()
                await emit_timing_event(
                    stream_callback,
                    "tool",
                    "start",
                    tool=observable_name,
                    tool_call_id=call_id,
                    round=round_index,
                )

                execution_success = False
                execution_error = parse_error or ""
                audit_args = dict(event_args)
                tool_ui_message = ""
                tool_generation_failure: GenerationFailure | None = None
                tool_turn_terminal = False
                tool_executed = False
                tool_synthetic = False
                tool_argument_rejection: dict[str, str] = {}
                tool_authority_denial: dict[str, Any] = {}
                tool_error_code = ""
                tool_outcome = ""
                tool_system_failure: bool | None = None
                if parse_error:
                    result_text = f"Error: invalid JSON arguments: {parse_error}"
                    tool_error_code = "invalid_json"
                    if no_progress_guard is not None:
                        tool_generation_failure = no_progress_guard.observe_failure(
                            tool_name=observable_name,
                            arguments={},
                            error_code="invalid_json",
                        )
                elif _simple_task_unexpected_mutation_execution_blocked(
                    plain_user_input,
                    tool_name,
                    tool_records,
                ):
                    hard_stop = True
                    result_text = json.dumps(
                        {
                            "success": False,
                            "error_code": "unexpected_task_mutation",
                            "error": (
                                "simple task creation permits only duplicate search "
                                "followed by create_task"
                            ),
                        },
                        ensure_ascii=False,
                    )
                    execution_error = "unexpected_task_mutation"
                    tool_error_code = "unexpected_task_mutation"
                else:
                    if approved_directive is None:
                        args = self.privacy_gateway.restore_tool_arguments(
                            args,
                            tool_name=tool_name,
                        )
                    tool_result = await tool_router.execute_async(
                        UnifiedToolCall(
                            tool=tool_name,
                            arguments=args,
                            call_id=call_id,
                        )
                    )
                    result_text = tool_result.model_output
                    execution_success = tool_result.success
                    execution_error = tool_result.error or ""
                    tool_generation_failure = tool_result.generation_failure
                    tool_ui_message = tool_result.status_message
                    tool_turn_terminal = tool_result.turn_terminal
                    tool_executed = tool_result.executed
                    tool_synthetic = tool_result.synthetic
                    tool_error_code = str(getattr(tool_result, "error_code", "") or "")
                    if not execution_success and tool_error_code == "unexpected_tool_error":
                        tool_error_code = "tool_execution_failed"
                    tool_outcome = str(getattr(tool_result, "outcome", "") or "")
                    raw_sf = getattr(tool_result, "system_failure", None)
                    tool_system_failure = raw_sf if isinstance(raw_sf, bool) else None
                    tool_argument_rejection = safe_argument_rejection(
                        getattr(tool_result, "tool_end_argument_rejection", None)
                    )
                    tool_authority_denial = tool_result.tool_end_authority_denial
                    if tool_turn_terminal:
                        terminal_reason = tool_result.terminal_reason
                        terminal_status_message = tool_result.status_message
                    if run_budget is not None:
                        run_budget.record_tool_outcome(
                            observable_name,
                            bool(execution_success),
                            result=tool_result,
                        )
                        circuit_failure = run_budget.failure
                        if (
                            getattr(circuit_failure, "kind", "")
                            == "tool_failure_circuit_open"
                        ):
                            if tool_generation_failure is None:
                                tool_generation_failure = (
                                    budget_failure_generation_failure(
                                        circuit_failure
                                    )
                                )
                            terminal_reason = "tool_failure_circuit_open"
                            terminal_status_message = (
                                tool_generation_failure.user_message
                                if tool_generation_failure is not None
                                else "ツールの連続失敗を検出したため停止しました"
                            )
                    audit_args = _observable_tool_arguments(
                        tool_registry,
                        tool_name,
                        tool_result.call.arguments,
                    )

                model_payload = model_tool_result_payload(
                    tool_name=observable_name,
                    output=result_text,
                    user_input=plain_user_input,
                    max_chars=self.max_tool_result_chars,
                    config=self.config,
                    legacy_clip=_clip_text,
                )
                stagnation_notice, stagnation_failure = _observe_read_stagnation(
                    observable_name,
                    audit_args,
                    tool_executed,
                    execution_success,
                    result_text,
                )
                if stagnation_notice:
                    model_payload = replace(
                        model_payload,
                        text=f"{model_payload.text}\n\n{stagnation_notice}",
                    )
                if tool_generation_failure is None:
                    tool_generation_failure = stagnation_failure
                tool_records.append(
                    ToolExecutionRecord(
                        tool=observable_name,
                        arguments=dict(audit_args),
                        result=result_text,
                        tool_call_id=call_id,
                        executed=tool_executed,
                        synthetic=tool_synthetic,
                        argument_rejection=tool_argument_rejection or None,
                        error_code=tool_error_code,
                        outcome=tool_outcome,
                        system_failure=tool_system_failure,
                    )
                )
                if tool_name == "create_task" and _simple_task_request_is_explicit(
                    plain_user_input
                ):
                    if (
                        simple_task_mutation_completion_state(
                            plain_user_input,
                            tool_records,
                        )
                        is SimpleTaskMutationCompletionState.COMPLETE
                    ):
                        authoritative_task_complete = True
                    else:
                        # See the chat-completions path: never retry a create
                        # whose durable receipt is not proven.
                        hard_stop = True
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": provider_call_id,
                        "output": model_payload.text,
                    }
                )
                stateless_input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": provider_call_id,
                        "output": model_payload.text,
                    }
                )
                chat_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": provider_call_id,
                        "content": model_payload.text,
                    }
                )
                await _emit(
                    stream_callback,
                    "tool_end",
                    {
                        "tool": observable_name,
                        "tool_args": audit_args,
                        "operation_id": call_id,
                        "tool_call_id": call_id,
                        "tool_result": {
                            "tool": observable_name,
                            "arguments": audit_args,
                            "output": result_text,
                            "error": None if execution_success else (execution_error or result_text),
                            "success": bool(execution_success),
                            "executed": bool(tool_executed),
                            "synthetic": bool(tool_synthetic),
                            "mutation_confirmed": bool(
                                approved_directive is not None and execution_success
                            ),
                            "tool_call_id": call_id,
                            **(
                                {"authority_denial": tool_authority_denial}
                                if tool_authority_denial
                                else {}
                            ),
                            **(
                                {"argument_rejection": tool_argument_rejection}
                                if tool_argument_rejection
                                else {}
                            ),
                            **(
                                {"error_code": tool_error_code}
                                if tool_error_code
                                else {}
                            ),
                            **(
                                {"outcome": tool_outcome}
                                if tool_outcome
                                else {}
                            ),
                            **(
                                {"system_failure": False}
                                if tool_system_failure is False
                                and (not execution_success or tool_outcome)
                                else {}
                            ),
                        },
                        "message": tool_ui_message
                        or (
                            "ツール実行が完了しました"
                            if execution_success
                            else "ツール実行に失敗しました"
                        ),
                        "executed": bool(tool_executed),
                        "synthetic": bool(tool_synthetic),
                    },
                )
                await emit_timing_event(
                    stream_callback,
                    "tool",
                    "end",
                    started_at=tool_started_at,
                    tool=observable_name,
                    tool_call_id=call_id,
                    round=round_index,
                    success=execution_success,
                    error_code=tool_error_code or execution_error or None,
                )

                if tool_generation_failure is not None or tool_turn_terminal:
                    # The breaker owns this terminal decision. Preserve every
                    # Responses call ID in the same batch as a synthetic
                    # function_call_output without executing the remainder.
                    terminal_generation_failure = tool_generation_failure
                    if not terminal_reason:
                        terminal_reason = (
                            tool_generation_failure.kind
                            if tool_generation_failure is not None
                            else "tool_terminal"
                        )
                    if not terminal_status_message:
                        terminal_status_message = (
                            tool_generation_failure.user_message
                            if tool_generation_failure is not None
                            else tool_ui_message
                            or "ツール実行を停止しました"
                        )
                    skip_reason = _native_terminal_skip_reason(terminal_reason)
                    if run_budget is not None:
                        run_budget.count_unexecuted_tool_calls(
                            len(function_calls) - function_call_index - 1
                        )
                    for skipped in function_calls[function_call_index + 1 :]:
                        skipped_id = _responses_call_id(skipped)
                        skipped_name = observable_tool_name(
                            tool_registry,
                            _responses_call_name(skipped),
                        )
                        skipped_result = _native_not_executed_tool_result(
                            skip_reason
                        )
                        input_item = {
                            "type": "function_call_output",
                            "call_id": skipped_id,
                            "output": skipped_result,
                        }
                        input_items.append(input_item)
                        stateless_input_items.append(dict(input_item))
                        chat_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": skipped_id,
                                "content": skipped_result,
                            }
                        )
                        tool_records.append(
                            ToolExecutionRecord(
                                tool=skipped_name,
                                arguments={},
                                result=skipped_result,
                                tool_call_id=skipped_id,
                                executed=False,
                                synthetic=True,
                            )
                        )
                        await _emit_native_not_executed_tool(
                            stream_callback,
                            tool=skipped_name,
                            call_id=skipped_id,
                            output=skipped_result,
                            reason=skip_reason,
                            message=_native_terminal_skip_message(terminal_reason),
                        )
                    hard_stop = True

                if approved_directive is not None:
                    await persist_and_accept_approved_action_result(
                        approved_directive,
                        arguments=audit_args,
                        result=result_text,
                        success=execution_success,
                    )
                elif (
                    tool_name == "submit_plan_for_approval"
                    and (state := get_current_planning_run_state()) is not None
                    and state.phase == PlanningRunPhase.EXECUTING
                ):
                    if run_budget is not None:
                        run_budget.count_unexecuted_tool_calls(
                            len(function_calls) - function_call_index - 1
                        )
                    for skipped in function_calls[function_call_index + 1 :]:
                        await _record_native_responses_skipped_call(
                            stream_callback=stream_callback,
                            tool_records=tool_records,
                            input_items=input_items,
                            stateless_input_items=stateless_input_items,
                            chat_messages=chat_messages,
                            registry=tool_registry,
                            skipped=skipped,
                            reason=_native_approved_skip_reason(),
                            message=_native_approved_skip_message(),
                        )
                    break

                if (
                    tool_result_completion_check is not None
                    and tool_executed and not tool_synthetic and execution_success
                    and not hard_stop and not terminal_reason
                    and terminal_generation_failure is None
                    and tool_generation_failure is None
                ):
                    completion_ack = tool_result_completion_check(tool_records[-1])
                    if completion_ack:
                        if run_budget is not None:
                            run_budget.count_unexecuted_tool_calls(
                                len(function_calls) - function_call_index - 1
                            )
                        for skipped in function_calls[function_call_index + 1 :]:
                            await _record_native_responses_skipped_call(
                                stream_callback=stream_callback, tool_records=tool_records,
                                input_items=input_items, stateless_input_items=stateless_input_items,
                                chat_messages=chat_messages, registry=tool_registry, skipped=skipped,
                                reason="workflow_complete", message="ワークフローは受理済みです。",
                            )
                        final_output = completion_ack
                        break

                if hard_stop or authoritative_task_complete:
                    if terminal_generation_failure is not None or terminal_reason:
                        break
                    if run_budget is not None:
                        run_budget.count_unexecuted_tool_calls(
                            len(function_calls) - function_call_index - 1
                        )
                    for skipped in function_calls[function_call_index + 1 :]:
                        skipped_output = {
                            "type": "function_call_output",
                            "call_id": _responses_call_id(skipped),
                            "output": (
                                "Not executed: the deterministic task mutation "
                                "was already terminal (or duplicate search failed)."
                            ),
                        }
                        input_items.append(skipped_output)
                        stateless_input_items.append(dict(skipped_output))
                        chat_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": _responses_call_id(skipped),
                                "content": skipped_output["output"],
                            }
                        )
                    break

            if round_index == 0 and current_tool_choice == "required":
                current_tool_choice = "auto"
            if hard_stop or completion_ack:
                break

        if completion_ack and terminal_generation_failure is None and not terminal_reason:
            await _emit(stream_callback, "stream_token", {"content": completion_ack})
            await _emit(stream_callback, "stream_end", {"content": completion_ack})
            return NativeRunResult(
                final_output=completion_ack,
                messages=[*chat_messages, {"role": "assistant", "content": completion_ack}],
                tool_calls=list(tool_records), usage_records=list(usage_records),
                context_snapshots=list(context_snapshots), provider_terminal=provider_terminal,
                stopped_reason="final",
            )

        if terminal_generation_failure is not None or terminal_reason:
            terminal_output = str(
                self.privacy_gateway.restore_aliases(
                    terminal_generation_failure.user_message
                    if terminal_generation_failure is not None
                    else terminal_status_message
                )
            )
            await _emit(
                stream_callback,
                "stream_token",
                {"content": terminal_output},
            )
            await _emit(
                stream_callback,
                "stream_end",
                {"content": terminal_output},
            )
            return NativeRunResult(
                final_output=terminal_output,
                messages=list(chat_messages),
                tool_calls=list(tool_records),
                usage_records=list(usage_records),
                context_snapshots=list(context_snapshots),
                generation_failure=terminal_generation_failure,
                stopped_reason=terminal_reason,
            )

        fallback = str(
            self.privacy_gateway.restore_aliases(
                final_output or "ツール実行後の最終応答を生成できませんでした。"
            )
        )
        await _emit(stream_callback, "stream_token", {"content": fallback})
        await _emit(stream_callback, "stream_end", {"content": fallback})
        logger.warning("Native agent turn exceeded max tool rounds: %s", agent.name)
        return NativeRunResult(
            final_output=fallback,
            messages=list(chat_messages),
            tool_calls=list(tool_records),
            usage_records=list(usage_records),
            context_snapshots=list(context_snapshots),
            tool_rounds_exhausted=True,
        )

    def _build_completion_kwargs(
        self,
        *,
        agent: AgentDefinition,
        messages: list[dict[str, Any]],
        tools_payload: list[dict[str, Any]],
        tool_choice: Optional[str],
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": agent.model,
            # The loop appends the final assistant item after the transport
            # call.  Copy the outer list so fake/real SDK request payloads are
            # not mutated after submission.
            "messages": normalize_outbound_message_roles(
                [dict(message) for message in messages]
            ),
        }
        if tools_payload:
            kwargs["tools"] = tools_payload
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        max_output_tokens = self._configured_max_output_tokens()
        if max_output_tokens:
            openai_completion_limit = True
            # edition:personal begin free-team
            from ..services.free_team_service import complimentary_model_group
            openai_completion_limit = complimentary_model_group(agent.model) is not None
            # edition:personal end free-team
            token_key = (
                "max_completion_tokens"
                if (self.provider_label == "kimi" and agent.model == "kimi-k3") or (
                    self.provider_label == "openai" and openai_completion_limit
                ) else "max_tokens"
            )
            kwargs[token_key] = max_output_tokens
        if self.config and hasattr(self.config, "get"):
            extra_body = self.config.get("openrouter.request_extra_body", None)
            if isinstance(extra_body, dict) and extra_body:
                kwargs["extra_body"] = dict(extra_body)
        if self.provider_label == "openrouter":
            # OpenRouter は usage.include を明示しない限り usage.cost を返さない。
            # 既存の extra_body 指定は保持し、usage キーだけをマージする。
            merged_extra_body = dict(kwargs.get("extra_body") or {})
            usage_option = merged_extra_body.get("usage")
            usage_option = dict(usage_option) if isinstance(usage_option, dict) else {}
            usage_option.setdefault("include", True)
            merged_extra_body["usage"] = usage_option
            kwargs["extra_body"] = enforce_openrouter_zero_price(merge_provider_options_into_extra_body(
                merged_extra_body,
                self.config,
                agent.model,
            ), self.config, agent.model)
        if self.provider_label == "deepseek":
            reasoning = getattr(getattr(agent, "model_settings", None), "reasoning", None)
            effort = str(getattr(reasoning, "effort", "") or "").strip().lower()
            if not effort and self.config and hasattr(self.config, "get"):
                effort = str(
                    self.config.get("deepseek.reasoning_effort", "high") or "high"
                ).strip().lower()
            if effort and effort not in {"none", "high", "max"}:
                effort = "high"
            if "max_tokens" not in kwargs and "max_completion_tokens" not in kwargs:
                configured_max = self._configured_max_output_tokens()
                if configured_max is not None:
                    kwargs["max_tokens"] = configured_max
            if effort:
                merged_extra_body = dict(kwargs.get("extra_body") or {})
                merged_extra_body["thinking"] = {
                    "type": "disabled" if effort == "none" else "enabled"
                }
                kwargs["extra_body"] = merged_extra_body
                if effort == "none":
                    kwargs.pop("reasoning_effort", None)
                else:
                    kwargs["reasoning_effort"] = effort
                    if tools_payload:
                        # DeepSeek's thinking mode does not accept tool_choice.
                        kwargs.pop("tool_choice", None)
                    for key in (
                        "temperature",
                        "top_p",
                        "n",
                        "presence_penalty",
                        "frequency_penalty",
                    ):
                        kwargs.pop(key, None)
        if self.provider_label == "deepinfra":
            reasoning = getattr(getattr(agent, "model_settings", None), "reasoning", None)
            requested_effort = str(
                getattr(reasoning, "effort", "") or ""
            ).strip().lower()
            if not requested_effort and self.config and hasattr(self.config, "get"):
                requested_effort = str(
                    self.config.get("deepinfra.reasoning_effort", "") or ""
                ).strip().lower()
            from .deepinfra import resolve_reasoning_effort

            effort = resolve_reasoning_effort(
                self.config,
                agent.model,
                requested_effort,
            )
            if "max_tokens" not in kwargs and "max_completion_tokens" not in kwargs:
                configured_max = self._configured_max_output_tokens()
                if configured_max is not None:
                    kwargs["max_tokens"] = configured_max
            if effort:
                merged_extra_body = dict(kwargs.get("extra_body") or {})
                merged_extra_body["reasoning_effort"] = effort
                from ..aoidots.cache_policy import current_cache_scope
                cache_scope = current_cache_scope()
                if self.prompt_cache_key and cache_scope is None:
                    merged_extra_body["prompt_cache_key"] = self.prompt_cache_key
                kwargs["extra_body"] = merged_extra_body
                for key in (
                    "temperature",
                    "top_p",
                    "n",
                    "presence_penalty",
                    "frequency_penalty",
                ):
                    kwargs.pop(key, None)
        if self.provider_label == "kimi" and agent.model == "kimi-k3":
            kwargs["reasoning_effort"] = "max"
            kwargs.pop("extra_body", None)
            for key in (
                "temperature",
                "top_p",
                "n",
                "presence_penalty",
                "frequency_penalty",
                "thinking",
            ):
                kwargs.pop(key, None)
        # edition:personal begin free-team
        if self.provider_label == "hiapi":
            from .hiapi_thinking import apply_hiapi_thinking

            kwargs = apply_hiapi_thinking(kwargs, self.config, has_tools=bool(tools_payload))
        # edition:personal end free-team
        if self.provider_label == "deepinfra":
            from .deepinfra import sanitize_chat_payload

            kwargs = sanitize_chat_payload(
                kwargs,
                config=self.config,
                model=agent.model,
            )
        from .generation_budget import constrain_model_request_extra_body, current_generation_budget
        budget = current_generation_budget.get()
        if max_output_tokens or (budget is not None and budget.max_requests is not None):
            # SDK extra_body is merged after standard arguments. The bounded
            # assignment's model/input/tools and output allowance must win on
            # the serialized wire, before privacy/quota review sees the body.
            kwargs = constrain_model_request_extra_body(kwargs)
        return kwargs


def _safe_transport_origin(value: Any) -> str | None:
    """Return scheme://host[:port] only; discard path/query/userinfo."""

    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
        scheme = str(parsed.scheme or "").strip().casefold()
        hostname = str(parsed.hostname or "").strip()
        if scheme not in {"http", "https"} or not hostname:
            return None
        port = parsed.port
    except (TypeError, ValueError):
        return None
    host = (
        f"[{hostname}]"
        if ":" in hostname and not hostname.startswith("[")
        else hostname
    )
    return (
        f"{scheme}://{host}"
        f"{f':{port}' if port is not None else ''}"
    )


def _environment_proxy_diagnostic(base_url: Any) -> dict[str, Any]:
    """Observe the environment proxy inputs used by the default SDK client.

    This is diagnostic-only. It does not inject an HTTP client, change the
    endpoint, bypass a proxy, or retry a refused provider request.
    """

    origin = _safe_transport_origin(base_url)
    result: dict[str, Any] = {
        "base_url_origin": origin,
        "proxy_mode": "sdk_environment",
        "proxy_configured": False,
        "proxy_bypassed": False,
    }
    if not origin:
        return result

    try:
        target = urlsplit(origin)
        proxies = {
            str(key or "").strip().casefold(): str(value or "").strip()
            for key, value in getproxies().items()
            if str(key or "").strip() and str(value or "").strip()
        }
    except Exception:
        return result

    scheme = str(target.scheme or "").casefold()
    proxy_value = proxies.get(scheme)
    proxy_source = f"{scheme}_proxy" if proxy_value else ""
    if not proxy_value:
        proxy_value = proxies.get("all")
        proxy_source = "all_proxy" if proxy_value else ""
    if not proxy_value:
        return result

    result["proxy_configured"] = True
    result["proxy_source"] = proxy_source
    # ``proxy_bypass`` expects the hostname (not an authority with a port);
    # NO_PROXY entries are conventionally host/domain patterns.
    target_host = str(target.hostname or "")
    try:
        bypassed = bool(proxy_bypass(target_host))
    except Exception:
        bypassed = False
    result["proxy_bypassed"] = bypassed
    if not bypassed:
        proxy_origin = _safe_transport_origin(proxy_value)
        if proxy_origin:
            result["proxy_origin"] = proxy_origin
    return result


def _sanitize_transport_diagnostic(
    value: Any,
    *,
    fallback_base_url: Any = None,
) -> dict[str, Any]:
    """Reduce stored/custom transport diagnostics to safe bounded fields."""

    raw = dict(value) if isinstance(value, dict) else {}
    result: dict[str, Any] = {
        "proxy_configured": bool(raw.get("proxy_configured", False)),
        "proxy_bypassed": bool(raw.get("proxy_bypassed", False)),
    }

    base_origin = (
        _safe_transport_origin(raw.get("base_url_origin"))
        or _safe_transport_origin(fallback_base_url)
    )
    if base_origin:
        result["base_url_origin"] = base_origin

    proxy_mode = str(raw.get("proxy_mode") or "").strip().casefold()
    if proxy_mode == "sdk_environment":
        result["proxy_mode"] = proxy_mode
    elif proxy_mode == "explicit_no_proxy":
        # This describes the constructed HTTPX client, not environment
        # proxy configuration or evidence that any request was sent.
        result["proxy_mode"] = proxy_mode
        result["proxy_configured"] = False
        result["proxy_bypassed"] = True
        client_type = str(raw.get("client_type") or "").strip()
        if client_type in {"OpenAI", "AsyncOpenAI"}:
            result["client_type"] = client_type
        return result

    proxy_source = str(raw.get("proxy_source") or "").strip().casefold()
    if proxy_source in {"http_proxy", "https_proxy", "all_proxy"}:
        result["proxy_source"] = proxy_source

    proxy_origin = _safe_transport_origin(raw.get("proxy_origin"))
    if proxy_origin and not result["proxy_bypassed"]:
        result["proxy_origin"] = proxy_origin
        result["proxy_configured"] = True

    return result


def openai_transport_diagnostic(client: Any) -> dict[str, Any]:
    """Return safe configured-client transport facts, not proof of a request."""

    stored = getattr(client, "_aoitalk_transport_diagnostic", None)
    if isinstance(stored, dict):
        raw = stored
    else:
        raw = _environment_proxy_diagnostic(
            getattr(client, "base_url", None)
        )
    return _sanitize_transport_diagnostic(
        raw,
        fallback_base_url=getattr(client, "base_url", None),
    )


def create_async_openai_client(
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    default_headers: Optional[dict[str, str]] = None,
    http_client: Any | None = None,
    provider_key_attribution_enabled: bool = False,
    reuse_connections: bool = True,
) -> AsyncOpenAI:
    # The privacy gateway owns retry/review semantics for every model
    # request.  Disable the SDK's implicit retries so a reviewed payload is
    # never replayed behind the gateway's back.
    #
    # ``reuse_connections=False`` keeps no idle connection after a response.
    # A client driven through the synchronous ``chat()`` / ``stream_chat()``
    # facade runs every call on its own short-lived event loop; a pooled
    # connection created on a finished loop can never be driven again, so the
    # next call's request body write stalls until the SDK timeout (10 minutes).
    owns_http_client = http_client is None
    if owns_http_client:
        # Use the SDK-supported client class so its timeout and redirect
        # defaults remain intact; only the idle keep-alive lifetime changes.
        http_client = DefaultAsyncHttpxClient(
            limits=httpx.Limits(
                max_connections=OPENAI_MAX_CONNECTIONS,
                max_keepalive_connections=(
                    OPENAI_MAX_KEEPALIVE_CONNECTIONS if reuse_connections else 0
                ),
                keepalive_expiry=OPENAI_KEEPALIVE_EXPIRY_SECONDS,
            )
        )
    kwargs: dict[str, Any] = {
        "api_key": api_key or os.getenv("OPENAI_API_KEY"),
        "max_retries": OPENAI_SDK_MAX_RETRIES,
    }
    if base_url:
        kwargs["base_url"] = base_url
    if default_headers:
        kwargs["default_headers"] = default_headers
    # Tests and local transport adapters may inject an already configured async
    # HTTP client; otherwise pass our SDK-supported owned client explicitly.
    kwargs["http_client"] = http_client
    client = AsyncOpenAI(**kwargs)
    try:
        # The SDK-owned HTTPX transport uses AsyncHTTPTransport(retries=0).
        # Custom injected clients do not carry that proof contract.
        client._aoitalk_httpx_transport_retries = 0 if owns_http_client else None
    except Exception:
        pass
    try:
        if provider_key_attribution_enabled:
            from urllib.parse import urlsplit

            from ..services.provider_key_attribution_service import (
                prepare_provider_key_identity,
            )

            endpoint = str(getattr(client, "base_url", "") or "")
            if urlsplit(endpoint).hostname == "api.openai.com":
                identity = prepare_provider_key_identity(getattr(client, "api_key", None))
            else:
                identity = None
            if identity:
                setattr(client, "_aoitalk_provider_key_identity", identity)
    except Exception:
        # Attribution must never prevent a provider client from being created.
        pass
    diagnostic = _sanitize_transport_diagnostic(
        _environment_proxy_diagnostic(
            getattr(client, "base_url", None)
        ),
        fallback_base_url=getattr(client, "base_url", None),
    )
    try:
        setattr(
            client,
            "_aoitalk_transport_diagnostic",
            diagnostic,
        )
    except Exception:
        pass
    return client


async def run_native_agent_once(
    agent: AgentDefinition,
    prompt: str,
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    default_headers: Optional[dict[str, str]] = None,
    provider_label: str = "openai",
    config: Any | None = None,
    privacy_gateway: OutboundPrivacyGateway | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    cloud_advisor_origin: Any | None = None,
    cloud_advisor_assessment: Any | None = None,
) -> NativeRunResult:
    transport_options = {}
    # edition:personal begin free-team
    if provider_label == "openrouter":
        from .openrouter_budget import async_client
        transport_options["http_client"] = async_client(config, agent.model, api_key)
    # edition:personal end free-team
    runner = AgentTurnRunner(
        client=create_async_openai_client(
            api_key=api_key,
            base_url=base_url,
            default_headers=default_headers,
            provider_key_attribution_enabled=provider_label == "openai",
            **transport_options,
        ),
        provider_label=provider_label,
        config=config,
        privacy_gateway=privacy_gateway,
        session_id=session_id,
        user_id=user_id,
    )
    run_kwargs: dict[str, Any] = {}
    # Do not pass new keyword arguments for the historical/default call.  A
    # few integrations replace ``AgentTurnRunner`` with a tiny two-argument
    # test/compatibility runner; keeping the old call shape preserves them.
    if cloud_advisor_origin is not None:
        run_kwargs["cloud_advisor_origin"] = cloud_advisor_origin
    if cloud_advisor_assessment is not None:
        run_kwargs["cloud_advisor_assessment"] = cloud_advisor_assessment
    return await runner.run(agent, prompt, **run_kwargs)


def native_tool_description(tool: ToolDefinition) -> str:
    """Return the description sent with a native function schema."""
    if tool.name != "web_search":
        return tool.description
    return (
        f"{tool.description}\n"
        "Prefer primary sources. Cite only URLs returned by tools with retrieved titles, "
        "excerpts or page text that support the claim. A search hit does not mean the page was visited. "
        "For current or today's facts, verify the exact subject, value and observation time "
        "in the source. Distinguish observation time from retrieval or publication dates "
        "and intraday quotes from closing prices. Background-only or empty results do not "
        "verify current facts. If needed, refine the search or read the source with available "
        "tools. Answer the question directly with the latest verified value, its timestamp "
        "and sources. If evidence is incomplete, say what you could verify and what is missing. "
        "If retrying a question yields no new evidence or the search engine is unavailable, "
        "stop retrying that question. Explain the limit and report what you found. "
        "Continue other investigations as needed."
    )


def _tool_specs(tools: Iterable[ToolDefinition]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": native_tool_description(tool),
                "parameters": tool.to_json_schema(),
            },
        }
        for tool in tools
    ]


def _resolve_runtime_tools(
    agent: AgentDefinition,
    tools_provider: Callable[[AgentDefinition], Iterable[ToolDefinition]] | None,
    *,
    tool_free: bool = False,
) -> list[ToolDefinition]:
    """Resolve the native tools for one model round.

    Tool-pack/session resolvers are intentionally best-effort: a resolver
    failure must not make the model turn disappear, and the static agent tool
    list remains the safe fallback for legacy/direct callers.
    """
    # Completion verification is an explicit tool-free pass.  This intent
    # takes precedence over both static definitions and per-round resolvers.
    if tool_free:
        return []
    # ``AgentTurnRunner`` is also a public low-level entrypoint.  Do not rely
    # solely on TerminalMode/tool-exposure filtering: a direct Help caller can
    # supply a static AgentDefinition containing arbitrary mutation tools.
    # Trusted controller scopes stay tool-free unless their server boundary
    # explicitly binds a native allowlist alongside the strict execution
    # allowlist.  This is used by pinned background Work adapters that need a
    # small, validated tool surface while continuing to suppress chat context.
    suppress_automatic_context = False
    try:
        from ..services.turn_context import get_turn_context

        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            from .tool_exposure import (
                get_strict_tool_allowlist,
                get_suppressed_native_tool_allowlist,
            )

            controller_allowlist = get_suppressed_native_tool_allowlist()
            strict_allowlist = get_strict_tool_allowlist()
            if controller_allowlist is None or strict_allowlist is None:
                return []
            allowed = controller_allowlist & strict_allowlist
            if not allowed:
                return []
            candidates = (
                tools_provider(agent)
                if tools_provider is not None
                else agent.tools
            )
            definitions = [ensure_tool_definition(tool) for tool in candidates]
            return [tool for tool in definitions if tool.name in allowed]
    except PlanningInteractionTerminated:
        raise
    except Exception:
        # A suppressed controller scope must not fall through to its static
        # tool list if the explicit bounded resolver is unavailable.
        if suppress_automatic_context:
            logger.warning(
                "suppressed native controller tool resolution failed closed",
                exc_info=True,
            )
            return []
    if tools_provider is None:
        return list(agent.tools)
    try:
        return [ensure_tool_definition(tool) for tool in tools_provider(agent)]
    except PlanningInteractionTerminated:
        raise
    except Exception:  # noqa: BLE001
        logger.warning("dynamic native tool resolution failed; using static tools", exc_info=True)
        return list(agent.tools)


def _responses_tool_specs(tools: Iterable[ToolDefinition]) -> list[dict[str, Any]]:
    """Responses API のフラットな function tool 定義を組み立てる。

    chat.completions の ``{"type":"function","function":{...}}`` ネスト形式と異なり、
    Responses は ``{"type":"function","name":...}`` のフラット形式を要求する。
    """
    return [
        {
            "type": "function",
            "name": tool.name,
            "description": native_tool_description(tool),
            "parameters": tool.to_json_schema(),
            "strict": False,
        }
        for tool in tools
    ]


def _responses_user_content(user_input: str | list[dict[str, Any]]) -> Any:
    if isinstance(user_input, str):
        return user_input or ""
    parts: list[dict[str, Any]] = []
    for part in user_input or []:
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        if part_type in {"text", "input_text"}:
            parts.append({"type": "input_text", "text": str(part.get("text") or "")})
        elif part_type in {"image_url", "input_image"}:
            image_url = part.get("image_url")
            if isinstance(image_url, dict):
                image_url = image_url.get("url")
            if image_url:
                parts.append({"type": "input_image", "image_url": str(image_url)})
    if not parts:
        return ""
    return parts


def _prompt_messages_or_user(
    value: str | list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if isinstance(value, list) and any(
        isinstance(item, dict) and item.get("role") for item in value
    ):
        return [dict(item) for item in value if isinstance(item, dict) and item.get("role")]
    return [{"role": "user", "content": _responses_user_content(value)}]


def _prompt_messages_for_isolated_help(
    value: str | list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep only the current user message for a direct Help invocation.

    ``AgentTurnRunner`` is public and a few integrations call it directly
    with a pre-built message list.  The normal terminal path passes a single
    Guide-grounded string, but accepting that list verbatim here would let a
    stale conversation/tool result bypass the controller's stateless
    boundary.  Preserve the last user item (including an explicitly attached
    image) and let ``agent.instructions`` remain the sole system prompt.
    """

    messages = _prompt_messages_or_user(value)
    for message in reversed(messages):
        if str(message.get("role") or "") == "user":
            return [dict(message)]
    return [{"role": "user", "content": ""}]


def _responses_input_items(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert canonical chat roles to Responses input items."""
    items: list[dict[str, Any]] = []
    for message in messages:
        role = str(message.get("role") or "")
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": str(message.get("tool_call_id") or "call_unknown"),
                    "output": str(message.get("content") or ""),
                }
            )
            continue
        if role not in {"system", "user", "assistant"}:
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = _responses_user_content(content)
        item = {"role": role, "content": content if content is not None else ""}
        if role == "assistant" and message.get("tool_calls"):
            # Responses accepts function_call items rather than chat's nested
            # tool_calls.  Keep text assistant messages and add calls in order.
            item.pop("content", None)
            items.append(item) if item.get("content") else None
            for call in message.get("tool_calls") or []:
                function = call.get("function") if isinstance(call, dict) else None
                items.append(
                    {
                        "type": "function_call",
                        "call_id": str(call.get("id") if isinstance(call, dict) else "call_unknown"),
                        "name": str((function or {}).get("name") if isinstance(function, dict) else ""),
                        "arguments": str((function or {}).get("arguments") if isinstance(function, dict) else "{}"),
                    }
                )
            continue
        items.append(item)
    return items


def _responses_item_get(item: Any, key: str) -> Any:
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def _responses_item_type(item: Any) -> str:
    return str(_responses_item_get(item, "type") or "")


def _responses_item_contains_image(value: Any) -> bool:
    if isinstance(value, dict):
        if str(value.get("type") or "") in {"input_image", "image_url"}:
            return True
        return any(_responses_item_contains_image(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_responses_item_contains_image(item) for item in value)
    return False


def _responses_function_calls(output_items: Iterable[Any]) -> list[Any]:
    return [
        item for item in output_items if _responses_item_type(item) == "function_call"
    ]


def _responses_reasoning_summaries(output_items: Iterable[Any]) -> list[str]:
    """reasoning item の summary テキストを item ごとに 1 本へまとめて返す。"""
    summaries: list[str] = []
    for item in output_items or []:
        if _responses_item_type(item) != "reasoning":
            continue
        summary = _responses_item_get(item, "summary")
        if isinstance(summary, str):
            entries: list[Any] = [summary]
        elif isinstance(summary, (list, tuple)):
            entries = list(summary)
        else:
            entries = []
        parts: list[str] = []
        for entry in entries:
            text = entry if isinstance(entry, str) else _responses_item_get(entry, "text")
            if text is not None and str(text).strip():
                parts.append(str(text))
        if parts:
            summaries.append("\n\n".join(parts))
    return summaries


def _has_reasoning_summary(request_kwargs: dict[str, Any]) -> bool:
    reasoning = request_kwargs.get("reasoning")
    return isinstance(reasoning, dict) and "summary" in reasoning


def _without_reasoning_summary(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    retry_kwargs = dict(request_kwargs)
    reasoning = retry_kwargs.get("reasoning")
    if isinstance(reasoning, dict):
        stripped = {key: value for key, value in reasoning.items() if key != "summary"}
        if stripped:
            retry_kwargs["reasoning"] = stripped
        else:
            retry_kwargs.pop("reasoning", None)
    return retry_kwargs


def _bad_request_status(exc: Exception) -> bool:
    """openai.BadRequestError 相当（HTTP 400）かどうか。"""
    for candidate in (
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(getattr(exc, "response", None), "status_code", None),
    ):
        if candidate is None:
            continue
        try:
            return int(candidate) == 400
        except (TypeError, ValueError):
            continue
    # status を持たない SDK ラッパー例外向けにクラス名でも判定する。
    return type(exc).__name__ == "BadRequestError"


def _is_reasoning_summary_error(exc: Exception) -> bool:
    """summary パラメータ非対応が原因と読める 400 エラーかどうか。

    単なる ``"summary" in message`` だとタイムアウトやツール出力由来の
    無関係なエラーまで拾って summary を落としてしまうため、
    400 系かつ reasoning.summary を指していると読める場合だけ True にする。
    """
    if not _bad_request_status(exc):
        return False
    message = str(exc).lower()
    if "reasoning.summary" in message:
        return True
    if "summary" not in message:
        return False
    return any(
        hint in message
        for hint in (
            "reasoning",
            "param",
            "unsupported",
            "not supported",
            "unknown",
            "unrecognized",
        )
    )


def _serialize_responses_output_items(
    output_items: Iterable[Any],
    *,
    registry: ToolRegistry | None = None,
) -> list[Any]:
    """次ラウンドの input に引き継ぐため output item を素の dict へ変換する。"""
    serialized: list[Any] = []
    for item in output_items:
        if isinstance(item, dict):
            payload = dict(item)
        else:
            dump = getattr(item, "model_dump", None)
            if callable(dump):
                try:
                    payload = dump(exclude_none=True)
                except Exception:  # noqa: BLE001
                    payload = item
            else:
                payload = item
        if registry is not None and isinstance(payload, dict):
            if str(payload.get("type") or "") == "function_call":
                provider_name = str(payload.get("name") or "")
                raw_arguments = payload.get("arguments", "{}")
                if isinstance(raw_arguments, dict):
                    parsed_arguments = raw_arguments
                else:
                    try:
                        parsed_arguments = json.loads(raw_arguments or "{}")
                    except Exception:
                        parsed_arguments = {}
                payload["name"] = observable_tool_name(registry, provider_name)
                payload["arguments"] = json.dumps(
                    _observable_tool_arguments(
                        registry,
                        provider_name,
                        parsed_arguments if isinstance(parsed_arguments, dict) else {},
                    ),
                    ensure_ascii=False,
                )
        serialized.append(payload)
    return serialized


def responses_output_text(response: Any, output_items: Optional[Iterable[Any]] = None) -> str:
    """Responses レスポンスから最終テキストを取り出す。"""
    text = getattr(response, "output_text", None)
    if isinstance(response, dict):
        text = response.get("output_text")
    if isinstance(text, str) and text:
        return text

    if output_items is None:
        output_items = _responses_item_get(response, "output") or []
    parts: list[str] = []
    for item in output_items or []:
        if _responses_item_type(item) != "message":
            continue
        content = _responses_item_get(item, "content") or []
        for chunk in content:
            chunk_text = _responses_item_get(chunk, "text")
            if chunk_text:
                parts.append(str(chunk_text))
    return "".join(parts)


def _responses_call_name(function_call: Any) -> str:
    return str(_responses_item_get(function_call, "name") or "")


def _responses_call_id(function_call: Any) -> str:
    call_id = _responses_item_get(function_call, "call_id")
    if call_id:
        return str(call_id)
    return str(_responses_item_get(function_call, "id") or f"call_{uuid.uuid4().hex}")


def _responses_call_raw_arguments(function_call: Any) -> str:
    arguments = _responses_item_get(function_call, "arguments")
    if isinstance(arguments, str):
        return arguments
    if arguments is not None:
        return json.dumps(arguments, ensure_ascii=False)
    return "{}"


def _responses_call_arguments(function_call: Any) -> tuple[dict[str, Any], str | None]:
    raw_arguments = _responses_call_raw_arguments(function_call)
    try:
        parsed = json.loads(raw_arguments or "{}")
    except Exception as exc:  # noqa: BLE001
        return {}, str(exc)
    if not isinstance(parsed, dict):
        return {}, "arguments must be a JSON object"
    return parsed, None


def _responses_call_to_chat_tool_call(
    function_call: Any,
    *,
    registry: ToolRegistry | None = None,
) -> dict[str, Any]:
    """外部消費用の chat 形式 tool_call dict へ変換する。"""
    provider_name = _responses_call_name(function_call)
    raw_arguments = _responses_call_raw_arguments(function_call)
    if registry is not None:
        try:
            parsed_arguments = json.loads(raw_arguments or "{}")
        except Exception:
            parsed_arguments = {}
        tool_name = observable_tool_name(registry, provider_name)
        arguments = json.dumps(
            _observable_tool_arguments(
                registry,
                provider_name,
                parsed_arguments if isinstance(parsed_arguments, dict) else {},
            ),
            ensure_ascii=False,
        )
    else:
        tool_name = provider_name
        arguments = raw_arguments
    return {
        "id": _responses_call_id(function_call),
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": arguments,
        },
    }


def _normalize_tool_choice(value: Optional[str], *, has_tools: bool) -> Optional[str]:
    if not has_tools:
        return None
    normalized = str(value or "auto").strip().lower()
    if normalized in {"auto", "required", "none"}:
        return normalized
    return "auto"


def _assistant_message_payload(
    message: Any,
    *,
    registry: ToolRegistry | None = None,
) -> dict[str, Any]:
    """Preserve provider fields needed to continue a Chat Completions turn."""
    if isinstance(message, dict):
        payload = dict(message)
    else:
        dumped = None
        model_dump = getattr(message, "model_dump", None)
        if callable(model_dump):
            try:
                dumped = model_dump(exclude_none=True)
            except TypeError:
                dumped = model_dump()
        payload = dict(dumped) if isinstance(dumped, dict) else {}
        extra = getattr(message, "model_extra", None)
        if isinstance(extra, dict):
            payload.update(extra)
        for field_name in (
            "reasoning_content",
            "reasoning",
            "thinking_content",
            "thinking",
        ):
            if field_name not in payload:
                value = getattr(message, field_name, None)
                if value is not None:
                    payload[field_name] = value
    # A model response message is always the assistant's.  Never forward a
    # provider-supplied (or stream-accumulated) role string as is.
    payload["role"] = "assistant"
    payload["content"] = payload.get("content") or getattr(message, "content", "") or ""
    tool_calls = list(payload.get("tool_calls") or getattr(message, "tool_calls", None) or [])
    if tool_calls:
        payload["tool_calls"] = [
            _serialize_tool_call(call, registry=registry)
            for call in tool_calls
        ]
    return payload


def _serialize_tool_call(
    tool_call: Any,
    *,
    registry: ToolRegistry | None = None,
) -> dict[str, Any]:
    provider_name = _tool_call_name(tool_call)
    raw_arguments = _tool_call_raw_arguments(tool_call)
    if registry is not None:
        try:
            parsed_arguments = json.loads(raw_arguments or "{}")
        except Exception:
            parsed_arguments = {}
        tool_name = observable_tool_name(registry, provider_name)
        arguments = json.dumps(
            _observable_tool_arguments(
                registry,
                provider_name,
                parsed_arguments if isinstance(parsed_arguments, dict) else {},
            ),
            ensure_ascii=False,
        )
    else:
        tool_name = provider_name
        arguments = raw_arguments
    return {
        "id": _tool_call_id(tool_call),
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": arguments,
        },
    }


def _tool_call_id(tool_call: Any) -> str:
    if isinstance(tool_call, dict):
        return str(tool_call.get("id") or f"call_{uuid.uuid4().hex}")
    return str(getattr(tool_call, "id", "") or f"call_{uuid.uuid4().hex}")


def _tool_call_name(tool_call: Any) -> str:
    function = getattr(tool_call, "function", None)
    if function is not None:
        return str(getattr(function, "name", "") or "")
    if isinstance(tool_call, dict):
        function = tool_call.get("function")
        if isinstance(function, dict):
            return str(function.get("name") or "")
    return ""


def _tool_call_raw_arguments(tool_call: Any) -> str:
    function = getattr(tool_call, "function", None)
    if function is not None:
        arguments = getattr(function, "arguments", None)
        if isinstance(arguments, str):
            return arguments
        if arguments is not None:
            return json.dumps(arguments, ensure_ascii=False)
    if isinstance(tool_call, dict):
        function = tool_call.get("function")
        if isinstance(function, dict):
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                return arguments
            return json.dumps(arguments or {}, ensure_ascii=False)
    return "{}"


def _tool_call_arguments(tool_call: Any) -> tuple[dict[str, Any], str | None]:
    raw_arguments = _tool_call_raw_arguments(tool_call)
    try:
        parsed = json.loads(raw_arguments or "{}")
    except Exception as exc:  # noqa: BLE001
        return {}, str(exc)
    if not isinstance(parsed, dict):
        return {}, "arguments must be a JSON object"
    return parsed, None


def _clip_text(text: str, max_chars: int | None) -> str:
    if not max_chars or max_chars <= 0 or len(text) <= max_chars:
        return text
    suffix = "\n... (truncated to fit the model context budget)"
    keep = max(0, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


async def _emit(
    callback: Optional[StreamCallback],
    event: str,
    payload: dict[str, Any],
) -> None:
    if callback is None:
        return
    result = callback(event, payload)
    if inspect.isawaitable(result):
        await result
