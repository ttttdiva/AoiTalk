"""Record completed job memory summaries independently of retained memories."""
from alembic import op
import sqlalchemy as sa

revision = "20261117_0002_job_mem_marker"
down_revision = "20261117_0001_memory_maint"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_jobs", sa.Column("memory_summarized_at", sa.DateTime(), nullable=True))
    op.execute("""
        UPDATE agent_jobs SET memory_summarized_at = COALESCE(terminal_at, CURRENT_TIMESTAMP)
        WHERE status IN ('succeeded','failed','cancelled')
          AND (EXISTS (SELECT 1 FROM agent_memories m WHERE m.source_job_id = agent_jobs.id)
               OR terminal_at IS NULL
               OR terminal_at < CURRENT_TIMESTAMP - INTERVAL '1 hour')
    """)


def downgrade():
    op.drop_column("agent_jobs", "memory_summarized_at")
