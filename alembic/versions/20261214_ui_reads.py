"""Indexed page children and bounded recent Task history."""
from alembic import op
import sqlalchemy as sa

revision = "20261214_ui_reads"
down_revision = "20261214_docs_identity"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_knowledge_parent_active_order", "knowledge_nodes",
     "(parent_id, sort_order, created_at) WHERE archived_at IS NULL"),
    ("ix_task_activity_recent", "task_activities", "(task_id, created_at DESC, id DESC)"),
)


def upgrade():
    # The live host can prebuild these same indexes concurrently, before
    # running the ordinary migration. A new installation can stay atomic.
    bind = op.get_bind()
    for name, table, definition in INDEXES:
        if bind.dialect.name == "postgresql":
            valid = bind.scalar(sa.text(
                "SELECT i.indisvalid AND i.indisready AND i.indrelid = to_regclass(:table) "
                "FROM pg_index i WHERE i.indexrelid = to_regclass(:name)"
            ), {"name": name, "table": table})
            if valid is False:
                raise RuntimeError("Incomplete or foreign index: " + name)
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {definition}")


def downgrade():
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
