"""期間限定のモデル優先指示テーブル（model_priority_rules）を作成する。

Revision ID: 20261123_model_priority_rules
Revises: 20261123_org_redesign_data
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261123_model_priority_rules"
down_revision = "20261123_org_redesign_data"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "model_priority_rules" in inspector.get_table_names():
        # Table may have been created by create_all without the full schema:
        # verify and add anything missing instead of blindly returning.
        indexes = {ix["name"] for ix in inspector.get_indexes("model_priority_rules")}
        uniques = {uc["name"] for uc in inspector.get_unique_constraints("model_priority_rules")}
        checks = {cc["name"] for cc in inspector.get_check_constraints("model_priority_rules")}
        if "ck_model_priority_rules_direction" not in checks:
            op.create_check_constraint(
                "ck_model_priority_rules_direction", "model_priority_rules",
                "direction IN ('prefer', 'avoid')")
        if "uq_model_priority_rules_owner_target" not in uniques:
            # Remove duplicate (owner, ledger, use) rows, keeping the newest, first.
            op.execute(
                "DELETE FROM model_priority_rules WHERE id IN ("
                " SELECT id FROM (SELECT id, ROW_NUMBER() OVER ("
                "  PARTITION BY owner_user_id, ledger_id, use ORDER BY created_at DESC, id DESC"
                " ) AS rn FROM model_priority_rules) AS ranked WHERE rn > 1)")
            op.create_unique_constraint(
                "uq_model_priority_rules_owner_target", "model_priority_rules",
                ["owner_user_id", "ledger_id", "use"])
        if "ix_model_priority_rules_owner_user_id" not in indexes:
            op.create_index("ix_model_priority_rules_owner_user_id", "model_priority_rules", ["owner_user_id"])
        if "ix_model_priority_rules_owner_target" in indexes:
            # Redundant: uq_model_priority_rules_owner_target covers the same
            # three columns, so the plain index only costs write overhead.
            op.drop_index("ix_model_priority_rules_owner_target", table_name="model_priority_rules")
        return
    op.create_table(
        "model_priority_rules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", sa.String(200), nullable=False),
        sa.Column("ledger_id", sa.String(64), nullable=False),
        sa.Column("use", sa.String(32), nullable=False),
        sa.Column("direction", sa.String(16), nullable=False, server_default=sa.text("'prefer'")),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("until_reset", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("reason", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint("direction IN ('prefer', 'avoid')", name="ck_model_priority_rules_direction"),
        sa.UniqueConstraint("owner_user_id", "ledger_id", "use", name="uq_model_priority_rules_owner_target"),
    )
    op.create_index("ix_model_priority_rules_owner_user_id", "model_priority_rules", ["owner_user_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "model_priority_rules" not in inspector.get_table_names():
        return
    op.drop_index("ix_model_priority_rules_owner_user_id", table_name="model_priority_rules")
    op.drop_table("model_priority_rules")
