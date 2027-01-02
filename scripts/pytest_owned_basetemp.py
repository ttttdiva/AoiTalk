"""Run pytest with a new, repository-owned basetemp reserved before plugins load.

Usage: python scripts/pytest_owned_basetemp.py --basetemp ABSOLUTE_PATH -- [pytest arguments]
The parent must already exist and end in a task-owned ``tmp`` directory.
"""
import os
from pathlib import Path
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
SESSION_MODULE = "_aoitalk_owned_pytest_session"
#: pytest-xdist workers run in their own processes without SESSION_MODULE; they find the reserved session here
#: ("<path>|<st_dev>|<st_ino>") and accept only their own child directory of it (tests/conftest.py).
SESSION_ENV = "AOITALK_OWNED_PYTEST_SESSION"


def safe_components(path):
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            return False
    return True


def valid_owned_path(path):
    if not path.is_absolute() or ".." in path.parts:
        return False
    try:
        parts = path.relative_to(ROOT / ".runtime").parts
        task_parts = parts[1:-2] if parts and parts[0] == "owned" else parts[:-2]
        valid = (len(parts) == 3 and parts[0] != "owned" or
                 len(parts) >= 4 and parts[0] == "owned")
        return (valid and parts[-2] == "tmp" and bool(task_parts)
                and not any(part.casefold() in {"data", "config", "cache", "owned"}
                            for part in task_parts)
                and safe_components(path) and path.resolve() == path)
    except (OSError, ValueError, IndexError):
        return False


def reserve(path):
    if not valid_owned_path(path) or not path.parent.is_dir():
        raise ValueError("basetemp must be an absolute, link-free owned tmp child")
    try:
        path.mkdir()
    except FileExistsError as exc:
        raise ValueError("basetemp already exists") from exc
    if not valid_owned_path(path):
        raise ValueError("basetemp changed during reservation")
    info = path.stat()
    return info.st_dev, info.st_ino


def session_valid():
    try:
        info = session_path.stat()
        return (valid_owned_path(session_path) and
                (info.st_dev, info.st_ino) == session_identity)
    except (OSError, NameError):
        return False


def main(argv):
    if len(argv) < 3 or argv[0] != "--basetemp" or argv[2] != "--":
        raise ValueError("expected --basetemp ABSOLUTE_PATH -- [pytest arguments]")
    if any(arg == "--basetemp" or arg.startswith("--basetemp=") for arg in argv[3:]):
        raise ValueError("pass basetemp only to the launcher")
    global session_path, session_identity
    session_path = Path(argv[1])
    session_identity = reserve(session_path)
    sys.modules[SESSION_MODULE] = sys.modules[__name__]

    # Import and install before pytest loads command-line or entry-point plugins.
    import pytest
    from _pytest.tmpdir import TempPathFactory

    original = TempPathFactory.getbasetemp

    def reserved_basetemp(factory):
        if (factory._given_basetemp is None or
                Path(os.path.abspath(factory._given_basetemp)) != session_path or
                not session_valid()):
            raise RuntimeError("owned pytest basetemp identity changed")
        factory._basetemp = session_path
        return original(factory)

    TempPathFactory.getbasetemp = reserved_basetemp
    previous_env = os.environ.get(SESSION_ENV)
    os.environ[SESSION_ENV] = f"{session_path}|{session_identity[0]}|{session_identity[1]}"
    try:
        return pytest.main([*argv[3:], "--basetemp", str(session_path)])
    finally:
        TempPathFactory.getbasetemp = original
        sys.modules.pop(SESSION_MODULE, None)
        if previous_env is None:
            os.environ.pop(SESSION_ENV, None)
        else:
            os.environ[SESSION_ENV] = previous_env


class WorkerSession:
    """The owned session as seen by one pytest-xdist worker: its basetemp is a direct child of the reserved path."""

    def __init__(self, worker_path, parent_path, parent_identity):
        self.parent_path = Path(parent_path)
        self.parent_identity = tuple(parent_identity)
        self.session_path = Path(worker_path).resolve()
        if self.session_path.parent != self.parent_path or not self._parent_valid():
            raise RuntimeError("owned pytest basetemp identity changed")
        info = self.session_path.stat()
        self.session_identity = (info.st_dev, info.st_ino)

    def _parent_valid(self):
        try:
            info = self.parent_path.stat()
            return valid_owned_path(self.parent_path) and (info.st_dev, info.st_ino) == self.parent_identity
        except OSError:
            return False

    def session_valid(self):
        try:
            info = self.session_path.stat()
            return (self._parent_valid() and safe_components(self.session_path)
                    and (info.st_dev, info.st_ino) == self.session_identity)
        except OSError:
            return False

    @staticmethod
    def safe_components(path):
        return safe_components(path)


def worker_session(config, basetemp):
    """The owned session of an xdist worker started by this launcher, else None."""
    raw = os.environ.get(SESSION_ENV)
    if not raw or not hasattr(config, "workerinput"):
        return None
    path, dev, ino = raw.rsplit("|", 2)
    return WorkerSession(basetemp, Path(path), (int(dev), int(ino)))


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (ValueError, OSError) as exc:
        print(f"owned pytest preflight: {exc}", file=sys.stderr)
        raise SystemExit(2)
