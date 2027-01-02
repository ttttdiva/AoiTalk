"""個人版の受付台帳・訂正ヒント・人物エンティティ。

クリップ取り込みの単一入口に投げ込まれた原本は不変保存し、判定結果と振り分け先だけを
台帳に残す。本文・抽出テキスト・人物情報は他の個人台帳と同じく列単位で暗号化する。
検索は利用者自身の行を復号してから行う（件数は個人利用の範囲に収まる）。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID

from .base import Base, _encrypted_json_property, _encrypted_text_property

INTAKE_STATUSES = ("processing", "routed", "needs_review", "duplicate", "corrected", "failed")
INTAKE_ROUTE_KINDS = ("finance_receipt", "person", "docs", "files", "unknown")


class PersonalClipIntakeRecord(Base):
    __tablename__ = "personal_clip_intake_records"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    original_sha256 = Column(String(64), nullable=False)
    original_filename = Column(String(255), nullable=False, default="")
    original_mime = Column(String(128), nullable=False, default="application/octet-stream")
    original_byte_size = Column(BigInteger, nullable=False, default=0)
    # ``originals/`` 以下の相対パス。原本は上書きしない。
    original_storage_path = Column(String(500), nullable=False)
    item_kind = Column(String(16), nullable=False, default="file")
    source_label = Column(String(64), nullable=False, default="")
    _source_text = Column("source_text", Text, nullable=False, default="")
    source_text = _encrypted_text_property("_source_text", "personal_clip_intake_records.source_text")
    _extracted_text = Column("extracted_text", Text, nullable=False, default="")
    extracted_text = _encrypted_text_property("_extracted_text", "personal_clip_intake_records.extracted_text")
    route_kind = Column(String(32), nullable=False, default="unknown")
    sub_kind = Column(String(16), nullable=False, default="")
    destination_id = Column(String(200), nullable=False, default="")
    destination_url = Column(String(1000), nullable=False, default="")
    destination_label = Column(String(300), nullable=False, default="")
    _destination_meta_json = Column("destination_meta_json", JSON, nullable=False, default=dict)
    destination_meta_json = _encrypted_json_property(
        "_destination_meta_json", "personal_clip_intake_records.destination_meta_json"
    )
    confidence = Column(Float, nullable=False, default=0.0)
    model_used = Column(String(200), nullable=False, default="")
    reason = Column(String(1000), nullable=False, default="")
    status = Column(String(16), nullable=False, default="processing")
    review_reason = Column(String(64), nullable=False, default="")
    _task_candidates_json = Column("task_candidates_json", JSON, nullable=False, default=list)
    task_candidates_json = _encrypted_json_property(
        "_task_candidates_json", "personal_clip_intake_records.task_candidates_json"
    )
    _correction_history_json = Column("correction_history_json", JSON, nullable=False, default=list)
    correction_history_json = _encrypted_json_property(
        "_correction_history_json", "personal_clip_intake_records.correction_history_json"
    )
    # 同じジョブの再試行と、別投入の重複を区別する。
    intake_job_id = Column(UUID(as_uuid=True), nullable=True)
    duplicate_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("owner_user_id", "original_sha256", name="uq_personal_clip_intake_owner_sha"),
        CheckConstraint(
            "status IN ('processing','routed','needs_review','duplicate','corrected','failed')",
            name="ck_personal_clip_intake_status",
        ),
        Index("ix_personal_clip_intake_owner_created", "owner_user_id", "created_at", "id"),
        Index("ix_personal_clip_intake_owner_status", "owner_user_id", "status"),
    )


class PersonalClipIntakeHint(Base):
    __tablename__ = "personal_clip_intake_hints"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    hint_type = Column(String(16), nullable=False)
    hint_hash = Column(String(64), nullable=False)
    _hint_value = Column("hint_value", Text, nullable=False)
    hint_value = _encrypted_text_property("_hint_value", "personal_clip_intake_hints.hint_value")
    route_kind = Column(String(32), nullable=False)
    sub_kind = Column(String(16), nullable=False, default="")
    weight = Column(Integer, nullable=False, default=1)
    source_record_id = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("owner_user_id", "hint_type", "hint_hash", name="uq_personal_clip_intake_hint"),
    )


class PersonalPersonEntity(Base):
    __tablename__ = "personal_people_entities"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # 正規化した氏名のSHA-256。氏名そのものは暗号化した payload にだけ持つ。
    name_key = Column(String(64), nullable=False)
    _payload = Column("payload", JSON, nullable=False, default=dict)
    payload = _encrypted_json_property("_payload", "personal_people_entities.payload")
    docs_node_id = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_personal_people_owner_name", "owner_user_id", "name_key"),)
