"""Recent per-route response latency memory and desk speed-based reordering.

Tracks recent single-request latencies in memory per (provider, model) and moves
measured fast routes ahead of measured slow routes within the desk quality band.
A route that just refused a request goes behind all others until it takes requests again.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import logging
import math
from statistics import median
import time
from typing import Any

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 86400.0  # Cards measure the routes all day. The newest few tell how fast one is now.
MAX_SAMPLES = 10
SLOW_MEDIAN = 10.0
SLOW_SINGLE = 30.0
FAST_MEDIAN = 10.0
SLOW_FAILURE = 10.0
SCORE_DROP = 10

_samples: dict[tuple[str, str], deque[tuple[float, float]]] = {}
_resting: dict[tuple[str, str], float] = {}
_last_logged: str | None = None
_seeded = False
_seed_tasks: set[asyncio.Task[Any]] = set()


def route_key(provider: str | None, model: str | None) -> tuple[str, str] | None:
    """Normalize a route's (provider, model) key to match token_usage rows."""
    if not provider or not model:
        return None
    name = str(provider).strip().lower()
    # edition:personal begin free-team
    if name == "routing-profile":
        name = "gemini"
    # edition:personal end free-team
    wire = str(model).strip().removeprefix("models/")
    return (name, wire) if name and wire else None


def _prune(bucket: deque[tuple[float, float]], now: float) -> None:
    cutoff = now - WINDOW_SECONDS
    while bucket and bucket[0][0] < cutoff:
        bucket.popleft()


def record(provider: str | None, model: str | None, seconds: float, *, at: float | None = None) -> None:
    """Record one measured request duration for a route."""
    key = route_key(provider, model)
    if key is None or isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        return
    value = float(seconds)
    if not math.isfinite(value) or value < 0:
        return
    ts = time.time() if at is None else float(at)
    bucket = _samples.setdefault(key, deque(maxlen=MAX_SAMPLES))
    _prune(bucket, ts)
    bucket.append((ts, value))


def rest(provider: str | None, model: str | None, seconds: float) -> None:
    """The route takes no request for this long."""
    if (key := route_key(provider, model)) is not None:
        _resting[key] = max(_resting.get(key, 0.0), time.time() + seconds)


def rested(provider: str | None, model: str | None) -> None:
    """The route has just answered, so it takes requests now."""
    _resting.pop(route_key(provider, model) or ("", ""), None)


def rests_until(provider: str | None, model: str | None) -> float:
    """When the route takes requests again (epoch seconds), or a time gone by."""
    return _resting.get(route_key(provider, model) or ("", ""), 0.0)


def resting(provider: str | None, model: str | None) -> bool:
    return rests_until(provider, model) > time.time()


def summary(provider: str | None, model: str | None, *, now: float | None = None) -> tuple[float, int] | None:
    """Return (median_seconds, sample_count) within the recent window, or None."""
    key = route_key(provider, model)
    if key is None:
        return None
    bucket = _samples.get(key)
    if not bucket:
        return None
    current = time.time() if now is None else float(now)
    cutoff = current - WINDOW_SECONDS
    values = [sec for ts, sec in bucket if ts >= cutoff]
    if not values:
        return None
    return float(median(values)), len(values)


def clear() -> None:
    """Clear all recorded latency samples and startup seed state (for tests)."""
    global _last_logged, _seeded
    _samples.clear()
    _resting.clear()
    _last_logged = None
    _seeded = False


def _is_slow(stat: tuple[float, int] | None) -> bool:
    if stat is None:
        return False
    med, count = stat
    return (count >= 2 and med > SLOW_MEDIAN) or (count == 1 and med >= SLOW_SINGLE)


def _is_fast(stat: tuple[float, int] | None, slow_median: float) -> bool:
    if stat is None:
        return False
    med, count = stat
    return count >= 1 and med <= FAST_MEDIAN and med <= slow_median / 2.0


def _score_of(route: Mapping[str, Any], scores: Mapping[int, float] | None) -> float | None:
    if scores is not None and id(route) in scores:
        raw = scores[id(route)]
    else:
        raw = route.get("score")
        if raw is None and isinstance(route.get("ledger"), Mapping):
            raw = route["ledger"].get("score")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)):
        return float(raw)
    return None


def _label(route: Mapping[str, Any]) -> str:
    key = route_key(route.get("provider"), route.get("model"))
    return f"{key[0]}/{key[1]}" if key else f"{route.get('provider')}/{route.get('model')}"


