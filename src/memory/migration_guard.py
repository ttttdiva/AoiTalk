"""Keep worktree checkouts from migrating the shared AoiTalk database.

A linked git worktree (``.runtime/worktrees/<task>``, ``.worktrees/<task>`` or any
other location ``git worktree add`` was given) finds the main checkout's ``.env``
through ``load_dotenv()``'s walk up the directory tree and would otherwise upgrade
or downgrade the database the running AoiTalk uses.  Two layers prevent that:

* Alembic reads only the checkout's own ``.env``, never ancestors.
  The guard also recognizes independent clones in repository-owned temp/
* ``refuse_shared_database_from_worktree`` refuses a migration whose target is
  the database named by the main checkout's ``.env`` -- also when it was reached
  by another route (an explicit URL, an environment variable).

It is refused unless the run targets another database, an isolated
``POSTGRES_SCHEMA``, or is explicitly allowed.  The main checkout and a pinned
runtime release are not worktrees and are not affected.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ALLOW_ENV = "AOITALK_ALLOW_WORKTREE_MIGRATION"
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _target(host: object, port: object, database: object) -> tuple[str, str, str]:
    host = str(host or "localhost").lower()
    return ("localhost" if host in _LOOPBACK else host, str(port or 5432), str(database or ""))


def _linked_worktree_main_root(code_root: Path) -> Path | None:
    """Main checkout of a linked git worktree, read from git's own metadata.

    In a linked worktree ``.git`` is a file (``gitdir: <main>/.git/worktrees/<name>``)
    and that directory's ``commondir`` points back to the main ``.git``.  A main
    checkout has a ``.git`` directory; a submodule's ``.git`` file has no
    ``commondir``.  Neither is a linked worktree.  No ``git`` process is started.
    """
    marker = code_root / ".git"
    try:
        if not marker.is_file():
            return None
        pointer = next(
            (line for line in marker.read_text(encoding="utf-8").splitlines() if line.startswith("gitdir:")),
            "",
        )
        raw = pointer.partition(":")[2].strip()
        if not raw:
            return None
        git_dir = Path(raw)
        git_dir = (git_dir if git_dir.is_absolute() else code_root / git_dir).resolve()
        common = (git_dir / (git_dir / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except (OSError, ValueError):
        return None
    # A bare or relocated common dir has no main checkout whose .env could be found.
    return common.parent if common.name == ".git" else None


def _marked_worktree_main_root(code_root: Path) -> Path | None:
    """Main checkout implied by the repository's worktree directory conventions."""
    parts = code_root.parts
    folded = [part.casefold() for part in parts]
    for index, name in enumerate(folded):
        if name == ".worktrees" or (
            name == ".runtime" and index + 1 < len(folded) and folded[index + 1] == "worktrees"
        ):
            return Path(*parts[:index]) if index else None
    return None


def _parent_of_isolated_checkout(code_root: Path) -> Path | None:
    """An independent clone under an AoiTalk temp root has its own .git directory.

    A source snapshot can also have no Git metadata. Identify its owning
    checkout by the ancestors, without treating an unrelated system Temp
    directory or the installed runtime release as a project sandbox.
    """
    for parent in code_root.parents:
        # Do not classify arbitrary subfolders of a nested repository
        # (e.g. tests' synthetic checkouts) as additional project roots.
        if (parent / ".git").exists():
            break
        if parent.name.casefold() != "temp":
            continue
        owner = parent.parent
        if (owner / ".git").exists() and (owner / ".env").is_file():
            return owner
    return None


def main_checkout_root_of_worktree(code_root: Path) -> Path | None:
    """The main checkout whose ``.env`` a worktree at ``code_root`` could pick up.

    ``None`` means ``code_root`` is not a worktree of another checkout: the main
    checkout itself, a runtime release snapshot, or a source tree outside git.
    """
    resolved = Path(code_root).resolve()
    root = (
        _linked_worktree_main_root(resolved)
        or _marked_worktree_main_root(resolved)
        or _parent_of_isolated_checkout(resolved)
    )
    return None if root is None or root == resolved else root


def inherits_shared_dotenv(code_root: Path, environ: Mapping[str, str] = os.environ) -> bool:
    """Whether ``load_dotenv()`` may keep walking up from ``code_root``.

    True for the main checkout (its behavior is unchanged) and for a worktree run
    with ``ALLOW_ENV=1``.  A worktree otherwise reads only its own ``.env``.
    """
    return main_checkout_root_of_worktree(code_root) is None or environ.get(ALLOW_ENV) == "1"


def refuse_shared_database_from_worktree(
    code_root: Path,
    database_url: str | None,
    schema: str | None,
    environ: Mapping[str, str] = os.environ,
) -> None:
    if environ.get(ALLOW_ENV) == "1" or not database_url:
        return
    if schema and schema.casefold() != "public":
        return
    main_root = main_checkout_root_of_worktree(code_root)
    if main_root is None:
        return
    shared = dotenv_values(main_root / ".env")
    if not shared.get("POSTGRES_DB"):
        return
    url = make_url(database_url)
    if _target(url.host, url.port, url.database) == _target(
        shared.get("POSTGRES_HOST"), shared.get("POSTGRES_PORT"), shared.get("POSTGRES_DB")
    ):
        raise RuntimeError(
            f"{code_root} は worktree です。本体の .env の DB（稼働中の AoiTalk）への migration は拒否します。"
            f" 別の DB か POSTGRES_SCHEMA を指定してください（意図して行うときだけ {ALLOW_ENV}=1）。"
        )
