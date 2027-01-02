"""Persistent ledger for shared resource scheduling."""
from datetime import datetime
from sqlalchemy import Column, DateTime, Float, Integer, JSON, String, Text
from .base import Base


class Resource(Base):
    __tablename__ = 'shared_resources'
    id = Column(String(200), primary_key=True)
    kind = Column(String(40), nullable=False)
    name = Column(String(200), nullable=False)
    mode = Column(String(20), nullable=False)
    slots = Column(Float, nullable=False)
    vram_mb = Column(Integer, nullable=False, default=0)
    snapshot = Column(JSON, nullable=True)
    snapshot_at = Column(DateTime, nullable=True)
    details = Column(JSON, nullable=False, default=dict)


class ResourceRequest(Base):
    __tablename__ = 'shared_resource_requests'
    id = Column(String(200), primary_key=True)
    owner = Column(String(200), nullable=False)
    needs = Column(JSON, nullable=False)
    metadata_json = Column(JSON, nullable=False, default=dict)
    state = Column(String(20), nullable=False, index=True)
    requested_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    acquired_at = Column(DateTime, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    progress_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    released_at = Column(DateTime, nullable=True)
    end_reason = Column(String(100), nullable=True)
    evidence = Column(JSON, nullable=True)


class ResourceEvent(Base):
    __tablename__ = 'shared_resource_events'
    id = Column(Integer, primary_key=True, autoincrement=True)
    request_id = Column(String(200), nullable=False, index=True)
    event = Column(String(40), nullable=False)
    at = Column(DateTime, nullable=False, default=datetime.utcnow)
    data = Column(JSON, nullable=True)
