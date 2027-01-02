"""Background allowance observations used by Job routing."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .prepaid_allowance import LIVE_ENDPOINTS, effective_billing
from .team_composition import route_id, setting

UTC = timezone.utc
_PROVIDER_IDS = {"grok": "grok_build"}
# Providers expose these window families alongside any shared account windows.
_WINDOW_FAMILIES = {
    "claude_code": {"seven_day_opus": "opus", "seven_day_sonnet": "sonnet"},
    "antigravity": {"gemini-5h": "gemini", "gemini-weekly": "gemini", "3p-5h": "3p", "3p-weekly": "3p"},
}
_OBSERVATION_MAX_AGE = timedelta(minutes=15)
#: A newer meter with less than this share left does not prove that a provider's own
#: refusal has ended: a spent window is often reported fractionally below 100%.
_RECOVERY_MIN_REMAINING = 0.03
_IDS = (
    "grok",
    "codex",
    "antigravity",
    # edition:personal begin personal-ai
    "gemini_web",
    # edition:personal end personal-ai
    "claude_code",
    # edition:personal begin personal-ai
    "claude_duet",
    "grok_bot",
    "muse",
    "gpt_dots",
    # edition:personal end personal-ai
    "mistral_vibe",
    "mistral",
    "opencode-go",
    "opencode_free",
    # edition:personal begin personal-ai
    "sakana_web",
    # edition:personal end personal-ai
    "cue",
    "pickle",
)
MODEL_COST_WEIGHTS = {"grok-4.7-build-fast": 2.0}
_FREE_OBSERVATIONS = ("openai_free", "openrouter_free")
_PAID_API_IDS = (
    "gemini",
    # edition:personal begin free-team
    "hiapi",
    # edition:personal end free-team
    "deepseek",
    "deepinfra",
    "kimi",
    "anthropic",
)
_TTL = 120
_cache: dict[str, "QuotaStatus"] = {}
_refreshed = 0.0
_refresh_lock = asyncio.Lock()
IDLE_REFRESH_SECONDS = 60
_usage_service = None
_log = logging.getLogger(__name__)
_refresh_tasks: set[asyncio.Task] = set()
# The last completed snapshot supports immediate probe updates between refreshes.
_last_inputs: tuple[Any, Any, list, dict] | None = None
_invalidating = False
# Observed explicit reset timestamps from recent CLI quota failures: ident -> (observed_at, exhausted_until).
_observed_exhausted_until: dict[str, tuple[datetime, datetime]] = {}


_RESETS_IN_RE = re.compile(
    r"resets?\s+in\s+((?:\d+(?:\.\d+)?\s*(?:d(?:ays?)?|h(?:ours?|rs?)?|m(?:in(?:ute)?s?)?|s(?:ec(?:ond)?s?)?)\s*)+)",
    re.IGNORECASE,
)
_DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(d(?:ays?)?|h(?:ours?|rs?)?|m(?:in(?:ute)?s?)?|s(?:ec(?:ond)?s?)?)",
    re.IGNORECASE,
)
_TZ_ALIASES = {
    "pacific time": "America/Los_Angeles", "pacific": "America/Los_Angeles",
    "eastern time": "America/New_York", "eastern": "America/New_York",
    "central time": "America/Chicago",
    "mountain time": "America/Denver",
    "japan time": "Asia/Tokyo", "tokyo": "Asia/Tokyo",
    "utc": "UTC", "gmt": "UTC",
}
# Abbreviations such as PST/PDT denote a *fixed* UTC offset, not a DST-aware
# IANA zone: "9 AM (PST)" in July is still UTC-8.  Mapping them to an IANA zone
# shifted the parsed reset by an hour whenever the season disagreed.
_FIXED_OFFSET_TZ = {
    "pst": -8, "pdt": -7, "est": -5, "edt": -4, "cst": -6, "cdt": -5,
    "mst": -7, "mdt": -6, "jst": 9, "utc": 0, "gmt": 0,
}
_WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "wednesday": 2, "wed": 2,
             "thursday": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_RESETS_WEEKDAY_RE = re.compile(
    r"resets?\s+(?:on\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)"
    r"(?:\s+at)?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*\(([^)]+)\))?", re.IGNORECASE)


def _zone_from_name(name: str):
    key = " ".join(str(name or "").strip().lower().split())
    if key in _FIXED_OFFSET_TZ:
        return timezone(timedelta(hours=_FIXED_OFFSET_TZ[key]), key.upper())
    try:
        return ZoneInfo(_TZ_ALIASES.get(key, str(name).strip()))
    except Exception:
        return None
_RESETS_CLOCK_TZ_RE = re.compile(
    r"resets?\s+(?:(?:on\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\s+)?"
    r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*\(([^)]+)\)",
    re.IGNORECASE,
)
_RESETS_ISO_RE = re.compile(
    r"resets?(?:_at|\s+at)?[\s:=]+[\"']?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))[\"']?",
    re.IGNORECASE,
)


def _clock_candidate(hour: int, minute: int, ampm: str, zone, ref: datetime, weekday: int | None = None) -> datetime | None:
    """Next occurrence of a wall-clock time in *zone* (on *weekday* if given), as UTC."""
    ampm = (ampm or "").lower()
    if ampm:
        if not 1 <= hour <= 12:
            return None
        if ampm == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    elif not 0 <= hour <= 23:
        return None
    if not 0 <= minute <= 59:
        return None
    local_ref = ref.astimezone(zone)
    if weekday is not None:
        delta_days = (weekday - local_ref.weekday()) % 7
        candidate = (local_ref + timedelta(days=delta_days)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local_ref:
            candidate += timedelta(days=7)
        return candidate.astimezone(UTC)
    candidate = local_ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local_ref:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC)


def parse_quota_resets(text: str | None, reference_time: datetime) -> list[datetime]:
    """All distinct reset timestamps in *text*, earliest first.

    Every pattern (relative duration, clock+timezone, weekday, ISO) is scanned
    over the whole message, so a message that mentions several windows yields
    every reset -- callers that need one deadline take the earliest.
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    ref = _utc(reference_time)
    out: list[datetime] = []

    def add(value: datetime | None) -> None:
        if value is not None and value not in out:
            out.append(value)

    for match in _RESETS_IN_RE.finditer(raw):
        days = hours = minutes = seconds = 0.0
        for amount_str, unit in _DURATION_TOKEN_RE.findall(match.group(1)):
            amount = float(amount_str)
            prefix = unit.lower()[0]
            if prefix == "d":
                days += amount
            elif prefix == "h":
                hours += amount
            elif prefix == "m":
                minutes += amount
            elif prefix == "s":
                seconds += amount
        delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        if delta.total_seconds() > 0:
            add(ref + delta)

    for match in _RESETS_CLOCK_TZ_RE.finditer(raw):
        try:
            zone = _zone_from_name(match.group(5))
            if zone is None:
                continue
            weekday = _WEEKDAYS[match.group(1).lower()] if match.group(1) else None
            add(_clock_candidate(int(match.group(2)), int(match.group(3) or "0"), match.group(4), zone, ref, weekday))
        except (ValueError, KeyError):
            continue

    for match in _RESETS_WEEKDAY_RE.finditer(raw):
        try:
            # A trailing "(UTC)" / "(Pacific Time)" / "(PST)" names the zone;
            # only when it is absent does the legacy Asia/Tokyo default apply.
            zone = _zone_from_name(match.group(5)) if match.group(5) else ZoneInfo("Asia/Tokyo")
            if zone is None:
                continue
            add(_clock_candidate(int(match.group(2)), int(match.group(3) or "0"), match.group(4) or "", zone, ref,
                                 _WEEKDAYS[match.group(1).lower()]))
        except (ValueError, KeyError):
            continue

    for match in _RESETS_ISO_RE.finditer(raw):
        try:
            value = match.group(1)
            if value.endswith("Z"):
                value = value[:-1] + "+00:00"
            add(_utc(datetime.fromisoformat(value)))
        except ValueError:
            continue

    return sorted(out)


def parse_quota_reset_at(text: str | None, reference_time: datetime) -> datetime | None:
    """The earliest quota reset timestamp (UTC) in a CLI error/diagnostic message, if any.

    When a message mentions several windows (e.g. a weekly reset written before
    a 5-hour one), the earliest -- shortest -- reset governs how long the
    provider stays exhausted, not the first or longest one mentioned.
    """
    resets = parse_quota_resets(text, reference_time)
    return resets[0] if resets else None


def _extract_run_reset_at(run: Any) -> datetime | None:
    """Read an explicit quota reset timestamp from an AgentRun record if available."""
    ended = getattr(run, "ended_at", None)
    if getattr(run, "failure_class", None) not in {"quota_exhausted", "rate_limited"} or not isinstance(ended, datetime):
        return None
    ref = _utc(ended)
    # edition:personal begin free-team
    if getattr(run, "quota_scope", "") and str(getattr(run, "quota_scope", "")).startswith("free-team:openai-"):
        error = str(getattr(run, "error", "") or "")
        if "(budget_insufficient)" in error or "（budget_insufficient）" in error or "request_budget_insufficient" in error:
            return None
    # edition:personal end free-team
    result = getattr(run, "result", None)
    if isinstance(result, dict):
        raw_iso = result.get("quota_reset_at")
        if isinstance(raw_iso, str) and raw_iso.strip():
            try:
                value = raw_iso.strip()
                if value.endswith("Z"):
                    value = value[:-1] + "+00:00"
                return _utc(datetime.fromisoformat(value))
            except ValueError:
                pass
    candidates: list[Any] = [getattr(run, "error", None)]
    if isinstance(result, dict):
        candidates.append(result.get("diagnostic"))
    for text in candidates:
        parsed = parse_quota_reset_at(text, ref)
        if parsed is not None:
            return parsed
    return None


