"""司書が読んだ発言の台帳（時刻カーソルから発言ID単位へ）。

既存の読み終わり位置は librarian._seed_read_ledger が DayEntry の
quiet:{session}:{stamp} から一度だけ引き継ぐため、ここでは表を作るだけにする。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270110_librarian_read_messages"
down_revision = "20270109_chats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "librarian_read_messages",
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("message_updated_at", sa.DateTime(), nullable=True),
        sa.Column("read_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("message_id"),
    )
    op.create_index("ix_librarian_read_messages_session_id", "librarian_read_messages", ["session_id"])
    op.create_index("ix_librarian_read_messages_user_id", "librarian_read_messages", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_librarian_read_messages_user_id", table_name="librarian_read_messages")
    op.drop_index("ix_librarian_read_messages_session_id", table_name="librarian_read_messages")
    op.drop_table("librarian_read_messages")
