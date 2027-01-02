"""会話キャラクターに共有プロフィールの採用版を保存する。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261109_0001_char_shared_link"
down_revision = "20261107_0001_shared_chars"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("characters", sa.Column("shared_character_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("characters", sa.Column("shared_revision_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("characters", sa.Column("shared_canonical_checksum", sa.Text(), nullable=True))
    op.add_column("characters", sa.Column("shared_profile_snapshot", postgresql.JSONB(), nullable=True))
    op.add_column("characters", sa.Column("shared_linked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("characters", "shared_linked_at")
    op.drop_column("characters", "shared_profile_snapshot")
    op.drop_column("characters", "shared_canonical_checksum")
    op.drop_column("characters", "shared_revision_id")
    op.drop_column("characters", "shared_character_id")
