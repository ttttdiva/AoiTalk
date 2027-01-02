"""Owner-approved work that a roleplay character asked the owner's agents to do.

One row per accepted request. The work description and the final result are
encrypted; only identity, status, the reserved cost and timestamps are indexed
for the owner-and-character daily limit. Downgrade drops only this table.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261222_character_delegations"
down_revision = "20261221_vellium_layers"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_engine_delegations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("conversation_messages.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("job_id", sa.String(64), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("reserved_cost", sa.BigInteger(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("payload LIKE 'enc:v1:%'"),
    )
    op.create_index("ix_character_engine_delegations_ledger", "character_engine_delegations",
                    ["owner_id", "character_id", "created_at"])
    op.create_index("ix_character_engine_delegations_session", "character_engine_delegations",
                    ["session_id", "character_id", "status"])


def downgrade():
    op.drop_index("ix_character_engine_delegations_session", table_name="character_engine_delegations")
    op.drop_index("ix_character_engine_delegations_ledger", table_name="character_engine_delegations")
    op.drop_table("character_engine_delegations")
