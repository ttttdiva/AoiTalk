"""Provision the owner’s default Aoi Chat Agent."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import uuid
from types import SimpleNamespace
from typing import Any, Mapping

logger = logging.getLogger(__name__)

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from ..memory.database import get_database_manager
from ..memory.models import (
    Agent,
    AgentRevision,
)
from .agent_identity_service import (
    AOI_DEFAULT_AGENT_KIND,
    AgentIdentityConflictError,
    AgentIdentityNotFoundError,
    AgentIdentityService,
    AgentIdentityValidationError,
    aoi_default_agent_idempotency_key,
)


_PRIVATE_NAMESPACE = uuid.UUID("5a1a7ea5-1e3c-4e0c-9d0f-8e9f6c0e22b9")
_OWNER_PROVISION_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_OWNER_PROVISION_LOCKS_GUARD = threading.Lock()
_ORDINARY_CHARACTER_ALIASES = {"project_management_assistant": "project_manager"}

# The normal Chat surface can retain deferred packs between turns.  Keep the
# logical groups in the P2 projection so a later pack load remains eligible;
# the concrete names are added from the actual configured registry below.
AOI_DEFAULT_CAPABILITY_CEILING = (
    "aoi_tools",
    "browser_qa",
    "command_execute",
    "docs_read",
    "docs_write",
    "media",
    "project_read",
    "project_write",
    "repo_map",
    "web_read",
    "workspace_read",
    "workspace_write",
)
AOI_DEFAULT_TOOL_IDS = (
    "chat_default",
    "aoi_tools",
    "browser",
    "browser_qa",
    "command_execute",
    "docs_read",
    "docs_write",
    "media",
    "project_read",
    "project_write",
    "repo_map",
    "web_read",
    "workspace_read",
    "workspace_write",
)
AOI_DEFAULT_MISSION = (
    "ユーザーの依頼と会話の履歴を踏まえ、AoiTalk の利用可能な機能を使って、"
    "正確で役立つ回答を返す。担当モデルの期間限定の優先・回避の指示も受け付けて調整する。"
)
AOI_DEFAULT_OPERATIONAL_INSTRUCTIONS = (
    "普通の Chat として、現在の会話の文脈とユーザーの依頼を優先して応答する。"
    "利用可能な tool は権限の範囲内だけで使い、実行結果を確認してから完了を伝える。"
    "持ち主から担当モデルの優先・回避を頼まれたら model_priority を使う。"
    "「Claude Code を優先」と言われたら lead に claude_opus、coding と worker に claude_sonnet を当て、"
    "期限は持ち主が言った日時か週次のリセットまで（until_reset=true）にする。"
    "作った指示（対象モデル・用途・向き・期限）は持ち主に日本語で短く復唱する。"
)


def _optional_revision_value(row: Any, name: str, default: Any = None) -> Any:
    """Read a P2 revision field without requiring the P2 model columns."""

    for candidate in (name, f"{name}_json"):
        if hasattr(row, candidate):
            return getattr(row, candidate, default)
    return default


def _runtime_default_chat_projection(
    config: Any | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(capabilities, tool_ids)`` from the real Chat registry.

    P4 provisioning has no provider client or project session at this point,
    so this captures the configured baseline catalog.  Request-local Chat
    filtering still applies the current feature, pack, ACL, and policy gates.
    A real Chat configuration must produce a concrete catalog; otherwise the
    provisioning fails instead of storing a misleading narrow projection.
    ``config=None`` remains a minimal/test-only static path.
    """

    if config is None:
        return AOI_DEFAULT_CAPABILITY_CEILING, AOI_DEFAULT_TOOL_IDS
    try:
        from ..llm.generation_policy import DEFAULT_GENERATION_POLICY
        from ..llm.runtime_tool_registry import build_runtime_tool_registry
        from ..llm.tool_exposure import filter_tools_for_client
        from ..llm.tool_packs import ensure_load_tool_pack_tool
        from ..llm.tool_policy import agent_capability_ids_for_tool
        from .agent_capabilities import AGENT_CAPABILITY_CATALOG

        registry = build_runtime_tool_registry(config)
        client = SimpleNamespace(
            config=config,
            generation_policy=DEFAULT_GENERATION_POLICY,
            current_session_id="aoi-default-provisioning",
            _tool_registry=registry,
        )
        ensure_load_tool_pack_tool(registry, client)
        all_names = [
            str(name).strip()
            for name in registry.get_names()
            if str(name).strip()
        ]
        # Materialize one ordinary Chat exposure pass so the same feature and
        # deferred-pack gates are exercised while the baseline registry is
        # inspected.  The stored projection keeps all registered concrete
        # names; the next request-local filter decides which are visible now.
        filter_tools_for_client(client, all_names)
        names: list[str] = []
        capabilities: set[str] = set()
        for item in registry.get_all():
            name = str(getattr(item, "name", item) or "").strip()
            if not name:
                continue
            names.append(name)
            definition = registry.get(name)
            capabilities.update(
                capability
                for capability in agent_capability_ids_for_tool(name, definition)
                if capability in AGENT_CAPABILITY_CATALOG
            )
        if not names:
            raise AgentIdentityConflictError("default Chat tool catalog is empty")
        owners = {
            str(getattr(registry.get(name), "owner", "") or "").strip()
            for name in names
            if str(getattr(registry.get(name), "owner", "") or "").strip()
        }
        # Aoi keeps ordinary Chat's whole, growing tool surface: a snapshot of
        # concrete names would hide tools added later and would be lost the
        # first time the revision is saved from the Operations tool picker.
        del owners
        return tuple(sorted(capabilities)), AOI_DEFAULT_TOOL_IDS
    except AgentIdentityConflictError:
        raise
    except Exception as exc:
        logger.debug(
            "Default Chat tool catalog could not be materialized; provisioning is unavailable",
            exc_info=True,
        )
        raise AgentIdentityConflictError(
            "default Chat tool catalog is unavailable"
        ) from exc


