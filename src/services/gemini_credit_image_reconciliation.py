"""Retain a conservative Cloud Billing upper bound for one legacy image call."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.ecc_models import TokenUsage
from .pricing.providers import canonical_provider


_LEGACY_IMAGE_MODEL = "gemini-3-pro-image-preview"
_ESTIMATE_RULE = "gemini:legacy-image:admin-cloud-billing-upper-bound"


class GeminiImageReconciliationError(RuntimeError):
    def __init__(self, code: str, status_code: int = 409):
        super().__init__(code)
        self.status_code = status_code


async def reconcile_legacy_gemini_image_usage(
    session: AsyncSession,
    usage_id: UUID,
    *,
    period_start: datetime,
    period_end: datetime,
    billing_report_ref: str,
    upper_bound_usd: Decimal,
    actor: str,
) -> dict:
    """Record an administrator's finalized-report estimate inside the caller's transaction."""
    now = datetime.now(timezone.utc)
    start = period_start.astimezone(timezone.utc)
    end = period_end.astimezone(timezone.utc)
    if not start < end <= now:
        raise GeminiImageReconciliationError("invalid_billing_period", 422)

    usage = await session.scalar(select(TokenUsage).where(TokenUsage.id == usage_id).with_for_update())
    if usage is None:
        raise GeminiImageReconciliationError("gemini_image_usage_not_found", 404)
    models = (usage.model, usage.requested_model, usage.resolved_model)
    if (
        canonical_provider(usage.provider) != "gemini"
        or usage.request_type != "image"
        or usage.metrics_source != "gemini.usage_metadata"
        or not usage.total_tokens or usage.total_tokens < 0
        or usage.quota_reservation_id is not None
        or not (usage.requested_model or usage.model)
        or not all(model.removeprefix("models/") == _LEGACY_IMAGE_MODEL for model in models if model)
    ):
        raise GeminiImageReconciliationError("legacy_gemini_image_usage_required")
    if usage.created_at is None or not start.replace(tzinfo=None) <= usage.created_at < end.replace(tzinfo=None):
        raise GeminiImageReconciliationError("gemini_image_usage_outside_billing_period")

    evidence = {
        "source": "administrator_google_cloud_billing_finalized_report",
        "report_reference_sha256": hashlib.sha256(billing_report_ref.encode("ascii")).hexdigest(),
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "upper_bound_usd": format(upper_bound_usd.normalize(), "f"),
    }
    previous = usage.pricing_reconciliation
    if previous is not None:
        if (
            not all(previous.get(key) == value for key, value in evidence.items())
            or usage.pricing_status != "estimated"
            or usage.list_total_cost != upper_bound_usd
        ):
            raise GeminiImageReconciliationError("gemini_image_pricing_already_reconciled")
    else:
        if (
            usage.pricing_status not in {None, "", "unknown"}
            or usage.provider_reported_cost is not None
            or usage.list_total_cost not in {None, Decimal("0")}
        ):
            raise GeminiImageReconciliationError("unpriced_gemini_image_usage_required")
        usage.pricing_status = "estimated"
        usage.pricing_rule_id = _ESTIMATE_RULE
        usage.list_total_cost = upper_bound_usd
        usage.total_cost = float(upper_bound_usd)
        usage.pricing_reconciliation = {**evidence, "actor": actor, "recorded_at": now.isoformat()}

    return {
        "usage_id": usage_id,
        "model": _LEGACY_IMAGE_MODEL,
        "pricing_status": "estimated",
        "budget_charge_usd": upper_bound_usd,
        "idempotent_replay": previous is not None,
    }
