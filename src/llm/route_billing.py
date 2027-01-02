"""Request-local billing policy for explicit model routes."""
from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any

COMPLIMENTARY_SOL_MODEL = "gpt-6.1-sol"


class RouteBillingScope(str, Enum):
    COMPLIMENTARY_SOL = "complimentary_sol"


def is_complimentary_sol_route(route: Mapping[str, Any]) -> bool:
    # Only server-built routes carry the enum member. Raw route data can only
    # contain its string value, which cannot opt in to this policy.
    return (route.get("billing") != "paid"
            and route.get("billing_scope") is RouteBillingScope.COMPLIMENTARY_SOL
            and route.get("provider") == "openai"
            and route.get("model") == COMPLIMENTARY_SOL_MODEL)


def explicit_output_limit(*limits: Any) -> int | None:
    """Apply only actual caller/route limits; absence means provider default."""
    values = [value for value in limits if type(value) is int and value > 0]
    return min(values) if values else None


def _get(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, Mapping):
        if key in config:
            return config[key]
        value: Any = config
        for part in key.split('.'):
            if not isinstance(value, Mapping) or part not in value:
                return default
            value = value[part]
        return value
    getter = getattr(config, "get", None)
    return getter(key, default) if callable(getter) else default


def requires_openai_usage_observation(config: Any, model: str | None) -> bool:
    return (model == COMPLIMENTARY_SOL_MODEL
            and _get(config, "route_billing.require_openai_observation", False) is True)


def paid_permission_guidance(feature: str, provider_label: str) -> str:
    return f"{feature}は従量課金が許可されていないため使えません（{provider_label}）。"


def _permissions(config: Any) -> Any:
    """Only explicit provider permissions can authorize paid routes."""
    permissions = _get(config, "agent_jobs.provider_billing", {})
    try:
        from ..jobs.prepaid_allowance import effective_billing
        return effective_billing(config, permissions if isinstance(permissions, Mapping) else {})
    except Exception:
        return {}


def route_funding(config: Any, provider: str, model: str | None) -> str | None:
    """Select the ledger, never authorize a send from this marker alone."""
    marker = _get(config, "route_billing.paid_route")
    if provider == "anthropic":
        return "granted_credit"
    if provider == "openai" and isinstance(marker, Mapping) and marker.get("provider") == provider:
        if not model or marker.get("model") != model:
            mismatch: Exception = RuntimeError("credit_model_mismatch")
            # edition:personal begin free-team
            from src.services.free_team_service import FreeTeamUnavailableError
            mismatch = FreeTeamUnavailableError("credit_model_mismatch")
            # edition:personal end free-team
            raise mismatch
        return "granted_credit"
    return None


def provider_paid_permitted(config: Any, provider: str) -> bool:
    permissions = _permissions(config)
    return isinstance(permissions, Mapping) and permissions.get(provider) == "paid"


def paid_send_permitted(config: Any, provider: str, model: str | None) -> bool:
    marker = _get(config, "route_billing.paid_route")
    permissions = _permissions(config)
    return bool(isinstance(marker, Mapping) and isinstance(permissions, Mapping)
                and provider in {
                    "openai",
                    "openrouter",
                    # edition:personal begin free-team
                    "hiapi",
                    # edition:personal end free-team
                }
                and marker.get("provider") == provider
                and str(model or "").strip()
                and str(marker.get("model") or "").strip() == str(model or "").strip()
                and permissions.get(provider) == "paid")


def main_billing_matches(config: Any, provider: str, model: str) -> bool:
    marker = _get(config, "llm_billing")
    return bool(isinstance(marker, Mapping) and marker.get("provider") == provider
                and str(model or "").strip()
                and str(marker.get("model") or "").strip() == str(model or "").strip())


from .manager import TargetConfig


# 保存先の設定へ書き戻さず、この呼び出しの中だけに置くキー。
_EXTRA_LOCAL_KEYS: frozenset[str] = frozenset()
# edition:personal begin free-team
_EXTRA_LOCAL_KEYS = frozenset({"route_billing.hiapi_campaign"})
# edition:personal end free-team


class BillingConfig(TargetConfig):
    def set(self, key: str, value: Any) -> None:
        if key in {"openai.billing_mode", "openrouter.billing_mode", "route_billing.paid_route", "route_billing.require_openai_observation"} or key in _EXTRA_LOCAL_KEYS:
            super().set(key, value)
        elif hasattr(self._base, "set"):
            self._base.set(key, value)
        elif isinstance(self._base, dict):
            self._base[key] = value
        else:
            super().set(key, value)

    def __copy__(self) -> Any:
        result = type(self)(self._base, self._overrides.copy())
        object.__setattr__(result, "_billing_base", self._billing_base)
        return result

    def __deepcopy__(self, memo: dict) -> Any:
        import copy
        result = type(self)(self._base, copy.deepcopy(self._overrides, memo))
        object.__setattr__(result, "_billing_base", self._billing_base)
        memo[id(self)] = result
        return result


def apply_route_billing(config: Any, route: Mapping[str, Any]) -> Any:
    provider = str(route.get("provider") or "").strip().lower()
    model = str(route.get("model") or "").strip()
    paid = route.get("billing") == "paid" and provider in {
        "openai",
        "anthropic",
        # edition:personal begin free-team
        "hiapi",
        # edition:personal end free-team
    }
    campaign = None
    # edition:personal begin free-team
    if provider == "hiapi" and (route.get("billing") == "free" or "campaign" in route):
        campaign = ("hiapi-bf2026" if model == "deepseek-v4.1-flash"
                    and route.get("billing") == "free"
                    and route.get("campaign") == "hiapi-bf2026" else "invalid")
    # edition:personal end free-team
    require_observation = is_complimentary_sol_route(route)
    result = BillingConfig(config, {"openai.billing_mode": "complimentary", "openrouter.billing_mode": "free",
                                  # edition:personal begin free-team
                                  "route_billing.hiapi_campaign": campaign,
                                  # edition:personal end free-team
                                  "route_billing.require_openai_observation": require_observation,
                                  "route_billing.paid_route": {"provider": provider, "model": model} if paid and model else None})
    object.__setattr__(result, "_billing_base", config)
    return result


def apply_main_route_billing(config: Any, route: Mapping[str, Any]) -> Any:
    # edition:personal begin free-team
    if (route.get("provider") == "hiapi" and not route.get("billing")
            and "campaign" not in route and provider_paid_permitted(config, "hiapi")):
        route = {**route, "billing": "paid"}
    # edition:personal end free-team
    return apply_route_billing(config, route)
