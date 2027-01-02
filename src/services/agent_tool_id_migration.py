"""Move Agent revisions off retired tool IDs by appending a new revision.

Retired runtimes left tool IDs in saved Agent revisions that the current registry does not provide:

* ``delegate_plan``  -- planning delegation, now the ``delegate`` group;
* ``delegate_media``, ``media_generate``, ``model_priority``, ``job_status`` -- dropped: AoiDots brings
  its own tools for these.

A revision is immutable, so the latest revision of each affected Agent is
copied into a new version with only those IDs replaced.  Every other value
(model routes, ceiling, delegate policy, instructions, the remaining tool IDs
and their order) is kept exactly as the user saved it.  Older revisions are
not touched; Jobs and sessions pinned to them keep their history.  The new
revision's idempotency key is derived from the source revision, so running
the migration again (at every startup) is a no-op.
"""
from __future__ import annotations

import inspect
import logging
import uuid
from typing import Any, Mapping, Sequence

from sqlalchemy import func, select

logger = logging.getLogger(__name__)

RETIRED_TOOL_ID_REPLACEMENTS: Mapping[str, Sequence[str]] = {
    "delegate_plan": ("delegate",),
    "delegate_media": (),
    "media_generate": (),
    "model_priority": (),
    "job_status": (),
}


def replace_retired_tool_ids(tool_ids: Sequence[str]) -> list[str]:
    """Replace retired IDs in place, keeping order and dropping duplicates."""
    result: list[str] = []
    for item in tool_ids:
        for replacement in RETIRED_TOOL_ID_REPLACEMENTS.get(item, (item,)):
            if replacement not in result:
                result.append(replacement)
    return result


def migration_idempotency_key(source_revision_id: Any) -> str:
    return f"retired-tool-ids:{source_revision_id}"


_KEEP = object()


def _copy_revision(latest: Any, agent_id: Any, key: str, tool_ids: list[str], ceiling: Any,
                   *, delegate_policy: Any = _KEEP) -> Any:
    from src.memory.models import AgentRevision
    from .agent_identity_service import AgentIdentityService

    row = AgentRevision(
        id=uuid.uuid4(), agent_id=agent_id, version=int(latest.version) + 1,
        display_name=latest.display_name, mission=latest.mission,
        responsibility_summary=latest.responsibility_summary,
        operational_instructions=latest.operational_instructions,
        capability_ceiling_json=list(ceiling or []),
        wake_policy_json=dict(latest.wake_policy_json or {}),
        budget_policy_json=dict(latest.budget_policy_json or {}),
        concurrency_policy_json=dict(latest.concurrency_policy_json or {}),
        content_hash="0" * 64, idempotency_key=key, created_by=latest.created_by,
    )
    row.model_overrides = latest.model_overrides
    row.tool_ids = tool_ids
    row.delegate_policy = latest.delegate_policy if delegate_policy is _KEEP else delegate_policy
    row.content_hash = AgentIdentityService._revision_content_hash(row)
    return row


async def migrate_retired_agent_tool_ids(session_factory: Any) -> list[dict[str, Any]]:
    """Append a migrated revision for every Agent whose latest revision uses a retired ID.

    Returns one record per created revision (agent, source and new revision).
    """
    from src.memory.models import Agent, AgentRevision
    session = session_factory()
    if inspect.isawaitable(session):
        session = await session
    created: list[dict[str, Any]] = []
    try:
        latest_version = (select(AgentRevision.agent_id, func.max(AgentRevision.version).label("version"))
                          .group_by(AgentRevision.agent_id).subquery())
        rows = (await session.execute(
            select(AgentRevision, Agent)
            .join(latest_version, (latest_version.c.agent_id == AgentRevision.agent_id)
                  & (latest_version.c.version == AgentRevision.version))
            .join(Agent, Agent.id == AgentRevision.agent_id)
            .where(Agent.state != "retired")
        )).all()
        for latest, agent in rows:
            tool_ids = latest.tool_ids
            if not isinstance(tool_ids, list) or not set(tool_ids) & set(RETIRED_TOOL_ID_REPLACEMENTS):
                continue
            migrated = replace_retired_tool_ids(tool_ids)
            key = migration_idempotency_key(latest.id)
            existing = (await session.execute(select(AgentRevision).where(
                AgentRevision.agent_id == agent.id, AgentRevision.idempotency_key == key))).scalar_one_or_none()
            if existing is not None:
                continue
            row = _copy_revision(latest, agent.id, key, migrated, latest.capability_ceiling_json)
            session.add(row)
            await session.flush()
            created.append({"agent_id": str(agent.id), "source_revision_id": str(latest.id),
                            "revision_id": str(row.id), "version": row.version,
                            "tool_ids_before": list(tool_ids), "tool_ids": migrated})
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
    for item in created:
        logger.info("Agent %s moved off retired tool IDs: revision %s (v%s)",
                    item["agent_id"], item["revision_id"], item["version"])
    return created


