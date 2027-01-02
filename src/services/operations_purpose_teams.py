"""AoiDots の固定の役割（秘書・司書）を、所有者ごとの担当から引く。"""
from __future__ import annotations

import uuid
from typing import Any, Iterable

from sqlalchemy import select

from .operations_team_identity import owner_team_slug


async def owned_team_agents(session: Any, owner_user_id: uuid.UUID, base_slugs: Iterable[str]) -> dict[str, Any]:
    """Select configured roles for this owner. An inactive role has a value of None."""
    from src.memory.models import Agent, AgentOrganizationProfile

    scoped = {slug: owner_team_slug(slug, owner_user_id) for slug in base_slugs}
    rows = (await session.execute(
        select(Agent, AgentOrganizationProfile.employment_state)
        .outerjoin(AgentOrganizationProfile, AgentOrganizationProfile.agent_id == Agent.id)
        .where(Agent.created_by == owner_user_id, Agent.slug.in_([*scoped, *scoped.values()]))
    )).all()
    by_slug = {agent.slug: (agent, employment) for agent, employment in rows}
    agents = {}
    for base, slug in scoped.items():
        # The seed keeps a legacy role already owned by this user.
        configured = by_slug.get(base) or by_slug.get(slug)
        if configured is not None:
            agent, employment = configured
            agents[base] = agent if agent.state == "active" and employment not in {
                "on_leave", "suspended", "terminated"
            } else None
    return agents
