"""Remove the 5 MiB cap on personal finance statement imports."""

import sqlalchemy as sa
from alembic import op

revision = "20270113_statement_byte_size"
down_revision = "20270112_attachment_sizes"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(
        "ck_personal_finance_import_batches_byte_size",
        "personal_finance_import_batches",
        type_="check",
    )
    op.alter_column(
        "personal_finance_import_batches",
        "byte_size",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
    )
    op.create_check_constraint(
        "ck_personal_finance_import_batches_byte_size",
        "personal_finance_import_batches",
        "byte_size >= 1",
    )


def downgrade():
    op.drop_constraint(
        "ck_personal_finance_import_batches_byte_size",
        "personal_finance_import_batches",
        type_="check",
    )
    op.alter_column(
        "personal_finance_import_batches",
        "byte_size",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
    )
    op.create_check_constraint(
        "ck_personal_finance_import_batches_byte_size",
        "personal_finance_import_batches",
        "byte_size BETWEEN 1 AND 5242880",
    )
