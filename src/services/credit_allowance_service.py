"""配布クレジット共有 USD 台帳のトランザクション管理（原子的予約・実績精算・再起動後保留）。

ロック順序を常に ``AppConfigSetting(GLOBAL_CONFIG_KEY) -> CreditAllowancePool(pool_id)`` に固定し、
複数モデル・チャット・エージェント・Job・再試行・ストリームからの並列アクセスを PostgreSQL の行ロック
（``FOR UPDATE``）で直列化する。
"""
from __future__ import annotations

import copy
import hmac
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..app_config_store import GLOBAL_CONFIG_KEY
from ..memory.models import AppConfigSetting
from ..memory.models.free_team import CreditAllowancePool, CreditAllowanceReservation
from ..security.field_crypto import decrypt_json_secret_leaves, encrypt_json_secret_leaves
from . import credit_allowance as ca
from .free_team_service import FreeTeamUnavailableError

RESERVATION_TTL = timedelta(minutes=10)
MAX_HISTORY_ITEMS = 50
MAX_POOL_EVENTS = 100


class CreditAllowanceUnavailable(FreeTeamUnavailableError):
    """配布クレジット枠が安全条件を満たさず送信を拒否した（自己負担へ暗黙移行しない）。"""

    def __init__(
        self,
        code: str,
        *,
        pre_send: bool = True,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = str(code or "allowance_disabled")
        self.pre_send = bool(pre_send)
        self.detail = dict(detail or {})
        super().__init__(self.code)


class CreditAllowanceConfigError(ValueError):
    def __init__(self, code: str, message: str, *, status: int = 400) -> None:
        self.code = code
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class CreditAllowanceLease:
    reservation_id: uuid.UUID
    pool_id: str
    provider: str
    epoch_id: str
    model: str
    estimate_usd: Decimal
    organization_id: str = ""


def _as_utc(stamp: datetime | None) -> datetime | None:
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _naive_utc(stamp: datetime) -> datetime:
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


async def _load_config_row(
    session: AsyncSession, *, lock: bool = False
) -> tuple[AppConfigSetting | None, dict[str, Any]]:
    query = select(AppConfigSetting).where(AppConfigSetting.key == GLOBAL_CONFIG_KEY)
    if lock:
        # A prior route check can have cached an older identity in this Session.
        query = query.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None or not isinstance(row.value, Mapping):
        return row, {}
    decrypted = decrypt_json_secret_leaves(copy.deepcopy(dict(row.value)), aad_prefix="app_config_settings.value")
    return row, decrypted


def _extract_raw_allowance(config_value: Mapping[str, Any], provider: str) -> Mapping[str, Any] | None:
    jobs = config_value.get("agent_jobs")
    if not isinstance(jobs, Mapping):
        return None
    root = jobs.get("credit_allowance")
    if not isinstance(root, Mapping):
        return None
    item = root.get(provider)
    return item if isinstance(item, Mapping) else None


async def _get_or_create_pool(
    session: AsyncSession,
    *,
    provider: str,
    settings: ca.AllowanceSettings,
    now: datetime,
    lock: bool = True,
    create: bool = True,
) -> CreditAllowancePool | None:
    pool_id = ca.pool_id_for(provider, settings.organization_id)
    query = select(CreditAllowancePool).where(CreditAllowancePool.id == pool_id)
    if lock:
        query = query.with_for_update()
    pool = (await session.execute(query)).scalar_one_or_none()
    if pool is not None and (pool.provider != provider or pool.organization_id != settings.organization_id):
        raise CreditAllowanceUnavailable("organization_mismatch")
    if pool is not None or not create:
        return pool

    initial_epoch = settings.epoch.id if settings.epoch else "initial"
    pool = CreditAllowancePool(
        id=pool_id,
        provider=provider,
        organization_id=settings.organization_id,
        funding_class=ca.FUNDING_CLASS,
        epoch_id=initial_epoch,
        epoch_started_at=settings.grant.observed_at if settings.grant else now,
        events=[{"event": "pool_initialized", "epoch_id": initial_epoch, "at": now.isoformat(),
                 "grant_id": settings.grant.grant_id if settings.grant else None}],
        created_at=now,
        updated_at=now,
    )
    session.add(pool)
    await session.flush()
    if lock:
        pool = (
            await session.execute(
                select(CreditAllowancePool).where(CreditAllowancePool.id == pool_id).with_for_update()
            )
        ).scalar_one()
    return pool


async def expire_stale_reservations(
    session: AsyncSession,
    pool_id: str,
    *,
    now: datetime,
) -> int:
    """期限切れの未精算予約（クラッシュ・再起動・タイムアウト等）を ``uncertain`` へ移す。

    未送信の証明がないため ``released`` にせず、見積額（``estimate_usd``）を保留し続ける。
    """
    rows = (
        await session.execute(
            select(CreditAllowanceReservation)
            .where(
                CreditAllowanceReservation.pool_id == pool_id,
                CreditAllowanceReservation.status == "reserved",
                CreditAllowanceReservation.expires_at <= now,
            )
            .with_for_update()
        )
    ).scalars().all()
    count = 0
    for row in rows:
        row.status = "uncertain"
        row.settled_at = now
        detail = dict(row.detail or {})
        detail["expired_at"] = now.isoformat()
        detail["reason"] = "reservation_expired_uncertain"
        row.detail = detail
        count += 1
    if count:
        await session.flush()
    return count


async def _scan_untracked_token_usage(
    session: AsyncSession,
    *,
    provider: str,
    known_reservation_ids: set[str],
    epoch_since: datetime,
    balance_since: datetime | None,
    external_since: datetime | None,
    period_usage_since: datetime | None,
) -> tuple[Decimal, Decimal, Decimal, Decimal, bool]:
    """``token_usage`` のうち予約台帳に紐付かない有料利用のみを重複排除して集計する。

    - ``quota_reservation_id`` が ``credit_allowance_reservations`` に存在する行は二重計上防止のため除外。
    - ``free_incentive_group`` が付いている行または ``pricing_status`` が無料枠の行は配布枠から除外。
    - 料金不明の有料行が存在すれば ``unknown=True``（fail-closed）を返す。
    """
    watermarks = [epoch_since]
    for stamp in (balance_since, external_since, period_usage_since):
        if stamp is not None:
            watermarks.append(stamp)
    earliest = _naive_utc(min(watermarks))

    # 照合不能を消費ゼロと区別する。DB エラー時はトランザクションごと失敗させる。
    cols = await session.scalars(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'token_usage' AND table_schema = current_schema()"
        )
    )
    select_cols = [
        "created_at", "provider_reported_cost", "pricing_status", "list_total_cost",
        "quota_reservation_id", "free_incentive_group",
    ]
    if not {"provider", *select_cols} <= set(cols):
        return ca.ZERO, ca.ZERO, ca.ZERO, ca.ZERO, True

    sql = text(
        f"SELECT {', '.join(select_cols)} FROM token_usage "
        "WHERE provider = :provider AND created_at >= :earliest"
    )
    rows = (await session.execute(sql, {"provider": provider, "earliest": earliest})).mappings().all()

    since_epoch = ca.ZERO
    since_balance = ca.ZERO
    since_external = ca.ZERO
    since_period = ca.ZERO
    unknown = False

    for item in rows:
        if str(item["quota_reservation_id"]) in known_reservation_ids:
            continue
        status = str(item.get("pricing_status") or "").strip().lower()
        if item["free_incentive_group"]:
            continue
        if status in {"free_tier", "complimentary"}:
            continue

        reported = item.get("provider_reported_cost")
        # 推計単価・キャッシュ割引を請求額の証跡に昇格させない。
        cost = ca.money(reported)

        created = _as_utc(item.get("created_at"))
        if created is None:
            continue

        if cost is None:
            # 料金不明の有料レコードが観測範囲内にある場合は fail-closed。
            unknown = True
            continue

        if created >= epoch_since:
            since_epoch += cost
        if balance_since is not None and created >= balance_since:
            since_balance += cost
        if external_since is not None and created >= external_since:
            since_external += cost
        if period_usage_since is not None and created >= period_usage_since:
            since_period += cost

    return since_epoch, since_balance, since_external, since_period, unknown