def format_rest_until(until: datetime) -> str:
    """Format a rest deadline for UI display, e.g. '休み 1/8 1:10まで'."""
    local = _utc(until).astimezone(ZoneInfo("Asia/Tokyo"))
    return f"休み {local.month}/{local.day} {local.hour}:{local:%M}まで"


def record_exhausted_until(ident: str, until: datetime, *, observed_at: datetime | None = None) -> None:
    """Record an explicit quota reset deadline immediately so routing avoids the provider until then."""
    global _cache
    now = _utc(observed_at) if observed_at is not None else datetime.now(UTC)
    deadline = _utc(until)
    if deadline <= now:
        return
    from . import provider_plans
    base_ident, _, family = ident.partition(":")
    if now.timestamp() < provider_plans.changed_at(base_ident):
        return
    if ident == "antigravity:3p" and provider_plans.is_free_plan(base_ident):
        return
    prev = _observed_exhausted_until.get(ident)
    if prev and (now < prev[0] or (now == prev[0] and deadline <= prev[1])):
        return
    try:
        from . import quota_probe
        if base_ident in quota_probe.METERS or ident in quota_probe.DAILY_METERS:
            state, _ = quota_probe._update(
                {ident: (now.timestamp(), deadline.timestamp(), None, (deadline.timestamp(),))},
                {}, now.timestamp(),
            )
            row = state.get(ident, {})
            if max(row.get("failed", 0), row.get("ok", 0)) > now.timestamp():
                return
    except Exception:
        _log.debug("Could not persist observed exhaustion for %s", ident, exc_info=True)
    _observed_exhausted_until[ident] = (now, deadline)
    detail = format_rest_until(deadline)
    if family and base_ident == "antigravity":
        parent = _cache.get(base_ident) or QuotaStatus(base_ident, None, None, None, "unknown", None, 0, "")
        prior = parent.model_statuses.get(family) or QuotaStatus(base_ident, None, None, None, "unknown", None, 0, "")
        updated = replace(prior, exhausted_until=deadline, detail=detail)
        _cache = {**_cache, base_ident: replace(parent, model_statuses={**parent.model_statuses, family: updated})}
    else:
        existing = _cache.get(ident) or QuotaStatus(ident, None, None, None, "unknown", None, 0, "")
        _cache = {**_cache, ident: replace(existing, exhausted_until=deadline, detail=detail)}


def clear_observed_exhausted_until(ident: str | None = None) -> None:
    if ident is None:
        _observed_exhausted_until.clear()
    else:
        _observed_exhausted_until.pop(ident, None)


def clear_observed_exhaustion(ident: str | None = None) -> None:
    """Forget the observed exhaustion of one route (all when ``ident`` is None).

    Used when the owner fixed the route's settings: the recorded penalty must
    not outlive the fix.  The cached snapshot is invalidated as well.
    """
    clear_observed_exhausted_until(ident)
    if ident is not None and ident in _cache:
        status = _cache[ident]
        if status.exhausted_until is not None:
            globals()["_cache"] = {**_cache, ident: replace(status, exhausted_until=None)}
    invalidate_cache()


def invalidate_cache(provider: str | None = None, *, before: float = 0) -> None:
    """Apply probe changes, or retire a previous contract without probing other routes."""
    global _cache, _refreshed, _invalidating
    _refreshed = 0.0
    if provider is not None:
        for key, (observed, _) in tuple(_observed_exhausted_until.items()):
            if key.partition(":")[0] == provider and observed.timestamp() < before:
                clear_observed_exhausted_until(key)
        _cache = {key: status for key, status in _cache.items()
                  if key.partition(":")[0] != provider or (status.observed_at and status.observed_at.timestamp() >= before)}
        return
    if _invalidating or _last_inputs is None:
        return
    config, manager, runs, measured = _last_inputs
    _invalidating = True
    try:
        from . import quota_probe
        updated = _cache.copy()
        now = datetime.now(UTC)
        for ident in quota_probe.PROBE_PROVIDERS:
            if ident in updated:
                updated[ident] = _make_status(ident, runs, now, measured.get(ident))
        _cache = updated
    except Exception:
        _log.warning("Quota snapshot invalidation failed", exc_info=True)
    finally:
        _invalidating = False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(refresh(config, manager))
    _refresh_tasks.add(task)
    task.add_done_callback(_refresh_tasks.discard)


async def refresh_balances(config: Any) -> None:
    """The money left in every prepaid account that may be used."""
    from .prepaid_allowance import live_balance
    from .team_composition import harness_paused

    billing = effective_billing(config)
    for ident in LIVE_ENDPOINTS:
        if billing.get(ident) == "paid" and not harness_paused(config, "api_llm", ident):
            amount = await live_balance(config, ident)
            if amount is not None:
                _set_balance(ident, float(amount), datetime.now(UTC))


def _set_balance(ident: str, amount: float, observed: datetime) -> None:
    from .prepaid_allowance import SMALLEST_BALANCE

    left = amount > SMALLEST_BALANCE
    _cache[f"paid:{ident}"] = QuotaStatus(
        ident, None, None, None, "measured", None, 0, f"残高 USD {amount:.2f}" if left else "枠切れ",
        observed_at=observed, admissible=left, available_credit_usd=amount)


def _record_balance(value) -> None:
    if value.status != "ok" or not value.observed_at:
        return
    amount = next((w.remaining for w in value.windows if w.key == "balance" and w.unit == "usd"), None)
    if amount is None or not math.isfinite(amount) or amount < 0:
        return
    try:
        observed = datetime.fromisoformat(value.observed_at.replace("Z", "+00:00"))
    except ValueError:
        return
    _set_balance(value.id.removesuffix("_credit"), amount, observed)


def usage_completed(service, value) -> None:
    """Publish after the current snapshot releases its lock, never await it in a fetch."""
    from . import quota_probe
    if service is not _usage_service or value.status != "ok":
        return
    if value.id.endswith("_credit") and value.id.removesuffix("_credit") in LIVE_ENDPOINTS:
        _record_balance(value)
        return
    ident = next((k for k in quota_probe.METERS if _PROVIDER_IDS.get(k, k) == value.id), None)
    if not ident:
        return

    async def publish():
        global _cache
        async with _refresh_lock:
            if service is not _usage_service or _last_inputs is None:
                return
            _, _, runs, measured = _last_inputs
            now = datetime.now(UTC)
            reading = _from_usage(value, now)
            prior = _cache.get(ident)
            # Antigravity returns family windows without an account-wide reading.
            fresh = {ident: _make_status(ident, runs, now, reading)}
            usage = {value.id: value}
            _add_families(fresh, usage, runs, now)
            if ident == "antigravity":
                families = fresh[ident].model_statuses
                if not any(item.observed_at for item in families.values()):
                    return
                if prior:
                    for key, item in families.items():
                        old = prior.model_statuses.get(key)
                        if old and old.observed_at and (not item.observed_at or old.observed_at > item.observed_at):
                            families[key] = old
            elif not reading or (prior and prior.observed_at and prior.observed_at > reading.observed_at):
                return
            _cache, _ = quota_probe.reconcile({**_cache, **fresh}, runs, usage, now)
            measured[ident] = reading

    task = asyncio.create_task(publish())
    _refresh_tasks.add(task)
    task.add_done_callback(_refresh_tasks.discard)


def set_usage_service(service) -> None:
    """The server's ProviderUsageService; None in tests and standalone tools."""
    global _usage_service
    _usage_service = service


def refresh_after_save(config: Any, manager: Any) -> None:
    """Invalidate the snapshot and refresh without delaying the save request."""
    global _refreshed
    _refreshed = 0.0
    task = asyncio.create_task(refresh(config, manager))
    _refresh_tasks.add(task)
    task.add_done_callback(_refresh_tasks.discard)


def refresh_pending() -> bool:
    return any(not task.done() for task in _refresh_tasks)


@dataclass(frozen=True)
class QuotaWindow:
    key: str
    used_ratio: float
    resets_at: datetime | None
    minutes: int | None
    rolls_over: bool = False


@dataclass(frozen=True)
class QuotaReading:
    used_ratio: float
    resets_at: datetime | None
    window_minutes: int | None
    exhausted_until: datetime | None
    observed_at: datetime
    # A short-window limit can constrain the same account as the weekly quota.
    short_window_remaining_ratio: float | None = None
    windows: tuple[QuotaWindow, ...] = ()
    recovery_pending: bool = False
    next_check_at: datetime | None = None


