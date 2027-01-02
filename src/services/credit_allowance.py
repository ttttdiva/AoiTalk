"""配布クレジットの共有 USD 利用枠: 純粋計算・設定検証・フェイルクローズ判定。

設計原則（最新仕様）:
- 永続化する安全補正値は符号付き ``safety_offset_usd``（既定 ``-1.2`` USD、常に ``<= 0``）のみ。
- 実効上限は ``max(0, 確認済み当期実配布額 + safety_offset_usd)`` として動的に算出し、
  固定 ``cap_usd`` や 28 ドル台の固定値・正の安全マージンは永続化しない。
- 契約料金（例: 月額 $20・毎月 20 日更新・次回 2026-12-20）、実際の当期配布額、配布残額、
  当期累計使用額・予約額、暦月 Spend、外部 Organization Enforce Limit（読取表示専用・変更禁止）を
  厳格に分離し、旧 ``grant_usd=26`` 等の履歴を次期付与額として扱わない。
- 付与・残高・期限・自動課金OFF・外部上限余裕のいずれかが未確認なら fail-closed で該当枠を閉じる。
- 暦月切替や更新予定日の到来だけでは枠を復帰させず、新規配布額の確認を必須とする。
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from typing import Any

ZERO = Decimal("0")
PRECISION = Decimal("0.000001")
MILLION = Decimal("1000000")
MAX_USD = Decimal("1000000")
DEFAULT_SAFETY_OFFSET_USD = Decimal("-1.2")
EXPIRY_GUARD = timedelta(minutes=15)
MAX_SYNC_AGE = timedelta(minutes=5)

SETTING_ROOT = "agent_jobs.credit_allowance"
FUNDING_CLASS = "granted_credit"
SUPPORTED_PROVIDERS = frozenset({"openai", "anthropic", "vercel"})
OFFICIAL_ORIGINS = {"openai": "https://api.openai.com", "anthropic": "https://api.anthropic.com"}
OBSERVATION_SOURCES = frozenset({"owner_declared", "provider_dashboard", "provider_api"})
FORBIDDEN_PERSISTED_KEYS = frozenset({"cap_usd", "safety_margin_usd"})

DEFAULT_ELIGIBLE_MODELS: dict[str, tuple[str, ...]] = {
    "openai": ("gpt-5.6-luna",),
    "anthropic": ("claude-sonnet-5-6", "claude-opus-5-6"),
    "vercel": (),
}

ALLOWED_RECORD_KEYS = frozenset({
    "enabled",
    "funding_class",
    "organization_id",
    "project_id",
    "api_key_sha256",
    "origin",
    "safety_offset_usd",
    "external_reserve_usd",
    "eligible_models",
    "plan",
    "schedule",
    "grant",
    "balance",
    "period_usage",
    "auto_recharge",
    "external_limit",
    "epoch",
    "legacy_history",
    "migrated_from",
    "history",
    "config_version",
})

STOP_REASON_LABELS: dict[str, str] = {
    "": "利用可能",
    "allowance_disabled": "月次配布クレジット利用枠が無効です（新規配布額の確認待ち）",
    "funding_class_invalid": "資金区分が不正です",
    "settings_corrupted": "配布クレジット設定が破損しているため停止しました",
    "legacy_fixed_cap_unsupported": "旧固定上限設定（cap_usd / 正の安全マージン）のままでは開けません",
    "safety_offset_must_be_non_positive": "安全補正値（safety_offset_usd）は 0 以下の符号付き数値である必要があります",
    "auto_recharge_unconfirmed": "自動チャージ（Auto-recharge）OFF の確認記録がありません",
    "auto_recharge_enabled": "自動チャージが有効なため自己負担防止のため停止しています",
    "grant_unconfirmed": "当期の実際の配布額が確認されていません",
    "grant_exhausted": "当期の配布額が 0 以下のため利用できません",
    "grant_expired": "配布クレジットの有効期限が切れているか期限直前です",
    "balance_unconfirmed": "確認済みの配布残高がありません",
    "balance_predates_grant": "配布残高の確認日時が配布確認より古いため利用できません",
    "balance_exhausted": "確認済みの配布残高（安全補正適用後）が尽きています",
    "external_limit_unconfirmed": "外部の Organization Enforce Limit と当月 Spend が確認されていません",
    "external_limit_month_mismatch": "外部の暦月 Spend / Enforce Limit が今月（UTC）の確認ではありません",
    "external_limit_exhausted": "外部の Organization Enforce Limit に対する余力（安全補正適用後）がありません",
    "effective_cap_exhausted": "実効上限（実配布額 + 安全補正値）が 0 以下のため利用できません",
    "budget_exhausted": "当期の実効上限に達しています",
    "usage_unpriced": "料金不明の利用記録があるため安全停止しています",
    "grant_only_unconfirmed": "購入残高を消費しない付与専用契約と購入残高ゼロの確認が必要です",
    "sync_stale": "残量・課金上限・自動チャージ無効の最新の同期記録が必要です",
    "epoch_unconfirmed": "付与周期の確認が必要です",
    "credential_mismatch": "配布枠の認証情報・接続先・プロジェクトの照合に失敗しました",
    "organization_mismatch": "配布枠の組織が一致しません",
    "price_unknown": "対象モデルの料金単価が不明なため予約できません",
    "model_not_eligible": "対象モデルは配布クレジット対象モデルに含まれていません",
    "request_exceeds_allowance": "このリクエストの最大見積額が残りの利用可能枠を超えています",
    "ledger_unavailable": "共有クレジット台帳に接続できないため安全停止しています",
}


def stop_reason_label(code: str) -> str:
    return STOP_REASON_LABELS.get(code, f"配布クレジット利用不可（{code}）")


def _floor(value: Decimal) -> Decimal:
    return value.quantize(PRECISION, rounding=ROUND_FLOOR)


def _ceil(value: Decimal) -> Decimal:
    return value.quantize(PRECISION, rounding=ROUND_CEILING)


def money(value: Any) -> Decimal | None:
    """非負 USD 金額（0 .. MAX_USD）。bool・NaN・Inf・負値は拒否する。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = Decimal(str(value).strip())
    except (ValueError, TypeError, InvalidOperation):
        return None
    if not amount.is_finite() or amount < ZERO or amount > MAX_USD:
        return None
    return amount


