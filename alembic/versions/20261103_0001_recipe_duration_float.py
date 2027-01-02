"""Preserve fractional video recipe durations on legacy integer schemas."""
from alembic import op
import sqlalchemy as sa

revision = "20261103_0001_recipe_duration"
down_revision = "20261102_0001_reservation_pool"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name not in {"postgresql", "sqlite"}:
        raise RuntimeError("Unsupported dialect for recipe duration migration")
    columns = sa.inspect(bind).get_columns("media_creative_recipe_revisions")
    column = next((item for item in columns if item["name"] == "duration_seconds"), None)
    if column is None:
        raise RuntimeError("Recipe duration column is missing")
    current = column["type"]
    if isinstance(current, sa.Float):
        return
    if not isinstance(current, sa.Integer):
        raise RuntimeError("Unsupported recipe duration column type")
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("media_creative_recipe_revisions") as batch:
            batch.alter_column("duration_seconds", existing_type=current, type_=sa.Float(), existing_nullable=True)
    else:
        op.alter_column(
            "media_creative_recipe_revisions", "duration_seconds",
            existing_type=current, type_=sa.Float(), existing_nullable=True,
            postgresql_using="duration_seconds::double precision",
        )


def downgrade() -> None:
    raise RuntimeError("Recipe duration precision migration is irreversible")
