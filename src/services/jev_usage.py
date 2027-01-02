"""Jev usage accounting and monthly campaign-credit admission.

The owner confirmed Jev grants a free campaign credit of USD 5 a month.
Requests run inside that credit only; once the recorded spend reaches it,
admission closes instead of falling through to paid metered billing.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping

logger = logging.getLogger(__name__)
PROVIDER = "jev"
MONTHLY_CREDIT_USD = Decimal("5")
# Official Jev list price (config/pricing_catalog.json): input only.
INPUT_USD_PER_MILLION_TOKENS = Decimal("0.042")
_USAGE_TASKS: set[asyncio.Task] = set()


def _default_session_factory() -> Any:
    """Session factory of the already-running app DB, never a new database."""
    try:
        from ..memory import database

        manager = getattr(database, "_db_manager", None)
        return manager.get_session if manager is not None else None
    except Exception:
        return None


async def credit_admission(*, now: datetime | None = None, session_factory: Any = None) -> bool:
    """True while this month's free Jev credit still covers recorded spend.

    Spend is the AoiTalk recorded Jev cost since the UTC month start. When no
    usage ledger is reachable the confirmed grant still admits requests
    (per-request cost is a small fraction of a cent at the official rate); a
    reachable ledger that shows the credit exhausted closes admission.
    """
    current = now or datetime.now(timezone.utc)
    since = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    remaining = MONTHLY_CREDIT_USD
    factory = session_factory if session_factory is not None else _default_session_factory()
    if factory is not None:
        local = await local_usage(factory, since=since)
        if local is not None and local.get("spend_usd") is not None:
            remaining -= local["spend_usd"]
    return remaining > 0


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


async def _record_usage(**kwargs: Any) -> None:
    try:
        from .token_tracking_service import get_token_tracking_service

        saved = await get_token_tracking_service().record_usage(**kwargs)
        if saved is None:
            logger.warning("Jev usage observation was not persisted")
    except Exception as exc:
        # Never log request/response content or credentials.
        logger.warning("Jev usage persistence failed: %s", type(exc).__name__)


def schedule_usage(raw: Any, *, requested_model: str, purpose: str) -> None:
    """Record only actual successful-response usage, once, without blocking decisions."""
    if not isinstance(raw, Mapping):
        return
    usage = raw.get("usage")
    resolved = raw.get("model")
    if not isinstance(resolved, str) or re.fullmatch(r"jev-[\w.\-]{1,72}", resolved) is None:
        return
    if not isinstance(usage, Mapping):
        return
    counts = [usage.get(key) for key in ("input_tokens", "output_tokens")]
    if any(type(n) is not int or not 0 <= n <= 10000000 for n in counts):
        return
    coroutine = None
    try:
        from .turn_context import get_turn_context
        from .agent_run_service import get_current_agent_run_id

        turn = get_turn_context()
        coroutine = _record_usage(
            provider=PROVIDER,
            model=requested_model,
            requested_model=requested_model,
            resolved_model=resolved,
            input_tokens=counts[0],
            output_tokens=counts[1],
            request_type=f"jev_{purpose}",
            agent_name=f"Jev/{purpose}",
            metrics_source="jev.usage",
            session_id=_uuid(turn.session_id),
            project_id=_uuid(turn.project_id),
            user_id=turn.user_id,
            agent_run_id=get_current_agent_run_id(),
            # Never attribute a Jev decision to the parent's LLM quota reservation.
            billing_scope_id="jev",
        )
        task = asyncio.create_task(coroutine)
        _USAGE_TASKS.add(task)
        task.add_done_callback(_USAGE_TASKS.discard)
    except Exception as exc:
        if coroutine is not None:
            coroutine.close()
        logger.warning("Could not schedule Jev usage: %s", type(exc).__name__)


async def local_usage(session_factory: Any, *, since: datetime | None = None) -> dict[str, Any] | None:
    """Only AoiTalk-recorded usage; missing or unpriced evidence is not a zero balance."""
    if session_factory is None:
        return None
    try:
        import inspect
        from sqlalchemy import case, func, select
        from ..models.ecc_models import TokenUsage

        query = select(
            func.count(TokenUsage.id),
            func.coalesce(func.sum(TokenUsage.input_tokens), 0),
            func.coalesce(func.sum(TokenUsage.output_tokens), 0),
            func.coalesce(func.sum(TokenUsage.list_total_cost), 0),
            func.coalesce(func.sum(case(
                (TokenUsage.pricing_status != "priced", 1),
                (TokenUsage.pricing_status.is_(None), 1),
                (TokenUsage.list_total_cost.is_(None), 1),
                else_=0,
            )), 0),
        ).where(TokenUsage.provider == PROVIDER)
        if since is not None:
            query = query.where(TokenUsage.created_at > since.astimezone(timezone.utc).replace(tzinfo=None))
        session = session_factory()
        if inspect.isawaitable(session):
            session = await session
        async with session:
            count, input_tokens, output_tokens, cost, unpriced = (await session.execute(query)).one()
        return {
            "requests": int(count),
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "spend_usd": None if unpriced else Decimal(str(cost)),
        }
    except Exception as exc:
        logger.warning("Jev local usage observation failed: %s", type(exc).__name__)
        return None
