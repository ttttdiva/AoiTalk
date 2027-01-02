"""使わないスキル関連の表と列を消す。

- 分類・プリセット・連鎖、ブラウザ手順の実行記録、使用記録、提案の履歴の表を消す。
- skill_proposals は、本人専用スキルを新しく作る提案だけを持つ形にする。
  それ以外の提案（共有・プロジェクトのスキル、既存スキルの更新）は扱う機能が無いので消す。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270107_skills_tidy"
down_revision = "20270106_clip_intake_no_atlas"
branch_labels = None
depends_on = None

_TABLES = (
    "skill_proposal_history",
    "skill_usage_receipts",
    "skill_executions",
    "skill_categories",
    "skill_presets",
    "skill_chains",
)
_COLUMNS = (
    "project_id",
    "receipt_id",
    "operation",
    "reason_type",
    "target_scope",
    "target_path",
    "base_snapshot",
    "base_text",
    "base_hash",
    "base_version",
    "applied_version",
    "idempotency_key",
)


def upgrade() -> None:
    columns = {item["name"] for item in sa.inspect(op.get_bind()).get_columns("skill_proposals")}
    if {"target_scope", "operation"} <= columns:
        op.execute("DELETE FROM skill_proposals WHERE target_scope <> 'user' OR operation <> 'create'")
    # 列の索引・外部キー・検査制約は、列と一緒に消える。
    for name in _COLUMNS:
        op.execute(f"ALTER TABLE skill_proposals DROP COLUMN IF EXISTS {name}")
    for name in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {name}")


def downgrade() -> None:
    raise NotImplementedError("消した表の内容は戻せない。戻すときはバックアップから復元する。")
