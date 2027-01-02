"""
Gemini LLM engine implementation with Function Calling support
"""

import os
import asyncio
import copy
import weakref
import inspect
import threading
import concurrent.futures
import uuid
import json
import logging
import time
import io
import math
import mimetypes
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any, Union, Generator, NoReturn
import google.generativeai as genai
from google.generativeai import client as genai_client
from google.generativeai.types import file_types
from google.ai.generativelanguage import CountTokensRequest, FunctionCallingConfig, GenerateContentRequest
from google.api_core.client_options import ClientOptions
from google.api_core.exceptions import DeadlineExceeded
from google.generativeai.types import (
    HarmCategory,
    HarmBlockThreshold,
    FunctionDeclaration,
    Tool,
)

from .gemini_model_contract import (
    GEMINI_4_TEXT_MODELS,
    GEMINI_HELIUM_MODEL,
    GEMINI_HYDROGEN_MODEL,
    GEMINI_NEON_HIGH_EFFORT,
    GEMINI_NEON_LEASE_OUTPUT_LIMIT,
    GEMINI_NEON_MODEL,
)
from ..config import Config
from ..persona_slot import current as persona
from ..tools.registry import ToolRegistry, get_registry
from ..tools.adapters import GeminiAdapter
from ..memory.manager import ConversationMemoryManager
from ..memory.config import MemoryConfig
from ..services.project_context import (
    ProjectContextResolver,
    format_minimal_project_context_for_chat_prompt,
    format_project_context_for_chat_prompt,
    get_runtime_project_context,
    project_context_enabled_for_client,
    reset_runtime_project_context,
    set_runtime_project_context,
)
from ..services.context_builder import ContextBuilder, ContextBundle
from .manager_parts.context_building import current_datetime_context, strip_project_context_bundle
from ..services.turn_context import (
    AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
    plain_generation_requires_help_prompt,
    get_turn_context,
    usage_ledger_suppressed,
)
from .prompts import build_unified_instructions
from .runtime_tool_registry import (
    build_runtime_tool_registry,
    build_runtime_tool_registry_for_client,
)
from .tool_packs import ensure_load_tool_pack_tool
from .tool_exposure import (
    filtered_registry_for_client,
    get_strict_tool_allowlist,
    is_review_generation,
)
from .generation_policy import (
    DEFAULT_GENERATION_POLICY,
    GenerationProfile,
    get_client_generation_policy,
    reset_current_generation_policy,
    set_current_generation_policy,
)
from .generation_cancellation import GenerationInterrupted, PlanningInteractionTerminated
from .agent_run_budget import (
    AgentRunBudgetStop,
    budget_failure_generation_failure,
    get_agent_run_budget,
    is_http_429_error,
)
from .agentic_completion import (
    format_tool_execution_evidence,
    render_messages_for_review,
    run_agentic_completion_loop_sync,
    tool_loop_completion_confirmed,
)
from .agent_runtime import (
    OpenAIToolCallRecord,
    build_tool_hint_context_sync,
    compose_tool_hint_user_message,
    guard_tool_execution_claims,
)
from .tool_policy import reset_current_user_input, set_current_user_input
from .turn_stream_events import (
    bind_stream_callback_loop,
    emit_assistant_text,
    emit_thinking,
    emit_tool_end,
    emit_tool_start,
    make_sync_stream_emitter,
)
from .unified_turn_runtime import RegistryToolRouter, UnifiedToolCall, UnifiedToolResult
from .multimodal import data_url_to_bytes, normalize_image_payloads
from .conversation_context import persist_usage_sync, project_prompt_cache_key
from .context_snapshot import (
    capture_context_manifest_before_context_clear,
    component,
    context_manifest_metadata,
    context_bundle_partition_components,
    message_components,
    reconcile_snapshot,
    sanitized_snapshot_series,
    snapshot,
    without_text,
)
from ..services.user_settings_service import get_user_custom_instructions_sync
from ..services.outbound_privacy_service import (
    EgressDescriptor,
    OutboundPrivacyGateway,
    PrivacyError,
    get_privacy_policy_context,
)
from ..utils.logging_config import FILE_ONLY_LOG_EXTRA
from ..utils.startup_console import safe_startup_reason


logger = logging.getLogger(__name__)

_GEMINI_THINKING_BUDGET = 2048
_GEMINI_API_HOST = "generativelanguage.googleapis.com"
# edition:personal begin free-team
GEMINI_FREE_TEAM_WIRE_CONFIG = "runtime.gemini_free_team_wire"
# edition:personal end free-team
_GEMINI_SAMPLING_FIELDS = frozenset({"candidate_count", "temperature", "top_p", "top_k"})


def _gemini_neon_high_level() -> int | None:
    generation = GenerateContentRequest.pb().DESCRIPTOR.fields_by_name["generation_config"].message_type
    thinking = generation.fields_by_name.get("thinking_config")
    level = thinking.message_type.fields_by_name.get("thinking_level") if thinking else None
    high = level.enum_type.values_by_name.get("HIGH") if level and level.enum_type else None
    return high.number if high is not None else None


def _gemini4_generation_kwargs(model: str, output_limit: int | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"max_output_tokens": output_limit} if output_limit is not None else {}
    if model in {GEMINI_NEON_MODEL, GEMINI_HYDROGEN_MODEL, GEMINI_HELIUM_MODEL}:
        level = _gemini_neon_high_level()
        if level is not None:
            kwargs["thinking_config"] = {"thinking_level": level}
        # The installed v1beta SDK cannot encode thinking_config. Neon
        # selects its documented High level when that field is absent.
    return kwargs


# edition:personal begin free-team
def _stop_free_team_gemini(reason: str) -> NoReturn:
    from ..services.free_team_service import FreeTeamUnavailableError

    raise FreeTeamUnavailableError(reason)
# edition:personal end free-team


