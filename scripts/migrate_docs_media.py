"""Copy Docs media without changing its database keys.

Run with writers stopped for the final copy and verification. Never remove sources
until cutover has been checked and an independent backup is available.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import sys
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text

CHUNK = 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_WINDOWS_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])\Z", re.I)


def checked(path: Path, *, missing: bool = False) -> Path:
    path = Path(os.path.abspath(path))
    current = Path(path.anchor)
    for part in (None, *path.parts[1:]):
        if part is not None:
            current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if missing:
                return path
            raise
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"link or reparse point: {current}")
    return path


def key(raw: str) -> str:
    raw = raw.replace("\\", "/")
    p = PurePosixPath(raw)
    if (not raw or raw.startswith("/") or PureWindowsPath(raw).drive
            or any(part in ("", ".", "..") or part.endswith((" ", "."))
                   or _WINDOWS_RESERVED.fullmatch(part.split(".", 1)[0])
                   or any(ord(c) < 32 or c in ':*?"<>|' for c in part)
                   for part in raw.split("/"))):
        raise ValueError(f"invalid relative key: {raw!r}")
    return str(p)


def attachment_key(raw: str, workspace: Path, *, node_id: str | None = None) -> str:
    value = Path(raw.replace("\\", "/"))
    if value.is_absolute():
        value = value.relative_to(workspace)
        raw = value.as_posix()
    relative = key(raw)
    parts = relative.split("/")
    if (len(parts) < 4 or parts[:2] != ["_docs", "attachments"]
            or (node_id is not None and parts[2].casefold() != str(node_id).casefold())):
        raise ValueError("attachment is outside its storage namespace")
    return relative


def is_media(mime: str | None) -> bool:
    return (mime or "").split(";", 1)[0].strip().lower().startswith(("image/", "video/"))


def inventory(connection, source: Path, *, expected: set[str] | None = None,
              workspace: Path | None = None, checks: dict | None = None) -> list[str]:
    workspace = source if workspace is None else workspace
    result = set()
    for library, sha, mime, size in connection.execute(text(
        "SELECT docs_library_id, sha256, mime_type, size_bytes FROM docs_album_assets"
    )):
        library = UUID(str(library)).hex
        if not _SHA256.fullmatch(sha):
            raise ValueError("invalid album digest")
        base = f".aoitalk/docs/albums/{library}/{sha}"
        if checks is not None:
            checks.setdefault(f"{base}/original", set()).add((size, sha))
        for variant in ("original", "thumb", "preview"):
            candidate = checked(source / base / variant, missing=True)
            if candidate.exists() or (expected is not None and f"{base}/{variant}" in expected):
                result.add(f"{base}/{variant}")
            elif variant != "preview" or not str(mime).lower().startswith("video/"):
                raise FileNotFoundError(candidate)
    for path, sha, size in connection.execute(text(
        "SELECT file_path, stored_sha256, size_bytes FROM contact_media_assets"
    )):
        relative = key(path)
        if not relative.startswith("_docs/attachments/contact-media/"):
            raise ValueError("invalid Contact media key")
        result.add(relative)
        if checks is not None:
            checks.setdefault(relative, set()).add((size, sha))
    for path, mime, size, node_id, metadata in connection.execute(text(
        "SELECT file_path, mime_type, size_bytes, node_id, attachment_metadata FROM knowledge_attachments"
    )):
        if is_media(mime):
            relative = attachment_key(path, workspace, node_id=node_id)
            result.add(relative)
            if checks is not None:
                if isinstance(metadata, str):
                    metadata = json.loads(metadata)
                sha = metadata.get("sha256") if isinstance(metadata, dict) else None
                checks.setdefault(relative, set()).add((size, sha))
    return sorted(result)


def archive_inventory(source: Path) -> list[str]:
    result = []

    def unreadable(error: OSError) -> None:
        raise error

    for root, dirs, files in os.walk(source, onerror=unreadable, followlinks=False):
        for name in dirs:
            checked(Path(root) / name)
        for name in files:
            path = checked(Path(root) / name)
            result.append(key(path.relative_to(source).as_posix()))
    return sorted(result)


def digest(path: Path) -> tuple[int, str]:
    checked(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"not a regular file: {path}")
    h = hashlib.sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if stamp(opened) != stamp(before):
            raise ValueError(f"file changed: {path}")
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            h.update(chunk)
        after = os.fstat(stream.fileno())
    if stamp(after) != stamp(before) or stamp(checked(path).lstat()) != stamp(before):
        raise ValueError(f"file changed: {path}")
    return before.st_size, h.hexdigest()


def stamp(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def roots(source: Path, destination: Path) -> tuple[Path, Path]:
    if any(not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts
           or path.anchor.startswith(("\\\\?\\", "\\\\.\\")) for path in (source, destination)):
        raise ValueError("roots must be absolute non-root directories")
    source, destination = checked(source), checked(destination)
    if not source.is_dir() or not destination.is_dir():
        raise ValueError("roots must be existing directories")
    if (any(path.is_relative_to(other) for path, other in ((source, destination), (destination, source)))
            or any(parent.samefile(other) for path, other in ((source, destination), (destination, source))
                   for parent in (path, *path.parents))):
        raise ValueError("source and destination roots overlap")
    return source, destination


def process(command: str, source: Path, destination: Path, keys: list[str], *,
            expected_files: dict | None = None) -> None:
    source, destination = roots(source, destination)
    source_info = [(name, digest(source / key(name))) for name in keys]
    if expected_files is not None:
        for name, actual in source_info:
            if actual != tuple(expected_files[name]):
                raise ValueError(f"source differs from plan: {name}")
    needed = sum(size for name, (size, _) in source_info if not (destination / name).exists())
    if command == "copy" and shutil.disk_usage(destination).free < needed:
        raise ValueError("insufficient destination free space")
    for name, expected in source_info:
        target = checked(destination / name, missing=True)
        if command == "plan":
            print(f"{expected[0]} {expected[1]} {name}")
            continue
        if command == "copy" and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            checked(target.parent)
            stage = target.parent / (".migration-" + uuid4().hex)
            try:
                with (source / name).open("rb") as inp, stage.open("xb") as out:
                    shutil.copyfileobj(inp, out, CHUNK)
                    out.flush()
                    os.fsync(out.fileno())
                if digest(stage) != expected or digest(source / name) != expected:
                    raise ValueError(f"verification failed: {name}")
                try:
                    os.link(stage, target)
                except FileExistsError:
                    pass
            finally:
                stage.unlink(missing_ok=True)
        if digest(target) != expected:
            raise ValueError(f"verification failed: {name}")
        print(f"verified {name}")


def manifest_data(source: Path, destination: Path, keys: list[str], archive: bool) -> dict:
    files, stamps = {}, {}
    for name in keys:
        path = checked(source / key(name))
        before = stamp(path.lstat())
        files[name] = list(digest(path))
        if stamp(checked(path).lstat()) != before:
            raise ValueError(f"source changed: {name}")
        stamps[name] = list(before)
    return {"version": 1, "source": str(source), "destination": str(destination),
            "archive": archive, "files": files, "source_stamps": stamps}


def check_references(data: dict, checks: dict) -> None:
    for name, expected in checks.items():
        actual = data["files"].get(name)
        if actual is None or any((size is not None and size != actual[0])
                                 or (sha is not None and sha != actual[1]) for size, sha in expected):
            raise ValueError(f"file differs from database metadata: {name}")


def save_manifest(path: Path, data: dict) -> None:
    stage = path.with_name(f".migration-plan-{uuid4().hex}")
    try:
        with stage.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def load_manifest(path: Path, source: Path, destination: Path, archive: bool) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if (data.get("version") != 1 or data.get("source") != str(source)
            or data.get("destination") != str(destination) or data.get("archive") != archive
            or not isinstance(data.get("files"), dict) or not isinstance(data.get("source_stamps"), dict)
            or data["files"].keys() != data["source_stamps"].keys()):
        raise ValueError("manifest does not match the requested roots")
    for name, value in data["files"].items():
        if key(name) != name:
            raise ValueError("manifest keys must use forward slashes")
        if (not isinstance(value, list) or len(value) != 2 or not isinstance(value[0], int)
                or value[0] < 0 or not isinstance(value[1], str) or len(value[1]) != 64
                or any(c not in "0123456789abcdef" for c in value[1])):
            raise ValueError("invalid manifest entry")
        source_stamp = data["source_stamps"][name]
        if (not isinstance(source_stamp, list) or len(source_stamp) != 4
                or any(type(item) is not int for item in source_stamp) or source_stamp[2] != value[0]):
            raise ValueError("invalid manifest source stamp")
    return data


def cleanup(source: Path, destination: Path, data: dict, inventory_now) -> None:
    """Preflight all DB references, then recheck bytes before each removal."""
    expected = data["files"]
    current = set(inventory_now())
    if (data["archive"] and not current.issubset(expected)) or (not data["archive"] and current != set(expected)):
        raise ValueError("inventory changed since plan")
    for name, value in expected.items():
        if digest(destination / name) != tuple(value):
            raise ValueError(f"destination changed: {name}")
        path = checked(source / name, missing=True)
        if path.exists() and (list(stamp(path.lstat())) != data["source_stamps"][name]
                              or digest(path) != tuple(value)):
            raise ValueError(f"source changed: {name}")
    for name, value in expected.items():
        path = checked(source / name, missing=True)
        if not path.exists():
            continue
        before = path.lstat()
        if digest(path) != tuple(value) or digest(destination / name) != tuple(value):
            raise ValueError(f"verification failed: {name}")
        after = path.lstat()
        if stamp(before) != stamp(after) or list(stamp(after)) != data["source_stamps"][name]:
            raise ValueError(f"source changed: {name}")
        checked(path)
        path.unlink()
        print(f"removed {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "copy", "verify", "cleanup"))
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--destination-root", required=True, type=Path)
    parser.add_argument("--database-url", help="Synchronous SQLAlchemy URL; defaults to AOITALK_MEDIA_MIGRATION_DATABASE_URL")
    parser.add_argument("--workspace-root", type=Path, help="Legacy workspace root for resolving historical absolute attachment paths; defaults to source")
    parser.add_argument("--archive", action="store_true", help="copy all files from an import archive")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--offline-confirmed", action="store_true")
    parser.add_argument("--cutover-confirmed", action="store_true")
    args = parser.parse_args()
    source, destination = roots(args.source_root, args.destination_root)
    workspace = source
    if args.workspace_root is not None:
        if not args.workspace_root.is_absolute() or ".." in args.workspace_root.parts:
            raise ValueError("workspace root must be an absolute directory")
        workspace = checked(args.workspace_root)
        if not workspace.is_dir():
            raise ValueError("workspace root must be an existing directory")
    manifest_path = checked(args.manifest, missing=True)
    if (manifest_path == source or source in manifest_path.parents or manifest_path == destination
            or destination in manifest_path.parents):
        raise ValueError("manifest must be outside both media roots")
    db_url = args.database_url or os.environ.get("AOITALK_MEDIA_MIGRATION_DATABASE_URL")
    if not db_url and (not args.archive or args.command == "cleanup"):
        parser.error("--database-url is required for managed media and archive cleanup")
    engine = create_engine(db_url) if db_url else None
    data = None if args.command == "plan" else load_manifest(manifest_path, source, destination, args.archive)
    checks: dict[str, set[tuple[int | None, str | None]]] = {}

    def inventory_now():
        checks.clear()
        if args.archive:
            if engine is not None:
                with engine.connect() as connection:
                    for path, sha in connection.execute(text(
                        "SELECT archive_relative_path, source_sha256 FROM docs_album_imports"
                    )):
                        checks.setdefault(key(path), set()).add((None, sha))
            return archive_inventory(source)
        with engine.connect() as connection:
            return inventory(connection, source, expected=set(data["files"]) if data else None,
                             workspace=workspace, checks=checks)

    try:
        if args.command == "plan":
            keys = inventory_now()
            data = manifest_data(source, destination, keys, args.archive)
            check_references(data, checks)
            save_manifest(manifest_path, data)
            print(f"planned {len(keys)} files")
        elif args.command == "cleanup":
            env_name = "AOITALK_DOCS_ALBUM_IMPORT_ARCHIVE" if args.archive else "AOITALK_DOCS_MEDIA_ROOT"
            configured = Path(os.environ.get(env_name, "").strip())
            if (not args.offline_confirmed or not args.cutover_confirmed
                    or not configured.is_absolute() or checked(configured) != destination):
                raise ValueError(f"cleanup requires offline and cutover confirmation and {env_name} matching destination")
            if not args.archive:
                planned_paths = {os.path.normcase(name) for name in data["files"]}
                with engine.connect() as connection:
                    for raw, mime in connection.execute(text("SELECT file_path, mime_type FROM knowledge_attachments")):
                        if not is_media(mime):
                            try:
                                shared_key = attachment_key(raw, workspace)
                            except ValueError:
                                continue
                            if os.path.normcase(shared_key) in planned_paths:
                                raise ValueError(f"non-media attachment shares path: {shared_key}")
            def checked_inventory():
                keys = inventory_now()
                check_references(data, checks)
                if args.archive and not set(data["files"]).issubset(checks):
                    raise ValueError("archive has no matching receipt for every planned file")
                return keys

            cleanup(source, destination, data, checked_inventory)
        else:
            keys = inventory_now()
            if set(keys) != set(data["files"]):
                raise ValueError("inventory changed since plan")
            check_references(data, checks)
            for name in keys:
                if list(stamp(checked(source / name).lstat())) != data["source_stamps"][name]:
                    raise ValueError(f"source changed since plan: {name}")
            process(args.command, source, destination, keys, expected_files=data["files"])
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        sys.exit(1)