@dataclass(frozen=True)
class QuotaStatus:
    provider_id: str
    used_ratio: float | None
    resets_at: datetime | None
    window_minutes: int | None
    source: str
    exhausted_until: datetime | None
    hours_since_reset: float
    detail: str
    probe: bool = False
    observed_at: datetime | None = None
    short_window_remaining_ratio: float | None = None
    model_readings: dict[str, QuotaReading] = field(default_factory=dict)
    campaign_ends_at: datetime | None = None
    campaign_used_ratio: float | None = None
    campaign_minutes: int | None = None
    # Admission from the guarded promo ledger is distinct from a measured
    # quota reset. Stale evidence has no usable credit and no known reset.
    admissible: bool | None = None
    available_credit_usd: float | None = None
    admission_checked_at: datetime | None = None
    evidence_valid_until: datetime | None = None
    model_statuses: dict[str, QuotaStatus] = field(default_factory=dict)
    access_issue: str | None = None
    probe_recovered_at: datetime | None = None
    windows: tuple[QuotaWindow, ...] = ()
    recovery_pending: bool = False
    next_check_at: datetime | None = None
    recovery_windows: list[int] | str | int | None = None
    recovery_failed_at: datetime | None = None


def record_gemini_free_limit(model: str, until: datetime) -> None:
    """Publish one affected model from the provider's actual rejection."""
    from src.llm.gemini_free_models import BY_MODEL

    if model not in BY_MODEL:
        return
    ident = f"free:gemini:{model}"
    now, deadline = datetime.now(UTC), _utc(until)
    previous = _cache.get(ident)
    if deadline <= now or (previous and previous.exhausted_until and previous.exhausted_until >= deadline):
        return
    _cache[ident] = QuotaStatus(
        ident, None, deadline, None, "unknown", deadline, 0, "gemini_free_rate_limited",
        observed_at=now, admissible=False,
    )


def record_gemini_free_denial() -> None:
    """Invalidate all model admissions sharing the rejected dedicated key."""
    from src.llm.gemini_free_models import MODELS

    now = datetime.now(UTC)
    for spec in MODELS:
        ident = f"free:gemini:{spec.id}"
        prior = _cache.get(ident)
        if (prior and prior.detail == "gemini_free_rate_limited"
                and prior.exhausted_until and prior.exhausted_until > now):
            continue
        _cache[ident] = QuotaStatus(
            ident, None, None, None, "unknown", None, 0, "gemini_credential_unverified",
            observed_at=now, admissible=False,
        )


def clear_gemini_free_denial() -> None:
    """Forget only authentication failures after a committed dedicated-key rotation."""
    from src.llm.gemini_free_models import MODELS

    for spec in MODELS:
        ident = f"free:gemini:{spec.id}"
        prior = _cache.get(ident)
        if prior and prior.detail == "gemini_credential_unverified":
            _cache.pop(ident, None)


_OPENCODE_FREE_LOCAL_HOLD = "local:opencode:free"


def cached() -> dict[str, QuotaStatus]:
    statuses = _cache.copy()
    # Chat and ad-hoc CLI runs can receive the same quota refusal without
    # creating an AgentRun. The runner already records the provider deadline,
    # one for all of its free models. Use it for admission without creating a global cache
    # entry that could stay blocked after the deadline or receipt changes.
    from src.llm.cli_backends.opencode_free import EXECUTOR, retry_at_ms

    stamp = retry_at_ms()
    now = datetime.now(UTC)
    if stamp is not None and stamp > int(now.timestamp() * 1000):
        # datetime arithmetic avoids Windows CRT timestamp limits.
        until = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=stamp)
        statuses[_OPENCODE_FREE_LOCAL_HOLD] = QuotaStatus(
            EXECUTOR, None, until, None, "unknown", until, 0, "opencode_free_shared_cooldown",
            observed_at=now,
        )
    # Chat and Jobs share the transport's locally reserved OVH slots. A
    # refusal for one exact model must never disqualify its sibling.
    from src.llm.ovh_anonymous_limits import MODELS as ovh_models, retry_at as ovh_retry_at
    for model in ovh_models:
        stamp = ovh_retry_at(model)
        if stamp <= now.timestamp():
            continue
        until = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=stamp)
        scope = f"ovh:{model}"
        key = f"rejection:{scope}"
        previous = statuses.get(key)
        if previous and previous.exhausted_until and _utc(previous.exhausted_until) >= until:
            continue
        statuses[key] = QuotaStatus(scope, None, until, None, "unknown", until, 0,
                                    "ovh_anonymous_cooldown", observed_at=now)
    return statuses


def _antigravity_family(model: str) -> str | None:
    name = model.casefold()
    if name.startswith("gemini"):
        return "gemini"
    if name.startswith(("claude", "gpt", "openai/")):
        return "3p"
    return None


_MODEL_POOLS = frozenset({
    "groq",
    "nvidia-nim",
    "ovh",
    "zai",
    "vercel-gateway",
    # edition:personal begin personal-ai
    "sakana_web",
    # edition:personal end personal-ai
})


def _claude_family(model: str | None) -> str | None:
    return next((part for part in ("opus", "sonnet") if part in (model or "").casefold()), None)


def model_specific_limit(ident: str, model: str | None, error: Any, result: Any) -> bool:
    """Only explicit family limits qualify. Mentioning the requested model is insufficient."""
    if ident in _MODEL_POOLS:
        return bool(model)
    family = _claude_family(model) if ident == "claude_code" else None
    if not family:
        return False
    result = result if isinstance(result, Mapping) else {}
    if result.get("quota_limit_scope") in {"model", family, f"seven_day_{family}"}:
        return True
    text = f"{error or ''} {result.get('diagnostic') or ''}".casefold()
    if re.search(r"\b(?:all models|account[- ]wide|shared (?:quota|limit))\b", text):
        return False
    return bool(re.search(
        rf"\bseven_day_{family}\b|\b{family}(?:[- ]only)?(?: (?:weekly|usage|rate|model|specific)){{0,3}} (?:limit|quota)\b"
        rf"|\b(?:limit|quota)(?: (?:reached|exceeded))? (?:for|on) (?:claude )?{family}\b", text))


def allowance_ids(ident: str, model: str | None = None, *, billing: str | None = None,
                  scope: str | None = None) -> tuple[str, ...]:
    """Stable resource identities, independent of reasoning effort or rank."""
    model = model or ""
    scope = scope or ""
    # edition:personal begin free-team
    if scope.startswith("free-team:") and billing != "paid":
        return tuple(dict.fromkeys(part.strip() for part in scope[10:].split(",") if part.strip()))
    # edition:personal end free-team
    if ident == "api_llm" and scope:
        ident = scope
    if ident in _MODEL_POOLS and model:
        return (f"{ident}:{model}",)
    if ident == "pool" and billing != "paid":
        from src.llm.gemini_free_models import BY_MODEL, quota_peers
        from src.llm.gemini_model_contract import GEMINI_NEON_MODEL
        if model in BY_MODEL:
            return BY_MODEL[min(quota_peers(model))].quota_ids
        if model == GEMINI_NEON_MODEL:
            return ("free:gemini-promo",)
    if ident == "openai" and billing == "free":
        # edition:personal begin free-team
        from src.memory.models.free_team import OPENAI_DAILY_QUOTA_GROUPS
        from src.services.free_team_service import complimentary_model_group
        group = complimentary_model_group(model)
        return (next((key for key, name in OPENAI_DAILY_QUOTA_GROUPS.items() if name == group),
                     f"free:openai:{model}"),)
        # edition:personal end free-team
        return (f"free:openai:{model}",)
    if ident == "openrouter" and billing == "free":
        return ("openrouter-free-rpd", "openrouter-free-rpm")
    # edition:personal begin free-team
    if ident == "hiapi" and billing == "free":
        return ("hiapi-campaign-daily", "hiapi-campaign-total")
    # edition:personal end free-team
    if ident == "antigravity":
        family = _antigravity_family(model)
        if family:
            return (f"{ident}:{family}:5h", f"{ident}:{family}:weekly")
    if ident in {"claude_code", "codex"}:
        common = (f"{ident}:5h", f"{ident}:weekly")
        family = _claude_family(model) if ident == "claude_code" else None
        return (*common, f"{ident}:{family}") if family else common
    if ident == "opencode-go":
        return tuple(f"{ident}:{key}" for key in ("rolling", "weekly", "monthly"))
    return (scope or ident,)


def for_model(statuses: Mapping[str, Any], ident: str, model: str | None = None) -> QuotaStatus | None:
    status = statuses.get(ident)
    if not model or status is None:
        return status
    name = model.casefold()
    family = None
    if ident == "claude_code":
        family = _claude_family(name)
    elif ident in _MODEL_POOLS:
        return status.model_statuses.get(name) if status.model_statuses else status
    elif ident == "antigravity":
        family = _antigravity_family(name)
        family_status = getattr(status, "model_statuses", {}).get(family)
        if family_status is not None:
            return family_status
    reading = getattr(status, "model_readings", {}).get(family)
    if reading is None:
        return status
    deadlines = [dt for dt in (status.exhausted_until, reading.exhausted_until) if dt is not None]
    return replace(status, used_ratio=reading.used_ratio, resets_at=reading.resets_at,
                   windows=status.windows + reading.windows,
                   recovery_pending=status.recovery_pending or reading.recovery_pending,
                   next_check_at=min((v for v in (status.next_check_at, reading.next_check_at) if v), default=None),
                   window_minutes=reading.window_minutes, exhausted_until=max(deadlines, default=None),
                   source="measured", observed_at=reading.observed_at, short_window_remaining_ratio=min(
                       (v for v in (status.short_window_remaining_ratio, reading.short_window_remaining_ratio,
                                    1-status.used_ratio if status.used_ratio is not None and _fresh(status, reading.observed_at) else None) if v is not None), default=None))


