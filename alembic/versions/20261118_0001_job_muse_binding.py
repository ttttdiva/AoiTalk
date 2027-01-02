"""Store Muse conversation bindings for jobs without chat sessions."""
from alembic import op
import sqlalchemy as sa

revision = "20261118_0001_job_muse_binding"
down_revision = "20261117_0002_job_mem_marker"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_job_muse_bindings",
        sa.Column("binding_key", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("binding", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_agent_job_muse_bindings_job_id", "agent_job_muse_bindings", ["job_id"])


def downgrade():
    op.drop_index("ix_agent_job_muse_bindings_job_id", table_name="agent_job_muse_bindings")
    op.drop_table("agent_job_muse_bindings")
