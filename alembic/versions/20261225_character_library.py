"""Vellium character library and chat scene records (routes/characters.ts, routes/chats.ts).

``character_card_sources`` keeps the exact Character Card V2 JSON an import was
created from (Vellium characters.card_json), for bundled-card updates
(replaceIfUnchanged) and the card's scene defaults. ``character_library_order``
keeps an owner's manual character order (characters.sort_order); characters
without a row are listed first, newest first. ``character_session_scenes`` keeps a
conversation's scene state (rp_scene_state). Payloads are encrypted. The
characters table is not changed. Downgrade drops only these three tables.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261225_character_library"
down_revision = "20261224_character_chat_context"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_card_sources",
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("raw", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("raw LIKE 'enc:v1:%'"),
    )
    op.create_table(
        "character_library_order",
        sa.Column("owner_id", sa.String(128), primary_key=True),
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_table(
        "character_session_scenes",
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("payload LIKE 'enc:v1:%'"),
    )


def downgrade():
    op.drop_table("character_session_scenes")
    op.drop_table("character_library_order")
    op.drop_table("character_card_sources")
