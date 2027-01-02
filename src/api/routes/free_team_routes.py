"""Free Teamの設定・状態・同期API。秘密情報は返さない。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from contextlib import suppress
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ...features import Features
from ...memory.database import get_db_session
from ...utils.logging_config import FILE_ONLY_LOG_EXTRA
from ...memory.models.free_team import (
    FreeTeamCandidateModel,
    FreeTeamCredentialProfile,
    FreeTeamQuotaPool,
    OPENAI_DAILY_QUOTA_GROUPS,
    OPENAI_SAFETY_MARGIN_RATIO,
    OPENAI_REDUCED_MARGIN_KEY,
    OPENAI_REDUCED_SAFETY_MARGIN_RATIOS,
)
from ...services.free_team_service import (
    FREE_TEAM_PROFILE_ID,
    GEMINI_EVIDENCE_PROFILES,
    GEMINI_PROMO_MONTHLY_QUOTA_ID,
    HIAPI_LEDGER_ID,
    HIAPI_LEDGER_PROVIDER,
    get_free_team_state,
    gemini_browser_sync_scope,
    gemini_observation_state,
    record_gemini_observation,
    refresh_openai_usage_actual_if_due,
    recover_credential_after_auth_update,
    FreeTeamReservationReconciliationError,
    reconcile_uncertain_openai_reservation,
    release_expired_reservations,
    seed_free_team_defaults,
    complimentary_model_group,
    _credential_api_key as credential_api_key,
    _openrouter_quota_observation_is_current,
    sync_provider_observation,
    openrouter_free_catalog_evidence,
    FreeTeamUnavailableError,
)
from ...services.runtime_policy_utils import config_get
from ...services.free_team_defaults import (
    free_team_profile,
    OPENROUTER_SAFETY_MARGIN_REQUESTS,
)
from ...services.openai_provider_circuit import (
    clear_openai_provider_circuit,
    provider_circuit_status,
)
from ...services import free_team_provider_observer as provider_observer
from ...services import local_browser
from ...services.gemini_credit_evidence import GOOGLE_ACCOUNT_EMAIL_PATTERN, google_account_fingerprint
from ...services.gemini_credit_image_reconciliation import (
    GeminiImageReconciliationError,
    reconcile_legacy_gemini_image_usage,
)
from ...services.local_browser.notify import configured_owner_user_id
from ...services.llm_model_catalog import default_fetch_json
from ...llm.deployment_resolver import is_retired_model
from ...llm.gemini_model_contract import GEMINI_NEON_CANDIDATE_ID, GEMINI_NEON_HIGH_EFFORT, GEMINI_NEON_MODEL
from ..router_helpers import cookie_auth_dependency

if TYPE_CHECKING:
    from ..server import WebChatServer


logger = logging.getLogger(__name__)


class OpenRouterLocalQuota(BaseModel):
    configured_limit: float
    safety_margin: float
    effective_cap: float
    used: float
    reserved: float


class OpenRouterProviderObservation(BaseModel):
    source: str
    status: Literal["unverified", "observed", "stale", "failed"]
    used: int | None
    limit: int | None
    remaining: int | None
    credit_limit: float | None = None
    credit_remaining: float | None = None
    credit_usage: float | None = None
    observed_at: str | None
    failure: str


class OpenRouterQuotaResponse(BaseModel):
    local: OpenRouterLocalQuota | None
    provider_observed: OpenRouterProviderObservation


class FreeTeamUsageResponse(BaseModel):
    quota_pools: list[dict[str, Any]]
    verification: dict[str, Any]
    provider_blocked: bool
    provider_block_reason_code: str | None
    provider_blocked_until: str | None
    provider_half_open: bool
    provider_block_persistence: str | None
    next_probe_at: str | None = None
    probe_interval_minutes: int = 15
    openai_usage_actual: dict[str, Any] = Field(default_factory=dict)


class OpenAIProviderCircuitStatus(BaseModel):
    provider_blocked: bool
    provider_block_reason_code: str | None
    provider_blocked_until: str | None
    provider_half_open: bool
    provider_block_persistence: str | None
    next_probe_at: str | None = None
    probe_interval_minutes: int = 15


class GeminiProjectObservationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verified: StrictBool
    complete: StrictBool
    project_id: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    observed_at: AwareDatetime


class GeminiFreeObservationInput(GeminiProjectObservationInput):
    free_tier_confirmed: StrictBool
    billing_disabled: StrictBool


class GeminiCreditGrantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grant_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,30}$")
    amount: Decimal = Field(ge=0, max_digits=16, decimal_places=6)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    starts_at: AwareDatetime | None = None
    expires_at: AwareDatetime
    gemini_api_eligible: StrictBool
    usd_per_unit_lower_bound: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=10)
    fx_observed_at: AwareDatetime | None = None
    fx_source: Literal["cloud_billing_export", "bank_quote"] | None = None


class GeminiCreditObservationInput(GeminiProjectObservationInput):
    account_project_key_verified: StrictBool
    billing_account_id: str = Field(pattern=r"^[A-Fa-f0-9]{6}(?:-[A-Fa-f0-9]{6}){2}$")
    google_account_email: str | None = Field(default=None, max_length=254, pattern=GOOGLE_ACCOUNT_EMAIL_PATTERN)
    external_reserve_usd: Decimal = Field(gt=0, max_digits=14, decimal_places=6)
    buckets: list[GeminiCreditGrantInput] = Field(max_length=250)


class GeminiCreditGrantObservation(GeminiCreditGrantInput):
    model_config = ConfigDict(extra="ignore")


class GeminiObservationDetails(BaseModel):
    id: str
    observed_at: AwareDatetime
    recorded_at: AwareDatetime
    project_id: str
    verified: bool
    complete: bool
    source: str | None = None
    billing_account_id: str | None = None
    external_reserve_usd: Decimal | None = None
    account_project_key_verified: bool | None = None
    free_tier_confirmed: bool | None = None
    billing_disabled: bool | None = None
    buckets: list[GeminiCreditGrantObservation] | None = None
    automatic_refresh_policy: str | None = None


class GeminiObservationResponse(BaseModel):
    profile_id: str
    status: Literal["observed", "blocked"]
    reason: str
    sync_status: Literal["manual_required", "browser_available", "not_required"]
    observation: GeminiObservationDetails | None
    available_usd: float | None = None
    local_used_usd: float | None = None
    local_reserved_usd: float | None = None
    local_cross_route_usd: float | None = None
    promo_mode: Literal["monthly_cap", "credit_balance"] | None = None


class GeminiBrowserLoginResponse(BaseModel):
    opened: Literal[True]


class GeminiLegacyImageReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_start: AwareDatetime
    period_end: AwareDatetime
    billing_report_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    finalized: StrictBool
    upper_bound_usd: Decimal = Field(gt=0, max_digits=14, decimal_places=6)


class GeminiLegacyImageReconciliationResponse(BaseModel):
    usage_id: UUID
    model: str
    pricing_status: Literal["estimated"]
    budget_charge_usd: Decimal
    idempotent_replay: bool


_UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


class FreeTeamActualUsageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_tokens: StrictInt = Field(ge=0)
    input_tokens: StrictInt | None = Field(default=None, ge=0)
    output_tokens: StrictInt | None = Field(default=None, ge=0)
    reasoning_tokens: StrictInt | None = Field(default=None, ge=0)


class FreeTeamReservationReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reservation_id: str = Field(pattern=_UUID_PATTERN)
    actual_usage: FreeTeamActualUsageInput
    evidence_ref: str = Field(pattern=_UUID_PATTERN)


class FreeTeamReconciliationUsageResult(BaseModel):
    input_tokens: StrictInt
    output_tokens: StrictInt
    reasoning_tokens: StrictInt
    total_tokens: StrictInt


class FreeTeamReconciliationQuotaBalance(BaseModel):
    consumed_before: str
    reserved_before: str
    hold_released: str
    actual_consumed: str
    consumed_after: str
    reserved_after: str


class FreeTeamReservationReconciliationResponse(BaseModel):
    reservation_id: str
    status: Literal["committed"]
    evidence_ref: str
    idempotency_key: str
    actual_usage: FreeTeamReconciliationUsageResult
    quota_pools: dict[str, FreeTeamReconciliationQuotaBalance]
    idempotent_replay: bool


def _non_negative(value: Any, field: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"{field} は数値で指定してください") from exc
    if not parsed.is_finite() or parsed < 0:
        raise HTTPException(status_code=422, detail=f"{field} は0以上で指定してください")
    return parsed


def _free_openrouter_model(item: dict[str, Any]) -> bool:
    return openrouter_free_catalog_evidence(item) is not None


def _dynamic_candidate_id(model_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", model_id.lower()).strip("-")[:90]
    digest = hashlib.sha256(model_id.encode("utf-8")).hexdigest()[:12]
    return f"openrouter-dynamic-{slug}-{digest}"[:140]


_PROVIDER_OPTION_KEYS = {
    "allow_fallbacks",
    "capabilities",
    "concurrency_limit",
    "enable_tools",
    "free_catalog_evidence",
    "input_price_per_million",
    "input_usd_per_million",
    "max_price",
    "max_requests_per_turn",
    "max_reasoning_tokens",
    "output_price_per_million",
    "output_usd_per_million",
    "paid_fallback_disabled",
    "require_free",
}
_TOOL_POLICY_KEYS = {
    "allowed",
    "complimentary_tool_calls_allowed",
}


def _secret_like_key(key: Any) -> bool:
    normalized = str(key).lower().replace("-", "_")
    return normalized in {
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
    } or normalized.endswith(
        ("_api_key", "_password", "_secret", "_token")
    )


def _contains_secret_key(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if _secret_like_key(key):
                return True
            if _contains_secret_key(item):
                return True
    elif isinstance(value, list):
        return any(_contains_secret_key(item) for item in value)
    return False


def _safe_config_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _safe_config_value(item)
            for key, item in value.items()
            if not _secret_like_key(key)
        }
    if isinstance(value, list):
        return [_safe_config_value(item) for item in value]
    return value


def _public_free_team_profile() -> dict[str, Any]:
    """Hide the legacy OpenAI key-profile reference from the settings API."""

    profile = free_team_profile()
    credential_profiles = dict(profile.get("credential_profiles") or {})
    credential_profiles.pop("openai-complimentary", None)
    profile["credential_profiles"] = credential_profiles
    for collection_name in ("candidates", "quota_pools"):
        collection = profile.get(collection_name)
        if not isinstance(collection, dict):
            continue
        for item in collection.values():
            if (
                isinstance(item, dict)
                and item.get("credential_profile_id") == "openai-complimentary"
            ):
                item["credential_profile_id"] = "openai_api_key"
    return _safe_config_value(profile)


def _validate_option_mapping(
    value: Any, *, allowed: set[str], field: str
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail=f"{field} はobjectです")
    if _contains_secret_key(value):
        raise HTTPException(
            status_code=422, detail=f"{field} に秘密情報を含めることはできません"
        )
    unsupported = set(value) - allowed
    if unsupported:
        raise HTTPException(
            status_code=422,
            detail=f"{field} に未対応の項目があります: {sorted(unsupported)[0]}",
        )
    return dict(value)


def _validate_base_url(value: Any) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        return ""
    parsed = urlsplit(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=422, detail="base_url が不正です")
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(
            status_code=422,
            detail="base_url に認証情報を含めることはできません",
        )
    return normalized


async def _invalidate_openrouter_quota_observation(
    observation_store: provider_observer.ObservationStore,
    expected_binding: str | None,
    *,
    config: Any,
    force: bool = False,
) -> None:
    """Make DB evidence stale without releasing conservative usage holds."""

    session = await get_db_session()
    try:
        async with session.begin():
            await seed_free_team_defaults(session)
            profile = (
                await session.execute(
                    select(FreeTeamCredentialProfile)
                    .where(FreeTeamCredentialProfile.id == "openrouter-free")
                    .with_for_update()
                )
            ).scalar_one_or_none()
            api_key = credential_api_key(profile, config) if profile else ""
            enabled = bool(profile and profile.enabled)
            base_url = profile.base_url if profile else ""
            revision = str(getattr(profile, "updated_at", None) or "") if profile else ""
            current_binding = observation_store.binding(
                "openrouter-free", enabled, api_key, base_url, revision
            )
            if not force and current_binding != expected_binding:
                return
            quota = (
                await session.execute(
                    select(FreeTeamQuotaPool)
                    .where(FreeTeamQuotaPool.id == "openrouter-free-rpd")
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if quota is None:
                return
            # Reject the snapshot for routing while retaining conservative
            # provider and in-flight holds until a verified refresh or reset.
            quota.last_provider_sync_at = None
            quota.provider_sync_version = int(quota.provider_sync_version or 0) + 1
    finally:
        await session.close()


async def _sync_openrouter_quota_observation(
    observation_store: provider_observer.ObservationStore,
    expected_binding: str | None,
    *,
    config: Any,
) -> bool:
    """Apply only the latest fresh observation for the locked key revision."""

    if expected_binding is None:
        await _invalidate_openrouter_quota_observation(
            observation_store, expected_binding, config=config
        )
        return False
    session = await get_db_session()
    try:
        async with session.begin():
            await seed_free_team_defaults(session)
            profile = (
                await session.execute(
                    select(FreeTeamCredentialProfile)
                    .where(FreeTeamCredentialProfile.id == "openrouter-free")
                    .with_for_update()
                )
            ).scalar_one_or_none()
            api_key = credential_api_key(profile, config) if profile else ""
            enabled = bool(profile and profile.enabled)
            base_url = profile.base_url if profile else ""
            revision = str(getattr(profile, "updated_at", None) or "") if profile else ""
            current_binding = observation_store.binding(
                "openrouter-free", enabled, api_key, base_url, revision
            )
            if current_binding != expected_binding or profile is None:
                return False
            observation = observation_store.status(current_binding)
            if observation.get("status") != "observed":
                quota = (
                    await session.execute(
                        select(FreeTeamQuotaPool)
                        .where(FreeTeamQuotaPool.id == "openrouter-free-rpd")
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if quota is not None:
                    quota.last_provider_sync_at = None
                    quota.provider_sync_version = int(quota.provider_sync_version or 0) + 1
                return False
            quota = (
                await session.execute(
                    select(FreeTeamQuotaPool)
                    .where(FreeTeamQuotaPool.id == "openrouter-free-rpd")
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if quota is None:
                return False
            fingerprint = provider_observer.quota_binding_fingerprint(
                "openrouter-free",
                enabled,
                api_key,
                base_url,
                revision,
            )
            await sync_provider_observation(
                session,
                quota,
                {
                    "source": "openrouter_key_api",
                    "usage": observation.get("used"),
                    "limit": observation.get("limit"),
                    "credential_binding": fingerprint,
                },
                config=config,
                now=datetime.now(timezone.utc),
            )
            return True
    except FreeTeamUnavailableError:
        await _invalidate_openrouter_quota_observation(
            observation_store, expected_binding, config=config
        )
        return False
    except Exception:
        # Do not leave a previous DB snapshot usable if applying the latest
        # provider observation failed at its persistence boundary.
        await _invalidate_openrouter_quota_observation(
            observation_store, expected_binding, config=config
        )
        return False
    finally:
        await session.close()


def register_free_team_routes(app: Application, server: "WebChatServer") -> None:
    from .openai_confirmation_routes import register_openai_confirmation_routes
    register_openai_confirmation_routes(app, server)
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def require_quota_admin(request: Request, _: None = Depends(require_auth)) -> None:
        if getattr(server, "auth_enabled", True) is False:
            return
        admin_check = getattr(server, "_is_admin_user", None)
        if not callable(admin_check) or not await admin_check(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")

    async def observation_actor(request: Request) -> str:
        user = await server._get_user_info_from_request(request)
        if isinstance(user, dict) and user.get("id"):
            return str(user["id"])
        if getattr(server, "auth_enabled", True) is False:
            return "default_user"
        raise HTTPException(status_code=401, detail="Unauthorized")

    async def require_browser_owner(
        request: Request, _: None = Depends(require_quota_admin),
    ) -> str:
        actor = await observation_actor(request)
        owner = configured_owner_user_id()
        if not owner or owner.casefold() != actor.casefold():
            raise HTTPException(status_code=403, detail="browser_owner_mismatch")
        if not local_browser.is_enabled():
            raise HTTPException(status_code=409, detail="browser_unavailable")
        return actor

    @app.get("/api/free-team/gemini/evidence/{profile_id}", response_model=GeminiObservationResponse)
    async def get_gemini_observation(profile_id: str, _: None = Depends(require_quota_admin)):
        if profile_id not in GEMINI_EVIDENCE_PROFILES:
            raise HTTPException(status_code=404, detail="gemini_profile_unknown")
        async with await get_db_session() as session:
            async with session.begin():
                await seed_free_team_defaults(session)
                return await gemini_observation_state(session, profile_id, config=server.config)

    @app.post("/api/free-team/gemini/evidence/{profile_id}", response_model=GeminiObservationResponse)
    async def post_gemini_observation(
        profile_id: str, request: Request, body: dict[str, Any],
        _: None = Depends(require_quota_admin),
    ):
        if profile_id not in GEMINI_EVIDENCE_PROFILES:
            raise HTTPException(status_code=404, detail="gemini_profile_unknown")
        schema = GeminiFreeObservationInput if profile_id == "gemini-free" else GeminiCreditObservationInput
        try:
            payload = schema.model_validate(body).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:
            # Never include user-entered billing fields or pasted credentials in errors.
            raise HTTPException(status_code=422, detail="invalid_evidence") from exc
        if profile_id == "gemini-promo":
            payload["billing_account_id"] = payload["billing_account_id"].upper()
            email = payload.pop("google_account_email", None)
            if email:
                payload["google_account_fingerprint"] = google_account_fingerprint(email)
        payload["source"] = "google_console_manual"
        actor = await observation_actor(request)
        async with await get_db_session() as session:
            try:
                async with session.begin():
                    await seed_free_team_defaults(session)
                    await record_gemini_observation(session, profile_id, payload, actor, config=server.config)
                    await session.flush()
                    return await gemini_observation_state(session, profile_id, config=server.config)
            except FreeTeamUnavailableError as exc:
                detail = str(exc)
                status = 409 if detail in {"gemini_observation_out_of_order", "gemini_observation_scope_mismatch"} else 422
                raise HTTPException(status_code=status, detail=detail) from exc

    @app.post("/api/free-team/gemini/browser/sync", response_model=GeminiObservationResponse)
    async def sync_gemini_browser_observation(actor: str = Depends(require_browser_owner),
            refresh_policy: Literal["mufg_jpy_tts"] | None = None):
        from ...services.gemini_credit_browser import GeminiCreditBrowserError, observe_gemini_credits

        try:
            if refresh_policy is not None:
                from ...services.gemini_credit_refresh import sync_owner_credit
                return await sync_owner_credit(get_db_session, server.config, actor)
            async with await get_db_session() as session, session.begin():
                evidence_id, billing_account_id, project_id, account_fingerprint = await gemini_browser_sync_scope(
                    session, config=server.config,
                )
            observed = await asyncio.to_thread(
                observe_gemini_credits, billing_account_id=billing_account_id, project_id=project_id,
                google_account_fingerprint=account_fingerprint,
            )
            async with await get_db_session() as session, session.begin():
                await record_gemini_observation(
                    session, "gemini-promo", {}, actor, config=server.config,
                    browser_observation=observed, expected_evidence_id=evidence_id,
                )
                await session.flush()
                return await gemini_observation_state(session, "gemini-promo", config=server.config)
        except (FreeTeamUnavailableError, GeminiCreditBrowserError) as exc:
            detail = exc.code if isinstance(exc, GeminiCreditBrowserError) else str(exc)
            raise HTTPException(status_code=409, detail=detail) from None
        except TimeoutError:
            raise HTTPException(status_code=503, detail="credit_sync_temporarily_unavailable") from None
        except SQLAlchemyError:
            raise HTTPException(status_code=503, detail="credit_sync_storage_unavailable") from None

    @app.post("/api/provider-usage/{provider}/browser/login", response_model=GeminiBrowserLoginResponse)
    async def open_provider_quota_browser(provider: str, _: str = Depends(require_browser_owner)):
        from ...services.provider_quota_browser import open_quota_login

        if Features.is_enterprise() or provider not in {"grok_bot", "grok_bot_legacy"}:
            raise HTTPException(status_code=404, detail="Unknown provider")
        try:
            await asyncio.to_thread(open_quota_login, provider)
        except local_browser.BrowserSearchInProgress:
            raise HTTPException(status_code=409, detail="browser_busy") from None
        except Exception:
            raise HTTPException(status_code=503, detail="login_browser_open_failed") from None
        return {"opened": True}

    @app.post("/api/free-team/gemini/browser/login", response_model=GeminiBrowserLoginResponse)
    async def open_gemini_login_browser(_: str = Depends(require_browser_owner)):
        from ...services.gemini_credit_browser import AI_STUDIO_BILLING_URL

        try:
            await asyncio.to_thread(local_browser.LocalBrowserLogin().open_login_browser, AI_STUDIO_BILLING_URL)
        except local_browser.BrowserSearchInProgress:
            raise HTTPException(status_code=409, detail="browser_busy") from None
        except Exception:
            raise HTTPException(status_code=503, detail="login_browser_open_failed") from None
        return {"opened": True}

    @app.post(
        "/api/free-team/gemini/legacy-image-usage/{usage_id}/reconcile",
        response_model=GeminiLegacyImageReconciliationResponse,
    )
    async def reconcile_gemini_legacy_image_usage(
        usage_id: UUID, body: GeminiLegacyImageReconciliationRequest, request: Request,
        _: None = Depends(require_quota_admin),
    ):
        """Retain an upper bound for one unpriced image call from a finalized Billing report."""
        if getattr(server, "auth_enabled", True) is False:
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        if not body.finalized:
            raise HTTPException(status_code=422, detail="finalized_billing_report_required")
        actor = await observation_actor(request)
        try:
            async with await get_db_session() as session, session.begin():
                return await reconcile_legacy_gemini_image_usage(
                    session, usage_id, period_start=body.period_start, period_end=body.period_end,
                    billing_report_ref=body.billing_report_ref, upper_bound_usd=body.upper_bound_usd, actor=actor,
                )
        except GeminiImageReconciliationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        except SQLAlchemyError:
            raise HTTPException(status_code=503, detail="gemini_image_reconciliation_storage_unavailable") from None

    @app.post(
        "/api/free-team/reservations/reconcile",
        response_model=FreeTeamReservationReconciliationResponse,
    )
    async def reconcile_reservation(
        body: FreeTeamReservationReconciliationRequest,
        request: Request,
        _: None = Depends(require_quota_admin),
    ):
        """Settle one uncertain OpenAI reservation from its linked TokenUsage row."""
        user_info = await server._get_user_info_from_request(request)
        if not user_info and getattr(server, "auth_enabled", True) is False:
            actor_user_id = "default_user"
        elif not isinstance(user_info, dict) or not user_info.get("id"):
            raise HTTPException(status_code=401, detail="Unauthorized")
        else:
            actor_user_id = str(user_info["id"])
        try:
            return await reconcile_uncertain_openai_reservation(
                body.reservation_id,
                actual_usage=body.actual_usage.model_dump(exclude_none=True),
                evidence_ref=body.evidence_ref,
                actor_user_id=actor_user_id,
            )
        except FreeTeamReservationReconciliationError as exc:
            raise HTTPException(status_code=exc.http_status, detail=exc.code) from exc

    async def free_team_reaper_loop() -> None:
        while True:
            try:
                processed = await release_expired_reservations(config=server.config)
                usage_refresh = await refresh_openai_usage_actual_if_due(
                    config=server.config,
                    trigger="periodic",
                )
                if usage_refresh.get("status") == "failed":
                    logger.debug(
                        "OpenAI usage observation unavailable: code=%s",
                        usage_refresh.get("failure") or "unknown",
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
                logger.debug(
                    "Free Team reservation reaper pass completed "
                    "(expired_reserved_rows_processed=%s)",
                    processed,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
            except Exception as exc:
                # DB一時障害でも次回周期で回復させる。
                logger.warning(
                    "Free Team reservation reaper pass failed (error_class=%s)",
                    type(exc).__name__,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
            try:
                from ...llm.vercel_budget import refresh_credit_balance
                await refresh_credit_balance(server.config)
            except Exception as exc:
                logger.debug("Vercel credit refresh unavailable (%s)", type(exc).__name__, extra=FILE_ONLY_LOG_EXTRA)
            await asyncio.sleep(60)

    async def start_free_team_reaper() -> None:
        try:
            processed = await release_expired_reservations(config=server.config)
            usage_refresh = await refresh_openai_usage_actual_if_due(
                config=server.config,
                trigger="periodic",
            )
            if usage_refresh.get("status") == "failed":
                logger.debug(
                    "OpenAI startup usage observation unavailable: code=%s",
                    usage_refresh.get("failure") or "unknown",
                    extra=FILE_ONLY_LOG_EXTRA,
                )
            logger.debug(
                "Free Team startup reservation recovery completed "
                "(expired_reserved_rows_processed=%s)",
                processed,
                extra=FILE_ONLY_LOG_EXTRA,
            )
        except Exception as exc:
            logger.warning(
                "Free Team startup reservation recovery failed "
                "(error_class=%s)",
                type(exc).__name__,
                extra=FILE_ONLY_LOG_EXTRA,
            )
        task = getattr(server, "_free_team_reaper_task", None)
        if task is None or task.done():
            server._free_team_reaper_task = asyncio.create_task(
                free_team_reaper_loop()
            )

    async def stop_free_team_reaper() -> None:
        task = getattr(server, "_free_team_reaper_task", None)
        if task is None:
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        server._free_team_reaper_task = None

    startup_hooks = getattr(server, "_startup_background_tasks", None)
    shutdown_hooks = getattr(server, "_shutdown_background_tasks", None)
    if isinstance(startup_hooks, list):
        startup_hooks.append(start_free_team_reaper)
    if isinstance(shutdown_hooks, list):
        shutdown_hooks.append(stop_free_team_reaper)

    @app.get("/api/free-team/settings")
    async def get_settings(_: None = Depends(require_auth)):
        state = await get_free_team_state(
            include_quotas=False, include_reservations=False, config=server.config
        )
        return {
            "routing_profile_id": FREE_TEAM_PROFILE_ID,
            "profile": _public_free_team_profile(),
            **state,
        }

    @app.get("/api/free-team/usage", response_model=FreeTeamUsageResponse)
    async def get_usage(_: None = Depends(require_auth)):
        state = await get_free_team_state(include_reservations=False, config=server.config)
        return {
            "quota_pools": state["quota_pools"],
            "verification": state["verification"],
            "provider_blocked": state["provider_blocked"],
            "provider_block_reason_code": state["provider_block_reason_code"],
            "provider_blocked_until": state["provider_blocked_until"],
            "provider_half_open": state["provider_half_open"],
            "provider_block_persistence": state["provider_block_persistence"],
            "next_probe_at": state["next_probe_at"],
            "probe_interval_minutes": state["probe_interval_minutes"],
            "openai_usage_actual": state.get("openai_usage_actual", {}),
        }

    @app.post(
        "/api/free-team/openai-provider-circuit/reset",
        response_model=OpenAIProviderCircuitStatus,
    )
    async def reset_openai_provider_circuit_route(
        request: Request,
        _: None = Depends(require_quota_admin),
    ):
        if not clear_openai_provider_circuit(server.config):
            raise HTTPException(
                status_code=503,
                detail="openai_provider_circuit_reset_unavailable",
            )
        user_info = await server._get_user_info_from_request(request)
        actor = str(user_info.get("id") or "admin") if isinstance(user_info, dict) else "admin"
        logger.info("OpenAI provider circuit cleared by admin (actor_id=%s)", actor)
        return provider_circuit_status(server.config)

    @app.put("/api/free-team/credentials/{profile_id}")
    async def update_credential(
        profile_id: str, request: Request, _: None = Depends(require_auth)
    ):
        if profile_id == "openai-complimentary":
            raise HTTPException(
                status_code=410,
                detail="OpenAIは共有clientの通常キーを使用します",
            )
        body = await request.json()
        allowed = {
            "display_name",
            "api_key",
            "clear_api_key",
            "cli_auth_reference",
            "base_url",
            "enabled",
            "privacy_class",
            "allow_paid_overage",
        }
        if not isinstance(body, dict) or any(key not in allowed for key in body):
            raise HTTPException(status_code=422, detail="認証設定に未対応の項目があります")
        session = await get_db_session()
        openrouter_binding_changed = False
        try:
            async with session.begin():
                await seed_free_team_defaults(session)
                result = await session.execute(
                    select(FreeTeamCredentialProfile)
                    .where(
                        FreeTeamCredentialProfile.id == profile_id,
                        FreeTeamCredentialProfile.id != HIAPI_LEDGER_ID,
                        FreeTeamCredentialProfile.provider != HIAPI_LEDGER_PROVIDER,
                    )
                    .with_for_update()
                )
                profile = result.scalar_one_or_none()
                if profile is None:
                    raise HTTPException(status_code=404, detail="認証プロファイルがありません")
                was_enabled = bool(profile.enabled)
                before_openrouter_identity = (
                    profile.api_key,
                    profile.base_url,
                    was_enabled,
                )
                previous_free_key = credential_api_key(profile) if profile.id == "gemini-free" else None
                for field in (
                    "display_name",
                    "cli_auth_reference",
                    "enabled",
                    "privacy_class",
                ):
                    if field in body:
                        setattr(profile, field, body[field])
                if "base_url" in body:
                    profile.base_url = _validate_base_url(body["base_url"])
                if body.get("clear_api_key") is True:
                    profile.api_key = None
                elif isinstance(body.get("api_key"), str) and body["api_key"].strip():
                    profile.api_key = body["api_key"].strip()
                auth_material_updated = (
                    isinstance(body.get("api_key"), str)
                    and bool(body["api_key"].strip())
                ) or (
                    "cli_auth_reference" in body
                    and bool(str(body.get("cli_auth_reference") or "").strip())
                )
                explicitly_reenabled = body.get("enabled") is True
                google_key_rotated = False
                if previous_free_key is not None:
                    # Settings also submits enabled=true on an unchanged save.
                    explicitly_reenabled = explicitly_reenabled and not was_enabled
                    new_free_key = credential_api_key(profile)
                    google_key_rotated = auth_material_updated and bool(new_free_key) and new_free_key != previous_free_key
                    auth_material_updated = google_key_rotated
                if auth_material_updated or explicitly_reenabled:
                    await recover_credential_after_auth_update(session, profile)
                # 有料超過は明示入力でもFree Teamの自動選択対象外になる。
                if "allow_paid_overage" in body:
                    profile.allow_paid_overage = bool(body["allow_paid_overage"])
                safe = profile.to_safe_dict()
                openrouter_binding_changed = bool(
                    profile.id == "openrouter-free"
                    and before_openrouter_identity
                    != (profile.api_key, profile.base_url, bool(profile.enabled))
                )
            if google_key_rotated or (previous_free_key is not None and explicitly_reenabled):
                from ...jobs.quota_status import clear_gemini_free_denial
                clear_gemini_free_denial()
            if openrouter_binding_changed:
                observation_store.invalidate()
                await _invalidate_openrouter_quota_observation(
                    observation_store,
                    None,
                    config=server.config,
                    force=True,
                )
            return {"success": True, "credential": safe}
        finally:
            await session.close()

    @app.patch("/api/free-team/candidates/{candidate_id}")
    async def update_candidate(
        candidate_id: str, request: Request, _: None = Depends(require_auth)
    ):
        body = await request.json()
        allowed = {
            "enabled",
            "model",
            "priority",
            "weight",
            "effort",
            "max_input_tokens",
            "max_output_tokens",
            "timeout",
            "capabilities",
            "tool_call_policy",
            "provider_options",
        }
        if not isinstance(body, dict) or any(key not in allowed for key in body):
            raise HTTPException(status_code=422, detail="候補設定に未対応の項目があります")
        if candidate_id == GEMINI_NEON_CANDIDATE_ID and (
            body.get("model", GEMINI_NEON_MODEL) != GEMINI_NEON_MODEL
            or body.get("effort", GEMINI_NEON_HIGH_EFFORT) != GEMINI_NEON_HIGH_EFFORT
        ):
            raise HTTPException(status_code=422, detail="gemini_neon_high_model_and_effort_fixed")
        session = await get_db_session()
        try:
            async with session.begin():
                await seed_free_team_defaults(session)
                result = await session.execute(
                    select(FreeTeamCandidateModel)
                    .where(
                        FreeTeamCandidateModel.id == candidate_id,
                        FreeTeamCandidateModel.id != HIAPI_LEDGER_ID,
                        FreeTeamCandidateModel.credential_profile_id != HIAPI_LEDGER_ID,
                        FreeTeamCandidateModel.provider != HIAPI_LEDGER_PROVIDER,
                    )
                    .with_for_update()
                )
                candidate = result.scalar_one_or_none()
                if candidate is None:
                    raise HTTPException(status_code=404, detail="候補モデルがありません")
                if "model" in body:
                    model = body["model"]
                    if not isinstance(model, str) or not model.strip() or len(model) > 240 or is_retired_model(model):
                        raise HTTPException(status_code=422, detail="model が不正です")
                    model = model.strip()
                    if candidate.provider == "openai":
                        group = complimentary_model_group(model)
                        if group is None or not candidate.quota_pool_ids or any(
                            OPENAI_DAILY_QUOTA_GROUPS.get(pool) != group for pool in candidate.quota_pool_ids
                        ):
                            raise HTTPException(status_code=422, detail="model は既存共有quotaの対象model groupに限定されます")
                    candidate.model = model
                if "enabled" in body:
                    candidate.enabled = bool(body["enabled"])
                    if candidate.enabled and candidate.status in {
                        "needs_attention",
                        "unavailable",
                    }:
                        candidate.status = "ready"
                        candidate.cooldown_until = None
                        candidate.consecutive_failures = 0
                if "priority" in body:
                    candidate.priority = max(0, int(body["priority"]))
                if "weight" in body:
                    candidate.weight = max(1, int(body["weight"]))
                if "effort" in body:
                    candidate.effort = str(body["effort"] or "") or None
                for field in ("max_input_tokens", "max_output_tokens"):
                    if field in body:
                        setattr(candidate, field, max(1, int(body[field])))
                if "timeout" in body:
                    candidate.timeout_seconds = max(1, int(body["timeout"]))
                if "capabilities" in body:
                    if not isinstance(body["capabilities"], list) or not all(
                        isinstance(value, str) for value in body["capabilities"]
                    ):
                        raise HTTPException(
                            status_code=422, detail="capabilities は文字列配列です"
                        )
                    candidate.capabilities = body["capabilities"]
                if "tool_call_policy" in body:
                    candidate.tool_call_policy = _validate_option_mapping(
                        body["tool_call_policy"],
                        allowed=_TOOL_POLICY_KEYS,
                        field="tool_call_policy",
                    )
                if "provider_options" in body:
                    provider_options = _validate_option_mapping(
                        body["provider_options"],
                        allowed=_PROVIDER_OPTION_KEYS,
                        field="provider_options",
                    )
                    # Catalog proof is written only by the official Models
                    # refresh. An admin patch may preserve existing evidence,
                    # but cannot create or replace it by editing JSON.
                    persisted_proof = dict(candidate.provider_options or {}).get(
                        "free_catalog_evidence"
                    )
                    provider_options.pop("free_catalog_evidence", None)
                    if isinstance(persisted_proof, dict):
                        provider_options["free_catalog_evidence"] = persisted_proof
                    candidate.provider_options = provider_options
                safe = candidate.to_dict()
            return {"success": True, "candidate": safe}
        finally:
            await session.close()

    @app.patch("/api/free-team/quota-pools/{quota_id}")
    async def update_quota(
        quota_id: str, request: Request, _: None = Depends(require_quota_admin)
    ):
        body = await request.json()
        allowed = {
            "limit",
            "daily_cap",
            "safety_margin_ratio",
            "safety_margin_units",
            "reset_policy",
            "status",
        }
        if not isinstance(body, dict) or any(key not in allowed for key in body):
            raise HTTPException(status_code=422, detail="クォータ設定に未対応の項目があります")
        session = await get_db_session()
        try:
            async with session.begin():
                await seed_free_team_defaults(session)
                result = await session.execute(
                    select(FreeTeamQuotaPool)
                    .where(FreeTeamQuotaPool.id == quota_id)
                    .with_for_update()
                )
                quota = result.scalar_one_or_none()
                if quota is None:
                    raise HTTPException(status_code=404, detail="クォータプールがありません")
                if "limit" in body:
                    quota.limit_value = _non_negative(body["limit"], "limit")
                    quota.reset_policy = {k: v for k, v in (quota.reset_policy or {}).items() if k != "local_cap_mode"}
                if "safety_margin_ratio" in body:
                    ratio = _non_negative(
                        body["safety_margin_ratio"], "safety_margin_ratio"
                    )
                    if ratio > 1:
                        raise HTTPException(status_code=422, detail="安全マージン率は1以下です")
                    quota.safety_margin_ratio = ratio
                if "safety_margin_units" in body:
                    quota.safety_margin_units = _non_negative(
                        body["safety_margin_units"], "safety_margin_units"
                    )
                if "daily_cap" in body:
                    cap = _non_negative(body["daily_cap"], "daily_cap")
                    from ...services.pricing.free_tier import free_tier_limit_for_group
                    usage_tier = config_get(server.config, "openai.usage_tier", None)
                    effective_limit = min(
                        Decimal(quota.limit_value),
                        Decimal(
                            free_tier_limit_for_group(
                                OPENAI_DAILY_QUOTA_GROUPS[quota.id], usage_tier
                            )
                        ),
                    ) if quota.id in OPENAI_DAILY_QUOTA_GROUPS else Decimal(quota.limit_value)
                    minimum_safety_margin = (
                        Decimal(OPENROUTER_SAFETY_MARGIN_REQUESTS)
                        if quota.id == "openrouter-free-rpd"
                        else effective_limit * OPENAI_REDUCED_SAFETY_MARGIN_RATIOS.get(
                            quota.id, OPENAI_SAFETY_MARGIN_RATIO
                        )
                    )
                    if cap > effective_limit - minimum_safety_margin:
                        detail = (
                            "OpenRouterの日次capはローカル上限から安全余白2件を引いた値以下です"
                            if quota.id == "openrouter-free-rpd"
                            else "daily_cap は有効なtier上限から安全余裕を引いた値以下です"
                        )
                        raise HTTPException(status_code=422, detail=detail)
                    quota.safety_margin_ratio = Decimal("0")
                    quota.safety_margin_units = effective_limit - cap
                    if quota.id in OPENAI_DAILY_QUOTA_GROUPS:
                        policy = dict(quota.reset_policy or {})
                        if cap > effective_limit * (1 - OPENAI_SAFETY_MARGIN_RATIO):
                            policy[OPENAI_REDUCED_MARGIN_KEY] = True
                        else:
                            policy.pop(OPENAI_REDUCED_MARGIN_KEY, None)
                        quota.reset_policy = policy
                if "reset_policy" in body:
                    if not isinstance(body["reset_policy"], dict):
                        raise HTTPException(status_code=422, detail="reset_policy はobjectです")
                    policy = body["reset_policy"]
                    if _contains_secret_key(policy):
                        raise HTTPException(
                            status_code=422,
                            detail="reset_policy に秘密情報を含めることはできません",
                        )
                    allowed_policy_keys = {"kind", "timezone", "hour", "day"}
                    if quota.id == GEMINI_PROMO_MONTHLY_QUOTA_ID:
                        allowed_policy_keys.update({"billing_scope_id", "promo_mode"})
                        if (
                            policy.get("kind") != "monthly"
                            or policy.get("day", 1) != 1
                            or policy.get("hour", 0) != 0
                            or policy.get("promo_mode", "monthly_cap") not in {"monthly_cap", "credit_balance"}
                        ):
                            raise HTTPException(status_code=422, detail="gemini_promo_quota_invalid")
                    from ...llm.gemini_free_models import QUOTA_IDS, LEGACY_QUOTA_IDS
                    if quota.id in (QUOTA_IDS | LEGACY_QUOTA_IDS) and quota.credential_profile_id == "gemini-free":
                        allowed_policy_keys.add("local_cap_mode")
                    if "local_cap_mode" in policy and (policy["local_cap_mode"] != "provider"):
                        raise HTTPException(status_code=422, detail="local_cap_mode が不正です")
                    unsupported = set(policy) - allowed_policy_keys
                    if unsupported:
                        raise HTTPException(
                            status_code=422,
                            detail=f"reset_policy に未対応の項目があります: {sorted(unsupported)[0]}",
                        )
                    if (str(policy.get("timezone") or "UTC").upper() != "UTC"
                            and not (quota.id in QUOTA_IDS and quota.credential_profile_id == "gemini-free"
                                     and quota.metric_type == "rpd" and policy.get("kind") == "daily"
                                     and policy.get("timezone") == "America/Los_Angeles" and policy.get("hour", 0) == 0)):
                        raise HTTPException(
                            status_code=422,
                            detail="reset_policy.timezone は現在UTCのみ対応です",
                        )
                    new_scope: str | None = None
                    if "billing_scope_id" in policy:
                        raw_scope = policy["billing_scope_id"]
                        if not isinstance(raw_scope, str):
                            raise HTTPException(
                                status_code=422,
                                detail="reset_policy.billing_scope_id は文字列で指定してください",
                            )
                        new_scope = raw_scope.strip()
                        if not 1 <= len(new_scope) <= 100 or new_scope.lower() in {
                            "default", "unknown", "none",
                        }:
                            raise HTTPException(
                                status_code=422,
                                detail="reset_policy.billing_scope_id が不正です",
                            )
                    existing_raw = (quota.reset_policy or {}).get("billing_scope_id")
                    existing_scope = existing_raw.strip() if isinstance(existing_raw, str) else ""
                    existing_is_valid = (
                        1 <= len(existing_scope) <= 100
                        and existing_scope.lower() not in {"default", "unknown", "none"}
                    )
                    if new_scope is not None and existing_is_valid and new_scope != existing_scope:
                        raise HTTPException(
                            status_code=409,
                            detail="reset_policy.billing_scope_id は登録済みの値から変更できません",
                        )
                    merged_policy = {**policy}
                    if quota.id == GEMINI_PROMO_MONTHLY_QUOTA_ID and "promo_mode" not in merged_policy:
                        merged_policy["promo_mode"] = (quota.reset_policy or {}).get("promo_mode", "monthly_cap")
                    if "limit" in body:
                        merged_policy.pop("local_cap_mode", None)
                    if "local_cap_mode" not in policy and "limit" not in body and (quota.reset_policy or {}).get("local_cap_mode") == "provider":
                        merged_policy["local_cap_mode"] = "provider"
                    if new_scope is not None:
                        merged_policy["billing_scope_id"] = new_scope
                    elif "billing_scope_id" in (quota.reset_policy or {}):
                        merged_policy["billing_scope_id"] = existing_raw
                    if quota.id in OPENAI_DAILY_QUOTA_GROUPS and (quota.reset_policy or {}).get(OPENAI_REDUCED_MARGIN_KEY) is True:
                        merged_policy[OPENAI_REDUCED_MARGIN_KEY] = True
                    quota.reset_policy = merged_policy
                if "status" in body:
                    quota.status = str(body["status"] or "active")
                if quota.id in OPENAI_DAILY_QUOTA_GROUPS:
                    from ...services.pricing.free_tier import free_tier_limit_for_group
                    usage_tier = config_get(server.config, "openai.usage_tier", None)
                    official_limit = Decimal(
                        free_tier_limit_for_group(
                            OPENAI_DAILY_QUOTA_GROUPS[quota.id], usage_tier
                        )
                    )
                    if (
                        ("limit" in body and quota.limit_value > official_limit)
                    ):
                        raise HTTPException(status_code=422, detail="OpenAI共有quotaは公式上限以下です")
                    policy = quota.reset_policy or {}
                    if policy.get("kind") != "daily" or str(policy.get("timezone", "UTC")).upper() != "UTC" or policy.get("hour", 0) != 0:
                        raise HTTPException(status_code=422, detail="OpenAI共有quotaは00:00 UTC日次reset固定です")
                    if quota.status not in {"active", "exhausted", "disabled"}:
                        raise HTTPException(status_code=422, detail="quota status が不正です")
                safe = quota.to_dict(
                    openai_usage_tier=config_get(
                        server.config, "openai.usage_tier", None
                    )
                )
            return {"success": True, "quota_pool": safe}
        finally:
            await session.close()

    @app.post("/api/free-team/openrouter/refresh")
    async def refresh_openrouter(_: None = Depends(require_auth)):
        try:
            payload = default_fetch_json(
                "https://openrouter.ai/api/v1/models", timeout=10.0
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"OpenRouter Models API失敗: {exc}")
        items = [
            item
            for item in payload.get("data", [])
            if isinstance(item, dict) and _free_openrouter_model(item)
        ]
        session = await get_db_session()
        try:
            async with session.begin():
                await seed_free_team_defaults(session)
                existing_result = await session.execute(
                    select(FreeTeamCandidateModel).where(
                        FreeTeamCandidateModel.id.like("openrouter-dynamic-%")
                    )
                )
                existing = {item.id: item for item in existing_result.scalars().all()}
                active_ids: set[str] = set()
                for item in items:
                    model_id = str(item["id"])
                    if is_retired_model(model_id):
                        continue
                    proof = openrouter_free_catalog_evidence(item)
                    if proof is None:
                        continue
                    proof["catalogued_at"] = datetime.now(timezone.utc).isoformat()
                    candidate_id = _dynamic_candidate_id(model_id)
                    active_ids.add(candidate_id)
                    candidate = existing.get(candidate_id)
                    if candidate is None:
                        candidate = FreeTeamCandidateModel(
                            id=candidate_id,
                            credential_profile_id="openrouter-free",
                            provider="openrouter",
                            model=model_id,
                            priority=31,
                            enabled=True,
                            quota_pool_ids=["openrouter-free-rpm", "openrouter-free-rpd"],
                            capabilities=["text", "tools", "coding"],
                            quality_class="standard",
                            max_input_tokens=max(1, int(item.get("context_length") or 32000)),
                            max_output_tokens=2048,
                            provider_options={
                                "max_price": 0,
                                "allow_fallbacks": False,
                                "require_free": True,
                                "free_catalog_evidence": proof,
                            },
                            status="ready",
                        )
                        session.add(candidate)
                    else:
                        candidate.model = model_id
                        candidate.enabled = True
                        candidate.status = "ready"
                        candidate.max_input_tokens = max(
                            1, int(item.get("context_length") or 32000)
                        )
                        candidate.provider_options = {
                            **dict(candidate.provider_options or {}),
                            "max_price": 0,
                            "allow_fallbacks": False,
                            "require_free": True,
                            "free_catalog_evidence": proof,
                        }
                for candidate_id, candidate in existing.items():
                    if candidate_id not in active_ids:
                        candidate.enabled = False
                        candidate.status = "unavailable"
            return {"success": True, "count": len(items)}
        finally:
            await session.close()

    observation_store = provider_observer.ObservationStore()

    async def _openrouter_credential() -> tuple[str | None, str, str]:
        """(現在のbinding, キー, 送信不可理由)。キーは明示refreshの送信にだけ使い、応答へ出さない。"""

        session = await get_db_session()
        try:
            profile = await session.get(FreeTeamCredentialProfile, "openrouter-free")
            api_key = credential_api_key(profile, server.config) if profile else ""
            enabled = bool(profile and profile.enabled)
            base_url = profile.base_url if profile else ""
            revision = str(getattr(profile, "updated_at", None) or "") if profile else ""
        finally:
            await session.close()
        reason = observation_store.unusable_reason(enabled, api_key, base_url)
        binding = observation_store.binding(
            "openrouter-free", enabled, api_key, base_url, revision
        )
        return binding, api_key, reason

    async def _openrouter_local_quota() -> dict[str, Any] | None:
        state = await get_free_team_state(include_reservations=False, config=server.config)
        pool = next(
            (item for item in state["quota_pools"] if item["id"] == "openrouter-free-rpd"), None
        )
        if not pool:
            return None
        limit = pool["limit"]
        margin = max(pool["safety_margin_units"], limit * pool["safety_margin_ratio"])
        return {
            "configured_limit": limit,
            "safety_margin": margin,
            "effective_cap": pool.get("daily_cap", max(0, limit - margin)),
            "used": pool["consumed"],
            "reserved": pool["reserved"],
        }

    async def _openrouter_quota_view(
        refused_unusable: bool = False,
    ) -> OpenRouterQuotaResponse:
        """応答直前（最後のawaitの後）に現在のcredential bindingで観測を確定する。

        refresh中にcredential・有効状態・endpointが変わっていた場合、古い取得結果は
        破棄して現在bindingの状態（通常はunverified）を返す。Providerは再呼び出ししない。
        """

        local = await _openrouter_local_quota()
        current, _key, reason = await _openrouter_credential()
        # 以降にawaitを置かない。観測は常に現在bindingのstoreから同期的に選ぶ
        # （同bindingでも、取得中に確定した新しいrefreshを古い結果で上書きしない）。
        observation = observation_store.status(current)
        if refused_unusable and current is None and reason:
            # 送信不可のcredentialへ明示refreshした場合のみ。キャッシュはなく、理由だけ固定コードで返す。
            observation = {**observation, "status": "failed", "failure": reason}
        return OpenRouterQuotaResponse(local=local, provider_observed=observation)

    async def _openrouter_db_observation_current() -> bool:
        session = await get_db_session()
        try:
            profile = await session.get(FreeTeamCredentialProfile, "openrouter-free")
            if profile is None:
                return False
            quotas = {
                item.id: item
                for item in (
                    await session.execute(
                        select(FreeTeamQuotaPool).where(
                            FreeTeamQuotaPool.id.in_(
                                ["openrouter-free-rpm", "openrouter-free-rpd"]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            }
            return _openrouter_quota_observation_is_current(
                profile,
                quotas,
                datetime.now(timezone.utc),
                server.config,
            )
        finally:
            await session.close()

    async def _refresh_openrouter_task_quota(
        *, force: bool = False
    ) -> dict[str, Any]:
        if not force and await _openrouter_db_observation_current():
            return {"status": "observed", "failure": ""}
        binding, api_key, reason = await _openrouter_credential()
        observation = await asyncio.to_thread(
            lambda: observation_store.refresh(binding, api_key, reason=reason)
        )
        if observation.get("status") == "observed":
            if await _sync_openrouter_quota_observation(
                observation_store, binding, config=server.config
            ):
                return {"status": "observed", "failure": ""}
            return {"status": "failed", "failure": "sync_failed"}
        await _invalidate_openrouter_quota_observation(
            observation_store, binding, config=server.config
        )
        return {
            "status": str(observation.get("status") or "failed"),
            "failure": str(observation.get("failure") or "refresh_failed"),
        }

    server._free_team_openrouter_task_refresh = _refresh_openrouter_task_quota
    server._free_team_openrouter_quota_view = _openrouter_quota_view

    @app.get("/api/free-team/openrouter/quota", response_model=OpenRouterQuotaResponse)
    async def get_openrouter_quota(_: None = Depends(require_auth)):
        return await _openrouter_quota_view()

    @app.post("/api/free-team/openrouter/quota/refresh", response_model=OpenRouterQuotaResponse)
    async def refresh_openrouter_quota(_: None = Depends(require_auth)):
        result = await _refresh_openrouter_task_quota(force=True)
        return await _openrouter_quota_view(
            refused_unusable=result.get("failure")
            in {"missing_key", "unsupported_endpoint"}
        )

    @app.post("/api/free-team/usage/sync")
    async def sync_usage(request: Request, _: None = Depends(require_auth)):
        body = await request.json()
        observed = body.get("provider_observed_usage") if isinstance(body, dict) else None
        if not isinstance(observed, dict):
            raise HTTPException(
                status_code=422,
                detail="provider_observed_usage をobjectで指定してください",
            )
        session = await get_db_session()
        updated: list[str] = []
        try:
            async with session.begin():
                await seed_free_team_defaults(session)
                result = await session.execute(
                    select(FreeTeamQuotaPool)
                    .where(FreeTeamQuotaPool.id.in_(list(observed)))
                    .order_by(FreeTeamQuotaPool.id)
                    .with_for_update()
                )
                quotas = {item.id: item for item in result.scalars().all()}
                for quota_id, value in observed.items():
                    quota = quotas.get(quota_id)
                    if quota is None:
                        continue
                    try:
                        await sync_provider_observation(session, quota, value, config=server.config)
                    except FreeTeamUnavailableError as exc:
                        raise HTTPException(status_code=409 if str(exc) == "provider_observation_conflict" else 422, detail=str(exc)) from exc
                    updated.append(quota_id)
            return {"success": True, "updated": updated}
        finally:
            await session.close()

    @app.get("/api/free-team/ledger")
    async def get_ledger(_: None = Depends(require_auth)):
        state = await get_free_team_state()
        from ...services.credit_allowance_service import public_summary

        allowances = {}
        for provider in ("openai", "anthropic"):
            try:
                async with await get_db_session() as session:
                    allowances[provider] = await public_summary(session, provider)
            except Exception:
                # A missing allowance ledger must never hide independent daily quotas.
                allowances[provider] = {"open": False, "reason": "ledger_unavailable"}
        return {"reservations": state["reservations"], "quota_pools": state["quota_pools"],
                "credit_allowances": allowances}

    from .credit_allowance_routes import register_credit_allowance_routes
    register_credit_allowance_routes(
        app, server, require_auth=require_auth, require_quota_admin=require_quota_admin,
        observation_actor=observation_actor,
    )
