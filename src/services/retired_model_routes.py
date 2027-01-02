"""Remove retired models from the routes saved on Agents.

GPT-6.2 Sol and GPT-6.2 Astra are no longer used. Each active Agent whose
latest revision still names one of them gets one new revision without those
routes; the remaining routes keep their order.
"""
from __future__ import annotations

import inspect
import logging
from typing import Any

from sqlalchemy import func, select

from src.app_config_store import without_retired_routes

logger = logging.getLogger(__name__)
MIGRATION_KEY = "retired-models-62"


async def ensure_retired_model_routes(session_factory: Any) -> list[dict]:
    from src.memory.models import Agent, AgentRevision
    from .agent_identity_service import AgentIdentityService
    from .agent_tool_id_migration import _copy_revision

    session = session_factory()
    if inspect.isawaitable(session):
        session = await session
    created = []
    try:
        latest_version = (select(AgentRevision.agent_id, func.max(AgentRevision.version).label("version"))
                          .group_by(AgentRevision.agent_id).subquery())
        rows = (await session.execute(
            select(AgentRevision, Agent)
            .join(latest_version, (latest_version.c.agent_id == AgentRevision.agent_id)
                  & (latest_version.c.version == AgentRevision.version))
            .join(Agent, Agent.id == AgentRevision.agent_id)
            .where(Agent.state.not_in(("retired", "archived")))
        )).all()
        for latest, agent in rows:
            overrides = latest.model_overrides
            updated = without_retired_routes(overrides)
            if updated is overrides:
                continue
            key = f"{MIGRATION_KEY}:{latest.id}"
            existing = (await session.execute(select(AgentRevision).where(
                AgentRevision.agent_id == agent.id, AgentRevision.idempotency_key == key))).scalar_one_or_none()
            if existing is not None:
                continue
            row = _copy_revision(latest, agent.id, key, list(latest.tool_ids or []), latest.capability_ceiling_json)
            row.model_overrides = updated
            row.content_hash = AgentIdentityService._revision_content_hash(row)
            session.add(row)
            await session.flush()
            created.append({"agent_id": str(agent.id), "revision_id": str(row.id), "version": row.version})
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
    for item in created:
        logger.info("Retired model routes removed for Agent %s: revision %s (v%s)",
                    item["agent_id"], item["revision_id"], item["version"])
    return created