def _fresh(status: QuotaStatus, now: datetime) -> bool:
    return (status.source == "measured" and status.observed_at is not None
            and timedelta(0) <= _utc(now) - _utc(status.observed_at) <= _OBSERVATION_MAX_AGE
            and (status.resets_at is None or status.resets_at > _utc(now)))


def for_route(statuses: Mapping[str, Any], ident: str, model: str | None = None,
              *, billing: str | None = None, now: datetime | None = None) -> QuotaStatus | None:
    """Free API observations describe only their actual allowance, never a paid route."""
    if ident == "opencode_free" and billing != "paid":
        local = statuses.get(_OPENCODE_FREE_LOCAL_HOLD)
        when = _utc(now or datetime.now(UTC))
        if local and local.exhausted_until and local.exhausted_until > when:
            return local
    if ident == "cue":
        # Dispatch reacts only to actual failures and provider-imposed holds.
        return None
    if ident == "sakana_code":
        status = statuses.get(ident)
        when = _utc(now or datetime.now(UTC))
        if not status or not status.admission_checked_at or not (
            timedelta(0) <= when - status.admission_checked_at <= _OBSERVATION_MAX_AGE
        ):
            return None
        if status.evidence_valid_until and when >= status.evidence_valid_until:
            return replace(status, admissible=False, available_credit_usd=None, used_ratio=None, source="unknown",
                           detail="付与枠の再確認が必要です。")
        return status
    if ident == "pool" and billing != "paid":
        from src.llm.gemini_free_models import BY_MODEL
        if model in BY_MODEL:
            observed = statuses.get(f"free:gemini:{model}")
            when = _utc(now or datetime.now(UTC))
            # Only direct failures govern this dedicated route. Do not
            # revive a stale quota snapshot or infer a provider-wide reset.
            if observed and observed.detail == "gemini_free_rate_limited":
                return observed if observed.exhausted_until and when < observed.exhausted_until else None
            if (observed and observed.detail == "gemini_credential_unverified" and observed.observed_at
                    and timedelta(0) <= when - _utc(observed.observed_at) <= _OBSERVATION_MAX_AGE):
                return observed
            return None
    if ident in {"pool", "credit:gemini-promo"} and billing == "free":
        from src.llm.gemini_model_contract import GEMINI_NEON_MODEL
        if ident == "credit:gemini-promo" or model == GEMINI_NEON_MODEL:
            status = statuses.get("free:gemini-promo")
            when = _utc(now or datetime.now(UTC))
            if status and status.admission_checked_at and timedelta(0) <= when - _utc(status.admission_checked_at) <= _OBSERVATION_MAX_AGE:
                if status.evidence_valid_until and _utc(status.evidence_valid_until) <= when:
                    return replace(status, admissible=False, available_credit_usd=None, used_ratio=None)
                return status
            return None
    if billing == "paid":
        balance = statuses.get(f"paid:{ident}")
        if (ident in LIVE_ENDPOINTS and balance and balance.admissible is False
                and _fresh(balance, now or datetime.now(UTC))):
            return balance
        return for_model(statuses, ident, model) if ident != "openai" else None
    if billing == "free":
        key = {
            # edition:personal begin free-team
            "hiapi": "hiapi",
            # edition:personal end free-team
            "openai": "openai_free",
            "openrouter": "openrouter_free",
        }.get(ident)
        observed = statuses.get(f"free:{key}") if key else None
        if key:
            for pool in allowance_ids(ident, model, billing=billing):
                check = statuses.get(pool)
                if check and check.recovery_pending:
                    return check
            if observed is None:
                return None
        if observed is not None:
            # edition:personal begin free-team
            if ident == "openai":
                from src.services.free_team_service import complimentary_model_group
                group = complimentary_model_group(model or "")
                reading = observed.model_readings.get(group)
                if reading is None:
                    return None
                observed = replace(observed, used_ratio=reading.used_ratio, resets_at=reading.resets_at,
                                   window_minutes=reading.window_minutes, exhausted_until=reading.exhausted_until,
                                   observed_at=reading.observed_at, short_window_remaining_ratio=reading.short_window_remaining_ratio,
                                   windows=reading.windows)
            # edition:personal end free-team
            return observed if _fresh(observed, now or datetime.now(UTC)) else None
    if ident == "openai":
        # Metered OpenAI and unrecognized models have no complimentary allowance.
        return None
    return for_model(statuses, ident, model)


def subscription_headroom(status: QuotaStatus | None, now: datetime) -> float | None:
    """Use current provider measurements, including the tighter short window."""
    if status and status.recovery_pending:
        return 0.0
    if status and status.admissible is True and status.available_credit_usd is not None:
        if (status.admission_checked_at and timedelta(0) <= _utc(now) - _utc(status.admission_checked_at) <= _OBSERVATION_MAX_AGE
                and status.evidence_valid_until and _utc(now) < _utc(status.evidence_valid_until)):
            return 1.0 - status.used_ratio if status.used_ratio is not None else None
    if status is None or not _fresh(status, now) or status.used_ratio is None:
        return None
    remaining = max(0.0, 1.0 - status.used_ratio)
    if status.short_window_remaining_ratio is not None:
        remaining = min(remaining, status.short_window_remaining_ratio)
    return remaining


def record_route_exhaustion(ident: str, model: str | None, *, billing: str | None = None,
                            scope: str | None = None, until: datetime | None = None,
                            error: Any = None, result: Any = None, now: datetime | None = None) -> None:
    """Publish a confirmed non-Job rejection (e.g. desk) before trying the next route."""
    global _cache
    from . import quota_probe
    when = _utc(now or datetime.now(UTC))
    if until is None:
        until = _extract_run_reset_at(SimpleNamespace(failure_class="quota_exhausted", ended_at=when,
                                                      error=error, result=result, quota_scope=scope))
    key = quota_probe._scope(ident, model, error, result)
    if billing == "free":
        measured_ids = [item for item in allowance_ids(ident, model, billing=billing, scope=scope)
                        if item in quota_probe.DAILY_METERS]
        if measured_ids:
            key = measured_ids[0]
    if key and (ident in quota_probe.METERS or key in quota_probe.DAILY_METERS):
        quota_probe._update({key: (when.timestamp(), _utc(until).timestamp() if until else None, None, ())},
                            {}, when.timestamp())
        _cache, _ = quota_probe.reconcile(_cache, [], {}, when)
        return
    # Unmetered providers have no safe balance lookup. An explicit Retry-After
    # is a cooldown, not a positive measurement or permission to spend.
    deadline = _utc(until) if until else when + timedelta(seconds=quota_probe.PROBE_INTERVAL_SECONDS)
    if deadline <= when:
        return
    holds = {f"rejection:{pool}": (when.timestamp(), deadline.timestamp(), None, ())
             for pool in allowance_ids(ident, model, billing=billing, scope=scope)}
    try:
        quota_probe._update(holds, {}, when.timestamp())
    except OSError:
        _log.warning("Could not persist route cooldown for %s", ident)
    for ref in holds:
        old = _cache.get(ref)
        if not old or not old.exhausted_until or old.exhausted_until < deadline:
            _cache[ref] = QuotaStatus(ref.removeprefix("rejection:"), None, deadline, None, "unknown", deadline, 0,
                                      format_rest_until(deadline), observed_at=when)


def _route_meters(statuses, ident, model, billing, now, scope):
    primary = for_route(statuses, ident, model, billing=billing, now=now)
    if primary is not None:
        yield primary
    for key in allowance_ids(ident, model, billing=billing, scope=scope):
        # Provider-level snapshots have already passed for_route's billing,
        # family and freshness checks. Only accept additional independent IDs.
        if hold := statuses.get(f"rejection:{key}"):
            yield hold
        meter = statuses.get(key)
        if key != ident and meter is not None and meter is not primary:
            yield meter


#: How long after its reset an allowance still waits for a reading that confirms it. The meter is read every minute then.
_UNCONFIRMED = timedelta(minutes=5)
#: An allowance of which nobody said when it returns is taken for back after this long, unless its meter says otherwise.
_UNSTATED = timedelta(hours=1)


def _blocked(status: QuotaStatus, now: datetime) -> bool:
    # A meter that cannot be read must not keep a route out for good: its last reading says when the allowance returns.
    # A run that is refused starts the wait again.
    back, failed = status.exhausted_until or status.resets_at, status.recovery_failed_at
    if failed and (not back or _utc(back) <= _utc(failed)):
        back = failed + _UNSTATED  # A reset before the last refusal says nothing about this one.
    overdue = back and _utc(back) + _UNCONFIRMED <= now
    return bool((status.recovery_pending and not overdue) or status.admissible is False
                or (status.exhausted_until and _utc(status.exhausted_until) > now)
                or (_fresh(status, now)
                    and ((status.used_ratio is not None and status.used_ratio >= 1)
                         or (status.short_window_remaining_ratio is not None
                             and status.short_window_remaining_ratio <= 0)
                         or any(window.used_ratio >= 1 and (not window.resets_at or window.resets_at > now)
                                for window in status.windows))))


def exhausted(statuses: Mapping[str, QuotaStatus], ident: str, model: str | None = None, *,
              billing: str | None = None, now: datetime | None = None, scope: str | None = None) -> bool:
    when = _utc(now or datetime.now(UTC))
    return any(_blocked(status, when) for status in _route_meters(statuses, ident, model, billing, when, scope))


