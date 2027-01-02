"""Non-billable chat selection, independent of AoiDots registration cleanup.

The selector does not change the user's normal route or enable a provider.
Every concrete API route still goes through its existing billing guard.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..llm.gemini_free_models import MODELS

GEMINI_CHAT_POOLS = {item.pool_id: (item.candidate_id, item.id) for item in MODELS}


def _chat_entries(config: Any):
    """Preserve chat's free gateways without registering them as Job candidates."""
    from ..jobs.model_ledger import ledger

    entries = ledger(config)
    yield from entries
    # edition:personal begin free-team
    from ..jobs.model_catalog import RETIRED_ROUTES, ROUTE_MODELS
    from ..jobs.model_ledger import LedgerEntry, free_cloud_ledger_id
    from ..llm.provider_extensions import PROVIDERS

    registered = {row.id for row in entries}
    scores = {row.model_id: row.score for row in entries}
    for provider in PROVIDERS.values():
        if provider.id == "vercel-credits" or provider.cost_tier == "promo_credit":
            continue
        for model in provider.models:
            ident = free_cloud_ledger_id(provider.id, model.id)
            if ident in registered or ident not in RETIRED_ROUTES:
                continue
            model_id = ROUTE_MODELS[ident]
            yield LedgerEntry(
                ident, model.label, provider.id, {"kind": "llm", "provider": provider.id, "model": model.id},
                provider.cost_tier, provider.concurrency, enabled=True, model_id=model_id, score=scores.get(model_id),
            )
    # edition:personal end free-team


def _chat_order(preferred: int, score: int | None, ident: str):
    return preferred, score is None, -(score or 0), ident


