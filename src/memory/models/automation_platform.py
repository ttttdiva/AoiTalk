"""Durable automation definitions and dispatch receipts."""
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from .base import Base, _encrypted_json_property


class AutomationSourceOutbox(Base):
    """Committed source facts awaiting transactional fan-out, not a Job queue."""
    __tablename__ = "automation_source_outbox"
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    event_type = Column(String(32), nullable=False)
    owner_user_id = Column(String(200), nullable=False)
    project_id = Column(UUID(as_uuid=True), nullable=True)
    entity_id = Column(UUID(as_uuid=True), nullable=False)
    detail = Column(String(100), nullable=True)
    occurred_at = Column(DateTime, nullable=False)


class AutomationDefinition(Base):
    __tablename__ = "automation_definitions"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(String(200), nullable=False)
    system_key = Column(String(160), nullable=True)
    name = Column(String(255), nullable=False)
    _spec_json = Column("spec_json", JSON, nullable=False, default=dict)
    spec = _encrypted_json_property("_spec_json", "automation_definitions.spec_json")
    enabled = Column(Boolean, nullable=False, default=True)
    trigger_kind = Column(String(20), nullable=False)
    next_run_at = Column(DateTime, nullable=True)
    source_cursor = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    deleted_at = Column(DateTime, nullable=True)
    __table_args__ = (UniqueConstraint("owner_user_id", "system_key", name="uq_automation_owner_system"), Index("ix_automation_due", "enabled", "next_run_at"), Index("ix_automation_owner", "owner_user_id"))


class AutomationRun(Base):
    __tablename__ = "automation_runs"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    definition_id = Column(UUID(as_uuid=True), ForeignKey("automation_definitions.id", ondelete="CASCADE"), nullable=False)
    trigger_key = Column(String(255), nullable=False)
    source = Column(String(20), nullable=False)
    scheduled_for = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    available_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    state = Column(String(24), nullable=False, default="pending")
    lease_until = Column(DateTime, nullable=True)
    lease_token = Column(UUID(as_uuid=True), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    finished_at = Column(DateTime, nullable=True)
    card_id = Column(UUID(as_uuid=True), nullable=True)
    error = Column(Text, nullable=True)
    _context_json = Column("context_json", JSON, nullable=False, default=dict)
    context = _encrypted_json_property("_context_json", "automation_runs.context_json")
    __table_args__ = (UniqueConstraint("definition_id", "trigger_key", name="uq_automation_run_trigger"), Index("ix_automation_run_claim", "state", "available_at", "lease_until"), Index("ix_automation_run_definition", "definition_id", "created_at"))
