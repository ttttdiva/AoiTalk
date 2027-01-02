"""Vellium user personas (db/schema.ts user_personas) and each conversation's choice.

``character_user_personas`` keeps an owner's personas (name, description, personality,
scenario) encrypted, with at most one default. ``character_session_personas`` keeps the
persona a conversation uses; without a row the owner's default applies. Existing
conversations, characters and messages are not changed. Downgrade drops only these two.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261226_character_personas"
down_revision = "20261225_character_library"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_user_personas",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("payload LIKE 'enc:v1:%'"),
    )
    op.create_table(
        "character_session_personas",
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("persona_id", sa.Uuid(), sa.ForeignKey("character_user_personas.id", ondelete="CASCADE"),
                  nullable=False),
    )


def downgrade():
    op.drop_table("character_session_personas")
    op.drop_table("character_user_personas")
