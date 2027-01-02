"""正面の台詞の在庫と、台詞を増やすか・最後に部屋を開いた時刻の表を作る。"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270107_companion_lines"
down_revision = "20270108_memory_no_sensitivity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "companion_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scene", sa.String(64), nullable=False),
        sa.Column("text", sa.String(200), nullable=False),
        sa.Column("text_key", sa.String(200), nullable=False),
        sa.Column("face", sa.String(16), nullable=False),
        sa.Column("motion", sa.String(16), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("model", sa.String(200)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime()),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.UniqueConstraint("owner_id", "character_id", "text_key", name="uq_companion_lines_text"),
    )
    op.create_index("ix_companion_lines_scene", "companion_lines", ["owner_id", "character_id", "scene"])
    op.create_table(
        "companion_settings",
        sa.Column("owner_id", sa.String(128), primary_key=True),
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("generate", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_seen_at", sa.DateTime()),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("companion_settings")
    op.drop_table("companion_lines")
