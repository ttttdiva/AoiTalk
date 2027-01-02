"""Allow human-provided Job inputs without an associated attempt."""
from alembic import op
import sqlalchemy as sa

revision = "20261115_0001_job_inputs"
down_revision = "20261114_0002_cw_scan_hold"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "agent_job_artifacts" not in inspector.get_table_names():
        return
    columns = {column["name"]: column for column in inspector.get_columns("agent_job_artifacts")}
    for name in ("step_id", "attempt_id"):
        if name in columns and not columns[name]["nullable"]:
            op.alter_column("agent_job_artifacts", name, nullable=True)


def downgrade():
    # Human inputs can exist without an attempt; deleting them is not reversible.
    pass
