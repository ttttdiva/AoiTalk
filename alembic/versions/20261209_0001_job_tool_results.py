"""Persist private oversized Job tool results."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261209_job_tool_results"
down_revision = "20261206_album_size_bigint"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_job_tool_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_work_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tool", sa.String(160), nullable=False),
        sa.Column("selectors", sa.JSON(), nullable=False),
        sa.Column("result_bytes", sa.Integer(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
    )
    op.create_index("ix_agent_job_tool_results_scope", "agent_job_tool_results", ["job_id", "step_id", "created_at", "id"])


def downgrade():
    op.drop_table("agent_job_tool_results")
