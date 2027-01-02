"""Persist owner-defined temporary model ranks without changing existing rules."""
from alembic import op
import sqlalchemy as sa

revision = "20261210_priority_rank"
down_revision = "20261210_google_drive_health"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("model_priority_rules", sa.Column("rank", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("model_priority_rules", "rank")
