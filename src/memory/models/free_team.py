"""Free Teamの認証情報、候補、クォータ、予約台帳モデル。"""

from __future__ import annotations

import uuid
import os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from ...services.free_team_defaults import (
    OPENROUTER_FREE_DAILY_LIMIT,
    OPENROUTER_SAFETY_MARGIN_REQUESTS,
)

from .base import Base, _encrypted_text_property


# These are the existing shared model-group pools, never per-user/key pools.
OPENAI_DAILY_QUOTA_GROUPS = {"openai-sol-daily": "1m", "openai-luna-daily": "10m"}
OPENAI_SAFETY_TOKENS = Decimal("30000")
OPENAI_SAFETY_MARGIN_RATIO = Decimal("0.03")
# Reduced reserves require an explicit daily-cap choice; legacy rows keep 3%.
# Owner direction (2026-12-24): Luna keeps a 30,000-token margin
# (0.003 x 10,000,000) and Sol keeps none, so the complimentary caps are
# 9,970,000 and 1,000,000 tokens/day.
OPENAI_REDUCED_SAFETY_MARGIN_RATIOS = {
    "openai-sol-daily": Decimal("0"),
    "openai-luna-daily": Decimal("0.003"),
}
OPENAI_REDUCED_MARGIN_KEY = "openai_reduced_safety_margin"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _number(value: Any) -> float:
    return float(value or 0)


def _secret_like_key(value: Any) -> bool:
    key = str(value).lower().replace("-", "_")
    if key in {
        "api_key",
        "apikey",
        "authorization",
        "password",
        "secret",
        "token",
        "cookie",
        "access_token",
        "refresh_token",
        "bearer_token",
    }:
        return True
    return key.endswith(("_api_key", "_password", "_secret", "_token"))


def _safe_public_mapping(value: Any) -> Any:
    """既存DBに秘密らしい任意keyがあってもAPIへ返さない。"""

    if isinstance(value, dict):
        return {
            str(key): _safe_public_mapping(item)
            for key, item in value.items()
            if not _secret_like_key(key)
        }
    if isinstance(value, list):
        return [_safe_public_mapping(item) for item in value]
    return value


class FreeTeamCredentialProfile(Base):
    """課金状態と用途を分離した認証プロファイル。"""

    __tablename__ = "free_team_credential_profiles"

    id = Column(String(100), primary_key=True)
    display_name = Column(String(160), nullable=False)
    provider = Column(String(80), nullable=False, index=True)
    authentication_type = Column(String(40), nullable=False, default="api_key")
    _api_key = Column("api_key", Text, nullable=True)
    api_key = _encrypted_text_property(
        "_api_key", "free_team_credential_profiles.api_key"
    )
    cli_auth_reference = Column(String(255), nullable=True)
    environment_variable = Column(String(120), nullable=True)
    base_url = Column(String(500), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)
    billing_mode = Column(String(40), nullable=False, index=True)
    privacy_class = Column(String(40), nullable=False, default="standard")
    allow_paid_overage = Column(Boolean, nullable=False, default=False)
    status = Column(String(40), nullable=False, default="ready")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    quota_pools = relationship(
        "FreeTeamQuotaPool",
        back_populates="credential_profile",
        cascade="all, delete-orphan",
    )
    candidates = relationship(
        "FreeTeamCandidateModel",
        back_populates="credential_profile",
        cascade="all, delete-orphan",
    )

    @property
    def configured(self) -> bool:
        if self.authentication_type == "cli":
            return bool(self.cli_auth_reference)
        # This legacy OpenAI row is only an FK target. Avoid even projecting
        # its old encrypted key; routing uses the shared OpenAI client key.
        if self.id == "openai-complimentary":
            return False
        return bool(self.api_key or (self.environment_variable and os.getenv(self.environment_variable)))

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "provider": self.provider,
            "authentication_type": self.authentication_type,
            "environment_variable": self.environment_variable or "",
            "base_url": self.base_url or "",
            "enabled": bool(self.enabled),
            "billing_mode": self.billing_mode,
            "privacy_class": self.privacy_class,
            "allow_paid_overage": bool(self.allow_paid_overage),
            "configured": self.configured,
            "status": self.status,
            "updated_at": _iso(self.updated_at),
        }


