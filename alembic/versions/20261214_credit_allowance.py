"""Shared USD allowance ledger for granted API credit (all models and execution paths)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261214_credit_allowance"
down_revision = "20261214_docs_identity"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "credit_allowance_pools",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("provider", sa.String(40), nullable=False, server_default="openai"),
        sa.Column("organization_id", sa.String(120), nullable=False, server_default=""),
        sa.Column("funding_class", sa.String(32), nullable=False, server_default="granted_credit"),
        sa.Column("epoch_id", sa.String(120), nullable=False),
        sa.Column("epoch_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "credit_allowance_reservations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "pool_id",
            sa.String(80),
            sa.ForeignKey("credit_allowance_pools.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("epoch_id", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="reserved"),
        sa.Column("kind", sa.String(24), nullable=False, server_default="request"),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("organization_id", sa.String(120), nullable=False, server_default=""),
        sa.Column("model", sa.String(240), nullable=False, server_default=""),
        sa.Column("caller", sa.String(120), nullable=False, server_default=""),
        sa.Column("estimate_usd", sa.Numeric(24, 6), nullable=False, server_default="0"),
        sa.Column("actual_usd", sa.Numeric(24, 6), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.create_index("ix_credit_allowance_reservations_pool_id", "credit_allowance_reservations", ["pool_id"])
    op.create_index("ix_credit_allowance_reservation_pool_status", "credit_allowance_reservations", ["pool_id", "status"])
    op.create_index("ix_credit_allowance_reservation_pool_created", "credit_allowance_reservations", ["pool_id", "created_at"])
    op.create_index(
        "ix_credit_allowance_reservation_pool_epoch_status",
        "credit_allowance_reservations",
        ["pool_id", "epoch_id", "status"],
    )


def downgrade():
    # The reservation ledger is billing evidence; a downgrade must not erase it.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM credit_allowance_reservations LIMIT 1")).first():
        raise RuntimeError("Credit allowance reservations exist; downgrade would lose billing evidence")
    op.drop_index("ix_credit_allowance_reservation_pool_epoch_status", table_name="credit_allowance_reservations")
    op.drop_index("ix_credit_allowance_reservation_pool_created", table_name="credit_allowance_reservations")
    op.drop_index("ix_credit_allowance_reservation_pool_status", table_name="credit_allowance_reservations")
    op.drop_index("ix_credit_allowance_reservations_pool_id", table_name="credit_allowance_reservations")
    op.drop_table("credit_allowance_reservations")
    op.drop_table("credit_allowance_pools")
