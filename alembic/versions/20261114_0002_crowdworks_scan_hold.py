"""CrowdWorks の検索 run の採否に「保留（pending）」を加える。

本人プロフィール未入力のように「条件が揃えば採用し得る」案件を rejected にせず、理由付きで
保留にして、理由が解消したら次の検索 run の候補に戻す。``crowdworks_scan_items.decision`` の
CHECK 制約に ``pending`` を加えるだけで、列・既存行は変えない（既存の adopted / rejected はそのまま）。

制約が無い DB（部分適用・手動で外した DB）でも失敗しないよう、``IF EXISTS`` で外してから作り直す。
テーブルが無い DB（この機能より前の DB）では何もしない。
"""

from alembic import op
import sqlalchemy as sa

revision = "20261114_0002_cw_scan_hold"
down_revision = "20261114_0001_hb_select_state"
branch_labels = None
depends_on = None

_TABLE = "crowdworks_scan_items"
_CONSTRAINT = "ck_crowdworks_scan_items_decision"


def _has_table() -> bool:
    return _TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _has_table():
        return
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    op.execute(
        f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} "
        "CHECK (decision IS NULL OR decision IN ('adopted', 'rejected', 'pending'))"
    )


def downgrade() -> None:
    if not _has_table():
        return
    # 保留は旧スキーマに無い。理由コードを残したまま、旧スキーマが許す rejected に戻す。
    op.execute(f"UPDATE {_TABLE} SET decision = 'rejected' WHERE decision = 'pending'")
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    op.execute(
        f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} "
        "CHECK (decision IS NULL OR decision IN ('adopted', 'rejected'))"
    )
