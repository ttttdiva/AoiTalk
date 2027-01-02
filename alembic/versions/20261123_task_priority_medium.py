"""Task の優先度の既定を medium にし、誤った既定値 normal を medium へ直す。

Revision ID: 20261123_task_priority_medium
Revises: 20261122_task_job_links
"""
from alembic import op
import sqlalchemy as sa

revision = "20261123_task_priority_medium"
down_revision = "20261122_task_job_links"
branch_labels = None
depends_on = None


def _has_priority() -> bool:
    inspector = sa.inspect(op.get_bind())
    return "tasks" in inspector.get_table_names() and any(c["name"] == "priority" for c in inspector.get_columns("tasks"))


def upgrade() -> None:
    if not _has_priority():
        return
    # The model's default was "normal", which is not a valid priority (low / medium / high / urgent).
    op.execute("UPDATE tasks SET priority = 'medium' WHERE priority = 'normal' OR priority IS NULL")
    op.alter_column("tasks", "priority", server_default="medium")


def downgrade() -> None:
    if not _has_priority():
        return
    op.alter_column("tasks", "priority", server_default=None)
