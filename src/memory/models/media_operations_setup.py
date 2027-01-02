"""MediaOps WS2 persistence: bulk Persona drafts and Platform Accounts."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any, Dict

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from .base import Base


class DraftFactState(str, Enum):
    EXPLICIT = "explicit"
    INFERRED = "inferred"
    UNKNOWN = "unknown"


DRAFT_FACT_STATE_VALUES = tuple(value.value for value in DraftFactState)


class PlatformCapabilityStatus(str, Enum):
    UNKNOWN = "unknown"
    AVAILABLE = "available"
    UNSUPPORTED = "unsupported"


PLATFORM_CAPABILITY_STATUS_VALUES = tuple(
    value.value for value in PlatformCapabilityStatus
)


class PlatformCredentialStatus(str, Enum):
    UNKNOWN = "unknown"
    NOT_CONFIGURED = "not_configured"
    CONFIGURED = "configured"
    INVALID = "invalid"


PLATFORM_CREDENTIAL_STATUS_VALUES = tuple(
    value.value for value in PlatformCredentialStatus
)


_PLATFORM_COLUMNS: tuple[tuple[str, str], ...] = (
    ("x", "platform_x"),
    ("pixiv", "platform_pixiv"),
    ("dlsite", "platform_dlsite"),
    ("patreon", "platform_patreon"),
    ("youtube", "platform_youtube"),
    ("instagram", "platform_instagram"),
    ("fanza", "platform_fanza"),
    ("tiktok", "platform_tiktok"),
)


def _uuid(value: Any) -> str | None:
    return str(value) if value is not None else None


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _fact(
    *,
    state: str,
    value: Any,
    evidence: str | None,
) -> dict[str, Any]:
    return {
        "state": state,
        "value": value,
        "evidence": evidence,
    }


class PlatformAccount(Base):
    """Stable external platform account identity without credentials."""

    __tablename__ = "media_platform_accounts"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    owner_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = Column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    persona_id = Column(
        UUID(as_uuid=True),
        ForeignKey("media_personas.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    connection_id = Column(
        UUID(as_uuid=True),
        ForeignKey("external_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    account_type = Column(String(32), nullable=False, default="profile", server_default="profile")
    remote_url = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="active", server_default="active", index=True)
    platform = Column(
        String(16),
        nullable=False,
        index=True,
    )
    account_ref = Column(
        String(255),
        nullable=False,
    )
    create_hash = Column(
        String(64),
        nullable=False,
        index=True,
    )
    idempotency_key = Column(
        String(255),
        nullable=False,
    )
    created_by = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        index=True,
    )

    __table_args__ = (
        CheckConstraint(
            "platform IN "
            "('x', 'pixiv', 'dlsite', 'patreon', 'youtube', 'instagram', 'fanza', 'tiktok')",
            name="ck_media_platform_accounts_platform",
        ),
        CheckConstraint(
            "length(create_hash) = 64",
            name="ck_media_platform_accounts_create_hash",
        ),
        CheckConstraint(
            "status IN ('active', 'paused')",
            name="ck_media_platform_accounts_status",
        ),
        Index(
            "ix_media_platform_accounts_owner_project",
            "owner_user_id",
            "project_id",
        ),
        Index(
            "uq_media_platform_accounts_personal_identity",
            "owner_user_id",
            "platform",
            "account_ref",
            unique=True,
            postgresql_where=text("project_id IS NULL"),
            sqlite_where=text("project_id IS NULL"),
        ),
        Index(
            "uq_media_platform_accounts_project_identity",
            "project_id",
            "platform",
            "account_ref",
            unique=True,
            postgresql_where=text("project_id IS NOT NULL"),
            sqlite_where=text("project_id IS NOT NULL"),
        ),
        Index(
            "uq_media_platform_accounts_personal_x_identity_casefold",
            "owner_user_id",
            func.lower(account_ref),
            unique=True,
            postgresql_where=text("project_id IS NULL AND platform = 'x'"),
            sqlite_where=text("project_id IS NULL AND platform = 'x'"),
        ),
        Index(
            "uq_media_platform_accounts_project_x_identity_casefold",
            "project_id",
            func.lower(account_ref),
            unique=True,
            postgresql_where=text("project_id IS NOT NULL AND platform = 'x'"),
            sqlite_where=text("project_id IS NOT NULL AND platform = 'x'"),
        ),
        Index(
            "uq_media_platform_accounts_personal_idempotency",
            "owner_user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("project_id IS NULL"),
            sqlite_where=text("project_id IS NULL"),
        ),
        Index(
            "uq_media_platform_accounts_project_idempotency",
            "project_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("project_id IS NOT NULL"),
            sqlite_where=text("project_id IS NOT NULL"),
        ),
        Index(
            "uq_media_platform_accounts_connection_id",
            "connection_id",
            unique=True,
            postgresql_where=text("connection_id IS NOT NULL"),
            sqlite_where=text("connection_id IS NOT NULL"),
        ),
    )

    @property
    def owner_id(self):
        return self.owner_user_id

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            "id": _uuid(self.id),
            "owner_user_id": _uuid(self.owner_user_id),
            "project_id": _uuid(self.project_id),
            "persona_id": _uuid(self.persona_id),
            "connection_id": _uuid(self.connection_id),
            "account_type": self.account_type,
            "remote_url": self.remote_url,
            "status": self.status,
            "platform": self.platform,
            "account_ref": self.account_ref,
            "create_hash": self.create_hash,
            "created_by": _uuid(self.created_by),
            "created_at": _dt(self.created_at),
        }

    to_dict = to_safe_dict


class PlatformAccountRevision(Base):
    """Immutable capability/credential-status revision."""

    __tablename__ = "media_platform_account_revisions"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    platform_account_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "media_platform_accounts.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    owner_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = Column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    version = Column(
        Integer,
        nullable=False,
    )
    display_name = Column(
        String(255),
        nullable=False,
    )
    publish_capability = Column(
        String(16),
        nullable=False,
    )
    media_capability = Column(
        String(16),
        nullable=False,
    )
    analytics_capability = Column(
        String(16),
        nullable=False,
    )
    credential_status = Column(
        String(24),
        nullable=False,
    )
    remote_url = Column(Text, nullable=True)
    adapter_ref = Column(String(164), nullable=True)
    content_hash = Column(
        String(64),
        nullable=False,
        index=True,
    )
    idempotency_key = Column(
        String(255),
        nullable=True,
    )
    created_by = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        index=True,
    )

    __table_args__ = (
        CheckConstraint(
            "version > 0",
            name="ck_media_platform_account_revisions_version",
        ),
        CheckConstraint(
            "publish_capability IN "
            "('unknown', 'available', 'unsupported')",
            name="ck_media_platform_account_revisions_publish",
        ),
        CheckConstraint(
            "media_capability IN "
            "('unknown', 'available', 'unsupported')",
            name="ck_media_platform_account_revisions_media",
        ),
        CheckConstraint(
            "analytics_capability IN "
            "('unknown', 'available', 'unsupported')",
            name="ck_media_platform_account_revisions_analytics",
        ),
        CheckConstraint(
            "credential_status IN "
            "('unknown', 'not_configured', 'configured', 'invalid')",
            name="ck_media_platform_account_revisions_credentials",
        ),
        CheckConstraint(
            "length(content_hash) = 64",
            name="ck_media_platform_account_revisions_hash",
        ),
        UniqueConstraint(
            "platform_account_id",
            "version",
            name="uq_media_platform_account_revisions_version",
        ),
        UniqueConstraint(
            "platform_account_id",
            "idempotency_key",
            name="uq_media_platform_account_revisions_idempotency",
        ),
        Index(
            "ix_media_platform_account_revisions_owner_project",
            "owner_user_id",
            "project_id",
        ),
    )

    @property
    def owner_id(self):
        return self.owner_user_id

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            "id": _uuid(self.id),
            "platform_account_id": _uuid(
                self.platform_account_id
            ),
            "owner_user_id": _uuid(self.owner_user_id),
            "project_id": _uuid(self.project_id),
            "version": int(self.version),
            "display_name": self.display_name,
            "publish_capability": self.publish_capability,
            "media_capability": self.media_capability,
            "analytics_capability": self.analytics_capability,
            "credential_status": self.credential_status,
            "remote_url": self.remote_url,
            "adapter_ref": self.adapter_ref,
            "content_hash": self.content_hash,
            "created_by": _uuid(self.created_by),
            "created_at": _dt(self.created_at),
        }

    to_dict = to_safe_dict
