"""Track owner edits separately from helper completions, including existing installations."""

from alembic import op
import sqlalchemy as sa

revision = "20261213_character_control"
down_revision = "20261213_character_engine"
branch_labels = None
depends_on = None

_TABLE = "character_engine_bindings"
_COLUMN = "control_generation"


def upgrade():
    columns = sa.inspect(op.get_bind()).get_columns(_TABLE)
    current = next((item for item in columns if item["name"] == _COLUMN), None)
    if current is None:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.BigInteger(), nullable=False, server_default=sa.text("0")))
        return
    # An intermediate checkout already supplied this column without a default.
    # Keep every observed generation and only initialize missing values.
    if current["nullable"]:
        bindings = sa.table(_TABLE, sa.column(_COLUMN, sa.BigInteger()))
        op.execute(bindings.update().where(bindings.c.control_generation.is_(None)).values(control_generation=0))
    if current["nullable"] or current.get("default") is None:
        with op.batch_alter_table(_TABLE) as batch:
            batch.alter_column(_COLUMN, existing_type=sa.BigInteger(), nullable=False, server_default=sa.text("0"))


def downgrade():
    op.drop_column(_TABLE, _COLUMN)
