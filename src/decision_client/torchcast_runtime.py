"""Locate, share and start the local Torchcast runtime (loopback HTTP, Bearer key, ``/health``).

One model per user: whoever serves the model holds ``<state>/torchcast/serve.lock``
(an OS file lock, released by the kernel when the process dies) and publishes
``runtime.json`` (``owner`` is ``standalone`` here or ``aoitalk`` when 41 serves it).
Every other process, 41 included, adopts that runtime instead of loading a second copy.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from . import http
from .config import Settings, read_key
from .types import TORCHCAST_MODEL

_LOOPBACK = re.compile(r"http://127\.0\.0\.1:\d{1,5}\Z")
_KEY = re.compile(r"[A-Za-z0-9_\-]{32,128}\Z")
KEY_FILE = "runtime.key"
SETUP_FILE = "setup.json"
LOCK_FILE = "serve.lock"


@dataclass(frozen=True)
class Runtime:
    url: str
    key: str
    owner: str = "standalone"
    pid: int = 0


def runtime_dir(settings: Settings) -> Path:
    return settings.state_dir / "torchcast"


def descriptor_path(settings: Settings) -> Path:
    return runtime_dir(settings) / "runtime.json"


def read_descriptor(settings: Settings, env: Mapping[str, str] | None = None) -> Runtime | None:
    env = os.environ if env is None else env
    try:
        raw = json.loads(descriptor_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    url = settings.torchcast_url or str(raw.get("url") or "")
    if not _LOOPBACK.match(url):
        return None
    key = read_key(env, "AOITALK_TORCHCAST_KEY")
    key_file = raw.get("key_file")
    if not key and isinstance(key_file, str) and key_file:
        path = Path(key_file)
        path = path if path.is_absolute() else runtime_dir(settings) / path
        try:
            key = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            key = ""
    if not _KEY.match(key):
        return None
    pid = raw.get("pid")
    return Runtime(url, key, str(raw.get("owner") or "standalone"), pid if type(pid) is int else 0)


def is_running(runtime: Runtime, *, timeout: float = 2.0) -> bool:
    """``/health`` says ok for the pinned model. Never raises."""
    try:
        response = http.request(
            "GET",
            runtime.url + "/health",
            headers={"Authorization": "Bearer " + runtime.key},
            timeout=timeout,
            max_bytes=16_384,
        )
        data: Any = json.loads(response.body)
    except (http.HttpError, ValueError):
        return False
    return response.status == 200 and isinstance(data, dict) and data.get("status") == "ok" and data.get("model") == TORCHCAST_MODEL


def locate(settings: Settings, env: Mapping[str, str] | None = None) -> Runtime | None:
    runtime = read_descriptor(settings, env)
    return runtime if runtime is not None and is_running(runtime) else None


# -- exclusive ownership --------------------------------------------------------------


class ServeLock:
    """Non-blocking exclusive lock on ``serve.lock``. Held for the life of the serving process."""

    def __init__(self, directory: Path) -> None:
        self.path = Path(directory) / LOCK_FILE
        self._handle: Any = None

    def acquire(self) -> bool:
        if self._handle is not None:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")
        except OSError:
            return False
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()

    def __enter__(self) -> "ServeLock":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def served_by_someone(settings: Settings) -> bool:
    """True while any process (standalone or 41) owns the model."""
    lock = ServeLock(runtime_dir(settings))
    if lock.acquire():
        lock.release()
        return False
    return True


def publish(settings: Settings, *, url: str, key: str, owner: str, pid: int, status: str = "running") -> None:
    """Write the key (owner-readable file) and the descriptor atomically. The key is never logged."""
    directory = runtime_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    key_path = directory / KEY_FILE
    _atomic(key_path, key + "\n")
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    body = {
        "contract": 1, "url": url, "key_file": KEY_FILE, "pid": pid,
        "model": TORCHCAST_MODEL, "owner": owner, "status": status,
    }
    _atomic(descriptor_path(settings), json.dumps(body, separators=(",", ":")))


def withdraw(settings: Settings, *, pid: int) -> None:
    """Remove the descriptor only when it still names this process."""
    path = descriptor_path(settings)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("pid") == pid:
            path.unlink()
            (runtime_dir(settings) / KEY_FILE).unlink()
    except (OSError, ValueError):
        pass


def _atomic(path: Path, text: str) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


# -- setup record and autostart -------------------------------------------------------


def read_setup(settings: Settings) -> dict[str, str] | None:
    """``setup`` recorded where the verified model and its interpreter are."""
    try:
        raw = json.loads((runtime_dir(settings) / SETUP_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    model_dir, python = raw.get("model_dir"), raw.get("python")
    if not isinstance(model_dir, str) or not isinstance(python, str):
        return None
    if not Path(model_dir).is_dir() or not Path(python).is_file():
        return None
    return {"model_dir": model_dir, "python": python}


def spawn_server(settings: Settings, setup: Mapping[str, str], *, idle_exit_s: float = 1800.0) -> int:
    """Start the detached serving process. It takes the lock itself; a loser exits before loading."""
    directory = runtime_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    package = Path(__file__).resolve().parent
    env = {
        name: value for name, value in os.environ.items()
        if not re.search("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", name, re.I)
    }
    env.update(
        PYTHONPATH=str(package.parent), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
        AOITALK_DECISION_STATE_DIR=str(settings.state_dir),
    )
    arguments = [
        setup["python"], "-u", "-m", f"{package.name}.torchcast_serve",
        "--model-dir", setup["model_dir"], "--idle-exit-s", str(idle_exit_s),
    ]
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    with open(directory / "serve.log", "ab") as log:
        process = subprocess.Popen(
            arguments, cwd=str(directory), env=env, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, creationflags=flags, start_new_session=os.name != "nt",
        )
    return process.pid


def ensure_running(settings: Settings, env: Mapping[str, str] | None = None, *, deadline_s: float) -> Runtime | None:
    """Return the shared runtime, starting it once if nobody serves the model.

    Never waits past ``deadline_s`` (the caller's own budget): a cold start keeps
    loading in the background and a later call finds it.
    """
    stop = time.monotonic() + max(0.0, min(deadline_s, settings.torchcast_startup_timeout_s))
    if not served_by_someone(settings):
        setup = read_setup(settings)
        if setup is None:
            return None  # never set up on this machine: nothing to start
        try:
            spawn_server(settings, setup)
        except OSError:
            return None
    while True:
        runtime = locate(settings, env)
        if runtime is not None:
            return runtime
        if time.monotonic() + 0.5 >= stop:
            return None
        time.sleep(0.5)


def python_executable() -> str:
    return sys.executable
