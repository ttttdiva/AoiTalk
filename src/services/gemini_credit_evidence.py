"""Evaluate administrator-observed Google Console evidence for admission."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .gemini_credit_browser import GeminiCreditObservation


GEMINI_EVIDENCE_MAX_AGE_SECONDS = 86400
GOOGLE_ACCOUNT_EMAIL_PATTERN = r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$"
_EXPIRY_MARGIN = timedelta(minutes=15)
_USD_MICRO = Decimal("0.000001")
_JST = timezone(timedelta(hours=9))


def google_account_fingerprint(email: str) -> str:
    normalized = email.strip().lower()
    if len(normalized) > 254 or not re.fullmatch(GOOGLE_ACCOUNT_EMAIL_PATTERN, normalized):
        raise ValueError("google_account_unverified")
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _amount(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("invalid amount")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError("invalid amount")
    return result


def _base(payload: dict[str, Any], now: datetime, max_age_seconds: int) -> str:
    if not isinstance(payload, dict) or now.tzinfo is None or now.utcoffset() is None or max_age_seconds <= 0:
        return "invalid_evidence"
    if payload.get("verified") is not True or payload.get("complete") is not True:
        return "unverified_or_incomplete"
    if not isinstance(payload.get("project_id"), str) or not payload["project_id"].strip():
        return "missing_binding"
    observed = _time(payload.get("observed_at"))
    now = now.astimezone(timezone.utc)
    if observed > now or observed < now - timedelta(seconds=max_age_seconds):
        return "stale_evidence"
    return ""


def evaluate_free_evidence(
    payload: dict[str, Any], *, now: datetime,
    max_age_seconds: int = GEMINI_EVIDENCE_MAX_AGE_SECONDS,
) -> dict[str, Any]:
    """Free-key naming is insufficient: require verified project billing state."""
    try:
        reason = _base(payload, now, max_age_seconds)
        if not reason and (payload.get("free_tier_confirmed") is not True or payload.get("billing_disabled") is not True):
            reason = "project_not_free"
        result = {"eligible": not reason, "reason": reason}
        if not reason:
            result["valid_until"] = _time(payload["observed_at"]) + timedelta(seconds=max_age_seconds)
        return result
    except (TypeError, ValueError, OverflowError, AttributeError):
        return {"eligible": False, "reason": "invalid_evidence"}


def evaluate_credit_evidence(
    payload: dict[str, Any], *, credential_fingerprint: str, now: datetime,
    max_age_seconds: int = GEMINI_EVIDENCE_MAX_AGE_SECONDS,
) -> dict[str, Any]:
    """Estimate USD using fresh lower-bound FX and an external usage reserve."""
    def denied(reason: str) -> dict[str, Any]:
        return {"eligible": False, "available_usd": Decimal("0"), "reason": reason}

    try:
        reason = _base(payload, now, max_age_seconds)
        if reason:
            return denied(reason)
        if not isinstance(credential_fingerprint, str) or not credential_fingerprint or payload.get("credential_fingerprint") != credential_fingerprint:
            return denied("credential_changed")
        if payload.get("account_project_key_verified") is not True:
            return denied("unverified_or_incomplete")
        if not isinstance(payload.get("billing_account_id"), str) or not payload["billing_account_id"].strip():
            return denied("missing_binding")
        now = now.astimezone(timezone.utc)
        cutoff = now - timedelta(seconds=max_age_seconds)
        observed_at = _time(payload["observed_at"])
        valid_until = observed_at + timedelta(seconds=max_age_seconds)
        reserve = _amount(payload["external_reserve_usd"])
        if reserve <= 0:
            return denied("invalid_evidence")
        buckets = payload["buckets"]
        if not isinstance(buckets, list):
            return denied("invalid_evidence")
        total = Decimal("0")
        grant_ids = set()
        next_expiry = None
        for bucket in buckets:
            grant_id = bucket["grant_id"]
            if not isinstance(grant_id, str) or not grant_id.strip() or grant_id.casefold() in grant_ids:
                return denied("invalid_grant_id")
            grant_ids.add(grant_id.casefold())
            if not isinstance(bucket["gemini_api_eligible"], bool):
                return denied("invalid_evidence")
            amount = _amount(bucket["amount"])
            currency = bucket["currency"]
            if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
                return denied("invalid_evidence")
            expiry = _time(bucket["expires_at"])
            starts_at = _time(bucket["starts_at"]) if bucket.get("starts_at") else None
            if starts_at is not None and starts_at >= expiry:
                return denied("invalid_evidence")
            if not amount or not bucket["gemini_api_eligible"] or expiry <= now + _EXPIRY_MARGIN or (starts_at and starts_at > observed_at):
                continue
            if currency == "USD":
                rate = Decimal("1")
            else:
                rate = _amount(bucket["usd_per_unit_lower_bound"])
                fx_at = _time(bucket["fx_observed_at"])
                if bucket.get("fx_source") not in ("cloud_billing_export", "bank_quote"):
                    return denied("invalid_fx_source")
                if rate <= 0 or fx_at > now:
                    return denied("stale_fx")
                if bucket.get("fx_source") == "bank_quote":
                    from .gemini_credit_fx import BANK_QUOTE_MAX_AGE_DAYS, JST, published_quote_valid
                    if not published_quote_valid(fx_at.astimezone(JST).date(), now):
                        return denied("stale_fx")
                    valid_until = min(valid_until, fx_at + timedelta(days=BANK_QUOTE_MAX_AGE_DAYS))
                else:
                    if fx_at < cutoff:
                        return denied("stale_fx")
                    valid_until = min(valid_until, fx_at + timedelta(seconds=max_age_seconds))
            total += (amount * rate).quantize(_USD_MICRO, rounding=ROUND_FLOOR)
            valid_until = min(valid_until, expiry)
            next_expiry = min(next_expiry, expiry) if next_expiry else expiry
        return {
            "eligible": True, "available_usd": max(Decimal("0"), total - reserve),
            "reason": "", "next_expiry": next_expiry, "valid_until": valid_until,
        }
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError, AttributeError):
        return denied("invalid_evidence")


def reconcile_browser_credit(
    previous: dict[str, Any], observed: GeminiCreditObservation,
) -> dict[str, Any]:
    """Carry forward only grants and conversion terms previously confirmed by a person."""
    if (
        observed.project_id != previous["project_id"]
        or observed.billing_account_id != previous["billing_account_id"]
    ):
        raise ValueError("billing_scope_mismatch")

    first_sync = previous["source"] == "google_console_manual"
    prior_groups = defaultdict(list)
    browser_groups = defaultdict(list)
    public_ids = {row.grant_id for row in observed.rows if row.grant_id is not None}
    for bucket in previous["buckets"]:
        if bucket["gemini_api_eligible"] is not True:
            raise ValueError("credit_admin_confirmation_required")
        if bucket["grant_id"] in public_ids:
            key = ("id", bucket["grant_id"])
        elif first_sync:
            key = ("manual", bucket["currency"], _time(bucket["expires_at"]).astimezone(_JST).date(),
                   _amount(bucket["amount"]))
        else:
            key = ("row", bucket["browser_signature"])
        prior_groups[key].append(bucket)
    for row in observed.rows:
        original_amount = row.original_amount
        # Preserve signatures written when the browser parser used integers.
        signature_amount = (
            int(original_amount) if original_amount == int(original_amount)
            else format(original_amount.normalize(), "f")
        )
        signature = hashlib.sha256(json.dumps([
            row.title, row.currency, signature_amount, row.expires_on.isoformat(),
        ], ensure_ascii=False).encode("utf-8")).hexdigest()
        if row.grant_id is not None:
            key = ("id", row.grant_id)
        elif first_sync:
            key = ("manual", row.currency, row.expires_on, row.amount)
        else:
            key = ("row", signature)
        browser_groups[key].append((row, signature))

    if prior_groups.keys() != browser_groups.keys():
        raise ValueError("credit_admin_confirmation_required")
    buckets = []
    for key, prior in prior_groups.items():
        rows = browser_groups[key]
        if len(prior) != len(rows):
            raise ValueError("credit_admin_confirmation_required")
        if len(prior) > 1:
            # Assignment is ambiguous. Preserve multiplicity only if all terms are interchangeable.
            terms = ("starts_at", "expires_at", "usd_per_unit_lower_bound", "fx_observed_at", "fx_source")
            if len({tuple(bucket.get(field) for field in terms) for bucket in prior}) != 1:
                raise ValueError("credit_admin_confirmation_required")
        prior.sort(key=lambda bucket: (_amount(bucket["amount"]), bucket["grant_id"]))
        rows.sort(key=lambda item: (item[0].amount, item[1]))
        for bucket, (row, signature) in zip(prior, rows, strict=True):
            prior_expiry = _time(bucket["expires_at"])
            prior_amount = _amount(bucket["amount"])
            if (
                row.currency != bucket["currency"]
                or row.amount > prior_amount
                or (first_sync and (
                    prior_expiry.astimezone(_JST).date() != row.expires_on
                    or (key[0] != "id" and row.amount != prior_amount)
                ))
                or (not first_sync and signature != bucket.get("browser_signature"))
            ):
                raise ValueError("credit_admin_confirmation_required")
            buckets.append({
                **bucket, "amount": str(row.amount),
                "expires_at": min(prior_expiry, row.expires_at).isoformat(),
                "browser_signature": signature,
            })
    return {
        **previous, "source": "google_ai_studio_browser", "observed_at": observed.observed_at.isoformat(),
        "buckets": buckets,
    }
