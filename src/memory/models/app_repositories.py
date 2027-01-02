"""Owner-scoped repository registry."""
import uuid
from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from .base import Base


class AppRepository(Base):
    __tablename__ = 'app_repositories'
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(UUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    kind = Column(String(16), nullable=False)
    path = Column(Text, nullable=False)
    identity = Column(Text, nullable=False)
    observed_identity = Column(Text, nullable=True)
    app_id = Column(UUID(as_uuid=True), ForeignKey('apps.id', ondelete='CASCADE'), nullable=True)
    archived = Column(Boolean, nullable=False, default=False)
    manual = Column(Boolean, nullable=False, default=False)
    scan_error = Column(Text, nullable=True)
    default_branch = Column(String(255), nullable=True)
    auto_integrate = Column(Boolean, nullable=False, default=True)
    push_after_merge = Column(Boolean, nullable=False, default=False)
    integration_fallback_agent_id = Column(
        UUID(as_uuid=True),
        ForeignKey('agents.id', name='fk_app_repositories_integration_fallback_agent', ondelete='SET NULL'),
        nullable=True,
    )
    integration_fallback_after_minutes = Column(Integer, nullable=False, default=30, server_default=text('30'))
    __table_args__ = (
        UniqueConstraint('owner_user_id', 'identity', name='uq_app_repositories_owner_identity'),
        CheckConstraint(
            'integration_fallback_after_minutes BETWEEN 1 AND 45',
            name='ck_app_repositories_integration_fallback_minutes',
        ),
    )


class AppRepositoryParent(Base):
    __tablename__ = 'app_repository_parents'
    parent_id = Column(UUID(as_uuid=True), ForeignKey('app_repositories.id', ondelete='CASCADE'), primary_key=True)
    repository_id = Column(UUID(as_uuid=True), ForeignKey('app_repositories.id', ondelete='CASCADE'), primary_key=True)
    excluded = Column(Boolean, nullable=False, default=False)
