import uuid
from datetime import datetime
from sqlalchemy import Column, DateTime, ForeignKey, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from .base import Base


class AppExternalWork(Base):
    __tablename__ = 'app_external_work'
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repo_id = Column(UUID(as_uuid=True), ForeignKey('app_repositories.id', ondelete='CASCADE'), nullable=False)
    owner_user_id = Column(UUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    branch = Column(Text, nullable=False)
    worktree = Column(Text)
    identity = Column(Text, nullable=False)
    task_id = Column(UUID(as_uuid=True), ForeignKey('tasks.id', ondelete='SET NULL'))
    agent = Column(String(255))
    state = Column(String(32), nullable=False, default='working')
    summary = Column(Text)
    reviewed_sha = Column(String(64))
    verification = Column(Text)
    operation_json = Column(JSON)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (UniqueConstraint('owner_user_id', 'repo_id', 'identity', name='uq_app_external_work_owner_repo_identity'),)
