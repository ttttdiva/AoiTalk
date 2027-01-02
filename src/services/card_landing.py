"""Bring a finished card's commits into the branch it started from, one card at a time, and make the screen live."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from typing import Any, Sequence

from src.runtime_paths import HOME_ROOT

from .card_worktree import _git, same_path

_ONE_AT_A_TIME = threading.Lock()


class NotLanded(ValueError):
    """Nothing changed outside the card's own checkout. The text says what to do about it."""


def _merge(path: str, other: str) -> None:
    try:
        _git(path, "merge", "--no-edit", other)
    except RuntimeError as exc:
        clash = _git(path, "diff", "--name-only", "--diff-filter=U", check=False)
        _git(path, "merge", "--abort", check=False)
        raise NotLanded(f"本線({other})の変更とぶつかりました。"
                        f"ぶつかったファイル:\n{clash or exc}") from exc


def _live_parts(files: list[str]) -> tuple[bool, bool]:
    """What these files need to be live in AoiTalk itself: the screen, and a restart."""
    from scripts import build_native_runtime as native

    web = [name for name in files if native.web_input(name)]
    built = {*native.SOURCE_FILES, *native.OPTIONAL_SOURCE_FILES}
    trees = ("src/", "alembic/", "scripts/", "plugins/",
             *(f"{tree}/" for tree in native.SOURCE_TREES))
    return bool(web), any(not native.web_input(name) and (name in built or name.startswith(trees)) for name in files)


def _other_backend() -> str:
    from scripts.build_native_runtime import OTHER_BACKEND

    return OTHER_BACKEND


def _show_screen(root: Path) -> str:
    done = subprocess.run([sys.executable, str(root / "scripts/deploy_web.py"), "deploy"], cwd=root, capture_output=True,
                          encoding="utf8", errors="replace", timeout=1200, stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[-1500:])
    return done.stdout.strip().splitlines()[-1]


