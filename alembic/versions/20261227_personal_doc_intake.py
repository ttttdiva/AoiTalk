"""Drive scan folder intake receipts and owner-decided document follow-ups.

Adds three empty tables. Existing Docs, tasks and the health Drive connection are not changed.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261227_personal_doc_intake"
down_revision = "20261226_character_personas"
branch_labels = None
depends_on = None


def _uuid():
    return postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "google_drive_document_connections",
        sa.Column("user_id", _uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("account_id", sa.String(255)),
        sa.Column("email", sa.String(255)),
        sa.Column("access_token", sa.Text()),
        sa.Column("refresh_token", sa.Text()),
        sa.Column("expires_at", sa.DateTime()),
        sa.Column("oauth_state_hash", sa.String(64)),
        sa.Column("oauth_verifier", sa.Text()),
        sa.Column("oauth_expires_at", sa.DateTime()),
        sa.Column("oauth_scope", sa.String(120)),
        sa.Column("scope", sa.String(120)),
        sa.Column("folder_id", sa.String(255)),
        sa.Column("folder_name", sa.String(255)),
        sa.Column("recognition", sa.String(16), nullable=False, server_default="local"),
        sa.Column("trash_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_attempt_at", sa.DateTime()),
        sa.Column("last_sync_at", sa.DateTime()),
        sa.Column("sync_status", sa.String(40), nullable=False, server_default="idle"),
    )
    op.create_table(
        "google_drive_document_receipts",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column("user_id", _uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.String(255), nullable=False),
        sa.Column("folder_id", sa.String(255), nullable=False),
        sa.Column("file_id", sa.String(255), nullable=False),
        sa.Column("revision", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(120), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("replacement", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("duplicate", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("preexisting", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("error_message", sa.String(200)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime()),
        sa.Column("topic_node_id", _uuid(), sa.ForeignKey("knowledge_nodes.id", ondelete="SET NULL")),
        sa.Column("document_sha256", sa.String(64)),
        sa.Column("preserved_at", sa.DateTime()),
        sa.Column("ocr_coverage", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("trash_status", sa.String(16), nullable=False, server_default="none"),
        sa.Column("trash_reason", sa.String(80)),
        sa.Column("trashed_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("user_id", "account_id", "file_id", "revision",
                            name="uq_drive_document_receipt_revision"),
        sa.CheckConstraint("status IN ('excluded','pending','importing','stored','failed','missing')",
                           name="ck_drive_document_receipt_status"),
        sa.CheckConstraint("trash_status IN ('none','pending','trashing','trashed','blocked')",
                           name="ck_drive_document_receipt_trash_status"),
    )
    op.create_index("ix_drive_document_receipt_owner", "google_drive_document_receipts", ["user_id", "updated_at"])
    op.create_table(
        "personal_document_followups",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column("owner_user_id", _uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("topic_node_id", _uuid(), sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("field_key", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("suggested_date", sa.Date(), nullable=False),
        sa.Column("printed_date", sa.Date(), nullable=False),
        sa.Column("document_name", sa.String(120), nullable=False),
        sa.Column("field_label", sa.String(40), nullable=False),
        sa.Column("page_index", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("action", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("task_id", _uuid(), sa.ForeignKey("tasks.id", ondelete="SET NULL")),
        sa.Column("decided_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("topic_node_id", "field_key", "kind", name="uq_personal_document_followup"),
        sa.CheckConstraint("kind IN ('printed_deadline','suggested_recheck')",
                           name="ck_personal_document_followup_kind"),
        sa.CheckConstraint("status IN ('open','accepted','dismissed')", name="ck_personal_document_followup_status"),
    )
    op.create_index("ix_personal_document_followup_owner", "personal_document_followups",
                    ["owner_user_id", "status", "suggested_date"])


def downgrade():
    op.drop_table("personal_document_followups")
    op.drop_table("google_drive_document_receipts")
    op.drop_table("google_drive_document_connections")
