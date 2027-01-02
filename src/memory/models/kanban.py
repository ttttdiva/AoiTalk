"""The kanban: what a chat is as a piece of work. Who works on it and what they say stands in ``chats.py``."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID

from .base import Base


class KanbanCard(Base):
    __tablename__ = "kanban_cards"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    #: The same request never makes a second card.
    key = Column(String(255), nullable=False)
    #: Who asked: a Task, a conversation, an automation, the plugin or an app of AoiTalk.
    source = Column(String(32), nullable=False)
    source_ref = Column(String(255), nullable=True)
    task_id = Column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    project_id = Column(UUID(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    #: The chat this work is done in: its people, words and results. None: upkeep, or a part of an older card.
    chat_id = Column(UUID(as_uuid=True), ForeignKey("conversation_sessions.id", ondelete="SET NULL"), nullable=True)
    #: The chat an older card became a part of. It is never shown on its own.
    folded_into = Column(UUID(as_uuid=True), ForeignKey("conversation_sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    #: The other conversation the outcome is told in. A deleted one leaves the card alone.
    conversation_id = Column(UUID(as_uuid=True), nullable=True)
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=False, default="")
    folder = Column(Text, nullable=True)
    #: The card's own checkout of a Git folder: path, branch, base commit.
    worktree = Column(JSON, nullable=True)
    #: A named external assignee. Empty: AoiDots itself.
    assignee = Column(String(32), nullable=True)
    route = Column(JSON, nullable=True)
    options = Column(JSON, nullable=False, default=dict)
    priority = Column(Integer, nullable=False, default=0, server_default=text("0"))
    #: queued, running, blocked, done, failed, cancelled.
    status = Column(String(16), nullable=False, default="queued", server_default=text("'queued'"))
    attempts = Column(Integer, nullable=False, default=0, server_default=text("0"))
    run_id = Column(String(64), nullable=True)
    summary = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    result = Column(JSON, nullable=True)
    #: How often the work was taken up. Going on after it was over is another time, with an outcome of its own.
    round = Column(Integer, nullable=False, default=1, server_default=text("1"))
    #: The status whose outcome its source has already taken over. Empty again when the work goes on.
    told_status = Column(String(16), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("owner_id", "key", name="uq_kanban_cards_owner_key"),
        UniqueConstraint("chat_id", name="uq_kanban_cards_chat"),
        Index("ix_kanban_cards_status_priority", "status", "priority", "created_at"),
        Index("ix_kanban_cards_owner_created", "owner_id", "created_at"),
        Index("ix_kanban_cards_task", "task_id"),
        Index("ix_kanban_cards_source", "source", "source_ref"),
    )


class CardSkill(Base):
    """A reusable procedure. A legacy generated text alone is not evidence of reuse."""

    __tablename__ = "card_skills"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(80), nullable=False)
    #: The work it is for. Who gets it is decided from this.
    occasion = Column(Text, nullable=False)
    steps = Column(Text, nullable=False)
    #: The card it was learned on, and the model that wrote it.
    source_card_id = Column(UUID(as_uuid=True), ForeignKey("kanban_cards.id", ondelete="SET NULL"), nullable=True)
    model = Column(String(200), nullable=True)
    #: Versioned read-only tool flow, applicability, independent sources and assessed outcomes.
    evidence = Column(JSON, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    #: Why it was put aside without the owner: failing, idle or full.
    off_reason = Column(String(16), nullable=True)
    given = Column(Integer, nullable=False, default=0, server_default=text("0"))
    helped = Column(Integer, nullable=False, default=0, server_default=text("0"))
    #: Cards in a row that stumbled although they had it.
    missed = Column(Integer, nullable=False, default=0, server_default=text("0"))
    last_given_at = Column(DateTime, nullable=True)
    #: The owner's own wording. No model writes over it.
    edited_at = Column(DateTime, nullable=True)
    #: Removed by the owner. The name and the occasion stay, so that it is not written again.
    removed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_card_skills_owner", "owner_id", "removed_at"),)

    @property
    def outcome_rates(self) -> dict[str, float]:
        """Only assessed uses count. A skipped, pending or interrupted delivery isn't a failure."""
        counts = {key: (self.evidence or {}).get(key, 0) for key in ("success", "failure", "mismatch")}
        total = sum(counts.values())
        return {key: count / total for key, count in counts.items()} if total else {}
