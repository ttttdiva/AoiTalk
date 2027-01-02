"""Provider usage snapshots, isolated from provider failures and credentials."""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..features import Features
# edition:personal begin free-team
from .free_team_service import get_free_team_state
# edition:personal end free-team

logger = logging.getLogger(__name__)

# A failed fetch is retried after this long instead of being shown for a full TTL,
# backing off exponentially on consecutive failures up to FAILED_RETRY_MAX_SECONDS.
FAILED_RETRY_SECONDS = 30.0
FAILED_RETRY_MAX_SECONDS = 3600.0


class UsageWindow(BaseModel):
    key: str
    label: str
    used_percent: float | None = None
    used: float | None = None
    limit: float | None = None
    remaining: float | None = None
    unit: Literal["tokens", "requests", "usd", "percent"] = "percent"
    resets_at: str | None = None
    window_duration_seconds: int | None = None
    rolls_over: bool = False
    note: str | None = None


class ProviderUsage(BaseModel):
    id: str
    label: str
    status: Literal["ok", "stale", "unavailable", "not_configured", "auth_required", "error"]
    source: str | None = None
    observed_at: str | None = None
    detail_message: str | None = None
    windows: list[UsageWindow] = Field(default_factory=list)


class ProviderUsageLimitsResponse(BaseModel):
    generated_at: str
    providers: list[ProviderUsage]


LABELS = {
    "codex": "Codex",
    "claude_code": "Claude Code",
    "grok_build": "Grok Build",
    # edition:personal begin personal-ai
    "grok_bot": "Grok Bot",
    # edition:personal end personal-ai
    "antigravity": "Antigravity",
    # edition:personal begin personal-ai
    "gemini_web": "Gemini Web",
    "muse": "Muse",
    "gpt_dots": "GPT dots",
    # edition:personal end personal-ai
    # edition:personal begin free-team
    "hiapi": "HiAPI キャンペーン",
    # edition:personal end free-team
    "openai_free": "OpenAI API 無料枠",
    "openrouter_free": "OpenRouter 無料枠",
    # edition:personal begin free-team
    "free_team": "Gemini API 無料枠",
    # edition:personal end free-team
}
# edition:personal begin free-team
FREE_TEAM_POOL_LABELS = {
    "gemini-free-rpd": "Gemini 無料 日次リクエスト",
    "gemini-free-rpm": "Gemini 無料 分間リクエスト",
    "gemini-free-tpm": "Gemini 無料 分間トークン",
    "gemini-promo-monthly-usd": "Gemini プロモ 月次",
}
# edition:personal end free-team
LABELS["gemini_decision"] = "Gemini Decision 2（無料枠）"
# edition:personal begin personal-ai
LABELS["claude_duet"] = "Claude Duet"
# edition:personal end personal-ai
LABELS.update({"mistral_vibe": "Mistral Vibe", "mistral": "Mistral API", "jev": "Jev（月次クレジット）"})
from src.jobs.prepaid_allowance import LIVE_ENDPOINTS
CREDIT_LABELS = {f"{p}_credit": f"{p} 有料残高" for p in sorted({*LIVE_ENDPOINTS, "openai"})}
LABELS.update(CREDIT_LABELS)
ADAPTERS = frozenset({
    "codex",
    "claude_code",
    # edition:personal begin personal-ai
    "claude_duet",
    # edition:personal end personal-ai
    "grok_build",
    # edition:personal begin personal-ai
    "grok_bot",
    # edition:personal end personal-ai
    "antigravity",
    # edition:personal begin personal-ai
    "gemini_web",
    "muse",
    "gpt_dots",
    # edition:personal end personal-ai
    "mistral_vibe",
    "mistral",
})


