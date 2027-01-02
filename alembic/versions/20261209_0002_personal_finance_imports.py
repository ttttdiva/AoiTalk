"""明細ファイルの取込表を autoload の単一 head に追加する。

``personal_finance_entries`` の create_table は staged ``20261022_0201`` のまま。
この revision は取込の batch / row / decision だけを作る。確定行の表が既にある
（古い 0201 を適用済みの）DB では、足りない照合列だけを足す。表が無い DB では
確定行は作らず、decision から確定行への外部キーも作らない。

足した ``match_key`` は本人ごとの HMAC（データ鍵が必要）なので、この revision の SQL では
既存行へ値を入れられない。upgrade 前に確定した行は NULL のまま残り、照合が候補を探す直前に
``personal_finance_service.ensure_entry_match_keys`` が本人の分だけ埋める（取込の評価と
手入力・レシート側の照合の両方）。
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261209_finance_imports"
down_revision = "20261210_priority_rank"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def _names(items) -> set[str]:
    return {item["name"] for item in items if item.get("name")}


def _add_entry_match_columns_if_present() -> None:
    """古い staged 0201 で確定行だけがある DB へ、照合と出所の列を足す。"""

    if not _inspector().has_table("personal_finance_entries"):
        return
    columns = _names(_inspector().get_columns("personal_finance_entries"))
    if "supersedes_entry_id" not in columns:
        op.add_column("personal_finance_entries", sa.Column("supersedes_entry_id", UUID(as_uuid=True), nullable=True))
    if "entry_kind" not in columns:
        op.add_column(
            "personal_finance_entries",
            sa.Column("entry_kind", sa.String(8), nullable=False, server_default="record"),
        )
    if "origin_kind" not in columns:
        op.add_column(
            "personal_finance_entries",
            sa.Column("origin_kind", sa.String(24), nullable=False, server_default="manual"),
        )
    if "match_key" not in columns:
        op.add_column("personal_finance_entries", sa.Column("match_key", sa.String(64), nullable=True))

    foreign_keys = _names(_inspector().get_foreign_keys("personal_finance_entries"))
    if "fk_personal_finance_entries_owned_superseded" not in foreign_keys:
        op.create_foreign_key(
            "fk_personal_finance_entries_owned_superseded",
            "personal_finance_entries",
            "personal_finance_entries",
            ["owner_user_id", "supersedes_entry_id"],
            ["owner_user_id", "id"],
        )
    checks = _names(_inspector().get_check_constraints("personal_finance_entries"))
    for name, condition in (
        ("ck_personal_finance_entries_entry_kind", "entry_kind IN ('record', 'void')"),
        ("ck_personal_finance_entries_origin_kind", "origin_kind IN ('manual', 'statement_import', 'receipt')"),
        ("ck_personal_finance_entries_void_supersedes", "entry_kind <> 'void' OR supersedes_entry_id IS NOT NULL"),
        ("ck_personal_finance_entries_no_self_supersede", "supersedes_entry_id IS NULL OR supersedes_entry_id <> id"),
    ):
        if name not in checks:
            op.create_check_constraint(name, "personal_finance_entries", condition)
    indexes = _names(_inspector().get_indexes("personal_finance_entries"))
    if "uq_personal_finance_entries_single_successor" not in indexes:
        op.create_index(
            "uq_personal_finance_entries_single_successor",
            "personal_finance_entries",
            ["supersedes_entry_id"],
            unique=True,
            postgresql_where=sa.text("supersedes_entry_id IS NOT NULL"),
        )
    if "ix_personal_finance_entries_owner_match_key" not in indexes:
        op.create_index(
            "ix_personal_finance_entries_owner_match_key",
            "personal_finance_entries",
            ["owner_user_id", "match_key"],
        )


def _create_imports() -> None:
    op.create_table(
        "personal_finance_import_batches",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("encoding", sa.String(16), nullable=False),
        sa.Column("parser_version", sa.String(32), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "id", name="uq_personal_finance_import_batches_owner_id"),
        sa.UniqueConstraint("owner_user_id", "idempotency_key", name="uq_personal_finance_import_batches_idempotency"),
        sa.UniqueConstraint("owner_user_id", "provider", "source_sha256", name="uq_personal_finance_import_batches_source"),
        sa.CheckConstraint("provider IN ('mf_me_csv', 'moneytree_csv')", name="ck_personal_finance_import_batches_provider"),
        sa.CheckConstraint("byte_size BETWEEN 1 AND 5242880", name="ck_personal_finance_import_batches_byte_size"),
        sa.CheckConstraint("row_count BETWEEN 1 AND 10000", name="ck_personal_finance_import_batches_row_count"),
    )
    op.create_index("ix_personal_finance_import_batches_owner_user_id", "personal_finance_import_batches", ["owner_user_id"])

    op.create_table(
        "personal_finance_import_rows",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("batch_id", UUID(as_uuid=True), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("row_ref", UUID(as_uuid=True), nullable=False),
        sa.Column("match_key", sa.String(64), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "id", name="uq_personal_finance_import_rows_owner_id"),
        sa.UniqueConstraint("owner_user_id", "batch_id", "line_no", name="uq_personal_finance_import_rows_line"),
        sa.ForeignKeyConstraint(
            ["owner_user_id", "batch_id"],
            ["personal_finance_import_batches.owner_user_id", "personal_finance_import_batches.id"],
            name="fk_personal_finance_import_rows_owned_batch",
        ),
    )
    op.create_index("ix_personal_finance_import_rows_owner_match_key", "personal_finance_import_rows", ["owner_user_id", "match_key"])
    op.create_index("ix_personal_finance_import_rows_owner_row_ref", "personal_finance_import_rows", ["owner_user_id", "row_ref"])

    entry_fk = []
    if _inspector().has_table("personal_finance_entries"):
        entry_fk.append(
            sa.ForeignKeyConstraint(
                ["owner_user_id", "entry_id"],
                ["personal_finance_entries.owner_user_id", "personal_finance_entries.id"],
                name="fk_personal_finance_import_decisions_owned_entry",
            )
        )
    op.create_table(
        "personal_finance_import_decisions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("row_id", UUID(as_uuid=True), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("entry_id", UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("confirmed_by_kind", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "idempotency_key", name="uq_personal_finance_import_decisions_idempotency"),
        sa.ForeignKeyConstraint(
            ["owner_user_id", "row_id"],
            ["personal_finance_import_rows.owner_user_id", "personal_finance_import_rows.id"],
            name="fk_personal_finance_import_decisions_owned_row",
        ),
        *entry_fk,
        sa.CheckConstraint("decision IN ('registered', 'excluded')", name="ck_personal_finance_import_decisions_decision"),
        sa.CheckConstraint(
            "(decision = 'registered') = (entry_id IS NOT NULL)",
            name="ck_personal_finance_import_decisions_entry",
        ),
        sa.CheckConstraint(
            "confirmed_by_kind = 'user_action'",
            name="ck_personal_finance_import_decisions_owner_confirmed",
        ),
    )
    op.create_index(
        "uq_personal_finance_import_decisions_registered",
        "personal_finance_import_decisions",
        ["row_id"],
        unique=True,
        postgresql_where=sa.text("decision = 'registered'"),
    )
    op.create_index(
        "ix_personal_finance_import_decisions_owner_row",
        "personal_finance_import_decisions",
        ["owner_user_id", "row_id"],
    )


def _install_import_triggers() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION personal_finance_import_append_only() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' OR (TG_OP = 'DELETE' AND pg_trigger_depth() <= 1) THEN
                RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '23000';
            END IF;
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in (
        "personal_finance_import_batches",
        "personal_finance_import_rows",
        "personal_finance_import_decisions",
    ):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION personal_finance_import_append_only()"
        )


def upgrade() -> None:
    _add_entry_match_columns_if_present()
    _create_imports()
    _install_import_triggers()


def downgrade() -> None:
    for table in (
        "personal_finance_import_decisions",
        "personal_finance_import_rows",
        "personal_finance_import_batches",
    ):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
        op.drop_table(table)
    op.execute("DROP FUNCTION IF EXISTS personal_finance_import_append_only()")
