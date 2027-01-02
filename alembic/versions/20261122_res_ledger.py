"""shared resource ledger

Revision ID: 20261122_res_ledger
Revises: 20261121_0003_agent_teams
"""

from alembic import op
import sqlalchemy as sa

revision = "20261122_res_ledger"
down_revision = "20261121_apps_external"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "shared_resources",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("slots", sa.Float(), nullable=False),
        sa.Column("vram_mb", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON()),
        sa.Column("snapshot_at", sa.DateTime()),
        sa.Column("details", sa.JSON(), nullable=False),
    )
    op.create_table(
        "shared_resource_requests",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("owner", sa.String(200), nullable=False),
        sa.Column("needs", sa.JSON(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("acquired_at", sa.DateTime()),
        sa.Column("heartbeat_at", sa.DateTime()),
        sa.Column("progress_at", sa.DateTime()),
        sa.Column("expires_at", sa.DateTime()),
        sa.Column("released_at", sa.DateTime()),
        sa.Column("end_reason", sa.String(100)),
        sa.Column("evidence", sa.JSON()),
    )
    op.create_index(
        "ix_shared_resource_requests_state", "shared_resource_requests", ["state"]
    )
    op.create_index(
        "ix_shared_resource_requests_requested_at",
        "shared_resource_requests",
        ["requested_at"],
    )
    op.create_table(
        "shared_resource_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("request_id", sa.String(200), nullable=False),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("data", sa.JSON()),
    )
    op.create_index(
        "ix_shared_resource_events_request_id", "shared_resource_events", ["request_id"]
    )


def downgrade():
    op.drop_table("shared_resource_events")
    op.drop_table("shared_resource_requests")
    op.drop_table("shared_resources")