def signed_safety_offset(value: Any) -> Decimal | None:
    """符号付き安全補正値（-MAX_USD .. 0）。正の値は拒否する。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = Decimal(str(value).strip())
    except (ValueError, TypeError, InvalidOperation):
        return None
    if not amount.is_finite() or amount > ZERO or amount < -MAX_USD:
        return None
    return amount


def format_offset(value: Decimal) -> str:
    """符号付き安全補正値を簡潔な文字列表現に正規化する（例: -1.2）。"""
    normalized = value.normalize()
    if normalized == ZERO:
        return "0"
    text = format(normalized, "f")
    return text


def format_usd(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(_floor(value), "f")


def utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError):
        return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None


def iso_date(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def utc_month(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m")


def _valid_month(value: Any) -> str | None:
    if not isinstance(value, str) or len(value.strip()) != 7:
        return None
    text = value.strip()
    try:
        datetime.strptime(text, "%Y-%m")
    except ValueError:
        return None
    return text


def _non_empty_str(value: Any, *, max_len: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        return None
    return cleaned


@dataclass(frozen=True)
class PlanInfo:
    """契約プランの事実情報（実配布額や実効上限とは厳格に分離）。"""

    monthly_fee_usd: Decimal | None = None
    billing_day_of_month: int | None = None
    next_renewal_on: str | None = None
    plan_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if self.monthly_fee_usd is not None:
            result["monthly_fee_usd"] = format(self.monthly_fee_usd, "f")
        if self.billing_day_of_month is not None:
            result["billing_day_of_month"] = self.billing_day_of_month
        if self.next_renewal_on is not None:
            result["next_renewal_on"] = self.next_renewal_on
        if self.plan_name:
            result["plan_name"] = self.plan_name
        return result


@dataclass(frozen=True)
class BalanceObservation:
    """確認済みの配布残高。"""

    amount_usd: Decimal
    observed_at: datetime
    source: str
    actor: str
    target: str = "openai_org_credit_balance"
    purchased_balance_usd: Decimal | None = None
    grant_only: bool = False

    def to_dict(self, *, include_actor: bool = True) -> dict[str, Any]:
        data = {
            "amount_usd": format(self.amount_usd, "f"),
            "observed_at": self.observed_at.isoformat(),
            "source": self.source,
            "target": self.target,
            "purchased_balance_usd": format_usd(self.purchased_balance_usd),
            "grant_only": self.grant_only,
        }
        if include_actor:
            data["actor"] = self.actor
        return data


@dataclass(frozen=True)
class GrantObservation:
    """当期の実際の配布額と有効期限（旧履歴 grant_usd=26 や契約料金とは独立）。"""

    amount_usd: Decimal
    observed_at: datetime
    source: str
    actor: str
    grant_id: str
    expires_at: datetime
    period_start: str | None = None
    period_end: str | None = None

    def to_dict(self, *, include_actor: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "amount_usd": format(self.amount_usd, "f"),
            "observed_at": self.observed_at.isoformat(),
            "source": self.source,
            "grant_id": self.grant_id,
            "expires_at": self.expires_at.isoformat(),
        }
        if self.period_start:
            data["period_start"] = self.period_start
        if self.period_end:
            data["period_end"] = self.period_end
        if include_actor:
            data["actor"] = self.actor
        return data


@dataclass(frozen=True)
class PeriodUsageObservation:
    """当期累計使用額の確認記録（例: 本人申告 30.07 USD）。"""

    amount_usd: Decimal
    observed_at: datetime
    source: str
    actor: str
    epoch_id: str = ""

    def to_dict(self, *, include_actor: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "amount_usd": format(self.amount_usd, "f"),
            "observed_at": self.observed_at.isoformat(),
            "source": self.source,
        }
        if self.epoch_id:
            data["epoch_id"] = self.epoch_id
        if include_actor:
            data["actor"] = self.actor
        return data


@dataclass(frozen=True)
class AutoRechargeObservation:
    off: bool
    observed_at: datetime
    actor: str

    def to_dict(self, *, include_actor: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {"off": self.off, "observed_at": self.observed_at.isoformat()}
        if include_actor:
            data["actor"] = self.actor
        return data


@dataclass(frozen=True)
class ExternalLimitObservation:
    """外部 Organization Enforce Limit（読取表示のみ・変更禁止）と暦月 Spend。"""

    enforce_limit_usd: Decimal | None = None
    month: str | None = None
    month_spend_usd: Decimal | None = None
    observed_at: datetime | None = None
    source: str | None = None
    actor: str | None = None
    read_only: bool = True

    @property
    def confirmed(self) -> bool:
        return (
            self.enforce_limit_usd is not None
            and self.month is not None
            and self.month_spend_usd is not None
            and self.observed_at is not None
            and self.source in OBSERVATION_SOURCES
            and bool(self.actor)
        )

    def to_dict(self, *, include_actor: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {"read_only": True, "confirmed": self.confirmed}
        if self.enforce_limit_usd is not None:
            data["enforce_limit_usd"] = format(self.enforce_limit_usd, "f")
        if self.month is not None:
            data["month"] = self.month
        if self.month_spend_usd is not None:
            data["month_spend_usd"] = format(self.month_spend_usd, "f")
        if self.observed_at is not None:
            data["observed_at"] = self.observed_at.isoformat()
        if self.source is not None:
            data["source"] = self.source
        if include_actor and self.actor:
            data["actor"] = self.actor
        return data


@dataclass(frozen=True)
class EpochConfirmation:
    id: str
    confirmed_at: datetime | None = None
    actor: str = ""

    def to_dict(self, *, include_actor: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id}
        if self.confirmed_at is not None:
            data["confirmed_at"] = self.confirmed_at.isoformat()
        if include_actor and self.actor:
            data["actor"] = self.actor
        return data


@dataclass(frozen=True)
class AllowanceSettings:
    provider: str
    enabled: bool = False
    funding_class: str = FUNDING_CLASS
    organization_id: str = ""
    project_id: str = ""
    origin: str = ""
    api_key_sha256: str = field(default="", repr=False)
    safety_offset_usd: Decimal = DEFAULT_SAFETY_OFFSET_USD
    external_reserve_usd: Decimal = ZERO
    eligible_models: tuple[str, ...] = ()
    plan: PlanInfo | None = None
    grant: GrantObservation | None = None
    balance: BalanceObservation | None = None
    period_usage: PeriodUsageObservation | None = None
    auto_recharge: AutoRechargeObservation | None = None
    external_limit: ExternalLimitObservation | None = None
    epoch: EpochConfirmation | None = None
    legacy_history: dict[str, Any] | None = None
    config_version: int = 0
    invalid_reason: str = ""

    @property
    def safety_buffer_usd(self) -> Decimal:
        """安全補正値の絶対値（>= 0）。例: safety_offset_usd = -1.2 -> 1.2。"""
        return -self.safety_offset_usd if self.safety_offset_usd <= ZERO else ZERO

    @property
    def effective_cap_usd(self) -> Decimal | None:
        """動的実効上限 = max(0, 確認済み当期実配布額 + safety_offset_usd)。固定保存しない。"""
        if self.grant is None or self.safety_offset_usd > ZERO:
            return None
        return max(ZERO, _floor(self.grant.amount_usd + self.safety_offset_usd))


@dataclass(frozen=True)
class Spend:
    """共有台帳および重複排除済み利用履歴から集計した消費・予約・保留額。"""

    epoch_settled: Decimal = ZERO
    epoch_uncertain: Decimal = ZERO
    reserved: Decimal = ZERO
    since_balance: Decimal = ZERO
    since_external: Decimal = ZERO
    since_period_usage: Decimal = ZERO
    untracked_since_epoch: Decimal = ZERO
    untracked_since_balance: Decimal = ZERO
    untracked_since_external: Decimal = ZERO
    untracked_since_period_usage: Decimal = ZERO
    untracked_unknown: bool = False

    @property
    def epoch_ledger_spent(self) -> Decimal:
        return self.epoch_settled + self.epoch_uncertain + self.untracked_since_epoch


@dataclass(frozen=True)
class Evaluation:
    open: bool
    reason: str
    limit: Decimal
    binding: str
    effective_cap: Decimal | None
    safety_offset: Decimal
    period_used: Decimal
    terms: dict[str, Decimal | None] = field(default_factory=dict)
    external_state: str = "unconfirmed"
    recommended_external_limit: Decimal | None = None
    recommended_external_limit_exact: bool = False


def default_models(provider: str) -> tuple[str, ...]:
    return DEFAULT_ELIGIBLE_MODELS.get(provider, ())


def pool_id_for(provider: str, organization_id: str = "") -> str:
    clean_provider = str(provider or "").strip().lower()
    clean_org = str(organization_id or "").strip()
    if clean_org:
        return f"{clean_provider}:{clean_org}:{FUNDING_CLASS}"[:80]
    return f"{clean_provider}:{FUNDING_CLASS}"


def _stored_plan(raw: Mapping[str, Any]) -> dict[str, Any]:
    plan = dict(raw["plan"]) if isinstance(raw.get("plan"), Mapping) else {}
    sub = raw.get("subscription")
    if isinstance(sub, Mapping) and plan.get("monthly_fee_usd") is None and "monthly_price_usd" in sub:
        plan["monthly_fee_usd"] = sub["monthly_price_usd"]
    return plan


def displayed_cap(settings: AllowanceSettings) -> str | None:
    if not settings.enabled and settings.grant and settings.grant.amount_usd == ZERO:
        return None
    return format_usd(settings.effective_cap_usd)


def displayed_period_usage(settings: AllowanceSettings, evaluation: Evaluation) -> str | None:
    """An empty local ledger does not establish spending in an unconfirmed cycle."""
    if not settings.enabled and settings.period_usage is None and evaluation.period_used == ZERO:
        return None
    return format_usd(evaluation.period_used)


def display_observations(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Owner-reported facts are informational and never authorize spending."""
    raw = raw or {}
    cycle = raw.get("cycle_observation")
    ext = raw.get("external_limit")
    return {
        "reported_spend_usd": format_usd(money(cycle.get("reported_spend_usd"))) if isinstance(cycle, Mapping) else None,
        "reported_balance_usd": format_usd(money(cycle.get("remaining_grant_usd"))) if isinstance(cycle, Mapping) else None,
        "planned_usd": format_usd(money(ext.get("planned_usd"))) if isinstance(ext, Mapping) else None,
    }


