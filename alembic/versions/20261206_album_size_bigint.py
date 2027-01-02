"""Allow album originals larger than the PostgreSQL integer limit."""

from alembic import op
import sqlalchemy as sa

revision = "20261206_album_size_bigint"
down_revision = "20261206_definition_roles"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "docs_album_assets",
        "size_bytes",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )


def downgrade():
    # PostgreSQL rejects out-of-range values atomically instead of truncating them.
    op.alter_column(
        "docs_album_assets",
        "size_bytes",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
