"""Add per-job workspace configuration.

Revision ID: 20261105_0002_job_workspace
Revises: 20261105_0001_agent_jobs
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261105_0002_job_workspace"
down_revision = "20261105_0001_agent_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_jobs", sa.Column("workspace_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))


def downgrade() -> None:
    op.drop_column("agent_jobs", "workspace_json")
