"""Owner-scoped, source-anchored roleplay state. Never rewrite existing transcripts."""

from alembic import op
import sqlalchemy as sa

revision = "20261213_character_engine"
down_revision = "20261213_agent_job_stop_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_engine_bindings",
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("character_id", sa.Uuid(), sa.ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("policy", sa.Text(), nullable=False),
        sa.Column("analysis_status", sa.String(32), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "character_engine_events",
        sa.Column("session_id", sa.Uuid(), primary_key=True),
        sa.Column("character_id", sa.Uuid(), primary_key=True),
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("conversation_messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("generation", sa.BigInteger(), primary_key=True),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("observation", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id", "character_id"], ["character_engine_bindings.session_id", "character_engine_bindings.character_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_character_engine_origin", "character_engine_events", ["message_id"])


def downgrade():
    op.drop_table("character_engine_events")
    op.drop_table("character_engine_bindings")
