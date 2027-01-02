"""Default routes for the owner's front desk Agent."""
from __future__ import annotations

import inspect
import logging
from typing import Any

from sqlalchemy import func, select

from src.jobs.executors.registry import executor_id_for_provider
from src.jobs.team_composition import api_route_allowed, setting

logger = logging.getLogger(__name__)

# 窓口は意図の汲み取りを優先し、Neon Medium を先に試す。無料 API と既存 CLI は予備。
FRONT_DESK_NEON_ROUTE = {"kind": "llm", "provider": "antigravity-cli", "model": "gemini-4-neon-medium"}
FRONT_DESK_SOL_ROUTE = {"kind": "llm", "provider": "openai", "model": "gpt-6.1-sol", "effort": "xhigh"}
FRONT_DESK_PRIMARY_ROUTES = (
    FRONT_DESK_NEON_ROUTE,
    FRONT_DESK_SOL_ROUTE,
    {"kind": "llm", "provider": "claude-cli", "model": "claude-opus-5-6", "effort": "medium"},
)
# 予備は道具を使える無料 API を先に置く。
# Grok Build は定額だが枠切れなら飛ばし、道具を使えない Grok Bot を最後に置く。
FRONT_DESK_FALLBACK_ROUTES = (
    {"kind": "llm", "provider": "openai", "model": "gpt-5.6-luna", "effort": "max"},
    {"kind": "llm", "provider": "openrouter", "model": "openrouter/free"},
    {"kind": "llm", "provider": "grok-cli", "model": "grok-4.7", "effort": "high"},
    # edition:personal begin personal-ai
    {"kind": "llm", "provider": "grok-bot", "model": "grok-bot"},
    # edition:personal end personal-ai
)
FRONT_DESK_MIGRATION_KEY = "front-desk-routes-v1"
FRONT_DESK_SOL_MIGRATION_KEY = "front-desk-routes-sol61"
FRONT_DESK_NEON_MIGRATION_KEY = "front-desk-routes-neon-medium"
FRONT_DESK_NO_NEMOTRON_ULTRA_MIGRATION_KEY = "front-desk-routes-no-nemotron-ultra"


def _configured(config: Any, route: dict) -> bool:
    from src.jobs.model_ledger import route_enabled

    provider = route["provider"]
    executor = executor_id_for_provider(provider)
    if not route_enabled(config, executor, provider, route["model"]):
        return False
    return executor != "api_llm" or api_route_allowed(
        config, route, setting(config, "agent_jobs.provider_billing", {}) or {})


def aoidots_order(config: Any, routes: list[dict]) -> list[dict]:
    """The built-in order starts with a CLI, which runs its own loop. APIs go first.

    An order the owner arranged differently, and a model picked for a conversation, are not touched.
    """
    first = routes[0] if routes else {}
    if (first.get("provider"), first.get("model")) != (FRONT_DESK_NEON_ROUTE["provider"], FRONT_DESK_NEON_ROUTE["model"]):
        return routes
    return sorted(routes, key=lambda route: route.get("kind") != "llm"
                  or executor_id_for_provider(str(route.get("provider") or "")) != "api_llm")


def front_desk_chat_block(config: Any) -> dict | None:
    primary = [dict(route) for route in FRONT_DESK_PRIMARY_ROUTES if _configured(config, route)]
    fallback = [dict(route) for route in FRONT_DESK_FALLBACK_ROUTES if _configured(config, route)]
    if not primary and not fallback:
        return None
    return {"routes": primary + fallback, "primary_count": len(primary) or 1}