def _credit_allowance_usage(key: str, provider: str, view: dict[str, Any]) -> "ProviderUsage":
    """配布クレジット共有 USD 台帳の状態を ProviderUsage へ投影する。"""
    name = {"openai": "OpenAI", "anthropic": "Claude", "vercel": "Vercel"}.get(provider, provider)
    eff_cap = _number(float(view["effective_cap_usd"])) if view.get("effective_cap_usd") is not None else None
    used = _number(float(view["period_used_usd"])) if view.get("period_used_usd") is not None else None
    remaining = _number(float(view["limit_usd"])) if view.get("limit_usd") is not None else 0.0
    grant = view.get("grant") if isinstance(view.get("grant"), dict) else None
    plan = view.get("plan") if isinstance(view.get("plan"), dict) else None
    balance = view.get("balance") if isinstance(view.get("balance"), dict) else None
    ext = view.get("external_limit") if isinstance(view.get("external_limit"), dict) else None

    next_renewal = (plan.get("next_renewal_on") or plan.get("next_renewal_date")) if plan else None
    resets_at = None
    if grant and grant.get("expires_at"):
        resets_at = grant["expires_at"]
    elif next_renewal:
        resets_at = f"{next_renewal}T00:00:00+00:00"

    observed_at = None
    for src in (balance, grant):
        if src and src.get("observed_at"):
            observed_at = src["observed_at"]
            break

    notes: list[str] = []
    if not view.get("open"):
        notes.append(str(view.get("reason_label") or view.get("reason") or "停止中"))
    notes.append(f"安全補正: {view.get('safety_offset_usd', '-1.2')} USD")
    if ext and ext.get("enforce_limit_usd") is not None:
        notes.append(f"外部 Enforce Limit（読取表示のみ）: {ext['enforce_limit_usd']} USD")
    if next_renewal:
        notes.append(f"次回更新予定: {next_renewal}")

    return ProviderUsage(
        id=key,
        label=f"{name} 月次配布クレジット",
        status="ok" if view.get("open") else "stale",
        source="配布クレジット共有台帳",
        observed_at=observed_at,
        windows=[
            UsageWindow(
                key="monthly_credit",
                label="月次配布クレジット（実効上限）",
                unit="usd",
                limit=eff_cap,
                used=used,
                used_percent=_percent(used, eff_cap),
                remaining=remaining,
                resets_at=resets_at,
                note=" / ".join(notes),
            )
        ],
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _percent(used: Any, limit: Any) -> float | None:
    used, limit = _number(used), _number(limit)
    if used is None or limit is None or limit <= 0:
        return None
    return max(0, min(100, 100 * used / limit))


def _utc_timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.isoformat()
    except ValueError:
        return None


def normalize_openai(state: dict[str, Any]) -> ProviderUsage:
    groups = state.get("openai_usage_actual", {}).get("groups", {})
    pools = {p.get("id"): p for p in state.get("quota_pools", [])}
    windows = []
    observed = []
    for key, label in (("sol", "1m系 日次"), ("luna", "10m系 日次")):
        group = groups.get(key) or {}
        used, limit = _number(group.get("actual_usage")), _number(group.get("limit"))
        if group.get("last_synced_at"):
            observed.append(str(group["last_synced_at"]))
        windows.append(UsageWindow(key=key, label=label, used_percent=_percent(used, limit), used=used, limit=limit, remaining=max(0, limit-used) if used is not None and limit is not None else None, unit="tokens", resets_at=_utc_timestamp(pools.get(f"openai-{key}-daily", {}).get("window_end")), window_duration_seconds=86400, note=f"実効上限: {_number(group.get('effective_cap')):,.0f} トークン" if _number(group.get("effective_cap")) is not None else None))
    states = {str((groups.get(key) or {}).get("actual_usage_state") or "") for key in ("sol", "luna")}
    has_usage = any(w.used_percent is not None for w in windows)
    if any(s.startswith("error:") for s in states):
        status = "stale" if has_usage else "auth_required" if "error:unauthorized" in states else "error"
    elif "stale" in states or ("not_configured" in states and has_usage):
        status = "stale"
    else:
        status = "ok" if has_usage else "not_configured" if states == {"not_configured"} else "unavailable"
    return ProviderUsage(id="openai_free", label=LABELS["openai_free"], status=status, source="Free Team OpenAI usage observation", observed_at=max(observed) if observed else None, windows=windows)


# edition:personal begin free-team
def normalize_free_team(state: dict[str, Any]) -> ProviderUsage:
    windows = []
    for pool in state.get("quota_pools", []):
        key = str(pool.get("id") or "")
        if key.startswith(("openai-", "openrouter-", "mistral-")) or pool.get("metric_type") == "concurrency":
            continue
        unit = {"usd": "usd", "tokens": "tokens", "total_tokens": "tokens", "tpm": "tokens", "requests": "requests"}.get(pool.get("metric_type"), "requests")
        limit, used = _number(pool.get("limit")), _number(pool.get("consumed"))
        managed = pool.get("availability_state") == "provider_managed" or not limit or pool.get("stop_reason") == "gemini_promo_ledger_unverified"
        credit_balance = (pool.get("reset_policy") or {}).get("promo_mode") == "credit_balance"
        notes = [f"予約: {pool.get('reserved')}" if pool.get("reserved") else "", f"状態: {pool.get('status')}" if pool.get("status") else "", str(pool.get("stop_reason") or "")]
        if credit_balance:
            windows.append(UsageWindow(key=key, label="Gemini プロモーション残額", unit=unit,
                                       remaining=None if managed else _number(pool.get("available")),
                                       note=" / ".join(filter(None, notes)) or None))
            continue
        windows.append(UsageWindow(key=key, label=FREE_TEAM_POOL_LABELS.get(key, key), used_percent=None if managed else _percent(used, limit), used=None if managed else used, limit=None if managed else limit, remaining=None if managed else _number(pool.get("available")), unit=unit, resets_at=None if pool.get("availability_state") == "provider_managed" else _utc_timestamp(pool.get("window_end")), note=" / ".join(filter(None, notes)) or ("プロバイダ管理枠" if managed else None)))
    return ProviderUsage(id="free_team", label=LABELS["free_team"], status="ok" if any(w.used_percent is not None or w.remaining is not None for w in windows) else "unavailable", source="Free Team quota ledger", observed_at=_now(), windows=windows)
# edition:personal end free-team


def normalize_openrouter(view: Any) -> ProviderUsage:
    data = view.model_dump() if hasattr(view, "model_dump") else view
    observation = (data or {}).get("provider_observed") or {}
    status = {"observed": "ok", "stale": "stale", "unverified": "unavailable", "failed": "error"}.get(observation.get("status"), "unavailable")
    if observation.get("failure") == "missing_key":
        status = "not_configured"
    if observation.get("failure") in {"http_401", "http_403"}:
        status = "auth_required"
    used, limit, remaining = (observation.get(k) for k in ("used", "limit", "remaining"))
    reset = None
    try:
        stamp = datetime.fromisoformat(str(observation.get("observed_at")).replace("Z", "+00:00"))
        reset = (stamp.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat()
    except (TypeError, ValueError, OverflowError):
        pass
    windows = [UsageWindow(key="daily_requests", label="無料モデル 日次リクエスト", used_percent=_percent(used, limit), used=used, limit=limit, remaining=remaining, unit="requests", resets_at=reset, window_duration_seconds=86400)]
    used, limit, remaining = (observation.get(k) for k in ("credit_usage", "credit_limit", "credit_remaining"))
    windows.append(UsageWindow(key="credits", label="クレジット", used_percent=_percent(used, limit), used=used, limit=limit, remaining=remaining, unit="usd", note="キーの支出上限。上限未設定の場合は割合を取得できません。"))
    return ProviderUsage(id="openrouter_free", label=LABELS["openrouter_free"], status=status, source="OpenRouter /api/v1/key", observed_at=observation.get("observed_at"), detail_message=observation.get("failure") or None, windows=windows)


def _openrouter_observed_at(view: Any) -> Any:
    data = view.model_dump() if hasattr(view, "model_dump") else view
    return ((data or {}).get("provider_observed") or {}).get("observed_at")


def _gemini_decision_usage(config: Any) -> ProviderUsage:
    from .decision_quota import AUTH_WARNING, DecisionQuotaLedger

    key = "gemini_decision"
    api_key = os.environ.get("GEMINI_DECISION_API_KEY", "").strip()
    if not api_key:
        return ProviderUsage(id=key, label=LABELS[key], status="not_configured")
    ledger = DecisionQuotaLedger()
    view = ledger.snapshot(api_key)
    daily, rpm, tpm = view["counts"]
    details = []
    holds = view["holds"]
    if "auth" in holds:
        details.append(AUTH_WARNING)
    for scopes, label in (({"auth", "all"}, "全体"), (holds.keys() - {"auth", "all"}, "一部の質問")):
        end = max((holds[k] for k in scopes if k in holds), default=0)
        if end:
            until = datetime.fromtimestamp(end).astimezone()
            details.append(f"{label}を冷却中（{until:%m/%d %H:%M %Z}まで）")
    for reason, count, last in view["refusals"]:
        details.append(f"{reason} 本日{count}回（最終 {datetime.fromtimestamp(last):%H:%M}）")
    return ProviderUsage(
        id=key, label=LABELS[key], status="auth_required" if "auth" in holds else "ok",
        observed_at=_now(), source="AoiTalk ローカル計数", detail_message=" / ".join(details),
        windows=[
            UsageWindow(key=name, label=label, used=used, limit=limit, unit=unit,
                        used_percent=_percent(used, limit), remaining=max(0, limit-used),
                        resets_at=datetime.fromtimestamp(view["reset"], timezone.utc).isoformat()
                        if name == "rpd" else None,
                        window_duration_seconds=None if name == "rpd" else 60)
            for name, label, used, limit, unit in (
                ("rpd", "本日（太平洋時間）", daily, ledger.rpd, "requests"),
                ("rpm", "直近60秒", rpm, ledger.rpm, "requests"),
                ("tpm", "直近60秒の入力", tpm, ledger.tpm, "tokens"),
            )
        ],
    )


class ProviderUsageService:
    def __init__(self, server: Any, *, ttl: float = 300) -> None:
        self.server = server
        self.ttl = ttl
        self._values: dict[str, ProviderUsage] = {}
        self._updated: dict[str, float] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._failures: dict[str, int] = {}
        self._retry_after: dict[str, float] = {}

    def ids(self) -> list[str]:
        if Features.is_enterprise():
            return []
        # edition:personal begin free-team
        from src.jobs.prepaid_allowance import balance_key
        from src.services import credit_allowance as ca

        cfg = getattr(self.server, "config", None)
        return [
            key
            for key in LABELS
            if key not in CREDIT_LABELS
            or balance_key(cfg, key.removesuffix("_credit"))
            or ca.stored_record(cfg, key.removesuffix("_credit")) is not None
        ]
        # edition:personal end free-team
        return []

    async def _fetch(self, key: str, force: bool) -> ProviderUsage:
        if key == "gemini_decision":
            return await asyncio.to_thread(_gemini_decision_usage, getattr(self.server, "config", None))
        if key == "jev":
            return await self._jev_credit()
        # edition:personal begin free-team
        if key in CREDIT_LABELS:
            from src.jobs.prepaid_allowance import balance_key, live_balance
            from src.services import credit_allowance as ca
            from src.services import credit_allowance_service as ca_service
            provider = key.removesuffix("_credit")
            if provider == "openai" or ca.stored_record(self.server.config, provider) is not None:
                try:
                    from src.memory.database import get_db_session
                    session = await get_db_session()
                    try:
                        async with session.begin():
                            view = await ca_service.describe(session, provider, include_actor=False)
                    finally:
                        await session.close()
                except Exception:
                    view = ca.describe_from_config(self.server.config, provider, include_actor=False)
                return _credit_allowance_usage(key, provider, view)
            if not balance_key(self.server.config, provider):
                return ProviderUsage(id=key, label=LABELS[key], status="not_configured")
            remaining = await live_balance(self.server.config, provider)
            if remaining is None:
                return ProviderUsage(id=key, label=LABELS[key], status="unavailable", source="プロバイダー残高API")
            return ProviderUsage(id=key, label=LABELS[key], status="ok", source="プロバイダー残高API", observed_at=_now(),
                windows=[UsageWindow(key="balance", label="残高", unit="usd", remaining=float(remaining))])
        # edition:personal end free-team
        if key in ADAPTERS:
            from .provider_usage_adapters import fetch_provider
            return ProviderUsage.model_validate(await fetch_provider(key, config=self.server.config))
        # edition:personal begin free-team
        if key == "hiapi":
            from .hiapi_quota import fetch_hiapi_quota
            return ProviderUsage.model_validate(await fetch_hiapi_quota(self.server.config))
        if key in {
            "openai_free",
            "free_team",
        }:
            state = await get_free_team_state(include_reservations=False, config=self.server.config)
            return normalize_openai(state) if key == "openai_free" else normalize_free_team(state)
        if force:
            await self.server._free_team_openrouter_task_refresh(force=True)
        view = await self.server._free_team_openrouter_quota_view()
        if not force and (not _openrouter_observed_at(view) or normalize_openrouter(view).status == "stale"):
            # The observation is held in process memory. After a restart it is
            # empty until the provider is asked once, even while the stored
            # quota still counts as current.
            await self.server._free_team_openrouter_task_refresh(force=True)
            view = await self.server._free_team_openrouter_quota_view()
        return normalize_openrouter(view)
        # edition:personal end free-team
        return ProviderUsage(id=key, label=LABELS.get(key, key), status="unavailable")

    async def _jev_credit(self) -> ProviderUsage:
        from .jev_usage import MONTHLY_CREDIT_USD, local_usage

        session_factory = getattr(getattr(self.server, "_db_manager", None), "get_session", None)
        local = await local_usage(session_factory)
        parts = []
        if local is not None:
            tokens = local["input_tokens"] + local["output_tokens"]
            spend = local["spend_usd"]
            parts.append(f"AoiTalk記録: {local['requests']:,}回 / {tokens:,}トークン / "
                         + (f"利用額 ${spend:.6f}" if spend is not None else "利用額不明"))
        parts.append(f"月次クレジット ${MONTHLY_CREDIT_USD:.2f}（毎月付与・利用者確認）を無料枠として利用中。公式残高は未確認。")
        return ProviderUsage(id="jev", label=LABELS["jev"], status="unavailable", detail_message=" / ".join(parts))

    async def _update(self, key: str, force: bool) -> None:
        failed = False
        try:
            # Duet verifies the account after a page reload. Let the Edge
            # bridge finish its 35-second request before cancelling the fetch.
            # Gemini Web's page is opened in a browser that may be busy with work or still starting.
            timeout = 15
            # edition:personal begin personal-ai
            timeout = 40 if key in ("claude_duet", "gemini_web") else 15
            # edition:personal end personal-ai
            value = await asyncio.wait_for(self._fetch(key, force), timeout=timeout)
            old = self._values.get(key)
            if value.status == "error":
                failed = True
                if old and old.windows and old.status in {"ok", "stale"}:
                    value = old.model_copy(update={"status": "stale", "detail_message": "再取得できませんでした"})
        except Exception as error:
            failed = True
            # Only the exception type: messages may carry provider responses.
            logger.warning("Provider usage fetch failed: provider=%s error=%s", key, type(error).__name__)
            old = self._values.get(key)
            value = old.model_copy(update={"status": "stale", "detail_message": "再取得できませんでした"}) if old and old.windows else ProviderUsage(id=key, label=LABELS[key], status="error", detail_message="利用枠を取得できませんでした")
        self._values[key] = value
        from src.jobs import quota_status
        quota_status.usage_completed(self, value)
        now = time.monotonic()
        self._updated[key] = now
        if failed:
            failures = self._failures.get(key, 0) + 1
            self._failures[key] = failures
            delay = min(FAILED_RETRY_MAX_SECONDS, FAILED_RETRY_SECONDS * (2 ** (failures - 1)))
            self._retry_after[key] = now + delay
        else:
            self._failures.pop(key, None)
            self._retry_after.pop(key, None)

    def _start(self, key: str, force: bool) -> asyncio.Task:
        task = self._tasks.get(key)
        if task is None or task.done():
            task = asyncio.create_task(self._update(key, force))
            self._tasks[key] = task
        return task

    def _ttl_for(self, key: str) -> float:
        # A manually reset Codex subscription must be noticed even when
        # there are no new inference requests or settings-page visits.
        # edition:personal begin personal-ai
        if key == "claude_duet":
            # Show new preflight observations promptly. Authorized Edge
            # refreshes have their own five-minute freshness check.
            return min(self.ttl, 30.0)
        # edition:personal end personal-ai
        return min(self.ttl, 120.0) if key == "codex" else self.ttl

    def _due(self, key: str) -> bool:
        retry_after = self._retry_after.get(key)
        if retry_after is not None:
            return time.monotonic() >= retry_after
        if time.monotonic() - self._updated.get(key, float("-inf")) >= self._ttl_for(key):
            return True
        value = self._values.get(key)
        if value is None or value.status != "ok" or not value.observed_at:
            return False
        try:
            observed = datetime.fromisoformat(value.observed_at.replace("Z", "+00:00"))
        except ValueError:
            return False
        now = datetime.now(timezone.utc)
        for window in value.windows:
            reset = _utc_timestamp(window.resets_at)
            if reset and observed.tzinfo and observed < datetime.fromisoformat(reset) <= now:
                return True
        return False

    def cached_observations_for(self, providers: list[str]) -> list[ProviderUsage]:
        """Schedule optional measurements without delaying Job dispatch."""
        keys = [key for key in self.ids() if key in providers]
        for key in keys:
            if self._due(key):
                self._start(key, False)
        return [self._values[key] for key in keys if key in self._values]

    async def observations_for(self, providers: list[str]) -> list[ProviderUsage]:
        """Refresh only the requested, expired observations, sharing any in-flight fetch."""
        keys = [key for key in self.ids() if key in providers]
        pending = [self._start(key, False) for key in keys
                   if self._due(key)]
        if pending:
            await asyncio.gather(*(asyncio.shield(task) for task in pending))
        return [self._values[key] for key in keys if key in self._values]

    async def check_allowance(self, key: str) -> ProviderUsage | None:
        """Force a single read-only meter measurement without scheduling other providers."""
        if key not in self.ids():
            return None
        await asyncio.shield(self._start(key, True))
        return self._values.get(key)

    def snapshot(self) -> ProviderUsageLimitsResponse:
        ids = self.ids()
        for key in ids:
            if self._due(key):
                self._start(key, False)
        return ProviderUsageLimitsResponse(generated_at=_now(), providers=[self._values.get(key) or ProviderUsage(id=key, label=LABELS[key], status="unavailable", detail_message="取得中") for key in ids])

    async def refresh(self, provider: str | None = None) -> ProviderUsageLimitsResponse:
        ids = self.ids()
        if provider is not None and provider not in ids:
            raise ValueError("unknown provider")
        keys = [provider] if provider else ids
        # A GET may already be populating the cache without forcing a provider
        # observation. Finish it first, then honor the explicit refresh.
        pending = [self._tasks[key] for key in keys if key in self._tasks and not self._tasks[key].done()]
        if pending:
            await asyncio.gather(*(asyncio.shield(task) for task in pending))
        await asyncio.gather(*(asyncio.shield(self._start(key, True)) for key in keys))
        return self.snapshot()