def _drop_landed_copies(repository: str, head: str, copies: dict[Path, bytes]) -> None:
    """An open change in the repository that ``head`` already holds adds nothing, and Git would refuse the merge for it."""
    def bytes_of(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", repository, *args], capture_output=True, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    for name in filter(None, _git(repository, "diff", "--no-renames", "--name-only", "-z", "--diff-filter=M").split("\0")):
        base, landed = bytes_of("show", f"HEAD:{name}"), bytes_of("show", f"{head}:{name}")
        if base.returncode or landed.returncode or base.stdout == landed.stdout:
            continue
        path = Path(repository) / name
        original = path.read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            files = {part: Path(folder) / part for part in ("open", "base", "landed")}
            for part, data in (("open", original), ("base", base.stdout), ("landed", landed.stdout)):
                files[part].write_bytes(data.replace(b"\r\n", b"\n"))
            both = bytes_of("merge-file", "-p", *(str(file) for file in files.values()))
            if both.returncode == 0 and both.stdout == files["landed"].read_bytes():
                if path.read_bytes() == original:
                    _git(repository, "--literal-pathspecs", "checkout", "--", name)
                    copies[path] = original


def _fast_forward(repository: str, head: str) -> None:
    if _git(repository, "merge-base", head, "HEAD", check=False) == head:
        return
    copies: dict[Path, bytes] = {}
    try:
        _drop_landed_copies(repository, head, copies)
        _git(repository, "merge", "--ff-only", head)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        # Another path can still prevent the merge. Restore only untouched copies.
        if copies and _git(repository, "merge-base", head, "HEAD", check=False) != head:
            for file, original in copies.items():
                if not _git(repository, "--literal-pathspecs", "diff", "--name-only", "--", str(file)):
                    file.write_bytes(original)
        raise


def require_clean(path: str) -> None:
    if left := _git(path, "status", "--porcelain"):
        raise NotLanded(f"コミットしていない変更があります。\n{left[:1500]}")


_MADE_HERE = re.compile(r"commit|cherry-pick|revert|rebase(?! \((?:start|finish)\))|.*Merge made by")
_JOINED = re.compile(r"merge (kanban/\S+):")


def _made_here(tree: dict[str, Any]) -> set[str]:
    """The commits that came to be in this checkout and in the members' it joined, by Git's own record."""
    refs, made = ["HEAD", tree["branch"]], set()
    for ref in refs:
        for line in _git(tree["path"], "log", "-g", "--format=%H%x09%gs", ref, "--", check=False).splitlines():
            commit, _, how = line.partition("\t")
            if _MADE_HERE.match(how):
                made.add(commit)
            if (joined := _JOINED.match(how)) and joined[1] not in refs:
                refs.append(joined[1])
    return made


def _own_range(path: str, base: str, made: set[str], earlier: Sequence[str], before: str, head: str) -> tuple[str, str]:
    """From where to where this landing goes, with what the worker already brought in itself. The same commit twice
    where others' changes lie in between: then an undo would take theirs along."""
    holds = {base: 0}
    for n, line in enumerate(_git(path, "rev-list", "--topo-order", "--reverse", "--parents", f"{base}..{head}").splitlines()):
        commit, *parents = line.split()
        holds[commit] = 1 << n
        for parent in parents:
            holds[commit] |= holds.get(parent, 0)
    landed = 0
    for commit in earlier:
        landed |= holds.get(commit, 0)
    order = list(holds)[1:]
    mine = sum(1 << n for n, commit in enumerate(order) if commit in made) & ~landed
    if not mine & holds.get(before, 0):
        return before, head
    for end in reversed(order):
        if not mine & ~holds[end]:
            for start, held in holds.items():
                if held == holds[end] & ~mine:
                    return start, end
    return head, head


def land(tree: dict[str, Any], *, root: Path = HOME_ROOT, show_screen: Any = _show_screen,
         receipt: str | None = None, ready: Any = None, earlier: Sequence[str] = ()) -> dict[str, Any]:
    path, repository, target = tree["path"], tree["repository"], tree.get("from")
    if not target:
        raise NotLanded("このチャットを始めた時のブランチが分からないため、取り込み先を決められません。")
    require_clean(path)
    here = same_path(repository) == same_path(root)
    own, made = _git(path, "rev-parse", "HEAD"), _made_here(tree)
    with _ONE_AT_A_TIME:
        remote = bool(_git(path, "remote", "get-url", "origin", check=False)) and bool(
            _git(path, "ls-remote", "--heads", "origin", target))
        for attempt in (1, 2):
            if remote:
                _git(path, "fetch", "origin", f"+refs/heads/{target}:refs/remotes/origin/{target}")
            against = f"origin/{target}" if remote else target
            _merge(path, target)
            if remote:
                _merge(path, against)
            tip = head = _git(path, "rev-parse", "HEAD")
            before = _git(path, "rev-parse", against)
            # Write the exact range before push. After a lost reply the target
            # may already contain it, even with more commits on top.
            already = False
            if receipt:
                local = _git(path, "rev-parse", target)
                if local != before:
                    common = _git(path, "merge-base", before, local)
                    if common == before:
                        before = local
                    elif common != local:
                        raise NotLanded("取り込み先のローカルとリモートが分岐しています。先に両方の変更を合わせてください。")
                prior = _git(path, "rev-parse", "--verify", receipt, check=False)
                if prior and _git(path, "merge-base", prior, against, check=False) == prior:
                    before, tip = _git(path, "rev-parse", receipt + "-base"), prior
                    head = tip
                    already = True
                else:
                    already = own != tree["base"] and _git(path, "merge-base", own, against, check=False) == own
                    before, head = _own_range(path, tree["base"], made, earlier, before, head)
                    if already:
                        tip = head
                    _git(path, "update-ref", receipt + "-base", before)
                    _git(path, "update-ref", receipt, head)
            files = [name for name in _git(path, "diff", "--no-renames", "--name-only", "-z", before, head).split("\0") if name]
            # Landed before, but its screen may not be live yet.
            files = files or [name for name in _git(path, "diff", "--no-renames", "--name-only", "-z", tree["base"], "HEAD").split("\0") if name]
            web, restart = _live_parts(files) if here else (False, False)
            if ready:
                ready()
            if not remote or already:
                break
            try:
                _git(path, "push", "origin", f"{tip}:refs/heads/{target}")
                break
            except RuntimeError:
                if attempt == 2:
                    raise
        behind = ""
        if _git(repository, "branch", "--show-current") == target:
            try:
                _fast_forward(repository, tip)
            except RuntimeError as exc:  # Git refuses only where someone's open change touches the same file.
                if not remote:
                    raise NotLanded(f"元のリポジトリの、コミットしていない変更と重なるため、取り込めません。\n{exc}") from exc
                behind = str(exc)[-800:]
        elif not remote:
            _git(repository, "push", ".", f"{tip}:refs/heads/{target}")
        result = {"landed": True, "branch": target, "commit": head, "before": before, "pushed": remote}
        if behind:
            result["checkout"] = ("push は済みました。元のリポジトリは、コミットしていない変更と重なるため、まだ前のままです。"
                                  f"本番への反映は、その変更が片付いてから、もう一度 land すると行います。\n{behind}")
            return result
        if web and not restart:
            try:
                result["screen"] = f"本番の画面に反映しました({show_screen(root)[:12]})"
            except Exception as exc:
                # Something else landed before that the running AoiTalk does not have yet.
                restart = _other_backend() in str(exc)
                if not restart:
                    result["screen"] = f"取り込みは済みましたが、本番の画面に反映できませんでした。直してコミットし、もう一度 land してください。\n{exc}"
                    result["error"] = result["screen"]
        if restart:
            result["restart"] = True
    return result


async def settle(update):
    """Called by the existing restart monitor after its boot commit has been captured."""
    from datetime import datetime
    from sqlalchemy import select
    from src.memory.models import ChatMade, KanbanCard
    from .chats.engine import engine
    from .chats import made

    try:
        running = engine()
    except RuntimeError:
        return
    if running.board is not update.board:
        return
    server = running.server
    async with update.board.session() as db:
        pending = (await db.scalars(select(ChatMade).where(
            (ChatMade.undo_state == "undoing") | (ChatMade.landed["commits"].as_string().is_not(None) &
             ChatMade.landed["live"].as_string().is_(None) & ChatMade.landed["error"].as_string().is_(None))))).all()
    for row in pending:
        undoing = row.undo_state == "undoing"
        info = row.undo if undoing else row.landed
        if not info.get("commits"):
            if row.id not in made._running:
                await made._start(server, row.owner_id, row.id, info["redo"])
            continue
        commit = info["commits"][1]
        live = await update.live(commit)
        async with update.board.session() as db:
            item = await made._get(db, row.owner_id, row.id, lock=True)
            card = await db.scalar(select(KanbanCard).where(KanbanCard.chat_id == row.chat_id))
            wish = card.options.get("live", {})
            error = wish.get("error") if wish.get("commit") == commit else None
            if not live and not error:
                continue
            outcome = {**info, **({"live": datetime.utcnow().isoformat()} if live else {"error": error})}
            if undoing:
                item.undo = outcome
                item.undo_state = ("failed" if not live else None if info["redo"] else "undone")
            else:
                item.landed = outcome
            await made._save(server, db, row.owner_id, [item])