def _parse_plan(raw: Any, schedule_raw: Any = None) -> PlanInfo | None:
    source = raw if isinstance(raw, Mapping) else {}
    sched = schedule_raw if isinstance(schedule_raw, Mapping) else {}
    if not source and not sched:
        return None
    fee = money(source.get("monthly_fee_usd")) if "monthly_fee_usd" in source else None
    day_val = source.get("billing_day_of_month", source.get("renewal_day", sched.get("day_of_month")))
    day = day_val if type(day_val) is int and 1 <= day_val <= 31 else None
    next_on = iso_date(
        source.get("next_renewal_on")
        or source.get("next_renewal_date")
        or sched.get("next_expected_on")
    )
    name = _non_empty_str(source.get("plan_name"), max_len=80) or ""
    if fee is None and day is None and next_on is None and not name:
        return None
    return PlanInfo(monthly_fee_usd=fee, billing_day_of_month=day, next_renewal_on=next_on, plan_name=name)


def _parse_balance(raw: Any, *, now: datetime) -> BalanceObservation | None:
    if not isinstance(raw, Mapping):
        return None
    amount = money(raw.get("amount_usd"))
    observed = utc(raw.get("observed_at"))
    source = raw.get("source")
    actor = _non_empty_str(raw.get("actor"), max_len=120)
    target = _non_empty_str(raw.get("target"), max_len=120) or "openai_org_credit_balance"
    if amount is None or observed is None or observed > now + timedelta(minutes=2):
        return None
    if source not in OBSERVATION_SOURCES or not actor:
        return None
    purchased = money(raw.get("purchased_balance_usd"))
    return BalanceObservation(
        amount_usd=amount, observed_at=observed, source=source, actor=actor, target=target,
        purchased_balance_usd=_ceil(purchased) if purchased is not None else None,
        grant_only=raw.get("grant_only") is True,
    )


def _parse_grant(raw: Any, *, now: datetime) -> GrantObservation | None:
    if not isinstance(raw, Mapping):
        return None
    amount = money(raw.get("amount_usd"))
    observed = utc(raw.get("observed_at"))
    expires = utc(raw.get("expires_at"))
    source = raw.get("source")
    actor = _non_empty_str(raw.get("actor"), max_len=120)
    grant_id = _non_empty_str(raw.get("grant_id"), max_len=120)
    if amount is None or observed is None or observed > now + timedelta(minutes=2):
        return None
    if expires is None or source not in OBSERVATION_SOURCES or not actor or not grant_id:
        return None
    return GrantObservation(
        amount_usd=amount,
        observed_at=observed,
        source=source,
        actor=actor,
        grant_id=grant_id,
        expires_at=expires,
        period_start=iso_date(raw.get("period_start")),
        period_end=iso_date(raw.get("period_end")),
    )


def _parse_period_usage(raw: Any, *, now: datetime) -> PeriodUsageObservation | None:
    if not isinstance(raw, Mapping):
        return None
    amount = money(raw.get("amount_usd"))
    observed = utc(raw.get("observed_at"))
    source = raw.get("source")
    actor = _non_empty_str(raw.get("actor"), max_len=120)
    epoch_id = _non_empty_str(raw.get("epoch_id"), max_len=120) or ""
    if amount is None or observed is None or observed > now + timedelta(minutes=2):
        return None
    if source not in OBSERVATION_SOURCES or not actor:
        return None
    return PeriodUsageObservation(
        amount_usd=amount,
        observed_at=observed,
        source=source,
        actor=actor,
        epoch_id=epoch_id,
    )


def _parse_auto_recharge(raw: Any, *, now: datetime) -> AutoRechargeObservation | None:
    if not isinstance(raw, Mapping):
        return None
    off = raw.get("off")
    observed = utc(raw.get("observed_at"))
    actor = _non_empty_str(raw.get("actor"), max_len=120)
    if type(off) is not bool or observed is None or observed > now + timedelta(minutes=2) or not actor:
        return None
    return AutoRechargeObservation(off=off, observed_at=observed, actor=actor)


def _parse_external_limit(raw: Any, *, now: datetime) -> ExternalLimitObservation | None:
    if not isinstance(raw, Mapping):
        return None
    # Read-only Enforce Limit: accept canonical enforce_limit_usd (or confirmed_usd alias),
    # never treat an unconfirmed "planned_usd" as confirmed authority.
    limit_val = raw.get("enforce_limit_usd")
    if limit_val is None and "confirmed_usd" in raw:
        limit_val = raw.get("confirmed_usd")
    enforce_usd = money(limit_val) if limit_val is not None else None
    month = _valid_month(raw.get("month"))
    spend_usd = money(raw.get("month_spend_usd")) if raw.get("month_spend_usd") is not None else None
    observed = utc(raw.get("observed_at"))
    if observed is not None and observed > now + timedelta(minutes=2):
        observed = None
    source = raw.get("source") if raw.get("source") in OBSERVATION_SOURCES else None
    actor = _non_empty_str(raw.get("actor"), max_len=120)
    if enforce_usd is None and month is None and spend_usd is None:
        return None
    return ExternalLimitObservation(
        enforce_limit_usd=enforce_usd,
        month=month,
        month_spend_usd=spend_usd,
        observed_at=observed,
        source=source,
        actor=actor,
        read_only=True,
    )


