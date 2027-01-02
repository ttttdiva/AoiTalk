"""Add owner-scoped Apps repository registry."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '20261121_apps_registry'
down_revision = '20261121_0003_agent_teams'
branch_labels = None
depends_on = None


def upgrade():
    u = postgresql.UUID(as_uuid=True)
    op.create_table('app_repositories',
        sa.Column('id', u, primary_key=True),
        sa.Column('owner_user_id', u, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('path', sa.Text(), nullable=False),
        sa.Column('identity', sa.Text(), nullable=False),
        sa.Column('observed_identity', sa.Text()),
        sa.Column('app_id', u, sa.ForeignKey('apps.id', ondelete='CASCADE'), nullable=True),
        sa.Column('archived', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('manual', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('scan_error', sa.Text()),
        sa.Column('default_branch', sa.String(255)),
        sa.Column('auto_integrate', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('push_after_merge', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint('owner_user_id', 'identity', name='uq_app_repositories_owner_identity'))
    op.create_index('ix_app_repositories_owner_user_id', 'app_repositories', ['owner_user_id'])
    op.create_table('app_repository_parents',
        sa.Column('parent_id', u, sa.ForeignKey('app_repositories.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('repository_id', u, sa.ForeignKey('app_repositories.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('excluded', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_table('app_repository_parents')
    op.drop_index('ix_app_repositories_owner_user_id', table_name='app_repositories')
    op.drop_table('app_repositories')
