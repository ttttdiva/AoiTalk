from __future__ import annotations

from typing import Mapping

from .types import AttemptResult, FailureClass, RouteEntry, RoutePlan, SideEffects
from .routing import auth_route_key, route_allowance


def campaign_seen(plan: RoutePlan, cursor: int) -> bool:
    seen = False
    # edition:personal begin free-team
    seen = any(
        entry.provider == "hiapi"
        and entry.options.get("route_billing") == "free"
        and entry.options.get("campaign") == "hiapi-bf2026"
        for entry in plan.entries[:cursor + 1]
    )
    # edition:personal end free-team
    return seen


def is_paid_entry(entry: RouteEntry) -> bool:
    # Old serialized plans can contain a free label for a direct Gemini key.
    return (
        "paid" in (entry.options.get("billing"), entry.options.get("route_billing"))
        or (entry.executor == "api_llm" and str(entry.provider or "").casefold() == "gemini")
    )


def requires_free_fallback(executor: str, pool: str | None) -> bool:
    if executor in {
        # edition:personal begin personal-ai
        "muse",
        # edition:personal end personal-ai
        "cue",
    }:
        return True
    if executor == "pool":
        from src.llm.gemini_free_models import BY_POOL
        return pool in BY_POOL
    return False


def automatic_paid_fallback_blocked(plan: RoutePlan, index: int) -> bool:
    """Protect Free Team and campaign routes in new and persisted plans."""
    if index <= 0 or not is_paid_entry(plan.entries[index]):
        return False
    if any(requires_free_fallback(previous.executor, previous.pool) for previous in plan.entries[:index]):
        # Prepaid routes the owner switched on (HiAPI/DeepInfra balance) stay
        # reachable after a free pool/cue route fails; other paid routes do not.
        if not (plan.entries[index].options.get("prepaid_auto") is True
                and plan.entries[index].options.get("paid_permitted") is True):
            return True
    entry = plan.entries[index]
    if entry.options.get("gemini_credit_auto") or (entry.executor == "api_llm" and entry.provider == "gemini"):
        return True
    if entry.options.get("prepaid_auto") is True:
        return not (plan.allow_paid_fallback and entry.options.get("paid_permitted") is True)
    return (
        not plan.allow_paid_fallback
        or campaign_seen(plan, index - 1)
        or any(entry.executor == "pool" for entry in plan.entries[:index])
        or any(is_paid_entry(entry) and not entry.options.get("paid_permitted")
               for entry in plan.entries[1:index + 1])
    )


def _quota_blocked(entry: RouteEntry) -> bool:
    from . import quota_status
    from .team_composition import route_id

    ident = route_id(entry.executor, entry.provider)
    return quota_status.exhausted(quota_status.cached(), ident, entry.model,
                                  billing=entry.options.get("billing"), scope=entry.options.get("quota_scope"))


def is_model_failure(entry: RouteEntry, failure_class: FailureClass | str | None, error, result) -> bool:
    """A model failure leaves other models on the same allowance eligible."""
    from . import quota_status
    from .team_composition import route_id

    # edition:personal begin personal-ai
    if entry.executor == "muse" and isinstance(result, Mapping) and result.get("muse_vm_unavailable_before_send"):
        return False
    # edition:personal end personal-ai
    failure = getattr(failure_class, "value", failure_class)
    if failure in {FailureClass.QUOTA_EXHAUSTED.value, FailureClass.RATE_LIMITED.value}:
        return quota_status.model_specific_limit(route_id(entry.executor, entry.provider), entry.model, error, result)
    return failure in {
        FailureClass.INVALID_OUTPUT.value, FailureClass.CONTEXT_LENGTH.value, FailureClass.TOOL_DENIED.value,
        FailureClass.UNAVAILABLE.value, FailureClass.TIMEOUT_PRE_EFFECT.value,
        FailureClass.ETHICS_FILTER_DECLINED.value, FailureClass.PERMANENT.value,
        FailureClass.AUTHENTICATION.value,
    }


def _allowances(entry: RouteEntry) -> frozenset:
    # New plans carry all windows, including overlapping short and weekly
    # allowances. Older frozen plans may only record the executor's scope.
    pools = (entry.options.get("ledger") or {}).get("allowance_ids")
    if pools:
        return frozenset(pools)
    scope = route_allowance(entry)
    return frozenset({scope}) if scope else frozenset()


def remaining_routes(plan: RoutePlan, cursor: int, *, model_failure: bool = False):
    """Without a model-specific failure, keep the conservative frozen-plan boundary."""
    attempted = [(entry.model, _allowances(entry)) for entry in plan.entries[:cursor + 1]]
    spent = {key for _, pools in attempted for key in pools}
    current = attempted[-1][1]
    for index, entry in enumerate(plan.entries[cursor + 1:], cursor + 1):
        pools = _allowances(entry)
        overlap = pools & spent
        if overlap:
            if not model_failure or not overlap <= current:
                continue
        if not _quota_blocked(entry):
            yield index, entry


