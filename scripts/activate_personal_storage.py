"""Explicit, transaction-scoped activation of the career and finance tables.

Never run during startup. The staged revision chain also contains unrelated
features, so only load the three approved table definitions. The existing
Alembic revision and the owner's import rows are not rewritten.
"""
from pathlib import Path
import runpy

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {
    "20261022_0102_personal_career.py": {
        "personal_career_sources", "personal_career_source_selections",
        "personal_career_profile_versions", "personal_career_profile_confirmations",
    },
    "20261022_0201_personal_finance_datasets.py": {
        "personal_finance_entries", "personal_finance_datasets",
        "personal_finance_dataset_members",
    },
    "20261022_0104_personal_finance_receipt_candidates.py": {
        "personal_finance_receipt_candidates",
    },
}
DECISIONS = "personal_finance_import_decisions"
FK = "fk_personal_finance_import_decisions_owned_entry"


def activate(connection):
    if connection.dialect.name != "postgresql" or not connection.in_transaction():
        raise ValueError("PostgreSQL transaction required")
    connection.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
    connection.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
    connection.exec_driver_sql("SET LOCAL search_path = public")
    if not connection.exec_driver_sql("SELECT pg_try_advisory_xact_lock(410022, 102)").scalar_one():
        raise RuntimeError("Another activation is running")
    before = set(inspect(connection).get_table_names(schema="public"))
    if not {"users", DECISIONS, "personal_finance_import_batches", "personal_finance_import_rows"} <= before:
        raise RuntimeError("Current user and import schema required")
    expected = set().union(*GROUPS.values())
    with Operations.context(MigrationContext.configure(connection)) as op:
        for filename, tables in GROUPS.items():
            if tables <= before:
                continue
            if tables & before:
                raise RuntimeError(f"Incomplete schema for {filename}")
            runpy.run_path(str(ROOT / "migrations/staged/personal" / filename))["upgrade"]()
        fks = {fk["name"]: fk for fk in inspect(connection).get_foreign_keys(DECISIONS)}
        if FK not in fks:
            op.create_foreign_key(FK, DECISIONS, "personal_finance_entries",
                                  ["owner_user_id", "entry_id"], ["owner_user_id", "id"])
        else:
            fk = fks[FK]
            if (fk["referred_table"] != "personal_finance_entries"
                    or fk["constrained_columns"] != ["owner_user_id", "entry_id"]
                    or fk["referred_columns"] != ["owner_user_id", "id"]):
                raise RuntimeError("Unexpected entry ownership constraint")
    after = set(inspect(connection).get_table_names(schema="public"))
    if after != before | expected:
        raise RuntimeError("Unexpected table list")
    return sorted(after - before)