async def _is_seeded_chat_block(session: Any, agent: Any, latest: Any) -> bool:
    from src.memory.models import AgentRevision
    from .agent_tool_id_migration import migration_idempotency_key, worker_migration_idempotency_key

    seed_keys = {f"{agent.idempotency_key}:revision", f"{FRONT_DESK_MIGRATION_KEY}:{agent.id}",
                 f"{FRONT_DESK_SOL_MIGRATION_KEY}:{agent.id}", f"{FRONT_DESK_NEON_MIGRATION_KEY}:{agent.id}",
                 f"{FRONT_DESK_NO_NEMOTRON_ULTRA_MIGRATION_KEY}:{agent.id}"}
    revision = latest
    while revision.idempotency_key not in seed_keys:
        key = str(revision.idempotency_key or "")
        if not key.startswith(("retired-tool-ids:", "retired-delegate-worker:", "ops-purpose-team:front-desk-delegates:")):
            return False
        previous = (await session.execute(select(AgentRevision).where(
            AgentRevision.agent_id == agent.id, AgentRevision.version == revision.version - 1,
        ))).scalar_one_or_none()
        if (previous is None or previous.model_overrides != latest.model_overrides
                or (not key.startswith("ops-purpose-team:front-desk-delegates:")
                    and key not in {migration_idempotency_key(previous.id), worker_migration_idempotency_key(previous.id)})):
            return False
        revision = previous
    return True


async def ensure_front_desk_routes(session_factory: Any, config: Any) -> list[dict]:
    from src.memory.models import Agent, AgentRevision
    from .agent_identity_service import AgentIdentityService
    from .agent_private_provisioning import is_default_chat_agent
    from .agent_tool_id_migration import _copy_revision

    default_block = front_desk_chat_block(config)
    old_sol = {**FRONT_DESK_SOL_ROUTE, "model": "gpt-5.6-sol"}
    old_neon = {**FRONT_DESK_NEON_ROUTE, "model": "gemini-4-neon-high"}
    old_ultra = {"kind": "llm", "provider": "openrouter", "model": "nvidia/nemotron-3-ultra-550b-a55b:free"}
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
            .where(Agent.state.not_in(("retired", "archived")),
                   Agent.idempotency_key.like("private-agent:chat_default:%"))
        )).all()
        for latest, agent in rows:
            overrides = latest.model_overrides
            if (not is_default_chat_agent(agent, agent.created_by) or not isinstance(overrides, dict)
                    or "specialty_team" in overrides):
                continue
            if "chat" in overrides:
                chat = overrides["chat"]
                routes = chat.get("routes") if isinstance(chat, dict) else None
                if not isinstance(routes, list) or (old_sol not in routes and old_neon not in routes and old_ultra not in routes):
                    continue
                if not await _is_seeded_chat_block(session, agent, latest):
                    continue
                updated = [FRONT_DESK_SOL_ROUTE.copy() if route == old_sol else route for route in routes]
                if old_neon in updated:
                    updated = [FRONT_DESK_NEON_ROUTE.copy()] + [route for route in updated if route != old_neon and route != FRONT_DESK_NEON_ROUTE]
                if old_ultra in updated:
                    updated = [route for route in updated if route != old_ultra]
                block = {**chat, "routes": updated}
                if old_ultra in routes:
                    key = f"{FRONT_DESK_NO_NEMOTRON_ULTRA_MIGRATION_KEY}:{agent.id}"
                elif old_neon in routes:
                    key = f"{FRONT_DESK_NEON_MIGRATION_KEY}:{agent.id}"
                else:
                    key = f"{FRONT_DESK_SOL_MIGRATION_KEY}:{agent.id}"
            else:
                if default_block is None:
                    continue
                block = default_block
                key = f"{FRONT_DESK_MIGRATION_KEY}:{agent.id}"
            existing = (await session.execute(select(AgentRevision).where(
                AgentRevision.agent_id == agent.id, AgentRevision.idempotency_key == key))).scalar_one_or_none()
            if existing is not None:
                continue
            row = _copy_revision(latest, agent.id, key, list(latest.tool_ids or []), latest.capability_ceiling_json)
            row.model_overrides = {**overrides, "chat": block}
            row.content_hash = AgentIdentityService._revision_content_hash(row)
            session.add(row)
            await session.flush()
            created.append({"agent_id": str(agent.id), "source_revision_id": str(latest.id),
                            "revision_id": str(row.id), "version": row.version})
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
    for item in created:
        logger.info("Front desk routes updated for Agent %s: revision %s (v%s)",
                    item["agent_id"], item["revision_id"], item["version"])
    return created
