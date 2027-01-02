"""AoiTalk の移行前点検と、復旧・移行後の同一スキーマ照合。

--source-env だけなら現在の件数と参照整合性を点検する。
--target-env も指定すると、書き込みを止めた同じ時点の二つの DB を比較する。
各接続のスナップショットは独立しており、稼働中の更新は差分として検出される。
比較は public の対象テーブルの全列を JSONB 正規化した値。暗号文も比較対象。
添付の実体、DB 外の索引、シーケンス、復号の可否は別途確認する。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql

# UUID の単一・複合主キーを既存インデックスの順で照合する。
TABLES = (
    "users",
    "external_identity_bindings",
    "spaces",
    "projects",
    "project_members",
    "context_memories",
    "context_memory_audits",
    "agent_memories",
    "characters",
    "conversation_sessions",
    "conversation_participants",
    "conversation_messages",
    "conversation_history",
    "conversation_archives",
    "conversation_agent_bindings",
    "knowledge_nodes",
    "knowledge_revisions",
    "knowledge_node_shares",
    "knowledge_source_permissions",
    "knowledge_attachments",
    "knowledge_edges",
    "knowledge_node_placements",
    "knowledge_supertags",
    "knowledge_fields",
    "knowledge_supertag_fields",
    "knowledge_node_supertags",
    "knowledge_field_values",
    "docs_clip_ingest_receipts",
    "tasks",
    "task_assignees",
    "task_comments",
    "task_attachments",
    "task_references",
    "task_recurrence_rules",
    "task_occurrences",
    "task_api_operation_receipts",
    "agents",
    "agent_revisions",
    "agent_space_assignments",
    "agent_project_grants",
    "agent_task_assignments",
    "agent_jobs",
    "agent_job_stop_requests",
    "agent_work_items",
    "agent_runs",
    "agent_job_events",
    "agent_job_artifacts",
    "agent_job_deliveries",
    "task_job_links",
    "agent_job_docs_nodes",
    "automation_definitions",
    "automation_runs",
)
NONSTANDARD_KEYS = {
    "knowledge_supertag_fields": ("supertag_id", "field_id"),
    "knowledge_node_supertags": ("node_id", "supertag_id"),
    "knowledge_field_values": ("node_id", "field_id"),
    "task_api_operation_receipts": ("actor_id", "operation_id"),
    "agent_job_stop_requests": ("job_id",),
}

# スコープ移動時には新旧の scope_id が異なる。忘却後に memory_id が
# SET NULL された監査行も有効。参照が残っている場合だけ整合性を判定する。
CHECKS = {
    "memory_lineage": """
        SELECT count(*) FROM public.context_memories m
        LEFT JOIN public.context_memories p ON p.id = m.supersedes_id
        WHERE m.version IS NULL OR m.version < 1
           OR (m.supersedes_id IS NOT NULL AND (p.id IS NULL OR p.version >= m.version
               OR (m.source_type <> 'scope_move' AND
                   (p.scope_type IS DISTINCT FROM m.scope_type
                    OR p.scope_id IS DISTINCT FROM m.scope_id
                    OR p.user_id IS DISTINCT FROM m.user_id))))
    """,
    "orphan_audit": """
        SELECT count(*) FROM public.context_memory_audits a
        LEFT JOIN public.context_memories m ON m.id = a.memory_id
        WHERE a.memory_id IS NOT NULL AND m.id IS NULL
    """,
    "orphan_agent_memory": """
        SELECT count(*) FROM public.agent_memories m
        LEFT JOIN public.agents a ON a.id = m.agent_id
        LEFT JOIN public.agent_jobs j ON j.id = m.source_job_id
        WHERE a.id IS NULL OR (m.source_job_id IS NOT NULL AND j.id IS NULL)
    """,
    "orphan_message": """
        SELECT count(*) FROM public.conversation_messages m
        LEFT JOIN public.conversation_sessions s ON s.id = m.session_id
        WHERE s.id IS NULL
    """,
    "orphan_doc_attachment": """
        SELECT count(*) FROM public.knowledge_attachments a
        LEFT JOIN public.knowledge_nodes n ON n.id = a.node_id
        WHERE n.id IS NULL
    """,
    "invalid_task_attachment": """
        SELECT count(*) FROM public.task_attachments a
        LEFT JOIN public.tasks t ON t.id = a.task_id
        WHERE t.id IS NULL OR t.project_id IS DISTINCT FROM a.project_id
    """,
    "orphan_membership": """
        SELECT count(*) FROM public.project_members m
        LEFT JOIN public.projects p ON p.id = m.project_id
        LEFT JOIN public.users u ON u.id = m.user_id
        WHERE p.id IS NULL OR u.id IS NULL
    """,
}


def credentials_for(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise ValueError("missing configuration")
    values = dotenv_values(path, interpolate=False)
    credentials = {
        param: values.get("POSTGRES_" + key)
        for param, key in (
            ("host", "HOST"),
            ("port", "PORT"),
            ("dbname", "DB"),
            ("user", "USER"),
            ("password", "PASSWORD"),
        )
    }
    if not all(credentials.values()):
        raise ValueError("incomplete configuration")
    return credentials


def snapshot(path: Path) -> psycopg.Connection:
    credentials = credentials_for(path)
    # Connection defaults are effective even before the first statement. No
    # ambient search path or RLS-filtered, partial comparison is acceptable.
    return psycopg.connect(
        **credentials,
        connect_timeout=5,
        options=(
            "-c default_transaction_read_only=on -c search_path=pg_catalog "
            "-c statement_timeout=15000 -c lock_timeout=2000 "
            "-c idle_in_transaction_session_timeout=60000 -c timezone=UTC "
            "-c row_security=off"
        ),
    )


def begin(conn: psycopg.Connection) -> tuple:
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    conn.read_only = True
    row = conn.execute("""
        SELECT current_setting('transaction_read_only'), current_setting('transaction_isolation'),
               inet_server_addr(), inet_server_port(), current_database(), pg_postmaster_start_time()
    """).fetchone()
    if row[:2] != ("on", "repeatable read"):
        raise ValueError("invalid snapshot")
    return row[2:]


def inspect(conn: psycopg.Connection, label: str) -> bool:
    for table in TABLES:
        query = sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table))
        count = conn.execute(query).fetchone()[0]
        print(f"{label} {table} rows={count}")
    valid = True
    for name, query in CHECKS.items():
        invalid = conn.execute(query).fetchone()[0]
        print(f"{label} {name} invalid={invalid}")
        valid &= invalid == 0
    return valid


def columns(conn: psycopg.Connection, table: str) -> list[tuple]:
    return conn.execute(
        """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull
        FROM pg_attribute a
        WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attname COLLATE "C"
    """,
        (f"public.{table}",),
    ).fetchall()


def fingerprints(
    conn: psycopg.Connection, table: str, *, batch_size: int = 512
) -> Iterator[tuple]:
    keys = sql.SQL(", ").join(
        sql.Identifier(name) for name in NONSTANDARD_KEYS.get(table, ("id",))
    )
    query = sql.SQL("""
        SELECT {keys}, sha256(convert_to(to_jsonb(t)::text, 'UTF8'))
        FROM public.{table} AS t ORDER BY {keys}
    """).format(keys=keys, table=sql.Identifier(table))
    with conn.cursor(name="workspace_verify") as cursor:
        cursor.itersize = batch_size
        cursor.execute(query)
        previous = None
        for row in cursor:
            key = row[:-1]
            if None in key or (previous is not None and key <= previous):
                raise ValueError("invalid key order")
            previous = key
            yield key, row[-1]


@dataclass
class Differences:
    missing: int = 0
    added: int = 0
    changed: int = 0


def compare(source: Iterable[tuple], target: Iterable[tuple]) -> Differences:
    """Merge sorted cursors. No dump, identifier list or row body is retained."""
    left, right = iter(source), iter(target)
    a, b = next(left, None), next(right, None)
    diff = Differences()
    while a is not None or b is not None:
        if b is None or (a is not None and a[0] < b[0]):
            diff.missing += 1
            a = next(left, None)
        elif a is None or b[0] < a[0]:
            diff.added += 1
            b = next(right, None)
        else:
            diff.changed += int(a[1] != b[1])
            a, b = next(left, None), next(right, None)
    return diff


def verify(source_env: Path, target_env: Path | None) -> bool:
    with ExitStack() as stack:
        source = stack.enter_context(snapshot(source_env))
        origin = begin(source)
        if target_env is None:
            print("移行元だけの基準点検。移行先との比較は未実施です。")
            return inspect(source, "source")
        target = stack.enter_context(snapshot(target_env))
        if begin(target) == origin:
            raise ValueError("same database")
        valid = inspect(source, "source") & inspect(target, "target")
        for table in TABLES:
            if columns(source, table) != columns(target, table):
                print(f"{table} schema_mismatch")
                valid = False
                continue
            diff = compare(fingerprints(source, table), fingerprints(target, table))
            print(
                f"{table} missing={diff.missing} added={diff.added} changed={diff.changed}"
            )
            valid &= diff == Differences()
        return valid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-env", required=True, type=Path)
    parser.add_argument("--target-env", type=Path)
    args = parser.parse_args()
    try:
        return 0 if verify(args.source_env, args.target_env) else 1
    except (psycopg.Error, ValueError, TypeError, OSError) as error:
        # PostgreSQL errors may include table values, credentials or paths.
        code = getattr(error, "sqlstate", None) or type(error).__name__
        print(
            f"照合を完了できません。接続先・読取権限・スキーマを確認してください ({code})",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
