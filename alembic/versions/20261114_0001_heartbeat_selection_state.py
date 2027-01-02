"""heartbeat_run_states に Heartbeat 固有の選択状態（selection_state_json）を追加する。

Project Steward の記憶の巡回位置と、evidence と関連記憶のページ送りの位置を保存する。
cursor_json とは別の列にする（旧コードは cursor の形を厳密に読む）。nullable で、既存行は NULL のまま。
起動時に自動適用されるので、列が既にある場合は何もしない（再実行・部分適用に安全）。
downgrade も列がある場合だけ drop する。
"""

from alembic import op
import sqlalchemy as sa

revision = "20261114_0001_hb_select_state"
down_revision = "20261113_0001_cw_scan_items"
branch_labels = None
depends_on = None

_TABLE = "heartbeat_run_states"
_COLUMN = "selection_state_json"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return False
    return _COLUMN in {column["name"] for column in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    op.add_column(_TABLE, sa.Column(_COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    if not _has_column():
        return
    op.drop_column(_TABLE, _COLUMN)
