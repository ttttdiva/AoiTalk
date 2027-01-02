"""Add explicit repository integration fallback settings."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '20261128_integration_fallback'
down_revision = '20261126_0001_openai_sol'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('app_repositories') as batch:
        batch.add_column(sa.Column('integration_fallback_agent_id', postgresql.UUID(as_uuid=True)))
        batch.add_column(sa.Column('integration_fallback_after_minutes', sa.Integer(), nullable=False, server_default=sa.text('30')))
        batch.create_foreign_key(
            'fk_app_repositories_integration_fallback_agent',
            'agents', ['integration_fallback_agent_id'], ['id'], ondelete='SET NULL',
        )
        batch.create_check_constraint(
            'ck_app_repositories_integration_fallback_minutes',
            'integration_fallback_after_minutes BETWEEN 1 AND 45',
        )


def downgrade():
    with op.batch_alter_table('app_repositories') as batch:
        batch.drop_constraint('ck_app_repositories_integration_fallback_minutes', type_='check')
        batch.drop_constraint('fk_app_repositories_integration_fallback_agent', type_='foreignkey')
        batch.drop_column('integration_fallback_after_minutes')
        batch.drop_column('integration_fallback_agent_id')
