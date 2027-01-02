"""Persist server-observed Job resource discoveries."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261213_job_discoveries"
down_revision = "20261213_cancel_stalled_checks"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_job_discoveries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("root_job_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_kind", sa.String(32), nullable=False),
        sa.Column("resource_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("tool", sa.String(160), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.UniqueConstraint("root_job_id", "resource_kind", "resource_id", name="uq_agent_job_discoveries_root_resource"),
    )
    op.create_index("ix_agent_job_discoveries_root_kind", "agent_job_discoveries", ["root_job_id", "resource_kind"])


def downgrade():
    op.drop_index("ix_agent_job_discoveries_root_kind", table_name="agent_job_discoveries")
    op.drop_table("agent_job_discoveries")