class FreeTeamQuotaPool(Base):
    """複数候補から共有される原子的なクォータ台帳。"""

    __tablename__ = "free_team_quota_pools"

    id = Column(String(120), primary_key=True)
    credential_profile_id = Column(
        String(100),
        ForeignKey("free_team_credential_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    metric_type = Column(String(40), nullable=False, index=True)
    limit_value = Column(Numeric(24, 6), nullable=False, default=Decimal("0"))
    consumed = Column(Numeric(24, 6), nullable=False, default=Decimal("0"))
    reserved = Column(Numeric(24, 6), nullable=False, default=Decimal("0"))
    safety_margin_ratio = Column(
        Numeric(9, 6), nullable=False, default=Decimal("0")
    )
    safety_margin_units = Column(
        Numeric(24, 6), nullable=False, default=Decimal("0")
    )
    window_start = Column(DateTime, nullable=True)
    window_end = Column(DateTime, nullable=True, index=True)
    reset_policy = Column(JSON, nullable=False, default=dict)
    last_provider_sync_at = Column(DateTime, nullable=True)
    provider_observed_usage = Column(
        Numeric(24, 6), nullable=False, default=Decimal("0")
    )
    provider_sync_state = Column(JSON, nullable=True)
    provider_sync_version = Column(Integer, nullable=False, default=0)
    status = Column(String(40), nullable=False, default="active", index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    credential_profile = relationship(
        "FreeTeamCredentialProfile", back_populates="quota_pools"
    )

    @property
    def provider_sync_delta(self) -> Decimal:
        observed = Decimal(self.provider_observed_usage or 0)
        state = self.provider_sync_state or {}
        if state.get("source") == "openai_usage_api":
            # This source is the absolute organization total. Admission compares
            # it with local+reserved usage as a maximum; it is not an additive
            # external delta.
            return Decimal("0")
        try:
            delta = Decimal(str(state["external_delta"]))
            if state.get("schema_version") == 1 and Decimal(str(state["observed_total"])) == observed and delta.is_finite() and delta >= 0:
                return delta
        except (KeyError, TypeError, ValueError, ArithmeticError):
            pass
        # Old observations have no trustworthy local overlap watermark. Count
        # them in full; subtracting today's changing consumption is unsafe.
        return max(Decimal("0"), observed)

    @property
    def openai_minimum_safety_margin_ratio(self) -> Decimal:
        if (self.reset_policy or {}).get(OPENAI_REDUCED_MARGIN_KEY) is True:
            return OPENAI_REDUCED_SAFETY_MARGIN_RATIOS.get(self.id, OPENAI_SAFETY_MARGIN_RATIO)
        return OPENAI_SAFETY_MARGIN_RATIO

    @property
    def safety_margin(self) -> Decimal:
        ratio = Decimal(self.safety_margin_ratio or 0)
        units = Decimal(self.safety_margin_units or 0)
        if self.id in OPENAI_DAILY_QUOTA_GROUPS:
            ratio = max(ratio, self.openai_minimum_safety_margin_ratio)
        return max(units, Decimal(self.limit_value or 0) * ratio)

    @property
    def provider_observed_limit(self) -> Decimal | None:
        if self.id != "openrouter-free-rpd":
            return None
        state = self.provider_sync_state or {}
        if state.get("source") != "openrouter_key_api":
            return None
        try:
            value = Decimal(str(state.get("provider_limit")))
        except Exception:
            return None
        return value if value.is_finite() and value >= 1 else None

    def daily_cap_for_tier(self, usage_tier: str | None = None) -> Decimal:
        limit = Decimal(self.limit_value or 0)
        if self.id in OPENAI_DAILY_QUOTA_GROUPS:
            from ...services.pricing.free_tier import free_tier_limit_for_group

            limit = min(
                limit,
                Decimal(
                    free_tier_limit_for_group(
                        OPENAI_DAILY_QUOTA_GROUPS[self.id], usage_tier
                    )
                ),
            )
            # Keep the official OpenAI safety reserve identical in projections
            # and admission, independent of the persisted pool's old tier.
            safety_margin = max(
                Decimal(self.safety_margin_units or 0),
                limit * Decimal(self.safety_margin_ratio or 0),
                limit * self.openai_minimum_safety_margin_ratio,
            )
            return max(Decimal("0"), limit - safety_margin)
        elif self.id == "openrouter-free-rpd":
            provider_limit = Decimal(OPENROUTER_FREE_DAILY_LIMIT)
            observed_limit = self.provider_observed_limit
            if observed_limit is not None:
                provider_limit = min(provider_limit, observed_limit)
            provider_cap = max(
                Decimal("0"),
                provider_limit - Decimal(OPENROUTER_SAFETY_MARGIN_REQUESTS),
            )
            return min(self.configured_daily_cap, provider_cap)
        return max(Decimal("0"), limit - self.safety_margin)

    @property
    def configured_daily_cap(self) -> Decimal:
        limit = Decimal(self.limit_value or 0)
        if self.id in OPENAI_DAILY_QUOTA_GROUPS:
            from ...services.pricing.free_tier import free_tier_max_limit_for_group

            limit = min(
                limit,
                Decimal(
                    free_tier_max_limit_for_group(
                        OPENAI_DAILY_QUOTA_GROUPS[self.id]
                    )
                ),
            )
            safety_margin = max(
                Decimal(self.safety_margin_units or 0),
                limit * Decimal(self.safety_margin_ratio or 0),
                limit * self.openai_minimum_safety_margin_ratio,
            )
            return max(Decimal("0"), limit - safety_margin)
        return max(Decimal("0"), limit - self.safety_margin)

    @property
    def daily_cap(self) -> Decimal:
        # A model accessed without application settings must use the safe tier.
        return self.daily_cap_for_tier()

    def available_for_tier(self, usage_tier: str | None = None) -> Decimal:
        return max(
            Decimal("0"),
            self.daily_cap_for_tier(usage_tier)
            - Decimal(self.consumed or 0)
            - Decimal(self.reserved or 0)
            - self.provider_sync_delta,
        )

    @property
    def provider_managed_cap(self) -> bool:
        from ...llm.gemini_free_models import QUOTA_IDS, LEGACY_QUOTA_IDS
        return (
            self.id in (QUOTA_IDS | LEGACY_QUOTA_IDS)
            and self.credential_profile_id == "gemini-free"
            and self.metric_type == (self.id.rsplit(":", 1)[-1] if self.id in QUOTA_IDS else self.id.removeprefix("gemini-free-"))
            and isinstance(self.reset_policy, dict)
            and self.reset_policy.get("local_cap_mode") == "provider"
        )

    @property
    def available(self) -> Decimal:
        return self.available_for_tier()

    def to_dict(
        self,
        *,
        openai_usage_tier: str | None = None,
    ) -> dict[str, Any]:
        daily_cap = self.daily_cap_for_tier(openai_usage_tier)
        configured_daily_cap = self.configured_daily_cap
        available = self.available_for_tier(openai_usage_tier)
        return {
            "id": self.id,
            "credential_profile_id": self.credential_profile_id,
            "metric_type": self.metric_type,
            "limit": _number(self.limit_value),
            "consumed": _number(self.consumed),
            "reserved": _number(self.reserved),
            "available": None if self.provider_managed_cap else _number(available),
            "availability_state": "provider_managed" if self.provider_managed_cap else "local",
            "daily_cap": _number(daily_cap),
            "configured_daily_cap": _number(configured_daily_cap),
            "model_group": OPENAI_DAILY_QUOTA_GROUPS.get(self.id),
            "stop_reason": self.status if self.status != "active" else ("budget_exhausted" if not self.provider_managed_cap and available <= 0 else ""),
            "safety_margin_ratio": _number(self.safety_margin_ratio),
            "safety_margin_units": _number(self.safety_margin_units),
            "window_start": _iso(self.window_start),
            "window_end": _iso(self.window_end),
            "reset_policy": _safe_public_mapping(self.reset_policy or {}),
            "last_provider_sync_at": _iso(self.last_provider_sync_at),
            "provider_observed_usage": _number(self.provider_observed_usage),
            "provider_observed_limit": _number(self.provider_observed_limit),
            "provider_external_delta": _number(self.provider_sync_delta),
            "status": self.status,
        }


class FreeTeamCandidateModel(Base):
    """実行時に選択される具体的なprovider/model候補。"""

    __tablename__ = "free_team_candidate_models"

    id = Column(String(140), primary_key=True)
    credential_profile_id = Column(
        String(100),
        ForeignKey("free_team_credential_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider = Column(String(80), nullable=False, index=True)
    model = Column(String(240), nullable=False)
    effort = Column(String(40), nullable=True)
    priority = Column(Integer, nullable=False, default=100, index=True)
    weight = Column(Integer, nullable=False, default=1)
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    quota_pool_ids = Column(JSON, nullable=False, default=list)
    capabilities = Column(JSON, nullable=False, default=list)
    quality_class = Column(String(40), nullable=False, default="standard")
    max_input_tokens = Column(Integer, nullable=False, default=32768)
    max_output_tokens = Column(Integer, nullable=False, default=2048)
    timeout_seconds = Column(Integer, nullable=False, default=120)
    max_retries = Column(Integer, nullable=False, default=0)
    cooldown_policy = Column(JSON, nullable=False, default=dict)
    tool_call_policy = Column(JSON, nullable=False, default=dict)
    privacy_class = Column(String(40), nullable=False, default="standard")
    provider_options = Column(JSON, nullable=False, default=dict)
    cooldown_until = Column(DateTime, nullable=True, index=True)
    status = Column(String(40), nullable=False, default="ready", index=True)
    consecutive_failures = Column(Integer, nullable=False, default=0)
    success_count = Column(Integer, nullable=False, default=0)
    failure_count = Column(Integer, nullable=False, default=0)
    selection_count = Column(Integer, nullable=False, default=0)
    average_latency_ms = Column(Numeric(16, 3), nullable=True)
    last_selected_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    last_failure_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    credential_profile = relationship(
        "FreeTeamCredentialProfile", back_populates="candidates"
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "credential_profile_id": self.credential_profile_id,
            "provider": self.provider,
            "model": self.model,
            "effort": self.effort or "",
            "priority": self.priority,
            "weight": self.weight,
            "enabled": bool(self.enabled),
            "quota_pool_ids": list(self.quota_pool_ids or []),
            "capabilities": list(self.capabilities or []),
            "quality_class": self.quality_class,
            "max_input_tokens": self.max_input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "timeout": self.timeout_seconds,
            "max_retries": self.max_retries,
            "cooldown_policy": dict(self.cooldown_policy or {}),
            "tool_call_policy": _safe_public_mapping(self.tool_call_policy or {}),
            "privacy_class": self.privacy_class,
            "provider_options": _safe_public_mapping(self.provider_options or {}),
            "cooldown_until": _iso(self.cooldown_until),
            "status": self.status,
            "consecutive_failures": self.consecutive_failures,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "selection_count": self.selection_count,
            "average_latency_ms": _number(self.average_latency_ms),
        }


class FreeTeamReservation(Base):
    """実行前の最大量予約と実使用量の監査台帳。"""

    __tablename__ = "free_team_reservations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id = Column(
        String(140),
        ForeignKey("free_team_candidate_models.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    routing_profile_id = Column(String(100), nullable=False, default="free-team")
    pool_id = Column(String(100), nullable=False, index=True)
    status = Column(String(32), nullable=False, default="reserved", index=True)
    estimated_usage = Column(JSON, nullable=False, default=dict)
    actual_usage = Column(JSON, nullable=False, default=dict)
    quota_pool_ids = Column(JSON, nullable=False, default=list)
    error_class = Column(String(40), nullable=True)
    fallback_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    finalized_at = Column(DateTime, nullable=True)
    settlement_version = Column(Integer, nullable=False, default=0)

    candidate = relationship("FreeTeamCandidateModel")

    __table_args__ = (
        Index("ix_free_team_reservation_pool_status", "pool_id", "status"),
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "candidate_id": self.candidate_id,
            "routing_profile_id": self.routing_profile_id,
            "pool_id": self.pool_id,
            "status": self.status,
            "estimated_usage": dict(self.estimated_usage or {}),
            "actual_usage": dict(self.actual_usage or {}),
            "quota_pool_ids": list(self.quota_pool_ids or []),
            "error_class": self.error_class,
            "fallback_count": self.fallback_count,
            "created_at": _iso(self.created_at),
            "expires_at": _iso(self.expires_at),
            "finalized_at": _iso(self.finalized_at),
        }


class FreeTeamGeminiCreditEvidence(Base):
    """Append-only administrator observations of Google billing and credits."""

    __tablename__ = "free_team_gemini_credit_evidence"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    credential_profile_id = Column(
        String(100), ForeignKey("free_team_credential_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    credential_fingerprint = Column(String(128), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    actor = Column(String(255), nullable=False)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        UniqueConstraint("credential_profile_id", "observed_at", name="uq_free_team_gemini_credit_profile_observed"),
    )


class CreditAllowancePool(Base):
    """配布クレジットを全モデル・全実行経路で共有する USD 上限の周期（epoch）。

    利用額は予約行の集計を正本とし、この行は組織・プロバイダー単位の周期識別と監査履歴だけを持つ。
    周期は暦月や更新予定日では進まず、実配布額・残高・期限・外部上限の確認が揃った時だけ進む。
    """

    __tablename__ = "credit_allowance_pools"

    id = Column(String(80), primary_key=True)
    provider = Column(String(40), nullable=False, default="openai")
    organization_id = Column(String(120), nullable=False, default="")
    funding_class = Column(String(32), nullable=False, default="granted_credit")
    epoch_id = Column(String(120), nullable=False)
    epoch_started_at = Column(DateTime(timezone=True), nullable=False)
    events = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class CreditAllowanceReservation(Base):
    """共有 USD 上限への原子的な事前予約と、実績確定・保留（未確定）の台帳。"""

    __tablename__ = "credit_allowance_reservations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pool_id = Column(
        String(80),
        ForeignKey("credit_allowance_pools.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    epoch_id = Column(String(120), nullable=False)
    # reserved: 送信前の予約 / settled: 実績確定 / released: 未送信が証明された / uncertain: 送信有無・金額が未確定
    status = Column(String(24), nullable=False, default="reserved")
    kind = Column(String(24), nullable=False, default="request")
    provider = Column(String(40), nullable=False)
    organization_id = Column(String(120), nullable=False, default="")
    model = Column(String(240), nullable=False, default="")
    caller = Column(String(120), nullable=False, default="")
    estimate_usd = Column(Numeric(24, 6), nullable=False, default=Decimal("0"))
    actual_usd = Column(Numeric(24, 6), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime(timezone=True), nullable=False)
    settled_at = Column(DateTime(timezone=True), nullable=True)
    detail = Column(JSON, nullable=False, default=dict)

    __table_args__ = (
        Index("ix_credit_allowance_reservation_pool_status", "pool_id", "status"),
        Index("ix_credit_allowance_reservation_pool_created", "pool_id", "created_at"),
        Index("ix_credit_allowance_reservation_pool_epoch_status", "pool_id", "epoch_id", "status"),
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "pool_id": self.pool_id,
            "epoch_id": self.epoch_id,
            "status": self.status,
            "kind": self.kind,
            "provider": self.provider,
            "organization_id": self.organization_id,
            "model": self.model,
            "caller": self.caller,
            "estimate_usd": str(self.estimate_usd),
            "actual_usd": None if self.actual_usd is None else str(self.actual_usd),
            "created_at": _iso(self.created_at),
            "expires_at": _iso(self.expires_at),
            "settled_at": _iso(self.settled_at),
            "detail": _safe_public_mapping(self.detail or {}),
        }
