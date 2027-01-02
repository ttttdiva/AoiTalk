"""Upgrade active Sol selections while preserving immutable execution history."""
from __future__ import annotations

import hashlib
import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "20261130_sol_active_routes"
down_revision = "20261128_gemini_image_price"
branch_labels = None
depends_on = None


def _upgrade_routes(value):
    if isinstance(value, list):
        return [_upgrade_routes(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _upgrade_routes(item) for key, item in value.items()}
    if (value.get("provider") in {"openai", "codex-cli"}
            and value.get("model") == "gpt-5.6-sol"
            and value.get("billing") != "paid"
            and value.get("billing_mode") != "paid"):
        result["provider"] = "openai"
        result["model"] = "gpt-6.1-sol"
    return result


def _content_hash(row):
    # Frozen copy of the AgentRevision content contract at this migration.
    payload = {
        "agent_id": str(row["agent_id"]),
        "display_name": str(row["display_name"] or ""),
        "mission": str(row["mission"] or ""),
        "responsibility_summary": str(row["responsibility_summary"] or ""),
        "operational_instructions": str(row["operational_instructions"] or ""),
        "capability_ceiling": list(row["capability_ceiling"] or []),
        "wake_policy": dict(row["wake_policy"] or {}),
        "budget_policy": dict(row["budget_policy"] or {}),
        "concurrency_policy": dict(row["concurrency_policy"] or {}),
    }
    for key in ("model_overrides", "tool_ids", "delegate_policy"):
        if row[key] is not None:
            payload[key] = row[key]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upgrade():
    conn = op.get_bind()
    meta = sa.MetaData()
    agents = sa.Table("agents", meta, autoload_with=conn)
    revisions = sa.Table("agent_revisions", meta, autoload_with=conn)
    sessions = sa.Table("conversation_sessions", meta, autoload_with=conn)
    # Serialize against normal revision creation, which locks the Agent row.
    active_ids = conn.execute(sa.select(agents.c.id).where(
        agents.c.state == "active").order_by(agents.c.id).with_for_update()).scalars().all()
    for agent_id in active_ids:
        latest = conn.execute(sa.select(revisions).where(
            revisions.c.agent_id == agent_id).order_by(
                revisions.c.version.desc()).limit(1)).mappings().first()
        if latest is None or latest["model_overrides"] is None:
            continue
        overrides = _upgrade_routes(latest["model_overrides"])
        if overrides == latest["model_overrides"]:
            continue
        row = dict(latest)
        row.update(id=uuid.uuid4(), version=latest["version"] + 1,
                   model_overrides=overrides,
                   idempotency_key=f"migration:sol61:{latest['id']}")
        row["created_at"] = sa.func.now()
        row["content_hash"] = _content_hash(row)
        conn.execute(revisions.insert().values(**row))
    # Only the live selector is migrated, not chat history, bindings or runs.
    candidates = conn.execute(sa.select(sessions.c.id, sessions.c.context).where(
        sessions.c.deleted_at.is_(None),
        sa.cast(sessions.c.context, sa.Text).contains("gpt-5.6-sol")
    ).order_by(sessions.c.id).with_for_update()).mappings().all()
    for row in candidates:
        context = row["context"]
        if not isinstance(context, dict):
            continue
        settings = context.get("chat_llm_settings")
        if not isinstance(settings, dict):
            continue
        main = settings.get("main_route")
        new = _upgrade_routes(main)
        if new != main:
            conn.execute(sessions.update().where(sessions.c.id == row["id"]).values(
                context={**context, "chat_llm_settings": {**settings, "main_route": new}}))


def downgrade():
    # New revisions and explicitly chosen current routes are indistinguishable.
    # Never rewrite immutable history or undo a user's later model selection.
    pass