async def _aggregate_spend(
    session: AsyncSession,
    *,
    pool: CreditAllowancePool | None,
    provider: str,
    settings: ca.AllowanceSettings,
) -> tuple[ca.Spend, dict[str, Any]]:
    """台帳予約行 + 重複排除済み TokenUsage から ``Spend`` と表示サマリーを構築する。"""
    # 台帳の初期化前に別経路で使った分も、表示と初回予約の両方で控除する。
    if pool is not None:
        epoch_started = _as_utc(pool.epoch_started_at)
        epoch_id = pool.epoch_id
        rows = await session.scalars(
            select(CreditAllowanceReservation)
            .where(CreditAllowanceReservation.pool_id == pool.id)
            .order_by(CreditAllowanceReservation.created_at.desc())
        )
    elif settings.grant is not None:
        epoch_started = settings.grant.observed_at
        epoch_id = settings.epoch.id if settings.epoch else "initial"
        rows = ()
    else:
        return ca.Spend(), {
            "settled_usd": "0.000000",
            "uncertain_usd": "0.000000",
            "reserved_usd": "0.000000",
            "active_reservations_count": 0,
            "uncertain_count": 0,
            "uncertain_holds": [],
        }

    if epoch_started is None:
        raise CreditAllowanceUnavailable("ledger_unavailable", pre_send=True)

    epoch_settled = ca.ZERO
    epoch_uncertain = ca.ZERO
    reserved = ca.ZERO
    since_balance = ca.ZERO
    since_external = ca.ZERO
    since_period_usage = ca.ZERO
    active_count = 0
    uncertain_holds: list[dict[str, Any]] = []
    known_ids: set[str] = set()

    balance_at = settings.balance.observed_at if settings.balance else None
    external_at = (
        settings.external_limit.observed_at
        if settings.external_limit and settings.external_limit.confirmed
        else None
    )
    period_usage_at = settings.period_usage.observed_at if settings.period_usage else None

    for row in rows:
        known_ids.add(str(row.id))
        created = _as_utc(row.created_at) or epoch_started
        settled_at = _as_utc(row.settled_at) or created
        estimate = Decimal(str(row.estimate_usd or "0"))
        actual = Decimal(str(row.actual_usd)) if row.actual_usd is not None else None

        if row.status == "reserved":
            reserved += estimate
            active_count += 1
            continue

        if row.status == "released":
            continue

        effective_charge = actual if (row.status == "settled" and actual is not None) else estimate

        if row.epoch_id == epoch_id or row.status == "uncertain":
            if row.status == "settled" and actual is not None:
                epoch_settled += actual
            else:
                epoch_uncertain += estimate

        if row.status == "uncertain":
            uncertain_holds.append(row.to_dict())

        # 水位線以降に作成または確定した消費・保留を計上（作成時刻ベースで漏れを防止）。
        if balance_at is not None and (row.status == "uncertain" or created >= balance_at or settled_at >= balance_at):
            since_balance += effective_charge
        if external_at is not None and (row.status == "uncertain" or created >= external_at or settled_at >= external_at):
            since_external += effective_charge
        if period_usage_at is not None and (row.status == "uncertain" or created >= period_usage_at or settled_at >= period_usage_at):
            since_period_usage += effective_charge

    un_epoch, un_balance, un_external, un_period, un_unknown = await _scan_untracked_token_usage(
        session,
        provider=provider,
        known_reservation_ids=known_ids,
        epoch_since=epoch_started,
        balance_since=balance_at,
        external_since=external_at,
        period_usage_since=period_usage_at,
    )

    spend = ca.Spend(
        epoch_settled=epoch_settled,
        epoch_uncertain=epoch_uncertain,
        reserved=reserved,
        since_balance=since_balance,
        since_external=since_external,
        since_period_usage=since_period_usage,
        untracked_since_epoch=un_epoch,
        untracked_since_balance=un_balance,
        untracked_since_external=un_external,
        untracked_since_period_usage=un_period,
        untracked_unknown=un_unknown,
    )
    summary = {
        "settled_usd": ca.format_usd(epoch_settled),
        "uncertain_usd": ca.format_usd(epoch_uncertain),
        "reserved_usd": ca.format_usd(reserved),
        "since_balance_usd": ca.format_usd(since_balance + un_balance),
        "since_external_usd": ca.format_usd(since_external + un_external),
        "untracked_usd": ca.format_usd(un_epoch),
        "untracked_unknown": un_unknown,
        "active_reservations_count": active_count,
        "uncertain_count": len(uncertain_holds),
        "uncertain_holds": uncertain_holds[:25],
    }
    return spend, summary


