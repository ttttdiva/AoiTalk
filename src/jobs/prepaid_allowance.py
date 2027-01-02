"""Paid permission per provider, live balances and monthly grant routing."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from .team_composition import setting

BILLING_KEY = "agent_jobs.provider_billing"
#: Prepaid APIs. The owner switches them on or off like every other route.
AUTO_PROVIDERS = frozenset({
    # edition:personal begin free-team
    "hiapi",
    # edition:personal end free-team
    "deepseek",
    "deepinfra",
    "kimi",
})
PLAN_PROVIDERS = frozenset({"openai", "anthropic"})

LIVE_ENDPOINTS = {
    # edition:personal begin free-team
    "hiapi": ("https://api.hiapi.ai/v1/account/balance", "hiapi_api_key", "HIAPI_API_KEY"),
    # edition:personal end free-team
    "deepseek": ("https://api.deepseek.com/user/balance", "deepseek_api_key", "DEEPSEEK_API_KEY"),
    "deepinfra": ("https://api.deepinfra.com/payment/checklist", "deepinfra_api_key", "DEEPINFRA_TOKEN"),
    "kimi": ("https://api.moonshot.ai/v1/users/me/balance", "kimi_api_key", "MOONSHOT_API_KEY"),
}
#: Less than this may not pay for one more request.
SMALLEST_BALANCE = 0.1
_BALANCE_MAX_AGE = timedelta(hours=24)


def billing_of(paused: Any) -> dict[str, str]:
    """A prepaid API has no use but a paid one, so the switch of the route is the permission too."""
    return {ident: "free" if ident in paused else "paid" for ident in sorted(AUTO_PROVIDERS)}


def money(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation):
        return None
    return amount if amount.is_finite() and 0 <= amount <= 1_000_000 else None


def is_plan_credit(provider: Any) -> bool:
    return provider in PLAN_PROVIDERS


def effective_billing(config: Any, policy: Any = None) -> dict[str, str]:
    """Only an explicit permission of a prepaid API can authorize spending personal funds."""
    base = setting(config, BILLING_KEY, {}) if policy is None else policy
    result = {p: mode if p in AUTO_PROVIDERS else "free" for p, mode in base.items()} if isinstance(base, Mapping) else {}
    result["gemini"] = "free"
    return result


def credit_active(config: Any, provider: str, *, model: str | None = None, now=None) -> bool:
    # edition:personal begin free-team
    from src.services.credit_allowance import route_open
    return provider in PLAN_PROVIDERS and route_open(config, provider, model=model, now=now)
    # edition:personal end free-team
    return False


def balance_left(provider: str) -> bool | None:
    """Whether the account still has money in it. None: that is not known, and then nothing is bought."""
    from . import quota_status
    seen = quota_status.cached().get(f"paid:{provider}")
    if (seen is None or seen.available_credit_usd is None or seen.observed_at is None
            or datetime.now(timezone.utc) - seen.observed_at > _BALANCE_MAX_AGE):
        return None
    return seen.available_credit_usd > SMALLEST_BALANCE


def enabled_for(config: Any, provider: str, *, billing: Mapping[str, str] | None = None,
                model: str | None = None) -> bool:
    if provider in AUTO_PROVIDERS:
        from . import quota_status
        return (effective_billing(config, billing).get(provider) == "paid" and balance_left(provider) is True
                and not quota_status.exhausted(quota_status.cached(), provider, model, billing="paid"))
    return credit_active(config, provider, model=model)


def balance_key(config: Any, provider: str) -> str:
    """The configured API key of a provider with a balance endpoint, else empty."""
    if provider not in LIVE_ENDPOINTS:
        return ""
    _url, config_key, env_key = LIVE_ENDPOINTS[provider]
    return str(setting(config, config_key) or os.getenv(env_key) or "")


async def live_balance(config: Any, provider: str) -> Decimal | None:
    """Read only documented account-balance endpoints, never inference."""
    key = balance_key(config, provider)
    if not key:
        return None
    url = LIVE_ENDPOINTS[provider][0]
    import httpx
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            response = await client.get(url, headers={"Authorization": "Bearer " + key})
            response.raise_for_status()
            raw = response.json()
        # edition:personal begin free-team
        if provider == "hiapi":
            return money(raw.get("balance_usd")) if raw.get("currency") == "USD" else None
        # edition:personal end free-team
        if provider == "deepinfra":
            # Stripe reports credit as a negative account balance.
            balance = Decimal(str(raw["stripe_balance"]))
            return money(max(-balance, Decimal(0))) if balance.is_finite() else None
        if provider == "kimi":
            return money(max(Decimal(str(raw["data"]["available_balance"])), Decimal(0)))
        if raw.get("is_available") is False:
            return Decimal(0)
        return next((money(item.get("total_balance")) for item in raw.get("balance_infos", [])
                     if item.get("currency") == "USD"), None)
    except Exception:
        return None