def back_at(statuses: Mapping[str, QuotaStatus], ident: str, model: str | None = None, *,
            billing: str | None = None, now: datetime | None = None) -> datetime | None:
    """When an exhausted route can be used again. None: no meter that stops it says so."""
    when = _utc(now or datetime.now(UTC))
    ends = [status.exhausted_until for status in _route_meters(statuses, ident, model, billing, when, None) if _blocked(status, when)]
    return max(map(_utc, ends)) if ends and all(ends) else None


@dataclass(frozen=True)
class SurplusPolicy:
    lookahead_hours: float = 48
    minimum_remaining: float = .03
    remaining_time_factor: float = 1.5
    short_window_floor: float = .25


_DEFAULT_SURPLUS = SurplusPolicy()

# A renewing window rolls over, so only this period's remainder is lost.
RESET = "reset"
# A grant or campaign reported an explicit end. The remainder is lost for good.
CONTRACT = "contract"


@dataclass(frozen=True)
class SurplusDeadline:
    at: datetime
    kind: str


def _reset_deadlines(status: QuotaStatus, now: datetime, policy: SurplusPolicy):
    if (status.source != "measured" or status.observed_at is None
            or not timedelta(0) <= now - _utc(status.observed_at) <= _OBSERVATION_MAX_AGE
            or _blocked(status, now)):
        return
    if (status.short_window_remaining_ratio is not None
            and status.short_window_remaining_ratio < policy.short_window_floor):
        return
    windows = list(status.windows)
    if not windows and status.used_ratio is not None:
        windows.append(QuotaWindow(status.provider_id, status.used_ratio, status.resets_at, status.window_minutes))
    # Only a measured weekly reset can promote a route. Short windows
    # still constrain availability and the remaining-capacity floor.
    for window in windows:
        if (window.rolls_over or not window.resets_at or window.minutes != 7 * 24 * 60
                or not 0 <= window.used_ratio < 1):
            continue
        remaining = _utc(window.resets_at) - now
        duration = timedelta(minutes=window.minutes)
        if (timedelta(0) < remaining <= min(timedelta(hours=policy.lookahead_hours), duration)
                and 1 - window.used_ratio >= max(policy.minimum_remaining, policy.remaining_time_factor * (remaining / duration))):
            yield _utc(window.resets_at)


def _contract_deadlines(status: QuotaStatus, now: datetime, policy: SurplusPolicy):
    """Only an end date the provider reported (campaign_ends_at). Never inferred from a reset."""
    if status.campaign_ends_at is None or status.source != "measured" or _blocked(status, now):
        return
    if status.admissible is not None or status.admission_checked_at is not None:
        # Credit grants are admitted by their own evidence, not by a polled window.
        if (status.admissible is not True or status.admission_checked_at is None
                or not timedelta(0) <= now - _utc(status.admission_checked_at) <= _OBSERVATION_MAX_AGE
                or (status.evidence_valid_until is not None and now >= _utc(status.evidence_valid_until))):
            return
    elif not _fresh(status, now):
        return
    if (status.short_window_remaining_ratio is not None
            and status.short_window_remaining_ratio < policy.short_window_floor):
        return
    used = status.campaign_used_ratio if status.campaign_used_ratio is not None else status.used_ratio
    if used is None or not 0 <= used < 1:
        return
    end = _utc(status.campaign_ends_at)
    remaining = end - now
    # Without a known grant period the pace cannot be judged. Keep the fixed floor only.
    duration = timedelta(minutes=status.campaign_minutes) if status.campaign_minutes else None
    horizon = timedelta(hours=policy.lookahead_hours)
    if duration is not None:
        horizon = min(horizon, duration)
    pace = policy.remaining_time_factor * (remaining / duration) if duration is not None else 0.0
    if timedelta(0) < remaining <= horizon and 1 - used >= max(policy.minimum_remaining, pace):
        yield end


def _status_deadlines(status: QuotaStatus, now: datetime, policy: SurplusPolicy):
    for at in _reset_deadlines(status, now, policy):
        yield SurplusDeadline(at, RESET)
    for at in _contract_deadlines(status, now, policy):
        yield SurplusDeadline(at, CONTRACT)


def expires_with_surplus(status: QuotaStatus | None, now: datetime) -> bool:
    return bool(status and any(_status_deadlines(status, _utc(now), _DEFAULT_SURPLUS)))


def surplus_deadlines(statuses: Mapping[str, QuotaStatus], ident: str, model: str | None = None, *,
                      billing: str | None = None, now: datetime | None = None, scope: str | None = None,
                      policy: SurplusPolicy = _DEFAULT_SURPLUS) -> tuple[SurplusDeadline, ...]:
    """Qualifying expiries of the resources this exact route consumes, earliest first.

    A weekly reset and an explicit contract end are judged by their own rules and
    reported with their kind. At the same instant the permanent loss comes first.
    """
    if billing in {"paid", "prepaid", "metered"}:
        return ()
    when = _utc(now or datetime.now(UTC))
    meters = tuple(_route_meters(statuses, ident, model, billing, when, scope))
    if any(_blocked(status, when) for status in meters):
        return ()
    found = (deadline for meter in meters for deadline in _status_deadlines(meter, when, policy))
    return tuple(sorted(found, key=lambda d: (d.at, d.kind != CONTRACT)))


def surplus_reset(statuses: Mapping[str, QuotaStatus], ident: str, model: str | None = None, *,
                  billing: str | None = None, now: datetime | None = None, scope: str | None = None,
                  policy: SurplusPolicy = _DEFAULT_SURPLUS) -> datetime | None:
    """Earliest qualifying expiry (weekly reset or explicit contract end) for this exact route."""
    found = surplus_deadlines(statuses, ident, model, billing=billing, now=now, scope=scope, policy=policy)
    return found[0].at if found else None


#: A week's allowance may run this far ahead of the days that have passed: today's share.
_DAYS_SHARE = 1 / 7


def ahead_of_week(statuses: Mapping[str, QuotaStatus], ident: str, model: str | None = None, *,
                  billing: str | None = None, now: datetime | None = None, scope: str | None = None) -> bool:
    """Whether a weekly allowance of this route is used up faster than its days pass."""
    if billing in {"paid", "prepaid", "metered"}:
        return False
    when = _utc(now or datetime.now(UTC))
    for status in _route_meters(statuses, ident, model, billing, when, scope):
        if not _fresh(status, when):
            continue
        for window in status.windows or (QuotaWindow(status.provider_id, status.used_ratio or 0, status.resets_at, status.window_minutes),):
            if window.minutes != 7 * 24 * 60 or window.rolls_over or not window.resets_at:
                continue
            passed = 1 - (_utc(window.resets_at) - when) / timedelta(minutes=window.minutes)
            if 0 <= passed <= 1 and window.used_ratio > passed + _DAYS_SHARE:
                return True
    return False


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _parse_codex_record(record: dict[str, Any], now: datetime) -> QuotaReading | None:
    try:
        timestamp = datetime.fromisoformat(str(record["timestamp"]).replace("Z", "+00:00"))
        if not timedelta(0) <= _utc(now) - _utc(timestamp) <= timedelta(hours=24):
            return None
        payload = record.get("payload", record)
        limits = payload["rate_limits"]
        windows = [w for w in (limits.get("primary"), limits.get("secondary")) if isinstance(w, dict) and w.get("window_minutes") and w.get("resets_at") is not None and w.get("used_percent") is not None]
        if not windows:
            return None
        weekly = max(windows, key=lambda w: int(w["window_minutes"]))
        reset = datetime.fromtimestamp(float(weekly["resets_at"]), UTC)
        if reset <= _utc(now):
            return None
        ratio = float(weekly["used_percent"]) / 100
        if not math.isfinite(ratio):
            return None
        exhausted = [datetime.fromtimestamp(float(w["resets_at"]), UTC) for w in windows if float(w["used_percent"]) >= 100 and datetime.fromtimestamp(float(w["resets_at"]), UTC) > _utc(now)]
        reached = limits.get("rate_limit_reached_type")
        if reached is not None and not exhausted:
            reached_window = limits.get(str(reached))
            reached_reset = reached_window.get("resets_at") if isinstance(reached_window, dict) else None
            exhausted.append(datetime.fromtimestamp(float(reached_reset), UTC) if reached_reset is not None else reset)
        minutes = int(weekly["window_minutes"])
        active = [(int(w["window_minutes"]), float(w["used_percent"]) / 100) for w in windows
                  if datetime.fromtimestamp(float(w["resets_at"]), UTC) > _utc(now)]
        if any(not math.isfinite(used) or not 0 <= used <= 1 for _, used in active):
            return None
        short_remaining = min((1 - used for length, used in active if length < minutes), default=None)
        details = tuple(QuotaWindow(str(w["window_minutes"]), float(w["used_percent"]) / 100,
                                    datetime.fromtimestamp(float(w["resets_at"]), UTC), int(w["window_minutes"]))
                        for w in windows if datetime.fromtimestamp(float(w["resets_at"]), UTC) > _utc(now))
        return QuotaReading(ratio, reset, minutes, max(exhausted, default=None), _utc(timestamp), short_remaining, details)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def _from_usage(provider: Any, now: datetime, family: str | None = None) -> QuotaReading | None:
    if hasattr(provider, "model_dump"):
        provider = provider.model_dump()
    if not isinstance(provider, dict) or provider.get("status") != "ok":
        return None
    try:
        observed_at = datetime.fromisoformat(str(provider["observed_at"]).replace("Z", "+00:00"))
        if observed_at.tzinfo is None or not timedelta(0) <= _utc(now) - observed_at <= _OBSERVATION_MAX_AGE:
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None

    from . import provider_plans
    ident = provider.get("id")
    if observed_at.timestamp() < provider_plans.changed_at(ident):
        return None
    if ident == "antigravity" and family == "3p" and provider_plans.is_free_plan(ident):
        return None
    valid = []
    family_observed = False
    for window in provider.get("windows") or []:
        if not isinstance(window, dict):
            continue
        # Only account-wide limits can affect every model using one executor.
        specific = _WINDOW_FAMILIES.get(provider.get("id"), {}).get(window.get("key"))
        if specific is not None:
            if specific != family:
                continue
        elif (family and provider.get("id") == "claude_code") or window.get("scope", "account") != "account":
            continue
        try:
            reset = None
            if raw_reset := window.get("resets_at"):
                reset = datetime.fromisoformat(str(raw_reset).replace("Z", "+00:00"))
                if reset.tzinfo is None or reset <= _utc(now):
                    continue
            percent = window.get("used_percent")
            if percent is None:
                limit, used, left = (window.get(key) for key in ("limit", "used", "remaining"))
                if not isinstance(limit, (int, float)) or isinstance(limit, bool) or not math.isfinite(limit) or limit <= 0:
                    continue
                amount = used if used is not None else left
                if not isinstance(amount, (int, float)) or isinstance(amount, bool):
                    continue
                percent = 100 * (amount if used is not None else limit - amount) / limit
            if isinstance(percent, bool) or not isinstance(percent, (int, float)) or not math.isfinite(percent) or not 0 <= percent <= 100:
                continue
            # A confirmed empty meter can block even without a reset. Do not
            # use an undated positive sample to release another provider's hold.
            if (not reset and percent < 100 and ident != "opencode-go"
                    and (ident != "antigravity" or specific is None)):
                continue
            duration = window.get("window_duration_seconds")
            if not isinstance(duration, int) or isinstance(duration, bool) or duration < 60:
                duration = None
            valid.append(QuotaWindow(str(window.get("key") or ""), percent / 100, _utc(reset) if reset else None,
                                     duration // 60 if duration else None,
                                     bool(window.get("rolls_over") or window.get("rollover"))))
            family_observed |= specific is not None
        except (TypeError, ValueError, OverflowError):
            continue
    if not valid or (family and not family_observed):
        return None
    longest = max(valid, key=lambda window: (window.minutes or 0, window.used_ratio))
    exhausted = max((w.resets_at for w in valid if w.used_ratio >= 1 and w.resets_at), default=None)
    short_remaining = min((1 - w.used_ratio for w in valid
                           if w.minutes and longest.minutes and w.minutes < longest.minutes), default=None)
    return QuotaReading(longest.used_ratio, longest.resets_at, longest.minutes, exhausted, _utc(observed_at),
                        short_remaining, tuple(valid))


