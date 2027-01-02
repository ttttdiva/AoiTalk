"""Store file sizes beyond the signed 32-bit range."""

import sqlalchemy as sa
from alembic import op

revision = "20270112_attachment_sizes"
down_revision = "20270111_doc_intake_start"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("task_attachments", "knowledge_attachments"):
        op.alter_column(table, "size_bytes", existing_type=sa.Integer(), type_=sa.BigInteger())


def downgrade():
    for table in ("task_attachments", "knowledge_attachments"):
        op.alter_column(table, "size_bytes", existing_type=sa.BigInteger(), type_=sa.Integer())