def next_route(
    plan: RoutePlan,
    cursor: int,
    skip_scopes: set[str] | frozenset[str] = frozenset(),
    skip_executors: set[str] | frozenset[str] = frozenset(),
    *,
    forbid_paid: bool = False,
    model_failure: bool = False,
    skip_models: set[str] | frozenset[str] = frozenset(),
) -> tuple[RouteEntry, int] | None:
    """Find the next route, respecting quota scopes and the paid boundary.

    Frozen route options carry ``quota_scope`` and ``billing`` resolved from
    executor capabilities. The cursor identifies the current attempt.
    When ``forbid_paid`` is True, paid entries are skipped rather than stopping
    the scan so non-paid reserve routes behind them remain reachable.
    """
    if not 0 <= cursor < len(plan.entries):
        return None
    for index, entry in remaining_routes(plan, cursor, model_failure=model_failure):
        if entry.options.get("quota_scope") in skip_scopes or auth_route_key(entry) in skip_executors:
            continue
        if skip_models:
            from . import model_selection

            canonical = model_selection.scope_model_for_route(entry.model, entry.executor, entry.provider)
            if canonical in skip_models or model_selection.model_family(entry.model) in skip_models:
                continue
        if automatic_paid_fallback_blocked(plan, index):
            continue
        if forbid_paid and is_paid_entry(entry):
            continue
        return entry, index
    return None


def should_fallback(
    result: AttemptResult,
    plan: RoutePlan,
    cursor: int,
    skip_scopes: set[str] | frozenset[str] = frozenset(),
    skip_executors: set[str] | frozenset[str] = frozenset(),
    *,
    allow_timeout_fallback: bool = False,
    allow_response_timeout_fallback: bool = True,
    allow_unresolved_toolless_timeout: bool = False,
) -> bool:
    if isinstance(result.evidence, Mapping) and result.evidence.get("remote_turn_unresolved") is True:
        if not (allow_unresolved_toolless_timeout
                and result.evidence.get("remote_turn_without_tools") is True
                and result.failure_class == FailureClass.TIMEOUT):
            return False
    is_response_timeout = bool((result.evidence or {}).get("response_timeout")) if isinstance(result.evidence, Mapping) else False
    if is_response_timeout and not allow_response_timeout_fallback:
        return False
    timeout_allowed = allow_timeout_fallback and result.failure_class == FailureClass.TIMEOUT
    if (
        result.succeeded
        or result.failure_class == FailureClass.BUDGET_EXCEEDED
        or (
            result.failure_class != FailureClass.AUTHENTICATION
            and result.failure_class not in plan.fallback_on
            and not timeout_allowed
        )
        or result.side_effects == SideEffects.COMMITTED
    ):
        return False
    if not 0 <= cursor < len(plan.entries):
        return False
    scope = plan.entries[cursor].options.get("quota_scope")
    skipped = set(skip_scopes)
    executors = set(skip_executors)
    model_failure = is_model_failure(plan.entries[cursor], result.failure_class, result.error_message, result.evidence)
    if scope and not model_failure and result.failure_class in {FailureClass.QUOTA_EXHAUSTED, FailureClass.RATE_LIMITED} and (
        plan.entries[cursor].executor != "antigravity"
    ):
        skipped.add(scope)
    if result.failure_class == FailureClass.AUTHENTICATION:
        executors.add(auth_route_key(plan.entries[cursor]))
    if (result.failure_class == FailureClass.QUOTA_EXHAUSTED
            and result.evidence.get("provider_quota_blocked") == "openai"
            and auth_route_key(plan.entries[cursor]) == "api_llm:openai"):
        executors.add("api_llm:openai")
    forbid_paid = bool(
        timeout_allowed
        or is_response_timeout
        or (result.evidence or {}).get("cli_unclassified_exit") is True
    )
    skip_models = frozenset()
    if result.failure_class == FailureClass.ETHICS_FILTER_DECLINED and isinstance(result.evidence, Mapping):
        skip_models = frozenset(
            str(model) for model in result.evidence.get("ethics_filter_excluded_models") or () if model)
    following = next_route(plan, cursor, skipped, executors, forbid_paid=forbid_paid,
                           model_failure=model_failure, skip_models=skip_models)
    if following is None:
        return False
    if forbid_paid and following[0].options.get("billing") == "paid":
        # A timeout fallback never moves a step onto a paid route (no paid API use).
        return False
    return True
