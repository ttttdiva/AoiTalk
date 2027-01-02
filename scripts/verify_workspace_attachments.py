"""Docs と Task の添付を現行の保存規約で全件照合する。本文とパスは出力しない。

既知の欠落も欠落として終了コード1にする。58 の目録は出典の照合専用。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from collections import Counter
from pathlib import Path
from uuid import UUID

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts import verify_workspace_data as audit  # noqa: E402
from src.services.clip_ingest_storage import ClipIngestStorage, ClipUploadError  # noqa: E402
from src.services.docs_media_storage import docs_media_root, is_docs_media  # noqa: E402
from src.services.storage_roots import StorageError, assert_no_links, relative_parts  # noqa: E402


def known_missing(manifest: Path | None) -> set[tuple]:
    if manifest is None:
        return set()
    data = json.loads(assert_no_links(manifest).read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("entries"), list):
        raise ValueError("invalid manifest")
    known = set()
    for entry in data["entries"]:
        if (
            entry.get("root") != "managed"
            or entry.get("table") != "knowledge_attachments"
        ):
            continue
        key = (
            str(UUID(entry["record_id"])),
            entry["path"],
            entry["size"],
            entry["sha256"],
        )
        if (
            key in known
            or not isinstance(key[1], str)
            or type(key[2]) is not int
            or not re.fullmatch("[0-9a-f]{64}", key[3])
        ):
            raise ValueError("invalid record")
        known.add(key)
    return known


def content(path: Path, size: int | None, digest: str | None) -> tuple[str, str | None]:
    info = assert_no_links(path).lstat()
    if not stat.S_ISREG(info.st_mode):
        return "invalid", None
    if size is not None and size != info.st_size:
        return "size_mismatch", None
    if digest is not None and (
        not isinstance(digest, str) or not re.fullmatch("[0-9A-Fa-f]{64}", digest)
    ):
        return "invalid_digest", None
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            return "changed_during_check", None
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    after = assert_no_links(path).lstat()
    if not os.path.samestat(info, after) or info.st_mtime_ns != after.st_mtime_ns:
        return "changed_during_check", None
    if digest is None:
        # A fresh measurement can reveal a later change. It cannot establish
        # that the file matches the original upload without an independent hash.
        return ("size_only" if size is not None else "existence_only"), actual
    return ("hash_match" if digest.lower() == actual else "hash_mismatch"), actual


def doc_result(
    storage: ClipIngestStorage, row: tuple, known: set[tuple]
) -> tuple[str, str | None]:
    aid, nid, key, mime, size, metadata = row
    metadata = metadata or {}
    if not isinstance(metadata, dict):
        return "invalid_metadata", None
    digest = metadata.get("sha256", metadata.get("source_sha256"))
    try:
        path = storage.resolve_attachment_path(key, mime_type=mime, node_id=nid)
        return content(path, size, digest)
    except ClipUploadError as exc:
        if exc.reason not in ("original_missing", "original_path_invalid"):
            return "storage_unavailable", None
        record = (str(aid), key, size, digest)
        if is_docs_media(mime) and isinstance(digest, str) and record in known:
            known.remove(record)
            return "recorded_" + exc.reason, None
        return exc.reason, None
    except FileNotFoundError:
        return "original_missing", None
    except (StorageError, OSError):
        return "storage_unavailable", None


def task_result(workspace: Path, row: tuple) -> tuple[str, str | None]:
    project, task_project, task_id, key, size, metadata = row
    if project != task_project:
        return "wrong_project", None
    try:
        parts = relative_parts(key)
        if len(parts) < 4 or parts[:3] != ("attachments", "tasks", str(task_id)):
            return "original_path_invalid", None
        path = workspace / "_projects" / f"project_{UUID(str(project))}" / Path(*parts)
        digest = metadata.get("sha256") if isinstance(metadata, dict) else None
        return content(path, size, digest)
    except FileNotFoundError:
        return "original_missing", None
    except (StorageError, ValueError):
        return "original_path_invalid", None
    except OSError:
        return "storage_unavailable", None


def fingerprint(parts: tuple) -> str:
    return hashlib.sha256(
        json.dumps(parts, default=str, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def inspect(conn, workspace: Path, known: set[tuple]) -> tuple[dict, dict]:
    storage = ClipIngestStorage(workspace, create_root=False)
    docs_media_root(workspace)
    docs, tasks = Counter(), Counter()
    records = {}

    def add(group, aid, ref, result):
        status, observed = result
        sample = ref[-1] if isinstance(ref[-1], dict) else {}
        digest = sample.get("sha256", sample.get("source_sha256"))
        records[fingerprint((group, aid))] = [
            fingerprint((*ref[:-1], digest)),
            status,
            observed,
        ]
        (docs if group == "docs" else tasks)[status] += 1

    for row in conn.execute("""
        SELECT id,node_id,file_path,mime_type,size_bytes,attachment_metadata
        FROM public.knowledge_attachments
    """):
        add("docs", row[0], row[1:], doc_result(storage, row, known))
    for row in conn.execute("""
        SELECT a.id,a.project_id,t.project_id,a.task_id,a.file_path,a.size_bytes,a.metadata
        FROM public.task_attachments a LEFT JOIN public.tasks t ON t.id=a.task_id
    """):
        add("tasks", row[0], row[1:], task_result(workspace, row[1:]))
    return {
        "docs": dict(docs),
        "tasks": dict(tasks),
        "unmatched_manifest": len(known),
    }, records


def differences(before: dict, after: dict) -> dict:
    # Track by hashed row identity first. Equal totals must not hide a newly
    # lost file, an attachment reassigned to a different owner, or a deleted row.
    result = Counter(removed=len(before.keys() - after.keys()))
    for key, (ref, state, observed) in after.items():
        old = before.get(key)
        if old is None:
            result["new_verified" if state == "hash_match" else "new_issue"] += 1
            continue
        prior_ref, prior_state, prior_observed = old
        if old == [ref, state, observed]:
            result[
                "unchanged_verified" if state == "hash_match" else "unchanged_issue"
            ] += 1
        elif state != "hash_match":
            result["new_issue"] += 1
        elif prior_state != "hash_match":
            result["now_verified"] += 1
        else:
            result["verified_but_changed"] += 1
        if ref != prior_ref:
            result["reference_changed"] += 1
        if observed and prior_observed and observed != prior_observed:
            result["content_changed"] += 1
    return dict(result)


def save_baseline(path: Path, root: Path, records: dict):
    if ".." in path.parts:
        raise ValueError("invalid output")
    path = path.absolute()
    allowed = path.is_relative_to(root / "temp") or (
        ROOT.parent.parent == root / "temp"
        and path.is_relative_to(ROOT.parent / "restore")
    )
    if (
        not allowed
        or path.suffix != ".json"
        or path != assert_no_links(path, allow_missing=True)
    ):
        raise ValueError("invalid output")
    with path.open("x", encoding="utf-8") as output:
        json.dump({"version": 1, "records": records}, output, sort_keys=True)


def complete(summary: dict) -> bool:
    diff = summary.get("changes", {})
    return (
        bool(summary["docs"] or summary["tasks"])
        and not summary["unmatched_manifest"]
        and not any(
            diff.get(k)
            for k in ("removed", "new_issue", "verified_but_changed", "content_changed")
        )
        and all(
            status == "hash_match"
            for section in ("docs", "tasks")
            for status in summary[section]
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-env", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--known-missing-media", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record-baseline", type=Path)
    mode.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    try:
        root = assert_no_links(args.repo_root.absolute())
        if not (root / "aoitalk-repo.json").is_file():
            raise ValueError("invalid checkout")
        configured = dotenv_values(root / ".env", interpolate=False)
        workspace = root / (
            os.getenv("AOITALK_WORKSPACES_DIR")
            or configured.get("AOITALK_WORKSPACES_DIR")
            or "workspaces"
        )
        if workspace.resolve() != root / "workspaces":
            raise ValueError("unexpected workspace")
        previous = os.getenv("AOITALK_DOCS_MEDIA_ROOT")
        try:
            if previous is None and configured.get("AOITALK_DOCS_MEDIA_ROOT"):
                os.environ["AOITALK_DOCS_MEDIA_ROOT"] = configured[
                    "AOITALK_DOCS_MEDIA_ROOT"
                ]
            known = known_missing(args.known_missing_media)
            with audit.snapshot(args.db_env) as conn:
                audit.begin(conn)
                summary, records = inspect(conn, workspace, known)
            if args.record_baseline:
                save_baseline(args.record_baseline, root, records)
            if args.baseline:
                before = json.loads(
                    assert_no_links(args.baseline).read_text(encoding="utf-8")
                )
                if before.get("version") != 1 or not before.get("records"):
                    raise ValueError("invalid baseline")
                summary["changes"] = differences(before["records"], records)
        finally:
            if previous is None:
                os.environ.pop("AOITALK_DOCS_MEDIA_ROOT", None)
        print(json.dumps(summary, sort_keys=True))
        return 0 if complete(summary) else 1
    except Exception as exc:
        print(
            f"添付照合を完了できません ({getattr(exc, 'sqlstate', None) or type(exc).__name__})",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
