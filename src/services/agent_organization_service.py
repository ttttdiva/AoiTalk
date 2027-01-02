"""Reporting lines between agents."""

from sqlalchemy import select

from ..memory.models import AgentOrganizationProfile, Organization
from .agent_identity_service import AgentIdentityValidationError


async def lock_reporting_graph(session):
    # Serialize reporting edits even when the agent has no profile yet.
    await session.execute(select(Organization).where(Organization.singleton_key == "installation").with_for_update())


async def validate_manager_graph(session, agent_id, manager_agent_id):
    cursor = manager_agent_id
    seen = {agent_id}
    for _ in range(128):
        if cursor is None:
            return
        if cursor in seen:
            raise AgentIdentityValidationError("manager hierarchy contains a cycle")
        seen.add(cursor)
        profile = await session.get(AgentOrganizationProfile, cursor, populate_existing=True)
        cursor = profile.manager_agent_id if profile else None
    raise AgentIdentityValidationError("manager hierarchy exceeds its limit")
