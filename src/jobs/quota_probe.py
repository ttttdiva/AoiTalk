"""Persist and periodically recheck observed provider quota exhaustion."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path
from datetime import datetime, timezone
import time
import uuid

from filelock import FileLock, Timeout

from src.runtime_paths import HOME_ROOT

PROBE_INTERVAL_SECONDS = 3600
_log = logging.getLogger(__name__)
_lock = asyncio.Lock()
PROBE_PROVIDERS = {"grok"}


def _root() -> Path:
    root = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data")
    if not root.is_absolute():
        root = HOME_ROOT / root
    return root.resolve() / "agent_jobs"


def _read() -> dict:
    try:
        value = json.loads((_root() / "quota_probe.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def probe_state(provider: str) -> dict | None:
    value = _read().get(provider)
    if not isinstance(value, dict):
        return None
    result = {}
    try:
        checked_at = float(value["checked_at"])
        if value.get("state") in ("exhausted", "ok") and math.isfinite(checked_at):
            result.update(checked_at=checked_at, state=value["state"])
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return result or None


def _record_probe(provider: str, state: str, now: float | None = None, *, expected: dict | None = None, invalidate: bool = True) -> bool:
    if state not in ("exhausted", "ok"):
        raise ValueError("invalid probe state")
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / ("quota_probe-" + uuid.uuid4().hex + ".tmp")
    try:
        with FileLock(str(root / "quota_probe.lock"), timeout=5):
            previous = _read()
            if expected is not None and previous.get(provider) != expected:
                return False
            old_state = previous.get(provider, {}).get("state") if isinstance(previous.get(provider), dict) else None
            entry = previous.get(provider)
            entry = entry.copy() if isinstance(entry, dict) else {}
            entry.update(checked_at=time.time() if now is None else now, state=state)
            previous[provider] = entry
            try:
                temporary.write_text(json.dumps(previous), encoding="utf-8")
                os.replace(temporary, root / "quota_probe.json")
            finally:
                temporary.unlink(missing_ok=True)
    except Timeout:
        return False
    # A fresh exhaustion timestamp also extends the routing hold.
    if invalidate and (old_state != state or state == "exhausted"):
        from . import quota_status
        quota_status.invalidate_cache()
    return True


def record_probe(provider: str, state: str, now: float | None = None) -> None:
    if not _record_probe(provider, state, now):
        _log.warning("Quota probe state could not be recorded for %s", provider)


def note_exhausted(provider: str, now: float | None = None) -> None:
    # History bootstrap already runs inside snapshot construction.
    if not _record_probe(provider, "exhausted", now, invalidate=now is None):
        _log.warning("Quota probe state could not be recorded for %s", provider)


def clear_exhausted(provider: str, now: float | None = None) -> None:
    """Clear a provider's exhausted probe state (settings were fixed)."""
    state = probe_state(provider)
    if state and state.get("state") == "exhausted":
        _record_probe(provider, "ok", now)


# Only subscription meters. Cue can send only to an existing conversation.
METERS = frozenset({
    "codex", "claude_code", "grok",
    "antigravity", "mistral", "mistral_vibe", "opencode-go",
})
# edition:personal begin personal-ai
METERS |= {"claude_duet", "grok_bot", "gemini_web"}
# edition:personal end personal-ai


# Different resources can be read by a single provider request. Never use
# these free-pool observations as a statement about the paid balance.
DAILY_METERS = {
    "openai-sol-daily": "openai_free", "openai-luna-daily": "openai_free",
    "openrouter-free-rpd": "openrouter_free",
}
# edition:personal begin free-team
DAILY_METERS.update({"hiapi-campaign-daily": "hiapi", "hiapi-campaign-total": "hiapi"})
# edition:personal end free-team
_MONITORED = METERS.union(DAILY_METERS)


def enabled_scopes(config) -> set[str]:
    """Keep shared meters while at least one route using them is enabled."""
    from . import model_ledger, quota_status as q

    scopes = set()
    for row in model_ledger.DEFAULT_LEDGER:
        ident, model = row.executor, row.route["model"]
        if not model_ledger.route_enabled(config, ident, row.route.get("provider"), model):
            continue
        scopes.add(ident)
        if ident == "claude_code" and (family := q._claude_family(model)):
            scopes.add(f"{ident}:{family}")
        elif ident == "antigravity" and (family := q._antigravity_family(model)):
            scopes.add(f"{ident}:{family}")
        elif row.cost_tier == "free_daily":
            scopes.update(DAILY_METERS.keys() & q.allowance_ids(ident, model, billing="free"))
    return scopes