def _maybe_rotate_pool_epoch(
    pool: CreditAllowancePool,
    settings: ca.AllowanceSettings,
    *,
    now: datetime,
    actor: str = "system",
) -> bool:
    """4 確認が全て揃った新 epoch のみ進行させる。予定日や暦月だけでは進めない。"""
    can_rotate, _ = ca.can_rotate_epoch(settings, pool.epoch_id, now=now)
    if not can_rotate or settings.epoch is None:
        return False
    if (settings.grant is None or settings.grant.observed_at <= _as_utc(pool.epoch_started_at)
            or any(event.get("grant_id") == settings.grant.grant_id for event in pool.events or [])):
        return False
    prev_epoch = pool.epoch_id
    pool.epoch_id = settings.epoch.id
    pool.epoch_started_at = settings.grant.observed_at if settings.grant else now
    pool.updated_at = now
    events = list(pool.events or [])
    events.append(
        {
            "event": "epoch_rotated",
            "grant_id": settings.grant.grant_id,
            "from_epoch_id": prev_epoch,
            "to_epoch_id": pool.epoch_id,
            "grant_usd": format(settings.grant.amount_usd, "f") if settings.grant else None,
            "safety_offset_usd": ca.format_offset(settings.safety_offset_usd),
            "effective_cap_usd": ca.format_usd(settings.effective_cap_usd),
            "actor": actor,
            "at": now.isoformat(),
        }
    )
    pool.events = events[-MAX_POOL_EVENTS:]
    return True


