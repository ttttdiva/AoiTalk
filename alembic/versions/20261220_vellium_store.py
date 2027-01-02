"""Encrypted Vellium branch projections. The original binding and event stream stay authoritative."""

import sqlalchemy as sa
from alembic import op

revision = "20261220_vellium_store"
down_revision = "20261217_dots_selection"
branch_labels = None
depends_on = None

_BINDINGS = "character_engine_bindings"
_SCOPE = ["session_id", "character_id", "owner_id"]
_INDEX = "uq_character_engine_binding_owner"
_TABLES = (
    "ce_profiles", "ce_sessions", "ce_memories", "ce_embeddings", "ce_events",
    "ce_beliefs", "ce_goals", "ce_snapshots", "ce_analysis_log", "ce_runs", "ce_retrievals",
)


def upgrade():
    # A composite FK also checks the owner. The existing PK already guarantees this uniqueness.
    op.create_index(_INDEX, _BINDINGS, _SCOPE, unique=True)
    for name in _TABLES:
        op.create_table(
            "vellium_" + name,
            sa.Column("session_id", sa.Uuid(), primary_key=True),
            sa.Column("character_id", sa.Uuid(), primary_key=True),
            sa.Column("owner_id", sa.String(128), primary_key=True),
            sa.Column("branch_id", sa.String(64), primary_key=True),
            sa.Column("ordinal", sa.BigInteger(), primary_key=True),
            sa.Column("generation", sa.BigInteger(), nullable=False),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(_SCOPE, [f"{_BINDINGS}.{key}" for key in _SCOPE], ondelete="CASCADE"),
            sa.CheckConstraint("length(branch_id) > 0 AND ordinal >= 0 AND generation >= 0"),
            sa.CheckConstraint("payload LIKE 'enc:v1:%'"),
        )


def downgrade():
    for name in reversed(_TABLES):
        op.drop_table("vellium_" + name)
    op.drop_index(_INDEX, table_name=_BINDINGS)
