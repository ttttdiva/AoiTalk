"""Owner-wide Vellium engine settings and one profile per owner and character.

Vellium 49be0c0 stores engine settings per user and ce_profiles per character, shared by
all chats. Existing bindings keep their stored copy until the owner saves a layer, so this
revision copies nothing. Downgrade drops only these two tables.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261221_vellium_layers"
down_revision = "20261220_vellium_store"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_engine_owner_settings",
        sa.Column("owner_id", sa.String(128), primary_key=True),
        sa.Column("config", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("config LIKE 'enc:v1:%'"),
    )
    op.create_table(
        "character_engine_profiles",
        sa.Column("owner_id", sa.String(128), primary_key=True),
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("config", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("config LIKE 'enc:v1:%'"),
    )


def downgrade():
    op.drop_table("character_engine_profiles")
    op.drop_table("character_engine_owner_settings")
