"""Link CrowdWorks receipts to Automation runs without creating Jobs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261211_automation_scan_runs"
down_revision = "20261209_finance_imports"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("crowdworks_scan_items") as batch:
        batch.alter_column("scan_job_id", existing_type=postgresql.UUID(), nullable=True)
        batch.add_column(sa.Column("automation_run_id", postgresql.UUID(), nullable=True))
        batch.create_foreign_key("fk_cw_scan_automation_run", "automation_runs", ["automation_run_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_crowdworks_scan_items_automation_run_id", ["automation_run_id"])
        batch.create_unique_constraint("uq_crowdworks_scan_items_automation_opportunity", ["automation_run_id", "opportunity_id"])
        batch.create_check_constraint("ck_crowdworks_scan_items_one_run", "(scan_job_id IS NULL) <> (automation_run_id IS NULL)")


def downgrade():
    # Preserve independent automation evidence; a downgrade must not erase it.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM crowdworks_scan_items WHERE automation_run_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Automation scan history exists; downgrade would lose its linkage")
    with op.batch_alter_table("crowdworks_scan_items") as batch:
        batch.drop_constraint("ck_crowdworks_scan_items_one_run", type_="check")
        batch.drop_constraint("uq_crowdworks_scan_items_automation_opportunity", type_="unique")
        batch.drop_index("ix_crowdworks_scan_items_automation_run_id")
        batch.drop_constraint("fk_cw_scan_automation_run", type_="foreignkey")
        batch.drop_column("automation_run_id")
        batch.alter_column("scan_job_id", existing_type=postgresql.UUID(), nullable=False)