def _scope(ident, model, error=None, result=None):
    from . import quota_status as q
    if ident == "claude_code" and q.model_specific_limit(ident, model, error, result):
        return f"{ident}:{q._claude_family(model)}"
    if ident == "antigravity":
        family = q._antigravity_family(model or "")
        return f"{ident}:{family}" if family else None
    return ident


def _signals(runs, statuses, now):
    """Return actual observation times, never the time history was scanned."""
    from . import quota_status as q
    failed, succeeded = {}, {}

    def fail(scope, stamp, until=None, required=None, resets=()):
        if scope and stamp and (scope not in failed or stamp > failed[scope][0]):
            failed[scope] = (stamp, until, required, resets)

    for run in runs:
        ident = q._run_id(run)
        if ident not in METERS or not run.ended_at:
            continue
        model = getattr(run, "model", None) or (run.route_json or {}).get("model")
        scope = _scope(ident, model, getattr(run, "error", None), getattr(run, "result", None))
        stamp = q._utc(run.ended_at).timestamp()
        if not scope or stamp > now:
            continue
        if run.status == "succeeded":
            succeeded[scope] = max(stamp, succeeded.get(scope, 0))
            if ident == "claude_code" and (family := q._claude_family(model)):
                key = f"{ident}:{family}"
                succeeded[key] = max(stamp, succeeded.get(key, 0))
        elif run.failure_class == "quota_exhausted":
            reset = q._extract_run_reset_at(run)
            fail(scope, stamp, reset.timestamp() if reset else None)
    for ident in _MONITORED:
        status = statuses.get(ident)
        if not status:
            continue
        parts = [(ident, status)] if ident != "antigravity" else []
        parts.extend((f"{ident}:{k}", v) for k, v in status.model_statuses.items())
        parts.extend((f"{ident}:{k}", v) for k, v in status.model_readings.items())
        for scope, value in parts:
            if not value.observed_at or getattr(value, "source", "measured") != "measured":
                continue
            until = value.exhausted_until
            depleted = [w for w in value.windows if w.used_ratio >= 1]
            if depleted or value.used_ratio == 1 or value.short_window_remaining_ratio == 0:
                required = "short" if value.short_window_remaining_ratio == 0 else value.window_minutes
                if depleted:
                    # A positive reading for just one of several depleted windows cannot restore the account.
                    required = sorted({w.minutes for w in depleted if w.minutes})
                    # Check each reset, but admission waits for the last depleted window.
                    until = max((w.resets_at for w in depleted if w.resets_at), default=until)
                fail(scope, value.observed_at.timestamp(), until.timestamp() if until else None, required,
                     tuple(w.resets_at.timestamp() for w in depleted if w.resets_at))
            elif (scope in DAILY_METERS and value.used_ratio is not None and 0 <= value.used_ratio < 1
                  and q._fresh(value, datetime.fromtimestamp(now, timezone.utc))):
                succeeded[scope] = value.observed_at.timestamp()
    for ident, (stamp, until) in tuple(q._observed_exhausted_until.items()):
        if ident.partition(":")[0] in _MONITORED and until.timestamp() > now:
            fail(ident, stamp.timestamp(), until.timestamp())
    grok = probe_state("grok") or {}
    if grok.get("state") == "exhausted":
        fail("grok", grok["checked_at"])
    elif grok.get("state") == "ok":
        succeeded["grok"] = max(succeeded.get("grok", 0), grok["checked_at"])
    return failed, succeeded


def _interval(row, last):
    # A failed reset check must not consume the next hourly slot.
    reset = _next_reset(row, 0)
    return 60 if reset and reset <= last else PROBE_INTERVAL_SECONDS


def _next_reset(row, last):
    candidates = [row.get("until")]
    if isinstance(row.get("resets"), list):
        candidates.extend(row["resets"])
    return min((t for t in candidates if type(t) in (int, float) and last < t < 253402300800), default=None)


