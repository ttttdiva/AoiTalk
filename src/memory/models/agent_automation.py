"""応募条件とその版、チャット発言の記録。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship, synonym

from .base import Base


AGENT_AUTOMATION_EVENT_ACTOR_KINDS = ("human", "agent", "service", "system")
AGENT_ACTION_POLICY_STATES = ("draft", "active", "paused", "retired")


def _uuid(value: Any) -> str | None:
    return str(value) if value is not None else None


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


_SECRET_KEY_MARKERS = (
    "secret",
    "token",
    "password",
    "credential",
    "api_key",
    "apikey",
    "cookie",
    "authorization",
    "bearer",
    "private_key",
    "webhook",
)
_SECRET_VALUE_MARKERS = (
    "bearer ",
    "api_key=",
    "apikey=",
    "password=",
    "secret=",
    "token=",
    "authorization:",
)


def _safe_json(value: Any, *, depth: int = 0) -> Any:
    """Bound JSON projections without exposing credential-shaped leaves."""

    if depth > 5:
        return None
    if isinstance(value, dict):
        if len(value) > 64:
            return {}
        result: dict[str, Any] = {}
        for key, item in value.items():
            rendered = str(key)
            folded = rendered.casefold()
            if any(marker in folded for marker in _SECRET_KEY_MARKERS):
                continue
            result[rendered] = _safe_json(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_safe_json(item, depth=depth + 1) for item in list(value)[:128]]
    if isinstance(value, str):
        lowered = value.casefold()
        if any(marker in lowered for marker in _SECRET_VALUE_MARKERS):
            return "[REDACTED]"
        return value[:4096]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)


def _safe_text(value: Any, *, limit: int = 1200) -> str | None:
    rendered = str(value or "")
    if not rendered:
        return ""
    lowered = rendered.casefold()
    if any(marker in lowered for marker in _SECRET_KEY_MARKERS + _SECRET_VALUE_MARKERS):
        return "[REDACTED]"
    return rendered[:limit]


class AgentActionPolicy(Base):
    """Stable lifecycle row for one Agent authorization policy."""

    __tablename__ = "agent_action_policies"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id = Column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    display_name = Column(String(160), nullable=False)
    state = Column(String(16), nullable=False, default="draft", server_default="draft", index=True)
    version = Column(Integer, nullable=False, default=1, server_default="1")
    idempotency_key = Column(String(255), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"), index=True
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    __mapper_args__ = {"version_id_col": version}

    agent = relationship("Agent")
    revisions = relationship(
        "AgentActionPolicyRevision",
        back_populates="policy",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentActionPolicyRevision.version",
    )

    __table_args__ = (
        UniqueConstraint("agent_id", "idempotency_key", name="uq_agent_action_policies_idempotency"),
        CheckConstraint("version > 0", name="ck_agent_action_policies_version"),
        CheckConstraint(
            "state IN ('draft','active','paused','retired')",
            name="ck_agent_action_policies_state",
        ),
        CheckConstraint(
            "length(display_name) BETWEEN 1 AND 160",
            name="ck_agent_action_policies_display_name",
        ),
    )

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            "id": _uuid(self.id),
            "agent_id": _uuid(self.agent_id),
            "display_name": self.display_name,
            "state": self.state,
            "version": int(self.version or 1),
            "idempotency_key": self.idempotency_key,
            "created_by": _uuid(self.created_by),
            "created_at": _dt(self.created_at),
            "updated_at": _dt(self.updated_at),
        }

    to_dict = to_safe_dict


class AgentActionPolicyRevision(Base):
    """応募条件の1つの版。保存した版は書き換えない。"""

    __tablename__ = "agent_action_policy_revisions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        UUID(as_uuid=True),
        ForeignKey("agent_action_policies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version = Column(Integer, nullable=False)
    action_type = Column(String(80), nullable=False, index=True)
    connection_id = Column(
        UUID(as_uuid=True),
        ForeignKey("external_connections.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    constraints_json = Column(
        "constraints", JSON, nullable=False, default=dict, server_default=text("'{}'")
    )
    rate_limit_json = Column(
        "rate_limit", JSON, nullable=False, default=dict, server_default=text("'{}'")
    )
    content_hash = Column(String(64), nullable=False, index=True)
    idempotency_key = Column(String(255), nullable=False)
    created_by = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"), index=True
    )

    policy = relationship("AgentActionPolicy", back_populates="revisions")
    connection = relationship("ExternalConnection")

    constraints = synonym("constraints_json")
    rate_limit = synonym("rate_limit_json")

    __table_args__ = (
        UniqueConstraint("policy_id", "version", name="uq_agent_action_policy_revisions_version"),
        UniqueConstraint(
            "policy_id", "idempotency_key", name="uq_agent_action_policy_revisions_idempotency"
        ),
        CheckConstraint("version > 0", name="ck_agent_action_policy_revisions_version_positive"),
        CheckConstraint(
            "length(trim(action_type)) BETWEEN 1 AND 80 AND action_type = lower(action_type) AND action_type = trim(action_type) AND action_type NOT LIKE '% %'",
            name="ck_agent_action_policy_revisions_action_type",
        ),
        CheckConstraint(
            "length(content_hash) = 64",
            name="ck_agent_action_policy_revisions_content_hash",
        ),
        Index(
            "ix_agent_action_policy_revisions_policy_created",
            "policy_id",
            "created_at",
        ),
    )

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            "id": _uuid(self.id),
            "policy_id": _uuid(self.policy_id),
            "version": int(self.version or 1),
            "action_type": self.action_type,
            "connection_id": _uuid(self.connection_id),
            "constraints": _safe_json(self.constraints_json),
            "rate_limit": _safe_json(self.rate_limit_json),
            "content_hash": self.content_hash,
            "idempotency_key": self.idempotency_key,
            "created_by": _uuid(self.created_by),
            "created_at": _dt(self.created_at),
        }

    to_dict = to_safe_dict


class AgentAutomationEvent(Base):
    """Immutable trigger fact; it is deliberately not an execution queue."""

    __tablename__ = "agent_automation_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_type = Column(String(80), nullable=False, index=True)
    source_type = Column(String(80), nullable=False, index=True)
    source_id = Column(String(255), nullable=False, index=True)
    source_revision = Column(String(160), nullable=False, index=True)
    # Source identities are historical evidence, not ownership links. Keeping
    # them without FKs permits source deletion without rewriting this fact.
    project_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    space_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    conversation_session_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    actor_kind = Column(String(16), nullable=False, default="system", server_default="system")
    actor_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    service_actor_key = Column(String(120), nullable=True)
    safe_metadata_json = Column(
        "safe_metadata", JSON, nullable=False, default=dict, server_default=text("'{}'")
    )
    event_hash = Column(String(64), nullable=False, index=True)
    occurred_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"), index=True
    )
    created_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"), index=True
    )

    safe_metadata = synonym("safe_metadata_json")

    __table_args__ = (
        UniqueConstraint(
            "event_type",
            "source_type",
            "source_id",
            "source_revision",
            name="uq_agent_automation_events_source_identity",
        ),
        CheckConstraint("length(event_type) BETWEEN 1 AND 80", name="ck_agent_automation_events_event_type"),
        CheckConstraint("length(source_type) BETWEEN 1 AND 80", name="ck_agent_automation_events_source_type"),
        CheckConstraint("length(source_id) BETWEEN 1 AND 255", name="ck_agent_automation_events_source_id"),
        CheckConstraint(
            "length(source_revision) BETWEEN 1 AND 160",
            name="ck_agent_automation_events_source_revision",
        ),
        CheckConstraint(
            "actor_kind IN ('human','agent','service','system')",
            name="ck_agent_automation_events_actor_kind",
        ),
        CheckConstraint("length(event_hash) = 64", name="ck_agent_automation_events_event_hash"),
        CheckConstraint(
            "NOT (actor_id IS NOT NULL AND service_actor_key IS NOT NULL)",
            name="ck_agent_automation_events_actor_fields_xor",
        ),
        Index("ix_agent_automation_events_type_occurred", "event_type", "occurred_at"),
    )

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            "id": _uuid(self.id),
            "event_type": self.event_type,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "source_revision": self.source_revision,
            "project_id": _uuid(self.project_id),
            "space_id": _uuid(self.space_id),
            "conversation_session_id": _uuid(self.conversation_session_id),
            "actor_kind": self.actor_kind,
            "actor_id": _uuid(self.actor_id),
            "service_actor_key": self.service_actor_key,
            "safe_metadata": _safe_json(self.safe_metadata_json),
            "event_hash": self.event_hash,
            "occurred_at": _dt(self.occurred_at),
            "created_at": _dt(self.created_at),
        }

    to_dict = to_safe_dict


__all__ = [
    "AGENT_AUTOMATION_EVENT_ACTOR_KINDS",
    "AGENT_ACTION_POLICY_STATES",
    "AgentAutomationEvent",
    "AgentActionPolicy",
    "AgentActionPolicyRevision",
]
