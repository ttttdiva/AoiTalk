"""Canonical free-project Google text routes (owner-approved model set, 2026-12-13).

Numbers are conservative local planning caps from the owner's quota table, not
provider-guaranteed entitlements. Dedicated keys and the checked wire lease
keep these routes separate from the ordinary and promotional credentials.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GeminiFreeModel:
    id: str
    label: str
    rpm: int
    rpd: int
    output: int = 65536
    quota_group: str | None = None

    @property
    def candidate_id(self) -> str:
        return "gemini-free-model:" + self.id

    @property
    def pool_id(self) -> str:
        return "gemini-free:" + self.id

    @property
    def ledger_id(self) -> str:
        return "gemini_free:" + self.id

    @property
    def quota_ids(self) -> tuple[str, ...]:
        return tuple(f"{self.candidate_id}:{metric}" for metric in ("rpm", "tpm", "rpd"))


MODELS = (
    # AI Studio counts Helium and Hydrogen apart: 20 requests a day each (owner's project, 2026-12-28).
    GeminiFreeModel("gemini-helium", "Gemini Helium", 5, 20),
    GeminiFreeModel("gemini-4-hydrogen", "Gemini 4 Hydrogen", 5, 20),
    GeminiFreeModel("gemini-3.8-flash", "Gemini 3.8 Flash", 5, 20),
    GeminiFreeModel("gemini-3.6-flash", "Gemini 3.6 Flash", 5, 20),
    GeminiFreeModel("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", 15, 500),
    GeminiFreeModel("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", 15, 500),
    GeminiFreeModel("gemma-4-31b-it", "Gemma 4 31B", 30, 14400, 8192),
    GeminiFreeModel("gemma-4-26b-a4b-it", "Gemma 4 26B A4B", 30, 14400, 8192),
)
# Historical planning hint used to seed candidates, not a free-route token hold.
FREE_INPUT_LIMIT = 100_000
BY_MODEL = {item.id: item for item in MODELS}
BY_POOL = {item.pool_id: item for item in MODELS}
BY_LEDGER = {item.ledger_id: item for item in MODELS}
QUOTA_IDS = frozenset(qid for item in MODELS for qid in item.quota_ids)
LEGACY_CANDIDATES = frozenset({"gemini-free-flash", "gemini-free-lite", "gemini-promo-flash"})
LEGACY_POOLS = frozenset({"chat-free-gemini-flash", "chat-free-gemini-lite"})
LEGACY_QUOTA_IDS = frozenset({"gemini-free-rpm", "gemini-free-tpm", "gemini-free-rpd"})


def quota_peers(model: str) -> frozenset[str]:
    """Identical published RPM/RPD values do not establish shared quota."""
    spec = BY_MODEL.get(model)
    if not spec or not spec.quota_group:
        return frozenset({model})
    return frozenset(item.id for item in BY_MODEL.values() if item.quota_group == spec.quota_group)


def rate_limit_scope(model: str, error: BaseException) -> tuple[frozenset[str], int]:
    """Read Google RPC QuotaFailure / RetryInfo from the failed request only."""
    import math
    from ..services.provider_failure_metadata import extract_provider_failure

    affected = set(quota_peers(model))
    delay = (extract_provider_failure(error) or {}).get("retry_after_seconds", 0)
    details = getattr(error, "details", None)
    if not isinstance(details, (list, tuple)):
        details = ()
    for detail in details:
        # REST returns JSON, gRPC supplies decoded google.rpc messages.
        if not isinstance(detail, dict):
            if getattr(getattr(detail, "DESCRIPTOR", None), "full_name", "") not in {
                "google.rpc.QuotaFailure", "google.rpc.RetryInfo",
            }:
                continue
            from google.protobuf.json_format import MessageToDict
            detail = MessageToDict(detail)
        raw = detail.get("retryDelay")
        if isinstance(raw, str) and raw.endswith("s"):
            try:
                seconds = float(raw[:-1])
                if math.isfinite(seconds) and 0 < seconds <= 86400:
                    delay = max(delay, seconds)
            except ValueError:
                pass
        violations = detail.get("violations")
        if not isinstance(violations, list):
            continue
        for violation in violations:
            if not isinstance(violation, dict):
                continue
            dimensions = violation.get("quotaDimensions", {})
            if not isinstance(dimensions, dict):
                continue
            dimension = dimensions.get("model")
            if isinstance(dimension, str) and dimension:
                target = dimension.removeprefix("models/")
                if target in BY_MODEL:
                    affected.update(quota_peers(target))
                affected.update(spec.id for spec in BY_MODEL.values() if spec.quota_group == target)
            elif not dimension:
                # Only a project-wide generation limit without a model
                # qualifier affects all models. Ignore unrelated tool limits.
                quota_id = violation.get("quotaId")
                if isinstance(quota_id, str) and quota_id.removesuffix("-FreeTier") in {
                    "GenerateRequestsPerMinutePerProject", "GenerateRequestsPerDayPerProject",
                    "GenerateContentInputTokensPerMinutePerProject",
                }:
                    affected.update(BY_MODEL)
    return frozenset(affected), math.ceil(delay)
