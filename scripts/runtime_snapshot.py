"""Take one Git commit for an entire restart or Web deployment (stdlib bootstrap)."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import time


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.longpaths=true", *args], cwd=root,
        env={k: v for k, v in os.environ.items() if k.upper() not in {
            "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"
        }},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
        check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.strip()


def main_revision(home: Path) -> str:
    return _git(home, "rev-parse", "--verify", "refs/heads/main^{commit}")


def _directory(home: Path, *parts: str) -> Path:
    folder = home
    for part in parts:
        folder /= part
        if folder.resolve() != folder or folder.is_junction() or folder.is_symlink():
            raise ValueError(f"実行用ディレクトリがリンクです。{folder}")
        folder.mkdir(exist_ok=True)
    return folder


@contextmanager
def _file_lock(home: Path, name: str, *, blocking: bool = True):
    path = _directory(home, "cache", "native-runtime") / name
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    if not blocking:
                        raise BlockingIOError(name) from exc
                    time.sleep(0.25)
        else:
            import fcntl

            flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle, flags)
        yield


@contextmanager
def operation(home: Path):
    """Queue operators across build, switch, readiness, rollback and cleanup.

    Separate from the short launch gate: the launcher has to run while we wait.
    """
    with _file_lock(home, "operation.lock"):
        yield


@contextmanager
def build_lock(home: Path, *, blocking: bool = True):
    """Serialize background builds without ever blocking a restart."""
    with _file_lock(home, "build.lock", blocking=blocking):
        yield


@contextmanager
def restart_lock(home: Path):
    """Serialize restarts through verification. The launcher also needs switch.lock."""
    with _file_lock(home, "restart.lock"):
        yield


def _path(home: Path, revision: str) -> Path:
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("起動ソースのコミットが不正です。")
    source = home / ".local" / "runtime" / revision
    if source.resolve() != source:
        raise ValueError("起動ソースにリンクは使えません。")
    return source


def _owned(source: Path) -> bool:
    return (source / ".git").is_file() and (source.parent / (source.name + ".owned")).is_file()


def snapshot(home: Path, revision: str) -> Path:
    source = _path(home, revision)
    _directory(home, ".local", "runtime")
    if not source.exists():
        _git(home, "worktree", "add", "--detach", "--quiet", str(source), revision)
        (source.parent / (revision + ".owned")).touch()
    if (not _owned(source) or _git(source, "rev-parse", "HEAD") != revision
            or _git(source, "status", "--porcelain", "--untracked-files=normal")):
        raise ValueError(f"固定したソースを確認できません。{source}")
    return source


def _source_of(home: Path, generation: str) -> Path:
    if not isinstance(generation, str) or not re.fullmatch("[0-9a-f]{64}", generation):
        raise ValueError("実行世代が不正です。")
    manifest = home / "cache/native-runtime/generations" / generation / "manifest.json"
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != generation:
        raise ValueError("世代のマニフェストが一致しません。")
    return _path(home, json.loads(raw)["revision"])


def selected_source(home: Path) -> Path:
    current = json.loads((home / "cache/native-runtime/current.json").read_bytes())
    source = _source_of(home, current["current"])
    if not (source / "main.py").is_file():
        raise FileNotFoundError(source / "main.py")
    return source


def dependencies(home: Path, source: Path, app: str) -> Path:
    """Share an installation only between commits with identical pnpm inputs."""
    root = source / "apps" / app
    inputs = [*root.glob("pnpm-*.yaml"), root / "package.json"]
    local = root / "src/features/local-tts/package.json"
    if local.exists():
        inputs.append(local)
    key = hashlib.sha256()
    for path in sorted(inputs):
        key.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
    cache = _directory(home, "cache", "runtime-node", app, key.hexdigest()[:24])
    done = cache / ".installed"
    if not done.exists():
        from scripts.build_native_runtime import _child_environment

        for path in inputs:
            destination = cache / path.relative_to(root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
        work = _directory(home, "temp", "runtime-node")
        env = _child_environment(work, home / "target", {"profile": "personal", "branding": {}})
        env.pop("NODE_ENV", None)
        subprocess.run(
            ["pnpm.cmd" if os.name == "nt" else "pnpm", "install", "--frozen-lockfile",
             "--prefer-offline", "--ignore-scripts"], cwd=cache, env=env, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.DEVNULL, stdout=sys.stderr,
        )
        done.touch()
    for package in inputs:
        if package.name != "package.json":
            continue
        link = package.parent / "node_modules"
        target = cache / link.relative_to(root)
        if not target.exists() and package == local:
            continue
        if not os.path.lexists(link):
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)
        if not target.is_dir() or link.resolve() != target:
            raise ValueError(f"固定した依存先を確認できません。{link}")
    return cache / "node_modules"


@contextmanager
def _exclusive(marker: Path):
    if os.name == "nt":
        import _winapi

        handle = _winapi.CreateFile(str(marker), 0x80000000, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        try:
            yield
        finally:
            _winapi.CloseHandle(handle)
    else:
        import fcntl

        with marker.open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def collect(home: Path) -> None:
    """Only retire our own clean, detached copies. Never prune other worktrees."""
    folder = home / ".local/runtime"
    if not folder.exists():
        return
    pointer = home / "cache/native-runtime/current.json"
    selected = json.loads(pointer.read_bytes()) if pointer.exists() else {}
    keep = {_source_of(home, name) for name in selected.values() if name}
    for marker in folder.glob("*.owned"):
        source = _path(home, marker.stem)
        if source in keep or not _owned(source):
            continue
        if (_git(source, "rev-parse", "--abbrev-ref", "HEAD") != "HEAD"
                or _git(source, "rev-parse", "HEAD") != source.name
                or _git(source, "status", "--porcelain")):
            continue
        try:
            with _exclusive(marker):
                for app in ("web", "web/src/features/local-tts", "browser"):
                    link = source / "apps" / app / "node_modules"
                    if link.is_junction():
                        link.rmdir()
                    elif link.is_symlink():
                        link.unlink()
                _git(home, "worktree", "remove", str(source))
        except (PermissionError, BlockingIOError):
            continue
        source.with_suffix(".failed").unlink(missing_ok=True)
        marker.unlink()


def run(script: str, *, selected: bool = False, lock: bool = True) -> int:
    """Do not import the moving checkout's application or builder, even lazily."""
    home = Path(script).resolve().parents[1]
    from contextlib import nullcontext

    guard = operation(home) if lock else nullcontext()
    with guard:
        try:
            source = selected_source(home) if selected else snapshot(home, main_revision(home))
            sys.path[:] = [str(source), *(p for p in sys.path if p and Path(p) not in (home, home / "scripts"))]
            entry = source / "scripts" / Path(script).name
            return runpy.run_path(str(entry))["main"]() or 0
        finally:
            try:
                paths = sys.modules.get("src.runtime_paths")
                if paths:
                    paths.release_source()
                if lock:
                    collect(home)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                print(f"実行コピーの回収を保留しました。{exc}", file=sys.stderr)
