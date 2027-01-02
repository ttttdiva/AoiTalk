"""Store optional effort with owner-ranked temporary routes."""
from alembic import op
import sqlalchemy as sa

revision = "20261211_priority_effort"
down_revision = "20261211_automation_scan_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("model_priority_rules", sa.Column("effort", sa.String(32), nullable=True))
    op.execute(sa.text("UPDATE model_priority_rules SET effort = 'xhigh' "
                       "WHERE direction = 'prefer' AND rank IS NOT NULL "
                       "AND ledger_id IN ('claude_opus', 'claude_sonnet', 'fable')"))


def downgrade():
    op.drop_column("model_priority_rules", "effort")
