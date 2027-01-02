"""個人版の受付台帳・訂正ヒント・人物エンティティ。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "20261229_personal_clip_intake"
down_revision = "20261228_tidy_business"
branch_labels = None
depends_on = None


def _uuid():
    return UUID(as_uuid=True)


def _now():
    return sa.text("CURRENT_TIMESTAMP")


def _owner():
    return sa.Column("owner_user_id", _uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "personal_clip_intake_records" not in existing:
        op.create_table(
            "personal_clip_intake_records",
            sa.Column("id", _uuid(), primary_key=True),
            _owner(),
            sa.Column("original_sha256", sa.String(64), nullable=False),
            sa.Column("original_filename", sa.String(255), nullable=False, server_default=""),
            sa.Column("original_mime", sa.String(128), nullable=False, server_default="application/octet-stream"),
            sa.Column("original_byte_size", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("original_storage_path", sa.String(500), nullable=False),
            sa.Column("item_kind", sa.String(16), nullable=False, server_default="file"),
            sa.Column("source_label", sa.String(64), nullable=False, server_default=""),
            sa.Column("source_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("extracted_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("route_kind", sa.String(32), nullable=False, server_default="unknown"),
            sa.Column("sub_kind", sa.String(16), nullable=False, server_default=""),
            sa.Column("destination_id", sa.String(200), nullable=False, server_default=""),
            sa.Column("destination_url", sa.String(1000), nullable=False, server_default=""),
            sa.Column("destination_label", sa.String(300), nullable=False, server_default=""),
            sa.Column("destination_meta_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
            sa.Column("model_used", sa.String(200), nullable=False, server_default=""),
            sa.Column("reason", sa.String(1000), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="processing"),
            sa.Column("review_reason", sa.String(64), nullable=False, server_default=""),
            sa.Column("task_candidates_json", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("correction_history_json", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("intake_job_id", _uuid(), nullable=True),
            sa.Column("duplicate_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=_now()),
            sa.UniqueConstraint("owner_user_id", "original_sha256", name="uq_personal_clip_intake_owner_sha"),
            sa.CheckConstraint(
                "status IN ('processing','routed','needs_review','duplicate','corrected','failed')",
                name="ck_personal_clip_intake_status",
            ),
        )
        op.create_index(
            "ix_personal_clip_intake_owner_created", "personal_clip_intake_records",
            ["owner_user_id", "created_at", "id"],
        )
        op.create_index(
            "ix_personal_clip_intake_owner_status", "personal_clip_intake_records", ["owner_user_id", "status"]
        )
    if "personal_clip_intake_hints" not in existing:
        op.create_table(
            "personal_clip_intake_hints",
            sa.Column("id", _uuid(), primary_key=True),
            _owner(),
            sa.Column("hint_type", sa.String(16), nullable=False),
            sa.Column("hint_hash", sa.String(64), nullable=False),
            sa.Column("hint_value", sa.Text(), nullable=False),
            sa.Column("route_kind", sa.String(32), nullable=False),
            sa.Column("sub_kind", sa.String(16), nullable=False, server_default=""),
            sa.Column("weight", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("source_record_id", _uuid(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=_now()),
            sa.UniqueConstraint("owner_user_id", "hint_type", "hint_hash", name="uq_personal_clip_intake_hint"),
        )
    if "personal_people_entities" not in existing:
        op.create_table(
            "personal_people_entities",
            sa.Column("id", _uuid(), primary_key=True),
            _owner(),
            sa.Column("name_key", sa.String(64), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("docs_node_id", _uuid(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=_now()),
        )
        op.create_index(
            "ix_personal_people_owner_name", "personal_people_entities", ["owner_user_id", "name_key"]
        )


def downgrade() -> None:
    op.drop_table("personal_people_entities")
    op.drop_table("personal_clip_intake_hints")
    op.drop_table("personal_clip_intake_records")