def _parse_epoch(raw: Any) -> EpochConfirmation | None:
    if not isinstance(raw, Mapping):
        return None
    ident = _non_empty_str(raw.get("id"), max_len=120)
    if not ident:
        return None
    return EpochConfirmation(
        id=ident,
        confirmed_at=utc(raw.get("confirmed_at")),
        actor=_non_empty_str(raw.get("actor"), max_len=120) or "",
    )


def _parse_models(provider: str, raw: Any) -> tuple[str, ...]:
    if raw is None:
        return default_models(provider)
    if not isinstance(raw, list):
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return ()
        cleaned = item.strip().lower()
        if not cleaned or len(cleaned) > 200:
            return ()
        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return tuple(result)


def valid_binding(provider: str, organization_id: str, project_id: str, origin: str, api_key_sha256: str) -> bool:
    return (
        provider in OFFICIAL_ORIGINS and origin == OFFICIAL_ORIGINS[provider]
        and all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", v)
                for v in (organization_id, project_id))
        and isinstance(api_key_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", api_key_sha256) is not None
        and not hmac.compare_digest(api_key_sha256, hashlib.sha256(b"").hexdigest())
    )


def parse_settings(provider: str, raw: Any, *, now: datetime | None = None) -> AllowanceSettings:
    """保存済み設定をフェイルクローズで解釈する。不正なデータや旧固定 cap で開くことはない。"""
    current_now = now or datetime.now(timezone.utc)
    clean_provider = str(provider or "").strip().lower()
    if clean_provider not in SUPPORTED_PROVIDERS:
        return AllowanceSettings(provider=clean_provider, enabled=False, invalid_reason="settings_corrupted")
    if not isinstance(raw, Mapping):
        return AllowanceSettings(
            provider=clean_provider,
            enabled=False,
            safety_offset_usd=DEFAULT_SAFETY_OFFSET_USD,
            eligible_models=default_models(clean_provider),
        )

    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        return AllowanceSettings(provider=clean_provider, enabled=False, invalid_reason="settings_corrupted")

    funding_class = str(raw.get("funding_class", FUNDING_CLASS) or FUNDING_CLASS)
    invalid_reason = ""

    has_forbidden_legacy = bool(set(raw.keys()) & FORBIDDEN_PERSISTED_KEYS)
    if "safety_offset_usd" in raw and raw["safety_offset_usd"] is not None:
        offset = signed_safety_offset(raw["safety_offset_usd"])
        if offset is None:
            return AllowanceSettings(
                provider=clean_provider,
                enabled=False,
                funding_class=funding_class,
                safety_offset_usd=DEFAULT_SAFETY_OFFSET_USD,
                eligible_models=_parse_models(clean_provider, raw.get("eligible_models")),
                invalid_reason="safety_offset_must_be_non_positive",
            )
    elif "safety_margin_usd" in raw and not enabled:
        # 移行前の無効下書きのみ安全側へ読み替える（有効化されている旧設定は必ず拒否）。
        legacy_margin = money(raw.get("safety_margin_usd"))
        offset = -legacy_margin if legacy_margin is not None else DEFAULT_SAFETY_OFFSET_USD
    else:
        offset = DEFAULT_SAFETY_OFFSET_USD

    if has_forbidden_legacy and enabled:
        invalid_reason = "legacy_fixed_cap_unsupported"

    ext_reserve = ZERO
    if "external_reserve_usd" in raw and raw["external_reserve_usd"] is not None:
        parsed_reserve = money(raw["external_reserve_usd"])
        if parsed_reserve is None:
            invalid_reason = invalid_reason or "settings_corrupted"
        else:
            ext_reserve = parsed_reserve

    models = _parse_models(clean_provider, raw.get("eligible_models"))
    if "eligible_models" in raw and raw["eligible_models"] is not None and not models and default_models(clean_provider):
        # 明示空リストは全モデル不可として扱う（破損とは区別）
        pass

    org_id = ""
    if raw.get("organization_id") is not None:
        parsed_org = _non_empty_str(raw.get("organization_id"), max_len=120)
        if parsed_org is None and str(raw.get("organization_id")).strip() != "":
            invalid_reason = invalid_reason or "settings_corrupted"
        else:
            org_id = parsed_org or ""

    config_version = raw.get("config_version", 0)
    if type(config_version) is not int or config_version < 0:
        config_version = len(raw.get("history") or []) if isinstance(raw.get("history"), list) else 0

    legacy_history = dict(raw["legacy_history"]) if isinstance(raw.get("legacy_history"), Mapping) else None

    return AllowanceSettings(
        provider=clean_provider,
        enabled=enabled,
        funding_class=funding_class,
        organization_id=org_id,
        project_id=raw.get("project_id", ""),
        origin=raw.get("origin", ""),
        api_key_sha256=raw.get("api_key_sha256", ""),
        safety_offset_usd=offset,
        external_reserve_usd=ext_reserve,
        eligible_models=models,
        plan=_parse_plan(_stored_plan(raw), raw.get("schedule")),
        grant=_parse_grant(raw.get("grant"), now=current_now),
        balance=_parse_balance(raw.get("balance"), now=current_now),
        period_usage=_parse_period_usage(raw.get("period_usage"), now=current_now),
        auto_recharge=_parse_auto_recharge(raw.get("auto_recharge"), now=current_now),
        external_limit=_parse_external_limit(raw.get("external_limit"), now=current_now),
        epoch=_parse_epoch(raw.get("epoch")),
        legacy_history=legacy_history,
        config_version=config_version,
        invalid_reason=invalid_reason,
    )


