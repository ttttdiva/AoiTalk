"""Vellium chat context (server/modules/chat/contextConfig.ts) and reply suggestion settings.

``character_session_contexts`` keeps one conversation's context controls
(excluded messages, summary, limits). AoiTalk's Vellium branch is the
conversation, so the row follows it; a fork copies it like forkBranch.
``character_chat_preferences`` keeps the owner's start-screen and reply
suggestion opt-ins. Both payloads are encrypted. Downgrade drops only these two.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261224_character_chat_context"
down_revision = "20261223_character_lorebooks"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_session_contexts",
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("config", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("config LIKE 'enc:v1:%'"),
    )
    op.create_table(
        "character_chat_preferences",
        sa.Column("owner_id", sa.String(128), primary_key=True),
        sa.Column("config", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("config LIKE 'enc:v1:%'"),
    )


def downgrade():
    op.drop_table("character_chat_preferences")
    op.drop_table("character_session_contexts")
