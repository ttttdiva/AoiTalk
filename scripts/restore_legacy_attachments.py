"""旧 /uploads/knowledge のうち出典・所有権を確認できた Docs 添付を再登録する。

既定は読取専用。apply と rollback は plan で得た同じ対象の指紋が必要。
原本と検証済みコピーはロールバック時も削除しない。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.verify_workspace_data import credentials_for  # noqa: E402
from src.services.clip_ingest_storage import ClipIngestStorage  # noqa: E402
from src.services.storage_roots import assert_no_links, relative_parts  # noqa: E402

RECEIPT = "aoitalk_legacy_recovery_v1"
FORMATS = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}


class Refused(ValueError):
    """Safe, fixed diagnostics. Never surface a path, record ID or SQL error."""


def require(ok, message):
    if not ok:
        raise Refused(message)


@dataclass(frozen=True, repr=False)
class Entry:
    identifier: UUID
    node: UUID
    name: str
    size: int
    digest: str
    old: str
    canonical: str
    version: str
    receipt: str | None = field(default=None)


def validate(row: dict) -> Entry:
    """No database-supplied path component will be used to open a file."""
    metadata = row["metadata"]
    require(isinstance(metadata, dict), "移行メタデータが不正です")
    fields = {"source_path", "source_sha256", "migration_key", "editable_block"}
    require(
        set(metadata) - {RECEIPT} == fields
        and metadata["editable_block"] is True
        and isinstance(metadata["migration_key"], str)
        and metadata["migration_key"].strip(),
        "旧移行処理の出典を確認できません",
    )
    suffix = FORMATS.get(row["mime_type"])
    require(suffix is not None, "非対応の添付形式です")
    identifier, node = UUID(str(row["id"])), UUID(str(row["node_id"]))
    name = f"{identifier}{suffix}"
    old = f"/uploads/knowledge/{name}"
    canonical = f"_docs/attachments/{node}/{name}"
    restored = RECEIPT in metadata
    receipt = metadata.get(RECEIPT)
    require(
        not restored
        or (isinstance(receipt, str) and re.fullmatch("[0-9a-f]{64}", receipt)),
        "復旧印が不正です",
    )
    require(
        row["file_path"] == (canonical if restored else old),
        "添付のIDとパスが一致しません",
    )
    source = metadata["source_path"]
    require(
        isinstance(source, str)
        and source.startswith(f"workspaces/_projects/project_{row['project_id']}/")
        and relative_parts(source)[-1] == row["file_name"]
        and Path(row["file_name"]).suffix.lower() == suffix,
        "プロジェクトと出典が一致しません",
    )
    size = row["size_bytes"]
    digest = metadata["source_sha256"]
    require(
        type(size) is int
        and size > 0
        and isinstance(digest, str)
        and re.fullmatch("[0-9A-Fa-f]{64}", digest),
        "サイズまたは検証値がありません",
    )
    return Entry(
        identifier,
        node,
        name,
        size,
        digest.lower(),
        old,
        canonical,
        row["version"],
        receipt,
    )


# This maintenance operation only supports owner-created, project-bound,
# ordinary nodes. Membership alone, an admin role or a stale share never
# substitutes for the original active owner of every enclosing scope.
SELECT_ROWS = """
SELECT a.id, a.node_id, a.file_name, a.mime_type, a.size_bytes, a.file_path,
       a.attachment_metadata::jsonb AS metadata, n.project_id,
       encode(sha256(convert_to(jsonb_build_array(
           to_jsonb(a)-'file_path'-'attachment_metadata',
           a.attachment_metadata::jsonb - %(receipt)s::text,
           n.docs_library_id,n.project_id,n.parent_id,n.root_page_id,
           p.owner_id,p.space_id,pm.id,pm.role,pm.permissions,
           l.owner_user_id,s.owner_id,u.is_active
       )::text,'UTF8')),'hex') AS version
FROM public.knowledge_attachments a
JOIN public.knowledge_nodes n ON n.id=a.node_id AND n.created_by=a.created_by
JOIN public.users u ON u.id=a.created_by AND u.is_active
JOIN public.docs_libraries l ON l.id=n.docs_library_id AND l.library_type='personal' AND l.owner_user_id=u.id
JOIN public.projects p ON p.id=n.project_id AND p.owner_id=u.id AND p.deleted_at IS NULL
JOIN public.spaces s ON s.id=p.space_id AND s.owner_id=u.id
JOIN public.project_members pm ON pm.project_id=p.id AND pm.user_id=u.id AND pm.role='owner'
WHERE a.id=ANY(%(ids)s) AND n.archived_at IS NULL AND n.node_type='node'
      AND coalesce(n.system_key,'')='' AND n.is_explicit_blank IS FALSE
      AND pm.permissions::jsonb @> '{"read":true,"write":true}'::jsonb
