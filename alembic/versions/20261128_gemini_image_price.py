"""Store the provenance of administrator-confirmed usage estimates."""

from alembic import op
import sqlalchemy as sa


revision = "20261128_gemini_image_price"
down_revision = "20261128_gemini_credit"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("token_usage", sa.Column("pricing_reconciliation", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("token_usage", "pricing_reconciliation")
