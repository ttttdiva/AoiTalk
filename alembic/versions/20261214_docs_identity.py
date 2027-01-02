"""Align the default with the outline schema and normalize proven navigation rows.

0003 translated old page rows but left the original column default. 0018 also
created managed roots with that type. Other pages, including albums, are valid.
"""

from alembic import op
from sqlalchemy import text


revision = "20261214_docs_identity"
down_revision = "20261213_character_control"
branch_labels = None
depends_on = None


# A pointer or a title alone is not proof of identity. Require the historical
# migration receipt as well as the live graph. A legacy hub created by 0018
# has no author: its root, tag assignment and hub share the transaction clock.
CANDIDATES = """
WITH RECURSIVE roots AS (
    SELECT DISTINCT n.id, h.id AS hub_id, h.node_type AS hub_type,
           l.id AS library_id, p.id AS project_id, p.owner_id
    FROM projects p
    JOIN knowledge_nodes n ON n.id = p.knowledge_node_id AND n.project_id = p.id
    JOIN knowledge_nodes h ON h.id = n.parent_id AND h.docs_library_id = n.docs_library_id
    JOIN docs_libraries l ON l.id = n.docs_library_id AND l.owner_user_id = p.owner_id
    JOIN knowledge_node_supertags ns ON ns.node_id = n.id
    JOIN knowledge_supertags t ON t.id = ns.supertag_id AND t.docs_library_id = l.id
    JOIN docs_workspace_migration_log m
      ON m.project_id = p.id AND m.canonical_workspace_id = l.id AND m.root_node_id = n.id
    WHERE n.node_type = 'page' AND n.archived_at IS NULL AND NOT n.is_explicit_blank
      AND n.system_key = 'project_information:' || p.id::text
      AND n.root_page_id = h.id AND n.title = p.name
      AND n.day_date IS NULL AND n.app_id IS NULL AND n.query_json IS NULL
      AND h.system_key = 'project_information_root' AND h.root_page_id = h.id
      AND h.parent_id IS NULL AND h.project_id IS NULL AND h.archived_at IS NULL
      AND h.day_date IS NULL AND h.app_id IS NULL AND NOT h.is_explicit_blank
      AND h.title IN ('案件情報', 'プロジェクト')
      AND l.library_type = 'personal' AND t.system_key = 'project_info'
      AND p.deleted_at IS NULL AND p.slug <> 'inbox-project-' || p.owner_id::text
      AND COALESCE(p.project_metadata::jsonb->>'isInboxDefault', 'false') = 'false'
      AND m.status IN ('moved','already_canonical')
      AND m.metadata->>'migration_revision' = '20260809_0018'
      AND m.metadata->>'owner_id' = p.owner_id::text
      AND m.metadata->>'personal_library_id' = l.id::text
      AND m.metadata->>'hub_node_id' = h.id::text
      AND m.metadata->>'root_node_id' = n.id::text
      AND m.metadata->>'project_info_supertag_id' = t.id::text
      AND (
        (h.node_type = 'node' AND m.metadata->>'action' = 'moved'
         AND n.created_by = p.owner_id AND n.updated_by = p.owner_id)
        OR
        (h.node_type = 'page' AND m.metadata->>'action' = 'created'
         AND h.created_by IS NULL AND h.updated_by IS NULL
         AND n.created_by IS NULL AND n.updated_by IS NULL AND ns.created_by IS NULL
         AND n.created_at = h.created_at AND ns.created_at = h.created_at
         AND n.created_at IN (m.created_at AT TIME ZONE 'UTC', m.created_at AT TIME ZONE 'Asia/Tokyo')
         AND NOT EXISTS (SELECT FROM knowledge_nodes k WHERE k.parent_id = h.id AND k.id <> n.id)
         AND NOT EXISTS (SELECT FROM knowledge_nodes k WHERE k.parent_id = n.id))
      )
      AND NOT EXISTS (SELECT FROM projects q WHERE q.id <> p.id AND q.knowledge_node_id IN (n.id,h.id))
      AND NOT EXISTS (SELECT FROM project_members u WHERE u.project_id = p.id AND u.user_id <> p.owner_id)
      AND NOT EXISTS (SELECT FROM knowledge_node_shares s WHERE s.node_id = h.id AND s.user_id <> p.owner_id)
      AND NOT EXISTS (SELECT FROM knowledge_nodes k WHERE k.docs_library_id = l.id
                       AND k.id NOT IN (n.id,h.id) AND btrim(k.system_key) IN (n.system_key,h.system_key))
), children (root_id, id) AS (
    SELECT id,id FROM roots
    UNION
    SELECT d.root_id, k.id FROM children d JOIN knowledge_nodes k ON k.parent_id = d.id
), verified AS (
    SELECT r.* FROM roots r
    WHERE NOT EXISTS (
        SELECT FROM children d JOIN knowledge_nodes n ON n.id = d.id
        WHERE d.root_id = r.id AND (
            n.project_id IS DISTINCT FROM r.project_id OR n.docs_library_id <> r.library_id
            OR EXISTS (SELECT FROM knowledge_node_shares s WHERE s.node_id = n.id AND s.user_id <> r.owner_id)
            OR EXISTS (SELECT FROM projects q WHERE q.knowledge_node_id = n.id AND q.id <> r.project_id)
        )
    )
), targets AS (
    SELECT id FROM verified
    UNION SELECT hub_id FROM verified WHERE hub_type = 'page'
    UNION
    SELECT home.id FROM knowledge_nodes home
    JOIN docs_libraries l ON l.id = home.docs_library_id
    WHERE home.node_type = 'page' AND home.system_key = 'home' AND home.title = 'Home'
      AND home.root_page_id = home.id AND home.parent_id IS NULL AND home.project_id IS NULL
      AND home.created_by = l.owner_user_id AND home.updated_by = l.owner_user_id
      AND home.archived_at IS NULL AND NOT home.is_explicit_blank
      AND home.app_id IS NULL AND home.day_date IS NULL AND home.query_json IS NULL
      AND l.library_type = 'personal'
      AND NOT EXISTS (SELECT FROM knowledge_nodes k WHERE k.docs_library_id = l.id
                      AND k.id <> home.id AND btrim(k.system_key) = 'home')
      AND NOT EXISTS (SELECT FROM projects p WHERE p.knowledge_node_id = home.id)
      AND NOT EXISTS (SELECT FROM knowledge_node_shares s WHERE s.node_id = home.id AND s.user_id <> l.owner_user_id)
)
SELECT id FROM targets
"""


