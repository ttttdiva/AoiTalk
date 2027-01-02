"""Add durable Job engine records.

Revision ID: 20261105_0001_agent_jobs
Revises: 20261103_0002_agent_permissions
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261105_0001_agent_jobs"
down_revision = "20261103_0002_agent_permissions"
branch_labels = None
depends_on = None

_OLD_STATES = "'pending','claimed','running','awaiting_approval','blocked','retry_wait','uncertain','succeeded','failed','cancelled','dead_letter'"
_NEW_STATES = "'pending','waiting','claimed','running','awaiting_approval','blocked','retry_wait','uncertain','succeeded','failed','cancelled','dead_letter'"


def _existing_check_constraints(table: str) -> set[str]:
    """Names of the CHECK constraints currently present on ``table``.

    Long-lived databases predate some of the model-level constraints, so the
    migration only drops the ones that actually exist.
    """
    return {c["name"] for c in sa.inspect(op.get_bind()).get_check_constraints(table) if c.get("name")}


def upgrade() -> None:
    uid = UUID(as_uuid=True)
    timestamp = lambda: sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"))
    op.create_table("agent_jobs",
        sa.Column("id", uid, primary_key=True), sa.Column("owner_user_id", sa.String(200), nullable=False),
        sa.Column("owner_agent_id", uid, sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("origin_kind", sa.String(32), nullable=False), sa.Column("origin_ref", sa.String(255), nullable=False),
        sa.Column("origin_step_id", uid), sa.Column("project_id", uid, sa.ForeignKey("projects.id", ondelete="SET NULL")),
        sa.Column("title", sa.String(255), nullable=False), sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("dossier_json", sa.JSON(), nullable=False), sa.Column("budget_json", sa.JSON(), nullable=False),
        sa.Column("usage_json", sa.JSON(), nullable=False), sa.Column("result_summary", sa.Text()), sa.Column("result_json", sa.JSON()),
        sa.Column("idempotency_key", sa.String(255)), timestamp(),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("started_at", sa.DateTime()), sa.Column("terminal_at", sa.DateTime()), sa.Column("cancelled_by_user_id", sa.String(200)),
        sa.UniqueConstraint("owner_user_id", "idempotency_key", name="uq_agent_jobs_owner_idempotency"))
    for column in ("owner_user_id", "owner_agent_id", "status"):
        op.create_index(f"ix_agent_jobs_{column}", "agent_jobs", [column])
    item_checks = _existing_check_constraints("agent_work_items")
    with op.batch_alter_table("agent_work_items") as batch:
        batch.add_column(sa.Column("job_id", UUID(as_uuid=True), nullable=True))
        batch.add_column(sa.Column("step_kind", sa.String(32)))
        batch.add_column(sa.Column("step_key", sa.String(64)))
        batch.add_column(sa.Column("step_index", sa.Integer()))
        batch.add_column(sa.Column("depends_on_json", sa.JSON()))
        batch.add_column(sa.Column("assignee_role", sa.String(32)))
        batch.add_column(sa.Column("input_json", sa.JSON()))
        batch.add_column(sa.Column("output_json", sa.JSON()))
        batch.add_column(sa.Column("waiting_reason", sa.String(64)))
        batch.add_column(sa.Column("human_input_json", sa.JSON()))
        batch.add_column(sa.Column("route_plan_json", sa.JSON()))
        batch.add_column(sa.Column("route_cursor", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("review_round", sa.Integer(), nullable=False, server_default="0"))
        batch.create_foreign_key("fk_agent_work_items_job_id", "agent_jobs", ["job_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_agent_work_items_job_id", ["job_id"])
        if "ck_agent_work_items_state" in item_checks:
            batch.drop_constraint("ck_agent_work_items_state", type_="check")
        batch.create_check_constraint("ck_agent_work_items_state", f"state IN ({_NEW_STATES})")
    event_checks = _existing_check_constraints("agent_work_events")
    with op.batch_alter_table("agent_work_events") as batch:
        for column in ("from_state", "to_state"):
            if f"ck_agent_work_events_{column}" in event_checks:
                batch.drop_constraint(f"ck_agent_work_events_{column}", type_="check")
            batch.create_check_constraint(f"ck_agent_work_events_{column}", f"{column} IS NULL OR {column} IN ({_NEW_STATES})")
        if "ck_agent_work_events_status" in event_checks:
            batch.drop_constraint("ck_agent_work_events_status", type_="check")
        batch.create_check_constraint("ck_agent_work_events_status", f"status IS NULL OR status IN ({_NEW_STATES},'transient','permanent')")
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("executor_id", sa.String(32)))
        batch.add_column(sa.Column("route_json", sa.JSON()))
        batch.add_column(sa.Column("side_effects", sa.String(16), nullable=False, server_default="none"))
        batch.add_column(sa.Column("resume_handle_json", sa.JSON()))
        batch.add_column(sa.Column("failure_class", sa.String(32)))
        batch.add_column(sa.Column("progress_json", sa.JSON()))
        batch.add_column(sa.Column("quota_scope", sa.String(128)))
        batch.add_column(sa.Column("job_id", UUID(as_uuid=True)))
        batch.create_index("ix_agent_runs_job_id", ["job_id"])
    op.create_table("agent_job_artifacts", sa.Column("id", uid, primary_key=True),
        sa.Column("job_id", uid, sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step_id", uid, sa.ForeignKey("agent_work_items.id"), nullable=False),
        sa.Column("attempt_id", uid, sa.ForeignKey("agent_runs.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False), sa.Column("title", sa.String(255), nullable=False),
        sa.Column("content", sa.Text()), sa.Column("path", sa.Text()), sa.Column("sha256", sa.String(64)),
        sa.Column("metadata_json", sa.JSON(), nullable=False), timestamp(),
        sa.CheckConstraint("content IS NULL OR length(content) <= 65536", name="ck_agent_job_artifacts_content_length"))
    op.create_index("ix_agent_job_artifacts_job_id", "agent_job_artifacts", ["job_id"])
    op.create_table("agent_job_deliveries", sa.Column("id", uid, primary_key=True),
        sa.Column("job_id", uid, sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step_id", uid, sa.ForeignKey("agent_work_items.id")), sa.Column("target_kind", sa.String(32), nullable=False),
        sa.Column("target_ref", sa.String(255), nullable=False), sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("state", sa.String(32), nullable=False, server_default="pending"), sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"), sa.Column("lease_owner", sa.String(128)),
        sa.Column("lease_expires_at", sa.DateTime()), sa.Column("delivered_at", sa.DateTime()), sa.Column("error", sa.Text()), timestamp())
    for column in ("job_id", "state"):
        op.create_index(f"ix_agent_job_deliveries_{column}", "agent_job_deliveries", [column])
    op.create_table("agent_memories", sa.Column("id", uid, primary_key=True),
        sa.Column("agent_id", uid, sa.ForeignKey("agents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False), sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source_job_id", uid, sa.ForeignKey("agent_jobs.id", ondelete="SET NULL")), timestamp())
    op.create_index("ix_agent_memories_agent_id", "agent_memories", ["agent_id"])
    op.create_table("agent_job_events", sa.Column("id", uid, primary_key=True),
        sa.Column("job_id", uid, sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False), sa.Column("event_type", sa.String(80), nullable=False),
        sa.Column("from_status", sa.String(32)), sa.Column("to_status", sa.String(32)),
        sa.Column("step_id", uid, sa.ForeignKey("agent_work_items.id")), sa.Column("attempt_id", uid, sa.ForeignKey("agent_runs.id")),
        sa.Column("payload_json", sa.JSON(), nullable=False), timestamp(),
        sa.UniqueConstraint("job_id", "sequence", name="uq_agent_job_events_sequence"))
    op.create_index("ix_agent_job_events_job_id", "agent_job_events", ["job_id"])


def downgrade() -> None:
    for table in ("agent_job_events", "agent_memories", "agent_job_deliveries", "agent_job_artifacts"):
        op.drop_table(table)
    op.execute("UPDATE agent_work_items SET state = 'cancelled' WHERE state = 'waiting'")
    for column in ("from_state", "to_state", "status"):
        op.execute(f"UPDATE agent_work_events SET {column} = 'cancelled' WHERE {column} = 'waiting'")
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_index("ix_agent_runs_job_id")
        for name in ("job_id", "quota_scope", "progress_json", "failure_class", "resume_handle_json", "side_effects", "route_json", "executor_id"):
            batch.drop_column(name)
    with op.batch_alter_table("agent_work_events") as batch:
        for column in ("from_state", "to_state"):
            batch.drop_constraint(f"ck_agent_work_events_{column}", type_="check")
            batch.create_check_constraint(f"ck_agent_work_events_{column}", f"{column} IS NULL OR {column} IN ({_OLD_STATES})")
        batch.drop_constraint("ck_agent_work_events_status", type_="check")
        batch.create_check_constraint("ck_agent_work_events_status", f"status IS NULL OR status IN ({_OLD_STATES},'transient','permanent')")
    with op.batch_alter_table("agent_work_items") as batch:
        batch.drop_constraint("ck_agent_work_items_state", type_="check")
        batch.create_check_constraint("ck_agent_work_items_state", f"state IN ({_OLD_STATES})")
        batch.drop_index("ix_agent_work_items_job_id")
        batch.drop_constraint("fk_agent_work_items_job_id", type_="foreignkey")
        for name in ("review_round", "route_cursor", "route_plan_json", "human_input_json", "waiting_reason", "output_json", "input_json", "assignee_role", "depends_on_json", "step_index", "step_key", "step_kind", "job_id"):
            batch.drop_column(name)
    op.drop_table("agent_jobs")
