"""Allow project-less conversation notifications.

``notification_deliveries.project_id`` becomes nullable so a shared
conversation session without a project can still carry an in-app
``conversation_message`` row (contract §4). Task notifications always
carry a project, so their behaviour is unchanged. The inbox list query
outer-joins Project and keeps rows whose project is NULL.
"""

from __future__ import annotations

from alembic import op
from sqlalchemy.dialects.postgresql import UUID


revision = "20261107_0002_notif_proj_null"
down_revision = "20261107_0001_conv_notif_mute"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "notification_deliveries",
        "project_id",
        existing_type=UUID(as_uuid=True),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "notification_deliveries",
        "project_id",
        existing_type=UUID(as_uuid=True),
        nullable=False,
    )
