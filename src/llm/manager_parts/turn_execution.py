"""AgentLLMClient のターン実行・agentic completion・provider state 管理 Mixin。

manager.py から責務分割したもの。メソッド本体のロジックは一切変更していない。
"""

import asyncio
import copy
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from dataclasses import replace
import inspect
import json
import logging
import re
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional

from ..native_runtime import (
    AgentDefinition as Agent,
    DEFAULT_MAX_TOOL_ROUNDS,
    NativeModelSettings as ModelSettings,
    begin_timing_id,
    emit_timing_event,
    native_tool_description,
    reset_timing_id,
)
from ..conversation_context import (
    PromptMessages,
    ProviderState,
    canonical_model_transcript_for_history,
    compact_model_transcript_for_history,
    project_prompt_cache_key,
    stable_cache_key,
)
from ..generation_policy import GenerationProfile, get_client_generation_policy
from ..provider_terminal import FAILED_TERMINAL_STATES, sanitize_terminal_evidence
from ..agentic_completion import (
    AUTHORITATIVE_TASK_MUTATION_TOOLS,
    DETERMINISTIC_TASK_MUTATION_TOOLS,
    _simple_task_request_is_explicit,
    agentic_completion_enabled,
    agentic_max_rounds,
    build_agentic_continuation_context,
    build_agentic_review_prompt,
    format_tool_execution_evidence,
    parse_agentic_review_decision,
    render_messages_for_review,
    requested_deterministic_task_mutation_tools,
    required_project_mutation_tools_missing,
    run_agentic_completion_loop_async,
    tool_names_can_write_files,
    successful_empty_task_search,
    _simple_task_has_unexpected_successful_mutation,
    _simple_task_post_create_has_blocked_work,
    tool_loop_completion_confirmed,
    generation_failure_is_terminal,
    generation_failure_from_stopped_reason,
    generation_failure_kind,
)
from ..agent_runtime import build_tool_hint_context_async
from ..context_snapshot import (
    capture_context_manifest_before_context_clear,
    context_manifest_metadata,
    sanitized_snapshot_series,
)
from ...assistant.direct_social_turn import is_direct_social_turn
from ...assistant.post_response_work import schedule_deferred_session_index
from ..tool_exposure import filtered_registry_for_client
from ..tool_packs import (
    ensure_load_tool_pack_tool,
    pre_route_tool_pack_for_request,
)
from ..tool_policy import (
    command_capability_active,
)
from ..specialist_delegate import (
    reset_runtime_specialist_provider,
    set_runtime_specialist_provider,
)
from ..generation_policy import (
    reset_current_generation_policy,
    set_current_generation_policy,
)
from ..tool_policy import (
    append_current_user_input_update,
    get_current_user_input,
    reset_current_user_input,
    set_current_user_input,
)
from ...services.project_context import (
    format_project_context_for_chat_prompt,  # noqa: F401
    get_runtime_project_context,
    reset_runtime_project_context,
    sanitize_project_context_for_chat,
    set_runtime_project_context,
)
from ...services.agent_run_service import (
    get_current_agent_run_id,
    redact_sensitive_model_transcript,
)
from ...services.runtime_policy_utils import (
    reset_current_continuation_state,
    set_current_continuation_state,
)
from ...services.turn_context import get_turn_context, usage_ledger_suppressed
from ...persona_slot import current as persona
from ...services.outbound_privacy_service import (
    OutboundPrivacyGateway,
    reset_privacy_policy_context,
    set_privacy_policy_context,
)
from ..generation_cancellation import (
    GenerationInterrupted,
    PlanningInteractionTerminated,
    reset_current_generation_mutation_gate,
    set_current_generation_mutation_gate,
)
from ..runtime_tool_registry import build_runtime_tool_registry
from ...tools.core import safe_argument_rejection, safe_authority_denial
from ..unified_turn_runtime import (
    ToolNoProgressGuard,
    activate_tool_no_progress_guard,
)

logger = logging.getLogger(__name__)

# Unlike the public generation-policy contextvar, this variable is only set
# by ``_generate_async`` and therefore carries explicit turn provenance.  A
# caller that merely inherited a stale contextvar must not override the
# current client's policy for a new direct/native entry.
_native_generation_policy_snapshot: ContextVar[Any | None] = ContextVar(
    "aoitalk_native_generation_policy_snapshot",
    default=None,
)
# Native completion review callbacks run in the same task as their native
# runner invocation.  Keep the result that belongs to that task here instead
# of making the callback read the client's mutable ``_last_*`` attributes.  A
# ``None`` value means that the caller did not establish a turn scope (for
# example a direct low-level ``_run_once_with_agent`` call).
_native_turn_result_snapshot: ContextVar[dict[str, Any] | None] = ContextVar(
    "aoitalk_native_turn_result_snapshot",
    default=None,
)

_NATIVE_WORK_MAX_TOOL_ROUNDS = 120
_NATIVE_RUNNER_LOCK_INIT = threading.Lock()
_NATIVE_GENERATION_LOCK_INIT = threading.Lock()

StreamCallback = Callable[[str, Dict[str, Any]], Awaitable[None]]
SteeringCallback = Callable[[], Awaitable[List[str]]]

_OWNER_PROGRESS_EVENTS = frozenset(
    {
        "assistant_text",
        "thinking",
        "tool_start",
        "tool_end",
        "llm_timing",
        "generation_phase",
    }
)
_OWNER_PROGRESS_EVENT_KEYS: dict[str, frozenset[str]] = {
    "generation_phase": frozenset({"phase"}),
    "assistant_text": frozenset({"text", "round"}),
    "thinking": frozenset({"text", "kind", "round"}),
    "tool_start": frozenset(
        {"tool", "tool_args", "operation_id", "tool_call_id", "message"}
    ),
    "tool_end": frozenset(
        {
            "tool",
            "tool_args",
            "operation_id",
            "tool_call_id",
            "tool_result",
            "message",
            "executed",
            "synthetic",
            "not_executed",
        }
    ),
    "llm_timing": frozenset(
        {
            "stage",
            "phase",
            "request_id",
            "request_type",
            "elapsed_ms",
            "response_present",
            "response_id_present",
            "response_type",
            "choices_type",
            "choices_is_none",
            "choice_count",
            "finish_reason",
            "finish_reason_present",
            "finish_reason_known",
            "tool_call_count",
            "usage_present",
            "timings_present",
            "content_length",
            "reasoning_length",
            "reasoning_close_retry_effective",
            "reasoning_close_retry_provenance",
            "diagnostic_failed",
            "model",
            "provider",
            "evidence_kind",
            "run_id",
            "turn_role",
            "request_ordinal",
            "sender_attempt_ordinal",
            "catalog_channel",
            "sorted_tool_names",
            "catalog_names_sha256",
            "read_chat_session_present",
            "expected_control_names",
            "missing_control_names",
            "total_name_count",
            "list_truncated",
            "catalog_complete",
            "proof_status",
            "media_registered",
            "media_runtime_available",
            "media_advertised",
            "media_prefilter_candidate",
            "media_bound_aoi_tools",
            "media_client_ids_permit",
            "media_bound_ids_permit",
            "media_revision_permits",
            "media_scope_permits",
            "media_strict_filter_active",
            "media_strict_permits",
            "media_planning_filter_active",
            "media_native_enabled",
            "media_context_suppressed",
            "media_suppressed_scope_permits",
            "expected_controls_known",
            "actual_sender_entered",
            "sdk_call_boundary_reached",
            "wire_max_tokens",
            "round",
            "tool_count",
            "input_chars",
            "message_count",
            "tool",
            "tool_call_id",
            "success",
            "error_code",
            "input_tokens",
            "output_tokens",
            "bytes_received",
            "events_received",
            "last_event_type",
        }
    ),
}
_OWNER_TOOL_RESULT_KEYS = frozenset(
    {
        "tool",
        "arguments",
        "output",
        "error",
        "success",
        "mutation_confirmed",
        "tool_call_id",
        "executed",
        "synthetic",
        "not_executed",
        "argument_rejection",
        # Why a call failed or was refused.  Without these the durable
        # AgentRun receipt records every refusal as ``tool_execution_failed``.
        "authority_denial",
        "error_code",
        "outcome",
        "system_failure",
    }
)
_OWNER_TOOL_RESULT_CODE_RE = re.compile(r"[a-z][a-z0-9_:.-]{1,95}")
_OWNER_PROGRESS_TEXT_LIMIT = 12_000


def _owner_progress_payload(
    event_type: str,
    payload: Any,
) -> dict[str, Any] | None:
    """Project native work progress before it crosses the outer callback."""

    if event_type not in _OWNER_PROGRESS_EVENTS:
        return None
    source = payload if isinstance(payload, dict) else {}
    allowed = _OWNER_PROGRESS_EVENT_KEYS[event_type]
    projected: dict[str, Any] = {}
    for key in allowed:
        if key not in source:
            continue
        value = source[key]
        if key in {"tool_args", "arguments"}:
            projected[key] = dict(value) if isinstance(value, dict) else {}
        elif key == "tool_result":
            result = value if isinstance(value, dict) else {}
            projected_result: dict[str, Any] = {}
            for result_key, result_value in result.items():
                if result_key not in _OWNER_TOOL_RESULT_KEYS:
                    continue
                if result_key == "arguments":
                    if isinstance(result_value, dict):
                        projected_result[result_key] = dict(result_value)
                    continue
                if result_key in {"executed", "synthetic", "not_executed"}:
                    if isinstance(result_value, bool):
                        projected_result[result_key] = result_value
                    continue
                if result_key == "argument_rejection":
                    # Fixed server code and digests only; anything else drops.
                    rejection = safe_argument_rejection(result_value)
                    if rejection:
                        projected_result[result_key] = rejection
                    continue
                if result_key == "authority_denial":
                    denial = safe_authority_denial(result_value)
                    if denial:
                        projected_result[result_key] = denial
                    continue
                if result_key in {"error_code", "outcome"}:
                    # Fixed server codes only; free text never crosses here.
                    if isinstance(result_value, str) and _OWNER_TOOL_RESULT_CODE_RE.fullmatch(result_value):
                        projected_result[result_key] = result_value
                    continue
                if result_key == "system_failure":
                    if isinstance(result_value, bool):
                        projected_result[result_key] = result_value
                    continue
                if result_key in {"output", "error"} and result_value is not None:
                    projected_result[result_key] = str(result_value)[
                        :_OWNER_PROGRESS_TEXT_LIMIT
                    ]
                else:
                    projected_result[result_key] = result_value
            projected[key] = projected_result
        elif key in {"executed", "synthetic", "not_executed"}:
            if isinstance(value, bool):
                projected[key] = value
        elif key in {
            "sorted_tool_names",
            "expected_control_names",
            "missing_control_names",
        }:
            if isinstance(value, (list, tuple)):
                if all(isinstance(item, str) for item in value):
                    projected[key] = [
                        item.strip()[:128]
                        for item in value[:128]
                        if item.strip()
                    ]
                else:
                    projected[key] = None
        elif isinstance(value, str):
            projected[key] = value[:_OWNER_PROGRESS_TEXT_LIMIT]
        elif isinstance(value, (bool, int, float)) or value is None:
            projected[key] = value
    return projected








def _configure_turn_context_snapshot(client: Any, runner: Any) -> None:
    """Describe turn-local injected blocks separately from the user message."""
    from ..context_snapshot import component, context_bundle_components

    rendered_bundle, bundle_parts = context_bundle_components(
        getattr(client, "_current_context_bundle", None)
    )
    dynamic_context = list(
        getattr(client, "_current_prompt_dynamic_context", []) or []
    )
    exclusions: list[str] = []
    dynamic_parts: list[dict[str, Any]] = []
    includes_bundle = False
    for label, raw_text in dynamic_context:
        text = str(raw_text or "").strip()
        if not text:
            continue
        block = f"[{label}]\n{text}"
        exclusions.append(block)
        normalized_label = str(label or "").casefold()
        if "contextbundle" in normalized_label:
            includes_bundle = True
            dynamic_parts.append(
                component(
                    "prompt_scaffolding",
                    "ContextBundle wrapper",
                    f"[{label}]\n",
                    source="prompt composer",
                    selection_reason="labels the injected ContextBundle",
                    selected_chars=len(f"[{label}]\n"),
                )
            )
        elif "memory" in normalized_label:
            dynamic_parts.append(
                component(
                    "past_conversation_recall",
                    "Past conversation recall",
                    block,
                    source="CrossSessionMemory semantic search",
                    selection_reason="explicit_past_reference_intent",
                    duration_ms=getattr(
                        client,
                        "_current_memory_recall_duration_ms",
                        None,
                    ),
                    selected_chars=len(block),
                )
            )
        elif "tool" in normalized_label:
            dynamic_parts.append(
                component(
                    "tool_hints",
                    "Current tool hints",
                    block,
                    source="runtime tool registry",
                    selection_reason="tools available for current generation purpose",
                    duration_ms=getattr(
                        client,
                        "_current_tool_hint_duration_ms",
                        None,
                    ),
                    selected_chars=len(block),
                )
            )
        elif "project" in normalized_label:
            dynamic_parts.append(
                component(
                    "project_context",
                    "Current Project Context",
                    block,
                    source="runtime project context",
                    selection_reason="selected project for current turn",
                    selected_chars=len(block),
                )
            )

    if exclusions:
        user_input_wrapper = "[Current user input]\nCurrent user request:\n"
        separators = "\n\n" * len(exclusions)
        current_user_scaffolding = f"{separators}{user_input_wrapper}"
        exclusions.append(current_user_scaffolding)
        dynamic_parts.append(
            component(
                "prompt_scaffolding",
                "Current user input wrapper",
                current_user_scaffolding,
                source="prompt composer",
                selection_reason="separates injected context from user input",
                selected_chars=len(current_user_scaffolding),
            )
        )

    runner.snapshot_rendered_bundle = ""
    runner.snapshot_bundle_components = bundle_parts if includes_bundle else []
    runner.snapshot_excluded_texts = exclusions
    runner.snapshot_dynamic_components = dynamic_parts


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if hasattr(config, "get"):
        try:
            value = config.get(key, None)
        except TypeError:
            value = config.get(key)
        if value is not None:
            return value
    if isinstance(config, dict):
        current: Any = config
        for part in key.split("."):
            if not isinstance(current, dict) or part not in current:
                return default
            current = current[part]
        return current
    return default


