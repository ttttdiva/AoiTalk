"""カンバンのカード台帳を作り、使用量記録の種別を新しい名前へ揃える。"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270103_kanban_cards"
down_revision = "20270102_task_status_open"
branch_labels = None
depends_on = None

_OLD_NAME = "her" "mes"  # 保存済みの行だけが持つ旧い名前


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "kanban_cards",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("owner_id", uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("source_ref", sa.String(255)),
        sa.Column("task_id", uuid, sa.ForeignKey("tasks.id", ondelete="SET NULL")),
        sa.Column("project_id", uuid, sa.ForeignKey("projects.id", ondelete="SET NULL")),
        sa.Column("conversation_id", uuid),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("folder", sa.Text()),
        sa.Column("worktree", sa.JSON()),
        sa.Column("assignee", sa.String(32)),
        sa.Column("route", sa.JSON()),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("board_card_id", sa.String(64)),
        sa.Column("run_id", sa.String(64)),
        sa.Column("summary", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.Column("result", sa.JSON()),
        sa.Column("told_status", sa.String(16)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
        sa.UniqueConstraint("owner_id", "key", name="uq_kanban_cards_owner_key"),
    )
    op.create_index("ix_kanban_cards_status_priority", "kanban_cards", ["status", "priority", "created_at"])
    op.create_index("ix_kanban_cards_owner_created", "kanban_cards", ["owner_id", "created_at"])
    op.create_index("ix_kanban_cards_task", "kanban_cards", ["task_id"])
    op.create_index("ix_kanban_cards_source", "kanban_cards", ["source", "source_ref"])
    op.add_column("automation_runs", sa.Column("card_id", uuid))
    # edition:personal begin personal-ai
    # Museとのつながりは、旧仕事だけでなくカードからも使う。
    op.execute("ALTER TABLE agent_job_muse_bindings DROP CONSTRAINT IF EXISTS agent_job_muse_bindings_job_id_fkey")
    # edition:personal end personal-ai
    # 仕事を割り振っていた役は無くなった。割り当て済みのタスクには、進める本人の名前を出す。
    op.execute("UPDATE agents SET display_name = 'AoiDots', state = 'retired' WHERE slug LIKE 'mediaops-media-director%'")
    _name_cards_in_automations()
    op.execute(sa.text("UPDATE token_usage SET request_type = 'aoidots', agent_name = 'AoiDots' WHERE request_type = :old")
               .bindparams(old=_OLD_NAME))
    # 無くなったスイッチと、仕事の旧い同時実行の設定。同時に進める数はカンバンの設定が持つ。
    op.execute(sa.text("""UPDATE app_config_settings SET value = ((value::jsonb - :old)
        #- '{agent_jobs,task_dispatch}' #- '{agent_jobs,v2_orchestrator}' #- '{agent_jobs,agents}')::json"""
        ).bindparams(old=_OLD_NAME))


def _name_cards_in_automations() -> None:
    """保存済みの自動化(暗号化された定義)の実行方法とイベント名を、カードの名前へ書き換える。"""
    from sqlalchemy.orm import Session

    from src.memory.models.automation_platform import AutomationDefinition

    def renamed(value):
        if isinstance(value, dict):
            return {"card_id" if key == "job_id" else key: renamed(item) for key, item in value.items()}
        if isinstance(value, list):
            return [renamed(item) for item in value]
        return "card." + value[4:] if value in ("job.started", "job.completed", "job.failed") else value

    with Session(op.get_bind()) as session:
        for row in session.scalars(sa.select(AutomationDefinition)):
            spec = {**row.spec, "trigger": renamed(row.spec.get("trigger"))}
            if spec.get("execution_mode") == "job":
                spec["execution_mode"] = "card"
            if spec != row.spec:
                row.spec = spec
        session.flush()


def downgrade() -> None:
    op.drop_column("automation_runs", "card_id")
    op.drop_table("kanban_cards")
