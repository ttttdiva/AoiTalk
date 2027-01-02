"""Owner-private comprehensive personal health management models.

All sensitive health content (exam values, item names, meal descriptions,
notes, symptom details, attachment paths) is encrypted at rest using
record-specific AAD binding ``(table, column, user_id, row_id)``.
Row IDs must be assigned prior to encryption.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID as PyUUID, uuid4

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID

from ...security.field_crypto import decrypt_text_if_needed, encrypt_text
from .base import Base

DEFAULT_HEALTH_ALLOWED_DOMAINS: tuple[str, ...] = (
    "wearable",
    "checkups",
    "meals",
    "logs",
    "plans",
)


def health_record_aad(table_name: str, column_name: str, user_id: PyUUID, row_id: PyUUID) -> str:
    return f"{table_name}.{column_name}:{user_id}:{row_id}"


def encrypt_health_payload(
    table_name: str,
    user_id: PyUUID,
    row_id: PyUUID,
    payload: dict[str, Any],
    *,
    column_name: str = "payload_enc",
) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return encrypt_text(
        serialized,
        aad=health_record_aad(table_name, column_name, user_id, row_id),
    ) or ""


def decrypt_health_payload(
    table_name: str,
    user_id: PyUUID,
    row_id: PyUUID,
    ciphertext: str | None,
    *,
    column_name: str = "payload_enc",
) -> dict[str, Any]:
    if not ciphertext:
        return {}
    plain = decrypt_text_if_needed(
        ciphertext,
        aad=health_record_aad(table_name, column_name, user_id, row_id),
    )
    if not plain:
        return {}
    data = json.loads(plain)
    if not isinstance(data, dict):
        raise ValueError("invalid health payload")
    return data


class PersonalHealthCheckup(Base):
    """Health checkup / hospital exam record with encrypted item array."""

    __tablename__ = "personal_health_checkups"
    __table_args__ = (
        Index("ix_health_checkups_owner_date", "user_id", "exam_date"),
        Index("ix_health_checkups_owner_sha256", "user_id", "source_sha256"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    exam_date = Column(Date, nullable=False)
    exam_type = Column(String(40), nullable=False, default="annual")
    extraction_status = Column(String(24), nullable=False, default="manual")
    extraction_provider = Column(String(40), nullable=True)
    source_sha256 = Column(String(64), nullable=True)
    source_docs_node_id = Column(UUID(as_uuid=True), nullable=True)
    unread_pages = Column(JSON, nullable=False, default=list)
    payload_enc = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class PersonalHealthMeal(Base):
    """Optional meal log separating estimated and user-edited nutrition values."""

    __tablename__ = "personal_health_meals"
    __table_args__ = (
        Index("ix_health_meals_owner_date", "user_id", "eaten_date_jst"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_health_meals_owner_idempotency"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    eaten_at = Column(DateTime, nullable=False)
    eaten_date_jst = Column(Date, nullable=False)
    meal_slot = Column(String(24), nullable=False, default="other")
    estimation_status = Column(String(24), nullable=False, default="manual")
    confidence = Column(String(16), nullable=True)
    source_sha256 = Column(String(64), nullable=True)
    idempotency_key = Column(String(128), nullable=True)
    payload_enc = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class PersonalHealthLog(Base):
    """Owner self-reported condition, symptoms, weight, BP, medication, or notes."""

    __tablename__ = "personal_health_logs"
    __table_args__ = (
        Index("ix_health_logs_owner_date", "user_id", "logged_date_jst"),
        Index("ix_health_logs_owner_type", "user_id", "log_type"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_health_logs_owner_idempotency"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    logged_at = Column(DateTime, nullable=False)
    logged_date_jst = Column(Date, nullable=False)
    log_type = Column(String(32), nullable=False, default="condition")
    severity = Column(Integer, nullable=True)
    source = Column(String(16), nullable=False, default="web")
    idempotency_key = Column(String(128), nullable=True)
    payload_enc = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class PersonalHealthPlan(Base):
    """Unified health goals and checkup/recheck/clinic care plans."""

    __tablename__ = "personal_health_plans"
    __table_args__ = (
        Index("ix_health_plans_owner_kind", "user_id", "kind"),
        Index("ix_health_plans_owner_due", "user_id", "due_date"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_health_plans_owner_idempotency"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(24), nullable=False, default="goal")
    status = Column(String(24), nullable=False, default="active")
    due_date = Column(Date, nullable=True)
    remind_days_before = Column(Integer, nullable=False, default=14)
    related_checkup_id = Column(UUID(as_uuid=True), nullable=True)
    linked_task_id = Column(UUID(as_uuid=True), nullable=True)
    idempotency_key = Column(String(128), nullable=True)
    payload_enc = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class PersonalHealthPreference(Base):
    """Owner-controlled AI health reference permissions and notification opt-in."""

    __tablename__ = "personal_health_preferences"

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    ai_chat_enabled = Column(Boolean, nullable=False, default=True)
    allowed_domains = Column(JSON, nullable=False, default=lambda: list(DEFAULT_HEALTH_ALLOWED_DOMAINS))
    require_privacy_guard = Column(Boolean, nullable=False, default=False)
    insights_notifications_enabled = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