def evaluate(settings: AllowanceSettings, spend: Spend, *, now: datetime | None = None) -> Evaluation:
    """共有配布クレジットの現在許可額を動的に評価する。根拠が 1 つでも欠ければ fail-closed。"""
    current_now = now or datetime.now(timezone.utc)
    eff_cap = settings.effective_cap_usd
    offset = settings.safety_offset_usd

    current_epoch_id = settings.epoch.id if settings.epoch else ""
    period_used = spend.epoch_ledger_spent
    if settings.period_usage is not None:
        usage_epoch = settings.period_usage.epoch_id
        if not usage_epoch or not current_epoch_id or usage_epoch == current_epoch_id:
            declared_plus_since = (
                settings.period_usage.amount_usd
                + spend.since_period_usage
                + spend.untracked_since_period_usage
            )
            period_used = max(period_used, declared_plus_since)

    ext_state = "unconfirmed"
    if settings.external_limit is not None and settings.external_limit.confirmed:
        ext_state = "confirmed" if settings.external_limit.month == utc_month(current_now) else "month_mismatch"

    def closed(reason: str, *, terms: dict[str, Decimal | None] | None = None, binding: str = "") -> Evaluation:
        return Evaluation(
            open=False,
            reason=reason,
            limit=ZERO,
            binding=binding or reason,
            effective_cap=eff_cap,
            safety_offset=offset,
            period_used=_ceil(period_used),
            terms=terms or {"budget": None, "balance": None, "external": None},
            external_state=ext_state,
            recommended_external_limit=None,
            recommended_external_limit_exact=False,
        )

    if settings.invalid_reason:
        return closed(settings.invalid_reason)
    if not settings.enabled:
        return closed("allowance_disabled")
    if not valid_binding(settings.provider, settings.organization_id, settings.project_id,
                         settings.origin, settings.api_key_sha256):
        return closed("credential_mismatch")
    if settings.funding_class != FUNDING_CLASS:
        return closed("funding_class_invalid")
    if offset > ZERO:
        return closed("safety_offset_must_be_non_positive")
    if settings.auto_recharge is None:
        return closed("auto_recharge_unconfirmed")
    if not settings.auto_recharge.off:
        return closed("auto_recharge_enabled")
    if settings.grant is None:
        return closed("grant_unconfirmed")
    if settings.grant.amount_usd <= ZERO:
        return closed("grant_exhausted")
    if settings.grant.expires_at <= current_now + EXPIRY_GUARD:
        return closed("grant_expired")
    if eff_cap is None or eff_cap <= ZERO:
        return closed("effective_cap_exhausted")
    if settings.balance is None:
        return closed("balance_unconfirmed")
    if settings.balance.observed_at < settings.grant.observed_at:
        return closed("balance_predates_grant")
    if settings.balance.amount_usd <= ZERO:
        return closed("balance_exhausted")
    if settings.external_limit is None or not settings.external_limit.confirmed:
        return closed("external_limit_unconfirmed")
    if settings.external_limit.month != utc_month(current_now):
        return closed("external_limit_month_mismatch")
    if (
        settings.epoch is None or settings.epoch.confirmed_at is None
        or settings.epoch.confirmed_at > current_now
    ):
        return closed("epoch_unconfirmed")
    if (
        settings.balance.source != "provider_api" or not settings.balance.grant_only
        or settings.balance.purchased_balance_usd != ZERO
    ):
        return closed("grant_only_unconfirmed")
    if settings.external_limit.source != "provider_api" or any(
        stamp is None or not current_now - MAX_SYNC_AGE <= stamp <= current_now
        for stamp in (
            settings.balance.observed_at,
            settings.auto_recharge.observed_at,
            settings.external_limit.observed_at,
        )
    ):
        return closed("sync_stale")
    if spend.untracked_unknown:
        return closed("usage_unpriced")

    ext_reserve = settings.external_reserve_usd
    budget_left = max(ZERO, _floor(eff_cap - period_used - spend.reserved - ext_reserve))
    balance_left = max(
        ZERO,
        _floor(
            settings.balance.amount_usd
            + offset
            - spend.since_balance
            - spend.untracked_since_balance
            - spend.reserved
            - ext_reserve
        ),
    )
    external_left = max(
        ZERO,
        _floor(
            settings.external_limit.enforce_limit_usd
            + offset
            - settings.external_limit.month_spend_usd
            - spend.since_external
            - spend.untracked_since_external
            - spend.reserved
            - ext_reserve
        ),
    )
    terms: dict[str, Decimal | None] = {
        "budget": budget_left,
        "balance": balance_left,
        "external": external_left,
    }
    ordered = (("budget", budget_left), ("balance", balance_left), ("external", external_left))
    binding, limit = min(ordered, key=lambda pair: pair[1])

    # 表示専用の推奨外部上限（AoiTalk が Enforce Limit を自動変更することは禁止）。
    target_usable = min(budget_left, balance_left)
    recommended = _ceil(
        settings.external_limit.month_spend_usd
        + spend.since_external
        + spend.untracked_since_external
        + spend.reserved
        + target_usable
        + settings.safety_buffer_usd
    )

    if limit <= ZERO:
        exhausted_reason = {
            "budget": "budget_exhausted",
            "balance": "balance_exhausted",
            "external": "external_limit_exhausted",
        }[binding]
        return Evaluation(
            open=False,
            reason=exhausted_reason,
            limit=ZERO,
            binding=binding,
            effective_cap=eff_cap,
            safety_offset=offset,
            period_used=_ceil(period_used),
            terms=terms,
            external_state=ext_state,
            recommended_external_limit=recommended,
            recommended_external_limit_exact=True,
        )

    return Evaluation(
        open=True,
        reason="",
        limit=limit,
        binding=binding,
        effective_cap=eff_cap,
        safety_offset=offset,
        period_used=_ceil(period_used),
        terms=terms,
        external_state=ext_state,
        recommended_external_limit=recommended,
        recommended_external_limit_exact=True,
    )


def admission_blocker(evaluation: Evaluation, estimate_usd: Decimal) -> str:
    if not evaluation.open:
        return evaluation.reason or "allowance_disabled"
    if not isinstance(estimate_usd, Decimal) or not estimate_usd.is_finite() or estimate_usd <= ZERO:
        return "price_unknown"
    if _ceil(estimate_usd) > evaluation.limit:
        return "request_exceeds_allowance"
    return ""


def can_rotate_epoch(
    settings: AllowanceSettings,
    current_epoch_id: str,
    *,
    now: datetime | None = None,
) -> tuple[bool, tuple[str, ...]]:
    """周期（epoch）の進行に必要な 4 確認を検証する。予定日や暦月だけでは進まない。"""
    current_now = now or datetime.now(timezone.utc)
    missing: list[str] = []
    if settings.epoch is None or not settings.epoch.id or settings.epoch.id == current_epoch_id:
        missing.append("new_epoch_id")
    if settings.grant is None or settings.grant.amount_usd <= ZERO:
        missing.append("grant_confirmed")
    if settings.grant is None or settings.grant.expires_at <= current_now + EXPIRY_GUARD:
        missing.append("expiry_in_future")
    if (
        settings.balance is None
        or settings.balance.amount_usd <= ZERO
        or (settings.grant is not None and settings.balance.observed_at < settings.grant.observed_at)
    ):
        missing.append("balance_after_grant")
    if (
        settings.external_limit is None
        or not settings.external_limit.confirmed
        or settings.external_limit.month != utc_month(current_now)
        or (
            settings.external_limit.enforce_limit_usd + settings.safety_offset_usd
            - settings.external_limit.month_spend_usd
        ) <= ZERO
    ):
        missing.append("external_headroom")
    if not evaluate(settings, Spend(), now=current_now).open:
        missing.append("confirmed_grant_only")
    return (len(missing) == 0, tuple(missing))