#: The retired direct worker tool (removed on 2026-11-22).  Agents handed work
#: to a CLI through ``delegate_worker`` / ``delegate_worker:<kind>`` grants and
#: an allowlist in ``delegate_policy.workers``; repository work now runs through
#: the Job's work step executors instead.  Both are dropped from the latest
#: revision of every Agent.
RETIRED_WORKER_TOOL = "delegate_worker"
RETIRED_WORKER_POLICY_KEY = "workers"


def _is_retired_worker_id(item: Any) -> bool:
    text = str(item).strip().casefold()
    return text == RETIRED_WORKER_TOOL or text.startswith(RETIRED_WORKER_TOOL + ":")


def drop_retired_worker_grants(tool_ids: Any, delegate_policy: Any) -> tuple[Any, Any]:
    """Return ``(tool_ids, delegate_policy)`` without the retired worker grants, keeping order."""
    tools = [item for item in tool_ids if not _is_retired_worker_id(item)] if isinstance(tool_ids, list) else tool_ids
    policy = ({key: value for key, value in delegate_policy.items() if key != RETIRED_WORKER_POLICY_KEY}
              if isinstance(delegate_policy, Mapping) else delegate_policy)
    return tools, policy


def worker_migration_idempotency_key(source_revision_id: Any) -> str:
    return f"retired-delegate-worker:{source_revision_id}"


async def remove_retired_worker_grants(session_factory: Any) -> list[dict[str, Any]]:
    """Append a revision without the retired worker grants for every Agent whose latest revision has them.

    Like :func:`migrate_retired_agent_tool_ids`, only the latest revision is
    copied (history is immutable) and the new revision's idempotency key is
    derived from its source, so running this at every startup is a no-op.
    """
    from src.memory.models import Agent, AgentRevision
    session = session_factory()
    if inspect.isawaitable(session):
        session = await session
    created: list[dict[str, Any]] = []
    try:
        latest_version = (select(AgentRevision.agent_id, func.max(AgentRevision.version).label("version"))
                          .group_by(AgentRevision.agent_id).subquery())
        rows = (await session.execute(
            select(AgentRevision, Agent)
            .join(latest_version, (latest_version.c.agent_id == AgentRevision.agent_id)
                  & (latest_version.c.version == AgentRevision.version))
            .join(Agent, Agent.id == AgentRevision.agent_id)
            .where(Agent.state != "retired")
        )).all()
        for latest, agent in rows:
            tool_ids, policy = drop_retired_worker_grants(latest.tool_ids, latest.delegate_policy)
            if tool_ids == latest.tool_ids and policy == latest.delegate_policy:
                continue
            key = worker_migration_idempotency_key(latest.id)
            existing = (await session.execute(select(AgentRevision).where(
                AgentRevision.agent_id == agent.id, AgentRevision.idempotency_key == key))).scalar_one_or_none()
            if existing is not None:
                continue
            row = _copy_revision(latest, agent.id, key, tool_ids, latest.capability_ceiling_json,
                                 delegate_policy=policy)
            session.add(row)
            await session.flush()
            created.append({"agent_id": str(agent.id), "source_revision_id": str(latest.id),
                            "revision_id": str(row.id), "version": row.version,
                            "tool_ids_before": list(latest.tool_ids or []), "tool_ids": list(tool_ids or [])})
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
    for item in created:
        logger.info("Agent %s moved off the retired worker tool: revision %s (v%s)",
                    item["agent_id"], item["revision_id"], item["version"])
    return created
