"""Remove the obsolete user-level route preference."""
from alembic import op

revision = "20261121_0001_drop_last_route"
down_revision = "20261118_0001_job_muse_binding"
branch_labels = None
depends_on = None

def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("UPDATE users SET user_settings = (user_settings::jsonb - 'last_used_llm_route')::json WHERE user_settings::jsonb ? 'last_used_llm_route'")

def downgrade():
    # Removed preference values cannot be recovered.
    pass