def _read_codex(now: datetime) -> QuotaReading | None:
    root = Path.home() / ".codex" / "sessions"
    try:
        paths = sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)[:5]
        for path in paths:
            # Read backwards, rather than loading potentially large rollout files.
            with path.open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                position = stream.tell()
                remainder = b""
                while position:
                    size = min(position, 65536)
                    position -= size
                    stream.seek(position)
                    lines = (stream.read(size) + remainder).split(b"\n")
                    remainder = lines.pop(0)
                    for line in reversed(lines):
                        if b'"rate_limits"' in line:
                            try:
                                result = _parse_codex_record(json.loads(line), now)
                            except (ValueError, UnicodeError):
                                result = None
                            if result:
                                return result
                            break
                    else:
                        continue
                    break
                else:
                    if b'"rate_limits"' in remainder:
                        try:
                            result = _parse_codex_record(json.loads(remainder), now)
                            if result:
                                return result
                        except (ValueError, UnicodeError):
                            pass
    except OSError:
        _log.debug("Codex usage read failed", exc_info=True)
    return None


def _run_id(run: Any) -> str:
    route = run.route_json if isinstance(run.route_json, dict) else {}
    options = route.get("options") if isinstance(route.get("options"), dict) else {}
    return route_id(run.executor_id or "", options.get("provider") or route.get("provider"))


def _weighted_hours(runs: list[Any]) -> float:
    seconds = 0.0
    for run in runs:
        if not run.started_at or not run.ended_at:
            continue
        route = run.route_json if isinstance(run.route_json, dict) else {}
        model = getattr(run, "model", None) or route.get("model")
        seconds += max(0.0, (_utc(run.ended_at) - _utc(run.started_at)).total_seconds()) * MODEL_COST_WEIGHTS.get(model, 1.0)
    return seconds / 3600


#: Providers without a usage reading whose consecutive failures mean the weekly allowance ran out.
#: The route is tried again after the cool-down: the next
#: Job is the recovery check.
def _make_status(ident: str, runs: list[Any], now: datetime,
                 measured: QuotaReading | None = None, *, scoped: bool = False) -> QuotaStatus:
    # edition:personal begin personal-ai
    # Dashboard estimates must not prevent a configured Muse turn. Keep
    # actual provider failures and their retry times below.
    if ident == "muse":
        measured = None
    # edition:personal end personal-ai
    if measured and measured.resets_at and measured.window_minutes:
        start = measured.resets_at - timedelta(minutes=measured.window_minutes)
    else:
        start = _utc(now) - timedelta(days=7)
    from . import provider_plans
    boundary = provider_plans.changed_at(ident)
    history = [r for r in runs if _run_id(r) == ident and r.ended_at
               and (not boundary or _utc(r.ended_at).timestamp() >= boundary)]
    if not scoped and ident in {"claude_code", *_MODEL_POOLS}:
        history = [r for r in history if not model_specific_limit(
            ident, getattr(r, "model", None) or (r.route_json or {}).get("model"),
            getattr(r, "error", None), getattr(r, "result", None))]
    relevant = [r for r in history if _utc(r.ended_at) >= start]
    hours = _weighted_hours(relevant)
    ratio, reset, source, minutes, exhausted = None, None, "unknown", None, None
    if measured:
        ratio, reset = measured.used_ratio, measured.resets_at
        minutes, exhausted = measured.window_minutes, measured.exhausted_until
        source = "measured"
    latest = max((r for r in relevant if r.failure_class == "quota_exhausted" or r.status == "succeeded"), key=lambda r: _utc(r.ended_at), default=None)
    # Probe state applies only to providers with an actual probe implementation.
    from . import quota_probe
    probe_active = False
    try:
        probe = quota_probe.probe_state(ident) if ident in quota_probe.PROBE_PROVIDERS else None
    except Exception:
        _log.warning("Quota probe state could not be read for %s", ident, exc_info=True)
        probe = None
    last_exhausted = max((_utc(r.ended_at) for r in history if r.failure_class == "quota_exhausted"), default=None)
    last_success = max((_utc(r.ended_at) for r in history if r.status == "succeeded"), default=None)
    if (not probe or not probe.get("state")) and ident in quota_probe.PROBE_PROVIDERS and last_exhausted and (last_success is None or last_exhausted > last_success):
        try:
            quota_probe.note_exhausted(ident, now=last_exhausted.timestamp())
            probe = quota_probe.probe_state(ident)
        except Exception:
            _log.warning("Quota probe state could not be recorded for %s", ident, exc_info=True)
            probe = None
    checked = None
    if isinstance(probe, dict):
        try:
            checked = datetime.fromtimestamp(float(probe["checked_at"]), UTC)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            pass
    if (checked and probe.get("state") == "exhausted" and (last_success is None or checked > last_success)
            and not (measured and measured.observed_at > checked)):
        ratio, source = 1.0, "measured"
        exhausted = checked + timedelta(seconds=quota_probe.PROBE_INTERVAL_SECONDS)
        probe_active = True
    probe_recovered = bool(checked and probe.get("state") == "ok" and (last_exhausted is None or checked > last_exhausted))
    def measurement_supersedes(observed_at: datetime) -> bool:
        # A fresh provider observation after a failure is more authoritative
        # than a stale inferred hold or a reset parsed from that failure.
        return bool(measured and timedelta(0) <= _utc(now) - measured.observed_at <= _OBSERVATION_MAX_AGE
                    and measured.observed_at > _utc(observed_at)
                    and (measured.resets_at is None or measured.resets_at > _utc(now))
                    and 1 - measured.used_ratio >= _RECOVERY_MIN_REMAINING
                    and (measured.short_window_remaining_ratio is None
                         or measured.short_window_remaining_ratio >= _RECOVERY_MIN_REMAINING)
                    and (measured.exhausted_until is None or measured.exhausted_until <= _utc(now)))

    explicit_reset_until: datetime | None = None
    latest_quota_or_reset = max(
        (r for r in history if r.status == "succeeded" or r.failure_class == "quota_exhausted"),
        key=lambda r: _utc(r.ended_at),
        default=None,
    )
    if (not probe_active and not probe_recovered and latest_quota_or_reset
            and latest_quota_or_reset.status != "succeeded"
            and not measurement_supersedes(latest_quota_or_reset.ended_at)):
        parsed_reset = _extract_run_reset_at(latest_quota_or_reset)
        if parsed_reset is not None:
            if parsed_reset > _utc(now):
                exhausted = max(exhausted, parsed_reset) if exhausted else parsed_reset
                explicit_reset_until = parsed_reset
        elif (latest and latest.failure_class == "quota_exhausted"
              and (measured is None or measured.observed_at < _utc(latest.ended_at))):
            # A confirmed quota failure with no reset is briefly retried.
            # A configured calendar is insufficient evidence of the actual hold.
            observed = _utc(latest.ended_at) + timedelta(minutes=60)
            if observed > _utc(now):
                exhausted = max(exhausted, observed) if exhausted else observed
    observed_mem = None if scoped else _observed_exhausted_until.get(ident)
    if observed_mem is not None and not (probe_recovered and checked > observed_mem[0]):
        obs_at, obs_until = observed_mem
        if obs_until > _utc(now) and (last_success is None or obs_at > last_success) and not measurement_supersedes(obs_at):
            exhausted = max(exhausted, obs_until) if exhausted else obs_until
            explicit_reset_until = max(explicit_reset_until, obs_until) if explicit_reset_until else obs_until
    local_reset = reset.astimezone(ZoneInfo("Asia/Tokyo")) if reset else None
    reset_text = f"・次のリセット {local_reset.month}/{local_reset.day}({'月火水木金土日'[local_reset.weekday()]}) {local_reset:%H:%M}" if local_reset else ""
    if probe_active:
        checked_local = checked.astimezone(ZoneInfo("Asia/Tokyo"))
        detail = f"残高切れ（{checked_local:%H:%M} に確認）。約1時間ごとに復帰を確かめ、戻りしだい使います。"
    elif explicit_reset_until is not None and source == "unknown":
        until_local = explicit_reset_until.astimezone(ZoneInfo("Asia/Tokyo"))
        detail = f"利用枠の上限に達しました。{until_local.month}/{until_local.day} {until_local:%H:%M} まで後ろへ回します。"
    elif source == "measured":
        detail = f"利用枠 {ratio:.0%} 使用（実測）{reset_text}"
    else:
        detail = "使用量は不明"
    return QuotaStatus(ident, ratio, reset, minutes, source, exhausted, hours, detail, probe_active,
                       measured.observed_at if measured else None, measured.short_window_remaining_ratio if measured else None,
                       probe_recovered_at=checked if probe_recovered else None,
                       windows=measured.windows if measured else ())


