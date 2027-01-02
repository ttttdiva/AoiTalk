"""Upgrade the complimentary Sol candidate without rewriting its quota ledger."""

from alembic import op

revision = "20261126_0001_openai_sol"
down_revision = "20261123_model_priority_rules"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        UPDATE free_team_candidate_models
        SET model = 'gpt-6.1-sol'
        WHERE id = 'openai-sol'
          AND provider = 'openai'
          AND credential_profile_id = 'openai-complimentary'
          AND model = 'gpt-5.6-sol'
        """
    )


def downgrade():
    # An intentional choice of the new model is indistinguishable from a migrated row.
    pass
