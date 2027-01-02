"""CrowdWorks の検索 run ごとに、見た案件と採否の評価を保存する。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261113_0001_cw_scan_items"
down_revision = "20261109_0001_char_shared_link"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crowdworks_scan_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("external_connections.id", ondelete="SET NULL"), nullable=True),
        sa.Column("scan_job_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("opportunity_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("listed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("candidate", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("detail_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("decision", sa.String(16), nullable=True),
        sa.Column("reason_code", sa.String(64), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("deadline_at", sa.String(64), nullable=True),
        sa.Column("deadline_status", sa.String(32), nullable=True),
        sa.Column("ai_usage", sa.String(16), nullable=True),
        sa.Column("ai_usage_evidence", sa.Text(), nullable=True),
        sa.Column("reward_yen", sa.Float(), nullable=True),
        sa.Column("reward_type", sa.String(16), nullable=True),
        sa.Column("required_materials", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("personal_info_required", sa.String(16), nullable=True),
        sa.Column("personal_info_items", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("evaluation_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("opportunity_evaluations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("assessed_by", sa.String(16), nullable=True),
        sa.Column("assessed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("scan_job_id", "opportunity_id", name="uq_crowdworks_scan_items_run_opportunity"),
        sa.CheckConstraint("decision IS NULL OR decision IN ('adopted', 'rejected')",
                           name="ck_crowdworks_scan_items_decision"),
        sa.CheckConstraint("ai_usage IS NULL OR ai_usage IN ('allowed', 'forbidden', 'unknown')",
                           name="ck_crowdworks_scan_items_ai_usage"),
        sa.CheckConstraint(
            "personal_info_required IS NULL OR personal_info_required IN ('required', 'not_required', 'unknown')",
            name="ck_crowdworks_scan_items_personal_info",
        ),
    )
    op.create_index("ix_crowdworks_scan_items_owner_user_id", "crowdworks_scan_items", ["owner_user_id"])
    op.create_index("ix_crowdworks_scan_items_connection_id", "crowdworks_scan_items", ["connection_id"])
    op.create_index("ix_crowdworks_scan_items_scan_job_id", "crowdworks_scan_items", ["scan_job_id"])
    op.create_index("ix_crowdworks_scan_items_opportunity_id", "crowdworks_scan_items", ["opportunity_id"])
    op.create_index("ix_crowdworks_scan_items_owner_run", "crowdworks_scan_items", ["owner_user_id", "scan_job_id"])


def downgrade() -> None:
    op.drop_index("ix_crowdworks_scan_items_owner_run", table_name="crowdworks_scan_items")
    op.drop_index("ix_crowdworks_scan_items_opportunity_id", table_name="crowdworks_scan_items")
    op.drop_index("ix_crowdworks_scan_items_scan_job_id", table_name="crowdworks_scan_items")
    op.drop_index("ix_crowdworks_scan_items_connection_id", table_name="crowdworks_scan_items")
    op.drop_index("ix_crowdworks_scan_items_owner_user_id", table_name="crowdworks_scan_items")
    op.drop_table("crowdworks_scan_items")
