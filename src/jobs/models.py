"""Persistent Job, delivery and agent-memory records."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, CheckConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from src.memory.models.base import Base


class AgentJob(Base):
    __tablename__ = "agent_jobs"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(String(200), nullable=False, index=True)
    owner_agent_id = Column(UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True, index=True)
    origin_kind = Column(String(32), nullable=False)
    origin_ref = Column(String(255), nullable=False)
    origin_step_id = Column(UUID(as_uuid=True), nullable=True)
    project_id = Column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    title = Column(String(255), nullable=False)
    goal = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="queued", server_default=text("'queued'"), index=True)
    dossier_json = Column(JSON, nullable=False, default=dict)
    workspace_json = Column(JSON, nullable=False, default=dict)
    budget_json = Column(JSON, nullable=False, default=dict)
    usage_json = Column(JSON, nullable=False, default=dict)
    result_summary = Column(Text)
    result_json = Column(JSON)
    idempotency_key = Column(String(255))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    started_at = Column(DateTime)
    terminal_at = Column(DateTime)
    memory_summarized_at = Column(DateTime)
    cancelled_by_user_id = Column(String(200))
    __table_args__ = (UniqueConstraint("owner_user_id", "idempotency_key", name="uq_agent_jobs_owner_idempotency"),)


class AgentJobStopRequest(Base):
    """Durable stop request stored outside ``agent_jobs`` row locks."""
    __tablename__ = "agent_job_stop_requests"
    job_id = Column(UUID(as_uuid=True), primary_key=True)
    owner_user_id = Column(String(255), nullable=False)
    requested_by = Column(String(255), nullable=False)
    requested_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("timezone('utc', now())"))
    source = Column(String(40), nullable=False)


# edition:personal begin personal-ai
class AgentJobMuseBinding(Base):
    __tablename__ = "agent_job_muse_bindings"
    binding_key = Column(UUID(as_uuid=True), primary_key=True)
    job_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    binding = Column(JSON(none_as_null=True), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
# edition:personal end personal-ai


class AgentJobArtifact(Base):
    __tablename__ = "agent_job_artifacts"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    step_id = Column(UUID(as_uuid=True), ForeignKey("agent_work_items.id"), nullable=True)
    attempt_id = Column(UUID(as_uuid=True), ForeignKey("agent_runs.id"), nullable=True)
    kind = Column(String(32), nullable=False)
    title = Column(String(255), nullable=False)
    content = Column(Text)
    path = Column(Text)
    sha256 = Column(String(64))
    metadata_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    __table_args__ = (CheckConstraint("content IS NULL OR length(content) <= 65536", name="ck_agent_job_artifacts_content_length"),)


class AgentJobToolResult(Base):
    """Private oversized result, accessed only through an authorized Job Attempt."""

    __tablename__ = "agent_job_tool_results"
    id = Column(UUID(as_uuid=True), primary_key=True)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False)
    step_id = Column(UUID(as_uuid=True), ForeignKey("agent_work_items.id", ondelete="CASCADE"), nullable=False)
    attempt_id = Column(UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False)
    tool = Column(String(160), nullable=False)
    selectors = Column(JSON, nullable=False)
    result_bytes = Column(Integer, nullable=False)
    payload = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("timezone('utc', now())"))

    __table_args__ = (Index("ix_agent_job_tool_results_scope", "job_id", "step_id", "created_at", "id"),)


class AgentJobDiscovery(Base):
    """Server-observed resources discovered by tools during a Job tree."""

    __tablename__ = "agent_job_discoveries"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    root_job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False)
    attempt_id = Column(UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False)
    resource_kind = Column(String(32), nullable=False)
    resource_id = Column(UUID(as_uuid=True), nullable=False)
    project_id = Column(UUID(as_uuid=True), nullable=True)
    tool = Column(String(160), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))

    __table_args__ = (
        UniqueConstraint("root_job_id", "resource_kind", "resource_id", name="uq_agent_job_discoveries_root_resource"),
        Index("ix_agent_job_discoveries_root_kind", "root_job_id", "resource_kind"),
    )


class AgentJobDelivery(Base):
    __tablename__ = "agent_job_deliveries"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    step_id = Column(UUID(as_uuid=True), ForeignKey("agent_work_items.id"))
    target_kind = Column(String(32), nullable=False)
    target_ref = Column(String(255), nullable=False)
    kind = Column(String(32), nullable=False)
    state = Column(String(32), nullable=False, default="pending", server_default=text("'pending'"), index=True)
    payload_json = Column(JSON, nullable=False, default=dict)
    attempts = Column(Integer, nullable=False, default=0, server_default=text("0"))
    lease_owner = Column(String(128))
    lease_expires_at = Column(DateTime)
    delivered_at = Column(DateTime)
    error = Column(Text)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))


class AgentMemory(Base):
    __tablename__ = "agent_memories"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id = Column(UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(32), nullable=False)
    content = Column(Text, nullable=False)
    source_job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="SET NULL"))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))


class AgentJobEvent(Base):
    __tablename__ = "agent_job_events"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    sequence = Column(Integer, nullable=False)
    event_type = Column(String(80), nullable=False)
    from_status = Column(String(32))
    to_status = Column(String(32))
    step_id = Column(UUID(as_uuid=True), ForeignKey("agent_work_items.id"))
    attempt_id = Column(UUID(as_uuid=True), ForeignKey("agent_runs.id"))
    payload_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    __table_args__ = (UniqueConstraint("job_id", "sequence", name="uq_agent_job_events_sequence"),)


class TaskJobLink(Base):
    """The formal link of a Task to the Jobs that work on it (one Task may have several Jobs).

    ``origin`` says how the link was made: ``chat`` (the owner's request delegated from a chat), ``child`` (a child
    Job of a linked Job), ``scheduler`` (the Task scheduler started the Job for an assigned Task) or ``recorder``
    (the recorder attached the Job to an earlier Task, or split one request into this Task).  ``job_status`` is the
    Job status last projected onto the Task.  The scheduler keeps its retry and revision bookkeeping here.
    """
    __tablename__ = "task_job_links"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id = Column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    origin = Column(String(32), nullable=False)
    origin_session_id = Column(String(255), index=True)
    job_status = Column(String(32), nullable=False, default="queued", server_default=text("'queued'"))
    source_revision = Column(String(255))
    content_revision = Column(String(255))
    auto_retries = Column(Integer, nullable=False, default=0, server_default=text("0"))
    next_retry_at = Column(DateTime)
    blocked_reason = Column(Text)
    #: The Job's failure summary when ``blocked_reason`` was set (a different later failure replaces the reason).
    blocked_summary = Column(Text)
    stalled_notified_at = Column(DateTime)
    #: What has already been written to the Task's progress record (workspace, integration stage, artifact count).
    progress_state = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    __table_args__ = (UniqueConstraint("task_id", "job_id", name="uq_task_job_links_task_job"),)


class AgentJobDocsNode(Base):
    """A Docs node the recorder wrote from a Job's result (with the Task it was written for)."""
    __tablename__ = "agent_job_docs_nodes"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    knowledge_node_id = Column(UUID(as_uuid=True), ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id = Column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    __table_args__ = (UniqueConstraint("job_id", "knowledge_node_id", name="uq_agent_job_docs_nodes"),)


class ModelPriorityRule(Base):
    """Owner-scoped temporary routing preference or avoidance for a ledger row and use."""
    __tablename__ = "model_priority_rules"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(String(200), nullable=False, index=True)
    ledger_id = Column(String(64), nullable=False)
    use = Column(String(32), nullable=False)
    direction = Column(String(16), nullable=False, default="prefer", server_default=text("'prefer'"))
    rank = Column(Integer, nullable=True)
    effort = Column(String(32), nullable=True)
    expires_at = Column(DateTime, nullable=True)
    until_reset = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    reason = Column(Text, nullable=False, default="", server_default=text("''"))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP"))
    __table_args__ = (
        CheckConstraint("direction IN ('prefer', 'avoid')", name="ck_model_priority_rules_direction"),
        UniqueConstraint("owner_user_id", "ledger_id", "use", name="uq_model_priority_rules_owner_target"),
    )
