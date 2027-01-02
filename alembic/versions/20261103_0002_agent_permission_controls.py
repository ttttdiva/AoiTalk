"""Add the stable Agent permission-controls switch."""
from alembic import op
import sqlalchemy as sa

revision = "20261103_0002_agent_permissions"
down_revision = "20261103_0001_recipe_duration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agents", sa.Column(
        "permission_controls_enabled", sa.Boolean(), nullable=False,
        server_default=sa.false(),
    ))


def downgrade() -> None:
    op.drop_column("agents", "permission_controls_enabled")
