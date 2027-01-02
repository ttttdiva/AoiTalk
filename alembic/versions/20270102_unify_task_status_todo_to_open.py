"""タスクステータス 'todo'（未着手）を 'open'（オープン）へ一本化するデータ移行。

- tasks / task_occurrences / local_tasks の status='todo' を 'open' へ更新する
- tasks.status / task_occurrences.status の DB server_default を 'open' へ更新する
- task_recurrence_rules の reset_status_to / trigger_status が 'todo' の行を 'open' へ更新する
- downgrade では 'open' に統合された既存データを 'todo' へ安全に分離復元できないためデータ更新は no-op とする
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270102_task_status_open"
down_revision = "20270101_skill_suggestions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE tasks SET status = 'open' WHERE LOWER(TRIM(status)) = 'todo'"
    )
    op.execute(
        "UPDATE task_occurrences SET status = 'open' WHERE LOWER(TRIM(status)) = 'todo'"
    )
    op.execute(
        "UPDATE local_tasks SET status = 'open' WHERE LOWER(TRIM(status)) = 'todo'"
    )
    op.execute(
        "UPDATE task_recurrence_rules SET reset_status_to = 'open' "
        "WHERE LOWER(TRIM(reset_status_to)) = 'todo'"
    )
    op.execute(
        "UPDATE task_recurrence_rules SET trigger_status = 'open' "
        "WHERE LOWER(TRIM(trigger_status)) = 'todo'"
    )
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.alter_column(
            "status",
            existing_type=sa.String(32),
            server_default="open",
        )
    with op.batch_alter_table("task_occurrences") as batch_op:
        batch_op.alter_column(
            "status",
            existing_type=sa.String(32),
            server_default="open",
        )


def downgrade() -> None:
    # 'open' に統合された既存データを 'todo' へ安全に分離復元できないため no-op とする。
    pass