def _free_statuses(usage: Mapping[str, Any], config: Any, now: datetime) -> dict[str, QuotaStatus]:
    """Reuse the provider usage service, keeping observations separate from paid quotas."""
    result = {}

    def reading_for(item, key, *, reset=None):
        value = item.model_dump() if hasattr(item, "model_dump") else item
        if not isinstance(value, dict):
            return None
        windows = [dict(w) for w in value.get("windows", []) if isinstance(w, dict) and w.get("key") == key]
        if not windows:
            return None
        if reset is not None:
            windows[0]["resets_at"] = reset.isoformat()
        return _from_usage({**value, "windows": windows}, now)

    def snapshot(key, reading):
        return QuotaStatus(key, reading.used_ratio, reading.resets_at, reading.window_minutes,
                           "measured", reading.exhausted_until, 0, "Free allowance observation",
                           observed_at=reading.observed_at, windows=reading.windows)

    # edition:personal begin free-team
    openai = usage.get("openai_free")
    from src.memory.models.free_team import OPENAI_DAILY_QUOTA_GROUPS

    groups = {group: reading for quota_id, group in OPENAI_DAILY_QUOTA_GROUPS.items()
              if (reading := reading_for(openai, quota_id.removeprefix("openai-").removesuffix("-daily"))) is not None}
    if groups:
        result.update({key: snapshot(key, groups[group]) for key, group in OPENAI_DAILY_QUOTA_GROUPS.items()
                       if group in groups})
        # Never use one group's allowance as a fallback for a different model.
        result["free:openai_free"] = QuotaStatus("openai_free", None, None, None, "measured", None, 0,
                                                "Free allowance groups", model_readings=groups)
    # edition:personal end free-team
    if (reading := reading_for(usage.get("openrouter_free"), "daily_requests")) is not None:
        result["free:openrouter_free"] = snapshot("openrouter_free", reading)
        result["openrouter-free-rpd"] = snapshot("openrouter-free-rpd", reading)
    # Final day: the UI deliberately has no next daily reset. Use the actual
    # campaign deadline, not an invented following reset; keep total exhaustion.
    # edition:personal begin free-team
    from src.services import hiapi_campaign
    campaign = hiapi_campaign._settings(config, now)
    if not campaign.reason:
        from src.services.hiapi_campaign_ledger import _day
        day_start, day_end = _day(now)
        deadline = min(day_end, campaign.end)
        item = usage.get("hiapi")
        daily = reading_for(item, "daily", reset=deadline)
        total = reading_for(item, "total", reset=campaign.end)
        if daily is not None and total is not None and daily.observed_at >= max(day_start, campaign.start):
            exhausted = max((d for d in (daily.exhausted_until, total.exhausted_until) if d is not None), default=None)
            result["hiapi-campaign-daily"] = snapshot("hiapi-campaign-daily", daily)
            result["hiapi-campaign-total"] = snapshot("hiapi-campaign-total", total)
            result["free:hiapi"] = replace(snapshot("hiapi", daily), exhausted_until=exhausted,
                                           campaign_ends_at=campaign.end, campaign_used_ratio=total.used_ratio,
                                           campaign_minutes=int((campaign.end - campaign.start).total_seconds() / 60))
    # edition:personal end free-team
    return result


def observed_recovery(status: QuotaStatus | None, observed_failure: datetime, now: datetime) -> bool:
    """Require newer evidence on the affected route, preserving active exhaustion."""
    if not status or status.recovery_pending or (status.exhausted_until and _utc(status.exhausted_until) > _utc(now)):
        return False
    if subscription_headroom(status, now) == 0:
        return False
    recovered = getattr(status, "probe_recovered_at", None)
    if recovered and _utc(observed_failure) < _utc(recovered) <= _utc(now):
        return True
    return bool(status.observed_at is not None
                and _utc(status.observed_at) > _utc(observed_failure)
                and (subscription_headroom(status, now) or 0) >= _RECOVERY_MIN_REMAINING)


async def _quota_runs(session, now: datetime, *, executor: str | None = None, subscriptions=None):
    """Read the same eight-day window without transcripts, workspaces or tool logs."""
    from sqlalchemy import case, select
    from src.memory.models import AgentRun

    limited = AgentRun.failure_class.in_(("quota_exhausted", "rate_limited"))
    statement = select(
        AgentRun.executor_id, AgentRun.model, AgentRun.route_json, AgentRun.started_at, AgentRun.ended_at,
        AgentRun.status, AgentRun.failure_class, AgentRun.quota_scope,
        case((limited, AgentRun.error)).label("error"),
        case((limited, AgentRun.result["quota_reset_at"].as_string())).label("quota_reset_at"),
        case((limited, AgentRun.result["diagnostic"].as_string())).label("diagnostic"),
        AgentRun.result["code"].as_string().label("code"),
        case((limited, AgentRun.result["quota_limit_scope"].as_string())).label("quota_limit_scope"),
    ).where(
        AgentRun.job_id.is_not(None), AgentRun.ended_at >= (now - timedelta(days=8)).replace(tzinfo=None),
        AgentRun.executor_id == executor if executor else AgentRun.executor_id.is_not(None),
    )
    if subscriptions is not None:
        statement = statement.where(
            AgentRun.executor_id.in_([*subscriptions, "api_llm"]),
            limited | (AgentRun.status == "succeeded"),
        )
    runs = []
    for row in (await session.execute(statement)).mappings():
        values = dict(row)
        result = {key: values.pop(key) for key in ("code", "quota_reset_at", "diagnostic")}
        if limit_scope := values.pop("quota_limit_scope", None):
            result["quota_limit_scope"] = limit_scope
        runs.append(SimpleNamespace(**values, result=result))
    return runs


async def refresh(config: Any, manager: Any) -> dict[str, QuotaStatus]:
    """Refresh observations in the background; cached() never performs I/O."""
    async with _refresh_lock:
        return await _refresh_all(config, manager)


def _sakana_code_status(config: Any, now: datetime) -> QuotaStatus:
    """A single, non-renewing grant covers all Sakana Code models."""
    from src.services.sakana_code_budget import sakana_code_quota

    try:
        state = sakana_code_quota(config)
        if state.get("available_usd") is None:
            return QuotaStatus("sakana_code", None, None, None, "unknown", None, 0,
                               str(state.get("reason") or "付与枠を確認できません。"),
                               admission_checked_at=now, admissible=False)
        amount = float(state["available_usd"])
        limit = float(state["limit_usd"])
        observed = _utc(datetime.fromisoformat(state["observed_at"]))
        expires = _utc(datetime.fromisoformat(state["expires_at"]))
        valid_until = min(expires, observed + _OBSERVATION_MAX_AGE)
        if not (0 <= amount <= limit and 0 < limit < math.inf and observed <= now < valid_until):
            raise ValueError("invalid grant")
        detail = f"{state.get('reason') or 'Sakana Code'} 残額 USD {amount:.4f} / {limit:.2f}（期限 {expires.isoformat()}）"
        return QuotaStatus(
            "sakana_code", 1 - amount / limit, None, None, "measured", None, 0, detail,
            evidence_valid_until=valid_until,
            observed_at=observed, campaign_ends_at=expires, admission_checked_at=now,
            admissible=state["admissible"] is True and amount > 0, available_credit_usd=amount,
        )
    except (KeyError, ValueError, TypeError, OSError, OverflowError):
        return QuotaStatus("sakana_code", None, None, None, "unknown", None, 0, "付与枠を確認できません。",
                           admission_checked_at=now, admissible=False)