def _turn_tool_record_name(record: Any) -> str:
    """Return a normalized tool name from native or compatibility records."""

    if isinstance(record, dict):
        for key in ("tool", "name", "tool_name"):
            value = str(record.get(key) or "").strip()
            if value:
                return value
        return ""
    for attribute in ("tool", "name", "tool_name"):
        value = str(getattr(record, attribute, "") or "").strip()
        if value:
            return value
    return ""


def _turn_tool_record_result(record: Any) -> Any:
    if isinstance(record, dict):
        if record.get("result") is not None:
            return record.get("result")
        if record.get("output") is not None:
            return record.get("output")
        return record.get("model_output")
    result = getattr(record, "result", None)
    if result is not None:
        return result
    result = getattr(record, "output", None)
    if result is not None:
        return result
    return getattr(record, "model_output", None)


def _turn_tool_record_arguments(record: Any) -> dict[str, Any]:
    raw = (
        record.get("arguments")
        if isinstance(record, dict)
        else getattr(record, "arguments", None)
    )
    return dict(raw) if isinstance(raw, dict) else {}


def _turn_tool_result_payload(record: Any) -> Any:
    result = _turn_tool_record_result(record)
    if isinstance(result, (dict, list)):
        return result
    text = str(result or "").strip()
    if not text or text[0] not in "[{":
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _turn_success_marker(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {
        "1",
        "true",
        "yes",
        "ok",
        "success",
        "succeeded",
    }


def _turn_tool_record_successful(record: Any) -> bool:
    """Classify a record without trusting a stale/implicit success marker."""

    if isinstance(record, dict):
        explicit = record.get("successful")
        if explicit is None:
            explicit = record.get("success")
        error = record.get("error")
        if error in (None, ""):
            error = record.get("failure") or record.get("error_message")
    else:
        explicit = getattr(record, "successful", None)
        if explicit is None:
            explicit = getattr(record, "success", None)
        error = getattr(record, "error", None)
        if error in (None, ""):
            error = getattr(record, "failure", None)
    # A contradictory success marker plus an error is not a usable receipt.
    # Prefer fail-closed semantics over trusting whichever field happened to
    # be populated first by a provider adapter.
    if str(error or "").strip():
        return False
    explicit_marker = _turn_success_marker(explicit)
    if explicit_marker is False:
        return False

    result = _turn_tool_record_result(record)
    if isinstance(result, dict):
        if (
            _turn_success_marker(result.get("success")) is False
            or str(result.get("error") or "").strip()
        ):
            return False
    payload = _turn_tool_result_payload(record)
    if isinstance(payload, dict) and (
        _turn_success_marker(payload.get("success")) is False
        or str(payload.get("error") or "").strip()
    ):
        return False
    lowered = str(result or "").strip().casefold()
    return not lowered.startswith(
        (
            "error:",
            "tool execution error:",
            "tool not found:",
        )
    )


def _turn_task_result_payload(record: Any) -> dict[str, Any] | None:
    """Unwrap common task-tool result envelopes for postcondition checks."""

    payload = _turn_tool_result_payload(record)
    if not isinstance(payload, dict):
        return None
    for key in ("task", "data", "item", "result"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            # Preserve top-level success/id fields when an envelope only puts
            # task attributes in the nested object.
            merged = dict(payload)
            merged.update(nested)
            return merged
    return payload


def _turn_task_record_postcondition_verified(record: Any) -> bool:
    """Check that a successful deterministic mutation returned usable state.

    The native tool result is the authoritative receipt only when it contains
    a success payload and (for task create/update) a durable task identifier.
    When a requested field is echoed by the service, it must match the
    arguments sent to the tool; this prevents a generic ``success`` string
    from being treated as proof of the requested schedule/title.
    """

    if not _turn_tool_record_successful(record):
        return False
    name = _turn_tool_record_name(record).casefold()
    if name not in DETERMINISTIC_TASK_MUTATION_TOOLS:
        return False
    payload = _turn_task_result_payload(record)
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is False:
        return False
    arguments = _turn_tool_record_arguments(record)
    if name in {"create_task", "update_task", "delete_task", "assign_task", "schedule_task"}:
        task_id = payload.get("id") or payload.get("task_id")
        if not task_id:
            return False
    requested_title = str(arguments.get("title") or "").strip()
    if name == "create_task" and not requested_title:
        return False
    if requested_title and (
        "title" not in payload
        or str(payload.get("title") or "").strip() != requested_title
    ):
        return False
    # The authoritative fast path is intentionally limited to the fields
    # whose Task.to_dict projection is stable across providers.  Recurrence,
    # assignee, and opt-in auto-close mutations retain the normal verifier
    # route until their nested receipt schemas are independently validated.
    if (
        bool(arguments.get("auto_close_on_due"))
        or str(arguments.get("assignee_ids") or "").strip()
        or str(arguments.get("recurrence_rrule") or "").strip()
    ):
        return False
    # Compare fields only when the result exposes them.  Some compatibility
    # providers return a compact receipt (success + id); the durable native
    # task service returns the full task and is checked field-by-field.  A
    # compact receipt remains valid only when no concrete task field was
    # requested; requested schedule/description fields must be echoed.
    field_aliases = {
        "title": ("title",),
        "description": ("description",),
        "start_at": ("start_at", "starts_at"),
        "end_at": ("end_at", "ends_at"),
        "due_date": ("due_date",),
        "all_day": ("all_day",),
        "project": ("project", "project_id"),
        "project_id": ("project_id", "project"),
        "parent_task_id": ("parent_task_id", "parent_id"),
        "status": ("status",),
        "priority": ("priority",),
    }
    observed_fields = {
        alias
        for aliases in field_aliases.values()
        for alias in aliases
        if alias in payload
    }
    if not observed_fields:
        if any(
            arguments.get(key) not in (None, "")
            for key in (
                "description",
                "title",
                "start_at",
                "end_at",
                "due_date",
                "parent_task_id",
                "all_day",
                "project",
                "project_id",
            )
        ):
            return False
        return True

    def _normalized_expected_value(key: str, value: Any) -> str:
        text = str(value).strip()
        if key in {"start_at", "end_at"}:
            candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
            try:
                # Task tools persist wall-clock datetimes without timezone;
                # compare the normalized naive ISO representation rather than
                # treating an equivalent ``Z``/offset spelling as different.
                parsed = datetime.fromisoformat(candidate)
                return parsed.replace(tzinfo=None).isoformat()
            except (TypeError, ValueError):
                return text.casefold()
        if key == "due_date":
            return text[:10].casefold()
        if key == "status":
            # The tool accepts spellings such as ``completed`` and stores the
            # canonical status; compare what both sides mean, not how they are written.
            try:
                from ...services.task_management._shared import normalize_task_status

                return normalize_task_status(text)
            except Exception:
                return text.casefold()
        if key == "priority":
            try:
                from ...services.task_management._shared import normalize_priority

                return normalize_priority(text)
            except Exception:
                return text.casefold()
        return text.casefold()

    # ``due_date`` is normalized by the task tool into a date-only start_at
    # plus all_day=True, so a service result need not expose a dedicated
    # due_date key.  Validate the normalized representation explicitly.
    requested_due_date = arguments.get("due_date")
    if requested_due_date not in (None, ""):
        observed_due_date = payload.get("due_date")
        if observed_due_date in (None, ""):
            observed_due_date = payload.get("start_at")
        if observed_due_date in (None, ""):
            return False
        if str(observed_due_date).strip()[:10].casefold() != str(
            requested_due_date
        ).strip()[:10].casefold():
            return False
        if "all_day" not in payload or not bool(payload.get("all_day")):
            return False

    for argument_key, aliases in field_aliases.items():
        if argument_key == "due_date" and requested_due_date not in (None, ""):
            continue
        expected = arguments.get(argument_key)
        if argument_key == "all_day" and arguments.get("due_date") not in (
            None,
            "",
        ):
            expected = True
        if expected in (None, ""):
            continue
        observed_key = next((key for key in aliases if key in payload), None)
        if observed_key is None:
            # A compact success receipt is insufficient when the caller sent
            # a concrete field.  The mutation may have succeeded in the
            # database, but without the requested field echoed back there is
            # no authoritative postcondition proof for this turn.
            return False
        observed = payload.get(observed_key)
        if argument_key == "all_day":
            if bool(observed) != bool(expected):
                return False
            continue
        if argument_key in {"project", "project_id"}:
            observed_project_id = str(payload.get("project_id") or "").strip()
            observed_project_name = str(
                payload.get("project_name") or payload.get("project") or ""
            ).strip()
            if argument_key == "project_id":
                if not observed_project_id or observed_project_id.casefold() != str(
                    expected
                ).strip().casefold():
                    return False
            elif str(expected).strip().casefold() not in {
                observed_project_id.casefold(),
                observed_project_name.casefold(),
            }:
                return False
            continue
        if (
            argument_key in {"start_at", "end_at"}
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(expected).strip())
        ):
            # A date-only request moves the day and keeps the stored time of day.
            if str(observed).strip()[:10] != str(expected).strip():
                return False
            continue
        if _normalized_expected_value(argument_key, observed) != (
            _normalized_expected_value(argument_key, expected)
        ):
            return False
    return True


def _turn_requested_task_mutation_tools(user_input: Any) -> set[str]:
    """The deterministic Task mutations the producer tracks for this request.

    Only an explicit create request is tracked: for every other wording
    (``<Task> を完了にして``, a reschedule, a delete) this is empty and the
    published evidence carries no required tool.
    """

    request_text = str(user_input or "")
    if request_text.strip() and not _simple_task_request_is_explicit(request_text):
        return set()
    try:
        requested = requested_deterministic_task_mutation_tools(request_text)
    except Exception:  # noqa: BLE001 - compatibility clients may omit policy
        requested = set()
    required = {
        str(name).strip().casefold()
        for name in requested
        if str(name).strip().casefold() in DETERMINISTIC_TASK_MUTATION_TOOLS
    }
    # A primary create/update mutation carries its schedule fields;
    # requiring a second schedule_task call would amplify a simple
    # task request and is already excluded by the missing-mutation
    # guard in agentic_completion.py.
    if {"create_task", "update_task"}.intersection(required):
        required.discard("schedule_task")
    return required


class TurnExecutionMixin:
    """native runtime ターン実行、agentic completion ループ、steering、状態遷移。"""

    def _run_async_safe(
        self,
        user_input: str,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
        image_data: dict | None = None,
    ) -> str:
        """Safely run async code in a new event loop"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        try:
            return loop.run_until_complete(
                self._generate_async(
                    user_input,
                    stream_callback=stream_callback,
                    steering_callback=steering_callback,
                    image_data=image_data,
                )
            )
        finally:
            loop.close()
            asyncio.set_event_loop(None)

    async def _consume_steering_instructions(
        self, steering_callback: Optional[SteeringCallback]
    ) -> List[str]:
        if not steering_callback:
            return []
        try:
            result = steering_callback()
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, str):
                result = [result]
            if not isinstance(result, list):
                return []
            return [str(item).strip() for item in result if str(item).strip()]
        except Exception as exc:
            print(f"[AgentLLMClient] 追加指示の取得に失敗しました: {exc}")
            return []

    async def _append_pending_steering_to_context(
        self,
        context: str,
        steering_callback: Optional[SteeringCallback],
        stream_callback: Optional[StreamCallback],
    ) -> str:
        instructions = await self._consume_steering_instructions(steering_callback)
        if not instructions:
            return context
        append_current_user_input_update("\n".join(instructions))
        if stream_callback:
            await stream_callback(
                "status_update",
                {
                    "status": "steering_applied",
                    "message": "追加指示を反映します",
                },
            )
        instruction_block = "\n".join(f"- {instruction}" for instruction in instructions)
        if isinstance(context, list):
            updated = PromptMessages(dict(item) for item in context)
            if updated and updated[-1].get("role") == "user":
                updated[-1]["content"] = (
                    f"{updated[-1].get('content') or ''}\n\n追加指示:\n{instruction_block}"
                )
            return updated
        return f"{context}\n\n追加指示:\n{instruction_block}"

    def _agentic_completion_enabled(self, user_input: str | None = None) -> bool:
        if not getattr(self, "_native_tools_enabled", True):
            return False
        return agentic_completion_enabled(self, user_input)

    def _legacy_reasoning_manager_allowed_for_turn(
        self,
        available_tools: List[str],
    ) -> bool:
        """Keep legacy planning out of the native tool-capable Main chat path.

        PlanningPolicy and the native agentic loop already own planning,
        approval, continuation, and tool execution.  The legacy
        ReasoningManager is retained only for compatibility turns where no
        effective native tool is available.
        """

        if not getattr(self, "reasoning_manager", None):
            return False
        policy = self._snapshot_generation_policy()
        return not (
            getattr(self, "_native_tools_enabled", True)
            and bool(available_tools)
            and bool(getattr(policy, "discretionary_tool_loop_enabled", False))
        )

    def _snapshot_generation_policy(self) -> Any:
        """Capture the generation policy consistently for one native entry.

        ``_generate_async`` binds the turn policy in a private context
        variable before any asynchronous work.  Direct/native bridge callers
        may not have that binding, so they use the client's current policy.
        The returned policy is immutable and callers keep it in a local
        variable for the rest of the turn; no later mutation of the shared
        client can change the budget.
        """
        turn_policy = _native_generation_policy_snapshot.get()
        if turn_policy is not None:
            return turn_policy
        return get_client_generation_policy(self)

    def _generation_policy_client(self, generation_policy: Any) -> Any:
        """Build an immutable-shaped client view for policy-only helpers."""
        return SimpleNamespace(
            config=getattr(self, "config", None),
            generation_policy=generation_policy,
        )

    def _agentic_max_rounds(
        self,
        user_input: str | None = None,
        *,
        generation_policy: Any | None = None,
    ) -> int:
        """Resolve the review/work budget from a turn-local policy snapshot.

        ``generation_policy`` is normally captured before entering the native
        runner.  The LLM client is shared by several dispatch paths and its
        ``generation_policy`` attribute is mutable, so consulting it after
        asynchronous setup can accidentally downgrade an autonomous turn to
        the chat budget.  ``agentic_max_rounds`` only needs ``config`` and
        ``generation_policy`` from the client; a tiny immutable-shaped proxy
        keeps that calculation local without mutating the shared client.
        """
        if generation_policy is None:
            return agentic_max_rounds(self, user_input)
        return agentic_max_rounds(
            self._generation_policy_client(generation_policy),
            user_input,
        )

    def _native_tool_round_budget(self, *, generation_policy: Any) -> int:
        """Resolve the native tool-loop budget from profile/config only.

        The outer agentic review loop intentionally treats managed-workspace
        prompts as a short bounded verification pass.  That rule must not
        leak into the native tool loop: an autonomous work turn still needs
        its work budget even when its Japanese prompt contains workspace
        wording.  This resolver therefore never inspects ``user_input``.
        """

        def _config_int(key: str, default: int) -> int:
            raw_value = _config_get(self.config, key, None)
            try:
                return max(1, int(raw_value)) if raw_value is not None else default
            except (TypeError, ValueError):
                return default

        base_budget = _config_int(
            "agentic_completion.max_tool_rounds",
            DEFAULT_MAX_TOOL_ROUNDS,
        )
        profile = getattr(generation_policy, "profile", None)
        if profile in {
            GenerationProfile.ASSISTED_WORK,
            GenerationProfile.AUTONOMOUS_WORK,
        }:
            profile_budget = _config_int(
                f"agentic_completion.{profile.value}_max_rounds",
                _NATIVE_WORK_MAX_TOOL_ROUNDS,
            )
            work_budget = _config_int(
                "agentic_completion.work_max_rounds",
                _NATIVE_WORK_MAX_TOOL_ROUNDS,
            )
            return max(base_budget, work_budget, profile_budget)
        return base_budget

    def _native_runner_thread_lock(self) -> threading.Lock:
        """Return one client-wide lock shared by all event loops/threads."""
        lock = getattr(self, "_native_runner_thread_lock_instance", None)
        if lock is None:
            # The initialization guard matters when sync callers create a new
            # event loop in separate threads at the same time.
            with _NATIVE_RUNNER_LOCK_INIT:
                lock = getattr(self, "_native_runner_thread_lock_instance", None)
                if lock is None:
                    lock = threading.Lock()
                    self._native_runner_thread_lock_instance = lock
        return lock

    def _native_generation_thread_lock(self) -> threading.Lock:
        """Return the client-wide lock for a complete ``_generate_async`` turn."""
        lock = getattr(self, "_native_generation_thread_lock_instance", None)
        if lock is None:
            with _NATIVE_GENERATION_LOCK_INIT:
                lock = getattr(self, "_native_generation_thread_lock_instance", None)
                if lock is None:
                    lock = threading.Lock()
                    self._native_generation_thread_lock_instance = lock
        return lock

    @asynccontextmanager
    async def _native_runner_lock_scope(self):
        """Acquire the client-wide runner lock without blocking an event loop.

        A regular ``threading.Lock`` is intentional here: ``asyncio.Lock`` is
        bound to one event loop, while an AgentLLMClient can be reached from
        sync bridge threads that each create their own loop.  Non-blocking
        polling keeps those loops responsive and is cancellation-safe because
        no worker thread can acquire the lock after the coroutine is gone.
        """
        lock = self._native_runner_thread_lock()
        while not lock.acquire(blocking=False):
            await asyncio.sleep(0.005)
        try:
            yield
        finally:
            lock.release()

    @asynccontextmanager
    async def _native_generation_lock_scope(self):
        """Serialize complete client turns without blocking event-loop threads.

        The native runner lock above protects the mutable runner object.  The
        broader generation lock additionally covers history/provider/session
        attributes that are read and written around the runner.  It is a
        separate lock so callers that only use the low-level native bridge do
        not form a lock-order cycle with ``_generate_async``.
        """
        lock = self._native_generation_thread_lock()
        while not lock.acquire(blocking=False):
            await asyncio.sleep(0.005)
        try:
            yield
        finally:
            lock.release()

    def _parse_agentic_review_decision(self, content: str) -> dict[str, str]:
        return parse_agentic_review_decision(content)

    def _build_agentic_review_prompt(
        self,
        *,
        original_context: str,
        latest_response: str,
        round_index: int,
        user_input: str | None = None,
    ) -> str:
        return build_agentic_review_prompt(
            original_context=original_context,
            latest_response=latest_response,
            round_index=round_index,
            user_input=user_input,
        )

    def _build_agentic_continuation_context(
        self,
        *,
        original_context: str,
        latest_response: str,
        decision: dict[str, str],
    ) -> str:
        return build_agentic_continuation_context(
            original_context=original_context,
            latest_response=latest_response,
            decision=decision,
        )

    async def _run_once_with_agent(
        self,
        agent: Agent,
        context: str,
        stream_callback: Optional[StreamCallback] = None,
        required_tool_name: Optional[str] = None,
        generation_policy: Any | None = None,
        tool_free: bool = False,
    ) -> str:
        turn = get_turn_context()
        private_window = persona().private_window()
        suppress_automatic_context = bool(
            getattr(turn, "suppress_automatic_context", False) or private_window is not None
        )
        turn_snapshot = _native_turn_result_snapshot.get()
        usage_batch_id = uuid.uuid4().hex
        if isinstance(turn_snapshot, dict):
            # One AgentRun may contain several tool/review generations. Keep
            # a stable ID for this NativeRunResult batch so the outer loop's
            # terminal publication can repeat the last snapshot idempotently.
            turn_snapshot["native_usage_batch_id"] = usage_batch_id
        effective_user_id = str(
            getattr(turn, "user_id", None)
            or self._get_session_user_id()
            or ""
        )
        effective_session_id = str(
            getattr(turn, "session_id", None)
            or self.current_session_id
            or ""
        )
        effective_project_id = (
            None if suppress_automatic_context else self.current_project_id
        )
        # A reserved Help turn is a controller request, not a continuation of
        # the provider conversation.  Keep the runner's ordinary state so it
        # can be restored after this turn, while forcing this invocation to
        # use a stateless request with no provider-managed response id.
        runner_state_snapshot: tuple[Any, Any, Any, Any] | None = None
        if suppress_automatic_context:
            runner_state_snapshot = (
                getattr(self._turn_runner, "conversation_state_mode", None),
                getattr(self._turn_runner, "provider_state", None),
                getattr(self._turn_runner, "prompt_cache_key", None),
                getattr(self._turn_runner, "prompt_cache_retention", None),
            )
        run_generation_policy = (
            generation_policy
            if generation_policy is not None
            else self._snapshot_generation_policy()
        )
        # CompletionVerifier is a single model pass.  Keep its native runner
        # scope independent of an autonomous work budget; ``tool_free`` also
        # makes the native runner reject tools even if a resolver is present.
        native_tool_round_budget = (
            0
            if tool_free
            else self._native_tool_round_budget(
                generation_policy=run_generation_policy,
            )
        )
        # Cache fingerprints must describe the same effective schemas sent to
        # the provider, not the full registry held by ``agent.tools``.  The
        # latter includes deferred Apps/media definitions and can
        # retain stale contextual entries when a fixed provider registry is
        # reused across turns.  Required-tool turns intentionally keep their
        # already narrow allowlist.
        cache_tools = (
            []
            if tool_free or suppress_automatic_context
            else list(getattr(agent, "tools", []))
        )
        if (
            not tool_free
            and required_tool_name is None
            and not suppress_automatic_context
        ):
            try:
                cache_tools = list(self._get_effective_tools_for_current_session())
            except Exception:  # noqa: BLE001 - preserve legacy lightweight clients
                cache_tools = list(getattr(agent, "tools", []))
        tool_schemas = [
            {
                "type": "function",
                "name": str(getattr(tool, "name", "")),
                # Request-local contextual delegates keep the same function
                # name/JSON parameters while their roster description changes
                # with General/App activation.  Include that text in
                # the cache fingerprint so a prior turn cannot reuse a stale
                # Team roster prompt.
                "description": native_tool_description(tool),
                "parameters": tool.to_json_schema(),
            }
            for tool in cache_tools
        ]
        prompt_cache_key = project_prompt_cache_key(
            user_id=effective_user_id,
            session_id=effective_session_id,
            project_id=effective_project_id,
            character=self.character_name,
            model=str(agent.model or self.model_name),
            system_prompt=str(agent.instructions or ""),
            tool_schemas=tool_schemas,
            provider=self.provider_label,
            stable_context=(
                []
                if suppress_automatic_context
                else getattr(self, "_current_prompt_stable_context", [])
            ),
            context_revision=getattr(self, "_current_project_cache_revision", ""),
            branch_fingerprint=str(getattr(self, "current_edit_message_id", None) or "default-branch"),
            summary_version=int(getattr(self.history_manager, "summary_version", 0) or 0),
            server_instance=str(getattr(self, "session_metadata", {}).get("server_instance") or "default-instance"),
        )
        state_fingerprint = stable_cache_key(
            user_id=effective_user_id,
            session_id=effective_session_id,
            project_id=effective_project_id,
            character=self.character_name,
            model=str(agent.model or self.model_name),
            system_prompt=str(agent.instructions or ""),
            tool_schemas=tool_schemas,
            provider=self.provider_label,
            # Provider-managed previous_response_id must never bridge an OFF,
            # ACL/revision, model, tool, or stable-prefix boundary.
            branch_fingerprint=(
                f"{getattr(self, 'current_edit_message_id', None) or 'default-branch'}"
                f":{prompt_cache_key}"
            ),
            summary_version=int(getattr(self.history_manager, "summary_version", 0) or 0),
            server_instance=str(getattr(self, "session_metadata", {}).get("server_instance") or "default-instance"),
        )
        state: ProviderState
        state_mode_before: str
        state_was_invalidated: bool
        provider_state_mode_after: str
        provider_state_to_persist: dict[str, Any]
        # Capture the history checkpoint while the runner lock is held.  The
        # usage persistence below intentionally stays outside that lock, so a
        # concurrent turn must not change the base transcript used to merge
        # this result.
        authoritative_before: list[dict[str, Any]]
        active_before: list[dict[str, Any]]
        async with self._native_runner_lock_scope():
            # All mutable runner/provider state belongs inside the same
            # client-wide scope as max_tool_rounds.  A waiting turn must not
            # overwrite the active turn's context snapshot or provider state
            # before the active request has finished.
            state_mode_before = (
                "stateless" if suppress_automatic_context else self._provider_state_mode
            )
            # Re-scope reversible aliases to the active conversation.  The
            # gateway never persists raw alias mappings and must not leak one
            # user's/session's aliases into the next turn of a shared client.
            privacy_gateway = getattr(self._turn_runner, "privacy_gateway", None)
            expected_session_id = effective_session_id
            expected_user_id = effective_user_id
            # A speaker window is stateless but still subject to this user's
            # ordinary project and session privacy policy.
            privacy_session_context = (
                {}
                if suppress_automatic_context and private_window is None
                else getattr(self, "_privacy_session_context", None)
            )
            privacy_project_metadata = (
                {}
                if suppress_automatic_context and private_window is None
                else getattr(self, "_privacy_project_metadata", None)
            )
            if not isinstance(privacy_gateway, OutboundPrivacyGateway) or (
                privacy_gateway.session_id != expected_session_id
                or privacy_gateway.user_id != expected_user_id
            ):
                self._turn_runner.privacy_gateway = OutboundPrivacyGateway(
                    self.config,
                    session_id=expected_session_id,
                    user_id=expected_user_id,
                    session_context=privacy_session_context,
                    project_metadata=privacy_project_metadata,
                )
            else:
                privacy_gateway.update_policy_context(
                    session_context=privacy_session_context,
                    project_metadata=privacy_project_metadata,
                )
            state = ProviderState(
                mode=state_mode_before,
                previous_response_id=(
                    None
                    if suppress_automatic_context
                    else self._provider_state.get("previous_response_id")
                ),
                fingerprint=self._provider_state.get("fingerprint"),
            )
            if state.fingerprint and state.fingerprint != state_fingerprint:
                state.reset()
            state.fingerprint = state_fingerprint
            self._turn_runner.conversation_state_mode = state_mode_before
            self._turn_runner.provider_state = state
            self._turn_runner.prompt_cache_key = None if private_window is not None else prompt_cache_key
            self._turn_runner.prompt_cache_retention = (
                str(_config_get(self.config, "openai.prompt_cache_retention", "") or "").strip()
                or None
            )
            if private_window is not None:
                self._turn_runner.prompt_cache_retention = None
            _configure_turn_context_snapshot(self, self._turn_runner)
            turn_snapshot = _native_turn_result_snapshot.get()
            if private_window is not None:
                authoritative_source, active_source = [], []
            elif turn_snapshot is not None and "model_transcript" in turn_snapshot:
                # A continuation/review belongs to the same logical turn even
                # when another task has already written the client's shared
                # history fields.  Prefer the task-local checkpoint so the
                # provider result cannot merge against that other turn.
                authoritative_source = turn_snapshot.get("model_transcript") or []
                active_source = turn_snapshot.get("active_model_transcript") or []
            else:
                authoritative_source = (
                    getattr(self, "_history_authoritative_model_transcript", None)
                    or []
                )
                active_source = (
                    getattr(self, "_history_active_model_transcript", None) or []
                )
            authoritative_before = [
                dict(message)
                for message in authoritative_source
                if isinstance(message, dict)
            ]
            active_before = [
                dict(message)
                for message in active_source
                if isinstance(message, dict)
            ]
            if turn_snapshot is not None:
                turn_snapshot["usage_metadata"] = {
                    "agent_run_id": get_current_agent_run_id(),
                    "provider_label": str(
                        getattr(self, "provider_label", "openai") or "openai"
                    ),
                    "requested_model": str(agent.model or self.model_name),
                    "session_id": getattr(self, "current_session_id", None),
                    "user_id": self._get_session_user_id(),
                    "project_id": getattr(self, "current_project_id", None),
                    "agent_name": str(agent.name or self.character_name),
                }
            previous_max_tool_rounds = getattr(
                self._turn_runner,
                "max_tool_rounds",
                None,
            )
            if previous_max_tool_rounds is not None:
                self._turn_runner.max_tool_rounds = (
                    native_tool_round_budget
                    if tool_free
                    else max(
                        previous_max_tool_rounds,
                        native_tool_round_budget,
                    )
                )
            # ``load_tool_pack`` mutates the client session while the native
            # runner is in its tool loop.  Resolve the effective registry on
            # every provider round so a newly loaded pack (for example the
            # child Job) is exposed as an actual function schema.

            def _native_tools_provider(_agent: Agent):
                return self._get_effective_tools_for_current_session()

            run_kwargs: dict[str, Any] = {
                "stream_callback": stream_callback,
            }
            # Keep lightweight compatibility runners (used by integrations and
            # older tests) working while the native runner gains the optional
            # dynamic resolver argument.
            try:
                runner_parameters = inspect.signature(
                    self._turn_runner.run
                ).parameters
            except (TypeError, ValueError):
                runner_parameters = {}
            if (
                required_tool_name is None
                and not tool_free
                and (
                    "tools_provider" in runner_parameters
                    or any(
                        parameter.kind is inspect.Parameter.VAR_KEYWORD
                        for parameter in runner_parameters.values()
                    )
                )
            ):
                run_kwargs["tools_provider"] = _native_tools_provider
            if tool_free and (
                "tool_free" in runner_parameters
                or any(
                    parameter.kind is inspect.Parameter.VAR_KEYWORD
                    for parameter in runner_parameters.values()
                )
            ):
                run_kwargs["tool_free"] = True
            # NativeRunResult can classify an empty final response without
            # raising. Reset the attempt-local marker before running so a
            # previous turn cannot leak its failure into this one.
            if not suppress_automatic_context:
                self._last_generation_failure = None
                self._last_provider_terminal_evidence = None
                self._last_provider_failure = None
            try:
                if private_window is not None:
                    await private_window.check_before_send(self)
                result = await self._turn_runner.run(
                    agent,
                    context,
                    **run_kwargs,
                )
            finally:
                if previous_max_tool_rounds is not None:
                    self._turn_runner.max_tool_rounds = previous_max_tool_rounds
                if runner_state_snapshot is not None:
                    (
                        previous_runner_mode,
                        previous_runner_provider_state,
                        previous_runner_cache_key,
                        previous_runner_cache_retention,
                    ) = runner_state_snapshot
                    self._turn_runner.conversation_state_mode = previous_runner_mode
                    self._turn_runner.provider_state = previous_runner_provider_state
                    self._turn_runner.prompt_cache_key = previous_runner_cache_key
                    self._turn_runner.prompt_cache_retention = (
                        previous_runner_cache_retention
                    )
            runner_state_mode = getattr(
                self._turn_runner,
                "conversation_state_mode",
                "",
            )
            if state_mode_before == "provider-managed" and runner_state_mode == "stateless":
                # The provider rejected/expired managed state.  Keep subsequent
                # turns stateless until the client/session is explicitly reset.
                self._provider_state_mode = "stateless"
            if suppress_automatic_context:
                # Do not publish controller-turn state to the shared client or
                # session.  The terminal snapshot also restores these runner
                # attributes for compatibility callers that enter through the
                # response handler.
                provider_state_mode_after = state_mode_before
                provider_state_to_persist = {}
                state_was_invalidated = False
            else:
                self._provider_state = {
                    "previous_response_id": state.previous_response_id,
                    "fingerprint": state.fingerprint,
                }
                provider_state_mode_after = self._provider_state_mode
                provider_state_to_persist = dict(self._provider_state)
                state_was_invalidated = (
                    state_mode_before == "provider-managed"
                    and runner_state_mode == "stateless"
                    and state.previous_response_id is None
                )
        if (
            not suppress_automatic_context
            and state_was_invalidated
            and self.current_session_id
            and self.memory_manager
        ):
            try:
                await self.memory_manager.repository.update_session_context(
                    self.current_session_id,
                    {"llm_provider_state": {}},
                )
            except Exception:
                logger.warning("無効化したprovider-managed stateの消去に失敗しました", exc_info=True)
        if (
            not suppress_automatic_context
            and self.current_session_id
            and self.memory_manager
            and provider_state_mode_after == "provider-managed"
        ):
            try:
                await self.memory_manager.repository.update_session_context(
                    self.current_session_id,
                    {"llm_provider_state": provider_state_to_persist},
                )
            except Exception:
                logger.warning("provider-managed stateの永続化に失敗しました", exc_info=True)
        result_context_snapshots = list(
            getattr(result, "context_snapshots", None) or []
        )
        result_generation_failure = getattr(
            result,
            "generation_failure",
            None,
        )
        if result_generation_failure is None:
            result_generation_failure = generation_failure_from_stopped_reason(
                getattr(result, "stopped_reason", None)
            )
        result_tool_records = list(getattr(result, "tool_calls", None) or [])
        result_provider_terminal = sanitize_terminal_evidence(
            getattr(result, "provider_terminal", None)
        )
        if not suppress_automatic_context:
            self._last_generation_failure = result_generation_failure
            self._last_provider_terminal_evidence = result_provider_terminal
            self._last_provider_failure = getattr(result, "provider_failure", None)
        result_tool_rounds_exhausted = bool(
            getattr(result, "tool_rounds_exhausted", False)
        )
        result_tool_loop_completion_confirmed = tool_loop_completion_confirmed(
            result_tool_records,
            getattr(result, "final_output", None),
            stopped_reason=(
                "final"
                if (
                    not result_tool_rounds_exhausted
                    and result_generation_failure is None
                )
                else None
            ),
        )
        result_model_transcript = canonical_model_transcript_for_history(
            [
                dict(message)
                for message in (getattr(result, "messages", None) or [])
                if isinstance(message, dict)
                and message.get("role") in {"user", "assistant", "tool"}
            ],
            current_user_input=get_current_user_input(),
        )
        # Publish a per-turn immutable-ish result before the usage repository
        # await.  The outer review callback can then continue to use this
        # turn's evidence even when another task completes and updates the
        # client's shared ``_last_*`` fields in the meantime.
        turn_snapshot = _native_turn_result_snapshot.get()
        if turn_snapshot is not None:
            turn_snapshot.update(
                {
                    "context_snapshots": list(result_context_snapshots),
                    "tool_records": list(result_tool_records),
                    "tool_rounds_exhausted": result_tool_rounds_exhausted,
                    "tool_loop_completion_confirmed": (
                        result_tool_loop_completion_confirmed
                    ),
                    # Keep provider failure provenance with this attempt.  A
                    # later completion ledger may ignore an optional tool
                    # failure, but must never treat a failed provider sample
                    # as authoritative completion.
                    "generation_failure": result_generation_failure,
                    "provider_terminal": result_provider_terminal,
                    "usage_records": [
                        dict(item)
                        for item in (getattr(result, "usage_records", None) or [])
                        if isinstance(item, dict)
                    ],
                    "result_model_transcript": [
                        dict(message) for message in result_model_transcript
                    ],
                    "authoritative_before": [
                        dict(message) for message in authoritative_before
                    ],
                    "active_before": [dict(message) for message in active_before],
                }
            )
        if not suppress_automatic_context:
            self._publish_native_agent_run_state(
                get_current_agent_run_id(),
                tool_records=result_tool_records,
                usage_records=[
                    dict(item)
                    for item in (getattr(result, "usage_records", None) or [])
                    if isinstance(item, dict)
                ],
                failure=result_generation_failure,
                provider_terminal=result_provider_terminal,
                usage_batch_id=usage_batch_id,
            )
        await self._record_native_usage(result, agent)
        if private_window is not None:
            # Usage survives the request, private model input never becomes a
            # shared transcript, a continuation or a summarization candidate.
            if turn_snapshot is not None:
                turn_snapshot.pop("result_model_transcript", None)
                turn_snapshot.pop("context_snapshots", None)
            self._last_generation_failure = result_generation_failure
            return str(result.final_output or "")
        if (
            authoritative_before
            and active_before
            and result_model_transcript[: len(active_before)] == active_before
        ):
            # The provider result starts with the compact active history.  Add
            # only the new suffix to the full checkpoint so older tool payloads
            # are not replaced by their compact prompt representation.
            last_model_transcript = [
                *authoritative_before,
                *result_model_transcript[len(active_before) :],
            ]
        else:
            # Branch/provider resets can legitimately produce a disjoint
            # transcript; in that case the result itself is the new checkpoint.
            last_model_transcript = result_model_transcript
        last_model_transcript = canonical_model_transcript_for_history(
            last_model_transcript,
            current_user_input=get_current_user_input(),
        )
        active_model_transcript = compact_model_transcript_for_history(
            last_model_transcript,
            getattr(self, "config", None),
        )
        if turn_snapshot is not None:
            turn_snapshot.update(
                {
                    "model_transcript": [
                        dict(message) for message in last_model_transcript
                    ],
                    "active_model_transcript": [
                        dict(message)
                        for message in active_model_transcript
                        if isinstance(message, dict)
                    ],
                }
            )
        # Keep the shared compatibility fields and HistoryManager update
        # coherent, but do not hold this client-wide lock over usage/database
        # awaits above.
        if not suppress_automatic_context:
            async with self._native_runner_lock_scope():
                self._last_context_snapshots = list(result_context_snapshots)
                self._last_turn_tool_records = list(result_tool_records)
                self._last_turn_tool_rounds_exhausted = result_tool_rounds_exhausted
                self._last_tool_loop_completion_confirmed = (
                    result_tool_loop_completion_confirmed
                )
                self._last_model_transcript = [
                    dict(message) for message in last_model_transcript
                ]
                self._history_authoritative_model_transcript = [
                    dict(message) for message in self._last_model_transcript
                ]
                self._history_active_model_transcript = [
                    dict(message)
                    for message in active_model_transcript
                    if isinstance(message, dict)
                    and message.get("role") in {"user", "assistant", "tool"}
                ]
                self._last_usage_records = [
                    dict(item)
                    for item in (getattr(result, "usage_records", None) or [])
                    if isinstance(item, dict)
                ]
                if hasattr(self.history_manager, "set_model_messages"):
                    self.history_manager.set_model_messages(active_model_transcript)
        if result_tool_records:
            print(f"[AgentLLMClient] Tool messages found: {len(result_tool_records)}")
        if required_tool_name and not any(
            record.tool == required_tool_name and record.successful
            for record in result_tool_records
        ):
            logger.warning(
                "[AgentLLMClient] required tool %s was not called",
                required_tool_name,
            )
            return (
                "ツール実行の検証に失敗しました: "
                f"必須ツール `{required_tool_name}` が実行されませんでした。"
            )
        return str(result.final_output or "")

    async def _record_native_usage(self, result: Any, agent: Agent) -> None:
        """Native runtimeの各provider request usageを永続化する。"""
        # A direct low-level call without a turn snapshot may use the trusted
        # task-local value captured before the first write.
        ambient_agent_run_id = get_current_agent_run_id()
        if usage_ledger_suppressed():
            # Help is a read-only controller projection; its provider usage is
            # deliberately not attributed to the user's ordinary chat ledger.
            # A Job turn is recorded.
            return
        records = list(getattr(result, "usage_records", None) or [])
        if not records:
            return

        def _uuid_or_none(value: Any):
            try:
                return uuid.UUID(str(value)) if value else None
            except (TypeError, ValueError, AttributeError):
                return None

        from ...services.token_tracking_service import get_token_tracking_service

        service = get_token_tracking_service()
        # Snapshot mutable client/session metadata before the first await.  A
        # concurrent turn may switch sessions, providers, or character agents
        # while usage rows are being written; those rows still belong to this
        # native result.
        turn_snapshot = _native_turn_result_snapshot.get()
        usage_metadata = (
            turn_snapshot.get("usage_metadata")
            if turn_snapshot is not None
            else None
        )
        if not isinstance(usage_metadata, dict):
            usage_metadata = {}
        # A snapshot is the immutable boundary for native usage attribution:
        # its explicit ``None`` (and a missing key in a legacy snapshot) must
        # remain NULL.  Only a direct low-level call without any snapshot may
        # inherit the ambient task context captured above.
        agent_run_id = (
            ambient_agent_run_id
            if turn_snapshot is None
            else usage_metadata.get("agent_run_id")
        )
        provider_label = str(
            usage_metadata.get("provider_label")
            or getattr(self, "provider_label", "openai")
            or "openai"
        )
        requested_model = str(
            usage_metadata.get("requested_model")
            or agent.model
            or self.model_name
        )
        session_id = _uuid_or_none(
            usage_metadata.get("session_id", self.current_session_id)
        )
        user_id = str(
            usage_metadata.get("user_id") or self._get_session_user_id()
        )
        project_id = _uuid_or_none(
            usage_metadata.get("project_id", self.current_project_id)
        )
        agent_name = str(
            usage_metadata.get("agent_name")
            or agent.name
            or self.character_name
        )
        for usage in records:
            await service.record_usage(
                provider=provider_label,
                model=requested_model,
                requested_model=requested_model,
                resolved_model=usage.get("resolved_model"),
                reported_total_tokens=usage.get("total_tokens"),
                provider_reported_cost=usage.get("provider_reported_cost"),
                provider_reported_cost_details=usage.get(
                    "provider_reported_cost_details"
                ),
                tool_invocations=usage.get("tool_invocations"),
                input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                cached_tokens=int(usage.get("cached_tokens") or 0),
                cache_read_tokens=int(
                    usage.get("cache_read_tokens")
                    or usage.get("cached_tokens")
                    or 0
                ),
                cache_write_tokens=int(usage.get("cache_write_tokens") or 0),
                reasoning_tokens=int(usage.get("reasoning_tokens") or 0),
                prompt_eval_tokens=int(usage.get("prompt_eval_tokens") or 0),
                prompt_eval_ms=int(usage.get("prompt_eval_ms") or 0),
                cache_hit_rate=usage.get("cache_hit_rate"),
                cache_evictions=int(usage.get("cache_evictions") or 0),
                cache_provider=usage.get("cache_provider"),
                cache_mode=usage.get("cache_mode"),
                cache_key=usage.get("cache_key"),
                cache_supported=usage.get("cache_supported"),
                cache_active=usage.get("cache_active"),
                metrics_source=usage.get("metrics_source"),
                session_id=session_id,
                user_id=user_id,
                project_id=project_id,
                agent_run_id=agent_run_id,
                agent_name=agent_name,
                request_type="chat",
                latency_ms=int(usage.get("duration_ms") or 0),
                ttft_ms=usage.get("ttft_ms"),
                quota_reservation_id=usage.get("quota_reservation_id"),
                billing_scope_id=usage.get("billing_scope_id"),
            )

    def _required_command_tool_name(self, user_input: str) -> Optional[str]:
        if "web_search" in set(
            getattr(self, "current_command_capabilities", ()) or ()
        ):
            return "web_search"
        if command_capability_active(user_input, "web_search"):
            return "web_search"
        return None

    def _agent_requiring_tool(self, agent: Agent, required_tool_name: str) -> Agent:
        required_tools = [
            tool
            for tool in agent.tools
            if str(getattr(tool, "name", "")) == required_tool_name
        ]
        return Agent(
            name=agent.name,
            instructions=agent.instructions,
            tools=required_tools,
            model=agent.model,
            model_settings=ModelSettings(
                tool_choice="required",
                reasoning=agent.model_settings.reasoning,
            ),
        )

    async def _build_tool_hint_context(self, user_input: str) -> str:
        if (
            not getattr(self, "_native_tools_enabled", True)
            or bool(getattr(get_turn_context(), "suppress_automatic_context", False))
        ):
            return ""
        return await build_tool_hint_context_async(
            user_input=user_input,
            registry=filtered_registry_for_client(self, self._tool_registry),
            policy=self._snapshot_generation_policy(),
            log_prefix="AgentLLMClient",
        )

    async def _run_agentic_completion_loop(
        self,
        agent: Agent,
        context: Any,
        stream_callback: Optional[StreamCallback] = None,
        user_input: str | None = None,
    ) -> str:
        """Run the review loop with task-local native result provenance."""
        snapshot_token = None
        if _native_turn_result_snapshot.get() is None:
            snapshot_token = _native_turn_result_snapshot.set({})
        try:
            # One logical owner turn spans its initial work attempt and every
            # review/continuation retry.  Bind a fresh no-progress guard here
            # so a child Native attempt reuses this turn's state while a
            # concurrent root turn receives an independent guard.
            async def forward_with_terminal(event_type: str, payload: dict[str, Any]) -> None:
                if stream_callback is None:
                    return
                if event_type == "stream_end":
                    turn_snapshot = _native_turn_result_snapshot.get()
                    terminal = sanitize_terminal_evidence(
                        (turn_snapshot or {}).get("provider_terminal")
                    )
                    if terminal is not None:
                        payload = {**payload, "provider_terminal": terminal}
                value = stream_callback(event_type, payload)
                if inspect.isawaitable(value):
                    await value

            with activate_tool_no_progress_guard(ToolNoProgressGuard()):
                return await self._run_agentic_completion_loop_impl(
                    agent,
                    context,
                    forward_with_terminal if stream_callback is not None else None,
                    user_input,
                )
        finally:
            if snapshot_token is not None:
                _native_turn_result_snapshot.reset(snapshot_token)

    def _last_turn_tool_records_for_review(self) -> list[Any]:
        turn_snapshot = _native_turn_result_snapshot.get()
        if turn_snapshot is not None and "tool_records" in turn_snapshot:
            return list(turn_snapshot.get("tool_records") or [])
        return list(getattr(self, "_last_turn_tool_records", None) or [])


    def _publish_native_agent_run_state(
        self,
        run_id: str | None,
        *,
        tool_records: list[Any] | None,
        usage_records: list[dict[str, Any]] | None = None,
        failure: Any = None,
        usage_batch_id: str | None = None,
        provider_terminal: Any = None,
    ) -> None:
        """Publish attempt evidence under the owning AgentRun id.

        The SGLang compatibility client already exposes a run-keyed completed
        ledger.  Native OpenAI turns need the same seam because a final text
        request can fail after a durable task mutation and before the shared
        ``_last_*`` fields are updated. Preserve each generation batch under
        the same Run and make the outer final snapshot idempotent. Keep this
        projection in memory only; AgentRun persistence acknowledges it after
        terminalization.
        """

        normalized_run_id = str(run_id or "").strip()
        if not normalized_run_id:
            return
        states = getattr(self, "_native_completed_agent_run_states", None)
        if not isinstance(states, dict):
            states = {}
            setattr(self, "_native_completed_agent_run_states", states)
        lock = getattr(self, "_native_completed_agent_run_states_lock", None)
        # ``threading.Lock`` is a factory on CPython, so use the minimal
        # protocol check instead of ``isinstance`` (which is not portable
        # across Python implementations).
        if not hasattr(lock, "__enter__") or not hasattr(lock, "__exit__"):
            lock = threading.Lock()
            setattr(self, "_native_completed_agent_run_states_lock", lock)

        batch_id = str(usage_batch_id or uuid.uuid4().hex).strip()[:96]
        failure_text = ""
        if failure is not None:
            failure_text = str(
                getattr(failure, "technical_detail", None) or failure
            ).strip()
        with lock:
            previous = states.get(normalized_run_id)
            previous = previous if isinstance(previous, dict) else {}
            usage_receipts = dict(previous.get("_usage_receipts") or {})
            for index, item in enumerate(usage_records or ()):
                if not isinstance(item, dict):
                    continue
                provider_usage_key = str(item.get("usage_key") or "").strip()
                receipt_key = (
                    f"{batch_id}:{provider_usage_key or 'record'}:{index}"
                )
                if receipt_key in usage_receipts:
                    continue
                normalized_record: dict[str, Any] = {}
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                    "cached_tokens",
                    "total_tokens",
                    "cost_micros",
                ):
                    value = item.get(key)
                    if value is None:
                        continue
                    try:
                        normalized_record[key] = max(0, int(value))
                    except (TypeError, ValueError, OverflowError):
                        continue
                if not normalized_record:
                    continue
                normalized_record["_complete_provider_usage"] = item.get("_complete_provider_usage") is True
                reasoning_flag = item.get("output_includes_reasoning")
                if isinstance(reasoning_flag, bool):
                    normalized_record["output_includes_reasoning"] = reasoning_flag
                source = item.get("total_tokens_source")
                if source not in {"reported", "derived", "mixed"}:
                    source = "reported" if item.get("total_tokens") is not None else "derived"
                normalized_record["total_tokens_source"] = source
                if "total_tokens" not in normalized_record:
                    normalized_record["total_tokens"] = (
                        normalized_record.get("input_tokens", 0)
                        + normalized_record.get("output_tokens", 0)
                        + (
                            normalized_record.get("reasoning_tokens", 0)
                            if reasoning_flag is not True
                            else 0
                        )
                    )
                usage_receipts[receipt_key] = normalized_record

            usage: dict[str, Any] = {}
            reasoning_flags: set[bool] = set()
            total_sources: set[str] = set()
            for item in usage_receipts.values():
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                    "cached_tokens",
                    "total_tokens",
                    "cost_micros",
                ):
                    value = item.get(key)
                    if value is not None:
                        usage[key] = usage.get(key, 0) + int(value)
                flag = item.get("output_includes_reasoning")
                if isinstance(flag, bool):
                    reasoning_flags.add(flag)
                source = item.get("total_tokens_source")
                if source in {"reported", "derived", "mixed"}:
                    total_sources.add(source)
            for key in ("cached_tokens", "reasoning_tokens", "cost_micros"):
                if any(key not in item for item in usage_receipts.values()):
                    usage.pop(key, None)
            if len(reasoning_flags) == 1:
                usage["output_includes_reasoning"] = next(iter(reasoning_flags))
            if len(total_sources) == 1:
                usage["total_tokens_source"] = next(iter(total_sources))
            elif total_sources:
                usage["total_tokens_source"] = "mixed"

            payload: dict[str, Any] = {
                "tool_calls": list(tool_records or ()),
                "usage": usage,
                "_usage_receipts": usage_receipts,
                "usage_receipt_count": len(usage_receipts),
                "usage_complete": bool(usage_receipts) and all(
                    item.get("_complete_provider_usage") is True for item in usage_receipts.values()
                ),
            }
            terminal = sanitize_terminal_evidence(provider_terminal)
            if terminal is not None:
                payload["provider_terminal"] = terminal
            if failure_text:
                payload["failure"] = failure_text
            states[normalized_run_id] = payload
            # Bound in-memory evidence for abandoned requests.  Terminalized
            # runs are removed by ack_completed_agent_run_state below.
            while len(states) > 128:
                states.pop(next(iter(states)))

    def peek_completed_agent_run_state(
        self,
        run_id: str | None,
    ) -> dict[str, Any]:
        """Read native OpenAI evidence without consuming it."""

        normalized_run_id = str(run_id or "").strip()
        if not normalized_run_id:
            return {"tool_calls": [], "usage": {}}
        states = getattr(self, "_native_completed_agent_run_states", None)
        lock = getattr(self, "_native_completed_agent_run_states_lock", None)
        if not isinstance(states, dict) or not hasattr(lock, "__enter__"):
            return {"tool_calls": [], "usage": {}}
        with lock:
            state = states.get(normalized_run_id)
            if not isinstance(state, dict):
                return {"tool_calls": [], "usage": {}}
            payload = {
                "tool_calls": list(state.get("tool_calls") or ()),
                "usage": dict(state.get("usage") or {}),
                "usage_receipt_count": state.get("usage_receipt_count"),
                "usage_complete": state.get("usage_complete") is True,
            }
            terminal = sanitize_terminal_evidence(state.get("provider_terminal"))
            if terminal is not None:
                payload["provider_terminal"] = terminal
                payload["provider_terminal_run_id"] = normalized_run_id
            if state.get("failure"):
                payload["failure"] = str(state["failure"])
            return payload

    def ack_completed_agent_run_state(self, run_id: str | None) -> bool:
        """Remove native evidence after durable AgentRun terminalization."""

        normalized_run_id = str(run_id or "").strip()
        if not normalized_run_id:
            return False
        states = getattr(self, "_native_completed_agent_run_states", None)
        lock = getattr(self, "_native_completed_agent_run_states_lock", None)
        if not isinstance(states, dict) or not hasattr(lock, "__enter__"):
            return False
        with lock:
            return states.pop(normalized_run_id, None) is not None

    async def _run_agentic_completion_loop_impl(
        self,
        agent: Agent,
        context: Any,
        stream_callback: Optional[StreamCallback] = None,
        user_input: str | None = None,
    ) -> str:
        run_generation_policy = self._snapshot_generation_policy()
        policy_client = self._generation_policy_client(run_generation_policy)
        from ..image_budget import current_image_price

        # Verified image review is a single bounded provider request.  The
        # generic completion reviewer issues an extra text-only call that has
        # no matching image proof and must not run inside this scope.
        if current_image_price() is not None or not getattr(self, "_native_tools_enabled", True):
            return await self._run_once_with_agent(
                agent,
                context,
                stream_callback,
                generation_policy=run_generation_policy,
            )
        if (
            not agentic_completion_enabled(
                policy_client,
                user_input,
            )
            or (not isinstance(context, str) and not user_input)
        ):
            return await self._run_once_with_agent(
                agent,
                context,
                stream_callback,
                generation_policy=run_generation_policy,
            )

        review_context = (
            context
            if isinstance(context, str)
            else render_messages_for_review(
                [
                    dict(message)
                    for message in context
                    if isinstance(message, dict)
                ]
            )
            if isinstance(context, list)
            else str(context)
        )
        initial_context_pending = not isinstance(context, str)
        # ``latest_work_tool_records`` is the complete audit ledger for this
        # outer turn.  It intentionally survives review/continuation calls so
        # diagnostics and AgentRun persistence retain every attempted tool.
        # Semantic completion uses a separate attempt-local ledger below; an
        # optional failure in this audit list must not invalidate a successful
        # deterministic mutation forever.
        latest_work_tool_records: list[Any] = []
        latest_attempt_tool_records: list[Any] = []
        logical_attempt_tool_records: list[Any] = []
        latest_work_completion_confirmed = False
        latest_attempt_generation_failure: Any = None
        latest_attempt_tool_rounds_exhausted = False
        logical_attempt_index = 0
        duplicate_search_pending = False
        duplicate_search_succeeded = False

        def _requested_task_mutation_tools() -> set[str]:
            return _turn_requested_task_mutation_tools(user_input)

        def _successful_empty_search_record(record: Any) -> bool:
            if _turn_tool_record_name(record).casefold() not in {
                "search_task_candidates",
                "list_tasks",
            }:
                return False
            if not _turn_tool_record_successful(record):
                return False
            return successful_empty_task_search([record]) is True

        def capture_latest_work_tool_records() -> None:
            nonlocal latest_attempt_tool_records, logical_attempt_tool_records
            nonlocal latest_work_completion_confirmed
            nonlocal latest_attempt_generation_failure
            nonlocal latest_attempt_tool_rounds_exhausted
            nonlocal logical_attempt_index
            nonlocal duplicate_search_pending, duplicate_search_succeeded
            run_records = list(self._last_turn_tool_records_for_review())
            latest_work_tool_records.extend(run_records)
            latest_attempt_tool_records = list(run_records)
            logical_attempt_index += 1

            # Retain only successful prerequisite/mutation evidence from older
            # attempts, then append this attempt verbatim for diagnostics.  A
            # previous failed create/update therefore cannot poison the next
            # successful attempt, while the current optional failure remains
            # visible in ``latest_work_tool_records``.
            prior_successful = [
                record
                for record in logical_attempt_tool_records
                if _turn_tool_record_successful(record)
                and (
                    _turn_tool_record_name(record).casefold()
                    in {
                        "search_task_candidates",
                        "list_tasks",
                        *DETERMINISTIC_TASK_MUTATION_TOOLS,
                    }
                )
            ]
            logical_attempt_tool_records = [*prior_successful, *run_records]

            # Completion provenance must come from this logical turn's
            # ContextVar snapshot, never from the shared client's mutable
            # compatibility fields.
            turn_snapshot = _native_turn_result_snapshot.get()
            latest_work_completion_confirmed = bool(
                turn_snapshot is not None
                and turn_snapshot.get(
                    "tool_loop_completion_confirmed",
                    False,
                )
            )
            latest_attempt_generation_failure = (
                turn_snapshot.get("generation_failure")
                if turn_snapshot is not None
                else None
            )
            provider_terminal = sanitize_terminal_evidence(
                (turn_snapshot or {}).get("provider_terminal")
            )
            if (
                provider_terminal is not None
                and provider_terminal["state"] in FAILED_TERMINAL_STATES
            ):
                # The provider attempt ended unsuccessfully. Treat this specific
                # evidence as terminal so review cannot replay tools or writes.
                latest_attempt_generation_failure = {
                    "kind": generation_failure_kind(latest_attempt_generation_failure)
                    or "output_incomplete",
                    "user_message": getattr(
                        latest_attempt_generation_failure, "user_message", ""
                    ),
                    "terminal": True,
                }
            latest_attempt_tool_rounds_exhausted = bool(
                turn_snapshot is not None
                and turn_snapshot.get("tool_rounds_exhausted", False)
            )

            # Track the required duplicate-search precondition in execution
            # order.  Once a successful create follows an empty search, keep
            # that fact stable even if a later optional search fails.
            for record in run_records:
                record_name = _turn_tool_record_name(record).casefold()
                if record_name in {"search_task_candidates", "list_tasks"}:
                    duplicate_search_pending = _successful_empty_search_record(
                        record
                    )
                elif (
                    record_name == "create_task"
                    and _turn_task_record_postcondition_verified(record)
                    and duplicate_search_pending
                ):
                    duplicate_search_succeeded = True

        def _completion_evidence(response: str | None = None) -> dict[str, Any]:
            required_tools = _requested_task_mutation_tools()
            semantic_records = list(logical_attempt_tool_records)
            if not semantic_records:
                semantic_records = list(latest_attempt_tool_records)
            unexpected_successful_mutation = (
                _simple_task_has_unexpected_successful_mutation(
                    semantic_records, expected=required_tools
                )
            )

            # Only records from the current logical mutation chain that carry
            # a structured success/postcondition are eligible as proof.  The
            # full audit list is intentionally excluded from this selection.
            required_tool_records: list[Any] = []
            satisfied_tools: set[str] = set()
            successful_create_records = [
                record
                for record in semantic_records
                if _turn_tool_record_name(record).casefold() == "create_task"
                and _turn_task_record_postcondition_verified(record)
            ]
            ambiguous_create = len(successful_create_records) > 1
            for required_name in sorted(required_tools):
                # Moving a Task's dates is the same operation through either tool.
                accepted_names = (
                    {"update_task", "schedule_task"}
                    if required_name in {"update_task", "schedule_task"}
                    else {required_name}
                )
                candidates = [
                    record
                    for record in reversed(semantic_records)
                    if _turn_tool_record_name(record).casefold() in accepted_names
                    and _turn_task_record_postcondition_verified(record)
                ]
                if candidates:
                    required_tool_records.append(candidates[0])
                    if (
                        required_name != "create_task" or duplicate_search_succeeded
                    ) and not (
                        required_name == "create_task" and ambiguous_create
                    ):
                        satisfied_tools.add(required_name)

            required_mutations_satisfied = bool(required_tools) and (
                satisfied_tools == required_tools
            ) and not ambiguous_create and not unexpected_successful_mutation
            authoritative = bool(
                required_mutations_satisfied
                and required_tool_records
                and set(required_tools).issubset(
                    AUTHORITATIVE_TASK_MUTATION_TOOLS
                )
                and not unexpected_successful_mutation
                and not _simple_task_post_create_has_blocked_work(semantic_records)
            )
            search_records = [
                record
                for record in semantic_records
                if _successful_empty_search_record(record)
            ]
            missing_tool_set = set(required_tools - satisfied_tools)
            if ambiguous_create and "create_task" in required_tools:
                missing_tool_set.add("create_task")
            missing_tools = tuple(sorted(missing_tool_set))
            return {
                "authoritative": authoritative,
                "attempt_id": logical_attempt_index,
                "required_tools": tuple(sorted(required_tools)),
                "satisfied_tools": tuple(sorted(satisfied_tools)),
                "required_mutations_satisfied": required_mutations_satisfied,
                "postcondition_verified": required_mutations_satisfied,
                "postconditions_verified": required_mutations_satisfied,
                "required_failure": missing_tools,
                "required_tool_records": list(required_tool_records),
                "tool_records": list(semantic_records),
                "latest_attempt_tool_records": list(latest_attempt_tool_records),
                "search_records": search_records,
                "duplicate_search_succeeded": bool(duplicate_search_succeeded),
                "ambiguous_successful_create": ambiguous_create,
                "unexpected_successful_task_mutation": bool(
                    unexpected_successful_mutation
                ),
                "completion_confirmed": bool(latest_work_completion_confirmed),
                "latest_attempt_generation_failed": (
                    latest_attempt_generation_failure is not None
                ),
                "latest_attempt_generation_failure_kind": (
                    generation_failure_kind(latest_attempt_generation_failure)
                    or None
                ),
                "latest_attempt_generation_failure_terminal": (
                    generation_failure_is_terminal(latest_attempt_generation_failure)
                ),
                "latest_attempt_tool_rounds_exhausted": bool(
                    latest_attempt_tool_rounds_exhausted
                ),
                "summary": (
                    "deterministic task mutation postconditions verified"
                    if authoritative
                    else "deterministic task mutation evidence incomplete"
                ),
            }

        review_state_attributes = (
            "_last_turn_tool_records",
            "_last_tool_calls",
            "_last_audit_tool_calls",
            "_last_context_snapshots",
            "_last_usage_records",
            "_last_usage",
            "_last_agentic_events",
            "_last_model_transcript",
            "_last_tool_loop_messages",
            "_last_tool_loop_completion_confirmed",
            "_last_agentic_completion_evidence",
            "_last_generation_failure",
            "_last_provider_terminal_evidence",
            "_last_provider_failure",
        )
        response_state: dict[str, str] = {"value": ""}

        continuation_text_pending = False

        async def _forward_work_progress(
            event_type: str,
            payload: dict[str, Any],
        ) -> None:
            """Forward work text and audited progress without nested terminal events."""
            nonlocal continuation_text_pending

            if stream_callback is None:
                return
            if event_type == "stream_start" and payload.get("status") == "provider_continuation":
                continuation_text_pending = False
                result = stream_callback(event_type, payload)
                if inspect.isawaitable(result):
                    await result
                return
            if event_type == "stream_token":
                content = payload.get("content") if isinstance(payload, dict) else None
                if not isinstance(content, str) or not content:
                    return
                if continuation_text_pending:
                    continuation_text_pending = False
                    result = stream_callback(
                        "stream_start", {"status": "agentic", "message": "応答を更新しています"}
                    )
                    if inspect.isawaitable(result):
                        await result
                result = stream_callback("stream_token", {"content": content})
                if inspect.isawaitable(result):
                    await result
                return
            projected = _owner_progress_payload(event_type, payload)
            if projected is None:
                return
            result = stream_callback(event_type, projected)
            if inspect.isawaitable(result):
                await result

        async def _run_once(prompt: str) -> str:
            nonlocal initial_context_pending
            run_context: Any
            if initial_context_pending:
                run_context = context
                initial_context_pending = False
            else:
                run_context = prompt
            response = await self._run_once_with_agent(
                agent,
                run_context,
                _forward_work_progress if stream_callback is not None else None,
                generation_policy=run_generation_policy,
            )
            response_state["value"] = str(response or "")
            capture_latest_work_tool_records()
            return response

        async def _run_review_once(prompt: str) -> str:
            agent_model_settings = getattr(agent, "model_settings", None)
            review_agent = Agent(
                name=f"{getattr(agent, 'name', 'MainAssistant')}CompletionVerifier",
                instructions=getattr(agent, "instructions", ""),
                tools=[],
                model=getattr(agent, "model", getattr(self, "model_name", "")),
                model_settings=ModelSettings(
                    reasoning=getattr(agent_model_settings, "reasoning", None),
                ),
            )
            saved_state = {
                attribute: copy.deepcopy(getattr(self, attribute))
                for attribute in review_state_attributes
                if hasattr(self, attribute)
            }
            # The verifier runs inside the same task-local native turn
            # ContextVar as the work response.  _run_once_with_agent updates
            # that snapshot with its own transcript/tool metadata, so preserve
            # the work snapshot just like the shared compatibility fields.
            turn_snapshot = _native_turn_result_snapshot.get()
            saved_turn_snapshot = (
                dict(turn_snapshot) if turn_snapshot is not None else None
            )
            try:
                review_run_kwargs: dict[str, Any] = {
                    "generation_policy": run_generation_policy,
                }
                try:
                    review_runner_parameters = inspect.signature(
                        self._run_once_with_agent
                    ).parameters
                except (TypeError, ValueError):
                    review_runner_parameters = {}
                if "tool_free" in review_runner_parameters or any(
                    parameter.kind is inspect.Parameter.VAR_KEYWORD
                    for parameter in review_runner_parameters.values()
                ):
                    review_run_kwargs["tool_free"] = True
                return await self._run_once_with_agent(
                    review_agent,
                    prompt,
                    None,
                    **review_run_kwargs,
                )
            finally:
                for attribute, value in saved_state.items():
                    setattr(self, attribute, value)
                if (
                    turn_snapshot is not None
                    and saved_turn_snapshot is not None
                ):
                    turn_snapshot.clear()
                    turn_snapshot.update(saved_turn_snapshot)

        async def _run_continuation_once(prompt: str) -> str:
            nonlocal continuation_text_pending
            continuation_text_pending = True
            missing_mutations = required_project_mutation_tools_missing(
                user_input,
                latest_work_tool_records,
            )
            available_names = {
                str(getattr(tool, "name", "") or "")
                for tool in getattr(agent, "tools", ())
            }
            continuation_agent = agent
            required_tool_name = None
            if (
                len(missing_mutations) == 1
                and missing_mutations[0] in available_names
            ):
                required_tool_name = missing_mutations[0]
                continuation_agent = self._agent_requiring_tool(
                    agent,
                    required_tool_name,
                )

            if required_tool_name is None:
                response = await self._run_once_with_agent(
                    continuation_agent,
                    prompt,
                    _forward_work_progress
                    if stream_callback is not None
                    else None,
                    generation_policy=run_generation_policy,
                )
            else:
                response = await self._run_once_with_agent(
                    continuation_agent,
                    prompt,
                    _forward_work_progress
                    if stream_callback is not None
                    else None,
                    required_tool_name=required_tool_name,
                    generation_policy=run_generation_policy,
                )
            response_state["value"] = str(response or "")
            capture_latest_work_tool_records()
            return response

        try:
            effective_tools = list(self._get_effective_tools_for_current_session())
        except Exception:  # noqa: BLE001 - lightweight integration clients
            agent_tools = getattr(agent, "tools", None)
            effective_tools = list(agent_tools) if agent_tools is not None else None

        def _write_tools_available() -> bool | None:
            try:
                current_tools = list(self._get_effective_tools_for_current_session())
            except Exception:  # noqa: BLE001 - lightweight integration clients
                current_tools = effective_tools
            names = [str(getattr(tool, "name", "") or "") for tool in current_tools or ()]
            available = tool_names_can_write_files(names)
            if available is False and "load_tool_pack" in names:
                return None
            return available

        response = await run_agentic_completion_loop_async(
            # The outer review loop reads profile/config after awaits.  Pass a
            # turn-local immutable-shaped view so another concurrent turn
            # cannot downgrade this run's work budget to chat.
            client=policy_client,
            run_once=_run_once,
            run_review_once=_run_review_once,
            run_continuation_once=_run_continuation_once,
            tools_available=(bool(effective_tools) if effective_tools is not None else None),
            # A turn without file-write tools is never sent back to retry a
            # write it cannot make (for example a general Chat answer).
            write_tools_available=_write_tools_available,
            context=review_context,
            stream_callback=stream_callback,
            user_input=user_input,
            tool_evidence_provider=lambda: format_tool_execution_evidence(
                latest_work_tool_records
            ),
            audit_tool_calls_provider=lambda: list(
                latest_work_tool_records
            ),
            completion_confirmed_provider=lambda: (
                latest_work_completion_confirmed
            ),
            # Keep semantic completion separate from the complete audit
            # ledger.  The provider reads this mapping before each review
            # round; failures in ``latest_work_tool_records`` that are not
            # required for the mutation therefore cannot reopen a satisfied
            # request.
            completion_evidence_provider=lambda: _completion_evidence(
                response_state.get("value")
            ),
            # This callback is attempt-local and reads the native turn
            # snapshot captured by ``capture_latest_work_tool_records``.  Do
            # not fall back to the client's shared ``_last_*`` fields: a
            # concurrent turn may replace them while this review loop awaits.
            generation_failure_provider=lambda: latest_attempt_generation_failure,
        )
        final_completion_evidence = _completion_evidence(response)
        self._last_turn_tool_records = list(latest_work_tool_records)
        self._last_agentic_completion_evidence = dict(final_completion_evidence)
        turn_snapshot = _native_turn_result_snapshot.get()
        if turn_snapshot is not None:
            turn_snapshot["tool_records"] = list(latest_work_tool_records)
            turn_snapshot["audit_tool_records"] = list(latest_work_tool_records)
            turn_snapshot["tool_loop_completion_confirmed"] = (
                latest_work_completion_confirmed
            )
            turn_snapshot["completion_evidence"] = dict(final_completion_evidence)
        if not bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        ):
            self._publish_native_agent_run_state(
                get_current_agent_run_id(),
                tool_records=list(latest_work_tool_records),
                usage_records=(
                    list(
                        (turn_snapshot or {}).get("usage_records") or []
                    )
                    if turn_snapshot is not None
                    else []
                ),
                failure=(
                    (turn_snapshot or {}).get("generation_failure")
                    if turn_snapshot is not None
                    else None
                ),
                provider_terminal=(turn_snapshot or {}).get("provider_terminal"),
                usage_batch_id=(
                    str((turn_snapshot or {}).get("native_usage_batch_id") or "")
                    or None
                ),
            )
        return response

    def _format_last_turn_tool_evidence(self) -> str:
        """直前 work ラウンドのツール実行記録をレビュー用証跡テキストに整形する。"""
        turn_snapshot = _native_turn_result_snapshot.get()
        if turn_snapshot is not None and "tool_records" in turn_snapshot:
            # The review loop and the runner share this task-local context, so
            # another concurrent turn cannot replace the evidence between the
            # runner result and this read.
            records = turn_snapshot.get("tool_records") or []
        else:
            # Preserve compatibility for callers that invoke this formatter
            # outside a native turn scope.
            records = getattr(self, "_last_turn_tool_records", None) or []
        return format_tool_execution_evidence(records)

    async def _generate_async(
        self,
        user_input: str,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
        image_data: dict | None = None,
    ) -> str:
        """Capture turn policy before waiting, then serialize the full turn."""
        generation_policy = get_client_generation_policy(self)
        policy_token = _native_generation_policy_snapshot.set(generation_policy)
        try:
            async with self._native_generation_lock_scope():
                return await self._generate_async_impl(
                    user_input,
                    stream_callback=stream_callback,
                    steering_callback=steering_callback,
                    image_data=image_data,
                )
        finally:
            _native_generation_policy_snapshot.reset(policy_token)

    async def _generate_async_impl(
        self,
        user_input: str,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
        image_data: dict | None = None,
    ) -> str:
        """Generate response asynchronously using character agent with tools"""
        self.current_assistant_message_id = None
        native_turn_snapshot_token = _native_turn_result_snapshot.set({})
        # Job Step attempts bind attempt-local ContextVars.  Establish a
        # clean baseline here so the finally block can restore the parent
        # generation context even when a provider worker outlives cancellation.
        # The old worker keeps its copied gate object (which is blocked on an
        # interrupt), while the parent task no longer carries that gate into a
        # retry/new continuation.
        generation_mutation_gate_token = set_current_generation_mutation_gate(
            None
        )
        continuation_state_token = set_current_continuation_state(None)
        project_token = None
        privacy_policy_token = None
        direct_social = False
        previous_native_tools = getattr(self, "_native_tools_enabled", True)
        external_persistence = False
        specialist_provider_token = set_runtime_specialist_provider(
            self.provider_label
        )
        tool_policy_token = set_current_user_input(user_input)
        # The public wrapper captures this before its first await and binds it
        # in a private ContextVar while waiting for the generation lock.
        generation_policy = self._snapshot_generation_policy()
        generation_policy_token = set_current_generation_policy(
            generation_policy
        )
        native_generation_policy_token = _native_generation_policy_snapshot.set(
            generation_policy
        )
        native_timing_id_token = begin_timing_id()

        try:
            input_started_at = time.monotonic()
            await emit_timing_event(
                stream_callback,
                "input",
                "start",
                model=str(getattr(self, "model_name", "") or "") or None,
            )
            # Capture the profile above before this first await.  A turn that
            # waits for another native runner must keep its original policy
            # even if the shared client is switched to chat meanwhile.
            async with self._native_runner_lock_scope():
                # Do not let a new turn clear another task's compatibility
                # metadata while that task is still in its runner/review loop.
                self._last_context_snapshots = []
                self._last_memory_selection_observation = None
                # A provider exception can occur before _run_once_with_agent
                # publishes a new snapshot.  Clear all legacy evidence at the
                # turn boundary so TerminalMode cannot mistake the previous
                # turn's successful create for this turn's mutation.
                for attribute, empty_value in (
                    ("_last_turn_tool_records", []),
                    ("_last_tool_calls", []),
                    ("_last_audit_tool_calls", []),
                    ("_last_agentic_completion_evidence", {}),
                    ("_last_generation_failure", None),
                    ("_last_turn_tool_rounds_exhausted", False),
                    ("_last_turn_tool_loop_failed", False),
                ):
                    if hasattr(self, attribute):
                        try:
                            setattr(self, attribute, empty_value)
                        except Exception:
                            continue
            suppress_automatic_context = bool(
                getattr(get_turn_context(), "suppress_automatic_context", False)
            )
            private_window = persona().private_window()
            if private_window is not None:
                private_window.verify(self)
            direct_social = (
                private_window is None
                and not suppress_automatic_context
                and is_direct_social_turn(user_input)
                and not self._required_command_tool_name(user_input)
            )
            if direct_social:
                self._native_tools_enabled = False
            project_context = (
                None
                if suppress_automatic_context
                else await self._resolve_project_context()
            )
            project_token = set_runtime_project_context(
                None if private_window is not None else project_context
            )
            # Project-scoped skills/tools are intentionally discovered per turn so
            # edits made during the previous turn are visible without a restart.
            previous_registry_project = getattr(self, "_runtime_registry_project_id", None)
            registry_project = (
                previous_registry_project
                if suppress_automatic_context or private_window is not None
                else str((project_context or {}).get("id") or "") or None
            )
            if (
                private_window is None
                and not suppress_automatic_context
                and not direct_social
                and (project_context or previous_registry_project is not None)
            ):
                # ロード済み pack はレジストリ再構築後も同じ session オブジェクトを
                # 渡すことで維持される。
                trusted_parent_context = None
                if isinstance(project_context, dict):
                    try:
                        from ...services.agent_run_scope_service import (
                            TRUSTED_PARENT_CONTEXT_KEY,
                            resolve_trusted_parent_run_context,
                        )

                        trusted_parent_context = resolve_trusted_parent_run_context(
                            project_context.get(TRUSTED_PARENT_CONTEXT_KEY),
                            parent_run_id=get_current_agent_run_id(),
                        )
                    except Exception:
                        # Raw/model-provided scope fields are never promoted
                        # into a runtime authority.  The registry's own
                        # fail-closed guard handles write workers when the
                        # trusted marker is absent or mismatched.
                        trusted_parent_context = None
                self._tool_registry = build_runtime_tool_registry(
                    self.config,
                    project_context=project_context,
                    client=self,
                    trusted_parent_context=trusted_parent_context,
                )
                ensure_load_tool_pack_tool(self._tool_registry, self)
                self.agent = self._create_character_agent()
            self._runtime_registry_project_id = registry_project
            self._current_context_bundle = (
                None
                if private_window is not None or suppress_automatic_context or direct_social
                else await self._build_context_bundle_for_prompt(
                    user_input, project_context, stream_callback
                )
            )

            if (
                private_window is None
                and not suppress_automatic_context
                and self.memory_manager
                and not self.memory_manager.is_initialized()
            ):
                await self.memory_manager.initialize()

            if private_window is None and not suppress_automatic_context:
                await self._sync_history_with_current_session()

            # Bind the effective policy before any reasoning/specialist/tool
            # child is spawned.  Contextvars make this inherited by nested
            # Job Step calls while keeping concurrent sessions isolated.
            self._privacy_project_metadata = (
                {}
                if suppress_automatic_context
                else (
                    dict((project_context or {}).get("metadata") or {})
                    if isinstance(project_context, dict)
                    and isinstance((project_context or {}).get("metadata"), dict)
                    else {}
                )
            )
            # Lightweight compatibility callers (and a few integrations that
            # invoke ``_generate_async`` with a stub client) may not construct
            # the native runner at all.  The native runner is only needed by
            # the eventual provider call, so keep policy binding resilient and
            # skip runner-specific updates when it is absent.
            turn_runner = getattr(self, "_turn_runner", None)
            privacy_gateway = getattr(turn_runner, "privacy_gateway", None)
            privacy_session_context = (
                {}
                if suppress_automatic_context
                else getattr(self, "_privacy_session_context", None)
            )
            if isinstance(privacy_gateway, OutboundPrivacyGateway):
                privacy_gateway.update_policy_context(
                    session_context=privacy_session_context,
                    project_metadata=self._privacy_project_metadata,
                )
            privacy_policy_token = set_privacy_policy_context(
                session_context=privacy_session_context,
                project_metadata=self._privacy_project_metadata,
            )

            if private_window is not None:
                external_persistence = True
                self._current_prompt_dynamic_context = []
                self._current_prompt_stable_context = []
                self._current_tool_hint_context = ""
                self._current_memory_recall_context = ""
                self._current_project_cache_revision = ""
                return await persona().respond_in_window(
                    self,
                    private_window,
                    user_input,
                    image_data=image_data,
                    stream_callback=stream_callback,
                    generation_policy=generation_policy,
                )

            # Pre-routing is advisory only: the Host builds the currently
            # authorized pack set, Jev may select one ID, and the Host
            # revalidates before mutating ToolPackSession. Explicit/trusted
            # auto-loads and the normal load_tool_pack fallback remain intact.
            self._last_tool_pack_pre_route = {}
            if not suppress_automatic_context and not direct_social:
                try:
                    self._last_tool_pack_pre_route = (
                        await pre_route_tool_pack_for_request(
                            self._tool_registry,
                            self,
                            user_input,
                            config=self.config,
                            project_context=project_context,
                        )
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # A decision-layer outage must never break the existing
                    # provider/tool exposure path.
                    self._last_tool_pack_pre_route = {
                        "status": "fallback",
                        "reason": type(exc).__name__,
                    }

            external_persistence = bool(
                getattr(self, "external_persistence_enabled", False)
            )

            if (
                not suppress_automatic_context
                and self.memory_manager
                and not external_persistence
            ):
                try:
                    if self.current_session_id:
                        await self.memory_manager.add_message_to_session(
                            session_id=self.current_session_id,
                            role="user",
                            content=user_input,
                            metadata=self._get_memory_metadata(),
                            branch_from_message_id=getattr(
                                self, "current_edit_message_id", None
                            ),
                            defer_cross_session_index=True,
                        )
                except Exception as e:
                    print(
                        f"[AgentLLMClient] Failed to save user message to memory: {e}"
                    )

            if not suppress_automatic_context:
                async with self._native_runner_lock_scope():
                    self.history_manager.add_message("user", user_input)

            # Keep role boundaries intact.  The legacy text rendering remains
            # available for diagnostics and compatibility callers, but is no
            # longer used as the model transcript.
            # Past-chat retrieval runs through the scoped search tool. An ordinary
            # turn must not initiate an implicit query or reuse another turn's result.
            self._current_memory_recall_duration_ms = 0.0
            tool_hint_started = time.perf_counter()
            tool_hint_context = (
                ""
                if suppress_automatic_context
                else await self._build_tool_hint_context(user_input)
            )
            self._current_tool_hint_duration_ms = (
                time.perf_counter() - tool_hint_started
            ) * 1000
            context = self._build_model_prompt_messages(
                user_input,
                tool_hint_context=tool_hint_context,
                project_context=project_context,
            )
            try:
                context_chars = len(
                    json.dumps(context, ensure_ascii=False, separators=(",", ":"))
                    if isinstance(context, list)
                    else str(context or "")
                )
                context_messages = len(context) if isinstance(context, list) else 1
            except Exception:
                context_chars = len(str(context or ""))
                context_messages = 1
            await emit_timing_event(
                stream_callback,
                "input",
                "end",
                started_at=input_started_at,
                model=str(getattr(self, "model_name", "") or "") or None,
                input_chars=context_chars,
                message_count=context_messages,
                tool_hint_chars=len(str(tool_hint_context or "")),
            )
            response: Optional[str] = None
            required_tool_name = (
                None
                if suppress_automatic_context
                else self._required_command_tool_name(user_input)
            )
            try:
                available_tools = self._get_available_tools()
            except (AttributeError, TypeError):
                available_tools = []

            if (
                not suppress_automatic_context
                and not required_tool_name
                and self.reasoning_manager
                and self._legacy_reasoning_manager_allowed_for_turn(
                    available_tools
                )
                and self.reasoning_manager.is_reasoning_required(
                    user_input,
                    available_tools,
                )
            ):
                print("[AgentLLMClient] Entering reasoning mode")

                progress_callback = stream_callback
                if stream_callback:
                    await stream_callback(
                        "stream_start",
                        {
                            "status": "reasoning",
                            "message": "方針を整理しています",
                        },
                    )

                response = await self.reasoning_manager.execute_reasoning_mode(
                    user_input=user_input,
                    context={
                        "available_tools": available_tools,
                        "conversation_history": self.history_manager.get_all(),
                        "character_name": self.character_name,
                        "project_context": (
                            sanitize_project_context_for_chat(
                                get_runtime_project_context()
                            )
                            if self._project_context_enabled_for_turn()
                            else None
                        ),
                        "runtime_context": (
                            "\n\n".join(
                                part
                                for part in [
                                    tool_hint_context,
                                    (
                                        self._context_bundle_for_turn(
                                            self._project_context_enabled_for_turn()
                                        ).render_for_prompt()
                                        if self._current_context_bundle
                                        else ""
                                    ),
                                ]
                                if part
                            )
                        ),
                    },
                    progress_callback=progress_callback,
                    steering_callback=steering_callback,
                )

                if stream_callback:
                    await stream_callback("stream_end", {"content": response})

                if (
                    not suppress_automatic_context
                    and self.memory_manager
                    and not external_persistence
                ):
                    try:
                        if self.current_session_id:
                            await self.memory_manager.add_message_to_session(
                                session_id=self.current_session_id,
                                role="assistant",
                                content=response,
                                metadata=self._get_memory_metadata(),
                                defer_cross_session_index=True,
                            )
                    except Exception as e:
                        print(
                            f"[AgentLLMClient] Failed to save assistant message to memory: {e}"
                        )

            if response is not None:
                if not suppress_automatic_context:
                    async with self._native_runner_lock_scope():
                        self.history_manager.add_message("assistant", response)
                        self._last_model_transcript = [
                            *self.history_manager.get_model_messages(),
                            {"role": "assistant", "content": response},
                        ]
                        self.history_manager.set_model_messages(
                            self._last_model_transcript
                        )
                return response

            try:
                # Team/Subagent specialist forcing was retired in P5.
                # Ordinary turns use the registered Agent tools; the P3
                # delegate path owns explicit cross-Agent delegation.
                effective_agent = Agent(
                    name=self.agent.name,
                    instructions=self._build_effective_instructions(),
                    tools=self._get_effective_tools_for_current_session(),
                    model=self.model_name,
                    model_settings=self.agent.model_settings,
                )
                required_specialist_tool = None
                if required_tool_name:
                    effective_agent = self._agent_requiring_tool(
                        effective_agent,
                        required_tool_name,
                    )
                if not suppress_automatic_context:
                    context = await self._append_pending_steering_to_context(
                        context, steering_callback, stream_callback
                    )
                effective_user_input = get_current_user_input() or user_input
                async def _run_turn_generation() -> str:
                    # edition:personal begin free-team
                    if not required_tool_name:
                        from ...services import aoidots_chat

                        aoidots_route = aoidots_chat.chat_route(self, image=image_data)
                        if aoidots_route is not None:
                            answered = await aoidots_chat.run_chat_turn(
                                self, aoidots_route, user_input, stream_callback=stream_callback,
                                steering_callback=steering_callback,
                            )
                            if answered is not None:
                                return answered
                    # edition:personal end free-team
                    if required_tool_name:
                        return await self._run_once_with_agent(
                            effective_agent,
                            self._add_image_to_prompt_messages(context, image_data),
                            stream_callback,
                            required_tool_name=required_tool_name,
                        )
                    if required_specialist_tool:
                        return await self._run_once_with_agent(
                            effective_agent,
                            self._add_image_to_prompt_messages(context, image_data),
                            stream_callback,
                            required_tool_name=required_specialist_tool,
                        )
                    return await self._run_agentic_completion_loop(
                        effective_agent,
                        self._add_image_to_prompt_messages(context, image_data),
                        stream_callback,
                        user_input=effective_user_input,
                    )

                response = await _run_turn_generation()
            except Exception:
                # The caller owns the terminal/user-visible error boundary.
                # Logging here and re-raising duplicates the same traceback at
                # outer boundaries such as HeartbeatRunner.
                raise

            existing = getattr(self, "current_assistant_message_id", None)
            if not existing:
                self.current_assistant_message_id = str(uuid.uuid4())
            assistant_message_id = self.current_assistant_message_id
            if not suppress_automatic_context:
                response = await persona().attach_response_media(
                    self,
                    response or "",
                    message_id=assistant_message_id,
                    stream_callback=stream_callback,
                    agent_run_id=get_current_agent_run_id(),
                    user_text=effective_user_input or "",
                )

            if (
                not suppress_automatic_context
                and self.memory_manager
                and not external_persistence
            ):
                try:
                    if self.current_session_id:
                        await self.memory_manager.add_message_to_session(
                            session_id=self.current_session_id,
                            role="assistant",
                            content=response,
                            metadata=self._get_memory_metadata(),
                            message_id=assistant_message_id,
                            defer_cross_session_index=True,
                        )
                except Exception as e:
                    print(
                        f"[AgentLLMClient] Failed to save assistant message to memory: {e}"
                    )

            turn_snapshot = _native_turn_result_snapshot.get()
            if not suppress_automatic_context:
                async with self._native_runner_lock_scope():
                    self.history_manager.add_message("assistant", response)
                    # A native result already carries its model transcript.  Use
                    # the task-local copy when available rather than whatever a
                    # concurrent turn most recently stored in the shared
                    # ``_last_*`` compatibility fields.
                    turn_model_transcript = (
                        turn_snapshot.get("model_transcript")
                        if turn_snapshot is not None
                        else None
                    )
                    if turn_model_transcript:
                        self._last_model_transcript = [
                            dict(message) for message in turn_model_transcript
                        ]
                        active_model_transcript = turn_snapshot.get(
                            "active_model_transcript"
                        ) or compact_model_transcript_for_history(
                            self._last_model_transcript,
                            getattr(self, "config", None),
                        )
                        self.history_manager.set_model_messages(
                            active_model_transcript
                        )
                    elif not self._last_model_transcript:
                        self._last_model_transcript = [
                            *self.history_manager.get_model_messages(),
                            {"role": "assistant", "content": response},
                        ]
                        self.history_manager.set_model_messages(
                            self._last_model_transcript
                        )

                    self.check_and_summarize_history(self.history_manager)

            return response
        except GenerationInterrupted:
            # The bounded continuation snapshot is attached to the exception
            # by the child Job before the attempt-local state is
            # reset below.  Keep the exception on the original path while the
            # response handler builds the retry prompt from that snapshot.
            raise
        finally:
            if direct_social:
                self._native_tools_enabled = previous_native_tools
            if not external_persistence and not getattr(
                self, "_hold_cross_session_index", False
            ):
                schedule_deferred_session_index(
                    getattr(self, "memory_manager", None),
                    getattr(self, "current_session_id", None),
                )
            _native_turn_result_snapshot.reset(native_turn_snapshot_token)
            _native_generation_policy_snapshot.reset(native_generation_policy_token)
            reset_current_generation_policy(generation_policy_token)
            reset_current_user_input(tool_policy_token)
            reset_runtime_specialist_provider(specialist_provider_token)
            reset_current_generation_mutation_gate(generation_mutation_gate_token)
            reset_current_continuation_state(continuation_state_token)
            if project_token is not None:
                reset_runtime_project_context(project_token)
            if privacy_policy_token is not None:
                reset_privacy_policy_context(privacy_policy_token)
            reset_timing_id(native_timing_id_token)
            capture_context_manifest_before_context_clear(self)
            self._current_context_bundle = None
            self._current_prompt_stable_context = []
            self._current_prompt_dynamic_context = []
            self._current_project_cache_revision = ""

    async def _run_streamed_with_callback(
        self, agent: Agent, context: str, callback: StreamCallback
    ) -> str:
        """Native runtime streaming callback bridge."""
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        isolated_runner_state: dict[str, Any] = {}
        isolated_runner_gateway_previous: OutboundPrivacyGateway | None = None
        isolated_runner_gateway_active = False
        if suppress_automatic_context:
            # Direct callers can enter this bridge without TerminalMode's
            # provider snapshot.  Preserve the runner's ordinary state and
            # install an empty gateway before any policy update or native run.
            for name in (
                "conversation_state_mode",
                "provider_state",
                "prompt_cache_key",
                "prompt_cache_retention",
                "reasoning_summary_enabled",
            ):
                if hasattr(self._turn_runner, name):
                    value = getattr(self._turn_runner, name)
                    isolated_runner_state[name] = value
            candidate_gateway = getattr(self._turn_runner, "privacy_gateway", None)
            if not isinstance(candidate_gateway, OutboundPrivacyGateway):
                raise RuntimeError(
                    "AoiTalk Help isolated privacy gateway is unavailable"
                )
            isolated_runner_gateway_previous = candidate_gateway
            try:
                turn = get_turn_context()
                isolated_gateway = OutboundPrivacyGateway(
                    getattr(self._turn_runner, "config", None)
                    or getattr(self, "config", None),
                    user_id=str(
                        getattr(turn, "user_id", None)
                        or self._get_session_user_id()
                        or ""
                    ),
                    session_id=str(
                        getattr(turn, "session_id", None)
                        or getattr(self, "current_session_id", None)
                        or ""
                    ),
                    session_context={},
                    project_metadata={},
                )
                setattr(isolated_gateway, "_aoitalk_help_isolated", True)
                self._turn_runner.privacy_gateway = isolated_gateway
                isolated_runner_gateway_active = True
            except Exception as exc:
                raise RuntimeError(
                    "AoiTalk Help isolated privacy gateway is unavailable"
                ) from exc
        # This bridge is a separate native-runner entry used by capability
        # based callers.  Keep its budget semantics identical to
        # ``_run_once_with_agent`` and always restore the runner default after
        # the call, including cancellation/error paths.
        run_generation_policy = self._snapshot_generation_policy()
        native_tool_round_budget = self._native_tool_round_budget(
            generation_policy=run_generation_policy,
        )
        privacy_policy_token = set_privacy_policy_context(
            session_context=(
                {}
                if suppress_automatic_context
                else getattr(self, "_privacy_session_context", None)
            ),
            project_metadata=(
                {}
                if suppress_automatic_context
                else getattr(self, "_privacy_project_metadata", None)
            ),
        )
        privacy_gateway = getattr(self._turn_runner, "privacy_gateway", None)
        if isinstance(privacy_gateway, OutboundPrivacyGateway) and (
            not suppress_automatic_context or isolated_runner_gateway_active
        ):
            privacy_gateway.update_policy_context(
                session_context=(
                    {}
                    if suppress_automatic_context
                    else getattr(self, "_privacy_session_context", None)
                ),
                project_metadata=(
                    {}
                    if suppress_automatic_context
                    else getattr(self, "_privacy_project_metadata", None)
                ),
            )
        snapshot_token = None
        if _native_turn_result_snapshot.get() is None:
            snapshot_token = _native_turn_result_snapshot.set({})
        try:
            async with self._native_runner_lock_scope():
                _configure_turn_context_snapshot(self, self._turn_runner)
                turn_snapshot = _native_turn_result_snapshot.get()
                if turn_snapshot is not None:
                    turn_snapshot["usage_metadata"] = {
                        "agent_run_id": get_current_agent_run_id(),
                        "provider_label": str(
                            getattr(self, "provider_label", "openai") or "openai"
                        ),
                        "requested_model": str(agent.model or self.model_name),
                        "session_id": getattr(self, "current_session_id", None),
                        "user_id": self._get_session_user_id(),
                        "project_id": getattr(self, "current_project_id", None),
                        "agent_name": str(agent.name or self.character_name),
                    }
                previous_max_tool_rounds = getattr(
                    self._turn_runner,
                    "max_tool_rounds",
                    None,
                )
                if previous_max_tool_rounds is not None:
                    self._turn_runner.max_tool_rounds = max(
                        previous_max_tool_rounds,
                        native_tool_round_budget,
                    )
                if not suppress_automatic_context:
                    self._last_generation_failure = None
                    self._last_provider_terminal_evidence = None
                    self._last_provider_failure = None
                try:
                    result = await self._turn_runner.run(
                        agent,
                        context,
                        stream_callback=callback,
                    )
                finally:
                    if previous_max_tool_rounds is not None:
                        self._turn_runner.max_tool_rounds = previous_max_tool_rounds
            result_context_snapshots = list(
                getattr(result, "context_snapshots", None) or []
            )
            result_provider_terminal = sanitize_terminal_evidence(
                getattr(result, "provider_terminal", None)
            )
            if not suppress_automatic_context:
                self._last_generation_failure = getattr(
                    result,
                    "generation_failure",
                    None,
                )
                self._last_provider_terminal_evidence = result_provider_terminal
                self._last_provider_failure = getattr(result, "provider_failure", None)
            result_tool_records = list(getattr(result, "tool_calls", None) or [])
            turn_snapshot = _native_turn_result_snapshot.get()
            if turn_snapshot is not None:
                turn_snapshot.update(
                    {
                        "context_snapshots": list(result_context_snapshots),
                        "tool_records": list(result_tool_records),
                        "tool_rounds_exhausted": bool(
                            getattr(result, "tool_rounds_exhausted", False)
                        ),
                        "generation_failure": getattr(
                            result,
                            "generation_failure",
                            None,
                        ),
                        "provider_terminal": result_provider_terminal,
                        "usage_records": [
                            dict(item)
                            for item in (getattr(result, "usage_records", None) or [])
                            if isinstance(item, dict)
                        ],
                    }
                )
            if not suppress_automatic_context:
                self._publish_native_agent_run_state(
                    get_current_agent_run_id(),
                    tool_records=result_tool_records,
                    usage_records=[
                        dict(item)
                        for item in (getattr(result, "usage_records", None) or [])
                        if isinstance(item, dict)
                    ],
                    failure=getattr(result, "generation_failure", None),
                    provider_terminal=result_provider_terminal,
                    usage_batch_id=(
                        str(
                            (turn_snapshot or {}).get("native_usage_batch_id")
                            or ""
                        )
                        or None
                    ),
                )
            await self._record_native_usage(result, agent)
            if not suppress_automatic_context:
                async with self._native_runner_lock_scope():
                    self._last_context_snapshots = list(result_context_snapshots)
                    self._last_turn_tool_records = list(result_tool_records)
                    self._last_turn_tool_rounds_exhausted = bool(
                        getattr(result, "tool_rounds_exhausted", False)
                    )
            return result.final_output
        finally:
            if snapshot_token is not None:
                _native_turn_result_snapshot.reset(snapshot_token)
            reset_privacy_policy_context(privacy_policy_token)
            if isolated_runner_gateway_active:
                self._turn_runner.privacy_gateway = isolated_runner_gateway_previous
            if isolated_runner_state:
                for name, value in isolated_runner_state.items():
                    try:
                        setattr(self._turn_runner, name, value)
                    except Exception:
                        continue

    def get_generation_metadata(self) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {}
        # Keep the effective Main route alongside existing turn metadata.  The
        # value is additive (no DB schema change) and lets title/memory/chat
        # records be audited without consulting provider-specific defaults.
        metadata["route"] = {
            "provider": str(getattr(self, "provider_label", "") or "").strip().lower() or None,
            "model": str(getattr(self, "model_name", "") or "").strip() or None,
            "route_source": str(
                getattr(self, "_route_source", "main_inherit") or "main_inherit"
            ).strip(),
        }
        from ...services.session_llm_generation import (
            session_generation_route_metadata_for,
        )

        projected_route = session_generation_route_metadata_for(self)
        if isinstance(projected_route, dict) and isinstance(projected_route.get("route_fallback"), dict):
            metadata["route_fallback"] = projected_route["route_fallback"]
        current_route_source = metadata["route"]["route_source"]
        # Explicit response-model, Team, and other client-owned route stamps
        # remain authoritative.  The projection only fills the implicit Main
        # metadata that would otherwise describe the durable client's provider
        # instead of its ephemeral session turn.
        if (
            isinstance(projected_route, dict)
            and current_route_source in {"main_inherit", "runtime_main"}
        ):
            metadata["route"] = {
                "provider": str(projected_route.get("provider") or "").strip().lower() or None,
                "model": str(projected_route.get("model") or "").strip() or None,
                "route_source": str(
                    projected_route.get("route_source") or "session_main_route"
                ).strip(),
            }
        if self._last_context_snapshots:
            bounded_snapshot = sanitized_snapshot_series(
                self._last_context_snapshots
            )
            if bounded_snapshot:
                metadata["context_snapshot"] = bounded_snapshot
        manifest = context_manifest_metadata(self)
        if manifest is not None:
            metadata["context_manifest"] = manifest
        from ...services.memory_selection_observation import observation_for_current_turn
        memory_observation = observation_for_current_turn(
            getattr(self, "_last_memory_selection_observation", None)
        )
        if memory_observation is not None:
            metadata["memory_selection_observation"] = memory_observation
        if self._last_model_transcript:
            metadata["model_transcript"] = redact_sensitive_model_transcript(
                [
                    dict(message)
                    for message in self._last_model_transcript
                    if isinstance(message, dict)
                ]
            )
        metadata["conversation_state"] = {
            "mode": self._provider_state_mode,
            "provider_managed": self._provider_state_mode == "provider-managed",
            "active": bool(self._provider_state.get("previous_response_id")),
            "previous_response_id_valid": bool(
                self._provider_state.get("previous_response_id")
            ),
        }
        if getattr(self, "_last_usage_records", None):
            totals: Dict[str, Any] = {}
            for record in self._last_usage_records:
                for key, value in record.items():
                    # bool is an int subclass; summing the reasoning flag
                    # would store 1 instead of true and lose its meaning.
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        continue
                    totals[key] = totals.get(key, 0) + value
            reasoning_flags = {
                record.get("output_includes_reasoning")
                for record in self._last_usage_records
                if isinstance(record.get("output_includes_reasoning"), bool)
            }
            if len(reasoning_flags) == 1:
                totals["output_includes_reasoning"] = next(iter(reasoning_flags))
            totals["requests"] = len(self._last_usage_records)
            metadata["cache_usage"] = totals
        return metadata