async def reserve(
    session: AsyncSession,
    *,
    provider: str,
    model: str,
    estimate_usd: Decimal | None,
    rule: Any = None,
    caller: str = "",
    organization_id: str = "",
    project_id: str = "",
    api_key_sha256: str = "",
    origin: str = "",
    detail: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    lease_ttl: timedelta = RESERVATION_TTL,
) -> CreditAllowanceLease:
    """共有配布クレジット台帳へ送信前の最大消費見積を原子的に予約する。"""
    clean_provider = str(provider or "").strip().lower()
    clean_model = str(model or "").strip().lower()

    # ロック順序 1: AppConfigSetting
    _, config_value = await _load_config_row(session, lock=True)
    current_now = now or datetime.now(timezone.utc)
    raw = _extract_raw_allowance(config_value, clean_provider)
    settings = ca.parse_settings(clean_provider, raw, now=current_now)

    if not settings.enabled:
        raise CreditAllowanceUnavailable(settings.invalid_reason or "allowance_disabled")
    if not organization_id or settings.organization_id != organization_id:
        raise CreditAllowanceUnavailable("organization_mismatch")
    if (
        not ca.valid_binding(clean_provider, organization_id, project_id, origin, api_key_sha256)
        or not ca.valid_binding(settings.provider, settings.organization_id, settings.project_id,
                                settings.origin, settings.api_key_sha256)
        or project_id != settings.project_id or origin != settings.origin
        or not hmac.compare_digest(api_key_sha256, settings.api_key_sha256)
    ):
        raise CreditAllowanceUnavailable("credential_mismatch")

    # ロック順序 2: CreditAllowancePool
    pool = await _get_or_create_pool(
        session,
        provider=clean_provider,
        settings=settings,
        now=current_now,
        lock=True,
        create=True,
    )
    assert pool is not None

    await expire_stale_reservations(session, pool.id, now=current_now)
    _maybe_rotate_pool_epoch(pool, settings, now=current_now)
    if settings.epoch and settings.epoch.id != pool.epoch_id:
        raise CreditAllowanceUnavailable("epoch_unconfirmed")

    spend, _ = await _aggregate_spend(session, pool=pool, provider=clean_provider, settings=settings)
    current_now = now or datetime.now(timezone.utc)
    evaluation = ca.evaluate(settings, spend, now=current_now)
    ca.record_projection(clean_provider, evaluation, epoch_id=pool.epoch_id, now=current_now)

    if not evaluation.open:
        raise CreditAllowanceUnavailable(
            evaluation.reason or "allowance_disabled",
            pre_send=True,
            detail={"binding": evaluation.binding, "limit_usd": ca.format_usd(evaluation.limit)},
        )

    if not clean_model or clean_model not in settings.eligible_models:
        raise CreditAllowanceUnavailable(
            "model_not_eligible",
            pre_send=True,
            detail={"model": clean_model, "eligible_models": list(settings.eligible_models)},
        )

    if estimate_usd is None or not isinstance(estimate_usd, Decimal) or not estimate_usd.is_finite() or estimate_usd <= ca.ZERO:
        raise CreditAllowanceUnavailable("price_unknown", pre_send=True, detail={"model": clean_model})

    rounded_est = ca._ceil(estimate_usd)
    blocker = ca.admission_blocker(evaluation, rounded_est)
    if blocker:
        raise CreditAllowanceUnavailable(
            blocker,
            pre_send=True,
            detail={
                "estimate_usd": format(rounded_est, "f"),
                "limit_usd": ca.format_usd(evaluation.limit),
                "binding": evaluation.binding,
            },
        )

    reservation = CreditAllowanceReservation(
        id=uuid.uuid4(),
        pool_id=pool.id,
        epoch_id=pool.epoch_id,
        status="reserved",
        kind="request",
        provider=clean_provider,
        organization_id=settings.organization_id or organization_id.strip(),
        model=clean_model,
        caller=str(caller or "")[:120],
        estimate_usd=rounded_est,
        actual_usd=None,
        created_at=current_now,
        expires_at=current_now + lease_ttl,
        settled_at=None,
        detail=dict(detail or {}),
    )
    session.add(reservation)
    await session.flush()

    # 予約後の最新投影を更新（次候補ルーティング用）
    post_spend = ca.Spend(
        epoch_settled=spend.epoch_settled,
        epoch_uncertain=spend.epoch_uncertain,
        reserved=spend.reserved + rounded_est,
        since_balance=spend.since_balance,
        since_external=spend.since_external,
        since_period_usage=spend.since_period_usage,
        untracked_since_epoch=spend.untracked_since_epoch,
        untracked_since_balance=spend.untracked_since_balance,
        untracked_since_external=spend.untracked_since_external,
        untracked_since_period_usage=spend.untracked_since_period_usage,
        untracked_unknown=spend.untracked_unknown,
    )
    post_eval = ca.evaluate(settings, post_spend, now=current_now)
    ca.record_projection(clean_provider, post_eval, epoch_id=pool.epoch_id, now=current_now)

    return CreditAllowanceLease(
        reservation_id=reservation.id,
        pool_id=pool.id,
        provider=clean_provider,
        epoch_id=pool.epoch_id,
        model=clean_model,
        estimate_usd=rounded_est,
        organization_id=reservation.organization_id,
    )


