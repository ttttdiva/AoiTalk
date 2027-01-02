"""Persist external work reports for registered repositories."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '20261121_apps_external'
down_revision = '20261121_apps_registry'
branch_labels = None
depends_on = None


def upgrade():
    u = postgresql.UUID(as_uuid=True)
    op.create_table('app_external_work',
        sa.Column('id', u, primary_key=True),
        sa.Column('repo_id', u, sa.ForeignKey('app_repositories.id', ondelete='CASCADE'), nullable=False),
        sa.Column('owner_user_id', u, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('branch', sa.Text(), nullable=False), sa.Column('worktree', sa.Text()),
        sa.Column('identity', sa.Text(), nullable=False),
        sa.Column('task_id', u, sa.ForeignKey('tasks.id', ondelete='SET NULL')),
        sa.Column('agent', sa.String(255)), sa.Column('state', sa.String(32), nullable=False),
        sa.Column('summary', sa.Text()), sa.Column('reviewed_sha', sa.String(64)),
        sa.Column('verification', sa.Text()), sa.Column('operation_json', sa.JSON()),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('owner_user_id', 'repo_id', 'identity', name='uq_app_external_work_owner_repo_identity'))


def downgrade():
    op.drop_table('app_external_work')
