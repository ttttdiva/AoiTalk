"""Run-wide safety budgets for typed Agent ``chat_turn`` generation.

The request/tool loops in the provider adapters are shorter lived than an
AgentRun: review and continuation callbacks can create fresh loops while the
durable Run remains the same.  This module keeps their confirmed usage and
attempt counts in one process-local ledger keyed by the trusted AgentRun id.
"""

from __future__ import annotations

from collections import OrderedDict
import threading
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from decimal import Decimal
import math
import re
from typing import Any, Callable, Mapping, MutableMapping


DEFAULT_AGENT_RUN_MAX_TOTAL_TOKENS = 200_000
DEFAULT_AGENT_RUN_MAX_TOOL_CALLS = 24
# Cached (prompt-cache hit) input tokens count at this fraction toward the Run
# token budget.  Large tool catalogs are re-sent every request and mostly hit
# the provider cache, so charging them in full would exhaust the cap early.
CACHED_INPUT_BUDGET_WEIGHT = 0.1
_CACHED_INPUT_BUDGET_WEIGHT_DECIMAL = Decimal(str(CACHED_INPUT_BUDGET_WEIGHT))
AGENT_RUN_TOKEN_BUDGET_CODE = "run_budget_exceeded:tokens"
AGENT_RUN_COST_BUDGET_CODE = "run_budget_exceeded:cost"
AGENT_RUN_TOOL_CALL_BUDGET_CODE = "run_budget_exceeded:tool_calls"
AGENT_RUN_TOKEN_USAGE_UNAVAILABLE_CODE = "run_budget_usage_unavailable:tokens"
_USAGE_FAILURE_REASONS = frozenset({
    "admission_cost_usage_unknown",
    "admission_output_state_unknown",
    "admission_output_cap_invalid",
    "admission_output_reservation_unconfirmed",
    "response_output_usage_unknown",
    "response_token_usage_unknown",
    "response_cost_usage_unknown",
    "response_usage_incomplete",
    "provider_usage_unknown_output",
    "provider_usage_unknown_delegation",
    "explicit_token_usage_unknown",
})


def _positive_limit(value: Any, default: int) -> int:
    """Read a positive finite integer setting; invalid values use the default."""

    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value > 0 else default
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and value > 0:
            return int(value)
        return default
    if isinstance(value, Decimal):
        if value.is_finite() and value == value.to_integral_value() and value > 0:
            try:
                return int(value)
            except (TypeError, ValueError, OverflowError):
                return default
        return default
    if isinstance(value, str):
        text = value.strip()
        if text.isdecimal():
            try:
                parsed = int(text)
            except (TypeError, ValueError, OverflowError):
                return default
            return parsed if parsed > 0 else default
    return default


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            value = getter(key, None)
        except TypeError:
            try:
                value = getter(key)
            except Exception:
                value = None
        except Exception:
            value = None
        if value is not None:
            return value
    if isinstance(config, Mapping):
        current: Any = config
        for part in key.split("."):
            if not isinstance(current, Mapping) or part not in current:
                return default
            current = current[part]
        return current
    return default


def _raw_token_total(usage: Mapping[str, Any]) -> int | None:
    """Return the provider-reported token total without any budget weighting."""

    try:
        if usage.get("total_tokens") is not None and usage.get("total_tokens_source") != "derived":
            return max(0, int(usage["total_tokens"]))
        input_tokens = usage.get("input_tokens")
        if input_tokens is None:
            input_tokens = usage.get("prompt_tokens")
        output_tokens = usage.get("output_tokens")
        if output_tokens is None:
            output_tokens = usage.get("completion_tokens")
        # A partial receipt cannot bound total input + output usage.  Zero is
        # accepted only when the provider explicitly reports that side.
        if input_tokens is None or output_tokens is None:
            return None
        reasoning_tokens = usage.get("reasoning_tokens", 0) or 0
        total = int(input_tokens) + int(output_tokens)
        if usage.get("output_includes_reasoning") is not True:
            total += int(reasoning_tokens)
        return max(0, total)
    except (TypeError, ValueError, OverflowError):
        return None


