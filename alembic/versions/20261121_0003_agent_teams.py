"""Add owner-scoped teams and import the legacy map groups once."""
import copy
import uuid
from alembic import op
import sqlalchemy as sa

revision = "20261121_0003_agent_teams"
down_revision = "20261121_0002_grok_candidate"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("agent_teams",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(160)), sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()), sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("archived_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("user_id", "key", name="uq_agent_teams_owner_key"))
    op.create_table("agent_team_members",
        sa.Column("team_id", sa.Uuid(), sa.ForeignKey("agent_teams.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("agent_id", sa.Uuid(), sa.ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(80), primary_key=True), sa.Column("label", sa.String(200)),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("role IN ('leader', 'worker', 'reviewer', 'verifier')", name="ck_agent_team_members_role"))
    op.create_index("uq_agent_team_one_leader", "agent_team_members", ["team_id"], unique=True,
                    postgresql_where=sa.text("role = 'leader'"), sqlite_where=sa.text("role = 'leader'"))
    bind = op.get_bind()
    metadata = sa.MetaData()
    users = sa.Table("users", metadata, sa.Column("id", sa.Uuid()), sa.Column("user_settings", sa.JSON()))
    agents = sa.Table("agents", metadata, sa.Column("id", sa.Uuid()), sa.Column("created_by", sa.Uuid()))
    teams = sa.Table("agent_teams", metadata, sa.Column("id", sa.Uuid()), sa.Column("user_id", sa.Uuid()),
                     sa.Column("name", sa.String()), sa.Column("sort_order", sa.Integer()))
    members = sa.Table("agent_team_members", metadata, sa.Column("team_id", sa.Uuid()),
                       sa.Column("agent_id", sa.Uuid()), sa.Column("role", sa.String()), sa.Column("sort_order", sa.Integer()))
    for user_id, settings in bind.execute(sa.select(users.c.id, users.c.user_settings)):
        if not isinstance(settings, dict) or not isinstance(settings.get("agent_map"), dict):
            continue
        old = settings["agent_map"].get("teams")
        if not isinstance(old, list):
            continue
        owned = set(bind.execute(sa.select(agents.c.id).where(agents.c.created_by == user_id)).scalars())
        for order, item in enumerate(old):
            if not isinstance(item, dict):
                continue
            team_id = uuid.uuid4()
            name = str(item.get("name") or "").strip()[:200] or "チーム"
            bind.execute(teams.insert().values(id=team_id, user_id=user_id, name=name, sort_order=order))
            seen = set()
            for position, raw in enumerate(item.get("members") if isinstance(item.get("members"), list) else []):
                try:
                    agent_id = uuid.UUID(str(raw))
                except (ValueError, TypeError, AttributeError):
                    continue
                if agent_id in owned and agent_id not in seen:
                    bind.execute(members.insert().values(team_id=team_id, agent_id=agent_id, role="worker", sort_order=position))
                    seen.add(agent_id)
        updated = copy.deepcopy(settings)
        updated["agent_map"].pop("teams", None)
        bind.execute(users.update().where(users.c.id == user_id).values(user_settings=updated))


def downgrade():
    op.drop_index("uq_agent_team_one_leader", table_name="agent_team_members")
    op.drop_table("agent_team_members")
    op.drop_table("agent_teams")