def _update(failed, succeeded, now, *, claim=()):
    """Reserve before I/O. A crash, timeout or unknown reply keeps the original evidence."""
    root = _root()
    path = root / "subscription_checks.json"
    if not failed and not path.exists():
        return {}, set()
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / "quota_probe.lock"), timeout=2):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {}
        except ValueError:
            _log.warning("Unreadable subscription checks; rebuilding from quota history")
            state = {}
        if not isinstance(state, dict):
            state = {}
        state = {key: row for key, row in state.items()
                 if (key.partition(":")[0] in _MONITORED or key.startswith("rejection:"))
                 and isinstance(row, dict) and "failed" in row
                 and all(type(row.get(field)) in (float, int) and 0 <= row[field] < 253402300800
                         for field in ("failed", "attempt", "ok", "until")
                         if field in row and (field != "until" or row[field] is not None))}
        from . import provider_plans
        before = dict(state)
        boundaries = {key: provider_plans.changed_at(key) for key in ("antigravity", "gemini_web")}
        free_agy = provider_plans.is_free_plan("antigravity")
        due = set()
        for scope in set(failed) | set(state):
            ident = scope.split(":")[0]
            if ident == "rejection":
                # An unmetered route has a cooldown only, never a probe or a recovery receipt.
                stamp, until, _, _ = failed.get(scope, (0, None, None, ()))
                prior = state.get(scope, {}).get("until") or 0
                if until and until > max(now, prior):
                    state[scope] = {"failed": stamp, "until": until}
                elif prior <= now:
                    state.pop(scope, None)
                continue
            if ident not in _MONITORED:
                continue
            if free_agy and scope == "antigravity:3p":
                state.pop(scope, None)
                continue
            boundary = boundaries.get(ident, 0)
            if state.get(scope, {}).get("failed", 0) < boundary:
                state.pop(scope, None)
            row = dict(state.get(scope, {}))
            stamp, until, required, resets = failed.get(scope, (0, None, None, ()))
            if not row and stamp < boundary:
                continue
            if (row.get("failed", 0) < stamp <= now or
                    (stamp and stamp == row.get("failed") and until and until > (row.get("until") or 0))):
                if row.get("failed", 0) >= row.get("ok", 0):
                    prior = row.get("required")
                    # An incomplete reading cannot erase a still-future reset of another window.
                    missing = isinstance(prior, list) and isinstance(required, list) and set(prior) - set(required)
                    if (not until or missing) and (row.get("until") or 0) > stamp:
                        until = max(until or 0, row["until"])
                        resets = (*resets, *row.get("resets", ()))
                    if isinstance(prior, list) and isinstance(required, list):
                        required = sorted(set(prior) | set(required))
                    elif required is None:
                        required = prior
                row.update(failed=stamp, until=until, required=required, resets=sorted(set(resets)))
            ok = succeeded.get(scope, 0)
            if row.get("failed", 0) < ok <= now and ok > row.get("ok", 0):
                row["ok"] = ok
            if row.get("failed", 0) >= row.get("ok", 0) and scope in claim:
                last = max((v.get("attempt", 0) for k, v in state.items() if k.partition(":")[0] == ident), default=0)
                reset = _next_reset(row, last)
                if ident in due or now - last >= _interval(row, last) or (reset and reset <= now):
                    row["attempt"] = now
                    due.add(ident)
            if row:
                state[scope] = row
        if before != state:
            temporary = root / ("checks-" + uuid.uuid4().hex + ".tmp")
            try:
                temporary.write_text(json.dumps(state), encoding="utf-8")
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return state, due


def _positive(reading):
    return (reading and reading.used_ratio < 1 and not reading.exhausted_until
            and all(w.used_ratio < 1 for w in reading.windows)
            and (reading.short_window_remaining_ratio is None or reading.short_window_remaining_ratio > 0))


def _evidence(state, usage, now):
    from . import quota_status as q
    result = {}
    for scope, row in state.items():
        if row.get("ok", 0) > row["failed"]:
            continue
        ident, _, family = scope.partition(":")
        if ident in DAILY_METERS or ident == "rejection":
            # _signals reads individual normalized pools, never an aggregate.
            continue
        item = usage.get(q._PROVIDER_IDS.get(ident, ident))
        if ident in {"mistral", "mistral_vibe"} and item is not None:
            # The included balance can be explicit even when the plan does
            # not disclose its total. Do not invent a utilization percentage.
            pool = "api-monthly" if ident == "mistral" else "vibe-monthly"
            if item.status != "ok" or len(item.windows) != 1:
                continue
            window = item.windows[0]
            try:
                observed = datetime.fromisoformat(item.observed_at)
                if (window.key == pool and window.unit == "usd" and window.remaining is not None
                        and math.isfinite(window.remaining) and window.remaining > 0
                        and (window.used_percent is None or 0 <= window.used_percent < 100)
                        and (window.limit is None or window.remaining <= window.limit)
                        and (not window.resets_at or datetime.fromisoformat(window.resets_at) > now)
                        and observed.tzinfo and row["failed"] < observed.timestamp() <= now.timestamp()
                        and now - observed <= q._OBSERVATION_MAX_AGE):
                    result[scope] = observed.timestamp()
            except (TypeError, ValueError, OverflowError):
                pass
            continue
        reading = q._from_usage(item, now, family or None)
        if not _positive(reading) or reading.observed_at.timestamp() <= row["failed"]:
            continue
        required = row.get("required")
        if required == "short" and reading.short_window_remaining_ratio is None and reading.window_minutes != 300:
            continue
        if isinstance(required, int) and required != reading.window_minutes:
            continue
        if isinstance(required, list) and not set(required).issubset({w.minutes for w in reading.windows}):
            continue
        if family and ident == "claude_code" and not _positive(q._from_usage(item, now)):
            continue
        result[scope] = reading.observed_at.timestamp()
    return result


