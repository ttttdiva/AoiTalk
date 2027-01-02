"""配布クレジット（月次配布枠）の読取・設定更新・保留予約再照合 API ルート。

- ``GET /api/credit-allowance/{provider}``: 認証済みユーザー向けに枠状態・動的実効上限・台帳集計・停止理由を返す。
- ``PUT /api/credit-allowance/{provider}``: 管理者（本人）確認のもと設定を検証・保存する。
  固定 ``cap_usd`` や正の ``safety_margin_usd`` / 正の ``safety_offset_usd`` は 400 で拒否する。
  外部 Organization Enforce Limit は読取・表示のみとし、外部 API を一切変更しない。
- ``POST /api/credit-allowance/{provider}/reconcile/{reservation_id}``:
  中断・再起動・使用量不明で ``uncertain`` 保留になった予約を、確認済み実績額で精算する。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.operations import Application, Depends

from ...memory.database import get_db_session
from ...services import credit_allowance as ca
from ...services import credit_allowance_service as ca_service


class CreditAllowancePlanSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    monthly_fee_usd: str | None = None
    billing_day_of_month: int | None = None
    next_renewal_on: str | None = None
    plan_name: str | None = None


class CreditAllowanceGrantSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    amount_usd: str
    observed_at: str
    source: str
    grant_id: str
    expires_at: str
    period_start: str | None = None
    period_end: str | None = None
    actor: str | None = None


class CreditAllowanceBalanceSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    amount_usd: str
    observed_at: str
    source: str
    target: str = "openai_org_credit_balance"
    actor: str | None = None


class CreditAllowancePeriodUsageSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    amount_usd: str
    observed_at: str
    source: str
    epoch_id: str | None = None
    actor: str | None = None


class CreditAllowanceAutoRechargeSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    off: bool
    observed_at: str
    actor: str | None = None


class CreditAllowanceExternalLimitSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    read_only: bool = True
    confirmed: bool = False
    enforce_limit_usd: str | None = None
    month: str | None = None
    month_spend_usd: str | None = None
    observed_at: str | None = None
    source: str | None = None
    actor: str | None = None
    state: str = ""
    recommended_usd: str | None = None
    recommended_exact: bool = False


class CreditAllowanceEpochSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    confirmed_at: str | None = None
    pool_epoch_id: str | None = None
    pool_epoch_started_at: str | None = None
    rotation_ready: bool = False
    rotation_missing: list[str] = Field(default_factory=list)


class CreditAllowanceReservationSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    pool_id: str
    epoch_id: str
    status: str
    kind: str
    provider: str
    organization_id: str = ""
    model: str = ""
    caller: str = ""
    estimate_usd: str
    actual_usd: str | None = None
    created_at: str | None = None
    expires_at: str | None = None
    settled_at: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class CreditAllowanceLedgerSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    settled_usd: str | None = None
    uncertain_usd: str | None = None
    reserved_usd: str | None = None
    since_balance_usd: str | None = None
    since_external_usd: str | None = None
    untracked_usd: str | None = None
    untracked_unknown: bool = False
    active_reservations_count: int = 0
    uncertain_count: int = 0
    uncertain_holds: list[CreditAllowanceReservationSchema] = Field(default_factory=list)


class CreditAllowanceView(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider: str
    funding_class: str
    enabled: bool
    open: bool
    reason: str
    reason_label: str
    safety_offset_usd: str
    effective_cap_usd: str | None = None
    limit_usd: str | None = None
    binding: str
    period_used_usd: str | None = None
    plan: CreditAllowancePlanSchema | None = None
    grant: CreditAllowanceGrantSchema | None = None
    balance: CreditAllowanceBalanceSchema | None = None
    period_usage: CreditAllowancePeriodUsageSchema | None = None
    auto_recharge: CreditAllowanceAutoRechargeSchema | None = None
    external_limit: CreditAllowanceExternalLimitSchema
    epoch: CreditAllowanceEpochSchema | None = None
    terms: dict[str, str | None] = Field(default_factory=dict)
    ledger: CreditAllowanceLedgerSchema | None = None
    eligible_models: list[str] = Field(default_factory=list)
    organization_id: str = ""
    external_reserve_usd: str = "0"
    legacy_history: dict[str, Any] | None = None
    config_version: int = 0
    ledger_available: bool = False


def register_credit_allowance_routes(
    app: Application,
    server: Any,
    *,
    require_auth: Any,
    require_quota_admin: Any,
    observation_actor: Any,
) -> None:
    @app.get("/api/credit-allowance/{provider}", response_model=CreditAllowanceView)
    async def get_credit_allowance(
        provider: str,
        request: Request,
        _: None = Depends(require_auth),
    ) -> dict[str, Any]:
        clean = str(provider or "").strip().lower()
        if clean not in ca.SUPPORTED_PROVIDERS:
            raise HTTPException(status_code=404, detail="provider_unsupported")
        is_admin = True
        if getattr(server, "auth_enabled", True) is not False:
            try:
                is_admin = bool(await server._is_admin_user(request))
            except Exception:
                is_admin = False
        try:
            session = await get_db_session()
            try:
                async with session.begin():
                    view = await ca_service.describe(session, clean, include_actor=is_admin)
                    return view if is_admin else ca_service.summary_view(view)
            finally:
                await session.close()
        except ca_service.CreditAllowanceConfigError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from None
        except Exception:
            fallback = ca.describe_from_config(getattr(server, "config", None), clean, include_actor=is_admin)
            fallback["ledger_available"] = False
            return fallback if is_admin else ca_service.summary_view(fallback)

    @app.put("/api/credit-allowance/{provider}", response_model=CreditAllowanceView)
    async def put_credit_allowance(
        provider: str,
        request: Request,
        _: None = Depends(require_quota_admin),
    ) -> dict[str, Any]:
        clean = str(provider or "").strip().lower()
        if clean not in ca.SUPPORTED_PROVIDERS:
            raise HTTPException(status_code=404, detail="provider_unsupported")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid_json") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="invalid_payload")

        expected_version = body.pop("expected_config_version", None)
        if type(expected_version) is not int or expected_version < 0:
            raise HTTPException(status_code=400, detail="invalid_expected_config_version")

        actor = await observation_actor(request)
        try:
            session = await get_db_session()
            try:
                async with session.begin():
                    saved, described = await ca_service.save_settings(
                        session,
                        provider=clean,
                        payload=body,
                        actor=actor,
                        expected_config_version=expected_version, manual=True,
                    )
            finally:
                await session.close()
        except ca_service.CreditAllowanceConfigError as exc:
            raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)}) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "invalid_allowance_settings", "message": str(exc)}) from None

        cfg = getattr(server, "config", None)
        if cfg is not None and hasattr(cfg, "set"):
            try:
                cfg.set(f"agent_jobs.credit_allowance.{clean}", saved)
            except Exception:
                pass
        return described

    @app.post("/api/credit-allowance/{provider}/reconcile/{reservation_id}", response_model=CreditAllowanceView)
    async def reconcile_credit_allowance_reservation(
        provider: str,
        reservation_id: str,
        request: Request,
        _: None = Depends(require_quota_admin),
    ) -> dict[str, Any]:
        clean = str(provider or "").strip().lower()
        if clean not in ca.SUPPORTED_PROVIDERS:
            raise HTTPException(status_code=404, detail="provider_unsupported")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid_json") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="invalid_payload")

        actual = ca.money(body.get("actual_usd"))
        if actual is None:
            raise HTTPException(status_code=400, detail="invalid_actual_usd")
        source = str(body.get("source") or "provider_dashboard").strip()
        if source != "provider_dashboard":
            raise HTTPException(status_code=400, detail="invalid_source")
        note = str(body.get("note") or "").strip()
        actor = await observation_actor(request)

        try:
            session = await get_db_session()
            try:
                async with session.begin():
                    return await ca_service.reconcile_uncertain(
                        session,
                        provider=clean,
                        reservation_id=reservation_id,
                        actual_usd=actual,
                        actor=actor,
                        source=source,
                        note=note,
                    )
            finally:
                await session.close()
        except ca_service.CreditAllowanceConfigError as exc:
            raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)}) from None