def migrate_legacy_record(
    existing: Any,
    *,
    legacy_prepaid: Any = None,
) -> tuple[dict[str, Any] | None, bool]:
    """旧設定（固定 cap_usd・正の safety_margin_usd・prepaid_balances）を安全に最新形式へ移行する。

    - 既存の本人保存済み下書き（safety_offset_usd=-1.2, enabled=false 等）を破壊しない。
    - 固定 cap_usd や正の safety_margin_usd が残っていた場合は除去し、符号付き safety_offset_usd へ正規化する。
    - 旧 grant_usd=26 等の prepaid_balances 記録は legacy_history にのみ保持し、次期付与額として扱わない。
    - 新規移行レコードは必ず enabled=False とする。
    """
    if isinstance(existing, Mapping):
        updated = copy.deepcopy(dict(existing))
        changed = False
        legacy_hist = dict(updated.get("legacy_history") or {}) if isinstance(updated.get("legacy_history"), Mapping) else {}

        if "cap_usd" in updated:
            legacy_hist.setdefault("removed_cap_usd", str(updated.pop("cap_usd")))
            changed = True
        if "safety_margin_usd" in updated:
            raw_margin = updated.pop("safety_margin_usd")
            legacy_hist.setdefault("removed_safety_margin_usd", str(raw_margin))
            if "safety_offset_usd" not in updated or updated["safety_offset_usd"] is None:
                parsed_margin = money(raw_margin)
                offset = -parsed_margin if parsed_margin is not None else DEFAULT_SAFETY_OFFSET_USD
                updated["safety_offset_usd"] = format_offset(offset)
            changed = True
        # 旧 schedule を plan へ正規化（既存の plan があれば上書きしない）。
        old_schedule = updated.get("schedule")
        if isinstance(old_schedule, Mapping) and not isinstance(updated.get("plan"), Mapping):
            parsed_plan = _parse_plan(_stored_plan(updated), old_schedule)
            if parsed_plan is not None:
                updated["plan"] = parsed_plan.to_dict()
                changed = True
        if "safety_offset_usd" not in updated or updated["safety_offset_usd"] is None:
            updated["safety_offset_usd"] = format_offset(DEFAULT_SAFETY_OFFSET_USD)
            changed = True
        else:
            parsed_offset = signed_safety_offset(updated["safety_offset_usd"])
            if parsed_offset is None:
                # 不正な正の安全補正値が入っていた場合は既定 -1.2 に補正し、必ず無効化する。
                legacy_hist.setdefault("invalid_safety_offset_usd", str(updated["safety_offset_usd"]))
                updated["safety_offset_usd"] = format_offset(DEFAULT_SAFETY_OFFSET_USD)
                if updated.get("enabled") is True:
                    updated["enabled"] = False
                changed = True
        if legacy_hist and updated.get("legacy_history") != legacy_hist:
            updated["legacy_history"] = legacy_hist
            changed = True
        # 旧形式の cap/margin を持っていて enabled=True だった場合は安全のため無効化。
        if ("removed_cap_usd" in legacy_hist or "removed_safety_margin_usd" in legacy_hist) and updated.get("enabled") is True:
            updated["enabled"] = False
            changed = True
        return updated, changed

    if not isinstance(legacy_prepaid, Mapping) or "amount_usd" not in legacy_prepaid:
        return None, False

    legacy_hist: dict[str, Any] = {
        "migrated_from": "agent_jobs.prepaid_balances.openai",
        "amount_usd": str(legacy_prepaid.get("amount_usd")),
        "observed_at": legacy_prepaid.get("observed_at"),
    }
    if "grant_usd" in legacy_prepaid:
        legacy_hist["historical_grant_usd"] = str(legacy_prepaid.get("grant_usd"))
    if "expires_at" in legacy_prepaid:
        legacy_hist["historical_expires_at"] = legacy_prepaid.get("expires_at")

    draft: dict[str, Any] = {
        "enabled": False,
        "funding_class": FUNDING_CLASS,
        "safety_offset_usd": format_offset(DEFAULT_SAFETY_OFFSET_USD),
        "legacy_history": legacy_hist,
        "migrated_from": "agent_jobs.prepaid_balances.openai",
    }
    observed = utc(legacy_prepaid.get("observed_at"))
    amt = money(legacy_prepaid.get("amount_usd"))
    if amt is not None and observed is not None:
        draft["balance"] = {
            "amount_usd": format(amt, "f"),
            "observed_at": observed.isoformat(),
            "source": "owner_declared",
            "actor": "legacy_prepaid_record",
            "target": "openai_org_credit_balance",
        }
    return draft, True