def _stable_id(kind: str, owner_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(_PRIVATE_NAMESPACE, f"aoi:{kind}:{owner_id}")


def _owner_provision_lock(owner_id: uuid.UUID) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), str(owner_id))
    with _OWNER_PROVISION_LOCKS_GUARD:
        lock = _OWNER_PROVISION_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _OWNER_PROVISION_LOCKS[key] = lock
        return lock


def _release_owner_provision_lock(owner_id: uuid.UUID, lock: asyncio.Lock) -> None:
    """Prune an idle per-loop lock so closed test loops cannot retain it."""

    key = (id(asyncio.get_running_loop()), str(owner_id))
    waiters = getattr(lock, "_waiters", None)
    with _OWNER_PROVISION_LOCKS_GUARD:
        if (
            _OWNER_PROVISION_LOCKS.get(key) is lock
            and not lock.locked()
            and not waiters
        ):
            _OWNER_PROVISION_LOCKS.pop(key, None)


def _revision_projection(
    row: AgentRevision,
    *,
    identity: AgentIdentityService | None = None,
) -> dict[str, Any]:
    """Project revision identity and routing metadata without prose."""

    payload = {
        "id": str(row.id),
        "agent_id": str(row.agent_id),
        "version": int(row.version or 0),
        "display_name": row.display_name,
        "capability_ceiling": list(row.capability_ceiling_json or []),
        # P2 is expand-only; keep these keys nullable for pre-migration rows.
        "model_overrides": _optional_revision_value(row, "model_overrides"),
        "tool_ids": _optional_revision_value(row, "tool_ids"),
        "delegate_policy": _optional_revision_value(row, "delegate_policy"),
        "content_hash": row.content_hash,
        "created_by": str(row.created_by) if row.created_by else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    return payload


DEFAULT_FRONT_DESK_CHARACTER_SLUGS = ("kotonoha_aoi_general", "kotonoha_aoi")
DIRECT_STAFF_SLUGS = ("ops-task-recorder", "ops-librarian")


async def _default_front_desk_character_id(session: Any) -> uuid.UUID | None:
    """Resolve the default character for AoiDots (kotonoha_aoi_general, fallback kotonoha_aoi)."""
    try:
        from ..memory.models import Character
        rows = (
            await session.execute(
                select(Character.id, Character.slug).where(
                    Character.slug.in_(DEFAULT_FRONT_DESK_CHARACTER_SLUGS)
                )
            )
        ).all()
        by_slug = {str(slug): cid for cid, slug in rows}
        for slug in DEFAULT_FRONT_DESK_CHARACTER_SLUGS:
            if slug in by_slug:
                return by_slug[slug]
    except Exception:
        logger.debug("Default front desk character lookup skipped", exc_info=True)
    return None


async def _direct_staff_delegate_policy(session: Any, owner_id: uuid.UUID) -> dict[str, Any]:
    """Use explicit [秘書, 司書] delegate policy when direct staff exist for this owner."""
    from .operations_purpose_teams import owned_team_agents

    staff = await owned_team_agents(session, owner_id, DIRECT_STAFF_SLUGS)
    ordered = [str(agent.id) for agent in staff.values() if agent is not None]
    if ordered:
        return {"agents": ordered}
    return {"agents": "any_owned"}


def is_default_chat_agent(agent: Any, owner_user_id: Any) -> bool:
    """Identify the owner's default Chat Agent by its stable provisioning key."""
    if agent is None or owner_user_id is None:
        return False
    owner = agent.get("created_by") if isinstance(agent, Mapping) else getattr(agent, "created_by", None)
    key = agent.get("idempotency_key") if isinstance(agent, Mapping) else getattr(agent, "idempotency_key", None)
    return str(owner) == str(owner_user_id) and str(key or "") == aoi_default_agent_idempotency_key(owner_user_id)


from .front_desk_routes import front_desk_chat_block


class AgentPrivateProvisioningService:
    """Atomically create or retrieve an owner’s Aoi Agent."""

    def __init__(
        self,
        db_manager: Any | None = None,
        *,
        identity_service: AgentIdentityService | None = None,
        config: Any | None = None,
    ) -> None:
        self._db_manager = db_manager
        self.config = config
        self.identity = identity_service or AgentIdentityService(db_manager, config=config)

    async def _open_session(self, session_factory: Any | None) -> tuple[Any, bool]:
        source = session_factory
        if source is None:
            manager = self._db_manager or get_database_manager()
            value = manager.get_session()
            owned = True
        elif hasattr(source, "get_session"):
            value = source.get_session()
            owned = True
        elif callable(source):
            value = source()
            owned = True
        else:
            # Accept an explicitly supplied AsyncSession for callers that
            # already own a transaction.  Such a session is never closed here.
            value = source
            owned = False
        if inspect.isawaitable(value):
            value = await value
        return value, owned

    async def _ensure_default_chat_once(
        self,
        session: Any,
        *,
        owner_id: uuid.UUID,
        config: Any | None,
        capability_ceiling: list[str] | tuple[str, ...] | None,
        tool_ids: list[str] | tuple[str, ...] | None,
    ) -> dict[str, Any]:
        """Provision the owner's ordinary Chat Agent without a transcript root."""

        await self.identity._assert_active_human_owner(session, owner_id)
        agent_key = aoi_default_agent_idempotency_key(owner_id)
        agent_id = _stable_id(AOI_DEFAULT_AGENT_KIND, owner_id)
        revision_id = _stable_id(f"{AOI_DEFAULT_AGENT_KIND}:revision", owner_id)
        existing_agent = (
            await session.execute(
                select(Agent)
                .where(
                    Agent.idempotency_key == agent_key,
                    Agent.created_by == owner_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if existing_agent is not None:
            # Preserve the existing owner-bound identity and its revision.
            agent_id = existing_agent.id
            revision_id = None
        if existing_agent is None:
            # Only the first creation needs the expensive concrete registry
            # projection. Replays validate and reuse the immutable persisted
            # revision below, so a Chat turn does not rebuild the catalog.
            derived_capabilities, derived_tool_ids = _runtime_default_chat_projection(config)
            capabilities = list(capability_ceiling or derived_capabilities)
            visible_tools = list(tool_ids or derived_tool_ids)
            default_character_id = await _default_front_desk_character_id(session)
            initial_delegate_policy = await _direct_staff_delegate_policy(session, owner_id)
        else:
            capabilities = None
            visible_tools = None
            default_character_id = existing_agent.character_id
            initial_delegate_policy = {"agents": "any_owned"}
        agent, _initial_revision = await self.identity._create_private_agent_and_revision(
            session,
            owner_user_id=owner_id,
            config=config,
            agent_id=agent_id,
            revision_id=revision_id,
            agent_idempotency_key=agent_key,
            revision_idempotency_key=f"{agent_key}:revision",
            display_name="AoiDots",
            mission=AOI_DEFAULT_MISSION,
            responsibility_summary="持ち主と直接話すAoiDots本人。相談に答え、頼まれた仕事を進め、結果を返す。",
            operational_instructions=AOI_DEFAULT_OPERATIONAL_INSTRUCTIONS,
            capability_ceiling=capabilities,
            tool_ids=visible_tools,
            model_overrides=({"chat": block} if config is not None and (block := front_desk_chat_block(config)) else {}),
            delegate_policy=initial_delegate_policy,
            character_id=default_character_id,
        )
        if agent.id != agent_id:
            raise AgentIdentityConflictError("default Chat Agent identity is not owner-stable")
        current_revision = (
            await session.execute(
                select(AgentRevision)
                .where(AgentRevision.agent_id == agent.id)
                .order_by(AgentRevision.version.desc(), AgentRevision.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if current_revision is None:
            raise AgentIdentityNotFoundError("default Chat Agent revision is unavailable")
        self.identity._assert_revision_content_hash(current_revision)

        self.identity._assert_private_general_worker_route(current_revision, config=config)
        revision_data = _revision_projection(current_revision, identity=self.identity)
        return {
            "agent": agent.to_safe_dict() | {"is_default_chat_agent": True},
            "revision": revision_data,
            "agent_revision": revision_data,
            "is_default_chat_agent": True,
        }

    async def _ensure_default_chat_unlocked(
        self,
        owner_user_id: Any,
        config: Any | None = None,
        session_factory: Any | None = None,
        capability_ceiling: list[str] | tuple[str, ...] | None = None,
        tool_ids: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        try:
            owner_id = uuid.UUID(str(owner_user_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise AgentIdentityValidationError("invalid owner_user_id") from exc

        effective_config = self.config if config is None else config
        for attempt in range(3):
            session, owned = await self._open_session(session_factory)
            try:
                kwargs = {
                    "owner_id": owner_id,
                    "config": effective_config,
                    "capability_ceiling": capability_ceiling,
                    "tool_ids": tool_ids,
                }
                if session.in_transaction():
                    result = await self._ensure_default_chat_once(session, **kwargs)
                else:
                    async with session.begin():
                        result = await self._ensure_default_chat_once(session, **kwargs)
                return result
            except IntegrityError as exc:
                if session.in_transaction():
                    await session.rollback()
                logger.debug(
                    "Default Chat Agent bootstrap conflict: category=db_integrity_conflict, attempt=%s",
                    attempt + 1,
                )
                if attempt >= 2:
                    raise AgentIdentityConflictError("default Chat Agent creation conflicted") from exc
            except OperationalError:
                if session.in_transaction():
                    await session.rollback()
                logger.debug(
                    "Default Chat Agent bootstrap retry: category=db_operational_error, attempt=%s",
                    attempt + 1,
                )
                if attempt >= 2:
                    raise
            finally:
                if owned:
                    await session.close()
        raise AgentIdentityConflictError("default Chat Agent creation failed")

    async def ensure_default_chat_agent(
        self,
        owner_user_id: Any,
        config: Any | None = None,
        session_factory: Any | None = None,
        *,
        capability_ceiling: list[str] | tuple[str, ...] | None = None,
        tool_ids: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Get or create the owner's stable default Chat Agent."""

        try:
            owner_id = uuid.UUID(str(owner_user_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise AgentIdentityValidationError("invalid owner_user_id") from exc
        lock = _owner_provision_lock(owner_id)
        try:
            async with lock:
                return await self._ensure_default_chat_unlocked(
                    owner_id,
                    config=config,
                    session_factory=session_factory,
                    capability_ceiling=capability_ceiling,
                    tool_ids=tool_ids,
                )
        finally:
            _release_owner_provision_lock(owner_id, lock)

    async def get_default_chat_agent(
        self,
        owner_user_id: Any,
        *,
        config: Any | None = None,
        session_factory: Any | None = None,
    ) -> dict[str, Any] | None:
        """Read an existing default Chat Agent without creating it."""

        try:
            owner_id = uuid.UUID(str(owner_user_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise AgentIdentityValidationError("invalid owner_user_id") from exc
        session, owned = await self._open_session(session_factory)
        try:
            await self.identity._assert_active_human_owner(session, owner_id)
            agent = (
                await session.execute(
                    select(Agent)
                    .where(
                        Agent.idempotency_key == aoi_default_agent_idempotency_key(owner_id),
                        Agent.created_by == owner_id,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if agent is None:
                return None
            if str(agent.state or "") != "active":
                raise AgentIdentityConflictError("default Chat Agent is inactive")
            revision = (
                await session.execute(
                    select(AgentRevision)
                    .where(AgentRevision.agent_id == agent.id)
                    .order_by(AgentRevision.version.desc(), AgentRevision.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if revision is None:
                raise AgentIdentityNotFoundError("default Chat Agent revision is unavailable")
            self.identity._assert_revision_content_hash(revision)
            self.identity._assert_private_general_worker_route(
                revision,
                config=self.config if config is None else config,
            )
            revision_data = _revision_projection(revision, identity=self.identity)
            return {
                "agent": agent.to_safe_dict() | {"is_default_chat_agent": True},
                "revision": revision_data,
                "agent_revision": revision_data,
                "is_default_chat_agent": True,
            }
        finally:
            if owned:
                await session.close()


__all__ = [
    "AOI_DEFAULT_AGENT_KIND",
    "AOI_DEFAULT_CAPABILITY_CEILING",
    "AOI_DEFAULT_TOOL_IDS",
    "AOI_DEFAULT_MISSION",
    "AOI_DEFAULT_OPERATIONAL_INSTRUCTIONS",
    "AgentPrivateProvisioningService",
]