def _optional_count(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _cached_input_tokens(usage: Mapping[str, Any]) -> int:
    """Read the provider-reported cached input count; absent/invalid means 0."""

    for key in ("cached_tokens", "cache_read_tokens"):
        value = _optional_count(usage.get(key))
        if value is not None:
            return value
    for key in ("input_tokens_details", "prompt_tokens_details"):
        details = usage.get(key)
        if isinstance(details, Mapping):
            value = _optional_count(details.get("cached_tokens"))
            if value is not None:
                return value
    return 0


def _token_total(usage: Mapping[str, Any] | None) -> int | None:
    """Return the Run budget charge for one confirmed provider receipt.

    The charge is the reported total with cached input discounted to
    ``CACHED_INPUT_BUDGET_WEIGHT``: ``total - cached + ceil(cached * weight)``.
    Receipts without cached input (local engines etc.) are charged in full.
    This value is a budget measure, not the raw token count; persisted usage
    and the UI keep the provider-reported numbers.
    """

    if not isinstance(usage, Mapping):
        return None
    total = _raw_token_total(usage)
    if total is None:
        return None
    cached = _cached_input_tokens(usage)
    if cached <= 0:
        return total
    input_tokens = _optional_count(usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _optional_count(usage.get("prompt_tokens"))
    upper = total if input_tokens is None else min(total, input_tokens)
    cached = min(cached, upper)
    weighted = math.ceil(Decimal(cached) * _CACHED_INPUT_BUDGET_WEIGHT_DECIMAL)
    return max(0, total - cached + weighted)




_OUTPUT_WIRE_PROOF = "_aoitalk_output_wire_validated"
_COMPLETE_WIRE_PROOF = "_aoitalk_complete_wire_validated"
_COMPLETE_WIRE_TOKEN = object()


def complete_provider_usage(usage: Any) -> bool:
    """Accept only complete, internally consistent provider counters."""
    if not isinstance(usage, Mapping):
        return getattr(usage, _COMPLETE_WIRE_PROOF, None) is _COMPLETE_WIRE_TOKEN
    def field(*names: str) -> Any:
        return next((usage[name] for name in names if name in usage), None)
    inp = field("input_tokens", "prompt_tokens")
    out = field("output_tokens", "completion_tokens")
    total = field("total_tokens")
    if any(type(x) is not int or x < 0 for x in (inp, out, total)) or total != inp + out:
        return False
    details = field("input_tokens_details", "prompt_tokens_details")
    if details is not None and not isinstance(details, Mapping):
        return False
    cached = details.get("cached_tokens") if isinstance(details, Mapping) else field("cached_tokens")
    if type(cached) is not int or not 0 <= cached <= inp:
        return False
    output_details = field("output_tokens_details", "completion_tokens_details")
    if output_details is not None and not isinstance(output_details, Mapping):
        return False
    reasoning = output_details.get("reasoning_tokens") if isinstance(output_details, Mapping) else field("reasoning_tokens")
    return reasoning is None or (type(reasoning) is int and 0 <= reasoning <= out)


def output_usage_client(client: Any, run_budget: Any) -> Any:
    """Guard the SDK's request-local parsing boundary for output accounting."""
    from openai import BaseModel
    from openai._base_client import BaseClient

    if not isinstance(client, BaseClient):
        return client  # Plain fake/provider ports retain their original raw types.
    try:
        client = (client.with_options(max_retries=0)
                  if run_budget is not None and run_budget.output_token_limit is not None
                  else client.with_options())
        original = client._process_response_data
        from inspect import signature
        signature(original).bind(data=None, cast_to=object, response=None)
        if not callable(original):
            raise TypeError("missing SDK response parser")

        def parse(*, data: Any, cast_to: Any, response: Any) -> Any:
            complete: dict[str, bool] = {}
            if isinstance(data, dict):
                data = dict(data)
                for key in ("top", "response"):
                    container = data if key == "top" else data.get("response")
                    if isinstance(container, dict) and isinstance(container.get("usage"), dict):
                        if key == "response":
                            container = dict(container)
                            data["response"] = container
                        usage = dict(container["usage"])
                        usage[_OUTPUT_WIRE_PROOF] = not invalid_provider_output_usage(usage)
                        usage.pop(_COMPLETE_WIRE_PROOF, None)
                        complete[key] = complete_provider_usage(usage)
                        container["usage"] = usage
            parsed = original(data=data, cast_to=cast_to, response=response)
            for key, obj in (("top", parsed), ("response", getattr(parsed, "response", None))):
                receipt = getattr(obj, "usage", None)
                if isinstance(receipt, BaseModel):
                    object.__setattr__(receipt, _COMPLETE_WIRE_PROOF,
                                       _COMPLETE_WIRE_TOKEN if complete.get(key) is True else None)
            return parsed

        client._process_response_data = parse
        if client._process_response_data is not parse:
            raise TypeError("SDK response parser cannot be wrapped")
        return client
    except Exception as exc:
        raise RuntimeError("SDK output usage validation unavailable") from exc


def unproved_sdk_output_usage(usage: Any) -> bool:
    """Typed SDK receipts require provenance from the pre-coercion boundary."""
    from openai import BaseModel

    return isinstance(usage, BaseModel) and getattr(usage, _OUTPUT_WIRE_PROOF, None) is not True

def invalid_provider_output_usage(usage: Any, *, require_wire_proof: bool = False) -> bool:
    """Retain only the fact that a provider output count was malformed."""
    def field(obj: Any, key: str) -> Any:
        return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)

    if require_wire_proof and unproved_sdk_output_usage(usage):
        return True
    if field(usage, _OUTPUT_WIRE_PROOF) is False:
        return True
    for key in ("output_tokens", "completion_tokens", "reasoning_tokens"):
        value = field(usage, key)
        if value is not None and (type(value) is not int or value < 0):
            return True
    for key in ("output_tokens_details", "completion_tokens_details"):
        details = field(usage, key)
        value = field(details, "reasoning_tokens") if details is not None else None
        if value is not None and (type(value) is not int or value < 0):
            return True
    return False


def _output_total(usage: Mapping[str, Any] | None) -> int | None:
    """Read complete output evidence without counting reasoning twice."""
    if not isinstance(usage, Mapping):
        return None
    if usage.get("output_usage_invalid") is True:
        return None
    for key in ("total_tokens", "output_tokens", "completion_tokens", "reasoning_tokens"):
        value = usage.get(key)
        if value is not None and (type(value) is not int or value < 0):
            return None
    output = usage.get("output_tokens")
    if output is None:
        output = usage.get("completion_tokens")
    if output is None:
        return 0 if usage.get("total_tokens") == 0 and not usage.get("reasoning_tokens") else None
    reasoning = usage.get("reasoning_tokens")
    if reasoning is not None and usage.get("output_includes_reasoning") is not True:
        output += reasoning
    return output

def is_http_429_error(error: BaseException) -> bool:
    """Recognize a confirmed HTTP 429 without interpreting its retry policy."""

    status = getattr(error, "status_code", None)
    response = getattr(error, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
    if isinstance(status, bool):
        return False
    if isinstance(status, int):
        return status == 429
    return isinstance(status, str) and status.strip() == "429"




@dataclass(frozen=True)
class AgentRunBudgetFailure:
    code: str
    kind: str
    # Budget-weighted token charge (cached input discounted, see
    # ``_token_total``), not the raw provider token count.
    measured_tokens: int | None
    token_limit: int
    request_count: int
    tool_call_count: int
    tool_call_limit: int
    token_usage_state: str = "known"
    cost_limit_micros: int | None = None
    measured_cost_micros: int | None = None
    usage_failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "kind": self.kind,
            "request_count": max(0, int(self.request_count)),
            "token_usage_state": (
                self.token_usage_state
                if self.token_usage_state in {"known", "partial", "unknown"}
                else "unknown"
            ),
        }
        if self.kind == "cost":
            payload["cost_limit_micros"] = max(
                1, int(self.cost_limit_micros or 0)
            )
            if self.measured_cost_micros is not None:
                payload["measured_cost_micros"] = max(
                    0, int(self.measured_cost_micros)
                )
        elif self.kind in {"tokens", "usage_unavailable"}:
            payload["token_limit"] = max(1, int(self.token_limit))
            if self.measured_tokens is not None:
                payload["measured_tokens"] = max(0, int(self.measured_tokens))
            if self.kind == "usage_unavailable":
                payload["failure_reason"] = "usage_unavailable"
                if self.usage_failure_reason in _USAGE_FAILURE_REASONS:
                    payload["usage_failure_reason"] = self.usage_failure_reason
        elif self.kind == "cost":
            payload["cost_limit_micros"] = max(1, int(self.cost_limit_micros or 1))
            if self.measured_cost_micros is not None:
                payload["measured_cost_micros"] = max(0, int(self.measured_cost_micros))
        else:
            payload["tool_call_count"] = max(0, int(self.tool_call_count))
            payload["tool_call_limit"] = max(1, int(self.tool_call_limit))
            payload["token_limit"] = max(1, int(self.token_limit))
            if self.measured_tokens is not None:
                payload["measured_tokens"] = max(0, int(self.measured_tokens))
        return payload


@dataclass(frozen=True)
class AgentRunToolFailureCircuit:
    """Safe terminal receipt for repeated failures of one tool in a Run."""

    code: str
    kind: str
    tool_name: str
    failure_streak: int
    reason: str = "unknown"


class AgentRunBudgetStop(RuntimeError):
    """Internal signal used to prevent a provider request after its Run cap."""

    def __init__(
        self,
        failure: AgentRunBudgetFailure | AgentRunToolFailureCircuit,
    ) -> None:
        self.failure = failure
        super().__init__(failure.code)


class AgentRunBudgetLedger:
    """Thread-safe counters shared by every provider request in one AgentRun."""

    def __init__(
        self,
        *,
        run_id: str,
        token_limit: int,
        tool_call_limit: int,
        cost_limit_micros: int | None = None,
        local: bool = False,
        progress_window: bool = False,
        implicit_tokens: bool = False,
    ) -> None:
        self.run_id = str(run_id)
        self.token_limit = max(1, int(token_limit))
        self.tool_call_limit = max(1, int(tool_call_limit))
        self.local = local
        self.progress_window = local and progress_window
        self._renew_local_input = (
            self.progress_window and implicit_tokens and self.token_limit == DEFAULT_AGENT_RUN_MAX_TOTAL_TOKENS
        )
        self._pending_input = 0
        self._unshared_request = False
        # A local prompt allowance cannot fund a child provider.
        self._delegation_token_limit = self.token_limit
        self._observations: OrderedDict[bytes, None] = OrderedDict()
        self._stale_observations = 0
        self._write_claims: dict[bytes, tuple[bytes, bool]] = {}
        self.cost_limit_micros = (
            max(1, int(cost_limit_micros)) if cost_limit_micros else None
        )
        self.request_count = 0
        self.tool_call_count = 0
        # Budget-weighted charge compared with ``token_limit``: cached input
        # counts at ``CACHED_INPUT_BUDGET_WEIGHT`` (see ``_token_total``).  It is
        # not the raw token count shown in usage records.
        self.measured_tokens = 0
        self._has_token_measurement = False
        self.token_usage_unknown = False
        self._delegation_reservations: dict[str, int] = {}
        self._delegated_reserved_tokens = 0
        self.measured_cost_micros = 0
        self._has_cost_measurement = False
        self.cost_usage_unknown = False
        self._delegation_cost_reservations: dict[str, int] = {}
        self._delegated_reserved_cost_micros = 0
        self._delegation_settlements: dict[str, dict[str, Any]] = {}
        self._delegation_overrun_tokens = 0
        self._delegation_overrun_cost_micros = 0
        self._delegation_token_usage_unknown = False
        self._delegation_cost_usage_unknown = False
        self.output_token_limit: int | None = None
        self.measured_output_tokens = 0
        self.output_usage_unknown = False
        self._output_reserved_tokens: int | None = None
        self._reserve_more_output: Callable[[int], int] | None = None
        self._output_reservation_in_progress = False
        self._active_requests = 0
        self._failure: AgentRunBudgetFailure | AgentRunToolFailureCircuit | None = None
        self._tool_failure_streaks: dict[str, int] = {}
        self._lock = threading.RLock()

    @property
    def failure(self) -> AgentRunBudgetFailure | AgentRunToolFailureCircuit | None:
        with self._lock:
            return self._failure

    def configure_output_reservation(
        self, initial_reserved: int, reserve_more: Callable[[int], int]
    ) -> None:
        """Install a durable reservation guard before the first provider attempt.

        The callback must return the confirmed total only after its commit.
        """
        with self._lock:
            if (
                type(initial_reserved) is not int
                or initial_reserved <= 0
                or self.output_token_limit is None
                or initial_reserved > self.output_token_limit
                or not callable(reserve_more)
                or self._output_reservation_in_progress
                or self._output_reserved_tokens is not None
                or self.request_count != 0
                or self._active_requests != 0
                or self._failure is not None
            ):
                raise ValueError("invalid output reservation configuration")
            self._output_reserved_tokens = initial_reserved
            self._reserve_more_output = reserve_more

    def tighten(
        self,
        *,
        token_limit: int | None = None,
        tool_call_limit: int | None = None,
        cost_limit_micros: int | None = None,
        output_token_limit: int | None = None,
    ) -> None:
        with self._lock:
            if type(output_token_limit) is int and output_token_limit > 0:
                self.output_token_limit = min(self.output_token_limit or output_token_limit, output_token_limit)
            if token_limit is not None and token_limit > 0:
                self._renew_local_input = False
                self.token_limit = min(self.token_limit, int(token_limit))
                self._delegation_token_limit = min(self._delegation_token_limit, self.token_limit)
            if tool_call_limit is not None and tool_call_limit > 0:
                self.progress_window = False
                self.tool_call_limit = min(self.tool_call_limit, int(tool_call_limit))
            if cost_limit_micros is not None and cost_limit_micros > 0:
                self.cost_limit_micros = min(
                    self.cost_limit_micros or int(cost_limit_micros),
                    int(cost_limit_micros),
                )
            if self._failure is None and self.tool_call_count > self.tool_call_limit:
                self._failure = self._make_failure("tool_calls")
            elif (
                self._failure is None
                and not self.token_usage_unknown
                and self._has_token_measurement
                and self.measured_tokens + self._delegated_reserved_tokens
                >= self.token_limit
            ):
                self._failure = self._make_failure("tokens")
            elif (
                self._failure is None
                and self.cost_limit_micros is not None
                and not self.cost_usage_unknown
                and self._has_cost_measurement
                and self.measured_cost_micros + self._delegated_reserved_cost_micros
                >= self.cost_limit_micros
            ):
                self._failure = self._make_failure("cost")

    def begin_provider_request(self, final_payload: MutableMapping[str, Any] | None = None) -> bool:
        """Admit one physical provider attempt, or fail closed at the ceiling."""

        with self._lock:
            if self._output_reservation_in_progress or self._failure is not None:
                return False
            if (
                not self.token_usage_unknown
                and self._has_token_measurement
                and self.measured_tokens + self._delegated_reserved_tokens
                >= self.token_limit
            ):
                self._failure = self._make_failure("tokens")
                return False
            if self.cost_limit_micros is not None and not self.cost_usage_unknown:
                if (
                    self._has_cost_measurement
                    and self.measured_cost_micros
                    + self._delegated_reserved_cost_micros
                    >= self.cost_limit_micros
                ):
                    self._failure = self._make_failure("cost")
                    return False
            if self._delegated_reserved_cost_micros:
                if self.cost_usage_unknown:
                    self._failure = self._make_failure("usage_unavailable", usage_failure_reason="admission_cost_usage_unknown")
                    return False
            if self.output_token_limit is not None:
                if self.output_usage_unknown or self._active_requests:
                    self._failure = self._make_failure("usage_unavailable", usage_failure_reason="admission_output_state_unknown")
                    return False
                remaining = self.output_token_limit - self.measured_output_tokens
                if remaining <= 0:
                    self._failure = self._make_failure("tokens")
                    return False
                keys = ("max_output_tokens", "max_completion_tokens", "max_tokens")
                present = [key for key in keys if isinstance(final_payload, MutableMapping) and key in final_payload]
                if not present or any(type(final_payload[key]) is not int or final_payload[key] <= 0 for key in present):
                    self._failure = self._make_failure("usage_unavailable", usage_failure_reason="admission_output_cap_invalid")
                    return False
                for key in present:
                    final_payload[key] = min(final_payload[key], remaining)
                if self._output_reserved_tokens is not None:
                    required = self.measured_output_tokens + max(final_payload[key] for key in present)
                    if required > self._output_reserved_tokens:
                        payload_before = dict(final_payload)
                        self._output_reservation_in_progress = True
                        try:
                            confirmed = self._reserve_more_output(required)
                        except Exception:
                            confirmed = None
                        finally:
                            self._output_reservation_in_progress = False
                        if self._failure is not None:
                            return False
                        if (
                            not self.token_usage_unknown
                            and self._has_token_measurement
                            and self.measured_tokens + self._delegated_reserved_tokens >= self.token_limit
                        ):
                            self._failure = self._make_failure("tokens")
                            return False
                        if (
                            self.cost_limit_micros is not None
                            and not self.cost_usage_unknown
                            and self._has_cost_measurement
                            and self.measured_cost_micros + self._delegated_reserved_cost_micros
                            >= self.cost_limit_micros
                        ):
                            self._failure = self._make_failure("cost")
                            return False
                        if self.output_token_limit is not None and (
                            self.output_token_limit - self.measured_output_tokens <= 0
                        ):
                            self._failure = self._make_failure("tokens")
                            return False
                        if (
                            self._active_requests
                            or self.output_usage_unknown
                            or (self._delegated_reserved_cost_micros and self.cost_usage_unknown)
                            or self.output_token_limit is None
                            or dict(final_payload) != payload_before
                            or any(type(final_payload.get(key)) is not int or final_payload[key] <= 0
                                   for key in present)
                            or self.measured_output_tokens + max(final_payload[key] for key in present)
                            > self.output_token_limit
                            or type(confirmed) is not int
                            or confirmed < self.measured_output_tokens + max(final_payload[key] for key in present)
                            or confirmed > self.output_token_limit
                        ):
                            self._failure = self._make_failure("usage_unavailable", usage_failure_reason="admission_output_reservation_unconfirmed")
                            return False
                        self._output_reserved_tokens = confirmed
            self.request_count += 1
            self._unshared_request = self._active_requests == 0
            self._active_requests += 1
            self._pending_input = 0
            return True

    def record_provider_response(
        self,
        usage: Mapping[str, Any] | None,
        *,
        token_usage_optional: bool = False,
        usage_incomplete: bool = False,
        cost_reservation_key: str | None = None,
        local_work_rounds: int = 0,
    ) -> AgentRunBudgetFailure | None:
        """Add one response receipt after usage normalization has completed."""

        with self._lock:
            # Only a single, fully accounted work request can earn prompt
            # capacity. A later receipt replaces any unused opportunity.
            self._pending_input = 0
            single_request = self._unshared_request and self._active_requests == 1
            if self._active_requests:
                self._active_requests -= 1
            output_total = _output_total(usage)
            if output_total is None or usage_incomplete:
                self.output_usage_unknown = True
                if self.output_token_limit is not None and self._failure is None:
                    self._failure = self._make_failure("usage_unavailable", usage_failure_reason="response_output_usage_unknown")
            if output_total is not None:
                self.measured_output_tokens += output_total
                if (self.output_token_limit is not None
                        and self.measured_output_tokens > self.output_token_limit
                        and self._failure is None):
                    self._failure = self._make_failure("tokens")
            token_total = _token_total(usage)
            cost_total: int | None = None
            if isinstance(usage, Mapping) and usage.get("cost_micros") is not None:
                raw_cost = usage.get("cost_micros")
                if not isinstance(raw_cost, bool):
                    try:
                        parsed_cost = int(raw_cost)
                        if parsed_cost >= 0 and str(raw_cost).strip() == str(parsed_cost):
                            cost_total = parsed_cost
                    except (TypeError, ValueError, OverflowError):
                        cost_total = None
            if cost_reservation_key is not None and cost_total is not None:
                # Release and record while holding the same lock: another
                # provider request must not see a temporarily free balance.
                if not self.release_delegation_cost_micros(cost_reservation_key):
                    cost_total = None
            if token_total is None:
                # Unknown is not zero. The tool-call cap remains active while
                # explicitly unmetered CLI routes may continue without token
                # comparison. Metered routes fail closed before another call.
                self.token_usage_unknown = True
                if (
                    (not token_usage_optional or self._delegated_reserved_tokens)
                    and self._failure is None
                ):
                    self._failure = self._make_failure("usage_unavailable", usage_failure_reason="response_token_usage_unknown")
            elif usage_incomplete:
                self.token_usage_unknown = True
            if self.cost_limit_micros is not None:
                if cost_total is None:
                    self.cost_usage_unknown = True
                    if self._delegated_reserved_cost_micros and self._failure is None:
                        self._failure = self._make_failure("usage_unavailable", usage_failure_reason="response_cost_usage_unknown")
                else:
                    self.measured_cost_micros += cost_total
                    self._has_cost_measurement = True
                    if (
                        self.cost_limit_micros is not None
                        and (self._delegated_reserved_cost_micros or cost_reservation_key is not None)
                        and self.measured_cost_micros
                        + self._delegated_reserved_cost_micros
                        > self.cost_limit_micros
                        and self._failure is None
                    ):
                        self._failure = self._make_failure("cost")
            if token_total is None:
                return self._failure
            self.measured_tokens += token_total
            self._has_token_measurement = True
            if (self._renew_local_input and single_request
                    and 0 < self.request_count <= local_work_rounds
                    and self.cost_limit_micros is None and self.output_token_limit is None
                    and not self.output_usage_unknown and output_total is not None
                    and usage and usage.get("cost_micros") in (None, 0)
                    and usage.get("provider_reported_cost") is None
                    and not usage.get("provider_reported_cost_details")):
                # Never replenish output, or count the cache discount twice.
                prompt = usage.get("input_tokens", usage.get("prompt_tokens"))
                if type(prompt) is int and prompt > 0:
                    self._pending_input = min(prompt, max(0, token_total - output_total))
            if (usage_incomplete and (not token_usage_optional or self._delegated_reserved_tokens)
                    and self._failure is None):
                self._failure = self._make_failure("usage_unavailable", usage_failure_reason="response_usage_incomplete")
            if (
                self._failure is None
                and not self.token_usage_unknown
                and self.measured_tokens + self._delegated_reserved_tokens
                > self.token_limit
            ):
                self._failure = self._make_failure("tokens")
            return self._failure

    def mark_provider_usage_unknown(self) -> None:
        with self._lock:
            if self._active_requests:
                self._active_requests -= 1
            self.token_usage_unknown = True
            self.output_usage_unknown = True
            if self.output_token_limit is not None and self._failure is None:
                self._failure = self._make_failure("usage_unavailable", usage_failure_reason="provider_usage_unknown_output")
            if self.cost_limit_micros is not None:
                self.cost_usage_unknown = True
            if (self._delegated_reserved_tokens or self._delegated_reserved_cost_micros) and self._failure is None:
                self._failure = self._make_failure("usage_unavailable", usage_failure_reason="provider_usage_unknown_delegation")

    def abort_provider_request(self) -> None:
        """Release a reserved request that was rejected before provider send."""

        with self._lock:
            if self._active_requests:
                self._active_requests -= 1

    def mark_token_usage_unavailable(self) -> AgentRunBudgetFailure:
        """Latch the safe terminal failure when Run usage evidence is incomplete."""

        with self._lock:
            if self._active_requests:
                self._active_requests -= 1
            self.token_usage_unknown = True
            self.output_usage_unknown = True
            if self._failure is None:
                self._failure = self._make_failure("usage_unavailable", usage_failure_reason="explicit_token_usage_unknown")
            return self._failure

    def claim_write(self, identity: bytes, intent: bytes) -> str:
        """Reserve before dispatch. Interruption leaves an uncertain receipt."""
        with self._lock:
            previous = self._write_claims.get(identity)
            if previous is None:
                self._write_claims[identity] = (intent, False)
                return ""
            if previous[0] != intent:
                return "call_id_conflict_with_prior_dispatch"
            return "reconciled_prior_success" if previous[1] else "duplicate_write_not_replayed"

    def record_local_success(self, digest: bytes, identity: bytes | None) -> int:
        """Advance only on a novel real observation, keeping cumulative charges.

        Returns the number of consecutive previously observed successes.
        A failed, skipped or replayed call cannot renew the window.
        """
        from .read_stagnation import SEEN_DIGEST_CAPACITY

        with self._lock:
            if identity is not None:
                intent, _ = self._write_claims[identity]
                self._write_claims[identity] = (intent, True)
            if digest in self._observations:
                self._observations.move_to_end(digest)
                self._stale_observations += 1
                return self._stale_observations
            self._observations[digest] = None
            if len(self._observations) > SEEN_DIGEST_CAPACITY:
                self._observations.popitem(last=False)
            self._stale_observations = 0
            if (self.progress_window and self._failure is None
                    and not self.token_usage_unknown and self._has_token_measurement):
                self.tool_call_limit = max(
                    self.tool_call_limit, self.tool_call_count + DEFAULT_AGENT_RUN_MAX_TOOL_CALLS,
                )
                # Consume at most once per response, even for a batch. Keep
                # cumulative measured_tokens intact for audit and hard caps.
                if (self._renew_local_input and not self._active_requests
                        and self.cost_limit_micros is None and self.output_token_limit is None):
                    self.token_limit += self._pending_input
                self._pending_input = 0
            return 0

    def record_tool_call(self) -> bool:
        """Count one requested call at intake, including rejected attempts."""

        with self._lock:
            self.tool_call_count += 1
            if self._failure is not None:
                return False
            if self.tool_call_count > self.tool_call_limit:
                self._failure = self._make_failure("tool_calls")
                return False
            return True

    def record_tool_outcome(
        self,
        tool_name: str,
        success: bool,
        *,
        tool_call_id: str | None = None,
        result: Any = None,
    ) -> bool:
        """Track per-tool failed-call streaks across all loops for this Run.

        A successful call resets only that tool's streak. Local synthetic
        receipts and verified command exits do not change it. The third failure
        opens the existing terminal tool-failure circuit, regardless of the
        individual failure codes, argument signatures, or reused provider
        call IDs. ``tool_call_id`` is accepted as trace context only and never
        deduplicates a real tool execution across the Run.
        """

        _ = tool_call_id
        raw_name = str(tool_name or "").strip().rsplit(".", 1)[-1].casefold()
        safe_name = (
            raw_name
            if re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,127}", raw_name)
            else "unknown_tool"
        )
        with self._lock:
            # A verified foreground exit is task evidence. It still consumes
            # intake, never renews it, and identical exits have their own guard.
            if self.local and (getattr(result, "synthetic", False)
                               or getattr(result, "command_exit_observed", False)):
                return isinstance(self._failure, AgentRunToolFailureCircuit)
            if success:
                self._tool_failure_streaks.pop(safe_name, None)
                return isinstance(self._failure, AgentRunToolFailureCircuit)
            streak = self._tool_failure_streaks.get(safe_name, 0) + 1
            self._tool_failure_streaks[safe_name] = streak
            if streak >= 3 and self._failure is None:
                from .generation_error import tool_failure_reason

                self._failure = AgentRunToolFailureCircuit(
                    code="tool_failure_circuit_open",
                    kind="tool_failure_circuit_open",
                    tool_name=safe_name,
                    failure_streak=streak,
                    reason=tool_failure_reason(result),
                )
            return isinstance(self._failure, AgentRunToolFailureCircuit)

    def restore_persisted_state(
        self,
        *,
        request_count: int,
        tool_call_count: int,
        measured_tokens: int | None,
        token_usage_state: str,
        failure_kind: str | None = None,
    ) -> None:
        """Restore counters from durable Run evidence before resumed admission."""

        try:
            restored_requests = max(0, int(request_count))
            restored_tool_calls = max(0, int(tool_call_count))
            restored_tokens = (
                None if measured_tokens is None else max(0, int(measured_tokens))
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("persisted AgentRun budget counters are invalid") from exc
        if failure_kind not in {None, "tokens", "tool_calls", "usage_unavailable"}:
            raise ValueError("persisted AgentRun failure is invalid")
        if token_usage_state not in {"known", "partial", "unknown"}:
            raise ValueError("persisted AgentRun token state is invalid")
        if token_usage_state == "known" and restored_tokens is None:
            raise ValueError("known persisted AgentRun token usage is missing")
        if (failure_kind == "tokens" and (token_usage_state != "known" or restored_tokens is None or restored_tokens <= self.token_limit)
                or failure_kind == "tool_calls" and restored_tool_calls <= self.tool_call_limit
                or failure_kind == "usage_unavailable" and token_usage_state == "known"):
            raise ValueError("persisted AgentRun failure evidence is invalid")

        with self._lock:
            if (
                self.request_count
                or self.tool_call_count
                or self.measured_tokens
                or self._has_token_measurement
                or self._failure is not None
                or self._active_requests
            ):
                raise ValueError("AgentRun budget ledger is not empty")
            self.request_count = restored_requests
            self.output_usage_unknown = restored_requests > 0
            self.tool_call_count = restored_tool_calls
            if restored_tokens is not None:
                self.measured_tokens = restored_tokens
                self._has_token_measurement = True
            self.token_usage_unknown = token_usage_state != "known"

            if self.tool_call_count > self.tool_call_limit:
                self._failure = self._make_failure("tool_calls")
            elif (
                token_usage_state == "known"
                and self._has_token_measurement
                and self.measured_tokens >= self.token_limit
            ):
                self._failure = self._make_failure("tokens")
            if failure_kind is not None:
                self._failure = self._make_failure(failure_kind)

    def count_unexecuted_tool_calls(self, count: int) -> None:
        """Count the rest of a provider batch after its first rejected call."""

        try:
            amount = max(0, int(count))
        except (TypeError, ValueError, OverflowError):
            amount = 0
        if not amount:
            return
        with self._lock:
            self.tool_call_count += amount
            if self._failure is None and self.tool_call_count > self.tool_call_limit:
                self._failure = self._make_failure("tool_calls")
            elif self._failure is not None and self._failure.kind == "tool_calls":
                self._failure = self._make_failure("tool_calls")

    def usage_state(self) -> dict[str, Any]:
        with self._lock:
            result: dict[str, Any] = {
                "token_limit": self.token_limit,
                "tool_call_limit": self.tool_call_limit,
                "tool_call_count": self.tool_call_count,
                "request_count": self.request_count,
                "token_usage_state": (
                    "partial"
                    if self.token_usage_unknown and self._has_token_measurement
                    else "unknown"
                    if self.token_usage_unknown
                    else "known"
                ),
            }
            result["active_request_count"] = self._active_requests
            if self.progress_window:
                result["tool_progress_window"] = DEFAULT_AGENT_RUN_MAX_TOOL_CALLS
            if self._renew_local_input:
                result["local_input_replenished_tokens"] = self.token_limit - DEFAULT_AGENT_RUN_MAX_TOTAL_TOKENS
            result["output_usage_unknown"] = self.output_usage_unknown or bool(self._active_requests)
            if self.output_token_limit is not None:
                result["output_token_limit"] = self.output_token_limit
                result["measured_output_tokens"] = self.measured_output_tokens
            if self._has_token_measurement:
                result["measured_tokens"] = self.measured_tokens
            if self._delegation_token_usage_unknown:
                result["delegation_token_usage_state"] = "unknown"
            if self._delegated_reserved_tokens:
                result["delegated_reserved_tokens"] = self._delegated_reserved_tokens
            if self._delegation_overrun_tokens:
                result["delegation_overrun_tokens"] = self._delegation_overrun_tokens
            if self.cost_limit_micros is not None:
                result["cost_limit_micros"] = self.cost_limit_micros
                if self._has_cost_measurement:
                    result["measured_cost_micros"] = self.measured_cost_micros
                if self._delegated_reserved_cost_micros:
                    result["delegated_reserved_cost_micros"] = (
                        self._delegated_reserved_cost_micros
                    )
                if self._delegation_overrun_cost_micros:
                    result["delegation_overrun_cost_micros"] = (
                        self._delegation_overrun_cost_micros
                    )
                if self._delegation_cost_usage_unknown:
                    result["delegation_cost_usage_state"] = "unknown"
                if self.cost_usage_unknown:
                    result["cost_usage_state"] = "unknown"
                elif self._has_cost_measurement:
                    result["cost_usage_state"] = "known"
            return result

    def remaining_delegation_tokens(self) -> int | None:
        """Return known remaining run capacity, including child reservations."""

        with self._lock:
            # A fresh ledger has no provider receipt yet, but its measured
            # usage is still zero.  Treat that state as known so a child can
            # reserve its default ceiling before the caller's first request.
            if self.token_usage_unknown:
                return None
            return max(
                0,
                self._delegation_token_limit
                - self.measured_tokens
                - self._delegated_reserved_tokens,
            )

    def reserve_delegation_tokens(self, reservation_key: str, tokens: int) -> int | None:
        """Reserve a child Dialogue ceiling against known caller run capacity.

        ``None`` means usage is unknown, the key conflicts, or the requested
        ceiling exceeds the remaining run budget. Repeating the same key and
        amount is idempotent.
        """

        key = str(reservation_key or "").strip()
        if not key or isinstance(tokens, bool):
            return None
        try:
            amount = int(tokens)
        except (TypeError, ValueError, OverflowError):
            return None
        if amount < 0:
            return None
        with self._lock:
            if self.token_usage_unknown:
                return None
            existing = self._delegation_reservations.get(key)
            if existing is not None:
                if existing != amount:
                    return None
                return max(
                    0,
                    self._delegation_token_limit
                    - self.measured_tokens
                    - self._delegated_reserved_tokens,
                )
            remaining = max(
                0,
                self._delegation_token_limit
                - self.measured_tokens
                - self._delegated_reserved_tokens,
            )
            if amount > remaining:
                return None
            self._delegation_reservations[key] = amount
            self._delegated_reserved_tokens += amount
            return remaining - amount

    def release_delegation_tokens(self, reservation_key: str) -> bool:
        """Release one child reservation exactly once after failed admission."""

        key = str(reservation_key or "").strip()
        if not key:
            return False
        with self._lock:
            amount = self._delegation_reservations.pop(key, None)
            if amount is None:
                return False
            self._delegated_reserved_tokens = max(
                0, self._delegated_reserved_tokens - amount
            )
            return True

    @staticmethod
    def _non_negative_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if parsed < 0:
            return None
        return parsed

    def settle_delegation_tokens(
        self,
        reservation_key: str,
        actual_tokens: int | None,
    ) -> dict[str, Any] | None:
        """Settle a child token reservation after its provider has returned.

        The child provider is uninterruptible from this ledger's point of
        view.  The reservation is therefore removed only at settlement, the
        actual receipt is charged, and any excess is retained as post hoc
        overrun evidence.  Repeated settlement of the same key is idempotent.
        """

        key = str(reservation_key or "").strip()
        if not key:
            return None
        parsed = self._non_negative_int(actual_tokens)
        with self._lock:
            cache_key = f"tokens:{key}"
            cached = self._delegation_settlements.get(cache_key)
            if cached is not None:
                return dict(cached)
            reserved = self._delegation_reservations.pop(key, None)
            if reserved is None:
                return None
            self._delegated_reserved_tokens = max(
                0, self._delegated_reserved_tokens - reserved
            )
            overrun = False
            if parsed is None:
                # The provider already ran. Charge the reserved ceiling as a
                # conservative estimate and retain an explicit unknown marker;
                # do not turn a missing receipt into a permanent caller Run
                # failure or release capacity for an unbounded retry.
                parsed = reserved
                self._delegation_token_usage_unknown = True
            else:
                overrun = parsed > reserved
                if overrun:
                    self._delegation_overrun_tokens += parsed - reserved
            self.measured_tokens += parsed
            self._has_token_measurement = True
            if (
                self._failure is None
                and self.measured_tokens + self._delegated_reserved_tokens
                > self.token_limit
            ):
                self._failure = self._make_failure("tokens")
            result = {
                "reservation_key": key,
                "reserved_tokens": reserved,
                "actual_tokens": None if actual_tokens is None else parsed,
                "charged_tokens": parsed,
                "overrun": overrun,
                "overrun_tokens": max(0, parsed - reserved),
                "remaining_tokens": max(
                    0,
                    self._delegation_token_limit
                    - self.measured_tokens
                    - self._delegated_reserved_tokens,
                ),
            }
            self._delegation_settlements[cache_key] = dict(result)
            return result

    def remaining_delegation_cost_micros(self) -> int | None:
        """Return known remaining cost capacity, or ``None`` if unmetered/unknown."""

        with self._lock:
            if (
                self.cost_limit_micros is None
                or self.cost_usage_unknown
            ):
                return None
            return max(
                0,
                self.cost_limit_micros
                - self.measured_cost_micros
                - self._delegated_reserved_cost_micros,
            )

    def reserve_delegation_cost_micros(
        self,
        reservation_key: str,
        amount: int,
    ) -> int | None:
        """Reserve a child cost ceiling against known caller-run cost usage."""

        key = str(reservation_key or "").strip()
        if not key or isinstance(amount, bool):
            return None
        try:
            requested = int(amount)
        except (TypeError, ValueError, OverflowError):
            return None
        if requested < 0:
            return None
        with self._lock:
            if (
                self.cost_limit_micros is None
                or self.cost_usage_unknown
            ):
                return None
            existing = self._delegation_cost_reservations.get(key)
            if existing is not None:
                if existing != requested:
                    return None
                return max(
                    0,
                    self.cost_limit_micros
                    - self.measured_cost_micros
                    - self._delegated_reserved_cost_micros,
                )
            remaining = max(
                0,
                self.cost_limit_micros
                - self.measured_cost_micros
                - self._delegated_reserved_cost_micros,
            )
            if requested > remaining:
                return None
            self._delegation_cost_reservations[key] = requested
            self._delegated_reserved_cost_micros += requested
            return remaining - requested

    def release_delegation_cost_micros(self, reservation_key: str) -> bool:
        key = str(reservation_key or "").strip()
        if not key:
            return False
        with self._lock:
            amount = self._delegation_cost_reservations.pop(key, None)
            if amount is None:
                return False
            self._delegated_reserved_cost_micros = max(
                0,
                self._delegated_reserved_cost_micros - amount,
            )
            return True

    def settle_delegation_cost_micros(
        self,
        reservation_key: str,
        actual_cost_micros: int | None,
    ) -> dict[str, Any] | None:
        """Settle a child cost reservation and retain any post hoc overrun."""

        key = str(reservation_key or "").strip()
        if not key:
            return None
        parsed = self._non_negative_int(actual_cost_micros)
        with self._lock:
            cache_key = f"cost:{key}"
            cached = self._delegation_settlements.get(cache_key)
            if cached is not None:
                return dict(cached)
            reserved = self._delegation_cost_reservations.pop(key, None)
            if reserved is None:
                return None
            self._delegated_reserved_cost_micros = max(
                0, self._delegated_reserved_cost_micros - reserved
            )
            overrun = False
            if parsed is None:
                parsed = reserved
                self._delegation_cost_usage_unknown = True
            else:
                overrun = parsed > reserved
                if overrun:
                    self._delegation_overrun_cost_micros += parsed - reserved
            self.measured_cost_micros += parsed
            self._has_cost_measurement = True
            if (
                self._failure is None
                and self.cost_limit_micros is not None
                and self.measured_cost_micros
                + self._delegated_reserved_cost_micros
                > self.cost_limit_micros
            ):
                self._failure = self._make_failure("cost")
            result = {
                "reservation_key": key,
                "reserved_cost_micros": reserved,
                "actual_cost_micros": None if actual_cost_micros is None else parsed,
                "charged_cost_micros": parsed,
                "overrun": overrun,
                "overrun_cost_micros": max(0, parsed - reserved),
                "remaining_cost_micros": (
                    max(
                        0,
                        (self.cost_limit_micros or 0)
                        - self.measured_cost_micros
                        - self._delegated_reserved_cost_micros,
                    )
                    if self.cost_limit_micros is not None
                    else None
                ),
            }
            self._delegation_settlements[cache_key] = dict(result)
            return result

    def settle_delegation(
        self,
        reservation_key: str,
        *,
        actual_tokens: int | None = None,
        actual_cost_micros: int | None = None,
    ) -> dict[str, Any] | None:
        """Settle both dimensions of one child reservation atomically enough.

        Token and cost reservations use separate counters for compatibility
        with existing callers.  This convenience method returns both
        receipts and keeps a missing dimension untouched when no reservation
        exists for it.
        """

        token = self.settle_delegation_tokens(reservation_key, actual_tokens)
        cost = self.settle_delegation_cost_micros(
            reservation_key, actual_cost_micros
        )
        if token is None and cost is None:
            return None
        return {
            "reservation_key": str(reservation_key or "").strip(),
            "tokens": token,
            "cost": cost,
            "overrun": bool(
                (token and token.get("overrun"))
                or (cost and cost.get("overrun"))
            ),
        }

    def _make_failure(self, kind: str, *, usage_failure_reason: str | None = None) -> AgentRunBudgetFailure:
        code = {
            "tokens": AGENT_RUN_TOKEN_BUDGET_CODE,
            "cost": AGENT_RUN_COST_BUDGET_CODE,
            "tool_calls": AGENT_RUN_TOOL_CALL_BUDGET_CODE,
            "usage_unavailable": AGENT_RUN_TOKEN_USAGE_UNAVAILABLE_CODE,
        }.get(kind, AGENT_RUN_TOOL_CALL_BUDGET_CODE)
        return AgentRunBudgetFailure(
            code=code,
            kind=kind,
            usage_failure_reason=(usage_failure_reason if usage_failure_reason in _USAGE_FAILURE_REASONS else None),
            measured_tokens=(
                self.measured_tokens if self._has_token_measurement else None
            ),
            token_limit=self.token_limit,
            request_count=self.request_count,
            tool_call_count=self.tool_call_count,
            tool_call_limit=self.tool_call_limit,
            token_usage_state=(
                "partial"
                if self.token_usage_unknown and self._has_token_measurement
                else "unknown"
                if self.token_usage_unknown
                else "known"
            ),
            cost_limit_micros=self.cost_limit_micros,
            measured_cost_micros=(
                self.measured_cost_micros if self._has_cost_measurement else None
            ),
        )


def budget_failure_generation_failure(
    failure: AgentRunBudgetFailure | AgentRunToolFailureCircuit | None,
) -> Any | None:
    """Project a fixed budget code into the common generation failure type."""

    if failure is None:
        return None
    if isinstance(failure, AgentRunToolFailureCircuit):
        from .generation_error import tool_failure_circuit_open_failure

        return tool_failure_circuit_open_failure(
            family="agent_run",
            signature=failure.tool_name,
            reason=failure.reason,
        )
    from .generation_error import GenerationFailure

    tool_limit_message = "Run全体のツール呼び出し上限に達したため、自動処理を停止しました。"
    if failure.kind == "tool_calls":
        try:
            from ..services.agent_run_service import get_current_agent_run_id
            from .run_tool_guidance import stop_summary

            tool_limit_message = stop_summary(get_current_agent_run_id()) or tool_limit_message
        except Exception:
            pass

    return GenerationFailure(
        kind=(
            "run_budget_usage_unavailable"
            if failure.code == AGENT_RUN_TOKEN_USAGE_UNAVAILABLE_CODE
            else "run_budget_exceeded"
        ),
        user_message=(
            tool_limit_message
            if failure.kind == "tool_calls"
            else "Run全体のcost上限に達したため、自動処理を停止しました。"
            if failure.kind == "cost"
            else "Run全体のtoken usageを確認できないため、自動処理を停止しました。"
            if failure.kind == "usage_unavailable"
            else "Run全体のcost上限に達したため、自動処理を停止しました。"
            if failure.kind == "cost"
            else "Run全体のtoken上限に達したため、自動処理を停止しました。"
        ),
        technical_detail=failure.code,
    )


def safe_budget_failure_payload(
    failure: AgentRunBudgetFailure | AgentRunToolFailureCircuit | None,
) -> dict[str, Any] | None:
    """Return a content-free persistence payload for an allowlisted failure."""

    if failure is None:
        return None
    if failure.code not in {
        AGENT_RUN_TOKEN_BUDGET_CODE,
        AGENT_RUN_COST_BUDGET_CODE,
        AGENT_RUN_TOOL_CALL_BUDGET_CODE,
        AGENT_RUN_TOKEN_USAGE_UNAVAILABLE_CODE,
    }:
        return None
    return failure.to_dict()


_RUN_BUDGETS: dict[str, AgentRunBudgetLedger] = {}
_RUN_BUDGETS_LOCK = threading.RLock()
_SESSION_AGENT_RUN_BUDGET_ENABLED: ContextVar[bool] = ContextVar(
    "aoitalk_session_agent_run_budget_enabled",
    default=False,
)


def enable_session_agent_run_budget() -> Token:
    """Enable the run-wide limits for one trusted P4 Aoi Chat invocation."""

    return _SESSION_AGENT_RUN_BUDGET_ENABLED.set(True)


def reset_session_agent_run_budget(token: Token) -> None:
    _SESSION_AGENT_RUN_BUDGET_ENABLED.reset(token)


def resolve_agent_run_budget_limits(
    config: Any | None,
) -> tuple[int, int, int | None]:
    token_limit = _positive_limit(
        _config_get(config, "runtime.agent_run_max_total_tokens"),
        DEFAULT_AGENT_RUN_MAX_TOTAL_TOKENS,
    )
    tool_call_limit = _positive_limit(
        _config_get(config, "runtime.agent_run_max_tool_calls"),
        DEFAULT_AGENT_RUN_MAX_TOOL_CALLS,
    )
    cost_limit: int | None = None
    return token_limit, tool_call_limit, cost_limit


def local_work_rounds(client: Any, current: int) -> int:
    """Let the rolling intake window work within the existing work profile.

    Only for callers with no explicit tool-round override. Review, scoped
    request deadlines and per-invocation limits stay authoritative.
    """
    from .generation_policy import GenerationProfile, get_current_generation_policy

    config = getattr(client, "config", None)
    if (get_current_generation_policy().profile == GenerationProfile.REVIEW
            or _config_get(config, "agentic_completion.max_tool_rounds") is not None):
        return current
    ledger = get_agent_run_budget(client, config=config)
    if ledger is None or not ledger.progress_window:
        return current
    from .agentic_completion import DEFAULT_WORK_MAX_ROUNDS, AGENTIC_MAX_ROUNDS_CAP

    work = _positive_limit(_config_get(config, "agentic_completion.work_max_rounds"), DEFAULT_WORK_MAX_ROUNDS)
    return max(current, min(work, AGENTIC_MAX_ROUNDS_CAP))


def get_agent_run_budget(
    client: Any | None = None,
    *,
    run_id: str | None = None,
    config: Any | None = None,
    require_typed_agent: bool = True,
) -> AgentRunBudgetLedger | None:
    """Return the ledger for the current trusted AgentRun, creating it once.

    A reused Character client can serve concurrent Runs. Keying by the trusted
    Run id keeps their counters separate while review/tool continuations under
    the same id share one ledger.
    """

    normalized_run_id = str(run_id or "").strip()
    if not normalized_run_id:
        try:
            from ..services.agent_run_service import get_current_agent_run_id

            normalized_run_id = str(get_current_agent_run_id() or "").strip()
        except Exception:
            normalized_run_id = ""
    if not normalized_run_id:
        return None

    if config is None:
        config = getattr(client, "config", None)

    if require_typed_agent:
        try:
            from ..services.turn_context import get_turn_context

            turn = get_turn_context()
            typed_agent = bool(
                getattr(turn, "agent_id", None)
                or getattr(turn, "agent_revision_id", None)
                or getattr(turn, "agent_execution_binding", None)
                or getattr(client, "agent_id", None)
                or getattr(client, "agent_revision_id", None)
                or _SESSION_AGENT_RUN_BUDGET_ENABLED.get()
            )
        except Exception:
            typed_agent = bool(
                getattr(client, "agent_id", None)
                or getattr(client, "agent_revision_id", None)
            )
        if not typed_agent:
            return None

    token_limit, tool_call_limit, cost_limit = resolve_agent_run_budget_limits(config)
    # The model name says nothing about the transport. A remote OpenAI
    # compatible endpoint must retain the ordinary fixed budget.
    from ..services.outbound_privacy_service import provider_classification

    provider = getattr(client, "provider_label", "")
    endpoint = (getattr(client, "base_url", None)
                or getattr(getattr(client, "client", None), "base_url", None)
                or getattr(getattr(client, "_openai_client", None), "base_url", ""))
    local = bool(endpoint) and provider_classification(str(provider), base_url=str(endpoint)) == "local"
    implicit = _config_get(config, "runtime.agent_run_max_tool_calls") is None
    implicit_tokens = _config_get(config, "runtime.agent_run_max_total_tokens") is None
    with _RUN_BUDGETS_LOCK:
        ledger = _RUN_BUDGETS.get(normalized_run_id)
        if ledger is None:
            ledger = AgentRunBudgetLedger(
                run_id=normalized_run_id,
                token_limit=token_limit,
                tool_call_limit=tool_call_limit,
                cost_limit_micros=cost_limit,
                local=local,
                progress_window=implicit,
                implicit_tokens=implicit_tokens,
            )
            _RUN_BUDGETS[normalized_run_id] = ledger
        else:
            keep_window = local and implicit and implicit_tokens and ledger._renew_local_input
            ledger.tighten(
                token_limit=None if keep_window else token_limit,
                tool_call_limit=None if implicit and local else tool_call_limit,
                cost_limit_micros=cost_limit,
            )
        return ledger


def discard_agent_run_budget(run_id: str | None) -> None:
    normalized = str(run_id or "").strip()
    if normalized:
        with _RUN_BUDGETS_LOCK:
            _RUN_BUDGETS.pop(normalized, None)


def peek_agent_run_budget(run_id: str | None) -> AgentRunBudgetLedger | None:
    normalized = str(run_id or "").strip()
    if not normalized:
        return None
    with _RUN_BUDGETS_LOCK:
        return _RUN_BUDGETS.get(normalized)


def reset_agent_run_budgets_for_tests() -> None:
    """Clear the process-local ledger registry for isolated tests."""

    with _RUN_BUDGETS_LOCK:
        _RUN_BUDGETS.clear()
