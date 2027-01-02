"""Store agent_job_tool_results.created_at in UTC and convert existing rows.

Existing rows were written by the server default ``CURRENT_TIMESTAMP`` into a
``timestamp without time zone`` column, i.e. the wall clock of the database
session's ``TimeZone``. Interpret them in that same setting and convert to UTC
like every other Job table. With ``TimeZone = UTC`` the values do not change.
"""

from alembic import op
import sqlalchemy as sa

revision = "20261213_tool_results_utc"
down_revision = "20261211_priority_effort"
branch_labels = None
depends_on = None

_TABLE = "agent_job_tool_results"


def _has_column() -> bool:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return False
    return bool(bind.execute(sa.text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = :table AND column_name = 'created_at'"
    ), {"table": _TABLE}).scalar())


def upgrade():
    if not _has_column():
        return
    op.execute(
        f"UPDATE {_TABLE} SET created_at = "
        "(created_at AT TIME ZONE current_setting('TimeZone')) AT TIME ZONE 'UTC'"
    )
    op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN created_at SET DEFAULT timezone('utc', now())")


def downgrade():
    if not _has_column():
        return
    op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP")
    op.execute(
        f"UPDATE {_TABLE} SET created_at = "
        "(created_at AT TIME ZONE 'UTC') AT TIME ZONE current_setting('TimeZone')"
    )
