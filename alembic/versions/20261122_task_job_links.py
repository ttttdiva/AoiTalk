"""Task と仕事（Job）の結び付きを正式な表にする

Revision ID: 20261122_task_job_links
Revises: 20261122_res_ledger

今までの結び付きは JSON の中にあった（``tasks.task_metadata.agent_job`` と
``agent_jobs.dossier_json.chat_task_id``）。これを ``task_job_links`` に移し、JSON の項目は消す。
スケジューラーの再試行・版の記録（``auto_retries`` など）と、前の仕事の履歴（``history``）も表へ移す。
記録係が書いた Docs のノードと仕事の結び付きの表 ``agent_job_docs_nodes`` も作る。
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261122_task_job_links"
down_revision = "20261122_res_ledger"
branch_labels = None
depends_on = None

_UUID_RE = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def upgrade():
    op.create_table(
        "task_job_links",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("origin", sa.String(32), nullable=False),
        sa.Column("origin_session_id", sa.String(255)),
        sa.Column("job_status", sa.String(32), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("source_revision", sa.String(255)),
        sa.Column("content_revision", sa.String(255)),
        sa.Column("auto_retries", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("next_retry_at", sa.DateTime()),
        sa.Column("blocked_reason", sa.Text()),
        sa.Column("blocked_summary", sa.Text()),
        sa.Column("stalled_notified_at", sa.DateTime()),
        sa.Column("progress_state", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("task_id", "job_id", name="uq_task_job_links_task_job"),
    )
    op.create_index("ix_task_job_links_task_id", "task_job_links", ["task_id"])
    op.create_index("ix_task_job_links_job_id", "task_job_links", ["job_id"])
    op.create_index("ix_task_job_links_origin_session_id", "task_job_links", ["origin_session_id"])
    op.create_table(
        "agent_job_docs_nodes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agent_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("knowledge_node_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tasks.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("job_id", "knowledge_node_id", name="uq_agent_job_docs_nodes"),
    )
    op.create_index("ix_agent_job_docs_nodes_job_id", "agent_job_docs_nodes", ["job_id"])
    op.create_index("ix_agent_job_docs_nodes_knowledge_node_id", "agent_job_docs_nodes", ["knowledge_node_id"])
    op.create_index("ix_agent_job_docs_nodes_task_id", "agent_job_docs_nodes", ["task_id"])

    # 1) Task 側の現在の結び付き（task_metadata.agent_job）。
    op.execute(f"""
        INSERT INTO task_job_links (id, task_id, job_id, origin, origin_session_id, job_status, source_revision,
                                    content_revision, auto_retries, next_retry_at, blocked_reason, blocked_summary,
                                    created_at, updated_at)
        SELECT gen_random_uuid(), t.id, j.id,
               CASE WHEN j.origin_kind = 'operations' AND j.origin_ref = 'task:' || t.id::text THEN 'scheduler'
                    WHEN j.origin_kind = 'parent_job' THEN 'child'
                    ELSE 'chat' END,
               CASE WHEN j.origin_kind = 'operations' AND j.origin_ref = 'task:' || t.id::text THEN NULL
                    ELSE NULLIF(NULLIF(t.task_metadata::jsonb -> 'agent_job' ->> 'origin_session_id', ''), 'None') END,
               j.status,
               t.task_metadata::jsonb -> 'agent_job' ->> 'source_revision',
               t.task_metadata::jsonb -> 'agent_job' ->> 'content_revision',
               COALESCE(CASE WHEN (t.task_metadata::jsonb -> 'agent_job' ->> 'auto_retries') ~ '^[0-9]+$'
                             THEN (t.task_metadata::jsonb -> 'agent_job' ->> 'auto_retries')::integer END, 0),
               CASE WHEN (t.task_metadata::jsonb -> 'agent_job' ->> 'next_retry_at') ~ '^[0-9]{{4}}-'
                    THEN (t.task_metadata::jsonb -> 'agent_job' ->> 'next_retry_at')::timestamp END,
               t.task_metadata::jsonb -> 'agent_job' ->> 'blocked_reason',
               t.task_metadata::jsonb -> 'agent_job' ->> 'result_summary',
               j.created_at, CURRENT_TIMESTAMP
        FROM tasks t
        JOIN agent_jobs j ON (t.task_metadata::jsonb -> 'agent_job' ->> 'id') ~ '{_UUID_RE}'
                         AND j.id = (t.task_metadata::jsonb -> 'agent_job' ->> 'id')::uuid
        WHERE t.task_metadata IS NOT NULL AND jsonb_typeof(t.task_metadata::jsonb -> 'agent_job') = 'object'
        ON CONFLICT (task_id, job_id) DO NOTHING
    """)
    # 2) スケジューラーが残した前の仕事の履歴（task_metadata.agent_job.history）。
    op.execute(f"""
        INSERT INTO task_job_links (id, task_id, job_id, origin, job_status, source_revision, content_revision,
                                    created_at, updated_at)
        SELECT gen_random_uuid(), t.id, j.id, 'scheduler', j.status, h.value ->> 'source_revision',
               h.value ->> 'content_revision', j.created_at, CURRENT_TIMESTAMP
        FROM tasks t
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(t.task_metadata::jsonb -> 'agent_job' -> 'history') = 'array'
                 THEN t.task_metadata::jsonb -> 'agent_job' -> 'history' ELSE '[]'::jsonb END) AS h(value)
        JOIN agent_jobs j ON (h.value ->> 'id') ~ '{_UUID_RE}' AND j.id = (h.value ->> 'id')::uuid
        WHERE t.task_metadata IS NOT NULL AND jsonb_typeof(t.task_metadata::jsonb -> 'agent_job') = 'object'
        ON CONFLICT (task_id, job_id) DO NOTHING
    """)
    # 3) Job 側の結び付き（dossier_json.chat_task_id）。子の Job の Task はここにだけあることがある。
    op.execute(f"""
        INSERT INTO task_job_links (id, task_id, job_id, origin, origin_session_id, job_status, created_at, updated_at)
        SELECT gen_random_uuid(), t.id, j.id,
               CASE WHEN j.origin_kind = 'parent_job' THEN 'child' ELSE 'chat' END,
               CASE WHEN j.origin_kind = 'chat_session' THEN j.origin_ref END,
               j.status, j.created_at, CURRENT_TIMESTAMP
        FROM agent_jobs j
        JOIN tasks t ON (j.dossier_json::jsonb ->> 'chat_task_id') ~ '{_UUID_RE}'
                    AND t.id = (j.dossier_json::jsonb ->> 'chat_task_id')::uuid
        ON CONFLICT (task_id, job_id) DO NOTHING
    """)
    # 子の Job の結び付きには、最上位の依頼の会話を写す。
    op.execute("""
        WITH RECURSIVE tree(id, session_id) AS (
            SELECT id, origin_ref FROM agent_jobs WHERE origin_kind = 'chat_session'
            UNION ALL
            SELECT child.id, tree.session_id FROM agent_jobs child
            JOIN tree ON child.origin_kind = 'parent_job' AND child.origin_ref = tree.id::text
        )
        UPDATE task_job_links l SET origin_session_id = tree.session_id
        FROM tree WHERE l.job_id = tree.id AND l.origin IN ('chat', 'child') AND l.origin_session_id IS NULL
    """)
    # 4) JSON の古い項目を消す。
    op.execute("""
        UPDATE tasks SET task_metadata = (task_metadata::jsonb - 'agent_job')::json
        WHERE task_metadata IS NOT NULL AND task_metadata::jsonb ? 'agent_job'
    """)
    op.execute("""
        UPDATE agent_jobs
        SET dossier_json = (dossier_json::jsonb - 'chat_task_id' - 'chat_task_pending' - 'chat_task_warning')::json
        WHERE dossier_json::jsonb ?| array['chat_task_id', 'chat_task_pending', 'chat_task_warning']
    """)


def downgrade():
    # 最新の結び付きを古い JSON の形へ戻す（履歴・停止の通知は戻さない）。
    op.execute("""
        UPDATE agent_jobs j SET dossier_json = (j.dossier_json::jsonb || jsonb_build_object('chat_task_id', l.task_id::text))::json
        FROM task_job_links l WHERE l.job_id = j.id AND l.origin IN ('chat', 'child')
    """)
    op.execute("""
        UPDATE tasks t SET task_metadata = (COALESCE(t.task_metadata::jsonb, '{}'::jsonb) || jsonb_build_object('agent_job',
            jsonb_strip_nulls(jsonb_build_object('id', l.job_id::text, 'status', l.job_status,
                'source', CASE WHEN l.origin = 'scheduler' THEN NULL ELSE 'chat_delegate' END,
                'origin_session_id', l.origin_session_id, 'source_revision', l.source_revision,
                'content_revision', l.content_revision, 'auto_retries', l.auto_retries,
                'blocked_reason', l.blocked_reason))))::json
        FROM (SELECT DISTINCT ON (task_id) * FROM task_job_links ORDER BY task_id, created_at DESC) l
        WHERE l.task_id = t.id
    """)
    op.drop_table("agent_job_docs_nodes")
    op.drop_table("task_job_links")
