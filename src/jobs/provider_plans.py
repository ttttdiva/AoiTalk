"""Persist and query observed provider contract plans (free vs paid)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time
import uuid

from filelock import FileLock, Timeout

from src.runtime_paths import HOME_ROOT

_log = logging.getLogger(__name__)
_VALID_PLANS = frozenset({"free", "paid"})
_FREE_MODELS = {
    "antigravity": {"gemini-helium-high", "gemini-4-hydrogen-high"},
    "gemini_web": {"gemini-helium-high"},
}
_CACHE_TTL_SECONDS = 5.0
_cache: tuple[Path, float, dict] | None = None


def _normalize_provider(provider: str | None) -> str:
    key = str(provider or "").strip().lower().replace("-", "_")
    return "antigravity" if key == "antigravity_cli" else key


def _root() -> Path:
    root = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data")
    if not root.is_absolute():
        root = HOME_ROOT / root
    return root.resolve() / "agent_jobs"


def clear_cache() -> None:
    global _cache
    _cache = None


def _read_all() -> dict[str, dict]:
    global _cache
    root = _root()
    now = time.monotonic()
    cached = _cache
    if cached and cached[0] == root and now - cached[1] < _CACHE_TTL_SECONDS:
        return cached[2]
    try:
        raw = json.loads((root / "provider_plans.json").read_text(encoding="utf-8"))
        data = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, TypeError):
        data = {}
    _cache = root, now, data
    return data


def plan_entry(provider: str | None) -> dict | None:
    ident = _normalize_provider(provider)
    entry = _read_all().get(ident) if ident else None
    return dict(entry) if isinstance(entry, dict) else None


def get_plan(provider: str | None) -> str | None:
    plan = (plan_entry(provider) or {}).get("plan")
    return plan if isinstance(plan, str) and plan in _VALID_PLANS else None


def is_free_plan(provider: str | None) -> bool:
    return get_plan(provider) == "free"


def changed_at(provider: str) -> float:
    """Contract boundary, not the most recent refresh of the same plan."""
    if provider not in _FREE_MODELS:
        return 0.0
    value = (plan_entry(provider) or {}).get("changed_at_ts")
    return value if type(value) in (int, float) and 0 < value < 253402300800 else 0.0


def record_plan(
    provider: str,
    plan: str,
    *,
    source: str = "",
    observed_at: datetime | None = None,
    models: list[str] | None = None,
) -> bool:
    """Persist a plan, ignoring stale readings from before a contract change."""
    ident = _normalize_provider(provider)
    normalized_plan = str(plan or "").strip().lower()
    if not ident or normalized_plan not in _VALID_PLANS:
        raise ValueError(f"invalid provider plan: {provider}={plan!r}")
    when = observed_at or datetime.now(timezone.utc)
    when = when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)
    stamp = when.timestamp()
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / "provider_plans.json"
    temporary = root / f"provider_plans-{uuid.uuid4().hex}.tmp"
    try:
        with FileLock(str(root / "provider_plans.lock"), timeout=5):
            try:
                current = json.loads(target.read_text(encoding="utf-8"))
                if not isinstance(current, dict):
                    return False
            except FileNotFoundError:
                current = {}
            except (OSError, ValueError):
                _log.warning("Cannot read provider plans; leaving existing observations intact")
                return False
            prev = current.get(ident)
            prev = prev if isinstance(prev, dict) else {}
            prev_at = prev.get("observed_at_ts")
            if isinstance(prev_at, (int, float)) and stamp < prev_at:
                return False
            changed = prev.get("plan") in ("free", "paid") and prev["plan"] != normalized_plan
            entry = {} if changed else dict(prev)
            entry.update(plan=normalized_plan, source=source, observed_at=when.isoformat(), observed_at_ts=stamp)
            if changed:
                entry["changed_at_ts"] = stamp
            if models is not None and ident == "antigravity":
                entry["models"] = sorted(set(models))
            current[ident] = entry
            try:
                temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
    except Timeout:
        _log.warning("Provider plan lock timed out for %s", ident)
        return False
    clear_cache()
    if changed and ident in _FREE_MODELS:
        from . import quota_status, quota_probe, routing

        quota_status.invalidate_cache(ident, before=stamp)
        routing.invalidate_route_history()
        # Reconciliation reapplies the persisted boundary even after a crash.
        try:
            quota_probe._update({}, {}, stamp)
        except (OSError, Timeout):
            _log.warning("Deferred quota cleanup for %s", ident)
    return True


def effective_cost_tier(executor: str, cost_tier: str) -> str:
    """Treat a subscription executor on an observed free plan as renewable free."""
    if cost_tier == "subscription" and is_free_plan(executor):
        return "free_first"
    return cost_tier


def plan_allows_model(provider: str, model: str | None) -> bool:
    ident = _normalize_provider(provider)
    if ident not in _FREE_MODELS:
        return True
    model_id = str(model or "").strip().lower()
    entry = plan_entry(ident) or {}
    if entry.get("plan") == "free" and model_id not in _FREE_MODELS[ident]:
        return False
    models = entry.get("models")
    return not isinstance(models, list) or model_id in models
