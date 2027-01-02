"""記憶の本文を語で仕分けた印を無くす。印のために渡されなかった記憶も、ほかと同じに使われる。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270108_memory_no_sensitivity"
down_revision = "20270107_skills_tidy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("context_memories", "sensitivity")


def downgrade() -> None:
    op.add_column("context_memories", sa.Column("sensitivity", sa.String(32), nullable=False, server_default="normal"))
