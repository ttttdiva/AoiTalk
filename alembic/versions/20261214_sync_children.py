"""Cover recursive sync visibility lookups, including archived descendants."""

from alembic import op
import sqlalchemy as sa

revision = "20261214_sync_children"
down_revision = "20261214_ui_reads"
branch_labels = None
depends_on = None

# sync_v3_emit_docs_visibility traverses parent_id without a library or
# archive filter. Filtering out archived nodes would lose tombstone events.
INDEXES = (("ix_knowledge_sync_children", "knowledge_nodes", "(parent_id, id)"),)


def upgrade():
    bind = op.get_bind()
    for name, table, definition in INDEXES:
        if bind.dialect.name == "postgresql":
            # The production deployment builds the index concurrently first.
            valid = bind.scalar(sa.text(
                "SELECT i.indisvalid AND i.indisready AND i.indrelid = to_regclass(:table) "
                "AND i.indpred IS NULL AND i.indnkeyatts = 2 "
                "AND pg_get_indexdef(i.indexrelid, 1, true) = 'parent_id' "
                "AND pg_get_indexdef(i.indexrelid, 2, true) = 'id' "
                "FROM pg_index i WHERE i.indexrelid = to_regclass(:name)"
            ), {"name": name, "table": table})
            if valid is False:
                raise RuntimeError("Invalid sync children index: " + name)
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {definition}")


def downgrade():
    for name, table, _ in INDEXES:
        op.drop_index(name, table_name=table)
