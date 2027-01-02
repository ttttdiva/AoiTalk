"""本人専用のスキル(user scope)と、頻出依頼の検知記録を追加する。

- skill_proposals / skill_usage_receipts の scope に 'user' を許可する。
- skill_suggestion_candidates / skill_suggestion_states を作る。依頼の本文は保存しない。

downgrade は 'user' の行が残っていると制約の作り直しで失敗する。個人スキルの
記録を黙って消さないための挙動であり、必要なら運用者が先に整理する。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270101_skill_suggestions"
down_revision = "20261231_personal_health_system"
branch_labels = None
depends_on = None

_SCOPE_CHECKS = (
    ("skill_usage_receipts", "skill_scope", "ck_skill_usage_receipts_scope"),
    ("skill_proposals", "target_scope", "ck_skill_proposals_scope"),
)


def _set_scope_checks(allowed: str) -> None:
    for table, column, name in _SCOPE_CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"{column} IN ({allowed})")


def upgrade() -> None:
    _set_scope_checks("'global', 'project', 'user'")
    op.create_table(
        "skill_suggestion_candidates",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", sa.String(length=200), nullable=False),
        sa.Column("proposal_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("centroid", sa.Text(), nullable=False),
        sa.Column("embedding_identity", sa.String(length=200), nullable=False),
        sa.Column("conversation_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["proposal_id"], ["skill_proposals.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "outcome IN ('proposed', 'not_task', 'unsafe_draft')",
            name="ck_skill_suggestion_candidates_outcome",
        ),
    )
    op.create_index(
        "ix_skill_suggestion_candidates_user_id", "skill_suggestion_candidates", ["user_id"]
    )
    op.create_index(
        "ix_skill_suggestion_candidates_proposal_id",
        "skill_suggestion_candidates",
        ["proposal_id"],
    )
    op.create_table(
        "skill_suggestion_states",
        sa.Column("user_id", sa.String(length=200), primary_key=True, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=True),
        sa.Column("scanned_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("skill_suggestion_states")
    op.drop_table("skill_suggestion_candidates")
    _set_scope_checks("'global', 'project'")
