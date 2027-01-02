"""Add clip ingest foundation metadata and keys."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261105_0001_clip_foundation"
down_revision = "20261103_0002_agent_permissions"
branch_labels = None
depends_on = None


def upgrade():
    for name, kind in (("sort_order", sa.Float()), ("media_kind", sa.String(16)), ("width", sa.Integer()), ("height", sa.Integer()), ("duration_ms", sa.Integer())):
        op.add_column("knowledge_attachments", sa.Column(name, kind, nullable=True))
    op.execute("UPDATE knowledge_attachments SET media_kind = CASE WHEN lower(mime_type) LIKE 'image/%' THEN 'image' WHEN lower(mime_type) LIKE 'video/%' THEN 'video' ELSE 'file' END")
    op.create_table("docs_clip_ingest_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("docs_library_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("docs_libraries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("topic_node_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key_type", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.CHAR(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("docs_library_id", "key_type", "key_hash", "topic_node_id", name="uq_docs_clip_ingest_keys"))
    op.create_index("ix_docs_clip_ingest_keys_lookup", "docs_clip_ingest_keys", ["docs_library_id", "key_type", "key_hash"])


def downgrade():
    op.drop_index("ix_docs_clip_ingest_keys_lookup", table_name="docs_clip_ingest_keys")
    op.drop_table("docs_clip_ingest_keys")
    for name in ("duration_ms", "height", "width", "media_kind", "sort_order"):
        op.drop_column("knowledge_attachments", name)