ORDER BY a.id
"""


def candidates(conn, writing: bool) -> list[Entry]:
    # Compare the unfiltered candidate set to the authorized result. An absent
    # parent, broken join or revoked ACL must abort the whole operation.
    ids = [
        row[0]
        for row in conn.execute(
            """
        SELECT id FROM public.knowledge_attachments
        WHERE file_path LIKE '/uploads/knowledge/%%' OR attachment_metadata::jsonb ? %s
        ORDER BY id
    """,
            (RECEIPT,),
        )
    ]
    require(ids, "旧形式または本ツールで処理した添付がありません")
    query = SELECT_ROWS
    if writing:
        query += " FOR UPDATE OF a NOWAIT FOR SHARE OF n,l,p,s,u,pm NOWAIT"
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, {"ids": ids, "receipt": RECEIPT})
        rows = cur.fetchall()
    require(
        ids == [r["id"] for r in rows],
        "所有者・権限・所属・ノード状態の照合に失敗しました",
    )
    return [validate(row) for row in rows]


def check_file(path: Path, entry: Entry, output=None):
    assert_no_links(path)
    before = path.lstat()
    require(
        stat.S_ISREG(before.st_mode) and before.st_size == entry.size,
        "原本またはコピーの種類・サイズが異なります",
    )
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        require(
            os.path.samestat(before, os.fstat(stream.fileno())),
            "読取中にファイルが置換されました",
        )
        while block := stream.read(1024 * 1024):
            digest.update(block)
            if output is not None:
                output.write(block)
    after = assert_no_links(path).lstat()
    require(
        os.path.samestat(before, after)
        and before.st_mtime_ns == after.st_mtime_ns
        and digest.hexdigest() == entry.digest,
        "ファイルの同一性を確認できません",
    )


def present(path: Path, entry: Entry) -> bool:
    assert_no_links(path, allow_missing=True)
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    check_file(path, entry)
    return True


def publish(source: Path, target: Path, entry: Entry):
    if present(target, entry):
        return
    # Only the final node directory may be absent. The staging file and the
    # new name share a volume. Link creation never replaces another file.
    assert_no_links(target.parent.parent)
    target.parent.mkdir(exist_ok=True)
    assert_no_links(target.parent)
    fd, temporary = tempfile.mkstemp(prefix=".restore-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            check_file(source, entry, out)
            out.flush()
            os.fsync(out.fileno())
        check_file(Path(temporary), entry)
        assert_no_links(target.parent)
        try:
            os.link(temporary, target, follow_symlinks=False)
        except FileExistsError:
            pass
        check_file(target, entry)
    finally:
        Path(temporary).unlink(missing_ok=True)


def update(conn, entry: Entry, seal: str, rollback: bool):
    old_path, new_path = (
        (entry.canonical, entry.old) if rollback else (entry.old, entry.canonical)
    )
    changed = conn.execute(
        """
         UPDATE public.knowledge_attachments
         SET file_path=%(new)s,
             attachment_metadata=CASE WHEN %(rollback)s
                 THEN (attachment_metadata::jsonb - %(marker)s::text)::json
                 ELSE (attachment_metadata::jsonb || jsonb_build_object(%(marker)s::text,%(seal)s::text))::json END
         WHERE id=%(id)s AND node_id=%(node)s AND file_path=%(old)s
               AND size_bytes=%(size)s AND lower(attachment_metadata->>'source_sha256')=%(sha)s
               AND CASE WHEN %(rollback)s THEN attachment_metadata->>%(marker)s=%(seal)s
                        ELSE NOT (attachment_metadata::jsonb ? %(marker)s) END
    """,
        {
            "new": new_path,
            "old": old_path,
            "id": entry.identifier,
            "node": entry.node,
            "size": entry.size,
            "sha": entry.digest,
            "marker": RECEIPT,
            "seal": seal,
            "rollback": rollback,
        },
    )
    require(changed.rowcount == 1, "処理中に添付が変更されました")


def restore(conn, root: Path, mode: str, expected: str | None):
    require(mode in {"plan", "apply", "rollback"}, "不正な実行モードです")
    writing = mode != "plan"
    workspace = root / "workspaces"
    assert_no_links(root / "frontend/public/uploads/knowledge")
    assert_no_links(workspace / "_docs/attachments")
    resolver = ClipIngestStorage(workspace, create_root=False)
    db = conn.execute("""
       SELECT current_database(),host(inet_server_addr()),inet_server_port(),
          EXISTS(SELECT FROM pg_trigger t JOIN pg_proc f ON f.oid=t.tgfoid
                 WHERE t.tgrelid='public.knowledge_attachments'::regclass
                   AND t.tgenabled='O' AND t.tgname='docs_record_change'
                   AND f.pronamespace='public'::regnamespace AND f.proname='docs_record_change')
    """).fetchone()
    require(db[3], "Docs変更記録を確認できません")
    entries = candidates(conn, writing)
    seal = hashlib.sha256(
        json.dumps([db[:3], str(root), [e.version for e in entries]]).encode()
    ).hexdigest()
    receipts = {entry.receipt for entry in entries}
    require(receipts in ({None}, {seal}), "移行時の機能・権限・対象が変わりました")
    current = receipts == {seal}
    if writing:
        require(expected == seal, "plan と確認対象が一致しません")
    existing = 0
    for entry in entries:
        source = root / "frontend/public/uploads/knowledge" / entry.name
        check_file(source, entry)
        target = workspace / entry.canonical
        exists = present(target, entry)
        require(not current or exists, "登録済みコピーがありません")
        require(
            not exists or not source.samefile(target),
            "原本と管理コピーが同一ファイルです",
        )
        existing += int(exists)
    if not writing:
        return {
            "plan": seal,
            "count": len(entries),
            "registered": current,
            "copies": existing,
        }
    rollback = mode == "rollback"
    transition = current != (mode == "apply")
    if transition:
        for entry in entries:
            source = root / "frontend/public/uploads/knowledge" / entry.name
            target = workspace / entry.canonical
            if not rollback:
                publish(source, target, entry)
            resolved = resolver.resolve_attachment_path(
                entry.canonical, node_id=entry.node
            )
            require(
                resolved == target and not source.samefile(target),
                "Docsの保存先と一致しません",
            )
            check_file(resolved, entry)
            check_file(source, entry)
            update(conn, entry, seal, rollback)
        verified = candidates(conn, False)
        require(
            [(e.version, e.receipt) for e in verified]
            == [(e.version, None if rollback else seal) for e in entries],
            "更新後の照合に失敗しました",
        )
    return {
        "count": len(entries),
        "registered": not rollback,
        "changed": len(entries) if transition else 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", nargs="?", choices=("plan", "apply", "rollback"), default="plan"
    )
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--db-env", type=Path, required=True)
    parser.add_argument("--expect-plan")
    args = parser.parse_args()
    try:
        root = args.repo_root.absolute()
        require(
            root == assert_no_links(root).resolve()
            and (root / "aoitalk-repo.json").is_file(),
            "対象checkoutを確認できません",
        )
        config = dotenv_values(args.db_env, interpolate=False)
        workspace = os.getenv("AOITALK_WORKSPACES_DIR") or config.get(
            "AOITALK_WORKSPACES_DIR"
        )
        require(
            not workspace or (root / workspace).absolute() == root / "workspaces",
            "ワークスペースの設定が異なります",
        )
        params = credentials_for(args.db_env)
        require(
            params["host"] in {"localhost", "127.0.0.1", "::1"}
            and params["port"].isdecimal()
            and not os.getenv("PGHOSTADDR")
            and not os.getenv("PGSERVICE"),
            "ローカルDBを明示してください",
        )
        readonly = args.mode == "plan"
        require(
            readonly or args.expect_plan, "apply/rollback には --expect-plan が必要です"
        )
        with psycopg.connect(
            **params,
            connect_timeout=5,
            options="-c search_path=pg_catalog -c timezone=UTC -c statement_timeout=15000 -c lock_timeout=2000",
        ) as conn:
            conn.read_only = readonly
            conn.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
            result = restore(conn, root, args.mode, args.expect_plan)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Refused as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(
            f"処理を確認できません。plan で再照合してください ({getattr(exc, 'sqlstate', None) or type(exc).__name__})",
            file=sys.stderr,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
