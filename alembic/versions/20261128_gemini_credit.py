"""Store administrator-observed Gemini credit snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261128_gemini_credit"
down_revision = "20261128_integration_fallback"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "free_team_gemini_credit_evidence",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("credential_profile_id", sa.String(100), sa.ForeignKey("free_team_credential_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("credential_fingerprint", sa.String(128), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("credential_profile_id", "observed_at", name="uq_free_team_gemini_credit_profile_observed"),
    )


def downgrade():
    op.drop_table("free_team_gemini_credit_evidence")
