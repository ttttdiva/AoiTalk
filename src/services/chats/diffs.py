"""Immutable snapshots and Git's own rename, line and authorship information."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

from src.api.schemas import chats as shapes
from src.security.sensitive_files import is_sensitive_relative_path
from .. import card_worktree
from ..card_worktree import _git
from ..native_code_bundle_io import MAX_ARTIFACT_BYTES, _iter_files


def safe(name: str) -> bool:
    return bool(name and not re.search(r"[:\\\0]", name) and not is_sensitive_relative_path(name)
                and all(part.casefold() not in {"", ".", "..", ".git"} for part in name.split("/")))


def local(folder: Path, name: str) -> Path:
    if not safe(name):
        raise LookupError("このファイルは開けません")
    file = folder / name
    if file.resolve() != file or not file.is_file() or file.stat().st_size > MAX_ARTIFACT_BYTES:
        raise LookupError("保存できるファイルが見つかりません")
    return file


def git(folder: Path | str, *args: str, data: bytes = b"", index: str | None = None) -> bytes:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if index:
        env["GIT_INDEX_FILE"] = index
    done = subprocess.run(["git", "-C", str(folder), "--literal-pathspecs", "-c", "user.name=AoiTalk",
                           "-c", "user.email=chat@aoitalk.invalid", *args], input=data, capture_output=True,
                          env=env, timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise RuntimeError(f"Git で作業内容を読めませんでした（{args[0]}）")
    return done.stdout


def snapshot(folder: Path, worktree: dict[str, Any]) -> dict[str, Any]:
    folder = folder.resolve()
    info = _git(folder, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir",
                "HEAD", "HEAD^{tree}", check=False)
    top = None
    if info:
        root, common, head, original = info.splitlines()
        top = Path(root)
    if top and top != folder:
        inside = folder.relative_to(top).as_posix()
        if not _git(top, "rev-parse", "--verify", "--quiet", f"HEAD:{inside}", check=False):
            top = None
    if not top:
        files = {}
        for file, relative in _iter_files(folder):
            name = relative.as_posix()
            if safe(name) and file.stat().st_size <= MAX_ARTIFACT_BYTES:
                with file.open("rb") as stream:
                    files[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        return {"files": files}

    # Only revisit paths that differ from the fork. An excluded path stays
    # exactly as it was there, even if a worker committed it during the turn.
    if worktree and Path(worktree["path"]).resolve() != top:
        raise ValueError("作業フォルダとチャットの作業ツリーが一致しません")
    base = worktree.get("base") or head
    result = {"base": base, "checkout": head, "repository": str(worktree.get("repository") or Path(common).parent)}
    if head == base:
        changes = git(top, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
        if not changes:
            return {**result, "tree": original}
        names = {line[3:] for line in changes.split(b"\0") if line}
    else:
        names = set(git(top, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0"))
        names.update(git(top, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "--").split(b"\0"))
    with tempfile.TemporaryDirectory() as tmp:
        index = str(Path(tmp) / "index")
        git(top, "read-tree", base, index=index)
        tracked = set(git(top, "ls-files", "-z", index=index).split(b"\0"))
        paths = []
        for raw in names:
            name = raw.decode("utf8", "surrogateescape")
            if not safe(name):
                continue
            file = top / name
            if (raw in tracked and not file.exists()) or (file.is_file() and file.stat().st_size <= MAX_ARTIFACT_BYTES
                                                         and file.resolve() == file):
                paths.append(raw)
        if paths:
            git(top, "add", "-f", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
                data=b"\0".join(paths) + b"\0", index=index)
        tree = git(top, "write-tree", index=index).decode().strip()
    return {**result, "tree": tree}


def commit(repo: str, tree: str, parent: str, author: str) -> str:
    return git(repo, "commit-tree", tree, "-p", parent, "-m", f"チャットの作業記録 {author}").decode().strip()


def review(folder: str, ident: str, *, continuing: bool = False) -> dict[str, Any] | None:
    """Refresh this member's disposable checkout, keeping the same cwd for a resumed CLI."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", ident):
        raise ValueError("確認用の写しの番号が正しくありません")
    source = card_worktree.review_source(folder)
    if not source:
        return None
    top, common, inside = source
    main, base = card_worktree._location(top, common)
    path = base / f"review-{ident}"
    if path.resolve() != path or top.is_relative_to(path):
        raise RuntimeError("確認用の写しを安全に作れません")
    existing = (path / ".git").exists()
    if existing:
        card_worktree._check_review(path, main)
        if continuing and (path / inside).is_dir():
            # Receiving an outstanding answer is still the same request.
            return {"repository": str(main), "path": str(path), "folder": str(path / inside),
                    "base": _git(path, "rev-parse", "HEAD"), "review": True}
    _git(top, "rev-parse", "--verify", "HEAD")
    snap = snapshot(top, {})
    if "tree" not in snap or (inside.parts and _git(
            top, "cat-file", "-t", f"{snap['tree']}:{inside.as_posix()}", check=False) != "tree"):
        raise RuntimeError("作業フォルダの内容を写せません")
    head = snap["checkout"]
    if snap["tree"] != _git(top, "rev-parse", f"{head}^{{tree}}"):
        head = commit(str(top), snap["tree"], head, "確認用の写し")
    if existing:
        card_worktree._unlink_junctions(path)
        # Tests leave both ignored build output and new files. Neither belongs in the next turn.
        for raw in git(path, "ls-files", "--others", "--directory", "-z").split(b"\0"):
            if raw:
                extra = path / os.fsdecode(raw)
                if extra.is_dir() and not extra.is_symlink():
                    shutil.rmtree(extra)
                else:
                    extra.unlink()
        _git(path, "-c", "checkout.workers=4", "checkout", "--force", "--detach", head)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        _git(top, "-c", "checkout.workers=4", "worktree", "add", "--force", "--detach", str(path), head)
    return {"repository": str(main), "path": str(path), "folder": str(path / inside), "base": head, "review": True}


