"""Drop the AI teams: the two tables and the receipts of the removed seed.

A normal Job starts from the director, and every 担当 it spawns runs under the same agent, so
nothing reads a team any more. No other table refers to these two. Downgrade restores the empty
tables only.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261227_drop_agent_teams"
down_revision = "20261227_personal_doc_intake"
branch_labels = None
depends_on = None


def upgrade():
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for name in ("agent_team_members", "agent_teams"):
        if name in tables:
            op.drop_table(name)
    if "app_config_settings" in tables:
        # Receipts of the removed seed (d5_v1, org_v2, owner_purpose_memberships_v1), one per owner.
        op.execute(sa.text(r"DELETE FROM app_config_settings WHERE key LIKE 'agent\_team\_seed\_%' ESCAPE '\'"))


def downgrade():
    op.create_table(
        "agent_teams",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(160)),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("archived_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("user_id", "key", name="uq_agent_teams_owner_key"),
    )
    op.create_table(
        "agent_team_members",
        sa.Column("team_id", sa.Uuid(), sa.ForeignKey("agent_teams.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("agent_id", sa.Uuid(), sa.ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(80), primary_key=True),
        sa.Column("label", sa.String(200)),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("role IN ('leader', 'worker', 'reviewer', 'verifier')", name="ck_agent_team_members_role"),
    )
    op.create_index("uq_agent_team_one_leader", "agent_team_members", ["team_id"], unique=True,
                    postgresql_where=sa.text("role = 'leader'"), sqlite_where=sa.text("role = 'leader'"))
