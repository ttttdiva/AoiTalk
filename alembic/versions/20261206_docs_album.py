"""Docs album assets and memberships."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261206_docs_album"
down_revision = "20261202_automation_platform"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "docs_album_assets",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "docs_library_id",
            UUID(as_uuid=True),
            sa.ForeignKey("docs_libraries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column("captured_at", sa.DateTime()),
        sa.Column("utc_offset_minutes", sa.Integer()),
        sa.Column("latitude", sa.Float()),
        sa.Column("longitude", sa.Float()),
        sa.Column("orientation", sa.Integer()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "docs_library_id", "sha256", name="uq_docs_album_asset_library_sha"
        ),
    )
    op.create_table(
        "docs_album_items",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "node_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "asset_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "docs_album_assets.id", deferrable=True, initially="DEFERRED"
            ),
            nullable=False,
        ),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("place", sa.Text()),
        sa.Column("favorite", sa.Boolean(), nullable=False),
        sa.Column("captured_at", sa.DateTime()),
        sa.Column("utc_offset_minutes", sa.Integer()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "node_id", "asset_id", name="uq_docs_album_item_node_asset"
        ),
    )
    op.create_index(
        "ix_docs_album_item_node_created",
        "docs_album_items",
        ["node_id", "created_at", "id"],
    )
    op.create_table(
        "docs_album_covers",
        sa.Column(
            "node_id",
            UUID(as_uuid=True),
            sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "item_id",
            UUID(as_uuid=True),
            sa.ForeignKey("docs_album_items.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
    )


def downgrade():
    op.drop_table("docs_album_covers")
    op.drop_table("docs_album_items")
    op.drop_table("docs_album_assets")
