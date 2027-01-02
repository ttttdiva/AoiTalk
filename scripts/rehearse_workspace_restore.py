"""PostgreSQL 16 public スキーマの隔離復元試験 (Windows)。

既存 DB は一貫した読み取り専用スナップショットだけに使用する。復元先を
引数で指定する機能は持たない。毎回新規に認証付きの一時クラスタを作る。
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

import psycopg
from psycopg import sql

if __package__:
    from . import verify_workspace_data as audit
else:
    import verify_workspace_data as audit


ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
DB = "postgres"
READER = "aoitalk_qa_reader"
TOOLS = ("initdb", "pg_ctl", "pg_dump", "pg_restore", "postgres")
RESTORE_FLAGS = (
    "--no-owner",
    "--no-privileges",
    "--no-publications",
    "--no-subscriptions",
    "--no-tablespaces",
)


class RehearsalError(Exception):
    """Only messages coined here are safe to print."""


def require(condition: bool, reason: str):
    if not condition:
        raise RehearsalError(reason)


def checked_scope(path: Path, root: Path = ROOT) -> Path:
    """A task directory in temp/ or its nested verification checkout."""
    path = path.absolute()
    allowed = path.parent.parent == root / "temp" or (
        root.parent.parent.name == "temp" and path.parent == root.parent
    )
    require(
        allowed and path.name == "restore" and path.is_dir(),
        "復元試験の専用領域を確認してください",
    )
    for part in (path, *path.parents):
        info = part.lstat()
        require(
            not (
                getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            and not part.is_symlink(),
            "作業領域へのリンクを拒否しました",
        )
    require(path.resolve() == path, "作業領域を確認できません")
    return path


def private_dir(scope: Path) -> Path:
    """Never change permissions on an existing directory, including scope."""
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
    )
    sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    owner = win32security.ConvertSidToStringSid(sid)
    sa = pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;OICI;FA;;;{owner})", win32security.SDDL_REVISION_1
        )
    )
    work = scope / ("pg16-" + secrets.token_hex(8))
    win32file.CreateDirectory(str(work), sa)
    return work


def local_env(work: Path) -> dict[str, str]:
    # PGHOSTADDR or PGSERVICE could otherwise redirect a restore. Never forward
    # AoiTalk credentials or other application settings to the local server.
    allowed = {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATH",
        "PATHEXT",
        "SYSTEMDRIVE",
        "PROGRAMFILES",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "USERNAME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
    }
    values = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    values.update(
        TEMP=str(work),
        TMP=str(work),
        TMPDIR=str(work),
        PGCONNECT_TIMEOUT="5",
        PGCLIENTENCODING="UTF8",
        LC_ALL="C",
    )
    return values


@dataclass
class Cluster:
    work: Path
    bin: Path
    port: int
    owner: str
    password: str = field(repr=False)

    @property
    def data(self) -> Path:
        return self.work / "data"

    def command(self, program: str, *args, extra=None, timeout=90):
        with (self.work / "tools.log").open("ab") as log:
            subprocess.run(
                [self.bin / (program + ".exe"), *args],
                stdin=subprocess.DEVNULL,
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                creationflags=subprocess.CREATE_NO_WINDOW
                | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
                env={**local_env(self.work), **(extra or {})},
                check=True,
            )

    def control(self, *args):
        self.command("pg_ctl", *args, "-D", self.data, "-w", "-t", "180", timeout=210)

    def start(self):
        pwfile = self.work / "pw"
        pwfile.write_text(self.password + "\n", encoding="ascii")
        try:
            self.command(
                "initdb",
                "-D",
                self.data,
                "-U",
                self.owner,
                "-E",
                "UTF8",
                "--locale=C",
                "--lc-collate=Japanese_Japan.932",
                "--lc-ctype=Japanese_Japan.932",
                "--auth=scram-sha-256",
                "--pwfile",
                pwfile,
                timeout=300,
            )
        finally:
            pwfile.unlink(missing_ok=True)
        self.launch()

    def launch(self):
        options = (
            f"-h {HOST} -p {self.port} -c max_connections=15 -c max_worker_processes=0 "
            "-c max_logical_replication_workers=0 -c max_parallel_workers=0 "
            "-c max_parallel_maintenance_workers=0 -c autovacuum=off -c archive_mode=off "
            "-c jit=off -c timezone=UTC -c log_min_error_statement=panic"
        )
        self.control("start", "-l", self.work / "postgres.log", "-o", options)

    def stop(self):
        if (self.data / "postmaster.pid").is_file():
            self.control("stop", "-m", "fast")
        require(not (self.data / "postmaster.pid").exists(), "一時クラスタ停止未確認")

    @contextmanager
    def admin(self):
        with psycopg.connect(
            host=HOST,
            hostaddr=HOST,
            port=self.port,
            user=self.owner,
            password=self.password,
            dbname=DB,
            sslmode="disable",
            connect_timeout=5,
            options="-c search_path=pg_catalog -c statement_timeout=15000",
        ) as conn:
            identity = conn.execute("""
                SELECT current_setting('data_directory'), current_user, current_database(),
                       host(inet_server_addr()), inet_server_port(), current_setting('listen_addresses')
            """).fetchone()
            require(
                Path(identity[0]).resolve() == self.data.resolve()
                and identity[1:] == (self.owner, DB, HOST, self.port, HOST),
                "復元先の一時クラスタを照合できません",
            )
            yield conn

    def restore(self):
        with self.admin() as conn:
            require(
                conn.execute(
                    "SELECT count(*) FROM pg_tables WHERE schemaname='public'"
                ).fetchone()[0]
                == 0,
                "空の復元先が必要です",
            )
            # The selected archive contains CREATE SCHEMA public. Preserve
            # initdb's empty schema separately; never drop a schema or use
            # --clean. admin() already authenticated our random cluster owner
            # and matched PGDATA, loopback address, port and database.
            conn.execute("ALTER SCHEMA public RENAME TO aoitalk_empty_template")
        self.command(
            "pg_restore",
            "--exit-on-error",
            *RESTORE_FLAGS,
            "--no-password",
            "-h",
            HOST,
            "-p",
            str(self.port),
            "-U",
            self.owner,
            "-d",
            DB,
            self.work / "snapshot.dump",
            extra={
                "PGPASSWORD": self.password,
                "PGHOSTADDR": HOST,
                "PGSSLMODE": "disable",
            },
            timeout=7200,
        )

    def reader(self) -> Path:
        secret = secrets.token_hex(32)
        with self.admin() as conn:
            conn.execute(
                sql.SQL(
                    "CREATE ROLE aoitalk_qa_reader LOGIN NOSUPERUSER NOINHERIT "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(sql.Literal(secret))
            )
            conn.execute(
                "ALTER ROLE aoitalk_qa_reader SET default_transaction_read_only=on"
            )
            conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            conn.execute("GRANT USAGE ON SCHEMA public TO aoitalk_qa_reader")
            conn.execute(
                "GRANT SELECT ON ALL TABLES IN SCHEMA public TO aoitalk_qa_reader"
            )
        path = self.work / "reader.env"
        path.write_text(
            f"POSTGRES_HOST={HOST}\nPOSTGRES_PORT={self.port}\nPOSTGRES_DB={DB}\n"
            f"POSTGRES_USER={READER}\nPOSTGRES_PASSWORD={secret}\n",
            encoding="ascii",
        )
        return path


def digest(rows):
    aggregate = hashlib.sha256()
    count = 0
    # Each row digest covers all columns, including the primary key. Fixed
    # 32-byte chunks make the sequence unambiguous without storing row IDs.
    for _, fingerprint in rows:
        require(len(fingerprint) == 32, "行の照合に失敗しました")
        count += 1
        aggregate.update(fingerprint)
    return count, aggregate.digest()


def normalize_export(conn: psycopg.Connection):
    # The snapshot is already READ ONLY. Pin textual representations in this
    # transaction only, even when the restored database has different defaults.
    for setting in (
        "TimeZone='UTC'",
        "DateStyle='ISO, YMD'",
        "IntervalStyle='iso_8601'",
        "bytea_output='hex'",
        "extra_float_digits=3",
        "max_parallel_workers_per_gather=0",
        "jit=off",
    ):
        conn.execute(sql.SQL("SET LOCAL " + setting))


def _stream_hashes(file):
    yield from iter(lambda: file.read(32), b"")


def _merge_runs(paths):
    # Avoid opening one handle per row or accumulating all runs in memory.
    with ExitStack() as stack:
        streams = [_stream_hashes(stack.enter_context(p.open("rb"))) for p in paths]
        yield from heapq.merge(*streams)


def multiset_digest(values, work: Path, *, batch_size: int = 65536):
    """Order 32-byte hashes, never user values. Repeated rows stay repeated."""
    require(batch_size > 0, "分割サイズが不正です")
    stream = iter(values)

    def block():
        rows = list(islice(stream, batch_size))
        require(
            all(isinstance(v, bytes) and len(v) == 32 for v in rows),
            "行ハッシュが不正です",
        )
        rows.sort()
        return rows

    rows = block()
    if len(rows) < batch_size:
        return digest((None, item) for item in rows)
    with tempfile.TemporaryDirectory(dir=work, prefix="row-digest-") as folder:
        root = Path(folder)
        runs = []
        count = 0
        while rows:
            dest = root / f"chunk-{len(runs)}"
            with dest.open("xb") as out:
                out.writelines(rows)
            count += len(rows)
            runs.append(dest)
            rows = block()
        # Bound simultaneous descriptors if any individual table grows beyond
        # 64 runs. Keep the scratch exclusively in this rehearsal's private dir.
        generation = 0
        while len(runs) > 64:
            merged = []
            for i in range(0, len(runs), 64):
                group = runs[i : i + 64]
                dest = root / f"merge-{generation}-{i}"
                with dest.open("xb") as out:
                    out.writelines(_merge_runs(group))
                merged.append(dest)
                for p in group:
                    p.unlink()
            runs = merged
            generation += 1
        with closing(_merge_runs(runs)) as values:
            actual, checksum = digest((None, item) for item in values)
        require(count == actual, "行ハッシュの件数が一致しません")
        return actual, checksum


def all_column_digest(conn: psycopg.Connection, table: str, work: Path):
    # Composite output preserves SQL NULL versus JSON null, quotes field
    # delimiters, and includes every column. Never order a wide relation on
    # the production server. The client receives exactly one hash per row.
    query = sql.SQL("""
        SELECT sha256(convert_to(ROW(t.*)::text,'UTF8')) FROM ONLY public.{} AS t
    """).format(sql.Identifier(table))
    with conn.cursor(name="workspace_all_columns") as cursor:
        cursor.itersize = 256
        cursor.execute(query)
        return multiset_digest((value for (value,) in cursor), work)


def manifest(
    conn: psycopg.Connection, label: str, *, hash_workspace: Path | None = None
) -> dict:
    normalize_export(conn)
    require(audit.inspect(conn, label), "参照整合性の検査で異常を検出しました")
    tables = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
    ).fetchall()
    result = {}
    for (table,) in tables:
        schema = audit.columns(conn, table)
        if table in CHARACTER_KEYS:
            rows, checksum = character_digest(conn, table)
        elif table in audit.TABLES:
            print(f"{label} 照合 {table}", flush=True)
            rows, checksum = digest(
                audit.fingerprints(
                    conn,
                    table,
                    batch_size=32 if table == "task_api_operation_receipts" else 512,
                )
            )
        elif hash_workspace is not None:
            rows, checksum = all_column_digest(conn, table, hash_workspace)
        else:
            query = sql.SQL("SELECT count(*) FROM public.{}").format(
                sql.Identifier(table)
            )
            rows = conn.execute(query).fetchone()[0]
            checksum = None
        result[table] = (schema, rows, checksum)
        if hash_workspace is not None and len(result) % 25 == 0:
            print(f"{label} 全列照合 {len(result)}/{len(tables)} 表", flush=True)
    if hash_workspace is not None:
        require(
            bool(result) and all(row[2] is not None for row in result.values()),
            "全表照合が完了していません",
        )
    return result


def compare_manifests(source: dict, target: dict):
    mismatches = sum(
        source.get(t) != target.get(t) for t in source.keys() | target.keys()
    )
    require(mismatches == 0, f"照合不一致 {mismatches} 表")
    total = sum(row[1] for row in source.values())
    checked = sum(row[1] for row in source.values() if row[2] is not None)
    print(
        f"列定義・件数 {len(source)} 表 {total} 行、全列 SHA256 {sum(row[2] is not None for row in source.values())} 表 {checked} 行一致",
        flush=True,
    )


def preflight(conn, scope):
    metadata = conn.execute("""
        SELECT current_setting('server_version_num')::int / 10000, current_setting('server_encoding'),
               datcollate,datctype,datlocprovider,pg_database_size(current_database())
        FROM pg_database WHERE datname=current_database()
    """).fetchone()
    require(
        metadata[:5] == (16, "UTF8", "Japanese_Japan.932", "Japanese_Japan.932", "c"),
        "PG16 UTF8・照合順序を確認してください",
    )
    require(
        shutil.disk_usage(scope).free > 5 * metadata[5] + 2**30,
        "復元用の空き容量が不足しています",
    )
    require(
        conn.execute("""
        SELECT NOT EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql')
            AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace
                            AND relkind NOT IN ('r','i','S'))
            AND NOT EXISTS (SELECT FROM pg_foreign_server)
            AND NOT EXISTS (SELECT FROM pg_largeobject_metadata)
            AND NOT EXISTS (SELECT FROM pg_proc p JOIN pg_language l ON p.prolang=l.oid
                             WHERE p.pronamespace='public'::regnamespace
                             AND (p.prosecdef OR l.lanname NOT IN ('sql','plpgsql')))
    """).fetchone()[0],
        "対象外の拡張・外部依存・実行関数があります",
    )


def backup(source_env: Path, cluster: Cluster, *, hash_all: bool = False):
    config = audit.credentials_for(source_env)
    require(
        config["host"] in {"localhost", HOST, "::1"}
        and config["port"].isdecimal()
        and not os.getenv("PGHOSTADDR")
        and not os.getenv("PGSERVICE"),
        "ローカル接続を明示してください",
    )
    with audit.snapshot(source_env) as conn:
        source_id = audit.begin(conn)
        conn.execute("SET LOCAL idle_in_transaction_session_timeout = '3700s'")
        require(
            cluster.port != source_id[1], "元と一時クラスタのポートは重複できません"
        )
        preflight(conn, cluster.work)
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]

        # Never put the password or a DSN on the command line. The exported
        # snapshot covers both pg_dump and our table scan while jobs continue.
        extra = {
            "PGPASSWORD": config["password"],
            "PGUSER": config["user"],
            "PGDATABASE": config["dbname"],
            "PGHOST": config["host"],
            "PGPORT": config["port"],
            "PGOPTIONS": "-c default_transaction_read_only=on",
        }
        print("一貫スナップショットから public を取得", flush=True)
        cluster.command(
            "pg_dump",
            "--schema=public",
            "--no-password",
            "--format=custom",
            "--compress=1",
            "--lock-wait-timeout=2000",
            *RESTORE_FLAGS,
            "--snapshot",
            snapshot,
            "--file",
            cluster.work / "snapshot.dump",
            extra=extra,
            timeout=3600,
        )
        return manifest(
            conn, "source", hash_workspace=cluster.work if hash_all else None
        )


def dynamic_port():
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


CHARACTER_REVISIONS = (
    "20261213_agent_job_stop_requests",
    "20261213_character_engine",
    "20261213_character_control",
)


CHARACTER_KEYS = {
    "character_engine_bindings": ("session_id", "character_id"),
    "character_engine_events": (
        "session_id",
        "character_id",
        "message_id",
        "generation",
    ),
}
CHARACTER_COLUMNS = {
    "character_engine_bindings": {
        "session_id": "uuid",
        "character_id": "uuid",
        "owner_id": "character varying(128)",
        "generation": "bigint",
        "policy": "text",
        "analysis_status": "character varying(32)",
        "updated_at": "timestamp without time zone",
    },
    "character_engine_events": {
        "session_id": "uuid",
        "character_id": "uuid",
        "message_id": "uuid",
        "generation": "bigint",
        "revision": "bigint",
        "kind": "character varying(24)",
        "observation": "text",
        "created_at": "timestamp without time zone",
    },
}


def character_digest(conn, table, *, without_control=False):
    keys = sql.SQL(",").join(sql.Identifier(k) for k in CHARACTER_KEYS[table])
    original = (
        sql.SQL("to_jsonb(t)-'control_generation'")
        if without_control
        else sql.SQL("to_jsonb(t)")
    )
    statement = sql.SQL(
        "SELECT sha256(convert_to({}::text,'UTF8')) FROM public.{} AS t ORDER BY {}"
    )
    with conn.cursor(name="character_data_check") as cur:
        cur.itersize = 128
        cur.execute(
            statement.format(
                sql.SQL("({})").format(original), sql.Identifier(table), keys
            )
        )
        return digest((None, row[0]) for row in cur)


def verify_character_tables(db, *, control):
    import sqlalchemy as sa

    inspector = sa.inspect(db)
    bindings = "character_engine_bindings"
    events = "character_engine_events"
    conn = db.connection.driver_connection
    for table, keys in CHARACTER_KEYS.items():
        required = dict(CHARACTER_COLUMNS[table])
        if control and table == bindings:
            required["control_generation"] = "bigint"
        shape = sorted((k, v, True) for k, v in required.items())
        require(
            audit.columns(conn, table) == shape,
            "キャラクター表の既存列・型・NULL制約が異なります",
        )
        require(
            inspector.get_pk_constraint(table, schema="public")["constrained_columns"]
            == list(keys),
            "キャラクター表の主キーが不正です",
        )
    foreign_keys = {
        (
            table,
            tuple(fk["constrained_columns"]),
            fk["referred_table"],
            tuple(fk["referred_columns"]),
            fk["options"].get("ondelete"),
        )
        for table in (bindings, events)
        for fk in inspector.get_foreign_keys(table, schema="public")
    }
    require(
        foreign_keys
        == {
            (bindings, ("session_id",), "conversation_sessions", ("id",), "CASCADE"),
            (bindings, ("character_id",), "characters", ("id",), "CASCADE"),
            (events, ("message_id",), "conversation_messages", ("id",), "CASCADE"),
            (
                events,
                ("session_id", "character_id"),
                bindings,
                ("session_id", "character_id"),
                "CASCADE",
            ),
        },
        "キャラクター表の外部キーが不正です",
    )
    require(
        any(
            idx["name"] == "ix_character_engine_origin"
            and idx["column_names"] == ["message_id"]
            for idx in inspector.get_indexes(events, schema="public")
        ),
        "発言元の索引を確認できません",
    )
    if control:
        generation = next(
            col
            for col in inspector.get_columns(bindings, schema="public")
            if col["name"] == "control_generation"
        )
        require(
            generation["default"] in ("0", "'0'::bigint")
            and db.exec_driver_sql("""
            SELECT NOT EXISTS (SELECT FROM public.character_engine_bindings WHERE control_generation<>0)
        """).scalar_one(),
            "制御世代の初期値が不正です",
        )
    return tuple(
        character_digest(conn, t, without_control=True) for t in CHARACTER_KEYS
    )


def character_baseline(db):
    db.exec_driver_sql("SET LOCAL search_path=public")
    db.exec_driver_sql("SET LOCAL lock_timeout='2s'")
    heads = (
        db.exec_driver_sql(
            "SELECT version_num FROM public.alembic_version FOR UPDATE NOWAIT"
        )
        .scalars()
        .all()
    )
    require(
        len(heads) == 1 and heads[0] in CHARACTER_REVISIONS[:2],
        "移行元の revision が想定と異なります",
    )
    if heads[0] == CHARACTER_REVISIONS[0]:
        require(
            db.exec_driver_sql("""
            SELECT to_regclass('public.character_engine_bindings') IS NULL
               AND to_regclass('public.character_engine_events') IS NULL
        """).scalar_one(),
            "移行対象の表が既にあります",
        )
        return heads[0], None
    return heads[0], verify_character_tables(db, control=False)


def _character_ddl(db):
    # Only the two tracked migration entry points. Do not import the application,
    # its global environment loader, or the deployment's Alembic env.py.
    import runpy
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    origin = character_baseline(db)
    start, previous = origin
    pending = CHARACTER_REVISIONS[CHARACTER_REVISIONS.index(start) :]
    with Operations.context(MigrationContext.configure(db)):
        for prior, revision in zip(pending, pending[1:]):
            module = runpy.run_path(
                str(ROOT / "alembic" / "versions" / (revision + ".py"))
            )
            require(
                module["down_revision"] == prior and module["revision"] == revision,
                "対象 revision の親子関係が不正です",
            )
            module["upgrade"]()
            changed = db.execute(
                sa.text("""
                UPDATE public.alembic_version SET version_num=:revision WHERE version_num=:prior
            """),
                {"revision": revision, "prior": prior},
            )
            require(changed.rowcount == 1, "revision 更新が競合しました")
            if revision == CHARACTER_REVISIONS[1]:
                previous = verify_character_tables(db, control=False)
                require(
                    all(count == 0 for count, _ in previous),
                    "初期データが空ではありません",
                )
            else:
                require(
                    verify_character_tables(db, control=True) == previous,
                    "列追加で既存データが変化しました",
                )
                module["upgrade"]()
                require(
                    verify_character_tables(db, control=True) == previous,
                    "列追加の再適用で既存データが変化しました",
                )
    require(
        db.exec_driver_sql(
            "SELECT version_num FROM public.alembic_version"
        ).scalar_one()
        == CHARACTER_REVISIONS[-1],
        "移行先の revision を確認できません",
    )

    return origin


@contextmanager
def migration_transaction(cluster: Cluster):
    """Run DDL exclusively through the ephemeral, verified owner connection."""
    import sqlalchemy as sa

    require(
        bool(re.fullmatch(r"pg16-[0-9a-f]{16}", cluster.work.name))
        and bool(re.fullmatch(r"owner_[0-9a-f]{16}", cluster.owner))
        and cluster.work.parent == checked_scope(cluster.work.parent)
        and cluster.work.resolve(strict=True) == cluster.work
        and cluster.data.resolve(strict=True) == cluster.data,
        "この演習が作成した専用クラスタのみを対象にしてください",
    )
    with cluster.admin() as owner:
        require(
            owner.execute("""
            SELECT pg_get_userbyid(d.datdba)=current_user AND pg_get_userbyid(n.nspowner)=current_user
            FROM pg_database d JOIN pg_namespace n ON n.nspname='public'
            WHERE d.datname=current_database()
        """).fetchone()
            == (True,),
            "一時クラスタのスキーマ所有者を確認できません",
        )
        engine = sa.create_engine(
            "postgresql+psycopg://",
            creator=lambda: owner,
            poolclass=sa.pool.StaticPool,
            hide_parameters=True,
        )
        try:
            with engine.connect() as db:
                transaction = db.begin()
                try:
                    yield db
                finally:
                    transaction.rollback()
        finally:
            # The cluster.admin() context owns this verified psycopg connection.
            engine.dispose(close=False)


def check_character_migration(cluster: Cluster):
    with migration_transaction(cluster) as db:
        origin = _character_ddl(db)
    with migration_transaction(cluster) as fresh:
        require(
            character_baseline(fresh) == origin,
            "ロールバック後の revision・表・行が異なります",
        )
    head, before = origin
    rows = [count for count, _ in before] if before is not None else []
    print(
        f"移行元 {head} 既存行 {rows} から character_control までを試行。制御世代の再適用とロールバック後の一致を確認しました",
        flush=True,
    )


def rehearse(
    source_env: Path,
    scope: Path,
    bin_dir: Path,
    wait: int,
    *,
    check_character: bool = False,
    hash_all: bool = False,
):
    work = private_dir(checked_scope(scope))
    print(f"専用領域 {work}", flush=True)
    cluster = Cluster(
        work,
        bin_dir,
        dynamic_port(),
        "owner_" + secrets.token_hex(8),
        secrets.token_hex(32),
    )
    try:
        print("隔離クラスタ初期化", flush=True)
        cluster.start()
        with cluster.admin():
            pass
        source = backup(source_env, cluster, hash_all=hash_all)
        print("取得完了。移行元を切断し専用クラスタに復元します", flush=True)
        cluster.restore()
        print("復元後の停止・再起動", flush=True)
        cluster.stop()
        cluster.launch()
        if check_character:
            check_character_migration(cluster)
        reader = cluster.reader()
        with audit.snapshot(reader) as conn:
            audit.begin(conn)
            require(
                conn.execute("""
                SELECT NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb
                  AND NOT EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace
                      AND relkind='r' AND has_table_privilege(current_user,oid,
                          'INSERT,UPDATE,DELETE,TRUNCATE'))
                FROM pg_roles WHERE rolname=current_user
            """).fetchone()[0],
                "QAユーザーの権限が過大です",
            )
            compare_manifests(
                source,
                manifest(conn, "restored", hash_workspace=work if hash_all else None),
            )
        (work / "snapshot.dump").unlink()
        if wait:
            print(
                f"QA用読取接続 {reader}。終了は同じフォルダに finish を作成", flush=True
            )
            end = time.monotonic() + wait
            while time.monotonic() < end and not (work / "finish").is_file():
                time.sleep(2)
    finally:
        cluster.stop()
        require(
            checked_scope(scope) == work.parent
            and work.resolve() == work
            and not (work / "data" / "postmaster.pid").exists(),
            "清掃先を確認できません",
        )
        shutil.rmtree(work)
        print("隔離クラスタ停止・専用領域回収済み", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-env", required=True, type=Path)
    parser.add_argument("--scope", required=True, type=Path)
    parser.add_argument(
        "--pg-bin", type=Path, default=Path(r"C:\Program Files\PostgreSQL\16\bin")
    )
    parser.add_argument("--wait-for-qa-seconds", type=int, default=0)
    parser.add_argument(
        "--check-character-migration",
        action="store_true",
        help="新規復元先だけでキャラクターの未適用改訂を試行し全DDLを戻す",
    )
    parser.add_argument(
        "--hash-all",
        action="store_true",
        help="重要表に加えて public の残り全表の全列を照合する（読取負荷が増えます）",
    )
    args = parser.parse_args()
    try:
        require(os.name == "nt", "Windows PostgreSQL 16 専用です")
        require(0 <= args.wait_for_qa_seconds <= 86400, "QA待機は0〜86400秒です")
        require(
            args.pg_bin.is_absolute()
            and all((args.pg_bin / (name + ".exe")).is_file() for name in TOOLS),
            "PostgreSQL 16 ツールを確認してください",
        )
        rehearse(
            args.source_env,
            args.scope,
            args.pg_bin,
            args.wait_for_qa_seconds,
            check_character=args.check_character_migration,
            hash_all=args.hash_all,
        )
        return 0
    except RehearsalError as e:
        print(str(e), file=sys.stderr)
    except subprocess.CalledProcessError as e:
        print(f"{Path(e.cmd[0]).name} 異常終了 {e.returncode}", file=sys.stderr)
    except Exception as e:
        print(
            f"復元検証失敗 {getattr(e, 'sqlstate', None) or type(e).__name__}",
            file=sys.stderr,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