async def settle(
    session: AsyncSession,
    lease: CreditAllowanceLease,
    *,
    outcome: str,
    actual_usd: Decimal | None = None,
    detail: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> CreditAllowanceReservation | None:
    """送信完了・中断・未送信証明に応じて予約行を確定する（二重精算・安易な解放を防止）。"""
    current_now = now or datetime.now(timezone.utc)

    # ロック順序 1: AppConfigSetting -> 2: Pool -> 3: Reservation
    _, config_value = await _load_config_row(session, lock=True)
    pool = (
        await session.execute(
            select(CreditAllowancePool)
            .where(CreditAllowancePool.id == lease.pool_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    row = (
        await session.execute(
            select(CreditAllowanceReservation)
            .where(CreditAllowanceReservation.id == lease.reservation_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if (
        pool is None or row.pool_id != lease.pool_id or row.provider != lease.provider
        or row.epoch_id != lease.epoch_id or row.model != lease.model
        or row.organization_id != lease.organization_id or row.estimate_usd != lease.estimate_usd
    ):
        raise CreditAllowanceUnavailable("reservation_mismatch", pre_send=False)

    # 終端状態（settled / released）の二重精算は no-op として冪等に保護する。
    if row.status in {"settled", "released"}:
        return row

    merged_detail = dict(row.detail or {})
    if detail:
        merged_detail.update(detail)

    valid_actual = (
        ca._ceil(actual_usd)
        if (isinstance(actual_usd, Decimal) and actual_usd.is_finite() and actual_usd >= ca.ZERO)
        else None
    )

    if row.status == "reserved":
        if outcome == "released":
            row.status = "released"
            row.actual_usd = ca.ZERO
            row.settled_at = current_now
        elif outcome == "settled" and valid_actual is not None:
            row.status = "settled"
            row.actual_usd = valid_actual
            row.settled_at = current_now
        else:
            # 送信結果不明・金額欠落・中断・5xx 等は uncertain として見積額を保留し続ける。
            row.status = "uncertain"
            row.actual_usd = None
            row.settled_at = current_now
            merged_detail.setdefault("uncertain_reason", outcome or "unknown")
    elif row.status == "uncertain":
        # uncertain は決して released へ戻さない。実績金額が確定した場合だけ settled へ移す。
        if outcome == "settled" and valid_actual is not None:
            row.status = "settled"
            row.actual_usd = valid_actual
            row.settled_at = current_now
        else:
            merged_detail["re_uncertain_ignored"] = True

    row.detail = merged_detail
    await session.flush()

    if pool is not None:
        raw = _extract_raw_allowance(config_value, lease.provider)
        settings = ca.parse_settings(lease.provider, raw, now=current_now)
        spend, _ = await _aggregate_spend(session, pool=pool, provider=lease.provider, settings=settings)
        evaluation = ca.evaluate(settings, spend, now=current_now)
        ca.record_projection(lease.provider, evaluation, epoch_id=pool.epoch_id, now=current_now)

    return row


async def reconcile_uncertain(
    session: AsyncSession,
    *,
    provider: str,
    reservation_id: str | uuid.UUID,
    actual_usd: Decimal,
    actor: str,
    source: str = "provider_dashboard",
    note: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """保留中（uncertain）の予約を、確認済みの実額で精算する。"""
    current_now = now or datetime.now(timezone.utc)
    clean_provider = str(provider or "").strip().lower()
    if clean_provider not in ca.SUPPORTED_PROVIDERS:
        raise CreditAllowanceConfigError("provider_unsupported", f"未対応のプロバイダーです: {provider}", status=404)
    if source not in ca.OBSERVATION_SOURCES:
        raise CreditAllowanceConfigError("invalid_source", "確認元（source）が不正です", status=400)
    clean_actor = str(actor or "").strip()
    if not clean_actor:
        raise CreditAllowanceConfigError("actor_required", "確認者（actor）が必要です", status=400)
    parsed_actual = ca.money(actual_usd)
    if parsed_actual is None:
        raise CreditAllowanceConfigError("invalid_actual_usd", "actual_usd は 0 以上の USD 数値で指定してください", status=400)
    try:
        res_uuid = reservation_id if isinstance(reservation_id, uuid.UUID) else uuid.UUID(str(reservation_id))
    except (ValueError, TypeError) as exc:
        raise CreditAllowanceConfigError("invalid_reservation_id", "reservation_id が不正です", status=400) from exc

    _, config_value = await _load_config_row(session, lock=True)
    raw = _extract_raw_allowance(config_value, clean_provider)
    settings = ca.parse_settings(clean_provider, raw, now=current_now)
    pool = await _get_or_create_pool(
        session,
        provider=clean_provider,
        settings=settings,
        now=current_now,
        lock=True,
        create=False,
    )
    if pool is None:
        raise CreditAllowanceConfigError("pool_not_found", "共有クレジット台帳が存在しません", status=404)
    await expire_stale_reservations(session, pool.id, now=current_now)

    row = (
        await session.execute(
            select(CreditAllowanceReservation)
            .where(
                CreditAllowanceReservation.id == res_uuid,
                CreditAllowanceReservation.pool_id == pool.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise CreditAllowanceConfigError("reservation_not_found", "指定された予約レコードが見つかりません", status=404)
    if row.status != "uncertain":
        raise CreditAllowanceConfigError(
            "reservation_not_uncertain",
            f"保留中（uncertain）以外の予約は再照合できません（現在: {row.status}）",
            status=409,
        )

    rounded = ca._ceil(parsed_actual)
    row.status = "settled"
    row.actual_usd = rounded
    row.settled_at = current_now
    detail = dict(row.detail or {})
    detail["reconciled"] = {
        "actor": clean_actor,
        "source": source,
        "note": str(note or "")[:300],
        "reconciled_at": current_now.isoformat(),
        "actual_usd": format(rounded, "f"),
    }
    row.detail = detail

    events = list(pool.events or [])
    events.append(
        {
            "event": "uncertain_reconciled",
            "reservation_id": str(row.id),
            "estimate_usd": str(row.estimate_usd),
            "actual_usd": format(rounded, "f"),
            "actor": clean_actor,
            "source": source,
            "at": current_now.isoformat(),
        }
    )
    pool.events = events[-MAX_POOL_EVENTS:]
    pool.updated_at = current_now
    await session.flush()

    return await describe(session, clean_provider, include_actor=True, now=current_now)


def _check_observation_monotonic(previous: Mapping[str, Any] | None, updated: Mapping[str, Any]) -> None:
    """観測日時の巻き戻し（古い確認での上書き）を拒否する。"""
    if not isinstance(previous, Mapping):
        return
    for key in ("balance", "grant", "external_limit", "auto_recharge", "period_usage"):
        prev_sub = previous.get(key)
        next_sub = updated.get(key)
        if not isinstance(prev_sub, Mapping) or not isinstance(next_sub, Mapping):
            continue
        prev_ts = ca.utc(prev_sub.get("observed_at"))
        next_ts = ca.utc(next_sub.get("observed_at"))
        if prev_ts is not None and next_ts is not None and next_ts < prev_ts:
            raise CreditAllowanceConfigError(
                "observation_timestamp_rollback",
                f"{key}.observed_at は前回の確認日時より前の時刻にできません",
                status=409,
            )


async def save_settings(
    session: AsyncSession,
    *,
    provider: str,
    payload: Mapping[str, Any],
    actor: str,
    expected_config_version: int | None = None,
    manual: bool = False,
    now: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """配布クレジット設定を検証・保存し、``(saved_record, described_state)`` を返す。"""
    current_now = now or datetime.now(timezone.utc)
    clean_provider = str(provider or "").strip().lower()
    if clean_provider not in ca.SUPPORTED_PROVIDERS:
        raise CreditAllowanceConfigError("provider_unsupported", f"未対応のプロバイダーです: {provider}", status=404)
    clean_actor = str(actor or "").strip()
    if not clean_actor:
        raise CreditAllowanceConfigError("actor_required", "確認者（actor）が必要です", status=403)

    row, config_value = await _load_config_row(session, lock=True)
    if row is None:
        raise CreditAllowanceConfigError("config_store_not_ready", "設定ストアが初期化されていません", status=503)

    prev_raw = _extract_raw_allowance(config_value, clean_provider)
    prev_settings = ca.parse_settings(clean_provider, prev_raw, now=current_now)
    if expected_config_version is not None and expected_config_version != prev_settings.config_version:
        raise CreditAllowanceConfigError(
            "config_version_conflict",
            f"設定版が競合しています（期待: {expected_config_version}, 現在: {prev_settings.config_version}）",
            status=409,
        )

    candidate = copy.deepcopy(dict(payload))
    if manual:
        previous = prev_raw or {}
        for key in ("api_key_sha256", "origin", "project_id", "organization_id", "legacy_history", "migrated_from"):
            if key in candidate and candidate[key] != previous.get(key):
                raise CreditAllowanceConfigError("read_only", f"{key} は変更できません")
            if key in previous:
                candidate[key] = previous[key]
        for key in ("balance", "external_limit", "period_usage", "grant", "auto_recharge", "epoch"):
            old = previous.get(key)
            new = candidate.get(key)
            if isinstance(old, Mapping) and old.get("source") == "provider_api":
                # Always use the locked original, never browser-supplied sync evidence.
                candidate[key] = dict(old)
            elif isinstance(new, dict):
                if new.get("source") == "provider_api" or "grant_only" in new or "purchased_balance_usd" in new:
                    raise CreditAllowanceConfigError("read_only", "同期証跡は手入力できません")
                new["actor"] = clean_actor
        # A draft must never inherit the previous grant's synchronization proof.
        for key in ("grant", "epoch", "auto_recharge"):
            before = getattr(prev_settings, key)
            after = getattr(ca.parse_settings(clean_provider, candidate, now=current_now), key)
            if before == after or (before and after and
                    before.to_dict(include_actor=False) == after.to_dict(include_actor=False)):
                if key in previous:
                    candidate[key] = previous[key]
                continue
            if candidate.get("enabled") is True:
                raise CreditAllowanceConfigError("read_only", "付与と更新の同期確認が必要です")
            if isinstance(candidate.get("balance"), dict):
                candidate["balance"].pop("grant_only", None)

    # 確認記録の actor が省略されている場合、認証済みの本人 actor を補完する。
    for section in ("balance", "grant", "period_usage", "auto_recharge", "external_limit", "epoch"):
        sub = candidate.get(section)
        if isinstance(sub, dict) and sub and "actor" not in sub:
            if section != "external_limit" or any(k in sub for k in ("enforce_limit_usd", "confirmed_usd", "month_spend_usd", "observed_at")):
                sub["actor"] = clean_actor

    # 既存の読取専用履歴は引き継ぐ（上書き消失させない）
    if prev_raw and isinstance(prev_raw.get("legacy_history"), Mapping) and "legacy_history" not in candidate:
        candidate["legacy_history"] = copy.deepcopy(dict(prev_raw["legacy_history"]))
    if prev_raw and isinstance(prev_raw.get("migrated_from"), str) and "migrated_from" not in candidate:
        candidate["migrated_from"] = prev_raw["migrated_from"]

    try:
        validated = ca.validate_settings(clean_provider, candidate, now=current_now)
    except ValueError as exc:
        raise CreditAllowanceConfigError("invalid_allowance_settings", str(exc), status=400) from exc

    if manual and prev_raw:
        for key in ("subscription", "schedule", "cycle_observation"):
            if key in prev_raw:
                validated[key] = copy.deepcopy(prev_raw[key])
        ext = prev_raw.get("external_limit")
        if isinstance(ext, Mapping) and "planned_usd" in ext:
            validated.setdefault("external_limit", {})["planned_usd"] = ext["planned_usd"]
    _check_observation_monotonic(prev_raw, validated)

    next_version = prev_settings.config_version + 1
    history = list(prev_raw.get("history") or []) if isinstance(prev_raw, Mapping) and isinstance(prev_raw.get("history"), list) else []
    history.append(
        {
            "version": next_version,
            "actor": clean_actor,
            "at": current_now.isoformat(),
            "enabled": validated["enabled"],
            "safety_offset_usd": validated["safety_offset_usd"],
            "grant_usd": (validated.get("grant") or {}).get("amount_usd"),
            "balance_usd": (validated.get("balance") or {}).get("amount_usd"),
            "epoch_id": (validated.get("epoch") or {}).get("id"),
        }
    )
    validated["history"] = history[-MAX_HISTORY_ITEMS:]
    validated["config_version"] = next_version

    jobs = dict(config_value.get("agent_jobs") or {}) if isinstance(config_value.get("agent_jobs"), Mapping) else {}
    all_allowance = dict(jobs.get("credit_allowance") or {}) if isinstance(jobs.get("credit_allowance"), Mapping) else {}
    all_allowance[clean_provider] = validated
    jobs["credit_allowance"] = all_allowance
    config_value["agent_jobs"] = jobs

    row.value = encrypt_json_secret_leaves(config_value, aad_prefix="app_config_settings.value")
    await session.flush()

    settings = ca.parse_settings(clean_provider, validated, now=current_now)
    pool = await _get_or_create_pool(
        session,
        provider=clean_provider,
        settings=settings,
        now=current_now,
        lock=True,
        create=True,
    )
    assert pool is not None
    await expire_stale_reservations(session, pool.id, now=current_now)
    _maybe_rotate_pool_epoch(pool, settings, now=current_now, actor=clean_actor)

    described = await describe(session, clean_provider, include_actor=True, now=current_now)
    return validated, described


async def describe(
    session: AsyncSession,
    provider: str,
    *,
    include_actor: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """配布クレジット設定・動的実効上限・共有台帳集計・停止理由を一貫表示する。"""
    current_now = now or datetime.now(timezone.utc)
    clean_provider = str(provider or "").strip().lower()
    if clean_provider not in ca.SUPPORTED_PROVIDERS:
        raise CreditAllowanceConfigError("provider_unsupported", f"未対応のプロバイダーです: {provider}", status=404)

    _, config_value = await _load_config_row(session, lock=False)
    raw = _extract_raw_allowance(config_value, clean_provider)
    settings = ca.parse_settings(clean_provider, raw, now=current_now)
    pool = await _get_or_create_pool(
        session,
        provider=clean_provider,
        settings=settings,
        now=current_now,
        lock=False,
        create=False,
    )
    if pool is not None:
        await expire_stale_reservations(session, pool.id, now=current_now)
    spend, ledger_summary = await _aggregate_spend(session, pool=pool, provider=clean_provider, settings=settings)
    evaluation = ca.evaluate(settings, spend, now=current_now)
    pool_epoch_id = pool.epoch_id if pool is not None else (settings.epoch.id if settings.epoch else "initial")
    ca.record_projection(clean_provider, evaluation, epoch_id=pool_epoch_id, now=current_now)
    rotation_ready, rotation_missing = ca.can_rotate_epoch(settings, pool_epoch_id, now=current_now)

    return {
        "provider": clean_provider,
        "funding_class": settings.funding_class,
        "enabled": settings.enabled,
        "open": evaluation.open,
        "reason": evaluation.reason,
        "reason_label": ca.stop_reason_label(evaluation.reason),
        "safety_offset_usd": ca.format_offset(settings.safety_offset_usd),
        "effective_cap_usd": ca.displayed_cap(settings),
        "limit_usd": ca.format_usd(evaluation.limit),
        "binding": evaluation.binding,
        "period_used_usd": ca.displayed_period_usage(settings, evaluation),
        "plan": settings.plan.to_dict() if settings.plan else None,
        "grant": settings.grant.to_dict(include_actor=include_actor) if settings.grant else None,
        "balance": settings.balance.to_dict(include_actor=include_actor) if settings.balance else None,
        "period_usage": settings.period_usage.to_dict(include_actor=include_actor) if settings.period_usage else None,
        "auto_recharge": settings.auto_recharge.to_dict(include_actor=include_actor) if settings.auto_recharge else None,
        "external_limit": {
            **(
                settings.external_limit.to_dict(include_actor=include_actor)
                if settings.external_limit
                else {"read_only": True, "confirmed": False}
            ),
            "state": evaluation.external_state,
            "recommended_usd": ca.format_usd(evaluation.recommended_external_limit),
            "recommended_exact": evaluation.recommended_external_limit_exact,
        },
        "epoch": {
            "id": settings.epoch.id if settings.epoch else None,
            "confirmed_at": settings.epoch.confirmed_at.isoformat() if (settings.epoch and settings.epoch.confirmed_at) else None,
            "pool_epoch_id": pool_epoch_id,
            "pool_epoch_started_at": _as_utc(pool.epoch_started_at).isoformat() if pool else None,
            "rotation_ready": rotation_ready,
            "rotation_missing": list(rotation_missing),
        },
        "terms": {k: ca.format_usd(v) for k, v in evaluation.terms.items()},
        "ledger": ledger_summary,
        "eligible_models": list(settings.eligible_models),
        "organization_id": settings.organization_id,
        "external_reserve_usd": format(settings.external_reserve_usd, "f"),
        "legacy_history": copy.deepcopy(settings.legacy_history) if settings.legacy_history else None,
        "config_version": settings.config_version,
        "ledger_available": True,
        "owner_observation": ca.display_observations(raw) if not settings.enabled else None,
    }


def summary_view(view: Mapping[str, Any]) -> dict[str, Any]:
    """Keep shared quota views independent of credentials and private receipts."""
    result = {k: v for k, v in view.items() if k not in {
        "organization_id", "legacy_history", "epoch", "owner_observation", "auto_recharge",
    }}
    for key in ("balance", "grant", "period_usage", "external_limit"):
        if isinstance(result.get(key), Mapping):
            result[key] = {k: v for k, v in result[key].items() if k not in {"actor", "grant_id", "epoch_id"}}
    if result.get("grant"):
        result["grant"]["grant_id"] = ""
    if result.get("ledger"):
        result["ledger"] = {k: v for k, v in result["ledger"].items() if k != "uncertain_holds"}
    return result


def admin_settings_summary(view: Mapping[str, Any]) -> dict[str, Any]:
    """Explain the disabled draft to the admin model editor without changing ledger facts."""
    result = summary_view(view)
    observation = view.get("owner_observation")
    if view.get("enabled") is not False or not isinstance(observation, Mapping):
        return result
    facts = []
    for key, label in (("reported_spend_usd", "当期消費"), ("planned_usd", "外部 Enforce Limit")):
        amount = ca.money(observation.get(key))
        if amount is not None:
            facts.append(f"{label} {amount:.2f} USD")
    if facts:
        result["reason_label"] = f'{view["reason_label"]}。本人申告（未確認・送信許可の対象外）{"、".join(facts)}'
    return result


async def public_summary(session: AsyncSession, provider: str, *, now=None) -> dict[str, Any]:
    """Expose only quota totals, never billing identities, observations or receipts."""
    status = await describe(session, provider, include_actor=False, now=now)
    fields = ("enabled", "open", "reason", "limit_usd", "period_used_usd", "effective_cap_usd")
    return {**{k: status[k] for k in fields},
            "uncertain_count": status["ledger"]["uncertain_count"],
            "expires_at": (status["grant"] or {}).get("expires_at")}
