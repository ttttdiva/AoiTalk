"""Contact media assets and share records."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261201_contact_media"
down_revision = "20261130_sol_active_routes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("contact_media_assets",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("docs_library_id", UUID(as_uuid=True), sa.ForeignKey("docs_libraries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("original_sha256", sa.String(64), nullable=False),
        sa.Column("stored_sha256", sa.String(64), nullable=False),
        sa.Column("preserve_original", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.String(120), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.UniqueConstraint("docs_library_id", "original_sha256", "preserve_original", name="uq_contact_media_asset_source"))
    op.create_table("contact_media_shares",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("asset_id", UUID(as_uuid=True), sa.ForeignKey("contact_media_assets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("node_id", UUID(as_uuid=True), sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("shared_by", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("shared_at", sa.DateTime()), sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("source_url", sa.Text()), sa.Column("message", sa.Text()), sa.Column("note", sa.Text()),
        sa.Column("source_conversation_id", sa.String(100)), sa.Column("source_message_id", sa.String(100)),
        sa.Column("source_attachment_index", sa.Integer()))
    op.create_index("ix_contact_media_shares_node", "contact_media_shares", ["node_id"])
    op.create_index("uq_contact_media_share_chat_source", "contact_media_shares", ["node_id", "shared_by", "source_message_id", "source_attachment_index"], unique=True, postgresql_where=sa.text("source_message_id IS NOT NULL AND source_attachment_index IS NOT NULL"))


def downgrade():
    op.drop_index("uq_contact_media_share_chat_source", table_name="contact_media_shares")
    op.drop_index("ix_contact_media_shares_node", table_name="contact_media_shares")
    op.drop_table("contact_media_shares")
    op.drop_table("contact_media_assets")