def pending() -> set[str]:
    """The allowances that are used up as far as anyone knows."""
    try:
        state = json.loads((_root() / "subscription_checks.json").read_text(encoding="utf-8"))
        return {scope for scope, row in state.items() if scope.partition(":")[0] in _MONITORED
                and row.get("ok", 0) <= row["failed"]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return set()


def reconcile(statuses, runs, usage, now, *, claim=()):
    """Merge only quota evidence. Never edit owner priorities, pauses, or Job state."""
    from dataclasses import replace
    from . import quota_status as q, routing
    stamp = now.timestamp()
    failed, succeeded = _signals(runs, statuses, stamp)
    state, due = _update(failed, succeeded, stamp, claim=claim)
    evidence = _evidence(state, usage, now)
    if evidence:
        state, _ = _update({}, evidence, stamp)
    updated = dict(statuses)
    for scope, row in state.items():
        ident, _, family = scope.partition(":")
        if ident == "rejection":
            deadline = datetime.fromtimestamp(row["until"], timezone.utc)
            prior = updated.get(scope)
            if not prior or not prior.exhausted_until or prior.exhausted_until < deadline:
                updated[scope] = q.QuotaStatus(family, None, deadline, None, "unknown", deadline, 0,
                                               q.format_rest_until(deadline),
                                               observed_at=datetime.fromtimestamp(row["failed"], timezone.utc))
            continue
        parent = updated.get(ident)
        if parent is None:
            parent = q.QuotaStatus(ident, None, None, None, "unknown", None, 0, "")
        if family and ident == "antigravity" and family not in parent.model_statuses:
            parent = replace(parent, model_statuses={**parent.model_statuses, family:
                q.QuotaStatus(ident, None, None, None, "unknown", None, 0, "")})
        status = parent.model_statuses.get(family) if family else parent
        recovered = row["failed"] < row.get("ok", 0) <= stamp
        deadline = datetime.fromtimestamp(row["until"], timezone.utc) if row.get("until") else None
        last = max((v.get("attempt", 0) for k, v in state.items() if k.partition(":")[0] == ident), default=0)
        next_check = max(stamp, last + _interval(row, last))
        if reset := _next_reset(row, last):
            next_check = min(next_check, max(stamp, reset))
        check = datetime.fromtimestamp(next_check, timezone.utc)
        if family and ident == "claude_code":
            readings = parent.model_readings.copy()
            reading = readings.get(family)
            if not recovered:
                if not reading:
                    reading = q.QuotaReading(1, deadline, None, deadline, datetime.fromtimestamp(row["failed"], timezone.utc))
                readings[family] = replace(reading, recovery_pending=True, next_check_at=check,
                                           exhausted_until=deadline or reading.exhausted_until)
            elif reading and (reading.recovery_pending or reading.observed_at.timestamp() < row["ok"]):
                readings.pop(family)
            updated[ident] = replace(parent, model_readings=readings)
            continue
        if not status:
            continue
        if recovered:
            ok = datetime.fromtimestamp(row["ok"], timezone.utc)
            observed = q._observed_exhausted_until.get(scope)
            if observed and observed[0] < ok:
                q.clear_observed_exhausted_until(scope)
            if status.observed_at and status.observed_at >= ok and status.exhausted_until:
                continue
            if ident == "grok":
                prior = probe_state("grok")
                if prior and prior.get("state") == "exhausted" and prior["checked_at"] < row["ok"]:
                    _record_probe("grok", "ok", row["ok"], expected=prior, invalidate=False)
            if status.observed_at and status.observed_at < ok and (status.used_ratio == 1 or status.short_window_remaining_ratio == 0):
                status = replace(status, used_ratio=None, short_window_remaining_ratio=None, source="unknown", windows=())
            status = replace(status, exhausted_until=None, probe=False, probe_recovered_at=ok,
                             recovery_pending=False, next_check_at=None,
                             detail="利用枠の復旧を確認しました。" if status.exhausted_until else status.detail)
        else:
            # The newest confirmed failure wins, even for a shortened deadline.
            if deadline and (not status.observed_at or status.observed_at.timestamp() <= row["failed"]
                             or not status.exhausted_until):
                status = replace(status, exhausted_until=deadline)
            detail = (q.format_rest_until(status.exhausted_until)
                      if status.exhausted_until and status.exhausted_until > now
                      else "利用枠の回復を確認中です。")
            status = replace(status, recovery_pending=True, next_check_at=check, probe_recovered_at=None,
                             recovery_windows=row.get("required"),
                             recovery_failed_at=datetime.fromtimestamp(row["failed"], timezone.utc),
                             detail=detail)
        if family:
            status = replace(parent, model_statuses={**parent.model_statuses, family: status})
        updated[ident] = status
    if evidence:
        routing.invalidate_route_history()
    pending = {k.partition(":")[0] for k, v in state.items() if v.get("ok", 0) <= v["failed"]}
    from src.services.automation_platform import quota_changed; quota_changed(updated)  # noqa: E702
    return updated, due & pending


async def _go_usage(config):
    import httpx
    from src.llm import opencode_go as go
    if not go.available(config):
        return None
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        response = await client.get(go.USAGE_URL, headers={
            "Authorization": f"Bearer {go.configured_key(config)}", "User-Agent": go.USER_AGENT,
        })
        response.raise_for_status()
        meters = go.validate_usage(response.json())
    return {"id": "opencode-go", "status": "ok", "observed_at": datetime.now(timezone.utc).isoformat(),
            "windows": [{"key": key, "used_percent": 100 if value["status"] == "rate-limited" else value["percent"]}
                        for key, value in meters.items()]}


async def _read_meter(ident, config, service):
    from . import quota_status as q
    key = q._PROVIDER_IDS.get(ident, ident)
    try:
        if ident == "opencode-go":
            return await asyncio.wait_for(_go_usage(config), 15)
        if hasattr(service, "check_allowance"):
            return await asyncio.wait_for(service.check_allowance(key), 45)
        values = await asyncio.wait_for(service.observations_for([key]), 45)
        return next((item for item in values if item.id == key), None)
    except Exception as exc:
        _log.warning("Subscription check failed for %s (%s)", ident, type(exc).__name__)
        return None


async def run_due(open_session, config, *, clock=lambda: datetime.now(timezone.utc)) -> None:
    """Read the meters of what is used up: at each reset, and once an hour before it."""
    from . import quota_status as q
    from src.features import Features
    if _lock.locked() or q._usage_service is None or Features.is_enterprise():
        return
    async with _lock:
        now = q._utc(clock())
        async with open_session() as session:
            runs = await q._quota_runs(session, now, subscriptions=METERS)
        async with q._refresh_lock:
            q._cache, due = reconcile(q.cached(), runs, {}, now, claim=enabled_scopes(config))
        if not due:
            return
        # Do not block dispatch or hold a database transaction across provider calls.
        keys = sorted({DAILY_METERS.get(key, key) for key in due})
        # edition:personal begin free-team
        if "hiapi" in keys:
            from src.services.hiapi_campaign import campaign_available
            if ((q.setting(config, "agent_jobs.provider_billing", {}) or {}).get("hiapi") == "paid"
                    or not campaign_available(config)):
                keys.remove("hiapi")
        # edition:personal end free-team
        values = await asyncio.gather(*(_read_meter(key, config, q._usage_service) for key in keys))
        usage = {q._PROVIDER_IDS.get(k, k): v for k, v in zip(keys, values) if v is not None}
        if not usage:
            return
        async with q._refresh_lock:
            now = q._utc(clock())
            async with open_session() as session:
                runs = await q._quota_runs(session, now, subscriptions=METERS)
            fresh = q._free_statuses(usage, config, now) if due.intersection(DAILY_METERS) else {}
            for ident in keys:
                if ident not in METERS:
                    continue
                value = usage.get(q._PROVIDER_IDS.get(ident, ident))
                measured = q._from_usage(value, now)
                prior = q.cached().get(ident)
                if not measured and (ident != "antigravity" or not any(
                        q._from_usage(value, now, family) for family in ("gemini", "3p"))):
                    continue
                if measured and prior and prior.observed_at and prior.observed_at > measured.observed_at:
                    continue
                fresh[ident] = q._make_status(ident, runs, now, measured)
            q._add_families(fresh, usage, runs, now)
            q._cache, _ = reconcile({**q.cached(), **fresh}, runs, usage, now)
