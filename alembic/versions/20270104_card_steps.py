"""カードの責任者が書いた工程と、その状態を保存する。"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270104_card_steps"
down_revision = "20270103_kanban_cards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kanban_cards", sa.Column("steps", sa.JSON()))


def downgrade() -> None:
    op.drop_column("kanban_cards", "steps")
