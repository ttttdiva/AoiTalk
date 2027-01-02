"""Owner-scoped Drive scan intake state and document follow-up suggestions."""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer, JSON, String, Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID

from .base import Base


class GoogleDriveDocumentConnection(Base):
    """One owner's Drive authorization and the single scan folder it may read."""

    __tablename__ = "google_drive_document_connections"

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    account_id = Column(String(255), nullable=True)
    email = Column(String(255), nullable=True)
    access_token = Column(Text, nullable=True)
    refresh_token = Column(Text, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    oauth_state_hash = Column(String(64), nullable=True)
    oauth_verifier = Column(Text, nullable=True)
    oauth_expires_at = Column(DateTime, nullable=True)
    # Requested scope while consent is pending; granted scope afterwards.
    oauth_scope = Column(String(120), nullable=True)
    scope = Column(String(120), nullable=True)
    folder_id = Column(String(255), nullable=True)
    folder_name = Column(String(255), nullable=True)
    # "ai" = complimentary document vision route, "local" = this PC's OCR only.
    recognition = Column(String(16), nullable=False, default="local")
    trash_enabled = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=False)
    last_attempt_at = Column(DateTime, nullable=True)
    last_sync_at = Column(DateTime, nullable=True)
    # UTC cut-off fixed at the first activation; files created before it are preexisting.
    intake_started_at = Column(DateTime, nullable=True)
    sync_status = Column(String(40), nullable=False, default="idle")


class GoogleDriveDocumentReceipt(Base):
    """Durable outcome of one (Drive file, content revision)."""

    __tablename__ = "google_drive_document_receipts"
    __table_args__ = (
        UniqueConstraint("user_id", "account_id", "file_id", "revision", name="uq_drive_document_receipt_revision"),
        Index("ix_drive_document_receipt_owner", "user_id", "updated_at"),
        CheckConstraint(
            "status IN ('excluded','pending','importing','stored','failed','missing')",
            name="ck_drive_document_receipt_status",
        ),
        CheckConstraint(
            "trash_status IN ('none','pending','trashing','trashed','blocked')",
            name="ck_drive_document_receipt_trash_status",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_id = Column(String(255), nullable=False)
    folder_id = Column(String(255), nullable=False)
    file_id = Column(String(255), nullable=False)
    revision = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)
    mime_type = Column(String(120), nullable=False)
    size_bytes = Column(Integer, nullable=False, default=0)
    sha256 = Column(String(64), nullable=True)
    status = Column(String(16), nullable=False, default="pending")
    # True when an earlier revision of the same Drive file was already received.
    replacement = Column(Boolean, nullable=False, default=False)
    duplicate = Column(Boolean, nullable=False, default=False)
    # The file was in the folder before intake started: never trashed, even when
    # the owner asks for it to be imported later.
    preexisting = Column(Boolean, nullable=False, default=False)
    error_message = Column(String(200), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=True)
    topic_node_id = Column(UUID(as_uuid=True), ForeignKey("knowledge_nodes.id", ondelete="SET NULL"), nullable=True)
    document_sha256 = Column(String(64), nullable=True)
    # Preservation (all original pages re-read) and OCR coverage are independent.
    preserved_at = Column(DateTime, nullable=True)
    ocr_coverage = Column(JSON, nullable=False, default=dict)
    trash_status = Column(String(16), nullable=False, default="none")
    trash_reason = Column(String(80), nullable=True)
    trashed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class PersonalDocumentFollowup(Base):
    """A printed deadline or suggested recheck; it becomes a Task only by the owner's action."""

    __tablename__ = "personal_document_followups"
    __table_args__ = (
        UniqueConstraint("topic_node_id", "field_key", "kind", name="uq_personal_document_followup"),
        Index("ix_personal_document_followup_owner", "owner_user_id", "status", "suggested_date"),
        CheckConstraint("kind IN ('printed_deadline','suggested_recheck')", name="ck_personal_document_followup_kind"),
        CheckConstraint("status IN ('open','accepted','dismissed')", name="ck_personal_document_followup_status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    topic_node_id = Column(UUID(as_uuid=True), ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False)
    field_key = Column(String(80), nullable=False)
    kind = Column(String(24), nullable=False)
    suggested_date = Column(Date, nullable=False)
    printed_date = Column(Date, nullable=False)
    document_name = Column(String(120), nullable=False)
    field_label = Column(String(40), nullable=False)
    page_index = Column(Integer, nullable=False, default=1)
    # Printed text basis for deadlines, stated reason for suggested rechecks.
    basis = Column(Text, nullable=False)
    action = Column(String(120), nullable=False)
    status = Column(String(16), nullable=False, default="open")
    task_id = Column(UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
