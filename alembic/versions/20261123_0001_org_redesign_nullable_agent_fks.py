"""組織再設計 Step 1: 過去履歴を壊さず未使用 Agent を物理削除できるよう FK を NULL 許容 + ON DELETE SET NULL へ変更する。

Revision ID: 20261123_org_nullable_fks
Revises: 20261123_task_priority_medium
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261123_org_nullable_fks"
down_revision = "20261123_task_priority_medium"
branch_labels = None
depends_on = None


def _replace_fk_set_null(
    table_name: str,
    column_name: str,
    ref_table: str,
    new_fk_name: str,
) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return
    columns = {col["name"]: col for col in inspector.get_columns(table_name)}
    if column_name not in columns:
        return

    fks = [
        fk
        for fk in inspector.get_foreign_keys(table_name)
        if fk.get("constrained_columns") == [column_name]
        and fk.get("referred_table") == ref_table
    ]

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column(column_name, nullable=True)
            for fk in fks:
                if fk.get("name"):
                    batch_op.drop_constraint(fk["name"], type_="foreignkey")
            batch_op.create_foreign_key(
                new_fk_name,
                ref_table,
                [column_name],
                ["id"],
                ondelete="SET NULL",
            )
        return

    if not columns[column_name].get("nullable", True):
        op.alter_column(table_name, column_name, nullable=True)

    already_set_null = False
    for fk in fks:
        fk_name = fk.get("name")
        ondelete = str((fk.get("options") or {}).get("ondelete") or "").upper()
        if ondelete == "SET NULL" and not already_set_null:
            already_set_null = True
            continue
        if fk_name:
            op.drop_constraint(fk_name, table_name, type_="foreignkey")
    if not already_set_null:
        op.create_foreign_key(
            new_fk_name,
            table_name,
            ref_table,
            [column_name],
            ["id"],
            ondelete="SET NULL",
        )


_BINDING_IMMUTABLE = (
    "id",
    "session_id",
    "agent_id",
    "agent_revision_id",
    "revision_version",
    "display_name",
    "mission",
    "responsibility_summary",
    "operational_instructions",
    "capability_ceiling",
    "route_snapshot",
    "revision_content_hash",
    "snapshot_hash",
    "created_at",
)


def _update_binding_immutable_guard() -> None:
    """Allow only non-NULL -> NULL archival transition on agent_id / agent_revision_id."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "conversation_agent_bindings" not in inspector.get_table_names():
        return
    cols = {col["name"] for col in inspector.get_columns("conversation_agent_bindings")}
    tracked = [name for name in _BINDING_IMMUTABLE if name in cols]
    if not tracked:
        return

    if bind.dialect.name == "postgresql":
        parts: list[str] = []
        for name in tracked:
            if name in ("agent_id", "agent_revision_id"):
                parts.append(
                    f"(NEW.{name} IS DISTINCT FROM OLD.{name} "
                    f"AND NOT (OLD.{name} IS NOT NULL AND NEW.{name} IS NULL))"
                )
            elif name in ("capability_ceiling", "route_snapshot"):
                parts.append(f"to_jsonb(NEW.{name}) IS DISTINCT FROM to_jsonb(OLD.{name})")
            else:
                parts.append(f"NEW.{name} IS DISTINCT FROM OLD.{name}")
        comparisons = " OR ".join(parts)
        op.execute(sa.text(
            "CREATE OR REPLACE FUNCTION conversation_agent_bindings_immutable_guard() "
            "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
            f"IF {comparisons} THEN RAISE EXCEPTION 'conversation_agent_binding_immutable'; "
            "END IF; RETURN NEW; END; $$"
        ))
    elif bind.dialect.name == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS conversation_agent_bindings_immutable_update"))
        parts = []
        for name in tracked:
            if name in ("agent_id", "agent_revision_id"):
                parts.append(
                    f"(NEW.{name} IS NOT OLD.{name} "
                    f"AND NOT (OLD.{name} IS NOT NULL AND NEW.{name} IS NULL))"
                )
            else:
                parts.append(f"NEW.{name} IS NOT OLD.{name}")
        comparisons = " OR ".join(parts)
        op.execute(sa.text(
            "CREATE TRIGGER conversation_agent_bindings_immutable_update "
            "BEFORE UPDATE ON conversation_agent_bindings BEGIN "
            f"SELECT CASE WHEN ({comparisons}) THEN "
            "RAISE(ABORT, 'conversation_agent_binding_immutable') END; END"
        ))


def upgrade() -> None:
    _replace_fk_set_null(
        "agent_jobs",
        "owner_agent_id",
        "agents",
        "agent_jobs_owner_agent_id_fkey",
    )
    _replace_fk_set_null(
        "conversation_agent_bindings",
        "agent_id",
        "agents",
        "fk_conversation_agent_bindings_agent_id",
    )
    _replace_fk_set_null(
        "conversation_agent_bindings",
        "agent_revision_id",
        "agent_revisions",
        "fk_conversation_agent_bindings_revision_id",
    )
    _update_binding_immutable_guard()


def downgrade() -> None:
    # NULL 行が存在しうるため安全に NOT NULL へは戻さず、FK のみそのまま維持する。
    pass
