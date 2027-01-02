"""移行時点のAoiDots旧優先指示を終了し、統括Neonの既存期限のみ維持する。"""
from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "20261217_dots_selection"
down_revision = "e959b4b3a6cc"
branch_labels = None
depends_on = None

_ROLES = (
    "desk", "supervisor", "design", "team_lead", "coding", "worker", "review", "verify",
    "secretary", "librarian", "lead", "light", "vision", "ui_design", "writing",
)


def upgrade() -> None:
    connection = op.get_bind()
    if not sa.inspect(connection).has_table("model_priority_rules"):
        return
    rules = sa.table(
        "model_priority_rules",
        sa.column("use", sa.String), sa.column("direction", sa.String),
        sa.column("ledger_id", sa.String), sa.column("rank", sa.Integer),
        sa.column("effort", sa.String), sa.column("until_reset", sa.Boolean),
        sa.column("expires_at", sa.DateTime),
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    row = rules.c
    # Never infer a deadline from the migration time. A reset rule with no
    # recorded deadline is expired, as are old general-purpose preferences.
    active = sa.and_(
        row.use.in_(_ROLES), row.direction == "prefer",
        sa.or_(row.expires_at.is_(None), row.expires_at > now),
    )
    retain = sa.and_(
        row.use == "supervisor",
        row.ledger_id.in_(("gemini_web_neon", "antigravity_neon", "gemini_direct_neon")),
        row.expires_at.is_not(None),
    )
    connection.execute(rules.update().where(active, ~retain).values(expires_at=now, until_reset=False))
    connection.execute(rules.update().where(active, retain).values(rank=1, effort="high", until_reset=False))


def downgrade() -> None:
    # Expiration is irreversible. A rollback must not resurrect a prior instruction.
    pass
