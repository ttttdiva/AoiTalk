"""Add agent_job_stop_requests table and migrate existing v2 cancel flags."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261213_agent_job_stop_requests"
down_revision = "20261213_job_discoveries"
branch_labels = None
depends_on = None

COPY_EXISTING_CANCEL_FLAGS_SQL = """
INSERT INTO agent_job_stop_requests (job_id, owner_user_id, requested_by, requested_at, source)
SELECT id, owner_user_id, owner_user_id, timezone('utc', now()), 'migration'
FROM agent_jobs
WHERE status NOT IN ('succeeded', 'failed', 'cancelled')
  AND (dossier_json->'v2'->>'cancel_requested') = 'true'
ON CONFLICT DO NOTHING
""".strip()


def copy_existing_cancel_flags(executor):
    """Copy existing unfinished v2 cancel_requested flags into agent_job_stop_requests."""
    return executor.execute(sa.text(COPY_EXISTING_CANCEL_FLAGS_SQL))


def upgrade():
    op.create_table(
        "agent_job_stop_requests",
        sa.Column("job_id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_user_id", sa.String(length=255), nullable=False),
        sa.Column("requested_by", sa.String(length=255), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("timezone('utc', now())"),
        ),
        sa.Column("source", sa.String(length=40), nullable=False),
    )
    copy_existing_cancel_flags(op)


def downgrade():
    op.execute(sa.text("DROP TABLE IF EXISTS agent_job_stop_requests"))
