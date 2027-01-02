"""Billing checks for settings that select an explicit LLM route."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..jobs.team_composition import api_route_allowed, setting
from ..llm.deployment_resolver import canonical_model_for_provider
from .model_roles_service import route_billing_class


_CLASSES = ("vision", "audio", "clip_ingest", "clip_ingest_strong", "project_automation")


def paid_refusal(provider: str) -> str:
    """Name the switch only for the providers that have one."""
    from ..jobs.prepaid_allowance import AUTO_PROVIDERS
    from ..jobs.team_detection import LABELS

    label = LABELS.get(provider) or {"claude": "Claude API"}.get(provider) or f"{provider} API"
    if provider in AUTO_PROVIDERS:
        return f"{label} は従量課金が許可されていません。AoiDots の 設定 › プロバイダー で従量課金を有効にしてください。"
    return f"{label} は従量課金では使えません。"


def settings_route_rejection(config: Any, provider: Any, model: Any) -> str | None:
    p = str(provider or "").strip().lower()
    m = str(model or "").strip()
    if p in {
        "",
        # edition:personal begin personal-ai
        "chatgpt-web",
        # edition:personal end personal-ai
        "mage_vl",
    }:
        return None
    from ..jobs.harness_routes import executor_id_for_provider
    from ..jobs.model_ledger import disabled_message, route_disabled_by

    if reason := route_disabled_by(config, executor_id_for_provider(p), p, m):
        return disabled_message(reason)
    if p == "openrouter":
        if not m or m.casefold() == "openrouter/free" or m.casefold().endswith(":free"):
            return None
        return f"{m} は従量課金のモデルのため、ここには設定できません（OpenRouter は無料のモデルだけを設定できます）。"
    route = {"kind": "llm", "provider": p, "model": m}
    billing_class = route_billing_class(config, route)
    if billing_class in {"local", "subscription"}:
        return None
    billing = setting(config, "agent_jobs.provider_billing", {})
    billing = billing if isinstance(billing, Mapping) else {}
    if p == "openai":
        allowed = api_route_allowed(config, route, billing)
    else:
        allowed = billing_class == "free" or billing.get(p) == "paid"
    if allowed:
        return None
    return paid_refusal(p)


def check_setting_changes(config: Any, changes: Mapping[str, Any]) -> str | None:
    def value(key: str, default: Any = None) -> Any:
        if key not in changes:
            return setting(config, key, default)
        raw = changes[key]
        if key.startswith("model_routing.classes.") and key.endswith(".inherit"):
            return raw if isinstance(raw, bool) else str(raw).lower() in ("true", "1", "yes")
        if key.startswith("model_routing.classes.") and key.endswith(".model"):
            return str(raw).strip()
        if key == "cloud_advisor.model":
            return "" if raw is None else str(raw).strip()
        return raw

    class Overlay:
        def get(self, key: str, default: Any = None) -> Any:
            return value(key, default)

    after_config = Overlay()

    def stored(key: str, default: Any = None) -> Any:
        return setting(config, key, default)

    def pair(prefix: str, getter: Any) -> tuple[str, str]:
        return (str(getter(f"{prefix}.provider", "") or "").strip().lower(),
                str(getter(f"{prefix}.model", "") or "").strip())

    def truthy(raw: Any) -> bool:
        return raw if isinstance(raw, bool) else str(raw).lower() in ("true", "1", "yes")

    def effective(name: str, getter: Any) -> tuple[str, str] | None:
        """The route this class actually uses; None while it follows the main model or is switched off."""
        prefix = f"model_routing.classes.{name}"
        route = pair(prefix, getter)
        if not route[0] or truthy(getter(f"{prefix}.inherit", False)):
            return None
        if name == "audio" and getter(f"{prefix}.engine", "") != "llm":
            return None
        if name == "project_automation" and getter(f"{prefix}.mode", "") == "inherit":
            return None
        return route

    # Compare the route in use before and after, not the raw fields: a pair changed while the class inherits
    # is checked at the moment inherit is switched off, so no order of single-key saves can slip a pair through.
    for name in _CLASSES:
        after = effective(name, value)
        if after is None or after == effective(name, stored):
            continue
        rejection = settings_route_rejection(after_config, *after)
        if rejection:
            return rejection

    prefix = "cloud_advisor"
    current = pair(prefix, stored)
    after = pair(prefix, value)
    if after != current:
        provider, model = after
        if not model:
            model = canonical_model_for_provider(after_config, provider)
        return settings_route_rejection(after_config, provider, model)
    return None
