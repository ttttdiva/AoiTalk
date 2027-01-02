"""Durable receipts for Docs album inbox originals."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261206_docs_album_import"
down_revision = "20261206_docs_album"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "docs_album_imports",
        sa.Column(
            "docs_library_id",
            UUID(as_uuid=True),
            sa.ForeignKey("docs_libraries.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("source_sha256", sa.String(64), primary_key=True),
        sa.Column("managed_sha256", sa.String(64), nullable=False),
        sa.Column("item_id", UUID(as_uuid=True), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("archive_relative_path", sa.Text(), nullable=False),
        sa.Column("archive_verified_at", sa.DateTime(), nullable=False),
        sa.Column("captured_at", sa.DateTime()),
        sa.Column("utc_offset_minutes", sa.Integer()),
        sa.Column("latitude", sa.Float()),
        sa.Column("longitude", sa.Float()),
    )


def downgrade():
    op.drop_table("docs_album_imports")