async def _gemini_promo_status(session: Any, config: Any, now: datetime) -> QuotaStatus | None:
    # edition:personal begin free-team
    from src.services.free_team_service import gemini_observation_state
    from src.memory.models import FreeTeamCredentialProfile
    if await session.get(FreeTeamCredentialProfile, "gemini-promo") is None:
        return None
    state = await gemini_observation_state(session, "gemini-promo", config=config)
    return _promo_credit_reading(state, now)
    # edition:personal end free-team
    return None


def _promo_credit_reading(state: dict, now: datetime) -> QuotaStatus:
    admissible = state["status"] == "observed" and state["available_usd"] > 0
    available = float(state["available_usd"]) if admissible else None
    used = sum(float(state.get(key) or 0) for key in (
        "local_used_usd", "local_reserved_usd", "local_cross_route_usd"))
    ratio = used / (used + available) if admissible else None
    def instant(value: Any) -> datetime | None:
        try:
            return _utc(datetime.fromisoformat(value)) if value else None
        except (TypeError, ValueError):
            return None

    observation = state.get("observation") or {}
    ends_at = instant(state.get("next_credit_expiry"))
    # Estimate pace only when the verified evidence gives a common grant
    # period for the available balance. Independent grants have separate clocks.
    buckets = [bucket for bucket in observation.get("buckets", ()) if bucket.get("gemini_api_eligible")]
    starts = {instant(bucket.get("starts_at")) for bucket in buckets}
    start = next(iter(starts)) if len(starts) == 1 else None
    minutes = (int((ends_at - start).total_seconds() / 60)
               if start and ends_at and start < now < ends_at
               and all(instant(bucket.get("expires_at")) == ends_at for bucket in buckets) else None)
    return QuotaStatus("gemini-promo", ratio, None, None, "measured" if admissible else "unknown",
                       None, 0, str(state.get("reason") or ""), admission_checked_at=now,
                       observed_at=instant(observation.get("observed_at")),
                       campaign_ends_at=ends_at, campaign_minutes=minutes,
                       evidence_valid_until=instant(state.get("evidence_valid_until")),
                       admissible=admissible, available_credit_usd=available)


async def publish_promo_credit(state: dict, checked_at: datetime) -> None:
    """Publish committed evidence without repeating a financial DB read after the write."""
    reading = _promo_credit_reading(state, checked_at)
    async with _refresh_lock:
        current = _cache.get("free:gemini-promo")
        if current and current.observed_at and reading.observed_at:
            if current.observed_at > reading.observed_at:
                return
            if (current.observed_at == reading.observed_at and current.admission_checked_at
                    and current.admission_checked_at >= checked_at):
                return
        _cache["free:gemini-promo"] = reading


def _add_families(statuses, usage, runs, now):
    for ident, families in _WINDOW_FAMILIES.items():
        if ident not in statuses:
            continue
        item = usage.get(ident)
        available = {families[window.key] for window in item.windows if window.key in families} if item else set()
        specific = {family: reading for family in available if (reading := _from_usage(item, now, family)) is not None}
        if ident == "antigravity":
            from . import provider_plans
            family_statuses = {}
            for family in ({"gemini"} if provider_plans.is_free_plan(ident) else set(families.values())):
                history = [run for run in runs if _run_id(run) == ident
                           and _antigravity_family(run.model or (run.route_json or {}).get("model") or "") == family]
                family_statuses[family] = _make_status(ident, history, now, specific.get(family), scoped=True)
            statuses[ident] = replace(statuses[ident], model_statuses=family_statuses)
        elif specific:
            statuses[ident] = replace(statuses[ident], model_readings=specific)


async def _refresh_all(config: Any, manager: Any) -> dict[str, QuotaStatus]:
    from . import quota_probe

    global _cache, _refreshed, _last_inputs
    if _refreshed and time.monotonic() - _refreshed < _TTL:
        return cached()
    now = datetime.now(UTC)
    enabled = quota_probe.enabled_scopes(config)
    measured = await asyncio.to_thread(_read_codex, now) if "codex" in enabled else None
    usage = {}
    if _usage_service is not None:
        try:
            ids = [_PROVIDER_IDS.get(ident, ident) for ident in _IDS if ident in enabled and ident not in {
                "cue",
                # edition:personal begin personal-ai
                "muse",
                # edition:personal end personal-ai
            }]
            free_ids = [key for key in _FREE_OBSERVATIONS if key.removesuffix("_free") in enabled]
            # edition:personal begin free-team
            # A historical, explicitly free-only HiAPI campaign remains guarded
            # while the campaign is valid. Ordinary paid HiAPI never checks it.
            from src.services.hiapi_campaign import campaign_available
            if ("hiapi-campaign-daily" in enabled
                    and (setting(config, "agent_jobs.provider_billing", {}) or {}).get("hiapi") != "paid"
                    and campaign_available(config)):
                free_ids.append("hiapi")
            # edition:personal end free-team
            usage = {item.id: item for item in _usage_service.cached_observations_for(ids)}
            billing = effective_billing(config)
            credits = [f"{key}_credit" for key in LIVE_ENDPOINTS if key in enabled and billing.get(key) == "paid"]
            usage.update({item.id: item for item in await _usage_service.observations_for(free_ids + credits)})
        except Exception:
            _log.debug("Provider usage snapshot unavailable", exc_info=True)
    from src.services.sakana_code_budget import refresh_balance
    if "sakana_code" in enabled:
        await asyncio.to_thread(refresh_balance)
    # A browser observation may have completed after the background refresh began.
    now = datetime.now(UTC)
    measured_by_id = {ident: _from_usage(usage.get(_PROVIDER_IDS.get(ident, ident)), now) for ident in _IDS}
    api_codex = measured_by_id["codex"]
    if measured and (api_codex is None or measured.observed_at > api_codex.observed_at):
        measured_by_id["codex"] = measured
    runs = []
    # Keep explicit/background dashboard observations, but never read the
    # promotional wallet on the inference-admission path.
    gemini_promo = _cache.get("free:gemini-promo")
    if manager is not None:
        try:
            async with await manager.get_session() as session:
                runs = await _quota_runs(session, now)
        except Exception:
            _log.warning("Quota run history unavailable", exc_info=True)
    sakana_status = await asyncio.to_thread(_sakana_code_status, config, datetime.now(UTC))
    # Keep actual dedicated-key failures across dashboard refreshes. No
    # per-model readiness, balance, or credential probe is required here.
    gemini_failures = {k: v for k, v in _cache.items() if k.startswith(("free:gemini:", "paid:"))
                       or (k.startswith("rejection:") and v.exhausted_until and v.exhausted_until > now)}
    _cache = {ident: _make_status(ident, runs, now, measured_by_id.get(ident)) for ident in _IDS}
    _cache.update(gemini_failures)
    _cache["sakana_code"] = sakana_status
    _add_families(_cache, usage, runs, now)
    # edition:personal begin personal-ai
    # Sakana Web's two models consume a daily and a weekly limit respectively.
    by_model: dict[str, list[Any]] = {}
    for run in runs:
        if _run_id(run) == "sakana_web":
            model = run.model or (run.route_json or {}).get("model")
            if model:
                by_model.setdefault(model.casefold(), []).append(run)
    if by_model:
        _cache["sakana_web"] = replace(_cache["sakana_web"], model_statuses={
            model: _make_status("sakana_web", history, now, scoped=True)
            for model, history in by_model.items()
        })
    # edition:personal end personal-ai
    _cache.update(_free_statuses(usage, config, now))
    try:
        _cache, _ = quota_probe.reconcile(_cache, runs, usage, now)
    except Exception:
        _log.warning("Subscription snapshot reconciliation failed", exc_info=True)
    # Keep account balances independent of provider refusals and campaign windows.
    for ident in _PAID_API_IDS:
        if ident in LIVE_ENDPOINTS and (credit := usage.get(f"{ident}_credit")):
            _record_balance(credit)
        paid_runs = []
        for run in runs:
            if _run_id(run) != ident:
                continue
            route = run.route_json if isinstance(run.route_json, dict) else {}
            options = route.get("options") if isinstance(route.get("options"), dict) else {}
            if options.get("billing", route.get("billing")) == "free":
                continue
            result = getattr(run, "result", None)
            if isinstance(result, dict) and result.get("code") == "prepaid_credit_unavailable":
                continue  # Historical local preflight rejection, not a provider receipt.
            paid_runs.append(run)
        _cache[ident] = _make_status(ident, paid_runs, now, scoped=True)
    if gemini_promo is not None:
        _cache["free:gemini-promo"] = gemini_promo
    _last_inputs = (config, manager, runs, measured_by_id)
    _refreshed = time.monotonic()
    return cached()
