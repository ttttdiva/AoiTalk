"""Resolve and authorize a durable automation's execution identity."""
from uuid import UUID

from sqlalchemy import select

from src.memory.models import Agent, User
from src.memory.project_repository import ProjectRepository
from src.services.agent_identity_service import aoi_default_agent_idempotency_key


async def resolve_target(db_manager, owner, spec):
    from .service import AutomationServiceError
    session = await db_manager.get_session()
    try:
        owner_id = UUID(str(owner))
        user = await session.get(User, owner_id)
        if not user or not user.is_active:
            raise AutomationServiceError("automation_owner_inactive", 403)
        project = spec.get("project_id")
        if project and not all([await ProjectRepository.has_permission(session, UUID(str(project)), owner_id, permission)
                                for permission in ("read", "write")]):
            raise AutomationServiceError("project_access_denied", 403)
        agent_id = spec.get("agent_id")
        if agent_id:
            agent = await session.get(Agent, UUID(str(agent_id)))
        else:
            agent = (await session.execute(select(Agent).where(
                Agent.idempotency_key == aoi_default_agent_idempotency_key(owner_id)))).scalar_one_or_none()
        if not agent or agent.state != "active" or agent.created_by != owner_id:
            raise AutomationServiceError("agent_unavailable", 403)
        if spec.get("_resolved_agent_id") and spec["_resolved_agent_id"] != str(agent.id):
            raise AutomationServiceError("agent_target_changed", 409)
        return str(agent.id)
    finally:
        await session.close()