def changes(repo: str, base: str, head: str, *, path: str | None = None, context: int | None = None) -> list[shapes.DiffFile]:
    args = ("-c", f"core.bigFileThreshold={MAX_ARTIFACT_BYTES}", "diff", "--no-ext-diff", "--no-textconv",
            "--no-color", "-M", base, head)
    names = iter(git(repo, *args, "--name-status", "-z").decode("utf8", "replace").split("\0"))
    counts = iter(git(repo, *args, "--numstat", "-z").split(b"\0"))
    files = []
    for status in names:
        if not status:
            break
        old = next(names) if status.startswith("R") else None
        name = next(names)
        plus, minus, _ = next(counts).split(b"\t", 2)
        if old:
            next(counts)
            next(counts)
        if not safe(name) or (old and not safe(old)) or (path and path not in (old, name)):
            continue
        binary = plus == b"-"
        change = {"A": "added", "D": "deleted", "R": "renamed"}.get(status[0], "changed")
        files.append(shapes.DiffFile(path=name, old_path=old, change=change, binary=binary,
                                     added=0 if binary else int(plus), removed=0 if binary else int(minus)))
    if context is None:
        return files
    budget = 2_000_000 if path else 500_000
    for file in files:
        if file.binary or not (file.added or file.removed):
            continue
        if budget <= 0 or file.added + file.removed > (20000 if path else 2000):
            file.cut = True
            continue
        patch = git(repo, *args, f"-U{context}", "--", *filter(None, (file.old_path, file.path)))
        if len(patch) > budget:
            file.cut = True
            continue
        budget -= len(patch)
        _hunks(file, patch)
    return files


def _hunks(file: shapes.DiffFile, patch: bytes) -> None:
    old = new = 0
    for line in patch.decode("utf8", "replace").split("\n"):
        line = line.removesuffix("\r")
        if match := re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)", line):
            old, new = map(int, match.groups())
            file.hunks.append(shapes.DiffHunk(head=line, lines=[]))
        elif file.hunks and line and line[0] in " +-":
            kind = {" ": "same", "+": "add", "-": "del"}[line[0]]
            file.hunks[-1].lines.append(shapes.DiffLine(kind=kind, old=None if kind == "add" else old,
                                                        new=None if kind == "del" else new, text=line[1:]))
            old += kind != "add"
            new += kind != "del"


def blob(repo: str, head: str, name: str) -> bytes:
    if safe(name):
        entry = git(repo, "ls-tree", "-l", "-z", head, "--", name)
        if entry.startswith(b"100"):
            _, _, oid, size = entry.partition(b"\t")[0].split()
            if int(size) <= MAX_ARTIFACT_BYTES:
                return git(repo, "cat-file", "blob", oid.decode())
    raise LookupError("この版にファイルがありません")


def author(data: dict[str, Any], name: str, line: int, quote: str) -> str | None:
    repo, head = data["repository"], data["head"]
    try:
        lines = blob(repo, head, name).decode().splitlines()
    except (LookupError, UnicodeError):
        return None
    if quote:
        wanted = [s.strip() for s in quote.splitlines()]
        indexes = [i + 1 for i, text in enumerate(lines) if text.strip() == wanted[0]
                   and [s.strip() for s in lines[i:i + len(wanted)]] == wanted]
        if not indexes:
            return None
        line = min(indexes, key=lambda i: abs(i - line))
    if not 1 <= line <= len(lines):
        return None
    info = git(repo, "blame", "--porcelain", "-L", f"{line},{line}", head, "--", name)
    return info.split(b" ", 1)[0].decode()