def upgrade():
    db = op.get_bind()
    # DDL and the bounded correction share one transaction. Keep the Docs
    # writer lock order and bound contention while another client is online.
    previous = db.exec_driver_sql("SHOW lock_timeout").scalar_one()
    db.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
    db.exec_driver_sql("SELECT pg_advisory_xact_lock(1146045267, 1)")
    db.exec_driver_sql(
        "LOCK TABLE docs_libraries, projects, project_members, knowledge_node_shares, "
        "knowledge_node_supertags, knowledge_supertags, docs_workspace_migration_log IN SHARE MODE"
    )
    db.exec_driver_sql("ALTER TABLE knowledge_nodes ALTER COLUMN node_type SET DEFAULT 'node'")
    db.exec_driver_sql(
        "UPDATE knowledge_nodes SET node_type = 'node', "
        "updated_at = GREATEST(updated_at + INTERVAL '1 microsecond', timezone('UTC', clock_timestamp())) "
        "WHERE node_type = 'page' AND id IN (" + CANDIDATES + ")"
    )
    db.execute(text("SELECT set_config('lock_timeout', :prior, true)"), {"prior": previous})


def downgrade():
    # Both releases require 'node' for canonical pointers. Never make repaired
    # records invalid again or undo intervening sync, title or owner changes.
    op.get_bind().exec_driver_sql("ALTER TABLE knowledge_nodes ALTER COLUMN node_type SET DEFAULT 'page'")
