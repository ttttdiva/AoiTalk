"""Keep scoped, corroborated tool flows separate from legacy generated notes."""
import sqlalchemy as sa
from alembic import op

revision = "20270114_card_skill_evidence"
down_revision = "20270113_statement_byte_size"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("card_skills", sa.Column("evidence", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("card_skills", "evidence")
