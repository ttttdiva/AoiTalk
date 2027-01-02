"""A card's own checkout of a Git folder, so that cards of one repository can run at the same time."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any

_RESULTS_FOR = 30 * 24 * 3600  # Seconds. Long enough to look at what a finished card showed.


def _git(folder: str | Path, *arguments: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-C", str(folder), *arguments], capture_output=True, encoding="utf8", errors="replace",
                          timeout=300, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if check and done.returncode:
        raise RuntimeError((done.stderr or done.stdout or f"git {arguments[0]} failed").strip()[:500])
    return done.stdout.strip() if not done.returncode else ""


def repository(folder: str | Path) -> Path | None:
    """The top of the checkout this folder belongs to, if it has a commit to start from."""
    info = _git(folder, "rev-parse", "--show-toplevel", "HEAD", check=False)
    return Path(info.splitlines()[0]) if info else None


def _location(top: Path, common: Path) -> tuple[Path, Path]:
    # A part of a card starts from that card's own checkout, but is kept beside it and not inside.
    main = common.parent if common.name == ".git" else top
    if _git(main, "check-ignore", "temp/kanban-worktrees/x", check=False):
        base = main / "temp/kanban-worktrees"
    else:
        base = main / ".local/worktrees"
        exclude = common / "info/exclude"
        lines = exclude.read_text(encoding="utf8").splitlines() if exclude.exists() else []
        if "/.local/worktrees/" not in lines:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text("\n".join([*lines, "/.local/worktrees/"]) + "\n", encoding="utf8")
    return main, base


def review_source(folder: str | Path) -> tuple[Path, Path, Path] | None:
    """A missing or broken Git checkout must not be confused with an ordinary directory."""
    source = Path(folder).resolve(strict=True)
    ceilings = {Path(name).resolve() for name in os.getenv("GIT_CEILING_DIRECTORIES", "").split(os.pathsep) if name}
    for parent in (source, *source.parents):
        if (parent / ".git").exists() and (parent == source or parent not in ceilings):
            break
        if parent in ceilings:
            return None
    else:
        return None
    root, directory = _git(source, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir").splitlines()
    top = Path(root)
    inside = source.relative_to(top.resolve())
    if inside.parts and _git(top, "check-ignore", "--", inside.as_posix(), check=False):
        return None
    return top, Path(directory), inside


def _check_review(path: Path, main: Path) -> None:
    if (not path.name.startswith("review-") or path.resolve() != path or not (path / ".git").is_file()
            or path.parent not in (main / ".local/worktrees", main / "temp/kanban-worktrees")):
        raise RuntimeError("確認用の写しと作業フォルダが一致しません")
    common, admin, ref = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir",
                              "--absolute-git-dir", "--abbrev-ref", "HEAD").splitlines()
    if (ref != "HEAD" or Path(common) != Path(_git(main, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            or Path((Path(admin) / "gitdir").read_text(encoding="utf8").strip()) != path / ".git"):
        raise RuntimeError("確認用の写しの登録先が一致しません")


def create(folder: str, ident: str) -> dict[str, Any] | None:
    """Make the checkout, or find the one an interrupted start already made. None: Git does not hold this folder."""
    info = _git(folder, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", "HEAD", check=False)
    if not info:
        return None
    root, directory, head = info.splitlines()
    top, common = Path(root), Path(directory)
    inside = Path(folder).resolve().relative_to(top.resolve())
    if inside.parts and not _git(top, "rev-parse", "--verify", "--quiet", f"HEAD:{inside.as_posix()}", check=False):
        return None  # A folder Git ignores, or a new one: a checkout would come without it.
    branch = f"kanban/{ident}"
    main, base = _location(top, common)
    path = base / ident
    fresh = False
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        for left in path.parent.iterdir():
            _drop_empty(left)
        if path.exists():
            # An earlier end took it off Git's list while a program still had files in it open. Git makes none where something lies.
            from . import trash
            _unlink_junctions(path)
            trash.put([path], work=ident, command="作業場所の片付け")
        known = _git(top, "rev-parse", "--verify", branch, check=False)
        fresh = not known
        _git(top, "-c", "checkout.workers=4", "worktree", "add",
             *([str(path), branch] if known else ["-b", branch, str(path), head]))
    elif (admin := Path(_git(path, "rev-parse", "--absolute-git-dir"))).joinpath("locked").exists():
        # AoiTalk ended while Git was making it. Without an index not every file is there yet, and nobody has worked in it.
        if not (admin / "index").exists():
            (admin / "index.lock").unlink(missing_ok=True)
            _git(path, "reset", "--hard")
        _git(top, "worktree", "unlock", str(path))
    return {"repository": str(main), "from": _git(top, "branch", "--show-current"), "path": str(path), "folder": str(path / inside), "branch": branch,
            "base": head if fresh else _git(path, "merge-base", "HEAD", head)}


def refresh(tree: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    """What the others have finished since, for a member who comes back to a checkout of their own."""
    path, head = tree["path"], _git(card["path"], "rev-parse", "HEAD")
    if _git(path, "merge-base", head, "HEAD") != head:
        if _git(path, "status", "--porcelain"):
            return tree
        try:
            _git(path, "merge", "--no-edit", head)
        except RuntimeError:
            _git(path, "merge", "--abort", check=False)
            return tree
    return {**tree, "base": head}


def join(tree: dict[str, Any], card: dict[str, Any]) -> tuple[str, str]:
    """Bring a member's commits into the card's checkout. Otherwise who has something to do, "member" or "lead", and what."""
    path, into = tree["path"], card["path"]
    if left := _git(path, "status", "--porcelain"):
        return "member", ("自分の作業ツリーに、コミットしていない変更が残っています。要る物はコミットし、要らない物は消してください。"
                          f"\n{left[:1500]}")
    head = _git(path, "rev-parse", "HEAD")
    if _git(into, "merge-base", head, "HEAD") == head:
        return "", ""
    try:
        _git(into, "merge", "--no-edit", tree["branch"])
    except RuntimeError as exc:
        clash = _git(into, "diff", "--name-only", "--diff-filter=U", check=False)
        if not clash:
            return "lead", f"{tree['branch']} を合わせられません。作業ツリーの変更をコミットするか片付けて、今回の返事を終えてください。\n{exc}"
        _git(into, "merge", "--abort", check=False)
        return "member", (f"ほかの担当の変更とぶつかりました。自分の作業ツリーで git merge {card['branch']} をして直し、コミットしてください。"
                          f"\nぶつかったファイル:\n{clash}")
    return "", ""


def _drop_empty(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass  # It holds something, or a program still has it open.


def _unlink_junctions(path: Path) -> None:
    """Removing a checkout must never follow a link into a shared folder and empty it."""
    for current, folders, _files in os.walk(path):
        for name in list(folders):
            entry = Path(current) / name
            if entry.is_symlink() or entry.is_junction():
                folders.remove(name)
                os.rmdir(entry) if entry.is_junction() else entry.unlink()


def _keep_named(path: Path, report: str) -> str:
    """Copy what the report points to, and Git does not hold, out of the checkout. The report with the new places."""
    root = r"[\\/]+".join(map(re.escape, re.split(r"[\\/]+", str(path).rstrip("\\/"))))
    results, moved = path.parent / "results", {}
    for found in re.finditer(root + r"[\\/]([^`\"'<>|*?\r\n]{1,300})", report, re.IGNORECASE):
        inner = found[1]
        while inner and (inner[-1] in " ." or not (path / inner).exists()):
            inner = inner[:-1]
        source = path / inner
        # The rest of a name that is not there would leave the folder above it.
        if (not inner or re.match(r"[\w\\/-]|\.\w", found[1][len(inner):], re.ASCII)
                or not source.resolve().is_relative_to(path.resolve()) or _git(path, "ls-files", "--", inner, check=False)):
            continue
        moved[found[0][:len(found[0]) - len(found[1]) + len(inner)]] = source.relative_to(path)
    for source in sorted(set(moved.values()), key=lambda item: len(item.parts)):
        if (path / source).exists():  # Not already moved with the folder around it.
            (target := results / path.name / source).parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(path / source, target, dirs_exist_ok=True) if (path / source).is_dir() else shutil.copy2(path / source, target)
    for text in sorted(moved, key=len, reverse=True):
        report = report.replace(text, str(results / path.name / moved[text]))
    for old in results.iterdir() if results.is_dir() else ():
        if old.stat().st_mtime < time.time() - _RESULTS_FOR:
            shutil.rmtree(old, ignore_errors=True)
    return report


def _keep_ignored(path: Path) -> str | None:
    """Send what Git does not hold, and no build makes again, to the trash. What went wrong, if anything did."""
    from src.tools.os_operations.command_executor import keeps_deleted
    from . import trash

    if not keeps_deleted():
        return None
    ignored = [line[3:] for line in _git(path, "status", "--porcelain", "--ignored", "-z").split("\0") if line.startswith("!! ")]
    _, failed = trash.put([path / name for name in ignored if not trash.built(name)], work=path.name, command="作業場所の片付け")
    return failed[0] if failed else None


def finish(tree: dict[str, Any], report: str = "") -> tuple[str | None, str]:
    """Remove the checkout once nothing in it could be lost. Otherwise say where the work is. And the report,
    whose pictures and files outlive the checkout."""
    path, top = Path(tree["path"]), tree["repository"]
    if not (path / ".git").exists():
        return None, report
    if tree.get("review"):
        _check_review(path, Path(top))
        _unlink_junctions(path)
        _git(top, "worktree", "remove", "--force", "--force", str(path))
        return None, report
    # The checkout may stand elsewhere than its branch, which goes with it.
    heads = {_git(path, "rev-parse", "HEAD"), _git(top, "rev-parse", "--verify", "--quiet", f"refs/heads/{tree['branch']}", check=False)}
    changed = _git(path, "status", "--porcelain")
    merged = all(any(
        subprocess.run(["git", "-C", top, "merge-base", "--is-ancestor", head, target], timeout=60, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
        for target in (*filter(None, [tree.get("from")]), "HEAD", "origin/HEAD", "origin/main", "origin/master"))
        for head in heads - {tree["base"], ""})
    if changed or not merged:
        what = "未コミットの変更" if changed else "まだ取り込んでいないコミット"
        return f"{what}があるため、作業フォルダを残しています: {path}(ブランチ {tree['branch']})", report
    _unlink_junctions(path)
    report = _keep_named(path, report)
    if problem := _keep_ignored(path):
        return f"作業フォルダを残しています: {path}({problem})", report
    try:
        _git(top, "worktree", "remove", "--force", "--force", str(path))
    except RuntimeError:
        if (path / ".git").exists():
            raise
        # Only the empty folder is left: the worker that just finished still stands in it. The next card drops it.
        _git(top, "worktree", "prune")
        _drop_empty(path)
    _git(top, "branch", "-D", tree["branch"], check=False)
    return None, report


def same_path(path: Any) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def _names(output: str) -> set[str]:
    return {name for name in output.split("\0") if name}


def changed_files(repo: Path, cards: list[Any]) -> dict[str, set[str]]:
    """What each card holds outside the default branch: its commits, and what it has not committed yet."""
    from .app_repository_service import _default_branch

    target, found = _default_branch(repo), {}
    for card in cards:
        files: set[str] = set()
        if card.branch and target:
            names = ("diff", "--no-renames", "--name-only", "-z")
            # A squash or cherry-pick leaves the branch unmerged but the content equal.
            files = _names(_git(repo, *names, f"{target}...{card.branch}", "--", check=False)) & _names(
                _git(repo, *names, target, card.branch, "--", check=False))
        if card.path or not card.branch:
            path = card.path or repo
            files |= _names(_git(path, "diff", "--no-renames", "--name-only", "-z", "HEAD", "--", check=False))
            files |= _names(_git(path, "ls-files", "--others", "--exclude-standard", "-z", "--full-name", check=False))
        if files:
            found[card.id] = files
    return found
