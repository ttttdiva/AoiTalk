"""Entry of the Windows backend launcher (``start_aoitalk_native.ps1`` runs it).

The launch itself (58/85 backup start gate, lease and 65 second grace,
environment cleanup, the two public profile selectors from ``.env``, the
generation selection lock, ``main.py`` spawn and wait) is the Rust binary
``aoitalk-launcher`` in ``apps/supervisor``. This file checks that the venv
interpreter runs it and forwards the request. The launcher also verifies the
generation in Rust (``build_native_runtime.resolve_runtime`` against that
interpreter's ABI) without running Python before ``main.py``.

Python keeps only what ``scripts/restart_aoitalk.py`` uses in its own process:
``backup_start_gate`` (it holds the gate across a restart, with a timeout) and
``launch_environment`` (the environment of its native build). Keep them in
step with ``apps/supervisor/src/launcher/{gate,env}.rs``.

Do not import the application, open its database, build assets, or restart
services in this process.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).absolute().parents[1]))

from scripts import build_native_runtime as runtime, native_bins  # noqa: E402
from scripts.runtime_snapshot import selected_source  # noqa: E402
from src.runtime_paths import HOME_ROOT  # noqa: E402

GATE = "aoitalk-backup-start-gate"
LEASE = "aoitalk-backup-lease"
GRACE_SECONDS = 65
LEASE_LIMIT = 16 * 1024
RESELECT_LAUNCHER = 75  # apps/supervisor/src/launcher/mod.rs
OWNER = re.compile(r"[a-fA-F0-9-]{36}")


class LaunchError(Exception):
    """Fixed operator-safe message. Never include request content or secrets."""


def _plain(path: Path, *, directory: bool) -> Path:
    """Require every existing component of a boot input to be a physical path."""
    if not path.is_absolute() or ".." in path.parts:
        raise LaunchError("起動パスを確認できません。")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        expected = stat.S_ISDIR if directory or part != path else stat.S_ISREG
        if (
            not expected(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise LaunchError("起動領域内のリンクまたは不正なパスを拒否しました。")
    return path


def _gate_path(gateway: Path) -> Path:
    # Exactly the directory that 85's Invoke-AoiTalkBackupStartGate owns.
    path = _plain(gateway, directory=True)
    for name in ("runtime", "state", GATE):
        path /= name
        path.mkdir(exist_ok=True)
        _plain(path, directory=True)
    return path / "operation.lock"


def _open(path: Path, *, lock: bool):
    import win32file as win

    # The launcher holds an exclusive open across validation and spawn.
    # For the heartbeat, allow 58 to replace a complete JSON file atomically.
    handle = win.CreateFile(
        str(path),
        win.GENERIC_READ | win.GENERIC_WRITE if lock else win.GENERIC_READ,
        0
        if lock
        else win.FILE_SHARE_READ | win.FILE_SHARE_WRITE | win.FILE_SHARE_DELETE,
        None,
        win.OPEN_ALWAYS if lock else win.OPEN_EXISTING,
        win.FILE_ATTRIBUTE_NORMAL | win.FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    try:
        attributes = win.GetFileInformationByHandle(handle)[0]
        if attributes & (
            stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY
        ):
            raise LaunchError("起動ゲートに不正なファイルがあります。")
        return handle
    except BaseException:
        handle.Close()
        raise


def _active(raw: bytes, now: float) -> bool:
    lease = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(lease, dict):
        raise ValueError("lease")
    if (
        lease.get("schema_version") != 1
        or lease.get("service") != "at"
        or not OWNER.fullmatch(str(lease.get("owner", "")))
        or not OWNER.fullmatch(str(lease.get("generation", "")))
    ):
        return False
    heartbeat, expiry = lease.get("heartbeat_at"), lease.get("expires_at")
    if not all(
        type(v) in (int, float) and math.isfinite(v) for v in (heartbeat, expiry)
    ):
        raise ValueError("lease timestamp")
    return now < expiry <= now + GRACE_SECONDS and now - 60 <= heartbeat <= now + 5


def _read_lease(path: Path) -> bool:
    import pywintypes
    import win32file

    try:
        _plain(path.parent, directory=True)
        handle = _open(path, lock=False)
    except FileNotFoundError:
        return False
    except pywintypes.error as error:
        if error.winerror in (2, 3):  # file/path not found
            return False
        raise
    try:
        if not 0 < win32file.GetFileSize(handle) <= LEASE_LIMIT:
            raise ValueError("lease size")
        _, raw = win32file.ReadFile(handle, LEASE_LIMIT + 1)
        if len(raw) > LEASE_LIMIT:
            raise ValueError("lease size")
        return _active(raw, time.time())
    finally:
        handle.Close()


@contextmanager
def backup_start_gate(
    gateway: Path, *, timeout: float | None = None, clock=time
) -> Iterator[None]:
    """Same OS file barrier, heartbeat and stale-file grace as 85 and 58.

    A normal launcher may wait for the backup. A restart must be able to
    time out before reserving any shutdown, leaving the serving boot intact.
    """
    import pywintypes

    deadline = None if timeout is None else clock.monotonic() + timeout

    def pause(delay: float) -> None:
        if deadline is not None:
            left = deadline - clock.monotonic()
            if left <= 0:
                raise TimeoutError("起動ゲートの待機時間を超えました。")
            delay = min(delay, left)
        clock.sleep(delay)

    lock_path = _gate_path(gateway)
    request = lock_path.parent.parent / LEASE / "request.json"
    unreadable_since = None
    while True:
        try:
            lock = _open(lock_path, lock=True)
        except pywintypes.error as error:
            if error.winerror not in (32, 33):  # sharing/lock violation
                raise
            pause(0.1)
            continue
        try:
            try:
                blocked = _read_lease(request)
                unreadable_since = None
            except (
                OSError,
                pywintypes.error,
                ValueError,
                OverflowError,
                RecursionError,
            ):
                # Never discard a fresh lease just because its writer had it open.
                try:
                    blocked = (
                        time.time() - _plain(request, directory=False).stat().st_mtime
                        <= GRACE_SECONDS
                    )
                    unreadable_since = None
                except OSError:
                    if unreadable_since is None:
                        unreadable_since = time.monotonic()
                    blocked = time.monotonic() - unreadable_since < GRACE_SECONDS
            if not blocked:
                yield
                return
        finally:
            lock.Close()
        pause(0.25)


def launch_environment(
    root: Path, supplied: Mapping[str, str], backend: int, frontend: int
) -> dict[str, str]:
    if backend == frontend or not (1 <= backend <= 65535 and 1 <= frontend <= 65535):
        raise LaunchError("Gateway と Supervisor のポートが一致しません。")
    if supplied.get("AOITALK_PUBLIC_BASE_PATH") != "/at" or supplied.get(
        "AOITALK_NEXT_PORT"
    ) != str(frontend):
        raise LaunchError("Gateway の公開パスと Web 接続先を確認してください。")
    if not all(supplied.get(f"AOITALK_{name}") for name in runtime.WEB_ENV):
        raise LaunchError("ブラウザーの公開設定が揃っていません。")
    for selector in ("GATEWAY_AOITALK_ROOT", "GATEWAY_AOITALK_WORKING_DIRECTORY"):
        value = supplied.get(selector)
        if value and Path(value) != root:
            raise LaunchError("登録された別の配備先を上書きできません。")
    env = dict(supplied)
    # Match setup and main.py before accepting a generation. In particular,
    # never prepare personal assets for an Enterprise installation. No secret
    # from the application file enters the launcher's process environment.
    dotenv = root / ".env"
    if os.path.lexists(dotenv):
        from dotenv import dotenv_values

        values = dotenv_values(_plain(dotenv, directory=False), interpolate=False)
        for key in ("AOITALK_PROFILE", "AIVTUBER_ENV"):
            if key not in env and values.get(key) is not None:
                value = str(values[key])
                if "$" + "{" in value:
                    raise LaunchError("プロファイルには展開済みの値が必要です。")
                env[key] = value
    for key in (
        "AOITALK_NATIVE_LIBRARY",
        "AOITALK_NATIVE_STATIC_DIR",
        "AOITALK_NATIVE_GENERATION",
        "AOITALK_NATIVE_PROFILE",
        "AOITALK_NATIVE_WEB_ADDR",
        "AOITALK_UPSTREAM",
        "APP_STATIC_DIR",
        "APP_ADDR",
        "PYTHONPATH",
        "PYTHONHOME",
    ):
        env.pop(key, None)
    env.update(
        {
            "AOITALK_SUPERVISED_STARTUP": "true",
            "AOITALK_HEADLESS": "false",  # Preserve local audio in the unified Windows profile.
            "AOITALK_WEB_AUTO_OPEN": "false",
            "WEB_AUTO_OPEN": "false",
            "AOITALK_SKIP_CADDY": "true",
            "SKIP_CADDY": "true",
            "AOITALK_WEB_HOST": "127.0.0.1",
            "WEB_HOST": "127.0.0.1",
            "AOITALK_WEB_PORT": str(backend),
            "WEB_PORT": str(backend),
            "AOITALK_NEXT_HOST": "127.0.0.1",
            "NEXT_HOST": "127.0.0.1",
            "NEXT_PORT": str(frontend),
            "BASE_PATH": "/at",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return env


def _interpreter(root: Path) -> Path:
    candidate = _plain(root / "venv" / "Scripts" / "python.exe", directory=False)
    if candidate != Path(sys.executable):
        raise LaunchError("検証に使った Python と本番の Python が一致しません。")
    return candidate


def launcher_exe(root: Path, source: Path | None = None) -> Path:
    """The ``aoitalk-launcher.exe`` built from the selected sources of ``root``."""
    try:
        return native_bins.resolve(root, "aoitalk-launcher.exe", source=source)
    except native_bins.BinaryError as exc:
        raise LaunchError(str(exc)) from None


def _wait_for_child(process: subprocess.Popen) -> int:
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            # The backend/launcher shares this console and decides itself.
            continue


def launch(
    root: Path,
    supplied: Mapping[str, str],
    *,
    backend: int,
    frontend: int,
    verify_only: bool,
) -> int:
    """Run ``aoitalk-launcher`` in this console and return its exit code.

    A failed check exits 1 with one operator-safe line on stderr; a started
    backend's exit code (42 belongs to the supervisor) is returned as is.
    """
    if sys.platform != "win32":
        raise LaunchError("Windows Supervisor の Backend 子プロセスから起動してください。")
    python = Path(sys.executable) if verify_only else _interpreter(root)
    source = selected_source(root)
    while True:
        command = [
            str(launcher_exe(root, source)),
            "--root", str(root),
            "--revision", source.name,
            "--python", str(python),
            "--backend-port", str(backend),
            "--frontend-port", str(frontend),
            *(["--verify-only"] if verify_only else []),
        ]
        process = subprocess.Popen(
            command, cwd=str(root), env=dict(supplied), stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        code = _wait_for_child(process)
        if code != RESELECT_LAUNCHER:
            return code
        # An already queued wake may have crossed a switch at the backup gate.
        current = selected_source(root)
        if current == source:
            return code
        source = current


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-port", type=int, required=True)
    parser.add_argument("--frontend-port", type=int, required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    try:
        return launch(
            HOME_ROOT,
            os.environ,
            backend=args.backend_port,
            frontend=args.frontend_port,
            verify_only=args.verify_only,
        )
    except LaunchError as exc:
        print(f"起動前の照合に失敗しました。{exc}", file=sys.stderr)
    except Exception as exc:
        # In particular, never print environment values or the raw lease.
        print(f"起動を完了できませんでした。{type(exc).__name__}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
