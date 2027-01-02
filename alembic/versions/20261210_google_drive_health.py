"""Add owner-private Google Drive health connections and encrypted exports."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261210_google_drive_health"
down_revision = "20261209_job_tool_results"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "google_drive_health_connections",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("account_id", sa.String(255)),
        sa.Column("email", sa.String(255)),
        sa.Column("access_token", sa.Text()),
        sa.Column("refresh_token", sa.Text()),
        sa.Column("expires_at", sa.DateTime()),
        sa.Column("oauth_state_hash", sa.String(64)),
        sa.Column("oauth_verifier", sa.Text()),
        sa.Column("oauth_expires_at", sa.DateTime()),
        sa.Column("folder_ids", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime()),
        sa.Column("last_sync_at", sa.DateTime()),
        sa.Column("sync_status", sa.String(40), server_default="idle", nullable=False),
    )
    op.create_table(
        "google_drive_health_exports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.String(255), nullable=False),
        sa.Column("file_id", sa.String(255), nullable=False),
        sa.Column("version", sa.String(80), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("modified_at", sa.DateTime(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("imported_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.UniqueConstraint("user_id", "account_id", "file_id", "version", name="uq_health_drive_export_version"),
    )
    op.create_index("ix_health_drive_export_owner", "google_drive_health_exports", ["user_id", "account_id"])


def downgrade():
    op.drop_table("google_drive_health_exports")
    op.drop_table("google_drive_health_connections")
