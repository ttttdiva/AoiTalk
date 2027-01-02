"""Add comprehensive personal health tables and persist Drive health scan snapshot."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261231_personal_health_system"
down_revision = "20261230_remove_sibyl_char"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "google_drive_health_connections",
        sa.Column("last_complete_scan", sa.Text(), nullable=True),
    )

    op.create_table(
        "personal_health_checkups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("exam_date", sa.Date(), nullable=False),
        sa.Column("exam_type", sa.String(40), server_default="annual", nullable=False),
        sa.Column("extraction_status", sa.String(24), server_default="manual", nullable=False),
        sa.Column("extraction_provider", sa.String(40), nullable=True),
        sa.Column("source_sha256", sa.String(64), nullable=True),
        sa.Column("source_docs_node_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("unread_pages", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("payload_enc", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
    )
    op.create_index("ix_health_checkups_owner_date", "personal_health_checkups", ["user_id", "exam_date"])
    op.create_index("ix_health_checkups_owner_sha256", "personal_health_checkups", ["user_id", "source_sha256"])

    op.create_table(
        "personal_health_meals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("eaten_at", sa.DateTime(), nullable=False),
        sa.Column("eaten_date_jst", sa.Date(), nullable=False),
        sa.Column("meal_slot", sa.String(24), server_default="other", nullable=False),
        sa.Column("estimation_status", sa.String(24), server_default="manual", nullable=False),
        sa.Column("confidence", sa.String(16), nullable=True),
        sa.Column("source_sha256", sa.String(64), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("payload_enc", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_health_meals_owner_idempotency"),
    )
    op.create_index("ix_health_meals_owner_date", "personal_health_meals", ["user_id", "eaten_date_jst"])

    op.create_table(
        "personal_health_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("logged_at", sa.DateTime(), nullable=False),
        sa.Column("logged_date_jst", sa.Date(), nullable=False),
        sa.Column("log_type", sa.String(32), server_default="condition", nullable=False),
        sa.Column("severity", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(16), server_default="web", nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("payload_enc", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_health_logs_owner_idempotency"),
    )
    op.create_index("ix_health_logs_owner_date", "personal_health_logs", ["user_id", "logged_date_jst"])
    op.create_index("ix_health_logs_owner_type", "personal_health_logs", ["user_id", "log_type"])

    op.create_table(
        "personal_health_plans",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), server_default="goal", nullable=False),
        sa.Column("status", sa.String(24), server_default="active", nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("remind_days_before", sa.Integer(), server_default="14", nullable=False),
        sa.Column("related_checkup_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("linked_task_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("payload_enc", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_health_plans_owner_idempotency"),
    )
    op.create_index("ix_health_plans_owner_kind", "personal_health_plans", ["user_id", "kind"])
    op.create_index("ix_health_plans_owner_due", "personal_health_plans", ["user_id", "due_date"])

    op.create_table(
        "personal_health_preferences",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ai_chat_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "allowed_domains",
            sa.JSON(),
            server_default=sa.text('\'["wearable","checkups","meals","logs","plans"]\''),
            nullable=False,
        ),
        sa.Column("require_privacy_guard", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("insights_notifications_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("personal_health_preferences")
    op.drop_table("personal_health_plans")
    op.drop_table("personal_health_logs")
    op.drop_table("personal_health_meals")
    op.drop_table("personal_health_checkups")
    op.drop_column("google_drive_health_connections", "last_complete_scan")