def validate_settings(provider: str, raw: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """API 書込み用の厳格な検証と正規化。固定 cap・正の安全補正値は拒否する。"""
    current_now = now or datetime.now(timezone.utc)
    clean_provider = str(provider or "").strip().lower()
    if clean_provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"未対応のプロバイダーです: {provider}")
    if not isinstance(raw, Mapping):
        raise ValueError("配布クレジット設定はオブジェクトで指定してください")

    forbidden = sorted(set(raw.keys()) & FORBIDDEN_PERSISTED_KEYS)
    if forbidden:
        raise ValueError(
            f"固定上限または正の安全マージン（{', '.join(forbidden)}）は保存できません。"
            "符号付きの safety_offset_usd（0以下、例: -1.2）を使用してください"
        )
    unknown = sorted(set(raw.keys()) - ALLOWED_RECORD_KEYS)
    if unknown:
        raise ValueError(f"未定義の設定キーが含まれています: {', '.join(unknown)}")

    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("enabled は真偽値で指定してください")

    funding_class = str(raw.get("funding_class", FUNDING_CLASS) or FUNDING_CLASS)
    if funding_class != FUNDING_CLASS:
        raise ValueError("funding_class は granted_credit のみ指定できます")

    raw_offset = raw.get("safety_offset_usd", format_offset(DEFAULT_SAFETY_OFFSET_USD))
    offset = signed_safety_offset(raw_offset)
    if offset is None:
        raise ValueError("safety_offset_usd は 0 以下の符号付き USD 数値で指定してください（例: -1.2）")

    saved: dict[str, Any] = {
        "enabled": enabled,
        "funding_class": FUNDING_CLASS,
        "safety_offset_usd": format_offset(offset),
    }

    for key in ("organization_id", "project_id", "origin", "api_key_sha256"):
        value = raw.get(key)
        if value is not None and value != "":
            if not isinstance(value, str) or len(value) > 120 or value != value.strip():
                raise ValueError(f"{key} が不正です")
            if key == "api_key_sha256" and not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError("api_key_sha256 が不正です")
            saved[key] = value

    if "external_reserve_usd" in raw and raw["external_reserve_usd"] is not None:
        reserve = money(raw["external_reserve_usd"])
        if reserve is None:
            raise ValueError("external_reserve_usd が不正です")
        saved["external_reserve_usd"] = format(reserve, "f")

    if "eligible_models" in raw and raw["eligible_models"] is not None:
        if not isinstance(raw["eligible_models"], list):
            raise ValueError("eligible_models は文字列配列で指定してください")
        cleaned_models: list[str] = []
        seen_models: set[str] = set()
        for item in raw["eligible_models"]:
            name = _non_empty_str(item, max_len=200)
            if not name:
                raise ValueError("eligible_models に空または不正なモデル名が含まれています")
            lower = name.lower()
            if lower not in seen_models:
                seen_models.add(lower)
                cleaned_models.append(lower)
        saved["eligible_models"] = cleaned_models

    # Plan / schedule (informational facts only)
    plan_input = raw.get("plan")
    schedule_input = raw.get("schedule")
    if plan_input is not None and not isinstance(plan_input, Mapping):
        raise ValueError("plan はオブジェクトで指定してください")
    if schedule_input is not None and not isinstance(schedule_input, Mapping):
        raise ValueError("schedule はオブジェクトで指定してください")
    if plan_input is not None or schedule_input is not None:
        p = dict(plan_input or {})
        s = dict(schedule_input or {})
        plan_out: dict[str, Any] = {}
        if "monthly_fee_usd" in p and p["monthly_fee_usd"] is not None:
            fee = money(p["monthly_fee_usd"])
            if fee is None:
                raise ValueError("plan.monthly_fee_usd が不正です")
            plan_out["monthly_fee_usd"] = format(fee, "f")
        day_raw = p.get("billing_day_of_month", s.get("day_of_month"))
        if day_raw is not None:
            if type(day_raw) is not int or not (1 <= day_raw <= 31):
                raise ValueError("更新日（billing_day_of_month）は 1〜31 の整数で指定してください")
            plan_out["billing_day_of_month"] = day_raw
        next_raw = p.get("next_renewal_on", s.get("next_expected_on"))
        if next_raw is not None:
            parsed_next = iso_date(next_raw)
            if parsed_next is None:
                raise ValueError("次回更新予定日（next_renewal_on）は YYYY-MM-DD 形式で指定してください")
            plan_out["next_renewal_on"] = parsed_next
        if p.get("plan_name"):
            name = _non_empty_str(p["plan_name"], max_len=80)
            if name is None:
                raise ValueError("plan.plan_name が不正です")
            plan_out["plan_name"] = name
        if plan_out:
            saved["plan"] = plan_out

    if "auto_recharge" in raw and raw["auto_recharge"] is not None:
        ar = _parse_auto_recharge(raw["auto_recharge"], now=current_now)
        if ar is None:
            raise ValueError("auto_recharge の確認記録（off / observed_at / actor）が不正です")
        saved["auto_recharge"] = ar.to_dict(include_actor=True)

    if "grant" in raw and raw["grant"] is not None:
        g = _parse_grant(raw["grant"], now=current_now)
        if g is None:
            raise ValueError("grant の確認記録（amount_usd / grant_id / expires_at / observed_at / source / actor）が不正です")
        saved["grant"] = g.to_dict(include_actor=True)

    if "balance" in raw and raw["balance"] is not None:
        b = _parse_balance(raw["balance"], now=current_now)
        if b is None:
            raise ValueError("balance の確認記録（amount_usd / observed_at / source / actor）が不正です")
        saved["balance"] = b.to_dict(include_actor=True)

    if "period_usage" in raw and raw["period_usage"] is not None:
        pu = _parse_period_usage(raw["period_usage"], now=current_now)
        if pu is None:
            raise ValueError("period_usage の確認記録（amount_usd / observed_at / source / actor）が不正です")
        saved["period_usage"] = pu.to_dict(include_actor=True)

    if "external_limit" in raw and raw["external_limit"] is not None:
        ext_in = raw["external_limit"]
        if not isinstance(ext_in, Mapping):
            raise ValueError("external_limit はオブジェクトで指定してください")
        if "planned_usd" in ext_in:
            raise ValueError("external_limit.planned_usd は許可の根拠にできません。確認済みの enforce_limit_usd を記録してください")
        ext_out: dict[str, Any] = {"read_only": True}
        limit_raw = ext_in.get("enforce_limit_usd", ext_in.get("confirmed_usd"))
        if limit_raw is not None:
            enforce_val = money(limit_raw)
            if enforce_val is None:
                raise ValueError("external_limit.enforce_limit_usd が不正です")
            ext_out["enforce_limit_usd"] = format(enforce_val, "f")
        if ext_in.get("month") is not None:
            m = _valid_month(ext_in["month"])
            if m is None:
                raise ValueError("external_limit.month は YYYY-MM 形式で指定してください")
            ext_out["month"] = m
        if ext_in.get("month_spend_usd") is not None:
            ms = money(ext_in["month_spend_usd"])
            if ms is None:
                raise ValueError("external_limit.month_spend_usd が不正です")
            ext_out["month_spend_usd"] = format(ms, "f")
        if ext_in.get("observed_at") is not None:
            obs = utc(ext_in["observed_at"])
            if obs is None or obs > current_now + timedelta(minutes=2):
                raise ValueError("external_limit.observed_at が不正です")
            ext_out["observed_at"] = obs.isoformat()
        if ext_in.get("source") is not None:
            if ext_in["source"] not in OBSERVATION_SOURCES:
                raise ValueError("external_limit.source が不正です")
            ext_out["source"] = ext_in["source"]
        if ext_in.get("actor") is not None:
            act = _non_empty_str(ext_in["actor"], max_len=120)
            if act is None:
                raise ValueError("external_limit.actor が不正です")
            ext_out["actor"] = act
        if len(ext_out) > 1:
            saved["external_limit"] = ext_out

    if "epoch" in raw and raw["epoch"] is not None:
        ep = _parse_epoch(raw["epoch"])
        if ep is None:
            raise ValueError("epoch.id が不正です")
        saved["epoch"] = ep.to_dict(include_actor=True)

    if isinstance(raw.get("legacy_history"), Mapping):
        saved["legacy_history"] = copy.deepcopy(dict(raw["legacy_history"]))
    if isinstance(raw.get("migrated_from"), str) and raw["migrated_from"].strip():
        saved["migrated_from"] = raw["migrated_from"].strip()
    if isinstance(raw.get("history"), list):
        saved["history"] = copy.deepcopy(raw["history"])
    if type(raw.get("config_version")) is int and raw["config_version"] >= 0:
        saved["config_version"] = raw["config_version"]

    parsed = parse_settings(clean_provider, saved, now=current_now)
    if enabled:
        check = evaluate(parsed, Spend(), now=current_now)
        if not check.open:
            raise ValueError(f"有効化条件を満たしていません: {stop_reason_label(check.reason)} ({check.reason})")

    return saved


