"""Move the retired Grok Build CLI candidate model to grok-4.7.

Only rows that still carry the previous default are migrated: provider
``grok-cli`` with model exactly ``grok-build``.  A model a user chose
deliberately (any other value, including ``grok-build-0.1``) is preserved.
This mirrors ``_migrate_grok_cli_model`` for ``app_config_settings``; the
Alembic revision itself is the one-time gate, so a value set after this
migration has run is never rewritten by it.
"""
from alembic import op

revision = "20261121_0002_grok_candidate"
down_revision = "20261121_0001_drop_last_route"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "UPDATE free_team_candidate_models SET model = 'grok-4.7' "
        "WHERE provider = 'grok-cli' AND model = 'grok-build'"
    )


def downgrade():
    # Migrated rows cannot be distinguished from rows a user set to
    # ``grok-4.7`` deliberately, so there is nothing safe to restore.
    pass
