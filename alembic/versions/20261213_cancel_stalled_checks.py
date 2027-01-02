"""Cancel the secretary's stalled-check Jobs left unfinished.

Stall detection no longer starts a secretary LLM Job; the notice is written deterministically by the
Task scheduler. Stalled-check Jobs still queued, running or waiting, and their open steps, are cancelled.
Columns are checked first because older databases may lack some of them; nothing is dropped.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261213_cancel_stalled_checks"
down_revision = "20261213_tool_results_utc"
branch_labels = None
depends_on = None

_ORIGIN = "task-recorder:stalled:%"


def _columns(inspector, table):
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    jobs = _columns(inspector, "agent_jobs")
    if not {"id", "origin_ref", "status"} <= jobs:
        return
    items = _columns(inspector, "agent_work_items")
    if {"job_id", "state"} <= items:
        stamp = ", cancelled_at = now() AT TIME ZONE 'utc'" if "cancelled_at" in items else ""
        op.execute(sa.text(
            f"UPDATE agent_work_items SET state = 'cancelled'{stamp} "
            "WHERE state NOT IN ('succeeded', 'failed', 'cancelled', 'dead_letter') AND job_id IN ("
            "SELECT id FROM agent_jobs WHERE origin_ref LIKE :origin "
            "AND status NOT IN ('succeeded', 'failed', 'cancelled'))"
        ).bindparams(origin=_ORIGIN))
    stamps = "".join(f", {name} = now() AT TIME ZONE 'utc'" for name in ("terminal_at", "updated_at") if name in jobs)
    op.execute(sa.text(
        f"UPDATE agent_jobs SET status = 'cancelled'{stamps} "
        "WHERE origin_ref LIKE :origin AND status NOT IN ('succeeded', 'failed', 'cancelled')"
    ).bindparams(origin=_ORIGIN))


def downgrade():
    # The cancelled Jobs belonged to a removed mechanism; there is nothing to restart them with.
    pass
