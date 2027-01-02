#!/usr/bin/env python3
"""Write START_HERE.md and release-notes.json into the source handoff root.

START_HERE.md is copied from the setup kit inside source/. release-notes.json is
derived only from the sanitized package (bundle-manifest.json and source/) and,
optionally, from the previous delivered handoff ZIP. No commit message, operator
path, host name or address of any company is ever copied into them; the result
is checked before it is written.
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True  # Never mutate the checksum-bound source/release.

import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

from dependency_set import DependencySetError, dependency_inputs, differences, source_reader
from enterprise_release_common import ContractError, atomic_json, file_records, no_links, read_json, relative_path

START_HERE = "START_HERE.md"
RELEASE_NOTES = "release-notes.json"
NOTES_VERSION = 1
SETUP_GUIDE = "deploy/enterprise/setup/START_HERE.md"
ENV_EXAMPLE = "deploy/enterprise/.env.example"
MIGRATION = re.compile(r"(?:alembic|alembic_sync_v3)/versions/[^/]+\.py")
ENV_KEY = re.compile(r"(?m)^([A-Z][A-Z0-9_]*)=")
LOCAL_HOSTS = {"host.docker.internal", "127.0.0.1", "localhost"}
# Shapes that identify a particular company or machine. The guide never needs them.
FORBIDDEN_TEXT = (
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}")),
    ("private network address", re.compile(
        r"(?<![0-9.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![0-9.])")),
    ("Windows path", re.compile(r"(?<![A-Za-z])[A-Za-z]:\\")),
)


def _brand(manifest: dict) -> str:
    match = re.fullmatch(r"([a-z][a-z0-9]*)-enterprise-handoff", str(manifest.get("format", "")))
    if not match:
        raise ContractError("unsupported handoff format")
    return match[1]


def _records(source: Path) -> dict[str, str]:
    return {row["path"]: row["sha256"] for row in file_records(source)}


def read_previous(archive: Path) -> dict:
    """Read what the notes compare against, without extracting the old ZIP."""
    no_links(archive)
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
        if not {"bundle-manifest.json", "SHA256SUMS"} <= names:
            raise ContractError("previous handoff ZIP lacks manifest/checksums")
        manifest = json.loads(bundle.read("bundle-manifest.json").decode("utf-8-sig"))
        files = {}
        for line in bundle.read("SHA256SUMS").decode("utf-8").splitlines():
            match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
            if not match:
                raise ContractError("previous handoff SHA256SUMS is malformed")
            path = relative_path(match[2])
            if path.startswith("source/"):
                files[path[len("source/"):]] = match[1]

        def read(relative: str) -> bytes | None:
            name = f"source/{relative}"
            return bundle.read(name) if name in names else None

        backends = (manifest.get("offline_build") or {}).get("backends")
        try:
            identity = dependency_inputs(read, manifest, backends)
        except DependencySetError:
            identity = None  # An older package without a comparable dependency set.
        env = read(ENV_EXAMPLE)
    return {"manifest": manifest, "files": files, "dependency_inputs": identity,
            "env_keys": set(ENV_KEY.findall(env.decode("utf-8-sig"))) if env else None}


def build_notes(package: Path, previous: Path | None = None) -> dict:
    manifest = read_json(package / "bundle-manifest.json")
    brand = _brand(manifest)
    source = package / "source"
    files = _records(source)
    offline = manifest.get("offline_build") or {}
    required = offline.get("enabled") is True
    try:
        identity = dependency_inputs(source_reader(source), manifest, offline.get("backends"))
    except DependencySetError as exc:
        raise ContractError(str(exc)) from None
    old = read_previous(previous) if previous else None
    if old and _brand(old["manifest"]) != brand:
        raise ContractError("previous handoff belongs to another product")
    migrations = sorted(path for path in files if MIGRATION.fullmatch(path) and not path.endswith("/__init__.py"))
    env = source / ENV_EXAMPLE
    env_keys = set(ENV_KEY.findall(env.read_text(encoding="utf-8-sig"))) if env.is_file() else set()
    changed_definitions = differences(old["dependency_inputs"], identity) if old else []
    notes = {
        "format": f"{brand}-enterprise-release-notes",
        "version": NOTES_VERSION,
        "source_commit": manifest["source_commit"],
        "previous_source_commit": old["manifest"].get("source_commit") if old else None,
        # Without a previous package nothing can be called "unchanged".
        "compared_with_previous": bool(old),
        "dependency_zip": {
            "required": required,
            "file": offline.get("companion_archive") if required else None,
            "sha256": offline.get("companion_sha256") if required else None,
            "dependency_key": offline.get("dependency_key") if required else None,
            "backends": identity["backends"],
            "changed_since_previous": bool(changed_definitions) if old else None,
            "changed_definitions": changed_definitions,
        },
        "database_migrations": {
            "total": len(migrations),
            "added": sorted(set(migrations) - set(old["files"])) if old else None,
        },
        "settings": {
            "env_keys_added": sorted(env_keys - old["env_keys"]) if old and old["env_keys"] is not None else None,
            "env_keys_removed": sorted(old["env_keys"] - env_keys) if old and old["env_keys"] is not None else None,
            "required_models": list((manifest.get("router") or {}).get("required_models") or []),
        },
        "source_changes": None,
    }
    if old:
        added = sorted(set(files) - set(old["files"]))
        removed = sorted(set(old["files"]) - set(files))
        changed = sorted(path for path in set(files) & set(old["files"]) if files[path] != old["files"][path])
        areas: dict[str, int] = {}
        for path in (*added, *removed, *changed):
            area = path.split("/", 1)[0] if "/" in path else "(root)"
            areas[area] = areas.get(area, 0) + 1
        notes["source_changes"] = {"added": len(added), "changed": len(changed), "removed": len(removed),
                                   "by_area": dict(sorted(areas.items()))}
    return notes


def check_neutral(text: str) -> None:
    for label, pattern in FORBIDDEN_TEXT:
        if pattern.search(text):
            raise ContractError(f"release guide must not contain a {label}")
    for host in re.findall(r"https?://([A-Za-z0-9._-]+)", text):
        if host not in LOCAL_HOSTS:
            raise ContractError("release guide must not name a network host")


def write(package: Path, previous: Path | None = None) -> dict:
    """Place both files; run after the manifest is final and before SHA256SUMS.

    START_HERE.md is the byte-identical fresh-install procedure of the shipped
    setup kit (fresh_install.py verify rejects any other text), so everything
    that differs per release goes into release-notes.json.
    """
    notes = build_notes(package, previous)
    shipped = package / "source" / SETUP_GUIDE
    if shipped.is_symlink() or not shipped.is_file():
        raise ContractError(f"handoff source lacks {SETUP_GUIDE}")
    guide = shipped.read_bytes()
    check_neutral(guide.decode("utf-8"))
    check_neutral(json.dumps(notes, ensure_ascii=False))
    atomic_json(package / RELEASE_NOTES, notes)
    (package / START_HERE).write_bytes(guide)
    return notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--package", required=True, type=Path, help="handoff directory with bundle-manifest.json")
    parser.add_argument("--previous-handoff", type=Path)
    args = parser.parse_args(argv)
    try:
        notes = write(args.package, args.previous_handoff)
    except ValueError as exc:
        parser.exit(1, f"Enterprise release guide failed: {exc}\n")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Enterprise release guide failed: {type(exc).__name__}\n")
    print(json.dumps({"status": "ok", "dependency_changed": notes["dependency_zip"]["changed_since_previous"],
                      "migrations_added": len(notes["database_migrations"]["added"] or [])}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