def free_chat_model_rows(config: Any, *, gemini_rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    from ..jobs import quota_status
    from ..jobs.team_composition import api_route_allowed, is_enabled
    from ..jobs.executors.registry import executor_id_for_provider
    from ..jobs.team_detection import detect_providers
    from ..llm import provider_extensions
    from .model_roles_service import route_billing_class

    now = datetime.now(timezone.utc)
    statuses = quota_status.cached()
    providers = {item["id"]: item for item in detect_providers(config)}
    rows = []
    seen = set()
    for entry in _chat_entries(config):
        route = dict(entry.route)
        provider, model = route.get("provider"), route.get("model")
        if route.get("kind") != "llm" or not provider or not model:
            continue
        # Do not infer zero cost from a subscription, a paid credit balance,
        # a local GPU, or an unverified provider's marketing name.
        if provider not in {
            "openai",
            "openrouter",
            # edition:personal begin free-team
            "hiapi",
            # edition:personal end free-team
            "opencode-free-cli",
        } and not provider_extensions.is_extension_provider(provider):
            continue
        if route.get("billing") == "paid" or route_billing_class(config, route) != "free":
            continue
        # Vercel's ordinary metered models use a separate monthly credit,
        # not the zero-priced model pool.
        if provider == "vercel-credits" or entry.cost_tier == "promo_credit":
            continue
        if provider == "openai":
            free_group = None
            # edition:personal begin free-team
            from .free_team_service import complimentary_model_group
            free_group = complimentary_model_group(model)
            # edition:personal end free-team
            if free_group is None:
                continue
        if provider == "openrouter" and model != "openrouter/free" and not model.endswith(":free"):
            continue
        # edition:personal begin free-team
        if provider == "hiapi":
            # Only the explicitly verified campaign route is free.
            if route.get("billing") != "free" or not api_route_allowed(config, route, {}):
                continue
        # edition:personal end free-team
        if provider in {"openai", "openrouter"}:
            route.pop("billing", None)
        key = (provider, model)
        if key in seen:
            continue
        seen.add(key)
        executor = executor_id_for_provider(provider)
        reason = None
        if not entry.enabled or not is_enabled(config, executor, provider):
            reason = "disabled"
        # edition:personal begin free-team
        elif provider_extensions.is_extension_provider(provider):
            reason = provider_extensions.unavailable_reason(config, provider)
        # edition:personal end free-team
        if reason is None and not api_route_allowed(config, route, {}):
            reason = "free_route_unavailable"
        if reason is None and providers.get(entry.executor, {}).get("available") is False:
            reason = "provider_unavailable"
        quota = quota_status.for_route(statuses, entry.executor, model, billing="free", now=now)
        remaining = quota_status.subscription_headroom(quota, now)
        exhausted = remaining == 0 or quota_status.exhausted(statuses, entry.executor, model, billing="free", now=now)
        if exhausted and reason is None:
            reason = "quota_exhausted"
        # Explicit requested top choices, then the shared general-purpose
        # assessment. Newly registered free-only providers join automatically.
        preferred = 0 if provider == "openai" and model == "gpt-6.1-sol" else (
            1 if "opencode" in provider and "deepseek" in model.lower()
            and "4.1" in model else 2)
        rows.append({
            "label": entry.label, "provider": provider, "model": model,
            "effort": route.get("effort"), "score": entry.score, "route": route,
            "eligible": reason is None, "reason": reason,
            "remaining_ratio": remaining,
            "resets_at": quota.resets_at.isoformat() if quota and quota.resets_at else None,
            "_order": _chat_order(preferred, entry.score, entry.id),
        })
    rows.extend(gemini_rows or [])
    rows.sort(key=lambda item: item["_order"])
    return [{**{k: v for k, v in item.items() if k != "_order"}, "rank": index}
            for index, item in enumerate(rows, 1)]


async def gemini_free_chat_rows(config: Any, session: Any) -> list[dict[str, Any]]:
    """Use local configuration and actual cooldowns only."""
    # edition:personal begin free-team
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload
    from ..memory.models.free_team import FreeTeamCandidateModel
    from .free_team_service import (
        _candidate_matches, _credential_api_key, _gemini_evidence_status,
        _gemini_free_model_supported, _utcnow,
    )
    now = _utcnow()
    ids = [item.candidate_id for item in MODELS]
    from ..jobs.model_ledger import ledger
    score_rows = {row.id: row for row in ledger(config)}
    candidates = {item.id: item for item in (await session.execute(
        select(FreeTeamCandidateModel).where(FreeTeamCandidateModel.id.in_(ids))
        .options(selectinload(FreeTeamCandidateModel.credential_profile))
    )).scalars()}
    rows = []
    for spec in MODELS:
        pool_id, candidate_id, model = spec.pool_id, spec.candidate_id, spec.id
        candidate = candidates.get(candidate_id)
        ledger_row = score_rows[spec.ledger_id]
        remaining = None
        resets_at = None
        reason = "provider_unavailable"
        if not ledger_row.enabled:
            reason = "disabled"
        elif candidate is not None and candidate.credential_profile is not None and getattr(candidate.credential_profile, "enabled", True) is False:
            reason = "credential_disabled"
        elif candidate is not None and getattr(candidate, "cooldown_until", None) and candidate.cooldown_until > now:
            reason = "quota_exhausted"
            resets_at = candidate.cooldown_until.replace(tzinfo=timezone.utc).isoformat()
        elif not _gemini_free_model_supported(model, now):
            reason = "model_not_free"
        elif (candidate is not None and candidate.provider == "gemini" and candidate.model == model
              and candidate.credential_profile_id == "gemini-free" and candidate.credential_profile is not None
              and _candidate_matches(candidate, candidate.credential_profile,
                  candidate_patterns=(candidate_id,), required_capabilities={"text"}, now=now,
                  config=config, strict_complimentary_only=True)):
            _, evidence = await _gemini_evidence_status(
                session, candidate.credential_profile, _credential_api_key(candidate.credential_profile, config),
                now, config=config, model=model,
            )
            reason = None if evidence.get("eligible") else str(evidence.get("reason") or "credential_unverified")
        rows.append({"label": f"{spec.label}（Gemini API 無料枠）", "provider": "gemini", "model": model,
                     "effort": None, "score": ledger_row.score, "rpm": spec.rpm, "rpd": spec.rpd,
                     "route": {"kind": "pool", "provider": "routing-profile", "model": "free-team", "pool_id": pool_id},
                     "eligible": reason is None, "reason": reason, "remaining_ratio": remaining,
                     "resets_at": resets_at, "_order": _chat_order(2, ledger_row.score, candidate_id)})
    return rows
    # edition:personal end free-team
    return []
