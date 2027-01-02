"""Drive document intake start time for new-file detection.

Adds the nullable UTC cut-off to existing connections and sets it for connections
already enabled with a selected folder, so files moved in from elsewhere are not
mistaken for new uploads.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270111_doc_intake_start"
down_revision = "20270110_librarian_read_messages"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("google_drive_document_connections", sa.Column("intake_started_at", sa.DateTime(), nullable=True))
    op.execute(sa.text(
        "UPDATE google_drive_document_connections SET intake_started_at = CURRENT_TIMESTAMP AT TIME ZONE 'UTC' "
        "WHERE intake_started_at IS NULL AND enabled = true AND folder_id IS NOT NULL"
    ))


def downgrade():
    op.drop_column("google_drive_document_connections", "intake_started_at")
