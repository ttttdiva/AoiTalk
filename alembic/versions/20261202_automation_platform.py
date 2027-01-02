"""Durable automation definitions and runs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261202_automation_platform"
down_revision = "20261201_contact_media"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("automation_definitions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", sa.String(200), nullable=False),
        sa.Column("system_key", sa.String(160)), sa.Column("name", sa.String(255), nullable=False),
        sa.Column("spec_json", sa.JSON(), nullable=False), sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("trigger_kind", sa.String(20), nullable=False), sa.Column("next_run_at", sa.DateTime()), sa.Column("source_cursor", sa.JSON()),
        sa.Column("created_at", sa.DateTime(), nullable=False), sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime()),
        sa.UniqueConstraint("owner_user_id", "system_key", name="uq_automation_owner_system"))
    op.create_index("ix_automation_due", "automation_definitions", ["enabled", "next_run_at"])
    op.create_index("ix_automation_owner", "automation_definitions", ["owner_user_id"])
    op.create_table("automation_runs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("definition_id", UUID(as_uuid=True), sa.ForeignKey("automation_definitions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trigger_key", sa.String(255), nullable=False), sa.Column("source", sa.String(20), nullable=False),
        sa.Column("scheduled_for", sa.DateTime()), sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("available_at", sa.DateTime(), nullable=False), sa.Column("state", sa.String(24), nullable=False),
        sa.Column("lease_until", sa.DateTime()), sa.Column("lease_token", UUID(as_uuid=True)),
        sa.Column("attempts", sa.Integer(), nullable=False), sa.Column("finished_at", sa.DateTime()),
        sa.Column("job_id", UUID(as_uuid=True), sa.ForeignKey("agent_jobs.id", ondelete="SET NULL")),
        sa.Column("error", sa.Text()), sa.Column("context_json", sa.JSON(), nullable=False),
        sa.UniqueConstraint("definition_id", "trigger_key", name="uq_automation_run_trigger"))
    op.create_index("ix_automation_run_claim", "automation_runs", ["state", "available_at", "lease_until"])
    op.create_index("ix_automation_run_definition", "automation_runs", ["definition_id", "created_at"])
    op.create_table("automation_source_outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("owner_user_id", sa.String(200), nullable=False),
        sa.Column("project_id", UUID(as_uuid=True)),
        sa.Column("entity_id", UUID(as_uuid=True), nullable=False),
        sa.Column("detail", sa.String(100)),
        sa.Column("occurred_at", sa.DateTime(), nullable=False))
    op.execute("""
    CREATE FUNCTION automation_capture_task_activity() RETURNS trigger AS $$
    BEGIN
      IF NEW.user_id IS NOT NULL THEN
        INSERT INTO automation_source_outbox(event_type, owner_user_id, project_id, entity_id, detail, occurred_at)
        SELECT 'task.changed', NEW.user_id::text, t.project_id, NEW.task_id, NEW.activity_type,
               clock_timestamp() AT TIME ZONE 'UTC' FROM tasks t WHERE t.id = NEW.task_id;
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER automation_task_activity AFTER INSERT ON task_activities FOR EACH ROW EXECUTE FUNCTION automation_capture_task_activity()")
    op.execute("""
    CREATE FUNCTION automation_capture_project_completion() RETURNS trigger AS $$
    BEGIN
      IF OLD.is_completed IS FALSE AND NEW.is_completed IS TRUE THEN
        INSERT INTO automation_source_outbox(event_type, owner_user_id, project_id, entity_id, detail, occurred_at)
        VALUES ('project.changed', NEW.owner_id::text, NEW.id, NEW.id, 'completed',
                clock_timestamp() AT TIME ZONE 'UTC');
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER automation_project_completion AFTER UPDATE OF is_completed ON projects FOR EACH ROW EXECUTE FUNCTION automation_capture_project_completion()")


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS automation_project_completion ON projects")
    op.execute("DROP FUNCTION IF EXISTS automation_capture_project_completion()")
    op.execute("DROP TRIGGER IF EXISTS automation_task_activity ON task_activities")
    op.execute("DROP FUNCTION IF EXISTS automation_capture_task_activity()")
    op.drop_table("automation_source_outbox")
    op.drop_table("automation_runs")
    op.drop_table("automation_definitions")
