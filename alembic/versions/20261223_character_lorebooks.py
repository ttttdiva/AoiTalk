"""Vellium LoreBooks (server/db/schema.ts lorebooks, chats.lorebook_ids) per owner.

``character_lorebooks`` holds one owner's book. The entries are encrypted; name,
description and the optional source character stay plain for listing. A card
import links its book through ``source_character_id`` (the character itself is
shared and gets no column). ``character_session_lorebooks`` is the ordered book
list of one conversation, shared by every speaker like the original chat row.
Downgrade drops only these two tables.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261223_character_lorebooks"
down_revision = "20261222_character_delegations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_lorebooks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("entries", sa.Text(), nullable=False),
        sa.Column("source_character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("entries LIKE 'enc:v1:%'"),
    )
    op.create_index("ix_character_lorebooks_owner", "character_lorebooks", ["owner_id", "source_character_id"])
    op.create_table(
        "character_session_lorebooks",
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("lorebook_id", sa.Uuid(), sa.ForeignKey("character_lorebooks.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("ix_character_session_lorebooks_book", "character_session_lorebooks", ["lorebook_id"])


def downgrade():
    op.drop_index("ix_character_session_lorebooks_book", table_name="character_session_lorebooks")
    op.drop_table("character_session_lorebooks")
    op.drop_index("ix_character_lorebooks_owner", table_name="character_lorebooks")
    op.drop_table("character_lorebooks")