def _pricing_field(value: Any, key: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(key)
    return getattr(value, "threshold_input_tokens" if key == "threshold_tokens" else key, None)


def _rule_rates_for_tokens(rule: Any, input_tokens: int, output_tokens: int) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    """PricingRule から適用単価（USD / 1M tokens）を取り出す。未知形式は None を返して fail-closed。"""
    if rule is None:
        return None, None, None, None
    kind = getattr(rule, "pricing_kind", None)
    rates = getattr(rule, "rates", None)
    if kind not in {"flat_token", "tiered_token"} or not isinstance(rates, Mapping):
        return None, None, None, None

    active_rates: Mapping[str, Any] = rates
    if kind == "tiered_token":
        tiers = getattr(rule, "tiers", None) or ()
        matched = None
        for tier in tiers:
            max_in = _pricing_field(tier, "max_input_tokens")
            if max_in is None or input_tokens <= max_in:
                matched = _pricing_field(tier, "rates")
                break
        if isinstance(matched, Mapping):
            active_rates = matched
        else:
            return None, None, None, None

    in_rate = money(active_rates.get("input"))
    out_rate = money(active_rates.get("output"))
    if in_rate is None or out_rate is None:
        return None, None, None, None

    cached_rate = money(active_rates.get("cached_input")) if active_rates.get("cached_input") is not None else in_rate
    cache_write_rate = money(active_rates.get("cache_write")) if active_rates.get("cache_write") is not None else in_rate
    if cached_rate is None or cache_write_rate is None:
        return None, None, None, None

    long_ctx = getattr(rule, "long_context", None)
    if long_ctx is not None:
        threshold = _pricing_field(long_ctx, "threshold_tokens")
        if type(threshold) is not int or threshold < 0:
            return None, None, None, None
        if input_tokens > threshold:
            in_mult = money(_pricing_field(long_ctx, "input_multiplier"))
            out_mult = money(_pricing_field(long_ctx, "output_multiplier"))
            if not in_mult or not out_mult:
                return None, None, None, None
            in_rate = in_rate * in_mult
            out_rate = out_rate * out_mult
            if cached_rate is not None:
                cached_rate = cached_rate * in_mult
            if cache_write_rate is not None:
                cache_write_rate = cache_write_rate * in_mult

    return in_rate, out_rate, cached_rate, cache_write_rate


def worst_case_cost(rule: Any, input_tokens: int, output_tokens: int) -> Decimal | None:
    """送信前の最大消費見積（USD、ROUND_CEILING）。料金不明・0 以下は None。"""
    if type(input_tokens) is not int or type(output_tokens) is not int or input_tokens < 0 or output_tokens < 0:
        return None
    # 小さい入力帯の方が高単価でも最大入力だけで過小予約しない。
    boundaries = {input_tokens}
    for tier in getattr(rule, "tiers", ()) or ():
        end = _pricing_field(tier, "max_input_tokens")
        if end is not None:
            if type(end) is not int or end < 0:
                return None
            boundaries.add(min(input_tokens, end))
    context = getattr(rule, "long_context", None)
    if context is not None:
        threshold = _pricing_field(context, "threshold_tokens")
        if type(threshold) is not int or threshold < 0:
            return None
        boundaries.add(min(input_tokens, threshold))
    raw = ZERO
    for size in boundaries:
        in_rate, out_rate, cached_rate, write_rate = _rule_rates_for_tokens(rule, size, output_tokens)
        if in_rate is None or out_rate is None or cached_rate is None or write_rate is None:
            return None
        cost = (Decimal(size) * max(in_rate, cached_rate, write_rate) + Decimal(output_tokens) * out_rate) / MILLION
        raw = max(raw, cost)
    if not raw.is_finite() or raw <= ZERO:
        return None
    return _ceil(raw)


def actual_cost(
    rule: Any,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal | None:
    """実績トークンから USD 消費額を算出する（ROUND_CEILING）。"""
    if any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens, cached_tokens, cache_write_tokens)):
        return None
    if cached_tokens + cache_write_tokens > input_tokens:
        return None
    in_rate, out_rate, cached_rate, cache_write_rate = _rule_rates_for_tokens(rule, input_tokens, output_tokens)
    if in_rate is None or out_rate is None:
        return None
    uncached = input_tokens - cached_tokens - cache_write_tokens
    c_rate = cached_rate if cached_rate is not None else in_rate
    w_rate = cache_write_rate if cache_write_rate is not None else in_rate
    raw = (
        Decimal(uncached) * in_rate
        + Decimal(cached_tokens) * c_rate
        + Decimal(cache_write_tokens) * w_rate
        + Decimal(output_tokens) * out_rate
    ) / MILLION
    if not raw.is_finite() or raw < ZERO:
        return None
    return _ceil(raw)


def stored_record(config: Any, provider: str) -> Mapping[str, Any] | None:
    """config オブジェクトまたは dict から ``agent_jobs.credit_allowance.<provider>`` を読む。"""
    from .runtime_policy_utils import config_get

    all_records = config_get(config, SETTING_ROOT, None)
    if not isinstance(all_records, Mapping):
        return None
    item = all_records.get(str(provider or "").strip().lower())
    return item if isinstance(item, Mapping) else None


# ---- Process-local read-only projection cache (DB ledger remains authoritative) ----

_PROJECTION_LOCK = threading.Lock()
_PROJECTIONS: dict[str, tuple[datetime, Evaluation, str]] = {}


def record_projection(provider: str, evaluation: Evaluation, *, epoch_id: str = "", now: datetime | None = None) -> None:
    clean = str(provider or "").strip().lower()
    with _PROJECTION_LOCK:
        _PROJECTIONS[clean] = (now or datetime.now(timezone.utc), evaluation, epoch_id)


def projection(provider: str) -> tuple[datetime, Evaluation, str] | None:
    clean = str(provider or "").strip().lower()
    with _PROJECTION_LOCK:
        return _PROJECTIONS.get(clean)


def reset_projection_for_tests() -> None:
    with _PROJECTION_LOCK:
        _PROJECTIONS.clear()


def route_open(config: Any, provider: str, model: str | None = None, *, now: datetime | None = None) -> bool:
    """ルーティング時の高速判定。最終ゲートは送信境界の DB 行ロック予約。"""
    clean_provider = str(provider or "").strip().lower()
    raw = stored_record(config, clean_provider)
    if raw is None:
        return False
    current_now = now or datetime.now(timezone.utc)
    settings = parse_settings(clean_provider, raw, now=current_now)
    if model is not None:
        clean_model = str(model).strip().lower()
        if not clean_model or clean_model not in settings.eligible_models:
            return False
    static_eval = evaluate(settings, Spend(), now=current_now)
    if not static_eval.open:
        return False
    cached = projection(clean_provider)
    if cached is not None:
        _, proj_eval, proj_epoch = cached
        cfg_epoch = settings.epoch.id if settings.epoch else ""
        if (not cfg_epoch or not proj_epoch or cfg_epoch == proj_epoch) and not proj_eval.open:
            return False
    return True


def describe_from_config(
    config: Any,
    provider: str,
    *,
    include_actor: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """DB 接続なしでも構成済みの状態・停止理由を安全に返す表示用サマリー。"""
    current_now = now or datetime.now(timezone.utc)
    clean_provider = str(provider or "").strip().lower()
    raw = stored_record(config, clean_provider)
    settings = parse_settings(clean_provider, raw, now=current_now)
    evaluation = evaluate(settings, Spend(), now=current_now)
    reason = "ledger_unavailable" if evaluation.open else evaluation.reason
    return {
        "provider": clean_provider,
        "funding_class": settings.funding_class,
        "enabled": settings.enabled,
        "open": False,
        "reason": reason,
        "reason_label": stop_reason_label(reason),
        "safety_offset_usd": format_offset(settings.safety_offset_usd),
        "effective_cap_usd": displayed_cap(settings),
        "limit_usd": format_usd(ZERO),
        "binding": evaluation.binding,
        "plan": settings.plan.to_dict() if settings.plan else None,
        "grant": settings.grant.to_dict(include_actor=include_actor) if settings.grant else None,
        "balance": settings.balance.to_dict(include_actor=include_actor) if settings.balance else None,
        "period_usage": settings.period_usage.to_dict(include_actor=include_actor) if settings.period_usage else None,
        "auto_recharge": settings.auto_recharge.to_dict(include_actor=include_actor) if settings.auto_recharge else None,
        "external_limit": {
            **(settings.external_limit.to_dict(include_actor=include_actor) if settings.external_limit else {"read_only": True, "confirmed": False}),
            "state": evaluation.external_state,
            "recommended_usd": format_usd(evaluation.recommended_external_limit),
            "recommended_exact": evaluation.recommended_external_limit_exact,
        },
        "eligible_models": list(settings.eligible_models),
        "organization_id": settings.organization_id,
        "external_reserve_usd": format(settings.external_reserve_usd, "f"),
        "legacy_history": copy.deepcopy(settings.legacy_history) if settings.legacy_history else None,
        "terms": {k: format_usd(v) for k, v in evaluation.terms.items()},
        "period_used_usd": displayed_period_usage(settings, evaluation),
        "config_version": settings.config_version,
        "ledger_available": False,
        "owner_observation": display_observations(raw) if not settings.enabled else None,
    }
