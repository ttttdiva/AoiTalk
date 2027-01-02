"""Persist the semantic role of Docs definitions without changing their identity."""

from alembic import op
import sqlalchemy as sa

revision = "20261206_definition_roles"
down_revision = "20261206_docs_album_import"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "knowledge_supertags",
        sa.Column("definition_role", sa.String(32), nullable=False, server_default="label"),
    )
    # Use reserved keys and the dedicated Scenario base types from 20260801_0003.
    # Bump the sync cursor so already-synchronized clients receive the role.
    op.execute("""
        UPDATE knowledge_supertags
        SET definition_role = CASE
            WHEN system_key IN ('album', 'contact', 'contact_account', 'contact_interaction')
                THEN 'app_record'
            ELSE 'record_schema'
        END,
        updated_at = GREATEST(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', updated_at + interval '1 microsecond')
        WHERE system_key IN (
            'album', 'contact', 'contact_account', 'contact_interaction',
            'card', 'generation_prompt', 'task', 'meeting', 'meeting_minutes',
            'person', 'project_info', 'email', 'email_message', 'work_intake', 'day', 'candidate',
            'meeting_note', 'device', 'recurring_cost'
        ) OR base_type IN ('scenario', 'scenario_episode', 'scenario_scene', 'scenario_canon', 'scenario_branch')
    """)
    op.create_check_constraint(
        "ck_knowledge_supertags_definition_role", "knowledge_supertags",
        "definition_role IN ('label', 'record_schema', 'app_record')",
    )


def downgrade():
    op.drop_constraint("ck_knowledge_supertags_definition_role", "knowledge_supertags", type_="check")
    op.drop_column("knowledge_supertags", "definition_role")
