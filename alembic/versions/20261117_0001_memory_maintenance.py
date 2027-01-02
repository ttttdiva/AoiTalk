"""Add the memory maintenance execution ledger."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261117_0001_memory_maint"
down_revision = "20261115_0001_job_inputs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "memory_maintenance_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("trigger", sa.String(32), nullable=False),
        sa.Column("dry_run", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "trigger IN ('schedule', 'manual')",
            name="ck_memory_maintenance_runs_trigger",
        ),
    )


def downgrade():
    op.drop_table("memory_maintenance_runs")
