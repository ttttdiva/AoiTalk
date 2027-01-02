"""有効な応募条件から、定期の案件巡回を見つける。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID
from sqlalchemy import select
from ...memory.models import Agent, AgentRevision
from ...memory.models.agent_automation import AgentActionPolicy, AgentActionPolicyRevision
from ...memory.models.operations import ExternalConnection
from .crowdworks_action import CrowdWorksPolicy

_ACTION_TYPE = "engagement.submit_application"
_ACTIVE_CONNECTION_AUTH_STATUSES = frozenset({"browser_session", "verified"})

def _as_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("CrowdWorks source clock must return a datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _uuid(value: Any) -> UUID | None:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def scan_interval_minutes(revision: Any) -> int:
    """応募条件の巡回間隔（分）。"""
    return CrowdWorksPolicy.model_validate(revision.constraints_json).scan_interval_minutes


def _source_revision(
    *,
    policy_id: Any,
    policy_revision_id: Any,
    policy_content_hash: Any,
    agent_revision_id: Any,
    bucket: int,
) -> str:
    binding = ":".join(
        (
            str(policy_id),
            str(policy_revision_id),
            str(policy_content_hash),
            str(agent_revision_id),
            str(bucket),
        )
    )
    return "agent-scan:" + hashlib.sha256(binding.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _CurrentAgentScanBinding:
    policy: Any
    revision: Any
    connection: Any
    agent: Any
    agent_revision: Any


@dataclass(frozen=True)
class ScanJobCandidate:
    """A policy binding to schedule as a scan Job."""

    source_id: str
    source_revision: str
    project_id: str | None
    assigned_agent_id: str
    agent_revision_id: str
    metadata: dict[str, Any]


class CrowdWorksAgentScanJobSource:
    """接続ごとに1つ、応募条件の巡回間隔で区切った時間枠の巡回を返す。"""

    def __init__(
        self,
        *,
        policy_service: Any,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.policies = policy_service
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self, value: datetime | None = None) -> datetime:
        return _as_utc(value if value is not None else self._clock())

    @staticmethod
    def _connection_is_active(connection: ExternalConnection | None) -> bool:
        if connection is None:
            return False
        return (
            str(getattr(connection, "provider_key", "")).casefold() == "crowdworks"
            and str(getattr(connection, "auth_status", "")).casefold()
            in _ACTIVE_CONNECTION_AUTH_STATUSES
            and getattr(connection, "owner_user_id", None) is not None
        )

    @staticmethod
    def _revision_is_valid(
        revision: AgentActionPolicyRevision | None
    ) -> bool:
        if (
            revision is None
            or revision.action_type != _ACTION_TYPE
            or _uuid(revision.connection_id) is None
            or len(str(getattr(revision, "content_hash", ""))) != 64
        ):
            return False
        try:
            CrowdWorksPolicy.model_validate(revision.constraints_json)
        except Exception:
            return False
        return True

    @staticmethod
    def _agent_revision_is_valid(
        revision: AgentRevision | None,
        *,
        agent_id: Any,
    ) -> bool:
        return bool(
            revision is not None
            and _uuid(revision.id) is not None
            and _uuid(revision.agent_id) == _uuid(agent_id)
            and type(getattr(revision, "version", None)) is int
            and revision.version > 0
            and len(str(getattr(revision, "content_hash", ""))) == 64
        )

    async def _current_policy_revision(self, session: Any, policy_id: Any) -> Any:
        return await session.scalar(
            select(AgentActionPolicyRevision)
            .where(AgentActionPolicyRevision.policy_id == policy_id)
            .order_by(AgentActionPolicyRevision.version.desc())
            .limit(1)
        )

    async def _current_agent_revision(self, session: Any, agent_id: Any) -> Any:
        return await session.scalar(
            select(AgentRevision)
            .where(AgentRevision.agent_id == agent_id)
            .order_by(AgentRevision.version.desc())
            .limit(1)
        )

    async def selected_policy_binding(
        self,
        session: Any,
        *,
        connection_id: Any = None,
        policy_id: Any = None,
        owner_user_id: Any = None,
        policy_revision_id: Any = None,
        agent_id: Any = None,
        agent_revision_id: Any = None,
    ) -> _CurrentAgentScanBinding | None:
        """Resolve an active Policy against current database state."""

        selected_policy_id = _uuid(policy_id)
        if selected_policy_id is None:
            ids = await self._active_policy_ids(session)
            for identifier in ids:
                binding = await self.selected_policy_binding(
                    session, policy_id=identifier, connection_id=connection_id,
                    owner_user_id=owner_user_id, policy_revision_id=policy_revision_id,
                    agent_id=agent_id, agent_revision_id=agent_revision_id)
                if binding is not None:
                    return binding
            return None
        policy = await session.get(
            AgentActionPolicy,
            selected_policy_id,
            populate_existing=True,
        )
        if (
            policy is None
            or policy.state != "active"
            or _uuid(policy.id) != selected_policy_id
        ):
            return None
        selected_agent_id = _uuid(policy.agent_id)
        if selected_agent_id is None or (
            agent_id is not None and _uuid(agent_id) != selected_agent_id
        ):
            return None
        revision = await self._current_policy_revision(session, selected_policy_id)
        if (
            not self._revision_is_valid(revision)
            or _uuid(revision.policy_id) != selected_policy_id
            or (
                policy_revision_id is not None
                and _uuid(revision.id) != _uuid(policy_revision_id)
            )
        ):
            return None
        selected_connection_id = _uuid(revision.connection_id)
        if selected_connection_id is None or (
            connection_id is not None
            and _uuid(connection_id) != selected_connection_id
        ):
            return None
        connection = await session.get(
            ExternalConnection,
            selected_connection_id,
            populate_existing=True,
        )
        owner_id = _uuid(getattr(connection, "owner_user_id", None))
        if (
            not self._connection_is_active(connection)
            or _uuid(connection.id) != selected_connection_id
            or owner_id is None
            or (owner_user_id is not None and _uuid(owner_user_id) != owner_id)
        ):
            return None
        agent = await session.get(
            Agent,
            selected_agent_id,
            populate_existing=True,
        )
        if (
            agent is None
            or agent.state != "active"
            or _uuid(agent.id) != selected_agent_id
            or _uuid(agent.created_by) != owner_id
        ):
            return None
        current_agent_revision = await self._current_agent_revision(
            session, selected_agent_id
        )
        if (
            not self._agent_revision_is_valid(
                current_agent_revision,
                agent_id=selected_agent_id,
            )
            or (
                agent_revision_id is not None
                and _uuid(current_agent_revision.id) != _uuid(agent_revision_id)
            )
        ):
            return None
        return _CurrentAgentScanBinding(
            policy=policy,
            revision=revision,
            connection=connection,
            agent=agent,
            agent_revision=current_agent_revision,
        )

    async def _active_policy_ids(self, session: Any) -> list[Any]:
        return list((await session.scalars(select(AgentActionPolicy.id).where(
            AgentActionPolicy.state == "active").order_by(
            AgentActionPolicy.created_at.desc(), AgentActionPolicy.id))).all())

    async def discover(
        self,
        session: Any,
        *,
        now: datetime | None = None,
    ) -> list[ScanJobCandidate]:
        utc_now = self._now(now)
        # 巡回結果は接続ごとに1つしか持たない。同じ接続の応募条件が複数残っていても、
        # 新しい方だけを巡回する。
        bindings: dict[Any, _CurrentAgentScanBinding] = {}
        for policy_id in await self._active_policy_ids(session):
            binding = await self.selected_policy_binding(session, policy_id=policy_id)
            if binding is not None:
                bindings.setdefault(binding.connection.id, binding)
        results = []
        for binding in bindings.values():
            interval_minutes = scan_interval_minutes(binding.revision)
            bucket = int(utc_now.timestamp()) // (interval_minutes * 60)
            policy = binding.policy
            revision = binding.revision
            connection = binding.connection
            agent_revision = binding.agent_revision
            connection_id = str(connection.id)
            project_id = str(connection.project_id) if connection.project_id is not None else None
            source_revision = _source_revision(
                policy_id=policy.id,
                policy_revision_id=revision.id,
                policy_content_hash=revision.content_hash,
                agent_revision_id=agent_revision.id,
                bucket=bucket,
            )
            results.append(
                ScanJobCandidate(
                    source_id=connection_id,
                    source_revision=source_revision,
                    project_id=project_id,
                    assigned_agent_id=str(policy.agent_id),
                    agent_revision_id=str(agent_revision.id),
                    metadata={
                        "policy_id": str(policy.id),
                        "policy_revision_id": str(revision.id),
                        "policy_content_hash": str(revision.content_hash),
                        "connection_id": connection_id,
                        "owner_user_id": str(connection.owner_user_id),
                        "project_id": project_id,
                        "interval_minutes": interval_minutes,
                        "scan_bucket_start": datetime.fromtimestamp(bucket * interval_minutes * 60, timezone.utc).isoformat(),
                    },
                )
            )

        return results


__all__ = ["CrowdWorksAgentScanJobSource", "scan_interval_minutes"]
