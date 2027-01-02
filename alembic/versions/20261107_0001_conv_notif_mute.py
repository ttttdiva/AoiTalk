"""Add per-user, per-session conversation notification mutes.

A mute suppresses notification delivery only. It never affects message
history, WebSocket delivery, or sync. ``user_id`` is a plain string to
match ``conversation_participants.participant_id`` (user principals are
string ids, not UUID foreign keys). Rows for a deleted session are
removed with the session.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID


revision = "20261107_0001_conv_notif_mute"
down_revision = "20261105_0004_merge_jobs_clip"
branch_labels = None
depends_on = None


TABLE_NAME = "conversation_notification_mutes"


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.String(length=200),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            UUID(as_uuid=True),
            sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "muted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "user_id",
            "session_id",
            name="uq_conversation_notification_mute_identity",
        ),
    )
    op.create_index(
        "ix_conversation_notification_mutes_session",
        TABLE_NAME,
        ["session_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_conversation_notification_mutes_session",
        table_name=TABLE_NAME,
    )
    op.drop_table(TABLE_NAME)
