"""本人専用の個人家計モデル。

確定行と凍結 dataset は staged migration ``20261022_0201`` が唯一の作成者。
明細の訂正・取消は ``supersedes_entry_id`` で前の行を指す新しい行を追記し、
現在値は行の集合から導出する。内容は暗号化した ``payload`` に置き、本人の範囲・
冪等性・出所・照合用の鍵だけを平文の列にする。

取込はファイル単位（batch）と行単位（row）を不変で保持する。その表は autoload
migration ``20261209_finance_imports`` が作成する。行の状態は追記専用の判断記録
（decision）と明細から導出する。
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from .base import Base, _encrypted_json_property

PERSONAL_FINANCE_IMPORT_PROVIDERS = ("mf_me_csv", "moneytree_csv")
PERSONAL_FINANCE_IMPORT_DECISIONS = ("registered", "excluded")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _owner_column(*, index: bool = False):
    return Column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=index,
    )


def _created_at_column():
    return Column(DateTime(timezone=True), nullable=False, default=_now, server_default=func.now())


def _partial_unique_index(name: str, column: str, predicate: str) -> Index:
    return Index(name, column, unique=True, postgresql_where=text(predicate), sqlite_where=text(predicate))


class PersonalFinanceEntry(Base):
    """One owner-confirmed finance entry (append only)."""

    __tablename__ = "personal_finance_entries"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id",
            "idempotency_key",
            name="uq_personal_finance_entries_owner_idempotency_key",
        ),
        UniqueConstraint(
            "owner_user_id",
            "row_ref",
            name="uq_personal_finance_entries_owner_row_ref",
        ),
        UniqueConstraint(
            "owner_user_id",
            "id",
            name="uq_personal_finance_entries_owner_id",
        ),
        ForeignKeyConstraint(
            ["owner_user_id", "supersedes_entry_id"],
            ["personal_finance_entries.owner_user_id", "personal_finance_entries.id"],
            name="fk_personal_finance_entries_owned_superseded",
        ),
        CheckConstraint(
            "confirmed_by_kind = 'user_action'",
            name="ck_personal_finance_entries_owner_confirmed",
        ),
        CheckConstraint("entry_kind IN ('record', 'void')", name="ck_personal_finance_entries_entry_kind"),
        CheckConstraint(
            "origin_kind IN ('manual', 'statement_import', 'receipt')",
            name="ck_personal_finance_entries_origin_kind",
        ),
        CheckConstraint(
            "entry_kind <> 'void' OR supersedes_entry_id IS NOT NULL",
            name="ck_personal_finance_entries_void_supersedes",
        ),
        CheckConstraint(
            "supersedes_entry_id IS NULL OR supersedes_entry_id <> id",
            name="ck_personal_finance_entries_no_self_supersede",
        ),
        _partial_unique_index(
            "uq_personal_finance_entries_single_successor",
            "supersedes_entry_id",
            "supersedes_entry_id IS NOT NULL",
        ),
        Index("ix_personal_finance_entries_owner_match_key", "owner_user_id", "match_key"),
    )

    id = Column(
        PGUUID(as_uuid=True),
        primary_key=True,
        nullable=False,
        default=uuid4,
    )
    owner_user_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    row_ref = Column(PGUUID(as_uuid=True), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    content_digest = Column(String(64), nullable=False)
    confirmed_by_kind = Column(String(16), nullable=False)
    supersedes_entry_id = Column(PGUUID(as_uuid=True), nullable=True)
    entry_kind = Column(String(8), nullable=False, default="record", server_default="record")
    origin_kind = Column(String(24), nullable=False, default="manual", server_default="manual")
    match_key = Column(String(64), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    _payload = Column("payload", JSON, nullable=False)
    payload = _encrypted_json_property(
        "_payload",
        "personal_finance_entries.payload",
    )


class PersonalFinanceDataset(Base):
    """Immutable accepted dataset header (cleartext refs, counts and digest only)."""

    __tablename__ = "personal_finance_datasets"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "id", name="uq_personal_finance_datasets_owner_id"),
        UniqueConstraint(
            "owner_user_id",
            "idempotency_key",
            name="uq_personal_finance_datasets_owner_idempotency_key",
        ),
        CheckConstraint(
            "member_count BETWEEN 1 AND 1000",
            name="ck_personal_finance_datasets_member_count",
        ),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, nullable=False, default=uuid4)
    owner_user_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    idempotency_key = Column(String(128), nullable=False)
    member_count = Column(Integer, nullable=False)
    complete = Column(Boolean, nullable=False)
    members_digest = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PersonalFinanceDatasetMember(Base):
    """One frozen entry reference of an accepted dataset."""

    __tablename__ = "personal_finance_dataset_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["owner_user_id", "dataset_id"],
            ["personal_finance_datasets.owner_user_id", "personal_finance_datasets.id"],
            name="fk_personal_finance_members_owned_dataset",
        ),
        ForeignKeyConstraint(
            ["owner_user_id", "entry_id"],
            ["personal_finance_entries.owner_user_id", "personal_finance_entries.id"],
            name="fk_personal_finance_members_owned_entry",
        ),
    )

    dataset_id = Column(PGUUID(as_uuid=True), primary_key=True, nullable=False)
    row_ref = Column(PGUUID(as_uuid=True), primary_key=True, nullable=False)
    owner_user_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    entry_id = Column(PGUUID(as_uuid=True), nullable=False)
    content_digest = Column(String(64), nullable=False)


class PersonalFinanceImportBatch(Base):
    """取り込んだ明細ファイル1つ。元の bytes は出典の再検証用に暗号化して保持する。"""

    __tablename__ = "personal_finance_import_batches"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "id", name="uq_personal_finance_import_batches_owner_id"),
        UniqueConstraint(
            "owner_user_id", "idempotency_key",
            name="uq_personal_finance_import_batches_idempotency",
        ),
        UniqueConstraint(
            "owner_user_id", "provider", "source_sha256",
            name="uq_personal_finance_import_batches_source",
        ),
        CheckConstraint(
            "provider IN ('mf_me_csv', 'moneytree_csv')",
            name="ck_personal_finance_import_batches_provider",
        ),
        CheckConstraint(
            "byte_size >= 1",
            name="ck_personal_finance_import_batches_byte_size",
        ),
        CheckConstraint(
            "row_count BETWEEN 1 AND 10000",
            name="ck_personal_finance_import_batches_row_count",
        ),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, nullable=False, default=uuid4)
    owner_user_id = _owner_column(index=True)
    idempotency_key = Column(String(128), nullable=False)
    provider = Column(String(24), nullable=False)
    source_sha256 = Column(String(64), nullable=False)
    byte_size = Column(BigInteger, nullable=False)
    encoding = Column(String(16), nullable=False)
    parser_version = Column(String(32), nullable=False)
    row_count = Column(Integer, nullable=False)
    created_at = _created_at_column()
    _payload = Column("payload", JSON, nullable=False)
    payload = _encrypted_json_property("_payload", "personal_finance_import_batches.payload")


class PersonalFinanceImportRow(Base):
    """取込ファイルの1行。不変。"""

    __tablename__ = "personal_finance_import_rows"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "id", name="uq_personal_finance_import_rows_owner_id"),
        UniqueConstraint(
            "owner_user_id", "batch_id", "line_no",
            name="uq_personal_finance_import_rows_line",
        ),
        ForeignKeyConstraint(
            ["owner_user_id", "batch_id"],
            ["personal_finance_import_batches.owner_user_id", "personal_finance_import_batches.id"],
            name="fk_personal_finance_import_rows_owned_batch",
        ),
        Index("ix_personal_finance_import_rows_owner_match_key", "owner_user_id", "match_key"),
        Index("ix_personal_finance_import_rows_owner_row_ref", "owner_user_id", "row_ref"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, nullable=False, default=uuid4)
    owner_user_id = _owner_column()
    batch_id = Column(PGUUID(as_uuid=True), nullable=False)
    line_no = Column(Integer, nullable=False)
    row_ref = Column(PGUUID(as_uuid=True), nullable=False)
    match_key = Column(String(64), nullable=True)
    _payload = Column("payload", JSON, nullable=False)
    payload = _encrypted_json_property("_payload", "personal_finance_import_rows.payload")


class PersonalFinanceImportDecision(Base):
    """取込行への本人の判断（登録・除外）。追記専用。"""

    __tablename__ = "personal_finance_import_decisions"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id", "idempotency_key",
            name="uq_personal_finance_import_decisions_idempotency",
        ),
        ForeignKeyConstraint(
            ["owner_user_id", "row_id"],
            ["personal_finance_import_rows.owner_user_id", "personal_finance_import_rows.id"],
            name="fk_personal_finance_import_decisions_owned_row",
        ),
        ForeignKeyConstraint(
            ["owner_user_id", "entry_id"],
            ["personal_finance_entries.owner_user_id", "personal_finance_entries.id"],
            name="fk_personal_finance_import_decisions_owned_entry",
        ),
        CheckConstraint(
            "decision IN ('registered', 'excluded')",
            name="ck_personal_finance_import_decisions_decision",
        ),
        CheckConstraint(
            "(decision = 'registered') = (entry_id IS NOT NULL)",
            name="ck_personal_finance_import_decisions_entry",
        ),
        CheckConstraint(
            "confirmed_by_kind = 'user_action'",
            name="ck_personal_finance_import_decisions_owner_confirmed",
        ),
        _partial_unique_index(
            "uq_personal_finance_import_decisions_registered",
            "row_id",
            "decision = 'registered'",
        ),
        Index("ix_personal_finance_import_decisions_owner_row", "owner_user_id", "row_id"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, nullable=False, default=uuid4)
    owner_user_id = _owner_column()
    row_id = Column(PGUUID(as_uuid=True), nullable=False)
    decision = Column(String(16), nullable=False)
    entry_id = Column(PGUUID(as_uuid=True), nullable=True)
    idempotency_key = Column(String(160), nullable=False)
    request_digest = Column(String(64), nullable=False)
    confirmed_by_kind = Column(String(16), nullable=False)
    created_at = _created_at_column()
    _payload = Column("payload", JSON, nullable=False)
    payload = _encrypted_json_property("_payload", "personal_finance_import_decisions.payload")