def _plan_by_speed(
    routes: Sequence[Mapping[str, Any]],
    minimum: int = 0,
    *,
    scores: Mapping[int, float] | None = None,
    stats: Mapping[tuple[str, str], tuple[float, int]] | None = None,
    now: float | None = None,
) -> tuple[tuple[Mapping[str, Any], ...], list[str]]:
    def stat_of(route: Mapping[str, Any]) -> tuple[float, int] | None:
        key = route_key(route.get("provider"), route.get("model"))
        if key is None:
            return None
        if stats is not None:
            return stats.get(key)
        return summary(route.get("provider"), route.get("model"), now=now)

    ordered = list(routes)
    notes: list[str] = []
    seen: set[int] = set()
    i = 0
    while i < len(ordered):
        slow = ordered[i]
        if id(slow) in seen:
            i += 1
            continue
        seen.add(id(slow))
        slow_stat = stat_of(slow)
        slow_score = _score_of(slow, scores)
        if not _is_slow(slow_stat) or slow_score is None:
            i += 1
            continue
        assert slow_stat is not None
        floor = max(float(minimum), slow_score - SCORE_DROP)
        promoted: list[tuple[Mapping[str, Any], float]] = []
        for route in ordered[i + 1 :]:
            fast_stat = stat_of(route)
            if not _is_fast(fast_stat, slow_stat[0]):
                continue
            fast_score = _score_of(route, scores)
            if fast_score is None or fast_score < floor:
                continue
            assert fast_stat is not None
            promoted.append((route, fast_stat[0]))
        if not promoted:
            i += 1
            continue
        moved_routes = [route for route, _ in promoted]
        moved_ids = {id(route) for route in moved_routes}
        tail = [route for route in ordered[i + 1 :] if id(route) not in moved_ids]
        ordered = ordered[:i] + moved_routes + [slow] + tail
        ahead = ", ".join(f"{_label(route)} ({med:.1f}s)" for route, med in promoted)
        notes.append(f"{_label(slow)} ({slow_stat[0]:.1f}s) moved behind {ahead}")
        i += len(moved_routes) + 1
    return tuple(ordered), notes


def reorder_desk(
    routes: Sequence[Mapping[str, Any]],
    minimum: int = 0,
    *,
    scores: Mapping[int, float] | None = None,
    stats: Mapping[tuple[str, str], tuple[float, int]] | None = None,
    now: float | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Reorder desk routes by speed and log once whenever the active reorder changes."""
    global _last_logged
    ordered, notes = _plan_by_speed(routes, minimum, scores=scores, stats=stats, now=now)
    if notes:
        text = "; ".join(notes)
        if text != _last_logged:
            _last_logged = text
            logger.info("aoidots desk speed reorder: %s", text)
    else:
        _last_logged = None
    return tuple(sorted(ordered, key=lambda route: resting(route.get("provider"), route.get("model"))))


async def seed_from_db(db_manager: Any, *, now: float | None = None) -> int:
    """Seed recent latencies from token_usage once at startup without failing boot."""
    if db_manager is None:
        return 0
    try:
        from sqlalchemy import and_, or_, select
        from src.models.ecc_models import TokenUsage

        current = time.time() if now is None else float(now)
        cutoff = datetime.fromtimestamp(current - WINDOW_SECONDS, tz=timezone.utc).replace(tzinfo=None)
        stmt = (
            select(TokenUsage.provider, TokenUsage.model, TokenUsage.latency_ms, TokenUsage.created_at)
            .where(
                TokenUsage.created_at >= cutoff,
                TokenUsage.latency_ms > 0,
                or_(
                    TokenUsage.request_type == "aoidots",
                    and_(TokenUsage.provider == "gemini", TokenUsage.request_type == "chat"),
                ),
            )
            .order_by(TokenUsage.created_at.asc())
        )
        session = await db_manager.get_session()
        async with session:
            rows = (await session.execute(stmt)).all()
            # edition:personal begin free-team
            from src.memory.models import AgentRun
            from src.memory.models.free_team import FreeTeamCandidateModel as Candidate

            # A CLI has no row per request. Its turns of a conversation are runs.
            turns = (await session.execute(select(
                AgentRun.provider, AgentRun.model, AgentRun.started_at, AgentRun.ended_at, AgentRun.run_metadata).where(
                    AgentRun.started_at >= cutoff, AgentRun.ended_at.is_not(None), AgentRun.run_type == "job_attempt",
                    AgentRun.status == "succeeded").order_by(AgentRun.started_at))).all()
            for provider, model, began, ended, about in turns:
                if requests := (about or {}).get("requests"):
                    record(provider, model, (ended - began).total_seconds() / requests, at=began.replace(tzinfo=timezone.utc).timestamp())

            # What was used up before the restart is still used up.
            known = datetime.fromtimestamp(current, tz=timezone.utc).replace(tzinfo=None)
            for model, until in (await session.execute(select(Candidate.model, Candidate.cooldown_until).where(
                    Candidate.credential_profile_id == "gemini-free", Candidate.cooldown_until > known))).all():
                rest("gemini", model, (until - known).total_seconds())
            # edition:personal end free-team
        loaded = 0
        for provider, model, latency_ms, created_at in rows:
            if not latency_ms or latency_ms <= 0:
                continue
            if isinstance(created_at, datetime):
                ts = (created_at.replace(tzinfo=timezone.utc) if created_at.tzinfo is None else created_at).timestamp()
            else:
                ts = current
            if current - ts > WINDOW_SECONDS:
                continue
            record(provider, model, float(latency_ms) / 1000.0, at=ts)
            loaded += 1
        return loaded
    except Exception:
        logger.debug("aoidots speed seed failed", exc_info=True)
        return 0


def start_seed(db_manager: Any) -> None:
    """Schedule the one-time startup seed in the background without delaying startup."""
    global _seeded
    if _seeded or db_manager is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _seeded = True
    task = loop.create_task(seed_from_db(db_manager))
    _seed_tasks.add(task)
    task.add_done_callback(_seed_tasks.discard)
