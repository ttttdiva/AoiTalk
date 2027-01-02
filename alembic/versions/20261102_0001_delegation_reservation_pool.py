"""Widen per-attempt aggregate output reservation to the planner maximum."""
from alembic import op

revision = "20261102_0001_reservation_pool"
down_revision = "20261101_0002_graph_archive"
branch_labels = None
depends_on = None


def _replace_check(upper: int) -> None:
    with op.batch_alter_table("agent_delegation_budget_reservations") as batch:
        batch.drop_constraint("ck_delegation_budget_output_tokens", type_="check")
        batch.create_check_constraint("ck_delegation_budget_output_tokens", f"output_tokens BETWEEN 256 AND {upper}")


def upgrade() -> None:
    _replace_check(16384)


def downgrade() -> None:
    _replace_check(8192)
