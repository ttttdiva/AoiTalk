"""Private, owner-scoped Google Drive health export storage."""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from .base import Base


class GoogleDriveHealthConnection(Base):
    __tablename__ = "google_drive_health_connections"

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    account_id = Column(String(255), nullable=True)
    email = Column(String(255), nullable=True)
    access_token = Column(Text, nullable=True)
    refresh_token = Column(Text, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    oauth_state_hash = Column(String(64), nullable=True)
    oauth_verifier = Column(Text, nullable=True)
    oauth_expires_at = Column(DateTime, nullable=True)
    folder_ids = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=False)
    last_attempt_at = Column(DateTime, nullable=True)
    last_sync_at = Column(DateTime, nullable=True)
    sync_status = Column(String(40), nullable=False, default="idle")
    last_complete_scan = Column(Text, nullable=True)


class GoogleDriveHealthExport(Base):
    __tablename__ = "google_drive_health_exports"
    __table_args__ = (
        UniqueConstraint("user_id", "account_id", "file_id", "version", name="uq_health_drive_export_version"),
        Index("ix_health_drive_export_owner", "user_id", "account_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_id = Column(String(255), nullable=False)
    file_id = Column(String(255), nullable=False)
    version = Column(String(80), nullable=False)
    name = Column(String(255), nullable=False)
    modified_at = Column(DateTime, nullable=False)
    payload = Column(Text, nullable=False)
    imported_at = Column(DateTime, nullable=False, default=datetime.utcnow)