# edition:personal begin free-team
class GeminiFreeTeamWireGuard:
    """Limit all SDK sends to the bytes, rounds and time booked by one lease."""

    def __init__(self, lease: Any) -> None:
        model = getattr(lease, "model", None)
        proof = getattr(lease, "gemini_observation_id", None)
        mode = getattr(lease, "billing_mode", None)
        valid_until = getattr(lease, "gemini_valid_until", None)
        self.input_limit = getattr(lease, "gemini_input_token_limit", None)
        self.output_limit = getattr(lease, "max_output_tokens", None)
        self.request_limit = getattr(lease, "gemini_request_limit", None)
        from .gemini_free_models import BY_MODEL
        self._dedicated_free = (
            mode == "free_tier" and getattr(lease, "gemini_dedicated_free_key", False) is True
            and getattr(lease, "credential_profile_id", None) == "gemini-free"
            and isinstance(model, str) and model in BY_MODEL
            and getattr(lease, "candidate_id", None) == BY_MODEL[model].candidate_id
            and bool(getattr(lease, "api_key", None))
        )
        if (
            not isinstance(model, str) or not (model.startswith("gemini-") or (mode == "free_tier" and model in BY_MODEL))
            or (not self._dedicated_free and (not isinstance(proof, str) or not proof))
            or mode not in {"free_tier", "promo_credit"}
            or not isinstance(valid_until, datetime)
            or any(type(limit) is not int or limit <= 0 for limit in (
                1 if self._dedicated_free else self.input_limit, self.output_limit, self.request_limit
            ))
        ):
            _stop_free_team_gemini("gemini_wire_lease_unverified")
        if str(getattr(lease, "base_url", "") or "").rstrip("/") not in {
            "", f"https://{_GEMINI_API_HOST}"
        }:
            _stop_free_team_gemini("gemini_wire_endpoint_unverified")
        self._model = f"models/{model}"
        self._gemini4 = model in GEMINI_4_TEXT_MODELS
        self._neon = model == GEMINI_NEON_MODEL
        if self._neon and (
            mode != "promo_credit"
            or getattr(lease, "effort", None) != GEMINI_NEON_HIGH_EFFORT
            or self.output_limit > GEMINI_NEON_LEASE_OUTPUT_LIMIT
        ):
            _stop_free_team_gemini("gemini_wire_lease_unverified")
        self.billed_output_limit = self.output_limit if self._neon else 2 * self.output_limit
        # For Neon promo turns only, local function declarations may use
        # the already-reserved multi-request envelope. A one-request lease
        # remains text-only; every wire send is still checked and metered.
        self.allow_functions = mode == "free_tier" or (self._neon and self.request_limit > 1)
        self._valid_until = (
            valid_until.replace(tzinfo=timezone.utc) if valid_until.tzinfo is None else valid_until
        )
        self._lock = threading.Lock()
        self._closed = False
        self._requests = 0

    @property
    def requests(self) -> int:
        with self._lock:
            return self._requests

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _check_request(self, request: Any) -> tuple[int, int]:
        if not isinstance(request, GenerateContentRequest):
            _stop_free_team_gemini("gemini_wire_request_unverified")
        wire = GenerateContentRequest.pb(request)
        known = type(wire)()
        known.CopyFrom(wire)
        known.DiscardUnknownFields()
        if known.ByteSize() != wire.ByteSize():
            # Legacy SDKs preserve newer Part fields as opaque protobuf data.
            # Accept only the documented thought flag and signature in model
            # turns. Never permit unknown fields on tools or request config.
            from google.protobuf.unknown_fields import UnknownFieldSet
            checked = type(wire)()
            checked.CopyFrom(wire)
            if self.allow_functions:
                for content in checked.contents:
                    if content.role != "model":
                        continue
                    for part in content.parts:
                        try:
                            unknown = list(UnknownFieldSet(part))
                        except (NotImplementedError, TypeError, ValueError):
                            _stop_free_team_gemini("gemini_wire_request_unverified")
                        if not unknown:
                            continue
                        if (len({f.field_number for f in unknown}) != len(unknown)
                                or any(not (
                                    (f.field_number == 11 and f.wire_type == 0 and f.data in (0, 1))
                                    or (f.field_number == 13 and f.wire_type == 2 and isinstance(f.data, bytes))
                                ) for f in unknown)):
                            _stop_free_team_gemini("gemini_wire_request_unverified")
                        # DiscardUnknownFields also recurses. Reject any unknown
                        # nested function data before stripping the Part metadata.
                        for field, value in part.ListFields():
                            if field.message_type is not None:
                                nested = type(value)()
                                nested.CopyFrom(value)
                                nested.DiscardUnknownFields()
                                if nested.ByteSize() != value.ByteSize():
                                    _stop_free_team_gemini("gemini_wire_request_unverified")
                        part.DiscardUnknownFields()
            if checked.SerializeToString(deterministic=True) != known.SerializeToString(deterministic=True):
                _stop_free_team_gemini("gemini_wire_request_unverified")
        if wire.model != self._model:
            _stop_free_team_gemini("gemini_wire_model_mismatch")
        if wire.cached_content:
            _stop_free_team_gemini("gemini_wire_cache_unmetered")
        if {field.name for field, _ in wire.ListFields()} - {
            "model", "system_instruction", "contents", "tools", "tool_config",
            "safety_settings", "generation_config",
        }:
            _stop_free_team_gemini("gemini_wire_request_unverified")
        generation = wire.generation_config
        if not 0 < generation.max_output_tokens <= self.output_limit:
            _stop_free_team_gemini("gemini_wire_output_unbounded")
        generation_fields = {field.name for field, _ in generation.ListFields()}
        allowed_fields = {
            "max_output_tokens",
            "stop_sequences", "response_mime_type", "response_schema",
        }
        if not self._gemini4:
            if generation.candidate_count != 1:
                _stop_free_team_gemini("gemini_wire_output_unbounded")
            allowed_fields.update(_GEMINI_SAMPLING_FIELDS)
        elif self._neon:
            level = _gemini_neon_high_level()
            if level is not None:
                allowed_fields.add("thinking_config")
                if (
                    not generation.HasField("thinking_config")
                    or {field.name for field, _ in generation.thinking_config.ListFields()} != {"thinking_level"}
                    or generation.thinking_config.thinking_level != level
                ):
                    _stop_free_team_gemini("gemini_wire_generation_unmetered")
        if generation_fields - allowed_fields or generation.response_mime_type not in {"", "text/plain", "application/json"}:
            _stop_free_team_gemini("gemini_wire_generation_unmetered")
        disabled_tools = wire.tool_config.function_calling_config.mode == FunctionCallingConfig.Mode.NONE
        if (
            wire.tools or (wire.HasField("tool_config") and not disabled_tools)
        ) and not self.allow_functions:
            _stop_free_team_gemini("gemini_wire_billable_tool")
        if any({field.name for field, _ in tool.ListFields()} != {"function_declarations"} for tool in wire.tools):
            _stop_free_team_gemini("gemini_wire_billable_tool")
        if wire.HasField("tool_config") and {field.name for field, _ in wire.tool_config.ListFields()} - {
            "function_calling_config",
        }:
            _stop_free_team_gemini("gemini_wire_billable_tool")
        # Protobuf includes all prompt text, system instruction and declarations.
        # Count bytes plus framing for every message/part to bound text tokens.
        part_fields = {"text", "function_call", "function_response"} if self.allow_functions else {"text"}
        if self._dedicated_free:
            part_fields |= {"inline_data"}  # This key bills nothing, so an image needs no token bound.
        contents = [wire.system_instruction, *wire.contents]
        for content in contents:
            allowed_parts = part_fields | ({"thought", "thought_signature"}
                                          if self.allow_functions and content.role == "model" else set())
            if {field.name for field, _ in content.ListFields()} - {"role", "parts"}:
                _stop_free_team_gemini("gemini_wire_media_unmetered")
            if any({field.name for field, _ in part.ListFields()} - allowed_parts for part in content.parts):
                _stop_free_team_gemini("gemini_wire_media_unmetered")
        framing = 64 * (1 + len(contents) + sum(len(content.parts) for content in contents))
        bound = wire.ByteSize() + framing
        # countTokens covers contents/system instructions/local declarations,
        # but response schemas and generation config may not be counted.
        uncounted = framing + generation.ByteSize()
        return bound, uncounted

    def count_request(self, request: Any) -> Any | None:
        if self._dedicated_free:
            return None  # admit() validates the actual request once.
        bound, _ = self._check_request(request)
        if bound <= self.input_limit:
            return None
        with self._lock:
            if self._closed or datetime.now(timezone.utc) >= self._valid_until:
                _stop_free_team_gemini("gemini_wire_lease_expired")
            if self._requests >= self.request_limit:
                _stop_free_team_gemini("gemini_wire_request_limit")
        # Count only prompt-bearing fields. Generation-only extensions (notably
        # thinking settings) may be rejected by countTokens. Their full byte
        # cost remains in the uncounted allowance checked by admit().
        prompt = GenerateContentRequest(request)
        GenerateContentRequest.pb(prompt).ClearField("generation_config")
        return CountTokensRequest(model=self._model, generate_content_request=prompt)

    def admit(self, request: Any, timeout: float | None, *, provider_count: int | None = None) -> float:
        bound, uncounted = self._check_request(request)
        if type(provider_count) is int and provider_count > 0:
            bound = min(bound, provider_count + uncounted + max(256, (provider_count * 3 + 99) // 100))
        if not self._dedicated_free and bound > self.input_limit:
            _stop_free_team_gemini("gemini_wire_input_unbounded")
        if timeout is not None and (
            type(timeout) not in {float, int} or not math.isfinite(timeout) or timeout <= 0
        ):
            _stop_free_team_gemini("gemini_wire_timeout_invalid")
        with self._lock:
            remaining = (self._valid_until - datetime.now(timezone.utc)).total_seconds()
            if self._closed or remaining <= 0:
                _stop_free_team_gemini("gemini_wire_lease_expired")
            if self._requests >= self.request_limit:
                _stop_free_team_gemini("gemini_wire_request_limit")
            self._requests += 1
            return min(remaining, timeout) if timeout is not None else remaining
# edition:personal end free-team


# edition:personal begin free-team
class _GeminiFreeTeamTransport:
    """Pass only checked GenerateContent requests to Google's SDK transport."""

    def __init__(self, client: Any, guard: GeminiFreeTeamWireGuard, *, async_transport: bool = False) -> None:
        self._client = client
        self._guard = guard
        self._async_transport = async_transport

    def _count(self, request: Any, timeout: float | None):
        count_request = self._guard.count_request(request)
        counter = getattr(self._client, "count_tokens", None)
        if count_request is None or not callable(counter):
            return None
        return counter(count_request, timeout=min(timeout or 15, 15), retry=None)

    def _send(self, method: str, request: Any, timeout: float | None):
        if self._async_transport:
            return self._send_async(method, request, timeout)
        try:
            counted = self._count(request, timeout)
        except Exception:
            counted = None
        deadline = self._guard.admit(request, timeout, provider_count=getattr(counted, "total_tokens", None))
        return getattr(self._client, method)(request, timeout=deadline, retry=None)

    async def _send_async(self, method: str, request: Any, timeout: float | None):
        try:
            counted = self._count(request, timeout)
            if inspect.isawaitable(counted):
                counted = await asyncio.wait_for(counted, timeout=min(timeout or 15, 15))
        except Exception:
            counted = None
        deadline = self._guard.admit(request, timeout, provider_count=getattr(counted, "total_tokens", None))
        return await getattr(self._client, method)(request, timeout=deadline, retry=None)

    def generate_content(self, request: Any, *, timeout: float | None = None, retry: Any = None):
        return self._send("generate_content", request, timeout)

    def stream_generate_content(self, request: Any, *, timeout: float | None = None, retry: Any = None):
        return self._send("stream_generate_content", request, timeout)

    def count_tokens(self, *args: Any, **kwargs: Any):
        return self._client.count_tokens(*args, **kwargs)
# edition:personal end free-team


def _gemini_hit_output_limit(candidate: Any) -> bool:
    """True when the provider stopped this candidate at ``max_output_tokens``."""
    reason = getattr(candidate, "finish_reason", None)
    name = getattr(reason, "name", None)
    if isinstance(name, str):
        return name == "MAX_TOKENS"
    if isinstance(reason, str):
        return reason.rsplit(".", 1)[-1] == "MAX_TOKENS"
    # google.generativeai FinishReason.MAX_TOKENS == 2
    return isinstance(reason, int) and not isinstance(reason, bool) and reason == 2


def _require_complete_gemini_plain(response: Any, *, request_type: str) -> None:
    """Do not promote an explicitly truncated Gemini answer to an artifact."""
    candidates = getattr(response, "candidates", None) or []
    if candidates and _gemini_hit_output_limit(candidates[0]):
        raise _gemini_incomplete(response, request_type=request_type, reason="max_output_tokens")



def _gemini_response_diagnostic(response: Any) -> dict[str, Any]:
    """Only provider enums, part types and numeric usage; never prompt/response bodies."""
    import re

    def enum(value: Any) -> str | int | None:
        name = getattr(value, "name", value)
        if isinstance(name, str) and re.fullmatch(r"[A-Z][A-Z_0-9]{0,63}", name):
            return name
        return int(name) if isinstance(name, int) and not isinstance(name, bool) else None

    candidates = getattr(response, "candidates", None) or []
    candidate = candidates[0] if candidates else None
    feedback = getattr(response, "prompt_feedback", None)
    parts = getattr(getattr(candidate, "content", None), "parts", None) or []
    names = []
    for part in parts:
        name = getattr(getattr(part, "function_call", None), "name", None)
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9.:-]{0,63}", name):
            names.append(name)
    usage = getattr(response, "usage_metadata", None)
    return {
        "candidate_count": len(candidates),
        "finish_reason": enum(getattr(candidate, "finish_reason", None)),
        "block_reason": enum(getattr(feedback, "block_reason", None)),
        "part_count": len(parts),
        "text_part_count": sum(bool(getattr(p, "text", "")) for p in parts),
        "function_call_names": names[:32],
        "usage": {key: value for key in (
            "prompt_token_count", "candidates_token_count", "thoughts_token_count",
            "cached_content_token_count", "total_token_count",
        ) if type(value := getattr(usage, key, None)) is int and value >= 0},
    }


def _gemini_incomplete(response: Any, *, request_type: str, reason: str):
    from .generation_error import ModelOutputIncompleteError

    error = ModelOutputIncompleteError(
        reason, transport="gemini.generate_content", request_type=request_type
    )
    error.gemini_diagnostic = _gemini_response_diagnostic(response)
    return error


def _gemini_plain_response_text(response: Any, *, request_type: str) -> str:
    from .generation_error import ModelOutputIncompleteError, require_complete_model_output

    try:
        text = str(getattr(response, "text", "") or "")
    except ValueError:
        # A provider can return a function part even in a text-only request.
        # Do not execute that unsolicited function, or treat it as a permanent
        # application error. Preserve the diagnostic for route fallback.
        candidates = getattr(response, "candidates", None) or []
        content = getattr(candidates[0], "content", None) if candidates else None
        parts = getattr(content, "parts", None) or []
        if parts and not any(getattr(getattr(p, "function_call", None), "name", None) for p in parts):
            raise
        raise _gemini_incomplete(response, request_type=request_type, reason=(
            "unexpected_tool_call" if parts else "empty_output"
        )) from None
    try:
        return require_complete_model_output(
            response, text, transport="gemini.generate_content", request_type=request_type
        )
    except ModelOutputIncompleteError as exc:
        exc.gemini_diagnostic = _gemini_response_diagnostic(response)
        raise


def _gemini_plain_run_budget(client: Any):
    """Job Attempts have their own budget and guarded provider reservations."""
    from ..services.turn_context import get_turn_context

    turn = get_turn_context()
    if getattr(turn, "job_id", None) and getattr(turn, "attempt_id", None):
        return None
    return get_agent_run_budget(client, config=getattr(client, "config", None))


def _gemini_part_is_thought(part: Any) -> bool:
    """thought フラグ付き part かどうかを SDK 差異に耐える形で判定する。

    ``include_thoughts`` 非対応の SDK では ``thought`` 属性自体が無いため、
    その場合は常に False を返し従来動作のままとする。
    """
    try:
        return bool(getattr(part, "thought", False))
    except Exception:
        return False


def _plain_json_value(value: Any, *, path: str = "arguments") -> Any:
    """Convert Gemini proto containers into ordinary JSON values.

    ``google.generativeai`` exposes function-call arguments through
    ``MapComposite``/``RepeatedComposite`` rather than builtin ``dict``/``list``
    instances.  Those values must never be allowed to cross the tool boundary
    (or leak into durable JSON) as provider objects.  Unknown provider values
    fail closed instead of being stringified into executable arguments.
    """

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): _plain_json_value(item, path=f"{path}.{key}")
            for key, item in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        return [
            _plain_json_value(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, (set, frozenset)):
        return [
            _plain_json_value(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]

    # Some SDK releases expose nested messages with a ``to_dict`` helper but
    # do not register them as Mapping.  Re-enter the strict conversion after
    # obtaining that plain representation.
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            converted = to_dict()
        except Exception as exc:  # pragma: no cover - provider-specific
            raise ValueError(f"unsupported Gemini value at {path}") from exc
        if converted is value:
            raise ValueError(f"unsupported Gemini value at {path}")
        return _plain_json_value(converted, path=path)

    raise ValueError(
        f"unsupported Gemini provider value at {path}: {type(value).__name__}"
    )


def _plain_json_object(value: Any, *, path: str = "arguments") -> dict[str, Any]:
    converted = _plain_json_value(value, path=path)
    if not isinstance(converted, dict):
        raise ValueError(f"Gemini {path} must be an object")
    return converted


class _GeminiAgenticReviewDeadline(Exception):
    """Internal sentinel separating optional review timeout from continuation."""


def _declaration_names(tools: Any) -> tuple[str, ...]:
    names: list[str] = []
    for tool in list(tools or []):
        for declaration in list(getattr(tool, "function_declarations", []) or []):
            names.append(str(getattr(declaration, "name", "")))
    return tuple(names)


def _fingerprint_declaration_value(value: Any) -> Any:
    """Normalize Gemini SDK values for schema-sensitive model reuse checks."""
    if isinstance(value, dict):
        return tuple(
            (str(key), _fingerprint_declaration_value(item))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(_fingerprint_declaration_value(item) for item in value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return _fingerprint_declaration_value(to_dict())
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        try:
            return _fingerprint_declaration_value(vars(value))
        except Exception:
            pass
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _declaration_fingerprints(tools: Any) -> tuple[Any, ...]:
    fingerprints: list[Any] = []
    for tool in list(tools or []):
        for declaration in list(getattr(tool, "function_declarations", []) or []):
            fingerprints.append(
                (
                    str(getattr(declaration, "name", "")),
                    str(getattr(declaration, "description", "")),
                    _fingerprint_declaration_value(
                        getattr(declaration, "parameters", None)
                    ),
                )
            )
    return tuple(fingerprints)


def _gemini_tool_schema_payloads(tools: Any) -> list[dict[str, Any]]:
    """Project Gemini declarations into deterministic cache-key schemas."""

    payloads: list[dict[str, Any]] = []
    for tool in list(tools or []):
        for declaration in list(getattr(tool, "function_declarations", []) or []):
            payloads.append(
                {
                    "function": {
                        "name": str(getattr(declaration, "name", "")),
                        "description": str(
                            getattr(declaration, "description", "")
                        ),
                        "parameters": _fingerprint_declaration_value(
                            getattr(declaration, "parameters", None)
                        ),
                    }
                }
            )
    return payloads


def _same_function_declarations(left: Any, right: Any) -> bool:
    """宣言の中身が同じなら既定モデルを再利用してよいと判断する。"""
    if left is right:
        return True
    return _declaration_fingerprints(left) == _declaration_fingerprints(right)


def _gemini_generation_config(
    config_kwargs: Dict[str, Any],
) -> tuple[Any, bool]:
    """GenerationConfig を組み立てる。include_thoughts 非対応なら段階的に外す。

    Returns:
        (generation_config, include_thoughts が有効か)
    """
    thinking_config = config_kwargs.get("thinking_config")
    includes_thoughts = bool(
        isinstance(thinking_config, dict) and thinking_config.get("include_thoughts")
    )
    try:
        return genai.types.GenerationConfig(**config_kwargs), includes_thoughts
    except Exception as exc:
        if not includes_thoughts:
            raise
        logger.info(
            "Gemini include_thoughts is unsupported; omitting it (%s)",
            safe_startup_reason(exc),
            extra=FILE_ONLY_LOG_EXTRA,
        )
        return _gemini_generation_config_without_thoughts(config_kwargs), False


def _gemini_generation_config_without_thoughts(config_kwargs: Dict[str, Any]) -> Any:
    """include_thoughts を外した GenerationConfig を返す（駄目なら thinking_config ごと外す）。"""
    fallback_kwargs = dict(config_kwargs)
    thinking_config = fallback_kwargs.get("thinking_config")
    if isinstance(thinking_config, dict):
        reduced = {
            key: value
            for key, value in thinking_config.items()
            if key != "include_thoughts"
        }
        if reduced:
            fallback_kwargs["thinking_config"] = reduced
        else:
            fallback_kwargs.pop("thinking_config", None)
    try:
        return genai.types.GenerationConfig(**fallback_kwargs)
    except Exception as exc:
        logger.info(
            "Gemini thinking_config was disabled after configuration fallback (%s)",
            safe_startup_reason(exc),
            extra=FILE_ONLY_LOG_EXTRA,
        )
        fallback_kwargs.pop("thinking_config", None)
        return genai.types.GenerationConfig(**fallback_kwargs)


class _GeminiAsyncClientByLoop:
    """Create SDK async transports on the event loop that will use them."""

    def __init__(self, clients):
        self._clients = clients
        self._by_loop = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()

    def _client(self):
        loop = asyncio.get_running_loop()
        with self._lock:
            client = self._by_loop.get(loop)
            if client is None:
                client = self._clients.make_client("generative_async")
                self._by_loop[loop] = client
            return client

    async def generate_content(self, *args, **kwargs):
        return await self._client().generate_content(*args, **kwargs)

    async def stream_generate_content(self, *args, **kwargs):
        return await self._client().stream_generate_content(*args, **kwargs)

    async def count_tokens(self, *args, **kwargs):
        return await self._client().count_tokens(*args, **kwargs)


class GeminiLLMClient:
    """Gemini LLM client for character-based responses"""

    # ``generate_response`` loads the durable ConversationSession when the
    # requested current_session_id changes, so ingress must not prefill a
    # second user-scoped history copy before the provider request.
    manages_conversation_session_history = True

    DEFAULT_REQUEST_TIMEOUT_SECONDS = 60
    MIN_REQUEST_TIMEOUT_SECONDS = 1
    MAX_REQUEST_TIMEOUT_SECONDS = 300

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3-flash-preview",
        config: Optional[Config] = None,
    ):
        """Initialize Gemini LLM client with Function Calling support

        Args:
            api_key: Google AI API key
            model: Gemini model to use
            config: Application configuration
        """
        from ..memory.history import HistoryManager

        self.config = config
        # edition:personal begin free-team
        self._wire_guard = config.get(GEMINI_FREE_TEAM_WIRE_CONFIG) if config else None
        if not isinstance(self._wire_guard, GeminiFreeTeamWireGuard):
            _stop_free_team_gemini("gemini_wire_lease_unverified")
        # edition:personal end free-team
        self._lightweight_ephemeral_client = bool(
            config
            and config.get(
                "runtime.lightweight_ephemeral_client",
                False,
            )
        )
        target_tools = (
            config.get("runtime.target_enable_tools", None)
            if config
            else None
        )
        self._target_tools_enabled = target_tools is not False
        if self._lightweight_ephemeral_client:
            self._target_tools_enabled = False
        self._privacy_gateway = OutboundPrivacyGateway(config)
        self.character_name = (
            "Assistant"
            if self._lightweight_ephemeral_client
            else config.default_character if config else "Assistant"
        )
        self.conversation_history = []
        self.history_manager = HistoryManager()
        self.model_name = model
        self.session_user_id = "default_user"
        self.session_metadata: Dict[str, Any] = {}
        self._last_usage_metrics: Dict[str, Any] = {}
        self._privacy_session_context: Dict[str, Any] = {}
        self._privacy_project_metadata: Dict[str, Any] = {}
        self.current_session_id: Optional[str] = (
            None  # For session-specific message storage and history loading
        )
        self.current_assistant_message_id: Optional[str] = None
        self.current_project_id: Optional[str] = (
            None  # For project-specific session creation
        )
        self.generation_policy = DEFAULT_GENERATION_POLICY
        self.current_edit_message_id: Optional[str] = None
        self._current_context_bundle: Optional[ContextBundle] = None
        self._current_prompt_stable_context: list[tuple[str, str]] = []
        self._current_prompt_dynamic_context: list[tuple[str, str]] = []
        self._current_project_cache_revision: str = ""
        self._current_effective_system_prompt: str = ""
        self._cache_key: Optional[str] = None
        self._last_context_snapshots: List[Dict[str, Any]] = []
        self._context_request_index = 0
        self._loaded_session_id: Optional[str] = (
            None  # Track which session's history is already loaded
        )
        self._history_lock = (
            threading.Lock()
        )  # Protect conversation_history from concurrent access

        # Initialize memory manager
        self.memory_manager = None
        self._memory_enabled = (
            config.get("memory", {}).get("enabled", True) if config else True
        )
        if config and (
            bool(config.get("runtime.ephemeral_session_client", False))
            or config.get("memory.enabled") is False
        ):
            self._memory_enabled = False
        self._cleanup_done = False
        self._memory_loop: Optional[asyncio.AbstractEventLoop] = None
        self._memory_thread: Optional[threading.Thread] = None
        if self._memory_enabled:
            memory_config = MemoryConfig()
            if config:
                memory_settings = config.get("memory", {})
                memory_config.llm_provider = config.get(
                    "llm_provider", memory_config.llm_provider
                )
                memory_config.llm_model = config.get(
                    "llm_model", memory_config.llm_model
                )
                memory_config.enable_search = memory_settings.get("enable_search", True)
            self.memory_manager = ConversationMemoryManager(memory_config)

            # Start persistent memory event loop thread
            self._memory_loop = asyncio.new_event_loop()
            self._memory_thread = threading.Thread(
                target=self._run_memory_loop, daemon=True, name="gemini-memory-loop"
            )
            self._memory_thread.start()


        # SDK 0.8.x models otherwise lazily use a process-global client.
        self._gemini_sdk_clients = self._new_gemini_client_manager(api_key)
        self._gemini_async_client = _GeminiAsyncClientByLoop(self._gemini_sdk_clients)

        # Initialize system prompt based on character
        if self._lightweight_ephemeral_client:
            self.system_prompt = (
                "Follow the supplied instruction exactly and return only "
                "the requested content. Do not use tools or character context."
            )
        else:
            self.system_prompt = self._build_system_prompt()

        if self._lightweight_ephemeral_client or not self._target_tools_enabled:
            self._tool_registry = ToolRegistry()
        elif config:
            self._tool_registry = build_runtime_tool_registry_for_client(
                build_runtime_tool_registry,
                config,
                client=self,
            )
            # `load_tool_pack` はクライアント固有の ToolPackSession を閉じ込めるため、
            # このクライアント専用レジストリにだけ登録する。
            ensure_load_tool_pack_tool(self._tool_registry, self)
        else:
            # config なし経路はプロセス共有レジストリを使うので、セッション状態を
            # 持つメタツールを混ぜて他クライアントと混線させない。
            self._tool_registry = get_registry()

        # Initialize available tools from unified registry
        self.tools = (
            self._setup_tools()
            if self._target_tools_enabled
            and not self._lightweight_ephemeral_client
            else []
        )

        # Initialize model with safety settings and tools
        # 会社版は安全設定を指定せず、提供元の既定に任せる。
        self._safety_settings = {}
        # edition:personal begin personal
        from ..features import Features

        if not Features.is_enterprise():
            self._safety_settings = {
                HarmCategory.HARM_CATEGORY_HATE_SPEECH: HarmBlockThreshold.BLOCK_NONE,
                HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT: HarmBlockThreshold.BLOCK_NONE,
                HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT: HarmBlockThreshold.BLOCK_NONE,
                HarmCategory.HARM_CATEGORY_HARASSMENT: HarmBlockThreshold.BLOCK_NONE,
            }
        # edition:personal end personal

        self.model = self._new_gemini_model(
            model_name=model, safety_settings=self._safety_settings, tools=self.tools
        )

        logger.info(
            "Gemini model initialized: %s",
            model,
        )

        # edition:personal begin media
        # Initialize Spotify
        if self.config and not self._lightweight_ephemeral_client:
            from ..tools import init_spotify_manager

            spotify_success = init_spotify_manager()
            if spotify_success:
                logger.info(
                    "Spotify integration initialized for Gemini",
                )
            else:
                logger.info(
                    "Spotify integration skipped for Gemini (configuration incomplete)",
                )
        # edition:personal end media

        logger.info(
            "Gemini client initialized: character=%s model=%s tools=%s",
            self.character_name,
            model,
            len(self._tool_registry),
        )

    def _new_gemini_client_manager(self, api_key: str):
        clients = genai_client._ClientManager()
        if getattr(self, "_wire_guard", None) is not None:
            clients.configure(api_key=api_key, client_options=ClientOptions(api_endpoint=_GEMINI_API_HOST))
        else:
            clients.configure(api_key=api_key)
        return clients

    def _gemini_clients(self):
        clients = getattr(self, "_gemini_sdk_clients", None)
        if clients is None:
            config = getattr(self, "config", None)
            api_key = config.get("gemini_api_key") if config is not None else None
            if not api_key:
                raise RuntimeError("Gemini client has no instance credential")
            clients = self._new_gemini_client_manager(api_key)
            self._gemini_async_client = _GeminiAsyncClientByLoop(clients)
            self._gemini_sdk_clients = clients
        elif getattr(self, "_gemini_async_client", None) is None:
            self._gemini_async_client = _GeminiAsyncClientByLoop(clients)
        return clients

    def _new_gemini_model(self, *args: Any, **kwargs: Any):
        clients = self._gemini_clients()
        model = genai.GenerativeModel(*args, **kwargs)
        # google-generativeai 0.8.6 has no public model client injection API.
        # Both hooks must be set before the SDK's lazy global lookup occurs.
        sync_client = clients.get_default_client("generative")
        async_client = self._gemini_async_client
        model._client = sync_client
        model._async_client = async_client
        # edition:personal begin free-team
        guard = getattr(self, "_wire_guard", None)
        if guard:
            model._client = _GeminiFreeTeamTransport(sync_client, guard)
            model._async_client = _GeminiFreeTeamTransport(async_client, guard, async_transport=True)
        # edition:personal end free-team
        return model

    def _gemini_request_timeout_seconds(self) -> int:
        configured = (
            self.config.get("gemini.request_timeout_seconds")
            if getattr(self, "config", None)
            else None
        )
        try:
            value = int(configured)
        except (TypeError, ValueError):
            value = self.DEFAULT_REQUEST_TIMEOUT_SECONDS
        if value < self.MIN_REQUEST_TIMEOUT_SECONDS:
            return self.DEFAULT_REQUEST_TIMEOUT_SECONDS
        return min(value, self.MAX_REQUEST_TIMEOUT_SECONDS)

    def _send_message_with_deadline(
        self,
        chat: Any,
        message: Any,
        *,
        generation_config: Any,
        tools: Any = None,
        tool_config: Any = None,
        privacy_payload: Any = None,
    ) -> Any:
        """Send one Gemini chat turn with the configured transport deadline."""

        kwargs: dict[str, Any] = {
            "generation_config": generation_config,
            "request_options": {"timeout": self._gemini_request_timeout_seconds()},
        }
        # The deprecated SDK accepts ``tools``/``tool_config`` on
        # ChatSession.send_message.  Lightweight compatibility fakes in older
        # callers may expose only the historical three parameters, so inspect
        # an explicit signature and omit these optional keywords for them.
        try:
            parameters = inspect.signature(chat.send_message).parameters
            accepts_var_kwargs = any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
        except (TypeError, ValueError):
            parameters = {}
            accepts_var_kwargs = True
        if tools is not None and (
            accepts_var_kwargs or "tools" in parameters
        ):
            kwargs["tools"] = tools
        if tool_config is not None and (
            accepts_var_kwargs or "tool_config" in parameters
        ):
            kwargs["tool_config"] = tool_config
        # Keep the provider call inside the privacy transaction.  The
        # historical implementation protected the prompt in a separate step
        # and then sent it later, which left a TOCTOU gap for review/approval
        # and allowed a caller to accidentally send the pre-redaction value.
        gateway = getattr(self, "_privacy_gateway", None)
        if not isinstance(gateway, OutboundPrivacyGateway):
            gateway = OutboundPrivacyGateway(getattr(self, "config", None))
            self._privacy_gateway = gateway

        request_payload: dict[str, Any] = {
            "message": message,
            # ``ChatSession.send_message`` implicitly resends its history.
            # Include that provider-managed state in the same transaction so
            # a review/redaction decision covers the complete wire payload,
            # not only the latest user part.
            "history": list(getattr(chat, "history", None) or []),
            **kwargs,
        }
        if privacy_payload is not None:
            request_payload["privacy_payload"] = privacy_payload
        base_url = str(
            getattr(getattr(self, "config", None), "get", lambda *_: "")(
                "gemini.base_url", ""
            )
            or "https://generativelanguage.googleapis.com"
        )
        descriptor = EgressDescriptor(
            action="model.generate",
            transport="gemini.chat.send_message",
            destination=base_url,
            provider="gemini",
            model=str(getattr(self, "model_name", "") or ""),
        )
        run_budget = get_agent_run_budget(self, config=getattr(self, "config", None))
        request_started = False

        def send_message(outbound: dict[str, Any]) -> Any:
            nonlocal request_started
            if not isinstance(outbound, dict) or "message" not in outbound:
                raise PrivacyError("Gemini outbound message is missing")
            outbound_kwargs = dict(outbound)
            outbound_message = outbound_kwargs.pop("message")
            if outbound_message is None:
                raise PrivacyError("Gemini outbound message is empty")
            outbound_history = outbound_kwargs.pop("history", None)
            if outbound_history is None:
                raise PrivacyError("Gemini outbound history is missing")
            # ``privacy_payload`` is a gateway-only evidence field (for
            # example raw attachment bytes).  It must never be forwarded to
            # the provider SDK; the actual media remains in ``message``.
            outbound_kwargs.pop("privacy_payload", None)
            if outbound_history is not None:
                try:
                    chat.history = outbound_history
                except Exception:
                    # Some SDK chat fakes expose read-only history.  The
                    # latest message is still passed through the gateway;
                    # retaining the existing state is the safest fallback.
                    pass
            if run_budget is not None and not run_budget.begin_provider_request():
                failure = run_budget.failure
                if failure is not None:
                    raise AgentRunBudgetStop(failure)
            request_started = True
            return chat.send_message(outbound_message, **outbound_kwargs)

        try:
            response = gateway.execute_sync(
                request_payload,
                provider="gemini",
                descriptor=descriptor,
                sender=send_message,
                base_url=base_url,
                source_kind="model_request",
                model=str(getattr(self, "model_name", "") or ""),
            )
        except AgentRunBudgetStop:
            raise
        except Exception as error:
            if request_started:
                # Terminal records keep only the error class (e.g.
                # InvalidArgument); the provider message naming the rejected
                # field is otherwise lost. File log only, bounded.
                logger.warning(
                    "Gemini plain-text request failed model=%s error=%s",
                    self.model_name, str(error)[:500], extra=FILE_ONLY_LOG_EXTRA,
                )
            if request_started and run_budget is not None:
                if is_http_429_error(error):
                    run_budget.record_provider_response({"total_tokens": 0})
                else:
                    run_budget.mark_token_usage_unavailable()
            raise
        if request_started and run_budget is not None:
            run_budget.record_provider_response(self._gemini_usage_payload(response))
        return response

    def set_tool_registry(self, registry: ToolRegistry) -> None:
        """専門委譲用に許可済みtoolだけでGemini宣言を再構築する。"""

        self._tool_registry = registry
        self.tools = self._setup_tools()
        self.model = self._new_gemini_model(
            model_name=self.model_name,
            safety_settings=self._safety_settings,
            tools=self.tools,
        )

    def _setup_tools(self) -> List[Tool]:
        """Setup Function Calling tools for Gemini using the unified registry"""
        try:
            registry = self._tool_registry
            all_tools = registry.get_all()
            if not all_tools:
                return []

            # GeminiAdapter で ToolDefinition → FunctionDeclaration に変換
            declarations = GeminiAdapter.convert_all(all_tools)
            function_declarations = [
                FunctionDeclaration(
                    name=d["name"],
                    description=d["description"],
                    parameters=d["parameters"],
                )
                for d in declarations
            ]

            return [Tool(function_declarations=function_declarations)]

        except Exception as e:
            logger.warning(
                "Gemini tool initialization was skipped: %s",
                safe_startup_reason(e),
            )
            return []

    def _get_current_scene_state(self) -> Optional[dict]:
        """現在のセッションのシーン状態（衣装・状態タグ等）を取得する。"""
        session_id = getattr(self, "current_session_id", None)
        if not session_id:
            return None
        try:
            safe_op = getattr(self, "_safe_memory_operation", None)
            if callable(safe_op):
                return safe_op(persona().load_scene_state, session_id, timeout=5)
        except Exception as e:
            logger.debug(f"シーン状態の取得をスキップ: {e}")
        return None

    def _build_system_prompt(self) -> str:
        """Build system prompt based on character configuration"""
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            return AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        return build_unified_instructions(
            character_name=self.character_name,
            config=self.config,
            scene_state=self._get_current_scene_state(),
            custom_instructions=(
                None
                if suppress_automatic_context
                else get_user_custom_instructions_sync(self._get_session_user_id())
            ),
            include_static_tool_reference=False,
            # Gemini receives function declarations via the API.  Keep the
            # legacy textual tool-call syntax out of its system prompt.
            tool_protocol="native",
            available_tool_names=(
                [item.name for item in filtered_registry_for_client(self, self._tool_registry).get_all()]
                if getattr(self, "_tool_registry", None) is not None else None
            ),
        )

    def _build_effective_system_prompt(self) -> str:
        turn = get_turn_context()
        suppress_automatic_context = bool(
            getattr(turn, "suppress_automatic_context", False)
        )
        # ``suppress_automatic_context`` is shared by Help and trusted
        # background controllers.  Help has no strict scope and must keep its
        # fixed, tool-free prompt; a Project Steward/agent-check turn carries a
        # server-issued strict scope and must retain its isolated prompt.
        strict_background_scope = bool(
            getattr(turn, "strict_project_scope", False)
        ) or get_strict_tool_allowlist() is not None
        command_capabilities = {
            str(value).strip().casefold()
            for value in (
                getattr(self, "current_command_capabilities", ()) or ()
            )
            if str(value).strip()
        }
        is_help_turn = "aoitalk_help" in command_capabilities
        if suppress_automatic_context and (
            is_help_turn or not strict_background_scope
        ):
            return AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        override = str(
            getattr(self, "_isolated_system_prompt_override", "") or ""
        ).strip()
        if override:
            return override
        # Keep compatibility with lightweight clients that still expose the
        # legacy private override attribute.
        override = str(getattr(self, "_system_prompt_override", "") or "").strip()
        if override:
            return override
        return self._build_system_prompt()

    def get_generation_metadata(self) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {}
        usage_metrics = dict(getattr(self, "_last_usage_metrics", None) or {})
        if usage_metrics:
            metadata["cache_usage"] = usage_metrics
        context_snapshots = list(getattr(self, "_last_context_snapshots", None) or [])
        if context_snapshots:
            bounded_snapshot = sanitized_snapshot_series(context_snapshots)
            if bounded_snapshot:
                metadata["context_snapshot"] = bounded_snapshot
        manifest = context_manifest_metadata(
            self,
            allow_snapshot_only=True,
        )
        if manifest is not None:
            metadata["context_manifest"] = manifest
        return metadata

    @staticmethod
    def _snapshot_part_text(part: Any) -> str:
        if isinstance(part, str):
            return part
        text = getattr(part, "text", None)
        if text:
            return str(text)
        function_response = getattr(part, "function_response", None)
        if function_response:
            return str(function_response)
        function_call = getattr(part, "function_call", None)
        if function_call:
            return str(function_call)
        return ""

    @classmethod
    def _snapshot_message_content(cls, parts: Any) -> Any:
        if isinstance(parts, (str, bytes)) or not hasattr(parts, "__iter__"):
            parts = [parts]
        else:
            parts = list(parts)
        text_parts = [text for part in parts if (text := cls._snapshot_part_text(part))]
        return "\n".join(text_parts)

    @staticmethod
    def _snapshot_has_part_field(parts: Any, field: str) -> bool:
        if isinstance(parts, (str, bytes)) or not hasattr(parts, "__iter__"):
            parts = [parts]
        for part in parts:
            if not isinstance(part, str) and getattr(part, field, None):
                return True
        return False

    def _capture_context_request(
        self,
        *,
        history: List[Any],
        latest_message: Any,
        tools: List[Tool],
        response_tokens: Optional[int],
        request_kind: str,
        model_name: Optional[str] = None,
    ) -> None:
        """Record the exact prompt layers used for one Gemini request."""
        try:
            # Keep ContextManifest traces subject to the same immutable
            # Project Context OFF boundary as the model prompt.
            stable_bundle, dynamic_bundle, bundle_parts = (
                context_bundle_partition_components(
                    self._context_bundle_for_turn(
                        project_context_enabled_for_client(self)
                    )
                )
            )
            normalized_messages: List[Dict[str, Any]] = []
            for index, item in enumerate(history):
                if isinstance(item, dict):
                    role = str(item.get("role") or "unknown")
                    item_parts = item.get("parts", [])
                else:
                    role = str(getattr(item, "role", None) or "unknown")
                    item_parts = getattr(item, "parts", [])
                if self._snapshot_has_part_field(item_parts, "function_response"):
                    role = "tool"
                normalized_messages.append(
                    {
                        "role": "system" if index == 0 else role,
                        "content": self._snapshot_message_content(item_parts),
                    }
                )
            normalized_messages.append(
                {
                    "role": (
                        "tool"
                        if self._snapshot_has_part_field(
                            latest_message, "function_response"
                        )
                        else "user"
                    ),
                    "content": self._snapshot_message_content(latest_message),
                }
            )

            structural_messages = list(normalized_messages)
            for label, value in (
                ("Stable Project Context", stable_bundle),
                ("Current ContextBundle", dynamic_bundle),
            ):
                if value:
                    structural_messages = without_text(
                        structural_messages, f"[{label}]\n{value.strip()}"
                    )
            parts = [
                *message_components(structural_messages),
                *bundle_parts,
            ]
            if self._snapshot_has_part_field(latest_message, "inline_data"):
                parts.append(
                    component(
                        "attachments",
                        "添付ファイル・画像由来の入力",
                        source="Gemini send_message inline_data",
                        measurement="unavailable",
                        preview="画像入力（バイナリは保存しません）",
                    )
                )

            for tool in tools:
                for declaration in list(
                    getattr(tool, "function_declarations", []) or []
                ):
                    parts.append(
                        component(
                            "native_tool_schemas",
                            "Native tool schemas",
                            str(declaration),
                            source="Gemini GenerativeModel tools",
                            preview=str(
                                getattr(declaration, "name", "") or "tool schema"
                            ),
                        )
                    )

            context_snapshots = list(
                getattr(self, "_last_context_snapshots", None) or []
            )
            request_index = int(getattr(self, "_context_request_index", 0))
            self._context_request_index = request_index + 1
            context_snapshots.append(
                snapshot(
                    provider="gemini",
                    model=model_name or self.model_name,
                    components=parts,
                    response_tokens=response_tokens,
                    request_index=request_index,
                    request_kind=request_kind,
                )
            )
            self._last_context_snapshots = context_snapshots
        except Exception as exc:
            print(
                "[GeminiLLMClient] Context snapshot failed; "
                f"continuing without observation: {exc}"
            )

    @staticmethod
    def _gemini_usage_payload(response: Any) -> Optional[Dict[str, Any]]:
        """Gemini の usage_metadata を record_usage が扱える形に変換する。"""
        usage = getattr(response, "usage_metadata", None)
        if usage is None and isinstance(response, dict):
            usage = response.get("usage_metadata")
        if usage is None:
            return None

        def _count(name: str) -> Optional[int]:
            value = getattr(usage, name, None)
            if value is None and isinstance(usage, dict):
                value = usage.get(name)
            if value is None:
                return None
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                return None

        input_tokens = _count("prompt_token_count")
        output_tokens = _count("candidates_token_count")
        total_tokens = _count("total_token_count")
        if input_tokens is None and output_tokens is None and total_tokens is None:
            return None
        cached_tokens = _count("cached_content_token_count") or 0
        reasoning_tokens = _count("thoughts_token_count") or 0
        payload: Dict[str, Any] = {
            "cached_tokens": cached_tokens,
            "cache_read_tokens": cached_tokens,
            "reasoning_tokens": reasoning_tokens,
            "cache_provider": "gemini",
            "metrics_source": "gemini.usage_metadata",
        }
        if input_tokens is not None:
            payload["input_tokens"] = input_tokens
        if output_tokens is not None:
            payload["output_tokens"] = output_tokens
        if total_tokens is not None:
            payload["total_tokens"] = total_tokens
        resolved_model = getattr(response, "model_version", None)
        if resolved_model is None and isinstance(response, dict):
            resolved_model = response.get("model_version")
        if resolved_model:
            payload["resolved_model"] = str(resolved_model)
        return payload

    def _mark_usage_recorded(self, response: Any) -> bool:
        """同一レスポンスの二重記録を防ぐ。既に記録済みなら True を返す。"""
        try:
            if getattr(response, "_aoitalk_usage_recorded", False):
                return True
            object.__setattr__(response, "_aoitalk_usage_recorded", True)
            return False
        except Exception:  # noqa: BLE001
            # __slots__ 等で属性を持てないレスポンスは、直近のオブジェクトを
            # 強参照で保持して同一性で判定する（id の再利用を避けるため）。
            pass
        recorded = getattr(self, "_recorded_usage_responses", None)
        if recorded is None:
            recorded = []
            self._recorded_usage_responses = recorded
        if any(item is response for item in recorded):
            return True
        recorded.append(response)
        del recorded[:-8]
        return False

    def _accumulate_gemini_usage(self, payload: Mapping[str, Any]) -> None:
        """Keep all provider rounds from the current target invocation for Free Team settlement."""
        metrics = dict(getattr(self, "_last_usage_metrics", None) or {})
        for key in (
            "input_tokens",
            "output_tokens",
            "reasoning_tokens",
            "total_tokens",
            "cached_tokens",
            "cache_read_tokens",
        ):
            value = payload.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                metrics[key] = int(metrics.get(key, 0) or 0) + max(0, value)
        metrics["requests"] = int(metrics.get("requests", 0) or 0) + 1
        # Gemini reports thoughts separately from candidate output tokens.
        metrics["output_includes_reasoning"] = False
        for key in ("cache_provider", "metrics_source"):
            value = payload.get(key)
            if value is not None:
                metrics[key] = value
        self._last_usage_metrics = metrics

    def _record_gemini_usage(
        self,
        response: Any,
        *,
        model_name: Optional[str] = None,
        request_type: str = "chat",
        is_streaming: bool = False,
        latency_ms: int = 0,
    ) -> None:
        """Gemini レスポンスの usage を永続化する（失敗しても本処理は落とさない）。"""
        try:
            payload = self._gemini_usage_payload(response)
            if not payload:
                return
            if self._mark_usage_recorded(response):
                return
            from .call_observation import observe_terminal, response_model_sink

            if response_model_sink.get() is not None:
                raw_usage = response.get("usage_metadata") if isinstance(response, dict) else getattr(response, "usage_metadata", None)
                if not isinstance(raw_usage, dict):
                    proto = getattr(raw_usage, "_pb", None)
                    raw_usage = {field.name: value for field, value in proto.ListFields()} if proto is not None else {}
                metrics = {
                    key: payload[key] for key, source in (
                        ("input_tokens", "prompt_token_count"), ("output_tokens", "candidates_token_count"),
                        ("total_tokens", "total_token_count"),
                        ("reasoning_tokens", "thoughts_token_count"), ("cache_read_tokens", "cached_content_token_count"),
                    ) if source in raw_usage and key in payload
                }
                metrics["output_includes_reasoning"] = False
                observe_terminal(finish_reason=None, usage=metrics, model=payload.get("resolved_model"))
            self._accumulate_gemini_usage(payload)
            if usage_ledger_suppressed():
                # Help must not create ordinary TokenUsage rows, but Free Team
                # still needs measured provider usage to settle count meters.
                # Job turns also suppress automatic context and are recorded.
                return
            config = getattr(self, "config", None)
            scope = config.get("gemini.billing_scope_id") if config else None
            cleaned_scope = scope.strip() if isinstance(scope, str) else ""
            if (
                not getattr(get_turn_context(), "billing_scope_id", None)
                and cleaned_scope
                and len(cleaned_scope) <= 100
                and cleaned_scope.casefold() not in {"default", "unknown", "none"}
            ):
                # Local ledger attribution only; this does not verify Google credit.
                # Invalid forms stay unattributed instead of being stored as a scope.
                payload["billing_scope_id"] = cleaned_scope
            persist_usage_sync(
                self,
                provider="gemini",
                model=str(model_name or self.model_name),
                usage=payload,
                request_type=request_type,
                latency_ms=max(0, int(latency_ms or 0)),
                is_streaming=bool(is_streaming),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[GeminiLLMClient] usage記録に失敗しました: {exc}")

    def _record_gemini_tool_intake(
        self,
        *,
        remaining_in_batch: int = 0,
    ) -> Any | None:
        """Count one Gemini function call before validation or tool execution."""

        run_budget = get_agent_run_budget(self, config=getattr(self, "config", None))
        if run_budget is None or run_budget.record_tool_call():
            return None
        run_budget.count_unexecuted_tool_calls(remaining_in_batch)
        failure = budget_failure_generation_failure(run_budget.failure)
        if failure is not None:
            self._last_generation_failure = failure
        return failure

    def _reconcile_context_usage(self, response: Any) -> None:
        try:
            usage = getattr(response, "usage_metadata", None)
            input_tokens = getattr(usage, "prompt_token_count", None)
            if input_tokens is None and isinstance(usage, dict):
                input_tokens = usage.get("prompt_token_count")
            context_snapshots = list(
                getattr(self, "_last_context_snapshots", None) or []
            )
            if input_tokens is not None and context_snapshots:
                self._last_context_snapshots[-1] = reconcile_snapshot(
                    self._last_context_snapshots[-1],
                    int(input_tokens),
                )
        except Exception as exc:
            print(
                "[GeminiLLMClient] Context usage reconciliation failed; "
                f"keeping estimated snapshot: {exc}"
            )

    def _get_effective_gemini_tools(self) -> List[Tool]:
        # Gemini must consume the same request-local ToolDefinitions as the
        # provider-neutral exposure layer.  Rebuilding declarations from the
        # filtered registry updates delegate roster text and loader enum/schema
        # when a fixed client switches App context.
        from .tool_exposure import (
            REVIEW_TOOL_ALLOWLIST,
            effective_tool_pack_session,
            filtered_registry_for_client,
            resolve_tool_exposure_context,
        )
        from .tool_packs import tool_visible_for_session

        # Trusted controller turns (notably ``/help``) provide their own
        # bounded prompt.
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            # Help is a tool-free controller turn.  Do not even expose the
            # legacy prebuilt declarations when a lightweight client has no
            # common registry to filter.
            return []

        registry = getattr(self, "_tool_registry", None)
        if registry is None:
            # Lightweight test/legacy clients may only provide prebuilt Gemini
            # declarations.  Keep their historical filtering path; real
            # clients always use the common filtered ToolDefinition registry
            # below so descriptions and schemas are request-local.
            exposure = resolve_tool_exposure_context(self)
            review_mode = (
                get_client_generation_policy(self).profile
                == GenerationProfile.REVIEW
            )
            session = effective_tool_pack_session(self, exposure=exposure)
            fallback_tools: List[Tool] = []
            for tool in self.tools:
                kept = []
                for declaration in list(
                    getattr(tool, "function_declarations", []) or []
                ):
                    name = str(getattr(declaration, "name", ""))
                    if review_mode and name not in REVIEW_TOOL_ALLOWLIST:
                        continue
                    if not review_mode and not tool_visible_for_session(
                        session,
                        name,
                        client=self,
                        contextual_scope=exposure.scope,
                    ):
                        continue
                    kept.append(declaration)
                if kept:
                    fallback_tools.append(Tool(function_declarations=kept))
            return fallback_tools

        effective_registry = filtered_registry_for_client(self, registry)
        all_tools = effective_registry.get_all()
        if not all_tools:
            return []
        declarations = GeminiAdapter.convert_all(all_tools)
        function_declarations = [
            FunctionDeclaration(
                name=item["name"],
                description=item["description"],
                parameters=item["parameters"],
            )
            for item in declarations
        ]
        return [Tool(function_declarations=function_declarations)]

    def _model_for_effective_tools(
        self,
        effective_tools: List[Tool],
        *,
        model_name: Optional[str] = None,
        force_isolated: bool = False,
    ):
        """Build a model whose actual declarations match the selected purpose."""
        target_model = model_name or self.model_name
        if (
            not force_isolated
            and target_model == self.model_name
            and _same_function_declarations(
                effective_tools,
                getattr(self, "tools", None),
            )
        ):
            return self.model
        return self._new_gemini_model(
            model_name=target_model,
            safety_settings=(
                self.model._safety_settings
                if hasattr(self.model, "_safety_settings")
                else None
            ),
            tools=effective_tools if effective_tools else None,
            system_instruction=(
                self.model._system_instruction
                if hasattr(self.model, "_system_instruction")
                else None
            ),
        )

    def transcribe_audio(self, file_path) -> Optional[str]:
        """Transcribe audio file to text using Gemini

        Args:
            file_path: Path to audio file (str or Path)

        Returns:
            Transcribed text or None on error
        """
        # edition:personal begin free-team
        if getattr(self, "_wire_guard", None) is not None:
            _stop_free_team_gemini("gemini_wire_media_unmetered")
        # edition:personal end free-team
        try:
            from pathlib import Path
            from ..services.turn_context import get_turn_context

            try:
                turn = get_turn_context()
            except Exception:
                turn = None
            inherited = get_privacy_policy_context()
            privacy_session_id = str(
                self.current_session_id or getattr(turn, "session_id", None) or ""
            )
            client_user_id = self._get_session_user_id()
            if not client_user_id or client_user_id == "default_user":
                client_user_id = getattr(turn, "user_id", None)
            privacy_user_id = str(client_user_id or "")
            privacy_session_context = (
                dict(inherited.session_context)
                if inherited.session_context is not None
                else (
                    dict(self._privacy_session_context)
                    if isinstance(self._privacy_session_context, dict)
                    else {}
                )
            )
            privacy_project_metadata = (
                dict(inherited.project_metadata)
                if inherited.project_metadata is not None
                else (
                    dict(self._privacy_project_metadata)
                    if isinstance(self._privacy_project_metadata, dict)
                    else {}
                )
            )
            self._privacy_session_context = dict(privacy_session_context)
            self._privacy_project_metadata = dict(privacy_project_metadata)
            if not isinstance(self._privacy_gateway, OutboundPrivacyGateway) or (
                self._privacy_gateway.user_id != privacy_user_id
                or self._privacy_gateway.session_id != privacy_session_id
            ):
                self._privacy_gateway = OutboundPrivacyGateway(
                    self.config,
                    user_id=privacy_user_id,
                    session_id=privacy_session_id,
                    session_context=privacy_session_context,
                    project_metadata=privacy_project_metadata,
                )
            else:
                self._privacy_gateway.update_policy_context(
                    session_context=privacy_session_context,
                    project_metadata=privacy_project_metadata,
                )

            # Convert to Path if needed
            if isinstance(file_path, str):
                file_path = Path(file_path)

            print(f"[GeminiLLMClient] Transcribing audio: {file_path}")

            prompt = "Please transcribe the speech in this audio file. Output only the transcribed text without any additional explanation."
            media_bytes = file_path.read_bytes()
            media_type = mimetypes.guess_type(str(file_path))[0] or "audio/wav"
            descriptor = EgressDescriptor(
                action="model.transcribe",
                transport="gemini.files.upload+generate_content",
                destination="https://generativelanguage.googleapis.com",
                provider="gemini",
                model="gemini-2.5-flash",
            )
            run_budget = get_agent_run_budget(
                self,
                config=getattr(self, "config", None),
            )
            request_started = False

            def send_audio_request(outbound: dict[str, Any]) -> Any:
                nonlocal request_started
                # Build the upload and transcription request only from the
                # final payload supplied by the gateway.  BytesIO avoids
                # reintroducing a local filesystem path after protected
                # redaction and keeps both provider calls in one transaction.
                outbound_prompt = outbound.get("prompt")
                if not isinstance(outbound_prompt, str) or not outbound_prompt:
                    raise PrivacyError("Gemini audio prompt is missing")
                outbound_media = outbound.get("media")
                if isinstance(outbound_media, (bytes, bytearray, memoryview)):
                    upload_source: Any = io.BytesIO(bytes(outbound_media))
                else:
                    upload_source = outbound_media
                if run_budget is not None and not run_budget.begin_provider_request():
                    failure = run_budget.failure
                    if failure is not None:
                        raise AgentRunBudgetStop(failure)
                request_started = True
                file_client = self._gemini_clients().get_default_client("file")
                audio_file = file_types.File(
                    file_client.create_file(
                        path=upload_source, mime_type=media_type, name=None,
                        display_name=None, resumable=True,
                    )
                )
                try:
                    transcription_model = self._new_gemini_model("gemini-2.5-flash")
                    return transcription_model.generate_content(
                        [outbound_prompt, audio_file]
                    )
                finally:
                    try:
                        file_client.delete_file(name=audio_file.name)
                    except Exception as exc:
                        # SDK errors can contain URLs or credentials; log only the type.
                        logger.warning(
                            "Failed to delete Gemini transcription file (error type: %s)",
                            type(exc).__name__,
                        )

            try:
                response = self._privacy_gateway.execute_sync(
                    {"prompt": prompt, "media": media_bytes},
                    provider="gemini",
                    descriptor=descriptor,
                    sender=send_audio_request,
                    source_kind="audio_transcription",
                    model="gemini-2.5-flash",
                )
            except AgentRunBudgetStop:
                raise
            except Exception as error:
                if request_started and run_budget is not None:
                    if is_http_429_error(error):
                        run_budget.record_provider_response({"total_tokens": 0})
                    else:
                        run_budget.mark_token_usage_unavailable()
                raise
            if request_started and run_budget is not None:
                run_budget.record_provider_response(
                    self._gemini_usage_payload(response)
                )
            # Audio transcription is a direct Gemini API request outside the
            # normal chat loop.  Record it independently when usage metadata
            # is returned; ``_record_gemini_usage`` safely no-ops otherwise.
            self._record_gemini_usage(
                response,
                model_name="gemini-2.5-flash",
                request_type="stt",
            )

            # Extract text
            transcription = self._privacy_gateway.restore(str(response.text or "").strip())

            print(
                f"[GeminiLLMClient] Transcription successful: {len(transcription)} chars"
            )
            return transcription

        except Exception as e:
            print(f"[GeminiLLMClient] Transcription failed: {e}")
            import traceback

            traceback.print_exc()
            return None

    def set_character(self, character_name: str):
        """Set character and update system prompt

        Args:
            character_name: Name of the character
        """
        self.character_name = character_name
        self._isolated_system_prompt_override = ""
        self.system_prompt = self._build_system_prompt()

    def set_session_context(
        self, user_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None
    ):
        """Update identifiers used for persistent memory logging."""
        self._isolated_system_prompt_override = ""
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
        return self.session_user_id or "default_user"

    def _get_memory_metadata(self) -> Dict[str, Any]:
        metadata = self.session_metadata.copy() if self.session_metadata else {}
        manifest = context_manifest_metadata(self)
        if manifest is not None:
            metadata["context_manifest"] = manifest
        return metadata

    def _get_user_memory_metadata(self) -> Dict[str, Any]:
        metadata = self.session_metadata.copy() if self.session_metadata else {}
        metadata.pop("context_manifest", None)
        return metadata

    def update_character(self, yaml_filename: str):
        """Update character from YAML file

        Args:
            yaml_filename: YAML filename (without extension)
        """
        # Load character configuration from YAML
        if self.config:
            new_config = self.config.get_character_config(yaml_filename)
            if new_config:
                self.character_name = new_config.get("name", yaml_filename)
                self._isolated_system_prompt_override = ""
                # Clear conversation history when switching characters
                self.clear_history()
                self.system_prompt = self._build_system_prompt()
                print(
                    f"[GeminiLLMClient] 担当の更新: {self.character_name} (会話履歴クリア済み)"
                )
            else:
                print(
                    f"[GeminiLLMClient] 担当の設定が見つかりません: {yaml_filename}"
                )
        else:
            print(f"[GeminiLLMClient] 設定オブジェクトがありません")

    def set_system_prompt(self, prompt: str):
        """Set custom system prompt

        Args:
            prompt: System prompt
        """
        self._isolated_system_prompt_override = ""
        self.system_prompt = prompt
        logger.info(
            "Gemini system prompt configured",
            extra=FILE_ONLY_LOG_EXTRA,
        )

    def set_isolated_system_prompt(self, prompt: str):
        isolated_prompt = str(prompt or "").strip()
        self._isolated_system_prompt_override = isolated_prompt
        self.system_prompt = isolated_prompt

    def set_llm_mode(self, mode: str):
        """Set LLM response mode

        Args:
            mode: 'fast' for quick responses, 'thinking' for deeper reasoning

        Note: For Gemini 2.5/3.0, thinking mode uses thinking_config parameter
        """
        if mode not in ["fast", "thinking"]:
            print(f"[GeminiLLMClient] Invalid mode '{mode}', defaulting to 'fast'")
            mode = "fast"

        self._thinking_mode = mode == "thinking"
        print(f"[GeminiLLMClient] LLM mode set to: {mode}")

    def get_llm_mode(self) -> str:
        """Get current LLM response mode

        Returns:
            Current mode ('fast' or 'thinking')
        """
        return "thinking" if getattr(self, "_thinking_mode", False) else "fast"

    @staticmethod
    def _approved_action_directive():
        """Resolve the provider-neutral approved-plan cursor lazily."""

        from ..services.planning_runtime import get_approved_action_directive

        return get_approved_action_directive()

    @staticmethod
    def _current_planning_state():
        from .planning_policy import get_current_planning_run_state

        return get_current_planning_run_state()

    @staticmethod
    def _approved_action_budget(state: Any, tool_call_count: int) -> int | None:
        """Snapshot the provider-round budget for an executing approved plan."""

        if (
            state is None
            or not getattr(state, "plan", None)
            or str(getattr(state, "phase", ""))
            not in {"executing", "PlanningRunPhase.EXECUTING"}
        ):
            return None
        actions = tuple(state.plan.actions or ())
        cursor = int(
            (getattr(state, "metadata", {}) or {}).get(
                "approved_action_cursor", 0
            )
        )
        if cursor < 0 or cursor > len(actions):
            raise ValueError("approved action cursor out of range")
        # Include rounds already consumed before approval, every action still
        # pending at the server cursor, and one mandatory no-tools final.
        return int(tool_call_count) + (len(actions) - cursor) + 1

    def _approved_action_call(self, directive, *, tool_name: str, arguments: Any):
        """Bind a Gemini function call to one server-owned action."""

        from ..services.planning_runtime import bind_approved_action_call
        from ..services.turn_context import override_turn_context, reset_turn_context

        token = override_turn_context(tool_call_id=directive.call_id)
        try:
            return bind_approved_action_call(
                directive,
                tool_name=tool_name,
                proposed_arguments=_plain_json_object(arguments),
            )
        finally:
            reset_turn_context(token)

    def _approved_action_receipt(self, directive):
        from ..services.planning_runtime import get_approved_action_receipt

        return self._run_async_sync(get_approved_action_receipt(directive))

    def _accept_approved_action_receipt(self, directive, receipt):
        from ..services.planning_runtime import accept_approved_action_receipt

        return self._run_async_sync(accept_approved_action_receipt(directive, receipt))

    def _persist_approved_action_result(
        self,
        directive,
        *,
        arguments: dict[str, Any],
        result: Any,
        success: bool,
    ):
        from ..services.planning_runtime import persist_and_accept_approved_action_result

        return self._run_async_sync(
            persist_and_accept_approved_action_result(
                directive,
                arguments=arguments,
                result=result,
                success=bool(success),
            )
        )

    def _fail_approved_action(self, directive, *, reason: str, detail: str = ""):
        from ..services.planning_runtime import fail_approved_action

        return self._run_async_sync(
            fail_approved_action(directive, reason=reason, detail=detail)
        )

    def _protect_approved_action_replay(
        self,
        directive: Any,
        receipt_output: str,
    ) -> tuple[dict[str, Any], str]:
        """Protect durable replay payloads before they re-enter Gemini.

        Receipt arguments are durable execution evidence, but the synthetic
        ``FunctionCall`` sent during a reconnect must be reconstructed from
        the current server-owned directive rather than trusting provider
        payloads stored in the receipt.  Arguments and result are transformed
        together so one gateway alias table is used for the whole replay.
        """

        try:
            directive_arguments = _plain_json_object(
                getattr(directive, "arguments", None) or {}
            )
            protected = self._privacy_gateway.protect_sync(
                {
                    "arguments": directive_arguments,
                    "result": str(receipt_output),
                },
                provider="gemini",
                source_kind="approved_action_replay",
            )
            protected_payload = getattr(protected, "payload", None)
            if not isinstance(protected_payload, Mapping):
                raise ValueError("protected replay payload must be an object")
            protected_arguments = _plain_json_object(
                protected_payload.get("arguments")
            )
            protected_result = protected_payload.get("result")
            if not isinstance(protected_result, str):
                raise ValueError("protected replay result must be a string")
            # Validate the exact values that will cross the provider boundary,
            # not merely the pre-transform directive.  ``_plain_json_object``
            # removes Gemini proto containers from arguments; JSON encoding
            # then rejects any remaining provider-specific object instead of
            # allowing an implicit stringification fallback.
            json.dumps(
                protected_arguments,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            json.dumps(protected_result, ensure_ascii=False)
            return protected_arguments, protected_result
        except Exception as exc:
            self._fail_approved_action(
                directive,
                reason="approved_action_privacy_protection_failed",
                detail=str(exc),
            )
            raise AssertionError("unreachable")

    def _fail_completed_plan_provider_call(
        self,
        function_calls: Sequence[Any],
    ) -> None:
        """Fail closed when Gemini emits tools after plan execution completed.

        A completed approved plan is requested with ``tools=[]`` and
        ``function_calling_config.mode=NONE``.  Providers can still return a
        malformed/stale function-call part, however.  There is no current
        approved action to attach to such a call, so use the planning
        runtime's plan-level failure sentinel instead of manufacturing an
        ``action.failed`` receipt with a null action.
        """

        from ..services.planning_runtime import (
            _planning_failure,
            _record_planning_audit_event,
        )

        # Keep a plan-level audit trail without persisting provider arguments
        # or pretending that a non-existent approved action failed.
        try:
            self._run_async_sync(
                _record_planning_audit_event(
                    "plan.execution.failed",
                    status="failed",
                    payload={
                        "reason": "approved_plan_completed_tool_call",
                        "provider_function_count": len(function_calls),
                    },
                )
            )
        except Exception:
            logger.debug(
                "Failed to record completed-plan provider tool violation",
                exc_info=True,
            )
        raise _planning_failure("approved_plan_completed_tool_call")

    @staticmethod
    def _gemini_tool_config(*, mode: str, allowed_function_names: Sequence[str] = ()) -> dict[str, Any]:
        config: dict[str, Any] = {"mode": str(mode).upper()}
        names = [str(name).strip() for name in allowed_function_names if str(name).strip()]
        if names and config["mode"] == "ANY":
            config["allowed_function_names"] = names
        return {"function_calling_config": config}

    @staticmethod
    def _filter_gemini_tools(tools: Sequence[Any], tool_name: str) -> list[Any]:
        """Keep exactly one declaration for an approved action round."""

        filtered: list[Any] = []
        target = str(tool_name or "").strip()
        for tool in list(tools or []):
            declarations = [
                declaration
                for declaration in list(
                    getattr(tool, "function_declarations", []) or []
                )
                if str(getattr(declaration, "name", "") or "") == target
            ]
            if declarations:
                filtered.append(Tool(function_declarations=declarations))
        return filtered

    @staticmethod
    def _function_response_part(name: str, result: Any) -> Any:
        """Build a Gemini function response using plain JSON payloads."""

        return genai.protos.Part(
            function_response=genai.protos.FunctionResponse(
                name=str(name or ""),
                response={"result": str(result or "")},
            )
        )

    @staticmethod
    def _synthetic_function_call_part(name: str, arguments: Mapping[str, Any]) -> Any:
        return genai.protos.Part(
            function_call=genai.protos.FunctionCall(
                name=str(name or ""),
                args=_plain_json_object(arguments),
            )
        )

    def _execute_tool_result(
        self,
        function_name: str,
        arguments: Mapping[str, Any] | None,
        *,
        call_id: str = "",
    ) -> UnifiedToolResult:
        """Execute through the unified router without serializing control flow."""

        registry = filtered_registry_for_client(self, self._tool_registry)
        if function_name not in registry:
            call = UnifiedToolCall(
                tool=function_name,
                arguments=_plain_json_object(arguments or {}),
                call_id=call_id,
            )
            return UnifiedToolResult(
                call=call,
                output=f"エラー: 未知の関数 '{function_name}'",
                success=False,
                error="unknown tool",
            )

        result = RegistryToolRouter(
            registry,
            log_prefix="GeminiLLMClient",
            config=self.config,
            client=self,
            user_input="",
        ).execute(
            UnifiedToolCall(
                tool=function_name,
                arguments=_plain_json_object(arguments or {}),
                call_id=call_id,
            )
        )
        if not is_review_generation(self):
            if not hasattr(self, "_agentic_turn_tool_results"):
                self._agentic_turn_tool_results = []
            self._agentic_turn_tool_results.append(
                OpenAIToolCallRecord(
                    tool=result.call.tool,
                    arguments=dict(result.call.arguments),
                    result=str(result.model_output),
                    success=result.success,
                    executed=result.executed,
                    synthetic=result.synthetic,
                )
            )
        return result

    _DUPLICATE_TOOL_CALL_NOTICE = (
        "システム通知: このツールは既に実行済みで、結果は取得されています。"
        "これ以上同じ検索を行わず、直前のステップで得られた検索結果「のみ」を使用して、"
        "ユーザーの質問に回答してください。"
    )
    # A failed call may be retried once (a timeout can be transient); after
    # that the model is told the truth instead of "already executed".
    _FAILED_TOOL_CALL_RETRY_LIMIT = 2
    _REPEATED_FAILURE_TOOL_CALL_NOTICE = (
        "システム通知: このツール呼び出しは同じ引数で繰り返し失敗したため、実行しませんでした。"
        "引数を変えるか別の手段を使い、できない場合は取得できなかったことをユーザーに伝えてください。"
    )

    def _execute_gemini_function_call(
        self,
        func_call: Any,
        *,
        event_emitter: Any,
        run_budget: Any,
    ) -> tuple[str, str, UnifiedToolResult | None]:
        """Execute one ordinary Gemini function call for the work loop.

        The initial tool loop and agentic continuations share this path so a
        tool proposed in either place gets the same privacy restoration,
        duplicate suppression, ``tool_start``/``tool_end`` events (which the
        AgentRun recorder turns into run events and ``agent_run_tool_calls``)
        and run-budget outcome.  Returns ``(name, model_output, result)``;
        ``result`` is ``None`` when a duplicate call was not executed.
        """

        function_name = func_call.name
        try:
            arguments = _plain_json_object(getattr(func_call, "args", None) or {})
        except (TypeError, ValueError) as exc:
            # Ordinary Gemini calls cannot safely execute provider objects;
            # fail this round without stringifying nested proto values.
            raise ValueError(
                f"invalid Gemini function arguments for {function_name}: {exc}"
            ) from exc
        arguments = self._privacy_gateway.restore_tool_arguments(
            arguments,
            tool_name=function_name,
        )
        call_signature = (
            function_name,
            json.dumps(
                arguments,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
        if not hasattr(self, "_recent_tool_calls"):
            self._recent_tool_calls = []
        if call_signature in self._recent_tool_calls:
            print(
                f"[GeminiLLMClient] 重複ツール呼び出しを検出: {function_name} - スキップしてLLMに指示を送ります"
            )
            return function_name, self._DUPLICATE_TOOL_CALL_NOTICE, None
        failed_calls = self.__dict__.setdefault("_failed_tool_calls", {})
        if failed_calls.get(call_signature, 0) >= self._FAILED_TOOL_CALL_RETRY_LIMIT:
            return function_name, self._REPEATED_FAILURE_TOOL_CALL_NOTICE, None

        operation_id = str(uuid.uuid4())
        emit_tool_start(
            event_emitter,
            tool=function_name,
            arguments=arguments,
            operation_id=operation_id,
        )
        try:
            unified_result = self._execute_tool_result(
                function_name,
                arguments,
                call_id=operation_id,
            )
            result = str(unified_result.model_output)
        except Exception as tool_error:
            failed_calls[call_signature] = failed_calls.get(call_signature, 0) + 1
            emit_tool_end(
                event_emitter,
                tool=function_name,
                arguments=arguments,
                output="",
                error=str(tool_error),
                operation_id=operation_id,
            )
            raise
        if unified_result.success:
            self._recent_tool_calls.append(call_signature)
        else:
            failed_calls[call_signature] = failed_calls.get(call_signature, 0) + 1
        if run_budget is not None:
            run_budget.record_tool_outcome(
                function_name,
                bool(unified_result.success),
                result=unified_result,
            )
        emit_tool_end(
            event_emitter,
            tool=function_name,
            arguments=arguments,
            output=result,
            error=unified_result.error if not unified_result.success else "",
            operation_id=operation_id,
        )
        protected_result = self._privacy_gateway.protect_sync(
            result,
            provider="gemini",
            source_kind="tool_result",
        )
        return function_name, str(protected_result.payload), unified_result

    def _execute_tool(self, function_name: str, arguments: Dict[str, Any]) -> str:
        """Execute a tool function and return its result"""
        try:
            arguments = _plain_json_object(arguments or {})
            print(f"[GeminiLLMClient] ツール実行: {function_name} with {arguments}")

            suppress_automatic_context = bool(
                getattr(get_turn_context(), "suppress_automatic_context", False)
            )
            if suppress_automatic_context:
                # This legacy raw seam can be called directly by lightweight
                # integrations even though the normal Gemini loop exposes no
                # tools for Help.  Keep the controller boundary fail-closed so
                # a model/provider cannot smuggle an arbitrary mutation here.
                return "エラー: AoiTalk Helpターンではツールを実行できません"
            # 統一レジストリからツール取得・実行
            registry = filtered_registry_for_client(self, self._tool_registry)
            if function_name not in registry:
                return f"エラー: 未知の関数 '{function_name}'"

            try:
                result = RegistryToolRouter(
                    registry,
                    log_prefix="GeminiLLMClient",
                    config=self.config,
                ).execute(
                    UnifiedToolCall(
                        tool=function_name,
                        arguments=dict(arguments or {}),
                    )
                )

                print(f"[GeminiLLMClient] ツール結果: {result.model_output}")
                return str(result.model_output)

            except PlanningInteractionTerminated:
                raise
            except Exception as e:
                error_msg = f"ツール実行エラー ({function_name}): {str(e)}"
                print(f"[GeminiLLMClient] {error_msg}")
                return error_msg

        except PlanningInteractionTerminated:
            # Planning timeout/cancel and approval failures are control-flow
            # signals consumed by the terminal mode; never stringify them as
            # a provider fallback or model-visible tool result.
            raise
        except Exception as e:
            error_msg = f"ツール実行エラー ({function_name}): {str(e)}"
            print(f"[GeminiLLMClient] {error_msg}")
            import traceback

            traceback.print_exc()
            return error_msg

    def _build_conversation_context(self, user_input: str) -> List[Dict[str, str]]:
        """Build Gemini history with a cache-stable Project prefix."""

        messages: List[Dict[str, Any]] = []
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        enhanced_system_prompt = self._build_effective_system_prompt()
        isolated_override = str(
            getattr(self, "_isolated_system_prompt_override", "") or ""
        ).strip()
        include_project_context = project_context_enabled_for_client(self)
        context_bundle = self._context_bundle_for_turn(include_project_context)

        stable_block = ""
        dynamic_block = ""
        if not suppress_automatic_context and not isolated_override and context_bundle:
            stable_block, dynamic_block = (
                context_bundle.render_partitioned_for_prompt()
            )

        project_context = (
            None
            if (
                suppress_automatic_context
                or isolated_override
                or not include_project_context
            )
            else get_runtime_project_context()
        )
        if project_context and not stable_block and context_bundle is None:
            stable_block = format_minimal_project_context_for_chat_prompt(
                project_context
            )

        stable_context: list[tuple[str, str]] = []
        dynamic_context: list[tuple[str, str]] = []
        if not suppress_automatic_context and not isolated_override:
            dynamic_context.append(("Current date and time", current_datetime_context()))
        if stable_block:
            stable_context.append(("Stable Project Context", stable_block))
            enhanced_system_prompt = (
                f"{enhanced_system_prompt}\n\n"
                f"[Stable Project Context]\n{stable_block}"
            )
        if dynamic_block:
            dynamic_context.append(("Current ContextBundle", dynamic_block))

        self._current_prompt_stable_context = list(stable_context)
        self._current_prompt_dynamic_context = list(dynamic_context)
        self._current_project_cache_revision = str(
            getattr(context_bundle, "project_cache_revision", "") or ""
        )
        self._current_effective_system_prompt = enhanced_system_prompt

        # Gemini's chat API represents the system prefix as an initial user/model
        # pair.  Keeping Project data only in that pair makes the prefix identical
        # across conversations while Memory/retrieval stays in the current turn.
        messages.append({"role": "user", "parts": [enhanced_system_prompt]})
        messages.append(
            {"role": "model", "parts": ["了解しました。設定と記憶を理解しました。"]}
        )

        if not suppress_automatic_context and self.conversation_history:
            for msg in self.conversation_history[-20:]:
                if msg["role"] == "user":
                    messages.append({"role": "user", "parts": [msg["content"]]})
                elif msg["role"] == "assistant":
                    messages.append({"role": "model", "parts": [msg["content"]]})

        current = str(user_input or "")
        if dynamic_context:
            blocks = [
                f"[{label}]\n{value.strip()}"
                for label, value in dynamic_context
                if str(value or "").strip()
            ]
            current = "\n\n".join(
                [
                    *blocks,
                    "[Current user input]\nCurrent user request:\n" + current,
                ]
            )
        messages.append({"role": "user", "parts": [current]})
        return messages

    def _context_bundle_for_turn(
        self,
        include_project_context: bool,
    ) -> ContextBundle | None:
        """Hide stale selected-Project layers when Project Context is OFF."""

        bundle = self._current_context_bundle
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return None
        if bundle is None or include_project_context:
            return bundle
        return strip_project_context_bundle(bundle)

    def _get_routed_model(self, user_input: str) -> Optional[str]:
        return None

    def _resolve_project_context_sync(self) -> Optional[dict[str, Any]]:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return None
        if not self.current_project_id and not self.current_session_id:
            return None

        resolver = ProjectContextResolver()
        try:
            return self._run_async_sync(
                resolver.resolve_context(
                    project_id=(
                        self.current_project_id or get_turn_context().project_id
                    ),
                    session_id=self.current_session_id,
                    user_id=self._get_session_user_id(),
                )
            )
        except Exception as e:
            print(f"[GeminiLLMClient] Failed to resolve project context: {e}")
            return None

    def _run_async_sync(self, coro):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    def _build_context_bundle_sync(
        self, user_input: str, project_context: Optional[dict[str, Any]]
    ) -> Optional[ContextBundle]:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return None
        try:
            try:
                context_builder = ContextBuilder(manifest_config=self.config)
            except TypeError:
                context_builder = ContextBuilder()
            return self._run_async_sync(
                context_builder.build_context(
                    user_id=self._get_session_user_id(),
                    message=user_input,
                    project_id=(
                        self.current_project_id or get_turn_context().project_id
                    ),
                    task_id=get_turn_context().task_id,
                    session_id=self.current_session_id,
                    project_context=project_context,
                    include_project_context=project_context_enabled_for_client(self),
                )
            )
        except Exception as e:
            print(
                f"[GeminiLLMClient] ContextBuilder failed; fallback to basic context: {e}"
            )
            return None

    def _build_tool_hint_context(self, user_input: str) -> str:
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            return ""
        return build_tool_hint_context_sync(
            user_input=user_input,
            registry=filtered_registry_for_client(self, self._tool_registry),
            policy=get_client_generation_policy(self),
            log_prefix="GeminiLLMClient",
        )

    def _render_gemini_context_for_review(
        self,
        context: List[Dict[str, Any]],
        latest_user_message: Any,
    ) -> str:
        messages: list[dict[str, Any]] = []
        for item in context[:-1]:
            parts = item.get("parts", [])
            if isinstance(parts, list):
                content = "\n".join(str(part) for part in parts)
            else:
                content = str(parts)
            messages.append({"role": item.get("role", "message"), "content": content})
        messages.append({"role": "user", "content": latest_user_message})
        return render_messages_for_review(messages)

    def _run_agentic_review_once(
        self,
        prompt: str,
        *,
        generation_config: Any,
        user_input: str,
        is_streaming: bool = False,
    ) -> str:
        """Run the completion verifier as one tool-free request.

        The verifier only judges the latest answer from the prompt (which
        carries the confirmed tool evidence).  Like the native runtime's
        ``CompletionVerifier`` agent it gets no tool declarations: sending
        the full work tool set made every review as large as a work request
        and let the verifier run unrecorded tools.
        """

        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            raise RuntimeError("Gemini review loop is disabled for isolated Help turns")
        review_model = self._model_for_effective_tools([], force_isolated=True)
        chat = review_model.start_chat(history=[])
        self._capture_context_request(
            history=[],
            latest_message=prompt,
            tools=[],
            response_tokens=getattr(generation_config, "max_output_tokens", None),
            request_kind="agentic_review",
        )
        response = self._send_message_with_deadline(
            chat,
            prompt,
            generation_config=generation_config,
        )
        self._reconcile_context_usage(response)
        self._record_gemini_usage(
            response,
            request_type="review",
            is_streaming=bool(is_streaming),
        )
        run_budget = get_agent_run_budget(self, config=getattr(self, "config", None))
        if run_budget is not None and run_budget.failure is not None:
            failure = budget_failure_generation_failure(run_budget.failure)
            self._last_generation_failure = failure
            return failure.user_message if failure else ""
        candidates = getattr(response, "candidates", []) or []
        if not candidates:
            return ""
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", []) if content else []
        return "".join(
            part.text
            for part in parts or []
            if getattr(part, "text", None) and not _gemini_part_is_thought(part)
        )

    def _run_agentic_continuation_once(
        self,
        prompt: str,
        *,
        generation_config: Any,
        user_input: str,
        is_streaming: bool = False,
        event_emitter: Any = None,
        outcome: dict[str, Any] | None = None,
    ) -> str:
        """Run one continuation requested by the verifier.

        Continuations are additional work, so their tool calls go through
        ``_execute_gemini_function_call`` exactly like the initial tool loop:
        the same events, AgentRun tool records, duplicate suppression and run
        budget.  ``outcome['stopped_reason']`` is ``"final"`` only when the
        model returned a normal final answer.
        """

        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            raise RuntimeError("Gemini review loop is disabled for isolated Help turns")
        if outcome is not None:
            outcome["stopped_reason"] = ""
        effective_tools = self._get_effective_gemini_tools()
        continuation_model = self._model_for_effective_tools(
            effective_tools,
            force_isolated=is_review_generation(self),
        )
        chat = continuation_model.start_chat(history=[])
        latest_message: Any = prompt
        tool_calls: list[OpenAIToolCallRecord] = []
        tool_count = sum(
            len(getattr(tool, "function_declarations", None) or [])
            for tool in effective_tools
        )

        for round_index in range(5):
            self._capture_context_request(
                history=list(getattr(chat, "history", None) or []),
                latest_message=latest_message,
                tools=effective_tools,
                response_tokens=getattr(generation_config, "max_output_tokens", None),
                request_kind=(
                    "agentic_continuation" if round_index == 0 else "tool_follow_up"
                ),
            )
            timing_started = time.monotonic()
            timing_data = {
                "stage": "generation",
                "model": self.model_name,
                "round": round_index,
                "request_id": uuid.uuid4().hex,
                "tool_count": tool_count,
            }
            if event_emitter is not None:
                event_emitter("llm_timing", {**timing_data, "phase": "start"})
            try:
                response = self._send_message_with_deadline(
                    chat,
                    latest_message,
                    generation_config=generation_config,
                )
            except GenerationInterrupted:
                raise
            except Exception as exc:
                if event_emitter is not None:
                    event_emitter("llm_timing", {
                        **timing_data, "phase": "error", "error_code": type(exc).__name__,
                        "elapsed_ms": max(0, round((time.monotonic() - timing_started) * 1000)),
                    })
                raise
            self._reconcile_context_usage(response)
            self._record_gemini_usage(
                response,
                request_type="chat" if round_index == 0 else "tool",
                is_streaming=bool(is_streaming),
            )
            if event_emitter is not None:
                event_emitter("llm_timing", {
                    **timing_data, "phase": "end",
                    "elapsed_ms": max(0, round((time.monotonic() - timing_started) * 1000)),
                })
            candidates = getattr(response, "candidates", []) or []
            if not candidates:
                return ""
            content = getattr(candidates[0], "content", None)
            parts = getattr(content, "parts", []) if content else []
            function_calls = []
            text_parts = []
            for part in parts:
                if hasattr(part, "function_call") and part.function_call:
                    function_calls.append(part.function_call)
                elif getattr(part, "text", None):
                    if _gemini_part_is_thought(part):
                        emit_thinking(event_emitter, part.text, round_index=round_index)
                    else:
                        text_parts.append(part.text)

            run_budget = get_agent_run_budget(
                self,
                config=getattr(self, "config", None),
            )
            if run_budget is not None and run_budget.failure is not None:
                if function_calls:
                    run_budget.count_unexecuted_tool_calls(len(function_calls))
                failure = budget_failure_generation_failure(run_budget.failure)
                self._last_generation_failure = failure
                return failure.user_message if failure else ""

            if not function_calls:
                if not text_parts:
                    return ""
                if outcome is not None:
                    outcome["stopped_reason"] = "final"
                return guard_tool_execution_claims("".join(text_parts), tool_calls)

            emit_assistant_text(
                event_emitter,
                "".join(text_parts),
                round_index=round_index,
            )
            function_response_parts = []
            for function_call_index, func_call in enumerate(function_calls):
                budget_failure = self._record_gemini_tool_intake(
                    remaining_in_batch=(
                        len(function_calls) - function_call_index - 1
                    )
                )
                if budget_failure is not None:
                    return budget_failure.user_message
                function_name, result, executed = self._execute_gemini_function_call(
                    func_call,
                    event_emitter=event_emitter,
                    run_budget=run_budget,
                )
                if executed is not None:
                    tool_calls.append(
                        OpenAIToolCallRecord(
                            tool=function_name,
                            arguments=dict(executed.call.arguments),
                            result=result,
                            success=bool(executed.success),
                        )
                    )
                function_response_parts.append(
                    self._function_response_part(function_name, result)
                )
            latest_message = function_response_parts

        return "ツール実行の上限に達したため、検証を完了できませんでした。"

    def _run_agentic_completion_from_valid_response(
        self,
        *,
        context: str,
        user_input: str,
        initial_response: str,
        generation_config: Any,
        is_streaming: bool,
        event_emitter: Any = None,
        initial_stopped_reason: str = "",
    ) -> str:
        """Review a valid response without hiding continuation failures.

        A review is optional verification, so only its transport deadline may
        retain the already-valid provider response. A requested continuation
        is additional production work and keeps the provider's existing error
        propagation/fallback contract.

        The loop receives the same evidence as the native runtime: the
        confirmed tool executions of the turn, and whether the latest attempt
        reached a normal final answer after successful tools (which lets an
        ordinary tool-backed answer skip the verifier request).
        """

        if not hasattr(self, "_agentic_turn_tool_results"):
            self._agentic_turn_tool_results = []
        latest_attempt = {
            "records": list(self._agentic_turn_tool_results),
            "response": initial_response,
            "stopped_reason": initial_stopped_reason,
        }

        def run_continuation_once(prompt: str) -> str:
            before = len(self._agentic_turn_tool_results)
            outcome: dict[str, Any] = {}
            latest_attempt.update(records=[], response="", stopped_reason="")
            response = self._run_agentic_continuation_once(
                prompt,
                generation_config=generation_config,
                user_input=user_input,
                is_streaming=is_streaming,
                event_emitter=event_emitter,
                outcome=outcome,
            )
            latest_attempt.update(
                records=list(self._agentic_turn_tool_results[before:]),
                response=response,
                stopped_reason=str(outcome.get("stopped_reason") or ""),
            )
            return response

        def run_review_once(prompt: str) -> str:
            try:
                return self._run_agentic_review_once(
                    prompt,
                    generation_config=generation_config,
                    user_input=user_input,
                    is_streaming=is_streaming,
                )
            except DeadlineExceeded as exc:
                raise _GeminiAgenticReviewDeadline from exc

        try:
            return run_agentic_completion_loop_sync(
                client=self,
                run_once=run_continuation_once,
                run_review_once=run_review_once,
                run_continuation_once=run_continuation_once,
                context=context,
                user_input=user_input,
                initial_response=initial_response,
                event_callback=event_emitter,
                tools_available=bool(self._get_effective_gemini_tools()),
                tool_evidence_provider=lambda: format_tool_execution_evidence(
                    self._agentic_turn_tool_results
                ),
                completion_confirmed_provider=lambda: tool_loop_completion_confirmed(
                    latest_attempt["records"],
                    latest_attempt["response"],
                    stopped_reason=latest_attempt["stopped_reason"],
                ),
                audit_tool_calls_provider=lambda: list(
                    getattr(self, "_agentic_turn_tool_results", [])
                ),
            )
        except _GeminiAgenticReviewDeadline as review_timeout:
            print(
                "[GeminiLLMClient] agentic reviewがタイムアウト"
                "したため有効な応答を保持します: "
                f"{review_timeout.__cause__ or review_timeout}"
            )
            return initial_response

    def generate_response(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        image_data: Optional[Dict[str, Any]] = None,
        stream_callback: Any = None,
    ) -> Union[str, Generator[str, None, None]]:
        """Generate response using Gemini with Function Calling and multimodal support

        Args:
            user_input: User's input text
            temperature: Sampling temperature
            max_tokens: Maximum tokens
            stream: Whether to stream response
            image_data: Optional image data {data: base64 data URL, mimeType: str, name: str}
            stream_callback: Optional stream event callback
                (tool_start / tool_end / assistant_text / thinking)

        Returns:
            Generated response
        """
        self._last_usage_metrics = {}
        turn_event_emitter = make_sync_stream_emitter(stream_callback)
        # Capture session_id locally to prevent race conditions with concurrent requests
        session_id = self.current_session_id
        self.current_assistant_message_id = None
        self._last_generation_failure = None
        edit_message_id = self.current_edit_message_id
        external_persistence = bool(
            getattr(self, "external_persistence_enabled", False)
        )
        project_token = None
        tool_policy_token = set_current_user_input(user_input)
        # Trusted controller turns such as AoiTalk Help carry a complete,
        # bounded context of their own.  They must not read or append the
        # provider's durable conversation history, even when a long-lived
        # Gemini client is reused for a normal session.
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        isolated_privacy_gateway_previous = (
            getattr(self, "_privacy_gateway", None)
            if suppress_automatic_context
            else None
        )
        isolated_privacy_gateway_active = bool(suppress_automatic_context)
        if isolated_privacy_gateway_active:
            # Direct Gemini callers may skip TerminalMode's provider snapshot.
            # Start with a fresh alias scope and restore the ordinary gateway
            # after this one-turn Guide request completes.
            try:
                turn = get_turn_context()
                self._privacy_gateway = OutboundPrivacyGateway(
                    getattr(self, "config", None),
                    user_id=str(
                        getattr(turn, "user_id", None)
                        or self._get_session_user_id()
                        or ""
                    ),
                    session_id=str(
                        getattr(turn, "session_id", None)
                        or session_id
                        or ""
                    ),
                    session_context={},
                    project_metadata={},
                )
                setattr(self._privacy_gateway, "_aoitalk_help_isolated", True)
            except Exception:
                isolated_privacy_gateway_active = False
        isolated_history_snapshot = None
        if suppress_automatic_context:
            # ``TerminalMode`` normally snapshots the whole provider before
            # priming Help.  Keep this direct-provider safeguard as well for
            # legacy callers that invoke Gemini without that orchestration.
            with self._history_lock:
                try:
                    saved_history = copy.deepcopy(self.conversation_history)
                except Exception:
                    saved_history = list(self.conversation_history or [])
                isolated_history_snapshot = (
                    saved_history,
                    getattr(self, "_loaded_session_id", None),
                )
        generation_policy_token = set_current_generation_policy(
            get_client_generation_policy(self)
        )

        try:
            # Alias mappings are session-scoped; never carry them to another
            # conversation when a long-lived Gemini client is reused.
            turn_context = get_turn_context()
            privacy_user_id = str(
                (
                    getattr(turn_context, "user_id", None) or ""
                    if suppress_automatic_context
                    else self._get_session_user_id() or ""
                )
            )
            privacy_session_id = str(
                (
                    getattr(turn_context, "session_id", None) or ""
                    if suppress_automatic_context
                    else session_id or ""
                )
            )
            privacy_session_context = (
                {}
                if suppress_automatic_context
                else (
                    self._privacy_session_context
                    if isinstance(self._privacy_session_context, dict)
                    else {}
                )
            )
            privacy_project_metadata = (
                {}
                if suppress_automatic_context
                else (
                    self._privacy_project_metadata
                    if isinstance(self._privacy_project_metadata, dict)
                    else {}
                )
            )
            gateway = getattr(self, "_privacy_gateway", None)
            if not isinstance(gateway, OutboundPrivacyGateway) or (
                gateway.session_id != privacy_session_id
                or gateway.user_id != privacy_user_id
            ):
                gateway = OutboundPrivacyGateway(
                    getattr(self, "config", None),
                    session_id=privacy_session_id,
                    user_id=privacy_user_id,
                    session_context=privacy_session_context,
                    project_metadata=privacy_project_metadata,
                )
                self._privacy_gateway = gateway
            else:
                # Explicit empty mappings clear a prior turn's scope rather
                # than retaining stale project/session policy on a singleton.
                gateway.update_policy_context(
                    session_context=privacy_session_context,
                    project_metadata=privacy_project_metadata,
                )
            self._last_context_snapshots = []
            self._context_request_index = 0
            project_context = self._resolve_project_context_sync()
            project_token = set_runtime_project_context(project_context)
            self._privacy_project_metadata = (
                dict((project_context or {}).get("metadata") or {})
                if isinstance(project_context, dict)
                and isinstance((project_context or {}).get("metadata"), dict)
                else {}
            )
            self._privacy_gateway.update_policy_context(
                session_context=privacy_session_context,
                project_metadata=(
                    privacy_project_metadata
                    if suppress_automatic_context
                    else (
                        self._privacy_project_metadata
                        if isinstance(self._privacy_project_metadata, dict)
                        else {}
                    )
                ),
            )
            self._current_context_bundle = self._build_context_bundle_sync(
                user_input, project_context
            )

            # Lock protects conversation_history and _loaded_session_id from concurrent access
            with self._history_lock:
                if suppress_automatic_context:
                    # Do not allow a previous normal turn's in-memory history
                    # (or a DB reload) to enter the Help prompt.  Reset the
                    # loaded marker so the next ordinary turn reloads the
                    # canonical session history instead of inheriting this
                    # intentionally empty provider context.
                    self.conversation_history = []
                    self._loaded_session_id = None
                # Load conversation history from database only when session changes
                elif session_id and self.memory_manager and self._memory_enabled:
                    if session_id != self._loaded_session_id:
                        try:
                            print(
                                f"[GeminiLLMClient] Loading history for new session: {session_id}"
                            )
                            messages = self._safe_memory_operation(
                                self._load_session_history, session_id
                            )
                            if messages is not None:
                                self.conversation_history = messages
                                self._loaded_session_id = session_id
                                print(
                                    f"[GeminiLLMClient] Loaded {len(messages)} messages"
                                )
                        except Exception as e:
                            print(
                                f"[GeminiLLMClient] Failed to load session history: {e}"
                            )

                # Build conversation context (reads conversation_history)
                context = self._build_conversation_context(user_input)

            model_user_input = (
                str(context[-1]["parts"][0])
                if context and context[-1].get("parts")
                else user_input
            )
            tool_hint_context = self._build_tool_hint_context(user_input)
            model_user_input = compose_tool_hint_user_message(
                model_user_input,
                tool_hint_context,
            )
            if tool_hint_context:
                if context:
                    context[-1]["parts"] = [model_user_input]

            # Initialize memory manager if needed and save user message (outside lock, fire-and-forget)
            if (
                not suppress_automatic_context
                and self.memory_manager
                and self._memory_enabled
                and not external_persistence
            ):
                try:
                    if session_id:
                        # Freeze user metadata before the background coroutine can
                        # observe a later turn. User messages never carry Manifest.
                        user_metadata = self._get_user_memory_metadata()
                        self._safe_memory_operation(
                            self._save_user_message_to_session,
                            user_input,
                            session_id,
                            edit_message_id,
                            user_metadata,
                            fire_and_forget=True,
                        )
                    # Note: If no session_id, we skip saving to avoid creating project_id=None sessions
                    # The session should be created by frontend via API call to /api/conversations
                except Exception as e:
                    print(
                        f"[GeminiLLMClient] Failed to save user message to memory: {e}"
                    )

            # Clear recent tool calls for new request
            self._recent_tool_calls = []
            self._failed_tool_calls = {}
            self._agentic_turn_tool_results = []

            # Apply mode-specific parameters
            thinking_mode = getattr(self, "_thinking_mode", False)
            routed_model = self._get_routed_model(user_input)
            effective_model_name = str(routed_model or self.model_name)
            wire_model = effective_model_name.removeprefix("models/")

            # Adjust temperature based on mode
            if thinking_mode:
                # Thinking mode: lower temperature for more focused reasoning
                effective_temperature = 0.6
            else:
                # Fast mode: use provided temperature
                effective_temperature = temperature

            # Generate configuration
            generation_config_kwargs = {
                "temperature": effective_temperature,
                "candidate_count": 1,
            }

            output_limit = self._chat_max_output_tokens(
                max_tokens, thinking_budget=_GEMINI_THINKING_BUDGET if thinking_mode else 0,
            )
            if output_limit is not None:
                generation_config_kwargs["max_output_tokens"] = output_limit

            # Add thinking_config if in thinking mode (Gemini 2.5+ / 3.0+)
            # This will be tried first; if the model doesn't support it,
            # we'll catch the error and retry without thinking_config
            use_thinking_config = False
            if thinking_mode and wire_model not in GEMINI_4_TEXT_MODELS:
                try:
                    # Check if GenerationConfig supports thinking_config
                    import inspect

                    gen_config_params = inspect.signature(
                        genai.types.GenerationConfig
                    ).parameters
                    if "thinking_config" in gen_config_params:
                        generation_config_kwargs["thinking_config"] = {
                            "thinking_budget": _GEMINI_THINKING_BUDGET,
                            # thought part を受け取ってthinkingイベントとして配信する。
                            # 非対応SDK/サーバーでは後段で自動的に除外される。
                            "include_thoughts": True,
                        }
                        use_thinking_config = True
                        print(
                            f"[GeminiLLMClient] Thinking mode enabled with budget: {_GEMINI_THINKING_BUDGET} tokens"
                        )
                    else:
                        print(
                            f"[GeminiLLMClient] Model doesn't support thinking_config, using standard mode with lower temperature"
                        )
                except Exception as e:
                    print(
                        f"[GeminiLLMClient] thinking_config check failed, using standard mode: {e}"
                    )

            if wire_model in GEMINI_4_TEXT_MODELS:
                generation_config_kwargs = _gemini4_generation_kwargs(
                    wire_model, self._chat_max_output_tokens(max_tokens)
                )
                generation_config, uses_thought_parts = generation_config_kwargs, False
            else:
                generation_config, uses_thought_parts = _gemini_generation_config(generation_config_kwargs)

            # モデルルーティング: 有効なら動的モデル選択
            effective_tools = self._get_effective_gemini_tools()
            if suppress_automatic_context:
                self._cache_key = None
            else:
                self._cache_key = project_prompt_cache_key(
                    user_id=self._get_session_user_id(),
                    session_id=self.current_session_id,
                    project_id=(
                        self.current_project_id or get_turn_context().project_id
                    ),
                    character=self.character_name,
                    model=effective_model_name,
                    system_prompt=(
                        self._current_effective_system_prompt or self.system_prompt
                    ),
                    tool_schemas=_gemini_tool_schema_payloads(effective_tools),
                    provider="gemini",
                    stable_context=getattr(
                        self, "_current_prompt_stable_context", []
                    ),
                    context_revision=getattr(
                        self, "_current_project_cache_revision", ""
                    ),
                    branch_fingerprint=str(
                        getattr(self, "current_edit_message_id", None)
                        or "default-branch"
                    ),
                    summary_version=int(
                        getattr(self.history_manager, "summary_version", 0) or 0
                    ),
                    server_instance=str(
                        self.session_metadata.get("server_instance")
                        or "default-instance"
                    ),
                )
            if routed_model and routed_model != self.model_name:
                print(
                    f"[GeminiLLMClient] モデルルーティング: {self.model_name} → {routed_model}"
                )
                routed_genai_model = self._model_for_effective_tools(
                    effective_tools,
                    model_name=routed_model,
                    force_isolated=True,
                )
                chat = routed_genai_model.start_chat(history=context[:-1])
            elif is_review_generation(self):
                purpose_model = self._model_for_effective_tools(
                    effective_tools,
                    force_isolated=True,
                )
                chat = purpose_model.start_chat(history=context[:-1])
            else:
                # 未ロード pack を除いた宣言でモデルを組み直す。絞り込みが
                # 発生しない場合は既定モデル（self.model）がそのまま返る。
                chat = self._model_for_effective_tools(
                    effective_tools
                ).start_chat(
                    history=context[:-1]
                )  # All except last message

            # Ordinary turns retain the historical five-round cap.  An
            # approved plan gets a separate budget snapshot once execution is
            # observed: already-consumed provider rounds, the actions still
            # pending at the server cursor, and one mandatory no-tools final
            # synthesis round.  Recomputing from the full plan on every loop
            # would lose pre-approval rounds and can truncate a valid plan.
            max_tool_calls = 5
            approved_round_budget: int | None = None
            tool_call_count = 0

            # Build the message content - handle multimodal input
            message_parts = []

            # Add images if provided.  The raw attachment is carried as an
            # auxiliary privacy payload into ``_send_message_with_deadline``;
            # that method executes the provider call only after the gateway
            # has reviewed the exact request (including media policy).
            for image_item in normalize_image_payloads(image_data):
                from google.generativeai import protos

                try:
                    mime_type, image_bytes = data_url_to_bytes(image_item["data"])
                    mime_type = image_item.get("mimeType") or mime_type or "image/jpeg"
                    image_part = protos.Part(
                        inline_data=protos.Blob(mime_type=mime_type, data=image_bytes)
                    )
                    message_parts.append(image_part)
                    print(
                        f"[GeminiLLMClient] 画像添付あり: {image_item.get('name', 'unknown')} ({mime_type}, {len(image_bytes)} bytes)"
                    )
                except Exception as img_error:
                    print(f"[GeminiLLMClient] 画像処理エラー: {img_error}")
                    import traceback

                    traceback.print_exc()

            # Add text if provided
            if user_input:
                message_parts.append(model_user_input)

            # Use the original context[-1]["parts"] or the new multimodal parts
            latest_message = message_parts if message_parts else context[-1]["parts"]

            # Accumulate all tool results across iterations for duplicate detection fallback
            all_tool_results = []

            while tool_call_count < max_tool_calls:
                # Replay durable receipts before asking Gemini to propose the
                # next action.  This is the crash/reconnect path: a receipt is
                # authoritative and must advance the server cursor without a
                # second side effect.
                replay_parts = []
                approved_directive = (
                    None
                    if suppress_automatic_context
                    else self._approved_action_directive()
                )
                while approved_directive is not None:
                    try:
                        existing_receipt = self._approved_action_receipt(
                            approved_directive
                        )
                    except Exception as exc:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_receipt_unavailable",
                            detail=str(exc),
                        )
                        raise AssertionError("unreachable")
                    if existing_receipt is None:
                        break
                    try:
                        if not isinstance(existing_receipt, Mapping):
                            raise ValueError("receipt must be an object")
                        receipt_call_id = str(
                            existing_receipt.get("tool_call_id") or ""
                        ).strip()
                        receipt_tool_name = str(
                            existing_receipt.get("tool_name") or ""
                        ).strip()
                        if receipt_call_id != approved_directive.call_id:
                            raise ValueError("receipt tool_call_id mismatch")
                        if receipt_tool_name != approved_directive.tool:
                            raise ValueError("receipt tool_name mismatch")
                        if existing_receipt.get("success") is not True:
                            raise ValueError("receipt success is not true")
                        receipt_arguments_value = existing_receipt.get("arguments")
                        if receipt_arguments_value is None:
                            receipt_arguments_value = {}
                        _plain_json_object(receipt_arguments_value)
                        receipt_output_value = existing_receipt.get("result")
                        if not isinstance(receipt_output_value, str):
                            raise ValueError("receipt result must be a string")
                        receipt_output = receipt_output_value
                    except Exception as exc:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_receipt_mismatch",
                            detail=str(exc),
                        )
                        raise AssertionError("unreachable")
                    protected_receipt_arguments, protected_receipt_output = (
                        self._protect_approved_action_replay(
                            approved_directive,
                            receipt_output,
                        )
                    )
                    response_part = self._function_response_part(
                        approved_directive.tool,
                        protected_receipt_output,
                    )
                    # Gemini history must retain durable receipts as strict
                    # model FunctionCall / user FunctionResponse pairs.  The
                    # final user response is held for ``latest_message`` below
                    # because ChatSession appends that wire message itself.
                    history = getattr(chat, "history", None)
                    if not isinstance(history, list):
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_receipt_mismatch",
                            detail="Gemini chat history is unavailable",
                        )
                        raise AssertionError("unreachable")
                    try:
                        history.append(
                            genai.protos.Content(
                                role="model",
                                parts=[
                                    self._synthetic_function_call_part(
                                        approved_directive.tool,
                                        protected_receipt_arguments,
                                    )
                                ],
                            )
                        )
                    except Exception as exc:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_receipt_mismatch",
                            detail=f"Gemini receipt replay history append failed: {exc}",
                        )
                        raise AssertionError("unreachable")
                    replay_parts.append(response_part)
                    all_tool_results.append(protected_receipt_output)
                    self._accept_approved_action_receipt(
                        approved_directive,
                        existing_receipt,
                    )
                    next_directive = (
                        None
                        if suppress_automatic_context
                        else self._approved_action_directive()
                    )
                    if next_directive is not None:
                        # Keep every completed receipt except the final one as
                        # a fully materialized model/user pair.  The final
                        # FunctionResponse is sent as ``latest_message`` below
                        # so ChatSession adds it exactly once to the wire
                        # sequence (avoiding a user/user duplicate).
                        history.append(
                            genai.protos.Content(
                                role="user",
                                parts=[response_part],
                            )
                        )
                    approved_directive = next_directive
                if replay_parts:
                    latest_message = [replay_parts[-1]]
                planning_state = (
                    None
                    if suppress_automatic_context
                    else self._current_planning_state()
                )
                if (
                    approved_round_budget is None
                    and planning_state is not None
                    and getattr(planning_state, "plan", None)
                    and str(getattr(planning_state, "phase", ""))
                    in {"executing", "PlanningRunPhase.EXECUTING"}
                ):
                    try:
                        approved_round_budget = self._approved_action_budget(
                            planning_state,
                            tool_call_count,
                        )
                    except Exception as exc:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_receipt_mismatch",
                            detail=f"approved plan budget unavailable: {exc}",
                        )
                        raise AssertionError("unreachable")
                if approved_round_budget is not None:
                    max_tool_calls = approved_round_budget
                completed_final_round = bool(
                    planning_state is not None
                    and str(getattr(planning_state, "phase", ""))
                    in {"completed", "PlanningRunPhase.COMPLETED"}
                )
                if approved_directive is not None:
                    # Approved execution is a phase boundary.  The initial
                    # exposure snapshot may have been built while the run
                    # was still planning (and therefore intentionally hides
                    # mutation declarations).  Re-resolve the provider
                    # exposure for each server-owned action, then narrow that
                    # fresh snapshot to the one exact directive declaration.
                    # Never consult the raw registry or auto-load a pack here;
                    # the provider-neutral exposure layer remains the sole
                    # capability/ACL authority.
                    try:
                        refreshed_effective_tools = self._get_effective_gemini_tools()
                        round_effective_tools = self._filter_gemini_tools(
                            refreshed_effective_tools,
                            approved_directive.tool,
                        )
                        declaration_count = sum(
                            len(
                                list(
                                    getattr(tool, "function_declarations", [])
                                    or []
                                )
                            )
                            for tool in round_effective_tools
                        )
                    except Exception as exc:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_tool_unavailable",
                            detail=f"approved action tool exposure failed: {exc}",
                        )
                        raise AssertionError("unreachable")
                    if declaration_count != 1:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_tool_unavailable",
                            detail=(
                                "approved action requires exactly one exposed "
                                f"declaration; found {declaration_count}"
                            ),
                        )
                        raise AssertionError("unreachable")
                    round_tool_config = self._gemini_tool_config(
                        mode="ANY",
                        allowed_function_names=[approved_directive.tool],
                    )
                elif completed_final_round:
                    # ``tools=[]`` and ``NONE`` are explicit: model defaults
                    # must not re-open mutation capability after completion.
                    round_effective_tools = []
                    round_tool_config = self._gemini_tool_config(mode="NONE")
                else:
                    round_effective_tools = effective_tools
                    round_tool_config = None
                # Match the shared timing event consumed by the run event recorder.
                timing_started = time.monotonic()
                timing_data = {
                    "stage": "generation", "model": routed_model or self.model_name,
                    "round": tool_call_count, "request_id": uuid.uuid4().hex,
                    "tool_count": sum(len(getattr(tool, "function_declarations", None) or [])
                                      for tool in round_effective_tools),
                }
                if turn_event_emitter is not None:
                    turn_event_emitter("llm_timing", {**timing_data, "phase": "start"})
                # Send the latest message
                try:
                    self._capture_context_request(
                        history=list(getattr(chat, "history", None) or context[:-1]),
                        latest_message=latest_message,
                        tools=round_effective_tools,
                        response_tokens=generation_config_kwargs.get("max_output_tokens"),
                        request_kind=(
                            "initial_generation"
                            if tool_call_count == 0
                            else "tool_follow_up"
                        ),
                        model_name=routed_model or self.model_name,
                    )
                    try:
                        response = self._send_message_with_deadline(
                            chat,
                            latest_message,
                            generation_config=generation_config,
                            tools=round_effective_tools,
                            tool_config=round_tool_config,
                            privacy_payload=image_data if tool_call_count == 0 else None,
                        )
                    except Exception as send_error:
                        if isinstance(send_error, AgentRunBudgetStop):
                            raise
                        if approved_directive is not None:
                            # A pending approved action has no safe provider
                            # fallback.  Transport failure must terminalize the
                            # planning run instead of returning a normal answer
                            # (or retrying with a potentially divergent
                            # request).
                            self._fail_approved_action(
                                approved_directive,
                                reason="approved_action_transport_failed",
                                detail=str(send_error),
                            )
                            raise AssertionError("unreachable")
                        if not uses_thought_parts:
                            raise
                        # include_thoughts を受け付けないサーバー向けに1度だけ外して再試行する。
                        print(
                            "[GeminiLLMClient] include_thoughts付きリクエストが失敗したため"
                            f"除外して再試行します: {send_error}"
                        )
                        generation_config = _gemini_generation_config_without_thoughts(
                            generation_config_kwargs
                        )
                        uses_thought_parts = False
                        response = self._send_message_with_deadline(
                            chat,
                            latest_message,
                            generation_config=generation_config,
                            tools=round_effective_tools,
                            tool_config=round_tool_config,
                            privacy_payload=image_data if tool_call_count == 0 else None,
                        )
                    self._reconcile_context_usage(response)
                    self._record_gemini_usage(
                        response,
                        model_name=routed_model or self.model_name,
                        request_type=(
                            "chat" if tool_call_count == 0 else "tool"
                        ),
                        is_streaming=bool(stream),
                    )
                    if turn_event_emitter is not None:
                        turn_event_emitter("llm_timing", {
                            **timing_data, "phase": "end",
                            "elapsed_ms": max(0, round((time.monotonic() - timing_started) * 1000)),
                        })
                except GenerationInterrupted:
                    raise
                except PlanningInteractionTerminated:
                    # ``fail_approved_action`` raises this control-flow
                    # signal.  Keep it outside the provider fallback handler
                    # so a pending action can never be reported as success.
                    raise
                except Exception as e:
                    if turn_event_emitter is not None:
                        turn_event_emitter("llm_timing", {
                            **timing_data, "phase": "error", "error_code": type(e).__name__,
                            "elapsed_ms": max(0, round((time.monotonic() - timing_started) * 1000)),
                        })
                    print(f"[GeminiLLMClient] Gemini API呼び出しエラー: {e}")
                    if approved_directive is not None:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_transport_failed",
                            detail=str(e),
                        )
                        raise AssertionError("unreachable")
                    if suppress_automatic_context:
                        # A generic fallback is not Guide-grounded.  Surface
                        # the transport failure to the outer Help boundary so
                        # it can return the deterministic unavailable message.
                        raise
                    # edition:personal begin free-team
                    if self.config.get("free_team.propagate_errors", False):
                        try:
                            e.free_team_side_effect_started = tool_call_count > 0
                        except Exception:
                            pass
                        raise
                    # edition:personal end free-team
                    # フォールバック応答
                    fallback = self._get_fallback_response()
                    if not suppress_automatic_context:
                        self.conversation_history.append(
                            {"role": "user", "content": user_input}
                        )
                        self.conversation_history.append(
                            {"role": "assistant", "content": fallback}
                        )

                    if stream:

                        def error_generator():
                            yield fallback

                        return error_generator()
                    return fallback

                # Check if the response contains function calls - safely check candidates
                try:
                    candidates = getattr(response, "candidates", [])
                    if not candidates or len(candidates) == 0:
                        print(
                            f"[GeminiLLMClient] 警告: レスポンスにcandidatesがありません"
                        )
                        if approved_directive is not None:
                            self._fail_approved_action(
                                approved_directive,
                                reason="approved_action_no_candidates",
                            )
                            raise AssertionError("unreachable")
                        break

                    candidate = candidates[0]
                    if _gemini_hit_output_limit(candidate):
                        # The answer was cut at the output cap.  Keep the
                        # partial text, but never let it pass unnoticed.
                        logger.warning(
                            "Gemini response stopped at max_output_tokens=%s "
                            "(model=%s); the answer is truncated",
                            generation_config_kwargs.get("max_output_tokens"),
                            effective_model_name,
                        )
                    if not hasattr(candidate, "content") or not candidate.content:
                        print(f"[GeminiLLMClient] 警告: candidateにcontentがありません")
                        if approved_directive is not None:
                            self._fail_approved_action(
                                approved_directive,
                                reason="approved_action_no_content",
                            )
                            raise AssertionError("unreachable")
                        break

                    if not hasattr(candidate.content, "parts"):
                        print(f"[GeminiLLMClient] 警告: contentにpartsがありません")
                        if approved_directive is not None:
                            self._fail_approved_action(
                                approved_directive,
                                reason="approved_action_no_parts",
                            )
                            raise AssertionError("unreachable")
                        break

                    parts = candidate.content.parts
                    if parts is None:
                        print(f"[GeminiLLMClient] 警告: contentにpartsがありません")
                        if approved_directive is not None:
                            self._fail_approved_action(
                                approved_directive,
                                reason="approved_action_no_parts",
                            )
                            raise AssertionError("unreachable")
                        break
                    if not parts:
                        print(f"[GeminiLLMClient] 警告: content partsが空です")
                        if approved_directive is not None:
                            self._fail_approved_action(
                                approved_directive,
                                reason="approved_action_empty_response",
                            )
                            raise AssertionError("unreachable")
                        break
                except PlanningInteractionTerminated:
                    raise
                except Exception as e:
                    print(f"[GeminiLLMClient] レスポンス解析エラー: {e}")
                    if approved_directive is not None:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_response_invalid",
                            detail=str(e),
                        )
                        raise AssertionError("unreachable")
                    break

                # Look for function calls
                function_calls = []
                text_parts = []
                thought_parts = []

                try:
                    if isinstance(parts, (str, bytes, bytearray)):
                        raise TypeError("Gemini response parts must be a sequence")
                    for part in parts:
                        if hasattr(part, "function_call") and part.function_call:
                            function_calls.append(part.function_call)
                            continue
                        part_text = getattr(part, "text", None)
                        if not part_text:
                            continue
                        # thought part を本文へ混ぜない（include_thoughts有効時のみ発生）。
                        if _gemini_part_is_thought(part):
                            thought_parts.append(part_text)
                            continue
                        text_parts.append(part_text)
                except PlanningInteractionTerminated:
                    raise
                except Exception as e:
                    print(f"[GeminiLLMClient] レスポンスparts解析エラー: {e}")
                    if approved_directive is not None:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_response_invalid",
                            detail=str(e),
                        )
                        raise AssertionError("unreachable")

                run_budget = get_agent_run_budget(
                    self,
                    config=getattr(self, "config", None),
                )
                if run_budget is not None and run_budget.failure is not None:
                    if function_calls:
                        run_budget.count_unexecuted_tool_calls(
                            len(function_calls)
                        )
                    failure = budget_failure_generation_failure(run_budget.failure)
                    self._last_generation_failure = failure
                    return failure.user_message if failure else ""

                budget_calls_precounted = False
                if (
                    (approved_directive is not None or completed_final_round)
                    and function_calls
                ):
                    budget_calls_precounted = True
                    for function_call_index, _func_call in enumerate(function_calls):
                        budget_failure = self._record_gemini_tool_intake(
                            remaining_in_batch=(
                                len(function_calls) - function_call_index - 1
                            )
                        )
                        if budget_failure is not None:
                            return budget_failure.user_message

                # A completed plan has no remaining approved action.  Even if
                # Gemini violates the explicit NONE/tool-less request and
                # returns a stale or malicious function call, terminalize the
                # plan before any ordinary tool/router or human-interaction
                # path can observe it.
                if completed_final_round and function_calls:
                    self._fail_completed_plan_provider_call(function_calls)

                if approved_directive is not None and not function_calls and not text_parts:
                    self._fail_approved_action(
                        approved_directive,
                        reason="approved_action_empty_response",
                    )
                    raise AssertionError("unreachable")

                # 中間・最終どちらのラウンドでも思考はそのまま配信する。
                for thought_text in thought_parts:
                    emit_thinking(
                        turn_event_emitter,
                        thought_text,
                        round_index=tool_call_count,
                    )

                if approved_directive is not None:
                    # The server-owned cursor requires exactly one function
                    # call from the one declaration exposed for this round.
                    # Reject malformed/plain/multi-call responses before any
                    # mutation can reach the router.
                    if not function_calls:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_plain_final_rejected",
                        )
                        raise AssertionError("unreachable")
                    if len(function_calls) != 1:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_multiple_calls_rejected",
                        )
                        raise AssertionError("unreachable")
                    try:
                        candidate_name = str(
                            getattr(function_calls[0], "name", "") or ""
                        ).strip()
                    except Exception as exc:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_response_invalid",
                            detail=str(exc),
                        )
                        raise AssertionError("unreachable")
                    if candidate_name != approved_directive.tool:
                        self._fail_approved_action(
                            approved_directive,
                            reason="approved_action_wrong_tool",
                            detail=candidate_name,
                        )
                        raise AssertionError("unreachable")

                if function_calls:
                    # ツール呼び出しを伴うラウンドの通常テキストは途中経過として配信する。
                    # 最終回答は既存の最終出力経路に任せ、ここでは発行しない。
                    emit_assistant_text(
                        turn_event_emitter,
                        "".join(text_parts),
                        round_index=tool_call_count,
                    )
                    # Execute function calls
                    tool_call_count += 1
                    function_results = []
                    results_text = []

                    # Initialize generated images list for this turn
                    generated_image_tags = []

                    for function_call_index, func_call in enumerate(function_calls):
                        if not budget_calls_precounted:
                            budget_failure = self._record_gemini_tool_intake(
                                remaining_in_batch=(
                                    len(function_calls) - function_call_index - 1
                                )
                            )
                            if budget_failure is not None:
                                return budget_failure.user_message
                        if approved_directive is not None:
                            try:
                                function_name = str(
                                    getattr(func_call, "name", "") or ""
                                ).strip()
                                proposed_arguments = _plain_json_object(
                                    getattr(func_call, "args", None) or {}
                                )
                                proposed_arguments = _plain_json_object(
                                    self._privacy_gateway.restore_tool_arguments(
                                        proposed_arguments,
                                        tool_name=function_name,
                                    )
                                )
                            except Exception as exc:
                                self._fail_approved_action(
                                    approved_directive,
                                    reason="approved_action_arguments_invalid",
                                    detail=str(exc),
                                )
                                raise AssertionError("unreachable")
                            try:
                                arguments = self._approved_action_call(
                                    approved_directive,
                                    tool_name=function_name,
                                    arguments=proposed_arguments,
                                )
                            except PlanningInteractionTerminated:
                                raise
                            except Exception as exc:
                                self._fail_approved_action(
                                    approved_directive,
                                    reason="approved_action_arguments_invalid",
                                    detail=str(exc),
                                )
                                raise AssertionError("unreachable")
                            operation_id = approved_directive.call_id
                            emit_tool_start(
                                turn_event_emitter,
                                tool=function_name,
                                arguments=arguments,
                                operation_id=operation_id,
                            )
                            try:
                                unified_result = self._execute_tool_result(
                                    function_name,
                                    arguments,
                                    call_id=operation_id,
                                )
                            except PlanningInteractionTerminated:
                                raise
                            except Exception as exc:
                                self._fail_approved_action(
                                    approved_directive,
                                    reason="approved_action_tool_failed",
                                    detail=str(exc),
                                )
                                raise AssertionError("unreachable")
                            result_text = str(unified_result.model_output)
                            if run_budget is not None:
                                run_budget.record_tool_outcome(
                                    function_name,
                                    bool(unified_result.success),
                                    result=unified_result,
                                )
                            try:
                                protected_result = self._privacy_gateway.protect_sync(
                                    result_text,
                                    provider="gemini",
                                    source_kind="tool_result",
                                )
                                protected_payload = protected_result.payload
                                if not isinstance(protected_payload, str):
                                    raise ValueError(
                                        "protected approved tool result must be a string"
                                    )
                                result_text = protected_payload
                            except Exception as exc:
                                self._fail_approved_action(
                                    approved_directive,
                                    reason="approved_action_privacy_protection_failed",
                                    detail=str(exc),
                                )
                                raise AssertionError("unreachable")
                            emit_tool_end(
                                turn_event_emitter,
                                tool=function_name,
                                arguments=arguments,
                                output=result_text,
                                error=(
                                    unified_result.error
                                    if not unified_result.success
                                    else ""
                                ),
                                operation_id=operation_id,
                            )
                            results_text.append(result_text)
                            all_tool_results.append(result_text)
                            function_results.append(
                                {
                                    "function_response": {
                                        "name": function_name,
                                        "response": {"result": result_text},
                                    }
                                }
                            )
                            # Persist the receipt and advance the server cursor
                            # only after the tool result is known.  The helper
                            # reuses an existing receipt if a crash/replay
                            # raced this execution.
                            try:
                                self._persist_approved_action_result(
                                    approved_directive,
                                    arguments=arguments,
                                    result=result_text,
                                    success=bool(unified_result.success),
                                )
                            except PlanningInteractionTerminated:
                                raise
                            except Exception as exc:
                                self._fail_approved_action(
                                    approved_directive,
                                    reason="approved_action_receipt_unavailable",
                                    detail=str(exc),
                                )
                                raise AssertionError("unreachable")
                            continue

                        function_name, result, executed = (
                            self._execute_gemini_function_call(
                                func_call,
                                event_emitter=turn_event_emitter,
                                run_budget=run_budget,
                            )
                        )
                        if executed is None:
                            # Duplicate call: send the notice back instead of
                            # re-running the tool, so the model uses the
                            # earlier result.
                            results_text.append(result)
                            function_results.append(
                                {
                                    "function_response": {
                                        "name": function_name,
                                        "response": {"result": result},
                                    }
                                }
                            )
                            continue
                        results_text.append(result)
                        all_tool_results.append(result)  # Accumulate across iterations

                        # Track generated images content
                        if function_name == "generate_image":
                            # result is [GENERATED_IMAGE:path]
                            generated_image_tags.append(result)

                        # Prepare function response
                        function_results.append(
                            {
                                "function_response": {
                                    "name": function_name,
                                    "response": {"result": result},
                                }
                            }
                        )

                        # A provider batch is only a proposal.  If the first
                        # call obtains approval, defer every later call in that
                        # same batch until the next server-controlled round;
                        # never let a stale provider batch perform mutations.
                        if (
                            function_name == "submit_plan_for_approval"
                            and (
                                state_after_approval := (
                                    None
                                    if suppress_automatic_context
                                    else self._current_planning_state()
                                )
                            )
                            is not None
                            and str(
                                getattr(state_after_approval, "phase", "")
                            )
                            in {"executing", "PlanningRunPhase.EXECUTING"}
                        ):
                            if run_budget is not None:
                                run_budget.count_unexecuted_tool_calls(
                                    len(function_calls) - function_call_index - 1
                                )
                            for skipped in function_calls[function_call_index + 1 :]:
                                skipped_name = str(
                                    getattr(skipped, "name", "") or ""
                                ).strip()
                                skipped_result = (
                                    "Not executed: approved actions start on the next "
                                    "server-controlled round."
                                )
                                function_results.append(
                                    {
                                        "function_response": {
                                            "name": skipped_name,
                                            "response": {"result": skipped_result},
                                        }
                                    }
                                )
                            break

                    # Approval may have been granted in the last legacy-cap
                    # round (for example, round five).  Extend the loop before
                    # its ``while`` condition is evaluated so the server-owned
                    # actions and mandatory final round still run.
                    if approved_round_budget is None:
                        state_after_batch = (
                            None
                            if suppress_automatic_context
                            else self._current_planning_state()
                        )
                        if (
                            state_after_batch is not None
                            and getattr(state_after_batch, "plan", None)
                            and str(getattr(state_after_batch, "phase", ""))
                            in {"executing", "PlanningRunPhase.EXECUTING"}
                        ):
                            try:
                                approved_round_budget = self._approved_action_budget(
                                    state_after_batch,
                                    tool_call_count,
                                )
                            except Exception as exc:
                                self._fail_approved_action(
                                    self._approved_action_directive(),
                                    reason="approved_action_receipt_mismatch",
                                    detail=f"approved plan budget unavailable: {exc}",
                                )
                                raise AssertionError("unreachable")
                            max_tool_calls = approved_round_budget

                    # Clear recent calls after successful non-duplicate execution
                    if tool_call_count >= max_tool_calls:
                        self._recent_tool_calls = []

                    # For queue operations, return immediately.
                    if (
                        len(function_calls) == 1
                        and user_input
                        and ("キューに" in user_input or "追加" in user_input)
                    ):
                        # ... (existing queue logic)
                        self._recent_tool_calls = []
                        return results_text[0]

                    # Send function results back to the model for multiple or complex calls
                    if function_results:
                        # Build proper FunctionResponse parts for Gemini API
                        # Using genai.protos.Part with FunctionResponse for correct format
                        function_response_parts = []
                        for fr in function_results:
                            func_resp = fr.get("function_response", {})
                            func_name = func_resp.get("name", "")
                            func_result = func_resp.get("response", {})
                            # Create FunctionResponse part using protos
                            function_response_parts.append(
                                genai.protos.Part(
                                    function_response=genai.protos.FunctionResponse(
                                        name=func_name, response=func_result
                                    )
                                )
                            )

                        # Update latest_message to send function results back to the model
                        # This is critical - without this, the loop would re-send the original user message
                        latest_message = function_response_parts
                        continue

                # If we have text response, return it
                if text_parts:
                    response_text = "".join(text_parts)

                    # Sanitize hallucinated placeholders
                    import re

                    response_text = re.sub(
                        r"\{get_generated_image_html\(.*?\)\}", "", response_text
                    ).strip()

                    # Append any generated image tags to the final response
                    if "generated_image_tags" in locals() and generated_image_tags:
                        response_text += "\n" + "\n".join(generated_image_tags)

                    if not completed_final_round and not suppress_automatic_context:
                        response_text = self._run_agentic_completion_from_valid_response(
                            context=self._render_gemini_context_for_review(
                                context,
                                latest_message,
                            ),
                            user_input=user_input,
                            initial_response=response_text,
                            generation_config=generation_config,
                            is_streaming=bool(stream),
                            event_emitter=turn_event_emitter,
                            initial_stopped_reason="final",
                        )
                    response_text = str(
                        self._privacy_gateway.restore_aliases(response_text)
                    )
                    if not suppress_automatic_context:
                        response_text = persona().schedule_response_media(
                            self,
                            response_text,
                            stream_callback=stream_callback,
                        )

                    # Add to history (under lock to prevent interleaving with concurrent requests)
                    if not suppress_automatic_context:
                        with self._history_lock:
                            self.conversation_history.append(
                                {"role": "user", "content": user_input}
                            )
                            self.conversation_history.append(
                                {"role": "assistant", "content": response_text}
                            )

                    # Save assistant response to memory
                    if (
                        not suppress_automatic_context
                        and self.memory_manager
                        and self._memory_enabled
                        and not external_persistence
                    ):
                        try:
                            if session_id:
                                # Manifest generation must observe this completed turn,
                                # not whichever turn the memory loop executes under later.
                                assistant_metadata = self._get_memory_metadata()
                                self._safe_memory_operation(
                                    self._save_assistant_message_to_session,
                                    response_text,
                                    session_id,
                                    assistant_metadata,
                                    fire_and_forget=True,
                                )
                            # Note: Skip saving if no session_id to avoid project_id=None sessions
                        except Exception as e:
                            print(
                                f"[GeminiLLMClient] Failed to save assistant message to memory: {e}"
                            )

                    # Semantic memory processing now handled by ResponseHandler

                    print(
                        f"[GeminiLLMClient] 応答生成 (ツール呼び出し{tool_call_count}回): {len(response_text)}文字"
                    )

                    if stream:

                        def response_generator():
                            yield response_text

                        return response_generator()
                    return response_text

                # If no function calls and no text, break
                break

            # If we exhausted max_tool_calls but have tool results, try to get a final response
            if (
                tool_call_count >= max_tool_calls
                and all_tool_results
                and not completed_final_round
            ):
                print(
                    f"[GeminiLLMClient] ツール呼び出し上限({max_tool_calls})に達しました。最終応答を生成します..."
                )
                try:
                    # Send a prompt asking for final response based on all the tool results
                    final_prompt = "上記のツール実行結果を使って、ユーザーの質問に対する回答を生成してください。"
                    self._capture_context_request(
                        history=list(getattr(chat, "history", None) or context[:-1]),
                        latest_message=final_prompt,
                        tools=effective_tools,
                        response_tokens=generation_config_kwargs.get("max_output_tokens"),
                        request_kind="tool_limit_finalization",
                        model_name=routed_model or self.model_name,
                    )
                    final_response = self._send_message_with_deadline(
                        chat,
                        final_prompt, generation_config=generation_config
                    )
                    self._reconcile_context_usage(final_response)
                    self._record_gemini_usage(
                        final_response,
                        model_name=routed_model or self.model_name,
                        request_type="tool",
                        is_streaming=bool(stream),
                    )

                    if (
                        final_response.candidates
                        and final_response.candidates[0].content.parts
                    ):
                        for part in final_response.candidates[0].content.parts:
                            if _gemini_part_is_thought(part):
                                emit_thinking(
                                    turn_event_emitter,
                                    getattr(part, "text", ""),
                                    round_index=tool_call_count,
                                )
                                continue
                            if hasattr(part, "text") and part.text:
                                response_text = part.text
                                if not suppress_automatic_context:
                                    response_text = (
                                        self._run_agentic_completion_from_valid_response(
                                            context=(
                                                self._render_gemini_context_for_review(
                                                    context,
                                                    latest_message,
                                                )
                                            ),
                                            user_input=user_input,
                                            initial_response=response_text,
                                            generation_config=generation_config,
                                            is_streaming=bool(stream),
                                            event_emitter=turn_event_emitter,
                                        )
                                    )
                                response_text = str(
                                    self._privacy_gateway.restore_aliases(response_text)
                                )
                                if not suppress_automatic_context:
                                    response_text = persona().schedule_response_media(
                                        self,
                                        response_text,
                                        stream_callback=stream_callback,
                                    )
                                if not suppress_automatic_context:
                                    with self._history_lock:
                                        self.conversation_history.append(
                                            {"role": "user", "content": user_input}
                                        )
                                        self.conversation_history.append(
                                            {"role": "assistant", "content": response_text}
                                        )
                                print(
                                    f"[GeminiLLMClient] 最終応答生成: {len(response_text)}文字"
                                )

                                if stream:

                                    def response_generator():
                                        yield response_text

                                    return response_generator()
                                return response_text
                except Exception as e:
                    print(f"[GeminiLLMClient] 最終応答生成エラー: {e}")
                    # edition:personal begin free-team
                    if self.config.get("free_team.propagate_errors", False):
                        raise
                    # edition:personal end free-team

            # Fallback if no valid response
            if suppress_automatic_context:
                raise RuntimeError("Gemini returned no valid Help response")
            # edition:personal begin free-team
            if self.config.get("free_team.propagate_errors", False):
                raise RuntimeError("Gemini returned no valid response")
            # edition:personal end free-team
            fallback = self._get_fallback_response()
            if not suppress_automatic_context:
                with self._history_lock:
                    self.conversation_history.append(
                        {"role": "user", "content": user_input}
                    )
                    self.conversation_history.append(
                        {"role": "assistant", "content": fallback}
                    )

            if stream:

                def fallback_generator():
                    yield fallback

                return fallback_generator()
            return fallback

        except AgentRunBudgetStop as exc:
            failure = budget_failure_generation_failure(exc.failure)
            self._last_generation_failure = failure
            if stream:
                failure_message = (
                    failure.user_message if failure else exc.failure.code
                )

                def budget_failure_generator():
                    yield failure_message

                return budget_failure_generator()
            return failure.user_message if failure else exc.failure.code
        except PlanningInteractionTerminated:
            # Keep planning control-flow visible to the terminal response
            # handler instead of converting it into a normal fallback answer.
            raise
        except Exception as e:
            print(f"[GeminiLLMClient] エラー: {e}")
            import traceback

            traceback.print_exc()
            if suppress_automatic_context:
                # Do not fabricate a character fallback for a Guide-only turn.
                raise
            # edition:personal begin free-team
            if self.config.get("free_team.propagate_errors", False):
                raise
            # edition:personal end free-team

            fallback = self._get_fallback_response()

            # Add to history even on error, except for isolated controller
            # turns whose provider context must never leak into normal chat.
            if not suppress_automatic_context:
                with self._history_lock:
                    self.conversation_history.append(
                        {"role": "user", "content": user_input}
                    )
                    self.conversation_history.append(
                        {"role": "assistant", "content": fallback}
                    )

            if stream:

                def error_generator():
                    yield fallback

                return error_generator()
            return fallback
        finally:
            if suppress_automatic_context and isolated_history_snapshot is not None:
                saved_history, saved_loaded_session_id = isolated_history_snapshot
                with self._history_lock:
                    try:
                        self.conversation_history = copy.deepcopy(saved_history)
                    except Exception:
                        self.conversation_history = list(saved_history or [])
                    self._loaded_session_id = saved_loaded_session_id
            reset_current_generation_policy(generation_policy_token)
            reset_current_user_input(tool_policy_token)
            if project_token is not None:
                reset_runtime_project_context(project_token)
            capture_context_manifest_before_context_clear(self)
            self._current_context_bundle = None
            self._current_prompt_stable_context = []
            self._current_prompt_dynamic_context = []
            self._current_project_cache_revision = ""
            self._current_effective_system_prompt = ""
            if isolated_privacy_gateway_active:
                self._privacy_gateway = isolated_privacy_gateway_previous

    def _get_fallback_response(self) -> str:
        """Get fallback response for errors"""
        if self.config and str(self.character_name or "").strip():
            try:
                character_config = self.config.get_character_config(self.character_name)
                personality = character_config.get("personality", {})
                return personality.get(
                    "fallbackReply",
                    "すみません、うまく聞き取れませんでした。もう一度お話しください。",
                )
            except FileNotFoundError:
                pass
        return "すみません、うまく聞き取れませんでした。もう一度お話しください。"

    def _run_memory_loop(self):
        """Run the persistent memory event loop in a background thread"""
        asyncio.set_event_loop(self._memory_loop)
        self._memory_loop.run_forever()

    def _safe_memory_operation(
        self, operation_func, *args, timeout=30, fire_and_forget=False
    ):
        """Execute async memory operations on the persistent memory event loop

        Args:
            operation_func: Async function to execute
            *args: Arguments to pass to the function
            timeout: Timeout in seconds for blocking calls
            fire_and_forget: If True, submit and return immediately without waiting
        """
        if not self._memory_loop or not self._memory_loop.is_running():
            print("[GeminiLLMClient] Memory loop not available")
            return None

        future = asyncio.run_coroutine_threadsafe(
            operation_func(*args), self._memory_loop
        )

        if fire_and_forget:

            def _on_done(f):
                try:
                    exc = f.exception()
                except asyncio.CancelledError:
                    return
                if exc:
                    print(f"[GeminiLLMClient] Background memory op failed: {exc}")

            future.add_done_callback(_on_done)
            return None

        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            print(f"[GeminiLLMClient] Memory operation timed out")
            return None
        except Exception as e:
            print(f"[GeminiLLMClient] Memory operation failed: {e}")
            return None

    async def _save_user_message_to_memory(self, user_input: str):
        """Save user message to memory asynchronously

        Args:
            user_input: User input text
        """
        if not self.memory_manager.is_initialized():
            await self.memory_manager.initialize()

        await self.memory_manager.add_message(
            user_id=self._get_session_user_id(),
            character_name=self.character_name,
            role="user",
            content=user_input,
            metadata=self._get_memory_metadata(),
            llm_client=self,
        )

    async def _save_assistant_message_to_memory(self, response_text: str):
        """Save assistant message to memory asynchronously

        Args:
            response_text: Assistant response text
        """
        if not self.memory_manager.is_initialized():
            await self.memory_manager.initialize()

        await self.memory_manager.add_message(
            user_id=self._get_session_user_id(),
            character_name=self.character_name,
            role="assistant",
            content=response_text,
            metadata=self._get_memory_metadata(),
            llm_client=self,
        )

    async def _load_session_history(self, session_id: str) -> List[Dict[str, str]]:
        """Load conversation history from a specific session

        Args:
            session_id: Session ID to load history from

        Returns:
            List of message dicts with role and content
        """
        if not self.memory_manager.is_initialized():
            await self.memory_manager.initialize()

        try:
            from ..services.privacy_masking_projection import (
                is_privacy_masking_source,
            )

            messages = await self.memory_manager.repository.get_session_messages(
                session_id
            )

            # Convert to conversation_history format
            history = []
            for msg in messages:
                # The raw user row for a masking turn is retained for audit/UI,
                # but it is never valid provider prompt context.  Keep this
                # direct Gemini history loader aligned with the shared memory
                # projection used by other LLM clients.
                if is_privacy_masking_source(msg):
                    continue
                history.append(
                    {
                        "role": "user" if msg.role == "user" else "assistant",
                        "content": msg.content,
                    }
                )

            return history
        except Exception as e:
            print(f"[GeminiLLMClient] Failed to load session history: {e}")
            return []

    async def _save_user_message_to_session(
        self,
        user_input: str,
        session_id: str,
        branch_from_message_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        """Save user message to specific session

        Args:
            user_input: User input text
            session_id: Session ID to save to
        """
        if not self.memory_manager.is_initialized():
            await self.memory_manager.initialize()

        persisted_metadata = (
            dict(metadata)
            if metadata is not None
            else self._get_user_memory_metadata()
        )
        persisted_metadata.pop("context_manifest", None)
        await self.memory_manager.add_message_to_session(
            session_id=session_id,
            role="user",
            content=user_input,
            metadata=persisted_metadata,
            branch_from_message_id=branch_from_message_id,
        )

    async def _save_assistant_message_to_session(
        self,
        response_text: str,
        session_id: str,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        """Save assistant message to specific session

        Args:
            response_text: Assistant response text
            session_id: Session ID to save to
        """
        if not self.memory_manager.is_initialized():
            await self.memory_manager.initialize()

        persisted_metadata = (
            dict(metadata)
            if metadata is not None
            else self._get_memory_metadata()
        )
        await self.memory_manager.add_message_to_session(
            session_id=session_id,
            role="assistant",
            content=response_text,
            metadata=persisted_metadata,
            message_id=getattr(self, "current_assistant_message_id", None),
        )

    def _chat_max_output_tokens(
        self, requested: Optional[int], *, thinking_budget: int = 0,
    ) -> int | None:
        from .route_billing import explicit_output_limit
        config = getattr(self, "config", None)
        visible = config.get("llm.gemini.chat_max_output_tokens") if config else None
        target = config.get("runtime.target_max_output_tokens") if config else None
        guard = getattr(self, "_wire_guard", None)
        configured = visible + max(0, int(thinking_budget)) if type(visible) is int and visible > 0 else None
        return explicit_output_limit(requested, configured, target, getattr(guard, "output_limit", None))

    def _plain_text_max_output_tokens(self, max_tokens: int | None = None) -> int | None:
        from .route_billing import explicit_output_limit
        config = getattr(self, "config", None)
        configured = config.get("llm.gemini.plain_text_max_output_tokens") if config else None
        target = config.get("runtime.target_max_output_tokens") if config else None
        guard = getattr(self, "_wire_guard", None)
        return explicit_output_limit(max_tokens, configured, target, getattr(guard, "output_limit", None))

    def _generate_plain_text(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        request_type: str = "plain",
        max_tokens: int | None = None,
        image_data: Any = None,
    ) -> str:
        """Generate ephemeral text while preserving a reused Help client."""

        self._last_usage_metrics = {}
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if not suppress_automatic_context:
            return self._generate_plain_text_impl(
                prompt,
                system_prompt=system_prompt,
                request_type=request_type,
                max_tokens=max_tokens,
                image_data=image_data,
            )

        previous_gateway = getattr(self, "_privacy_gateway", None)
        previous_session_context = getattr(self, "_privacy_session_context", None)
        previous_project_metadata = getattr(self, "_privacy_project_metadata", None)
        try:
            return self._generate_plain_text_impl(
                prompt,
                # A Help provider helper must not accept a stale/custom system
                # instruction as an alternate authority.
                system_prompt=(
                    system_prompt
                    if (not plain_generation_requires_help_prompt() or (
                        getattr(get_turn_context(), "strict_project_scope", False)
                        and getattr(get_turn_context(), "job_id", None)))
                    and "aoitalk_help" not in (getattr(self, "current_command_capabilities", ()) or ())
                    else AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
                ),
                request_type=request_type,
                max_tokens=max_tokens,
                image_data=image_data,
            )
        finally:
            self._privacy_gateway = previous_gateway
            self._privacy_session_context = previous_session_context
            self._privacy_project_metadata = previous_project_metadata

    def _generate_plain_text_impl(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        request_type: str = "plain",
        max_tokens: int | None = None,
        image_data: Any = None,
    ) -> str:
        """Generate text with a fresh tool-free model and no conversation state."""
        self._refresh_plain_text_privacy_gateway()
        model_kwargs: Dict[str, Any] = {
            "model_name": self.model_name,
            "safety_settings": self._safety_settings,
        }
        if system_prompt:
            model_kwargs["system_instruction"] = system_prompt
        model = self._new_gemini_model(**model_kwargs)
        wire_model = self.model_name.removeprefix("models/")
        output_limit = self._plain_text_max_output_tokens(max_tokens)
        if wire_model in GEMINI_4_TEXT_MODELS:
            generation_config = _gemini4_generation_kwargs(wire_model, output_limit)
        else:
            generation_config, _ = _gemini_generation_config(
                {"temperature": 0.2, "candidate_count": 1,
                 **({"max_output_tokens": output_limit} if output_limit is not None else {})}
            )
        descriptor = EgressDescriptor(
            action="model.generate",
            transport="gemini.generate_content",
            destination="https://generativelanguage.googleapis.com",
            provider="gemini",
            model=str(self.model_name or ""),
        )
        run_budget = _gemini_plain_run_budget(self)
        request_started = False

        def send_plain_text_request(outbound: dict[str, Any]) -> Any:
            nonlocal request_started
            if not isinstance(outbound, dict) or "prompt" not in outbound:
                raise PrivacyError("Gemini plain-text prompt is missing")
            outbound_prompt = outbound.get("prompt")
            if not isinstance(outbound_prompt, str) or not outbound_prompt:
                raise PrivacyError("Gemini plain-text prompt is empty")
            if "generation_config" not in outbound:
                raise PrivacyError("Gemini generation config is missing")
            if run_budget is not None and not run_budget.begin_provider_request():
                failure = run_budget.failure
                if failure is not None:
                    raise AgentRunBudgetStop(failure)
            request_started = True
            from .generation_budget import record_bounded_model_request
            budget = record_bounded_model_request(outbound)
            images = [{"inline_data": {"mime_type": item.get("mimeType") or mime, "data": data}}
                      for item in outbound.get("images") or []
                      for mime, data in [data_url_to_bytes(item["data"])]]
            return model.generate_content(
                [*images, outbound_prompt] if images else outbound_prompt,
                generation_config=outbound.get("generation_config"),
                **({"request_options": {"retry": None}} if budget else {}),
            )

        try:
            response = self._privacy_gateway.execute_sync(
                {
                    "prompt": prompt or "",
                    "generation_config": generation_config,
                    **({"images": images} if (images := normalize_image_payloads(image_data)) else {}),
                },
                provider="gemini",
                descriptor=descriptor,
                sender=send_plain_text_request,
                source_kind=request_type,
                model=str(self.model_name or ""),
            )
        except AgentRunBudgetStop:
            raise
        except Exception as error:
            if request_started and run_budget is not None:
                if is_http_429_error(error):
                    run_budget.record_provider_response({"total_tokens": 0})
                else:
                    run_budget.mark_token_usage_unavailable()
            raise
        if request_started and run_budget is not None:
            run_budget.record_provider_response(self._gemini_usage_payload(response))
        self._record_gemini_usage(
            response,
            model_name=self.model_name,
            request_type=request_type,
        )
        _require_complete_gemini_plain(response, request_type=request_type)
        text = _gemini_plain_response_text(response, request_type=request_type)
        return self._privacy_gateway.restore(text)

    def _refresh_plain_text_privacy_gateway(self) -> OutboundPrivacyGateway:
        """Refresh request identity/policy before side-effect-free generation."""

        try:
            from ..services.turn_context import get_turn_context

            turn = get_turn_context()
        except Exception:
            turn = None
        suppress_automatic_context = bool(
            getattr(turn, "suppress_automatic_context", False)
        )
        inherited = get_privacy_policy_context()
        user_id = str(self._get_session_user_id() or "")
        if not user_id or user_id == "default_user":
            user_id = str(getattr(turn, "user_id", None) or user_id)
        session_id = str(
            self.current_session_id
            or getattr(turn, "session_id", None)
            or ""
        )
        if suppress_automatic_context:
            # A reused Gemini client may still carry the previous session's
            # actor.  Help's TurnContext is authoritative for this isolated
            # request, so prefer it whenever it is present.
            user_id = str(
                getattr(turn, "user_id", None)
                or self._get_session_user_id()
                or ""
            )
            session_id = str(
                getattr(turn, "session_id", None)
                or self.current_session_id
                or ""
            )
            gateway = OutboundPrivacyGateway(
                self.config,
                user_id=user_id,
                session_id=session_id,
                session_context={},
                project_metadata={},
            )
            setattr(gateway, "_aoitalk_help_isolated", True)
            self._privacy_gateway = gateway
            return gateway
        session_context = (
            dict(inherited.session_context)
            if inherited.session_context is not None
            else (
                dict(self._privacy_session_context)
                if isinstance(self._privacy_session_context, dict)
                else {}
            )
        )
        project_metadata = (
            dict(inherited.project_metadata)
            if inherited.project_metadata is not None
            else (
                dict(self._privacy_project_metadata)
                if isinstance(self._privacy_project_metadata, dict)
                else {}
            )
        )
        self._privacy_session_context = session_context
        self._privacy_project_metadata = project_metadata
        gateway = getattr(self, "_privacy_gateway", None)
        if not isinstance(gateway, OutboundPrivacyGateway) or (
            gateway.user_id != user_id or gateway.session_id != session_id
        ):
            gateway = OutboundPrivacyGateway(
                self.config,
                user_id=user_id,
                session_id=session_id,
                session_context=session_context,
                project_metadata=project_metadata,
            )
            self._privacy_gateway = gateway
        else:
            gateway.update_policy_context(
                session_context=session_context,
                project_metadata=project_metadata,
            )
        return gateway

    async def generate_plain_text_async(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        max_tokens: int | None = None,
        image_data: Any = None,
    ) -> str:
        """履歴・ツールを変更せずプレーンテキストを生成する。``image_data`` は指示に添える画像。"""
        return await asyncio.to_thread(
            self._generate_plain_text,
            prompt,
            system_prompt=system_prompt,
            request_type="plain",
            max_tokens=max_tokens,
            image_data=image_data,
        )

    async def generate_job_text_async(self, messages: list[dict[str, Any]], *, max_tokens: int | None = None) -> str:
        """Run one stateless Job turn without the chat controller's tool loop."""
        system = "\n\n".join(str(message.get("content") or "") for message in messages if message.get("role") == "system")
        history = "\n\n".join(f'{message["role"]}:\n{message.get("content") or ""}'
                              for message in messages if message.get("role") in {"user", "assistant"})
        return await self.generate_plain_text_async(history, system_prompt=system, max_tokens=max_tokens)

    async def generate_job_native_async(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]],
                                        max_tokens: int | None = None) -> dict[str, Any]:
        """Generate one Job turn with Gemini functions and replay the returned model parts."""
        import base64

        self._last_usage_metrics = {}
        gateway = self._refresh_plain_text_privacy_gateway()
        system = "\n\n".join(str(message.get("content") or "") for message in messages if message.get("role") == "system")
        contents: list[dict[str, Any]] = []

        def own_parts(content: Any) -> list[dict[str, Any]]:
            """Text, and images as they came. Their bytes are put in only at the send."""
            if not isinstance(content, list):
                return [{"text": str(content or "")}]
            found = []
            for part in content:
                url = str((part.get("image_url") or {}).get("url") or "") if part.get("type") == "image_url" else ""
                head, _, data = url.partition(";base64,")
                if data and head.startswith("data:"):
                    found.append({"image": {"mime_type": head.removeprefix("data:"), "data": data}})
                elif part.get("text"):
                    found.append({"text": str(part["text"])})
            return found or [{"text": ""}]

        pending_calls: dict[str, tuple[str, str]] = {}
        responses: dict[str, dict[str, Any]] = {}
        for message in messages:
            role = message.get("role")
            if role == "system":
                continue
            if role == "tool":
                local_id = message.get("tool_call_id")
                if not isinstance(local_id, str) or local_id not in pending_calls or local_id in responses:
                    raise ValueError("Gemini Job tool response does not match a pending call")
                name, provider_id = pending_calls[local_id]
                part = {"name": name, "response": {"result": message["content"]}}
                if provider_id:
                    part["id"] = provider_id
                responses[local_id] = {"function_response": part}
                if len(responses) == len(pending_calls):
                    # Return the complete batch in model order. Older models
                    # without IDs rely on positions even for same-name calls.
                    contents.append({"role": "user", "parts": [responses[key] for key in pending_calls]})
                    pending_calls.clear()
                    responses.clear()
                continue
            if pending_calls:
                raise ValueError("Gemini Job tool response batch is incomplete")
            if role == "assistant" and message.get("gemini_parts"):
                signed_parts = message["gemini_parts"]
                wire_calls = []
                for encoded in signed_parts:
                    call = genai.protos.Part.deserialize(base64.b64decode(encoded, validate=True)).function_call
                    if call.name:
                        wire_calls.append((call.name, getattr(call, "id", "") or ""))
                local_calls = message.get("tool_calls") or []
                provider_ids = [provider_id for _, provider_id in wire_calls if provider_id]
                if len(local_calls) != len(wire_calls) or len(set(provider_ids)) != len(provider_ids):
                    raise ValueError("Gemini Job tool response history has ambiguous call identity")
                for local_call, (name, provider_id) in zip(local_calls, wire_calls):
                    local_id = local_call.get("id")
                    if (not isinstance(local_id, str) or not local_id or local_id in pending_calls
                            or (local_call.get("function") or {}).get("name") != name):
                        raise ValueError("Gemini Job tool response history has mismatched call identity")
                    # A catalog alias may rename the local result; the provider
                    # only knows the function name in its original model part.
                    pending_calls[local_id] = (name, provider_id)
                contents.append({"role": "model", "signed_parts": signed_parts})
            else:
                contents.append({"role": "model" if role == "assistant" else "user",
                                 "parts": own_parts(message.get("content"))})
        if pending_calls:
            raise ValueError("Gemini Job tool response batch is incomplete")

        limit = self._plain_text_max_output_tokens(max_tokens)
        wire_model = self.model_name.removeprefix("models/")
        if wire_model in GEMINI_4_TEXT_MODELS:
            generation_config = _gemini4_generation_kwargs(wire_model, limit)
        else:
            generation_config, _ = _gemini_generation_config({
                **({"max_output_tokens": limit} if limit is not None else {}),
                # edition:personal begin free-team
                **({"candidate_count": 1} if getattr(self, "_wire_guard", None) is not None else {}),
                # edition:personal end free-team
            })

        def replay_identity(items):
            # A privacy policy may redact result data, but must not produce an
            # invalid replay. Never put the original values back after review.
            identity = []
            for index, item in enumerate(items):
                if "signed_parts" in item:
                    identity.append((index, item["role"], tuple(item["signed_parts"])))
                else:
                    for part_index, part in enumerate(item["parts"]):
                        response = part.get("function_response")
                        if response is not None:
                            identity.append((index, item["role"], part_index, response.get("name"), response.get("id")))
            return identity

        original_identity = replay_identity(contents)

        async def send(outbound):
            if replay_identity(outbound["contents"]) != original_identity:
                raise PrivacyError("Gemini Job tool response identity changed during egress review")
            declarations = [FunctionDeclaration(**item) for item in outbound["tools"]]
            model = self._new_gemini_model(model_name=self.model_name, safety_settings=self._safety_settings,
                                          system_instruction=outbound["system"] or None,
                                          tools=[Tool(function_declarations=declarations)])
            wire_contents = [
                genai.protos.Content(role=item["role"], parts=[
                    genai.protos.Part.deserialize(base64.b64decode(part, validate=True))
                    for part in item["signed_parts"]
                ]) if "signed_parts" in item else genai.protos.Content(role=item["role"], parts=[
                    {"inline_data": {"mime_type": part["image"]["mime_type"], "data": base64.b64decode(part["image"]["data"])}}
                    if "image" in part else part for part in item["parts"]])
                for item in outbound["contents"]
            ]
            return await model.generate_content_async(wire_contents, generation_config=generation_config)

        started = time.monotonic()
        response = await gateway.execute(
            {"contents": contents, "system": system, "tools": tools}, "gemini",
            EgressDescriptor(action="model.generate", transport="gemini.generate_content",
                             destination="https://generativelanguage.googleapis.com", provider="gemini", model=wire_model),
            send, source_kind="chat", model=wire_model,
        )
        latency_ms = max(1, int(round((time.monotonic() - started) * 1000)))
        self._record_gemini_usage(response, model_name=self.model_name, request_type="chat", latency_ms=latency_ms)
        _require_complete_gemini_plain(response, request_type="chat")
        candidates = getattr(response, "candidates", None) or []
        content = getattr(candidates[0], "content", None) if candidates else None
        parts = list(getattr(content, "parts", None) or [])
        if not parts:
            raise _gemini_incomplete(response, request_type="chat", reason="empty_output")
        model_calls = [part.function_call for part in parts if part.function_call.name]
        provider_ids = [call.id for call in model_calls if getattr(call, "id", "")]
        if len(set(provider_ids)) != len(provider_ids):
            raise _gemini_incomplete(response, request_type="chat", reason="ambiguous_tool_call_identity")
        calls = []
        for call in model_calls:
            arguments = gateway.restore_tool_arguments(_plain_json_object(call.args), tool_name=call.name)
            calls.append({"id": uuid.uuid4().hex, "type": "function", "function": {
                "name": call.name, "arguments": json.dumps(arguments, ensure_ascii=False),
            }})
        text = "\n".join(part.text for part in parts if part.text and not getattr(part, "thought", False))
        # This SDK's dict conversion drops newer provider fields, including
        # the thought signature. Protobuf replay preserves the original parts.
        return {"content": gateway.restore(text), "tool_calls": calls,
                "gemini_parts": [base64.b64encode(genai.protos.Part.serialize(part)).decode("ascii") for part in parts]}

    async def generate_title_async(self, prompt: str) -> str:
        """Generate a side-effect-free Gemini title and meter it separately."""

        return await asyncio.to_thread(
            self._generate_plain_text,
            prompt,
            request_type="title",
        )

    async def generate_memory_extraction_async(
        self,
        prompt: str,
        *,
        system_prompt: str,
    ) -> str:
        """履歴・ツールを変更せずGeminiでメモリ抽出を行う。"""

        return await asyncio.to_thread(
            self._generate_plain_text,
            prompt,
            system_prompt=system_prompt,
            request_type="memory_extraction",
        )

    async def generate_response_async(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        image_data: Optional[Dict[str, Any]] = None,
        stream_callback: Any = None,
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
        )

    async def _generate_response_async_impl(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        image_data: Optional[Dict[str, Any]] = None,
        stream_callback: Any = None,
    ) -> str:
        """Async version of generate_response - Gemini API is synchronous, so this just wraps the sync call

        Args:
            user_input: User's input text
            temperature: Sampling temperature
            max_tokens: Maximum tokens
            image_data: Optional image data for multimodal input
            stream_callback: Optional stream event callback
                (tool_start / tool_end / assistant_text / thinking)

        Returns:
            Generated response
        """
        # Gemini API is synchronous, so we just call the sync method
        import asyncio
        import contextvars
        import functools

        loop = asyncio.get_running_loop()
        # executor thread では実行中ループが見えないため、ここでループを束ねておく。
        bound_stream_callback = bind_stream_callback_loop(stream_callback)
        ctx = contextvars.copy_context()
        return await loop.run_in_executor(
            None,
            ctx.run,
            functools.partial(
                self.generate_response,
                user_input,
                temperature,
                max_tokens,
                stream=False,
                image_data=image_data,
                stream_callback=bound_stream_callback,
            ),
        )

    def clear_history(self):
        """Clear conversation history - session creation is handled by frontend"""
        self.conversation_history = []
        if hasattr(self, "history_manager") and self.history_manager is not None:
            self.history_manager.clear()
        self._loaded_session_id = None  # Force DB reload on next request
        print(f"[GeminiLLMClient] 会話履歴をクリア")

        # Note: New session creation is handled by frontend (chat.js/conversation-history.js)
        # via API call to /api/conversations, so we don't create a new session here
        # to avoid creating duplicate sessions without project_id

    async def _start_new_memory_session(self):
        """Start a new memory session"""
        if self.memory_manager:
            await self.memory_manager.start_new_session(
                user_id=self._get_session_user_id(), character_name=self.character_name
            )

    def get_history(self) -> List[Dict[str, str]]:
        """Get current conversation history

        Returns:
            List of conversation messages
        """
        return self.conversation_history.copy()

    async def cleanup(self):
        """Clean up resources including memory manager"""
        if self._cleanup_done:
            return

        self._cleanup_done = True
        cleanup_cancelled = False

        memory_loop = self._memory_loop
        memory_thread = self._memory_thread

        async def _await_threadsafe(future, *, timeout: float) -> bool:
            """Await a concurrent-futures result without closing its loop."""

            wrapped = asyncio.wrap_future(future)
            try:
                await asyncio.wait_for(asyncio.shield(wrapped), timeout=timeout)
            except asyncio.CancelledError:
                # Distinguish cancellation of the submitted future from
                # cancellation of this cleanup waiter.  The former is the
                # expected warmup shutdown result; the latter must be deferred
                # until all memory resources and the loop are released.
                if future.done():
                    try:
                        future.result()
                    except concurrent.futures.CancelledError:
                        pass
                    return False
                current = asyncio.current_task()
                if current is not None:
                    uncancel = getattr(current, "uncancel", None)
                    if callable(uncancel):
                        uncancel()
                return True
            except asyncio.TimeoutError:
                # Do not leave a submitted coroutine pending when the owner
                # is shutting its loop down.
                future.cancel()
                try:
                    await asyncio.wait_for(wrapped, timeout=5.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass
            return False

        async def _await_threadsafe_completion(future) -> None:
            """Await a cross-thread future to completion without detaching it.

            The ConversationMemoryManager owns its own cleanup task and uses a
            shield internally.  A cancellation of this caller must therefore
            be deferred until that future has completed, otherwise stopping
            the memory loop below could strand the manager's DB/index tasks.
            """

            wrapped = asyncio.wrap_future(future)
            caller_cancelled = False
            while not wrapped.done():
                try:
                    await asyncio.shield(wrapped)
                except asyncio.CancelledError:
                    if wrapped.done():
                        break
                    caller_cancelled = True
                    current = asyncio.current_task()
                    if current is not None:
                        uncancel = getattr(current, "uncancel", None)
                        if callable(uncancel):
                            uncancel()
                    continue
            try:
                await asyncio.shield(wrapped)
            except asyncio.CancelledError:
                # The submitted future itself was cancelled; retrieve and
                # consume that expected outcome.
                pass
            if caller_cancelled:
                raise asyncio.CancelledError

        # The manager's owned indexing/summarization tasks run on the
        # persistent memory loop.  Cleanup must execute there and complete
        # before that loop is stopped; awaiting it from the caller's loop
        # afterwards would otherwise cross an already-closed event loop.
        if (
            memory_loop
            and memory_thread
            and memory_thread.is_alive()
            and not memory_loop.is_closed()
        ):
            if self.memory_manager:
                try:
                    cleanup_future = asyncio.run_coroutine_threadsafe(
                        self.memory_manager.cleanup(), memory_loop
                    )
                    # Do not use a timeout here.  ConversationMemoryManager
                    # may still be awaiting owned indexing/summarization tasks
                    # before closing its DB; stopping the loop at a timeout
                    # would strand those tasks and recreate shutdown warnings.
                    await _await_threadsafe_completion(cleanup_future)
                    print("[GeminiLLMClient] Memory manager cleaned up")
                except asyncio.CancelledError:
                    cleanup_cancelled = True
                except Exception as e:
                    print(f"[GeminiLLMClient] Error during memory cleanup: {e}")

            memory_loop.call_soon_threadsafe(memory_loop.stop)
            if memory_thread and memory_thread.is_alive():
                memory_thread.join(timeout=5)
            if (
                (memory_thread is None or not memory_thread.is_alive())
                and not memory_loop.is_closed()
            ):
                memory_loop.close()
        elif self.memory_manager:
            # Startup may fail before the persistent loop is running.  There
            # are no loop-owned background tasks in that case, so close on the
            # current loop as a fallback.
            try:
                await self.memory_manager.cleanup()
                print("[GeminiLLMClient] Memory manager cleaned up")
            except Exception as e:
                print(f"[GeminiLLMClient] Error during memory cleanup: {e}")

        print(f"[GeminiLLMClient] クリーンアップ完了")
        if cleanup_cancelled:
            raise asyncio.CancelledError


def create_gemini_client(config: Config) -> GeminiLLMClient:
    """Factory function to create Gemini LLM client

    Args:
        config: Application configuration

    Returns:
        Configured GeminiLLMClient instance
    """
    api_key = config.get("gemini_api_key") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Gemini API key not found in config or environment")

    model = config.get("llm_model", "gemini-3-flash-preview")

    return GeminiLLMClient(api_key=api_key, model=model, config=config)
