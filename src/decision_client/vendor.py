"""Vendoring support: build, verify and refresh a pinned copy of this package.

``python -m aoitalk_decision.vendor check --dir vendor/aoitalk_decision`` needs nothing
but the vendored copy. ``update``/``check --against`` take 41's ``src/decision_client``
(or a distribution directory) as the source of truth. Line endings are normalised
before hashing, so a CRLF checkout of the same files verifies identically.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

MANIFEST = "MANIFEST.sha256"
_SKIP_DIRS = {"__pycache__"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}


def _files(root: Path) -> list[Path]:
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == MANIFEST:
            continue
        relative = path.relative_to(root)
        if any(part in _SKIP_DIRS for part in relative.parts) or path.suffix in _SKIP_SUFFIXES:
            continue
        found.append(relative)
    return found


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def build_manifest(root: Path) -> str:
    lines = [f"{_digest(root / rel)}  {rel.as_posix()}" for rel in _files(root)]
    return "\n".join(sorted(lines, key=lambda line: line.split("  ", 1)[1])) + "\n"


def read_manifest(root: Path) -> dict[str, str]:
    try:
        text = (root / MANIFEST).read_text(encoding="utf-8")
    except OSError:
        return {}
    entries = {}
    for line in text.splitlines():
        digest, _, name = line.partition("  ")
        if len(digest) == 64 and name:
            entries[name] = digest
    return entries


def version_of(root: Path) -> str:
    try:
        return (root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_manifest(root: Path) -> None:
    (root / MANIFEST).write_text(build_manifest(root), encoding="utf-8", newline="\n")


def check(root: Path) -> list[str]:
    """Problems between the vendored files and their own MANIFEST (empty means clean)."""
    if not root.is_dir():
        return [f"missing directory: {root}"]
    recorded = read_manifest(root)
    if not recorded:
        return [f"missing or empty {MANIFEST}"]
    problems = []
    actual = {rel.as_posix(): _digest(root / rel) for rel in _files(root)}
    for name, digest in recorded.items():
        if name not in actual:
            problems.append(f"missing file: {name}")
        elif actual[name] != digest:
            problems.append(f"modified file: {name}")
    for name in actual:
        if name not in recorded:
            problems.append(f"unexpected file: {name}")
    return problems


def compare(source: Path, dest: Path) -> list[str]:
    """Differences of ``dest`` against the source of truth (content, not just the MANIFEST)."""
    if not source.is_dir():
        return [f"missing source: {source}"]
    wanted = {rel.as_posix(): _digest(source / rel) for rel in _files(source)}
    problems = []
    have = {rel.as_posix(): _digest(dest / rel) for rel in _files(dest)} if dest.is_dir() else {}
    for name, digest in wanted.items():
        if name not in have:
            problems.append(f"missing file: {name}")
        elif have[name] != digest:
            problems.append(f"differs from source: {name}")
    problems += [f"not in source: {name}" for name in have if name not in wanted]
    return problems


def update(source: Path, dest: Path) -> list[str]:
    """Make ``dest`` an exact copy of ``source`` plus its MANIFEST. Returns the changed files."""
    if not (source / "VERSION").is_file():
        raise SystemExit(f"not a decision client source (no VERSION): {source}")
    if source.resolve() == dest.resolve():
        raise SystemExit("source and destination are the same directory")
    changed = []
    dest.mkdir(parents=True, exist_ok=True)
    wanted = {rel for rel in _files(source)}
    for rel in _files(dest):
        if rel not in wanted:
            (dest / rel).unlink()
            changed.append(f"removed {rel.as_posix()}")
    for rel in sorted(wanted):
        target = dest / rel
        if target.is_file() and _digest(target) == _digest(source / rel):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (source / rel).read_bytes().replace(b"\r\n", b"\n")
        target.write_bytes(data)
        changed.append(f"wrote {rel.as_posix()}")
    for directory in sorted((p for p in dest.rglob("*") if p.is_dir()), reverse=True):
        if directory.name in _SKIP_DIRS:
            shutil.rmtree(directory, ignore_errors=True)
        elif not any(directory.iterdir()):
            directory.rmdir()
    write_manifest(dest)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aoitalk_decision.vendor")
    sub = parser.add_subparsers(dest="command", required=True)
    check_parser = sub.add_parser("check", help="verify a vendored copy")
    check_parser.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent)
    check_parser.add_argument("--against", type=Path, help="source of truth to compare with")
    update_parser = sub.add_parser("update", help="refresh a vendored copy from a source")
    update_parser.add_argument("--from", dest="source", type=Path, required=True)
    update_parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "update":
        for line in update(args.source, args.dir) or ["already up to date"]:
            print(line)
        print(f"version {version_of(args.dir)}")
        return 0
    problems = check(args.dir)
    if args.against:
        problems += compare(args.against, args.dir)
    for problem in problems:
        print(problem, file=sys.stderr)
    print(("clean " if not problems else "DRIFT ") + f"{args.dir} version {version_of(args.dir)}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
