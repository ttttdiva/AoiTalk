"""Remove the superseded agent runtime tables and snapshot columns.

Revision ID: 20261105_0003_drop_agent_legacy
Revises: 20261105_0002_job_workspace
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from alembic import op
import sqlalchemy as sa

revision = "20261105_0003_drop_agent_legacy"
down_revision = "20261105_0002_job_workspace"
branch_labels = None
depends_on = None

_LOG = logging.getLogger("alembic.runtime.migration")
_TABLES = (
    "dots_dialogue_operation_receipts", "dots_dialogue_outbox",
    "dots_dialogue_requests", "dots_dialogue_subscriptions", "dots_dialogue_bindings",
    "conversation_dispatch_outbox", "agent_dialogue_inputs", "agent_dialogue_deliveries",
    "agent_dialogue_usage", "agent_dialogue_reservations", "agent_dialogue_budget_roots",
    "agent_dialogues", "agent_private_roots", "agent_delegation_budget_reservations",
    "agent_delegation_artifacts", "agent_delegations",
    "agent_team_graph_revisions", "agent_team_graphs", "agent_run_edges",
)
_COLUMNS = ("agent_team_id", "execution_profile_id", "allowed_subagent_ids")
_BINDING_IMMUTABLE = (
    "id", "session_id", "agent_id", "agent_revision_id", "revision_version",
    "display_name", "mission", "responsibility_summary", "operational_instructions",
    "capability_ceiling", "route_snapshot", "revision_content_hash", "snapshot_hash", "created_at",
)


def _uuid_text(value: object) -> str:
    """Match ORM UUID projections even when SQLite reflection returns hex."""
    if value is None:
        return ""
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return str(value)


def _move_chat_dispatch(bind: sa.engine.Connection, tables: set[str]) -> None:
    if "agent_runs" not in tables:
        return
    for name, type_, nullable, default in (
        ("dispatch_payload", sa.JSON(), True, None),
        ("dispatch_status", sa.String(32), True, None),
        ("dispatch_attempts", sa.Integer(), False, sa.text("0")),
        ("dispatch_lease_owner", sa.String(64), True, None),
        ("dispatch_lease_token", sa.String(64), True, None),
        ("dispatch_lease_expires_at", sa.DateTime(), True, None),
        ("dispatch_delivered_at", sa.DateTime(), True, None),
        ("dispatch_updated_at", sa.DateTime(), True, None),
    ):
        op.add_column("agent_runs", sa.Column(name, type_, nullable=nullable, server_default=default))
    op.create_index("ix_agent_runs_dispatch_status", "agent_runs", ["dispatch_status"])
    op.create_index("ix_agent_runs_dispatch_lease_expires_at", "agent_runs", ["dispatch_lease_expires_at"])
    metadata = sa.MetaData()
    runs = sa.Table("agent_runs", metadata, autoload_with=bind)
    dialogue_runs: set[str] = set()
    dialogue_work: set[str] = set()
    if "agent_dialogue_deliveries" in tables:
        deliveries = sa.Table("agent_dialogue_deliveries", metadata, autoload_with=bind)
        for row in bind.execute(sa.select(deliveries)).mappings():
            if row["receiver_run_id"] is not None:
                dialogue_runs.add(_uuid_text(row["receiver_run_id"]))
            for key in ("receiver_work_item_id", "transport_work_item_id"):
                if row[key] is not None:
                    dialogue_work.add(_uuid_text(row[key]))
    if "conversation_dispatch_outbox" not in tables:
        _cancel_dialogue_runs_and_work(bind, tables, metadata, dialogue_runs, dialogue_work)
        return
    outbox = sa.Table("conversation_dispatch_outbox", metadata, autoload_with=bind)
    fields = ("payload", "status", "attempts", "lease_owner", "lease_token", "lease_expires_at", "delivered_at", "updated_at")
    rows = bind.execute(sa.select(outbox, runs.c.run_metadata, runs.c.status.label("run_status")).join(runs, outbox.c.run_id == runs.c.id))
    for row in rows.mappings():
        payload = row["payload"] if isinstance(row["payload"], dict) else {}
        run_metadata = row["run_metadata"] if isinstance(row["run_metadata"], dict) else {}
        dialogue = bool(
            payload.get("_dialogue_transport") or payload.get("_dialogue_human_input")
            or payload.get("_dialogue_human_control") or payload.get("agent_dialogue")
            or payload.get("agent_dialogue_id") or payload.get("agent_dialogue_delivery_id")
            or run_metadata.get("agent_dialogue") or _uuid_text(row["run_id"]) in dialogue_runs
        )
        if dialogue:
            dialogue_runs.add(_uuid_text(row["run_id"]))
            cancelled_at = datetime.now(UTC).replace(tzinfo=None)
            values = {"dispatch_status": "cancelled", "dispatch_updated_at": cancelled_at}
            if row["run_status"] in ("queued", "running", "awaiting_approval", "uncertain"):
                values["status"] = "cancelled"
                values["ended_at"] = cancelled_at
            _LOG.warning("Cancelled legacy Dialogue dispatch run_id=%s; reissue as Job", row["run_id"])
        else:
            values = {f"dispatch_{field}": row[field] for field in fields}
        bind.execute(runs.update().where(runs.c.id == row["run_id"]).values(**values))
    _cancel_dialogue_runs_and_work(bind, tables, metadata, dialogue_runs, dialogue_work)


def _cancel_dialogue_runs_and_work(
    bind: sa.engine.Connection, tables: set[str], metadata: sa.MetaData,
    dialogue_runs: set[str], dialogue_work: set[str],
) -> None:
    runs = sa.Table("agent_runs", metadata, autoload_with=bind, extend_existing=True)
    now = datetime.now(UTC).replace(tzinfo=None)
    for row in bind.execute(sa.select(runs)).mappings():
        if _uuid_text(row["id"]) not in dialogue_runs:
            continue
        if row.get("work_item_id") is not None:
            dialogue_work.add(_uuid_text(row["work_item_id"]))
        if row["status"] in ("queued", "running", "awaiting_approval", "uncertain"):
            bind.execute(runs.update().where(runs.c.id == row["id"]).values(status="cancelled", ended_at=now))
    if "agent_work_items" not in tables:
        return
    work = sa.Table("agent_work_items", metadata, autoload_with=bind)
    for row in bind.execute(sa.select(work)).mappings():
        if row.get("job_id") is not None:
            continue
        if _uuid_text(row["id"]) not in dialogue_work and _uuid_text(row["active_agent_run_id"]) not in dialogue_runs:
            continue
        if row["state"] in ("succeeded", "failed", "cancelled", "dead_letter"):
            continue
        bind.execute(work.update().where(work.c.id == row["id"]).values(
            state="cancelled", lease_owner=None, lease_token=None, lease_expires_at=None,
            heartbeat_at=None, completed_at=now, cancelled_at=now, updated_at=now,
        ))


def _rehash_revisions(bind: sa.engine.Connection, tables: set[str]) -> dict[str, str]:
    if "agent_revisions" not in tables:
        return {}
    revisions = sa.Table("agent_revisions", sa.MetaData(), autoload_with=bind)
    if not set(_COLUMNS).issubset(revisions.c.keys()):
        return {}
    guard_trigger = False
    if bind.dialect.name == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS agent_revisions_no_update"))
    elif bind.dialect.name == "postgresql":
        # Long-lived databases may never have received the immutability trigger.
        guard_trigger = bind.execute(sa.text(
            "SELECT 1 FROM pg_trigger WHERE tgname = 'agent_revisions_no_update' "
            "AND tgrelid = 'agent_revisions'::regclass"
        )).scalar() is not None
        if guard_trigger:
            op.execute(sa.text("ALTER TABLE agent_revisions DISABLE TRIGGER agent_revisions_no_update"))
    hashes: dict[str, str] = {}
    for row in bind.execute(sa.select(revisions)).mappings():
        payload = {
            "agent_id": _uuid_text(row["agent_id"]),
            "display_name": str(row["display_name"] or ""),
            "mission": str(row["mission"] or ""),
            "responsibility_summary": str(row["responsibility_summary"] or ""),
            "operational_instructions": str(row["operational_instructions"] or ""),
            "capability_ceiling": list(row["capability_ceiling"] or []),
        }
        for name in ("wake_policy", "budget_policy", "concurrency_policy"):
            value = row[name]
            payload[name] = dict(value) if isinstance(value, dict) else {}
        for name in ("model_overrides", "tool_ids", "delegate_policy"):
            value = row[name]
            if value is not None:
                payload[name] = list(value or []) if name == "tool_ids" else dict(value) if isinstance(value, dict) else {}
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        hashes[_uuid_text(row["id"])] = digest
        bind.execute(revisions.update().where(revisions.c.id == row["id"]).values(content_hash=digest))
    if bind.dialect.name == "postgresql" and guard_trigger:
        op.execute(sa.text("ALTER TABLE agent_revisions ENABLE TRIGGER agent_revisions_no_update"))
    return hashes


def _rehash_bindings(bind: sa.engine.Connection, tables: set[str], revision_hashes: dict[str, str]) -> None:
    if "conversation_agent_bindings" not in tables:
        return
    metadata = sa.MetaData()
    binding = sa.Table("conversation_agent_bindings", metadata, autoload_with=bind)
    if not set(_COLUMNS).issubset(binding.c.keys()):
        return
    if bind.dialect.name == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS conversation_agent_bindings_immutable_update"))
    elif bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP TRIGGER IF EXISTS conversation_agent_bindings_immutable_update ON conversation_agent_bindings"))

    hash_map: dict[str, str] = {}
    for row in bind.execute(sa.select(binding)).mappings():
        tokens: list[str] = []
        for item in (row["capability_ceiling"] or [])[:128]:
            value = str(item or "").strip()
            if value and value not in tokens:
                tokens.append(value[:160])
        revision_hash = revision_hashes.get(_uuid_text(row["agent_revision_id"]), str(row["revision_content_hash"] or "")[:64])
        material = {
            "session_id": _uuid_text(row["session_id"]), "agent_id": _uuid_text(row["agent_id"]),
            "agent_revision_id": _uuid_text(row["agent_revision_id"]),
            "revision_version": int(row["revision_version"] or 0),
            "display_name": str(row["display_name"] or "")[:160],
            "mission": str(row["mission"] or ""),
            "responsibility_summary": str(row["responsibility_summary"] or ""),
            "operational_instructions": str(row["operational_instructions"] or ""),
            "capability_ceiling": tokens,
            "route_snapshot": row["route_snapshot"] if isinstance(row["route_snapshot"], dict) else {},
            "revision_content_hash": revision_hash,
        }
        digest = hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        hash_map[row["snapshot_hash"]] = digest
        bind.execute(binding.update().where(binding.c.id == row["id"]).values(snapshot_hash=digest, revision_content_hash=revision_hash))

    for table, column in (("agent_work_items", "metadata"), ("agent_runs", "run_metadata")):
        if table not in tables:
            continue
        item = sa.Table(table, metadata, autoload_with=bind)
        for row in bind.execute(sa.select(item.c.id, item.c[column])).mappings():
            value = row[column]
            if not isinstance(value, dict):
                continue
            value = dict(value)
            changed = False
            embedded = value.get("agent_binding")
            if isinstance(embedded, dict):
                embedded = dict(embedded)
                if embedded.get("snapshot_hash") in hash_map:
                    embedded["snapshot_hash"] = hash_map[embedded["snapshot_hash"]]
                    changed = True
                revision_hash = revision_hashes.get(_uuid_text(embedded.get("agent_revision_id")))
                if revision_hash and "revision_content_hash" in embedded:
                    embedded["revision_content_hash"] = revision_hash
                    changed = True
                value["agent_binding"] = embedded
            if value.get("agent_binding_snapshot_hash") in hash_map:
                value["agent_binding_snapshot_hash"] = hash_map[value["agent_binding_snapshot_hash"]]
                changed = True
            if changed:
                bind.execute(item.update().where(item.c.id == row["id"]).values({column: value}))


def _restore_binding_guard(bind: sa.engine.Connection) -> None:
    if bind.dialect.name == "sqlite":
        comparisons = " OR ".join(f"NEW.{name} IS NOT OLD.{name}" for name in _BINDING_IMMUTABLE)
        op.execute(sa.text(
            "CREATE TRIGGER conversation_agent_bindings_immutable_update "
            "BEFORE UPDATE ON conversation_agent_bindings BEGIN "
            f"SELECT CASE WHEN ({comparisons}) THEN "
            "RAISE(ABORT, 'conversation_agent_binding_immutable') END; END"
        ))
    elif bind.dialect.name == "postgresql":
        comparisons = " OR ".join(
            f"to_jsonb(NEW.{name}) IS DISTINCT FROM to_jsonb(OLD.{name})"
            if name in ("capability_ceiling", "route_snapshot")
            else f"NEW.{name} IS DISTINCT FROM OLD.{name}"
            for name in _BINDING_IMMUTABLE
        )
        op.execute(sa.text(
            "CREATE OR REPLACE FUNCTION conversation_agent_bindings_immutable_guard() "
            "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
            f"IF {comparisons} THEN RAISE EXCEPTION 'conversation_agent_binding_immutable'; "
            "END IF; RETURN NEW; END; $$"
        ))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    _move_chat_dispatch(bind, tables)
    revision_hashes = _rehash_revisions(bind, tables)
    _rehash_bindings(bind, tables, revision_hashes)

    # Only identifiers and states are logged; encrypted instructions and tokens are not.
    if "agent_dialogues" in tables:
        rows = bind.execute(sa.text(
            "SELECT id, state FROM agent_dialogues "
            "WHERE state NOT IN ('succeeded', 'failed', 'cancelled', 'expired')"
        ))
        for row in rows:
            _LOG.warning("Removed unfinished Dialogue id=%s state=%s; reissue as Job", row.id, row.state)
    if "agent_delegations" in tables:
        rows = bind.execute(sa.text(
            "SELECT id FROM agent_delegations WHERE completed_at IS NULL AND cancelled_at IS NULL"
        ))
        for row in rows:
            _LOG.warning("Removed unfinished Delegation id=%s; reissue as Job", row.id)

    # PostgreSQL requires cycle-breaking for delegation/artifact and graph/revision FKs.
    # Remove only constraints between tables being removed, never external constraints.
    present = set(_TABLES) & tables
    if bind.dialect.name == "postgresql":
        for table in _TABLES:
            if table not in present:
                continue
            for fk in inspector.get_foreign_keys(table):
                if fk["referred_table"] in present and fk.get("name"):
                    op.drop_constraint(fk["name"], table, type_="foreignkey")
    for table in _TABLES:
        if table in present:
            op.drop_table(table)

    if bind.dialect.name == "postgresql":
        for function in ("agent_dialogue_immutable_guard", "agent_dialogue_delivery_refs_guard", "agent_dialogue_input_refs_guard"):
            op.execute(sa.text(f"DROP FUNCTION IF EXISTS {function}()"))

    for table in ("agent_revisions", "conversation_agent_bindings"):
        if table not in tables:
            continue
        columns = {column["name"] for column in sa.inspect(bind).get_columns(table)}
        if not columns.intersection(_COLUMNS):
            continue
        with op.batch_alter_table(table) as batch:
            for column in _COLUMNS:
                if column in columns:
                    batch.drop_column(column)
        if table == "conversation_agent_bindings":
            _restore_binding_guard(bind)
            if bind.dialect.name == "postgresql":
                op.execute(sa.text(
                    "CREATE TRIGGER conversation_agent_bindings_immutable_update "
                    "BEFORE UPDATE ON conversation_agent_bindings FOR EACH ROW "
                    "EXECUTE FUNCTION conversation_agent_bindings_immutable_guard()"
                ))
        elif bind.dialect.name == "sqlite":
            # SQLite batch recreation drops triggers belonging to the old table.
            for operation, trigger in (("UPDATE", "agent_revisions_no_update"), ("DELETE", "agent_revisions_no_delete")):
                op.execute(sa.text(
                    f"CREATE TRIGGER {trigger} BEFORE {operation} ON agent_revisions "
                    "BEGIN SELECT RAISE(ABORT, 'agent_revisions rows are immutable'); END"
                ))

    if "agent_runs" in tables:
        columns = {column["name"] for column in sa.inspect(bind).get_columns("agent_runs")}
        if "acting_subagent_id" in columns:
            for index in sa.inspect(bind).get_indexes("agent_runs"):
                if "acting_subagent_id" in index.get("column_names", ()):
                    op.drop_index(index["name"], table_name="agent_runs")
            with op.batch_alter_table("agent_runs") as batch:
                batch.drop_column("acting_subagent_id")

    # edition:personal begin free-team
    if "free_team_reservations" in tables:
        columns = {column["name"] for column in sa.inspect(bind).get_columns("free_team_reservations")}
        if "member_key" in columns:
            with op.batch_alter_table("free_team_reservations") as batch:
                batch.drop_column("member_key")
    # edition:personal end free-team


def downgrade() -> None:
    raise RuntimeError("Deleted agent runtime data cannot be restored; restore a database backup")
