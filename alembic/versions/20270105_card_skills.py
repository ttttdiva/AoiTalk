"""つまずいたカードから残した手順(スキル)の台帳を作る。"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270105_card_skills"
down_revision = "20270104_card_steps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "card_skills",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("owner_id", uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("occasion", sa.Text(), nullable=False),
        sa.Column("steps", sa.Text(), nullable=False),
        sa.Column("source_card_id", uuid, sa.ForeignKey("kanban_cards.id", ondelete="SET NULL")),
        sa.Column("model", sa.String(200)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("off_reason", sa.String(16)),
        sa.Column("given", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("helped", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("missed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_given_at", sa.DateTime()),
        sa.Column("edited_at", sa.DateTime()),
        sa.Column("removed_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_card_skills_owner", "card_skills", ["owner_id", "removed_at"])


def downgrade() -> None:
    op.drop_table("card_skills")
