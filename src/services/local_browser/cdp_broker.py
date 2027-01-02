"""Long-lived, per-user bridge from Edge CDP to Playwright clients.

The broker owns the only CDP connection to the user's existing Edge instance.
AoiTalk processes discover it through an authenticated LOCAL named pipe and
connect to a Playwright WebSocket bound only to IPv4 loopback. A failed or
stale attempt is deliberately fail-closed: callers never cause an implicit
second CDP attach.

This module is the only production component permitted to read Edge's
DevToolsActivePort or establish the direct Edge CDP connection.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
import multiprocessing.connection
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess
import sys
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit


_APP_DIRECTORY = "AoiTalk/browser-broker"
_CONTROL_FILE = "control.json"
_AUTHKEY_FILE = "control.authkey"
_STATE_FILE = "connection-state.json"
_CONTROL_PROTOCOL_VERSION = 1
_STATE_PROTOCOL_VERSION = 1
_MAX_TIMEOUT_SEC = 60.0
# Time limits of the one broker-owned connect attempt (_open_edge_runtime, run by
# EdgeBrokerCore._connect_once). The caller's wait (up to 60s) is shorter than an
# attempt on purpose: a caller that returns `connecting` leaves the attempt running and
# a later caller joins it instead of starting another one. An attempt itself always
# ends: every awaited stage has its own limit and fails with a code that names the
# stage, and the whole attempt is capped as a last resort. The failure then follows the
# usual backoff and retry-limit flow instead of leaving the phase at `connecting`.
# Launching Edge waits up to 30s (DedicatedEdge.timeout_sec); the dedicated profile
# shows no Edge consent prompt, so no stage waits on a person.
_CDP_TIMEOUT_MS = 30_000
# Playwright enforces _CDP_TIMEOUT_MS itself; this outer guard only covers it not firing.
_CDP_CONNECT_GRACE_SEC = 5.0
_DRIVER_START_TIMEOUT_SEC = 30.0
_BROWSER_VERSION_TIMEOUT_SEC = 10.0  # new_browser_cdp_session + Browser.getVersion
_BROWSER_BIND_TIMEOUT_SEC = 15.0
# Releasing a driver or CDP session is best effort and must not wait on a dead transport.
_DRIVER_STOP_TIMEOUT_SEC = 5.0
# Asking Edge to close itself (CDP Browser.close) is bounded separately: a wedged
# browser must not hold the switch for the whole stop grace.
_BROWSER_CLOSE_TIMEOUT_SEC = 5.0
# Launch 30 + driver 30 + connect 35 + version 10 + bind 15 = 120s at most when every
# stage runs to its own limit.
_CONNECT_ATTEMPT_TIMEOUT_SEC = 180.0
_BIND_TITLE = "AoiTalk dedicated Edge"
_PHASES = {"idle", "connecting", "ready", "failed"}
_SAFE_VERSION = re.compile(r"^[A-Za-z0-9 ._/-]{1,200}$")
_PIPE_SUFFIX = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_DEVTOOLS_PORT = re.compile(r"^[1-9][0-9]{0,4}$")
_DEVTOOLS_PATH = re.compile(r"^/devtools/browser/[A-Za-z0-9_-]{1,128}$")
_SAFE_ERROR_CODE = re.compile(r"^edge_broker_[a-z0-9_]{1,64}$")
_SAFE_UTC_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")


# Only fixed codes emitted by the broker may reach the optional diagnostics sink.
_DIAGNOSTIC_CODES = frozenset({
    "edge_broker_already_running", "edge_broker_browser_disconnected",
    "edge_broker_browser_bind_failed", "edge_broker_browser_version_failed",
    "edge_broker_browser_bind_timeout", "edge_broker_browser_version_timeout",
    "edge_broker_cdp_connect_failed", "edge_broker_cdp_connect_timeout",
    "edge_broker_cdp_endpoint_failed", "edge_broker_cdp_endpoint_invalid",
    "edge_broker_cdp_endpoint_unavailable", "edge_broker_connect_failed",
    "edge_broker_connect_timeout",
    "edge_broker_edge_launch_failed", "edge_broker_edge_not_found",
    "edge_broker_endpoint_validation_failed", "edge_broker_failed",
    "edge_broker_listener_failed", "edge_broker_playwright_driver_start_failed",
    "edge_broker_playwright_driver_start_timeout",
    "edge_broker_profile_dir_invalid", "edge_broker_profile_in_use",
    "edge_broker_profile_migration_failed", "edge_broker_restart_limit",
    "edge_broker_state_invalid", "edge_broker_storage_unavailable",
    "edge_broker_unavailable", "edge_broker_version_unavailable",
    "edge_broker_windows_required",
})
_DIAGNOSTIC_LIMIT = 16_384


def _enable_console_ctrl_c() -> bool:
    """Undo the new process group's inherited Ctrl+C ignore flag in the broker."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]
        kernel.SetConsoleCtrlHandler.restype = wintypes.BOOL
        return bool(kernel.SetConsoleCtrlHandler(None, False))
    except Exception:
        return False


def _own_console(message: str, *, startup: bool = False) -> None:
    """Write to an existing Windows console, independently of redirected stdio."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetConsoleWindow.argtypes = []
        kernel.GetConsoleWindow.restype = wintypes.HWND
        kernel.SetConsoleTitleW.argtypes = [wintypes.LPCWSTR]
        kernel.SetConsoleTitleW.restype = wintypes.BOOL
        if not kernel.GetConsoleWindow():
            return
        if startup:
            kernel.SetConsoleTitleW("AoiTalk - local browser CDP broker")
        with open("CONOUT$", "w", encoding="utf-8") as console:
            console.write(message + "\n")
    except Exception:
        pass


class _BrokerDiagnostics:
    """Best-effort, value-free transition messages with bounded disk/console output."""

    def __init__(self, directory: Path, console: Callable[..., None] | None = None) -> None:
        self.path = directory / "broker-diagnostics.log"
        self.console = console or _own_console
        self._last: tuple[str, str | None] | None = None

    def start(self) -> None:
        self._emit(f"AoiTalk local browser CDP broker | connection: dedicated Edge CDP / local named pipe and loopback WebSocket | log: {self.path}", startup=True)

    def transition(self, phase: str, code: str | None = None) -> None:
        if phase not in _PHASES:
            return
        safe_code = code if code in _DIAGNOSTIC_CODES else ("edge_broker_failed" if code else None)
        current = (phase, safe_code)
        if current == self._last:
            return
        self._last = current
        self._emit(f"state: {phase}" + (f" | error: {safe_code}" if safe_code else ""))

    def _emit(self, message: str, *, startup: bool = False) -> None:
        try:
            self.console(message, startup=startup)
        except Exception:
            pass
        try:
            data = (message + "\n").encode("utf-8")
            if len(data) > _DIAGNOSTIC_LIMIT:
                return
            if self.path.exists() and self.path.stat().st_size + len(data) > _DIAGNOSTIC_LIMIT:
                os.replace(self.path, self.path.with_suffix(".log.1"))
            with self.path.open("ab") as stream:
                stream.write(data)
        except Exception:
            pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EdgeBrokerError(RuntimeError):
    """An error with a fixed, non-secret public code."""

    def __init__(self, code: str, *, cdp_connected_success: bool | None = None) -> None:
        if not re.fullmatch(r"edge_broker_[a-z0-9_]{1,64}", code):
            code = "edge_broker_unavailable"
        super().__init__(code)
        self.code = code
        self.cdp_connected_success = cdp_connected_success


def _raise(code: str, *, cdp_connected_success: bool | None = None) -> None:
    raise EdgeBrokerError(code, cdp_connected_success=cdp_connected_success) from None


@dataclass(frozen=True)
class BrokerPaths:
    directory: Path
    control_file: Path
    authkey_file: Path
    state_file: Path


def _paths(local_app_data: str | os.PathLike[str] | None = None) -> BrokerPaths:
    root = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA")
    if not root:
        _raise("edge_broker_storage_unavailable")
    base = Path(root)
    if not base.is_absolute():
        _raise("edge_broker_storage_unavailable")
    directory = base / _APP_DIRECTORY
    return BrokerPaths(
        directory=directory,
        control_file=directory / _CONTROL_FILE,
        authkey_file=directory / _AUTHKEY_FILE,
        state_file=directory / _STATE_FILE,
    )


def broker_state_dir() -> Path:
    """Return the per-user broker directory without creating it."""
    return _paths().directory


def connection_state_path() -> Path:
    """Return the durable broker diagnostics path."""
    return _paths().state_file


def playwright_registry_dir() -> Path:
    """Return the protected Playwright server-registry subdirectory."""
    return broker_state_dir() / "playwright-registry"


def _user_pipe_suffix() -> str:
    # The pipe name is stable for this Windows user but contains no username.
    # USERDOMAIN/USERNAME are stripped by the launcher's sanitized
    # environment in some processes and present in others, which made the
    # broker and its clients compute different pipe names.  LOCALAPPDATA is
    # the one identity component every AoiTalk process keeps.
    identity = os.environ.get("LOCALAPPDATA", "")
    return hashlib.sha256(identity.casefold().encode("utf-8", "replace")).hexdigest()[:24]


def _pipe_address() -> str:
    return rf"\\.\pipe\LOCAL\AoiTalk.BrowserBroker.{_user_pipe_suffix()}"


def _validate_pipe_address(value: Any) -> str:
    """Accept only a local Windows named pipe; reject URLs and remote hosts."""
    if not isinstance(value, str) or len(value) > 240:
        _raise("edge_broker_invalid_endpoint")
    prefix = "\\\\.\\pipe\\LOCAL\\"
    if not value.casefold().startswith(prefix.casefold()):
        _raise("edge_broker_invalid_endpoint")
    suffix = value[len(prefix) :]
    if not _PIPE_SUFFIX.fullmatch(suffix):
        _raise("edge_broker_invalid_endpoint")
    # The control file lives in the user's own LocalAppData and the pipe is
    # authenticated with the per-user authkey, so a broker started by an
    # older build (different suffix derivation) stays reachable instead of
    # failing every client with invalid_endpoint until it is killed.
    if not re.fullmatch(r"AoiTalk\.BrowserBroker\.[0-9a-f]{24}", suffix, re.IGNORECASE):
        _raise("edge_broker_invalid_endpoint")
    return value


def _read_bounded(path: Path, limit: int) -> bytes:
    try:
        with path.open("rb") as stream:
            value = stream.read(limit + 1)
    except OSError:
        _raise("edge_broker_unavailable")
    if len(value) > limit:
        _raise("edge_broker_invalid_control")
    return value


def _read_control_config(local_app_data: str | os.PathLike[str] | None = None) -> tuple[str, bytes]:
    paths = _paths(local_app_data)
    raw = _read_bounded(paths.control_file, 2_048)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _raise("edge_broker_invalid_control")
    if not isinstance(payload, dict) or payload.get("version") != _CONTROL_PROTOCOL_VERSION:
        _raise("edge_broker_invalid_control")
    address = _validate_pipe_address(payload.get("pipe"))
    key = _read_bounded(paths.authkey_file, 64)
    if len(key) != 32:
        _raise("edge_broker_invalid_control")
    return address, key


def _write_bytes_exclusive(path: Path, value: bytes) -> bytes:
    try:
        with path.open("xb") as stream:
            stream.write(value)
        return value
    except FileExistsError:
        return _read_bounded(path, 64)
    except OSError:
        _raise("edge_broker_storage_unavailable")


def _load_or_create_authkey(paths: BrokerPaths) -> bytes:
    try:
        key = _read_bounded(paths.authkey_file, 64)
    except EdgeBrokerError as exc:
        if exc.code != "edge_broker_unavailable":
            raise
        key = _write_bytes_exclusive(paths.authkey_file, secrets.token_bytes(32))
    if len(key) != 32:
        _raise("edge_broker_invalid_control")
    return key


def _atomic_json_write(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
        with temporary.open("wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        _raise("edge_broker_storage_unavailable")


class BrokerState:
    """Persist broker phase and fixed diagnostics, scoped to the current user."""

    def __init__(self, path: Path, diagnostics: _BrokerDiagnostics | None = None) -> None:
        self.path = path
        self.diagnostics = diagnostics

    def read_diagnostics(self) -> dict[str, Any]:
        """Read bounded, value-free connection diagnostics from the state file."""
        if not self.path.exists():
            return {
                "phase": None,
                "error_code": None,
                "error_at_utc": None,
                "cdp_connected_success": None,
            }
        raw = _read_bounded(self.path, 1_024)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if (
            not isinstance(payload, dict)
            or payload.get("version") != _STATE_PROTOCOL_VERSION
            or payload.get("phase") not in _PHASES
        ):
            return {
                "phase": None,
                "error_code": None,
                "error_at_utc": None,
                "cdp_connected_success": None,
            }
        error_code = payload.get("error_code")
        if not isinstance(error_code, str) or not _SAFE_ERROR_CODE.fullmatch(error_code):
            error_code = None
        error_at_utc = payload.get("error_at_utc")
        if not isinstance(error_at_utc, str) or not _SAFE_UTC_TIMESTAMP.fullmatch(error_at_utc):
            error_at_utc = None
        cdp_success = payload.get("cdp_connected_success")
        if type(cdp_success) is not bool:
            cdp_success = None
        return {
            "phase": str(payload["phase"]),
            "error_code": error_code,
            "error_at_utc": error_at_utc,
            "cdp_connected_success": cdp_success,
        }

    def _read_phase(self) -> str | None:
        return self.read_diagnostics()["phase"]

    def write(
        self,
        phase: str,
        *,
        error_code: str | None = None,
        error_at_utc: str | None = None,
        cdp_connected_success: bool | None = False,
    ) -> None:
        if phase not in _PHASES:
            _raise("edge_broker_state_invalid")
        if error_code is not None and not _SAFE_ERROR_CODE.fullmatch(error_code):
            _raise("edge_broker_state_invalid")
        if error_at_utc is not None and not _SAFE_UTC_TIMESTAMP.fullmatch(error_at_utc):
            _raise("edge_broker_state_invalid")
        if cdp_connected_success is not None and type(cdp_connected_success) is not bool:
            _raise("edge_broker_state_invalid")
        _atomic_json_write(
            self.path,
            {
                "version": _STATE_PROTOCOL_VERSION,
                "phase": phase,
                "updated_at_utc": _utc_now(),
                "error_code": error_code,
                "error_at_utc": error_at_utc,
                "cdp_connected_success": cdp_connected_success,
            },
        )
        if self.diagnostics is not None:
            try:
                self.diagnostics.transition(phase, error_code)
            except Exception:
                pass

    def prepare_startup(self) -> str:
        """Begin a fresh dedicated-browser attempt and clear stale diagnostics."""
        self.write("idle", cdp_connected_success=False)
        return "idle"


@dataclass
class RuntimeHandle:
    driver: Any
    browser: Any
    endpoint: str
    browser_version: str
    visible: bool = False


_EDGE_VERSION_DIR = re.compile(r"^\d+\.\d+\.\d+\.\d+$")
_DEFAULT_EDGE_VERSION = "131.0.0.0"


def _strip_headless_from_user_agent(user_agent: str) -> str:
    return re.sub(r"Headless", "", user_agent, flags=re.IGNORECASE)


def _edge_version(executable: Path) -> str | None:
    try:
        candidates: list[tuple[tuple[int, ...], str]] = []
        for entry in executable.parent.iterdir():
            if entry.is_dir() and _EDGE_VERSION_DIR.fullmatch(entry.name):
                candidates.append((tuple(int(part) for part in entry.name.split(".")), entry.name))
        if candidates:
            return max(candidates)[1]
    except OSError:
        return None
    return None


def _edge_user_agent(executable: Path) -> str:
    version = _edge_version(executable) or _DEFAULT_EDGE_VERSION
    major = version.split(".", 1)[0]
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36 Edg/{version}"
    )
    return _strip_headless_from_user_agent(ua)


def _safe_browser_version(value: Any) -> str:
    text = str(value or "").strip()[:200]
    return text if _SAFE_VERSION.fullmatch(text) else ""


def _is_playwright_timeout(exc: Exception) -> bool:
    """Recognize a CDP connect timeout without examining its private message."""
    if isinstance(exc, asyncio.TimeoutError):
        return True
    try:
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
    except Exception:
        return False
    return isinstance(exc, PlaywrightTimeoutError)


def _validate_loopback_ws_endpoint(value: Any) -> str:
    """Accept only the ephemeral loopback WebSocket emitted by Browser.bind."""
    if not isinstance(value, str) or len(value) > 512:
        _raise("edge_broker_invalid_endpoint")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        _raise("edge_broker_invalid_endpoint")
    if (
        parsed.scheme != "ws"
        or parsed.hostname != "127.0.0.1"
        or port is None
        or not 1 <= port <= 65_535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"/[A-Fa-f0-9]{32}", parsed.path)
    ):
        _raise("edge_broker_invalid_endpoint")
    return value


def _read_devtools_endpoint(
    active_port_path: str | os.PathLike[str],
) -> str:
    """Read the dedicated profile's DevToolsActivePort and force loopback."""
    active_port = Path(active_port_path)
    try:
        with active_port.open("rb") as stream:
            raw = stream.read(513)
    except OSError:
        _raise("edge_broker_cdp_endpoint_unavailable")
    if not 1 <= len(raw) <= 512:
        _raise("edge_broker_cdp_endpoint_invalid")
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeDecodeError:
        _raise("edge_broker_cdp_endpoint_invalid")
    if (
        len(lines) != 2
        or not _DEVTOOLS_PORT.fullmatch(lines[0])
        or not _DEVTOOLS_PATH.fullmatch(lines[1])
        or int(lines[0]) > 65_535
    ):
        _raise("edge_broker_cdp_endpoint_invalid")
    return f"ws://127.0.0.1:{int(lines[0])}{lines[1]}"


def _request_browser_close(endpoint: str, timeout_sec: float) -> bool:
    """Ask Edge to close itself via CDP ``Browser.close`` over a minimal WebSocket.

    Standard-library only and best effort. Returns True once the command frame has
    been sent; the caller still verifies the process actually exited and falls back
    to stopping only the PID it launched. A graceful close lets Edge flush cookies
    and exit together with its child processes instead of dying mid-write.
    """
    try:
        parsed = urlsplit(endpoint)
        host, port = parsed.hostname, parsed.port
        if parsed.scheme != "ws" or host != "127.0.0.1" or port is None:
            return False
        budget = max(0.1, float(timeout_sec))
        deadline = time.monotonic() + budget
        sock = socket.create_connection((host, port), timeout=budget)
        try:
            sock.settimeout(budget)
            key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
            path = parsed.path or "/"
            request = (
                f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            )
            sock.sendall(request.encode("ascii"))
            buffer = b""
            while b"\r\n\r\n" not in buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                sock.settimeout(max(0.05, remaining))
                chunk = sock.recv(4096)
                if not chunk:
                    return False
                buffer += chunk
            head = buffer.split(b"\r\n", 1)[0]
            if b" 101" not in head:
                return False
            payload = json.dumps({"id": 1, "method": "Browser.close"}).encode("utf-8")
            mask = secrets.token_bytes(4)
            header = bytearray([0x81])
            if len(payload) < 126:
                header.append(0x80 | len(payload))
            elif len(payload) < 65_536:
                header.append(0x80 | 126)
                header += struct.pack(">H", len(payload))
            else:
                header.append(0x80 | 127)
                header += struct.pack(">Q", len(payload))
            masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            sock.sendall(bytes(header) + mask + masked)
            # Edge tears the socket down as it exits; a reply, an EOF, or a short
            # wait all mean the command was delivered. Death is verified separately.
            sock.settimeout(max(0.05, deadline - time.monotonic()))
            try:
                sock.recv(4096)
            except (OSError, TimeoutError):
                pass
            return True
        finally:
            sock.close()
    except Exception:
        return False


def _loopback_tcp_probe(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def _can_open_lockfile_exclusively(path: Path) -> bool:
    """Return whether the profile lockfile can be opened with no sharing."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        handle = create_file(str(path), 0x80000000, 0, None, 3, 0x80, None)
        if handle == wintypes.HANDLE(-1).value:
            return False
        close_handle(handle)
        return True
    except Exception:
        return False


def _migrate_legacy_profile(
    local_app_data: Path,
    profile_dir: Path,
    *,
    exists: Callable[[Path], bool] | None = None,
    replace: Callable[[str | os.PathLike[str], str | os.PathLike[str]], Any] | None = None,
    mkdir: Callable[[Path], Any] | None = None,
    can_open_lockfile: Callable[[Path], bool] | None = None,
    endpoint_reader: Callable[[Path], str] | None = None,
    tcp_probe: Callable[[int], bool] | None = None,
) -> bool:
    """Move the previous dedicated profile once, only after proving it is idle.

    Operations are injectable so migration behavior can be verified without an
    Edge process or touching the user's profile.
    """
    file_exists = exists or (lambda path: path.exists())
    replace_path = replace or os.replace
    make_directory = mkdir or (lambda path: path.mkdir(parents=True, exist_ok=True))
    lock_probe = can_open_lockfile or _can_open_lockfile_exclusively
    read_endpoint = endpoint_reader or (
        lambda path: _read_devtools_endpoint(active_port_path=path)
    )
    port_probe = tcp_probe or _loopback_tcp_probe

    old_profile = local_app_data / ("Home" + "MCPGateway") / "edge-profile"
    if file_exists(profile_dir) or not file_exists(old_profile):
        return False

    lockfile = old_profile / "lockfile"
    try:
        lock_is_free = file_exists(lockfile) and lock_probe(lockfile)
    except Exception:
        lock_is_free = False
    port_is_live = False
    if not lock_is_free:
        try:
            port = urlsplit(read_endpoint(old_profile / "DevToolsActivePort")).port
            port_is_live = port is not None and port_probe(port)
        except Exception:
            port_is_live = False
    if port_is_live:
        _raise("edge_broker_profile_in_use")

    try:
        make_directory(profile_dir.parent)
        replace_path(old_profile, profile_dir)
    except OSError:
        _raise("edge_broker_profile_migration_failed")
    return True


class DedicatedEdge:
    """Starts and reuses the broker-owned Edge profile without touching daily Edge."""

    def __init__(
        self,
        local_app_data: str | os.PathLike[str] | None = None,
        *,
        profile_dir: str | os.PathLike[str] | None = None,
        popen: Callable[..., Any] | None = None,
        clock: Callable[[], float] | None = None,
        tcp_probe: Callable[[int], bool] | None = None,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
        timeout_sec: float = 30.0,
        poll_interval_sec: float = 0.25,
        profile_migration: Callable[[Path, Path], Any] | None = None,
        process_iter: Callable[[], Any] | None = None,
    ) -> None:
        self._process_iter = process_iter
        root = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA")
        if not root or not Path(root).is_absolute():
            _raise("edge_broker_profile_dir_invalid")
        self.local_app_data = Path(root)
        self.profile_dir = (
            Path(profile_dir)
            if profile_dir is not None
            else self.local_app_data / "AoiTalk" / "browser-profile"
        )
        self.profile_migration = profile_migration or (
            _migrate_legacy_profile if profile_dir is None else None
        )
        self._validate_profile_dir()
        self.popen = popen or subprocess.Popen
        self.clock = clock or time.monotonic
        self.tcp_probe = tcp_probe or _loopback_tcp_probe
        self.sleep = sleep or asyncio.sleep
        self.timeout_sec = max(0.0, float(timeout_sec))
        self.poll_interval_sec = max(0.01, float(poll_interval_sec))
        self._owned_process: Any | None = None
        self._owned_children: list[Any] = []
        self._profile_exit_wait_sec = 10.0
        self._launched_visible: bool | None = None
        # Visibility of the Edge currently bound to the profile, including one this
        # broker did not launch: a headless request that reuses a visible Edge must
        # not be recorded as headless, or a later visible request would tear down a
        # healthy connection for a switch that is already done.
        self._active_visible: bool | None = None

    @property
    def active_port_path(self) -> Path:
        return self.profile_dir / "DevToolsActivePort"

    def _validate_profile_dir(self) -> None:
        if not self.profile_dir.is_absolute():
            _raise("edge_broker_profile_dir_invalid")
        default_profile = self.local_app_data / "Microsoft" / "Edge" / "User Data"
        try:
            profile = os.path.normcase(os.path.normpath(str(self.profile_dir.resolve(strict=False))))
            default = os.path.normcase(os.path.normpath(str(default_profile.resolve(strict=False))))
            common = os.path.normcase(os.path.commonpath((profile, default)))
        except (OSError, RuntimeError, ValueError):
            _raise("edge_broker_profile_dir_invalid")
        if common == profile or common == default:
            _raise("edge_broker_profile_dir_invalid")

    def _edge_executable(self) -> Path:
        candidates: list[Path] = []
        for variable in ("ProgramFiles(x86)", "ProgramFiles"):
            root = os.environ.get(variable)
            if root and Path(root).is_absolute():
                candidates.append(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
        # The launcher sanitizes the environment, so ProgramFiles may be
        # absent in the broker process even though Edge is installed.
        system_drive = os.environ.get("SystemDrive") or "C:"
        candidates.extend(
            [
                Path(system_drive + r"\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                Path(system_drive + r"\Program Files\Microsoft\Edge\Application\msedge.exe"),
                self.local_app_data / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        _raise("edge_broker_edge_not_found")

    def _available_port(self) -> int | None:
        try:
            endpoint = _read_devtools_endpoint(active_port_path=self.active_port_path)
            port = urlsplit(endpoint).port
        except (EdgeBrokerError, ValueError):
            return None
        if port is not None:
            try:
                if self.tcp_probe(port):
                    return port
            except Exception:
                pass
        return None

    def _matching_profile_processes(self) -> list[Any]:
        process_iter = self._process_iter
        if process_iter is None:
            import psutil

            def process_iter():
                return psutil.process_iter(["name", "cmdline"])

        wanted = os.path.normcase(os.path.normpath(str(self.profile_dir)))
        matched = []
        for process in process_iter():
            try:
                if hasattr(process, "is_running") and not _still_running(process):
                    continue
                info = process.info
                if (info.get("name") or "").lower() != "msedge.exe":
                    continue
                for argument in info.get("cmdline") or ():
                    if argument.startswith("--user-data-dir="):
                        value = argument.split("=", 1)[1].strip('"')
                        if os.path.normcase(os.path.normpath(value)) == wanted:
                            matched.append(process)
                        break
            except Exception:
                continue
        return matched

    def _existing_profile_visibility(self) -> bool | None:
        matched = self._matching_profile_processes()
        for process in matched:
            try:
                cmdline = process.info.get("cmdline") or ()
                if any(argument.startswith("--type=") for argument in cmdline):
                    continue
                return not any(argument.startswith("--headless") for argument in cmdline)
            except Exception:
                continue
        return self._launched_visible

    def _process_alive(self, process: Any) -> bool:
        try:
            is_running = getattr(process, "is_running", None)
            if callable(is_running):
                return bool(is_running())
            poll = getattr(process, "poll", None)
            if callable(poll):
                return poll() is None
        except Exception:
            return False
        return False

    def active_visibility(self) -> bool | None:
        """Visibility of the Edge now using the profile, when it can be told."""
        if self._active_visible is not None:
            return self._active_visible
        return self._existing_profile_visibility()

    def _close_browser_via_cdp(self, timeout_sec: float) -> bool:
        """Best-effort CDP Browser.close against this profile's DevTools endpoint."""
        try:
            endpoint = _read_devtools_endpoint(active_port_path=self.active_port_path)
        except Exception:
            return False
        return _request_browser_close(endpoint, timeout_sec)

    def _capture_owned_children(self, process: Any) -> list[Any]:
        """Children of the Edge this broker launched, and only those.

        Real children come from the launched PID via psutil. When that is not
        available, profile processes carrying a ``--type=`` argument are the
        launched browser's children; a second parent process on the profile
        has no such argument and is never counted as a child.
        """
        children: list[Any] = []
        if isinstance(process, subprocess.Popen):
            try:
                import psutil

                children = list(psutil.Process(process.pid).children(recursive=True))
            except Exception:
                children = []
        if not children:
            owned_pid = getattr(process, "pid", None)
            try:
                for item in self._matching_profile_processes():
                    if item is process:
                        continue
                    if owned_pid is not None and getattr(item, "pid", None) == owned_pid:
                        continue
                    try:
                        cmdline = list(item.info.get("cmdline") or ())
                    except Exception:
                        cmdline = []
                    if any(argument.startswith("--type=") for argument in cmdline):
                        children.append(item)
            except Exception:
                pass
        return children

    def _force_stop_processes(self, processes: list[Any]) -> None:
        """Stop only the given processes (owned descendants), by PID/object."""
        for item in processes:
            if self._process_alive(item):
                try:
                    item.terminate()
                except Exception:
                    pass
        self._wait_until_dead(processes, 3.0)
        for item in processes:
            if self._process_alive(item):
                try:
                    item.kill()
                except Exception:
                    pass
        self._wait_until_dead(processes, 3.0)
        stopped = {id(item) for item in processes}
        self._owned_children = [child for child in self._owned_children if id(child) not in stopped]

    async def _wait_for_leftover_headless_exit(self) -> None:
        """Wait for profile processes that are already shutting down to exit.

        A ``Browser.close`` sent earlier (for example by the broker core before
        a headless-to-visible switch) closes the DevTools port first and lets
        the parent and its children exit afterwards. Opening the visible Edge
        while they are still exiting fails with ``edge_broker_profile_in_use``
        and can interrupt the cookie flush, so wait - bounded - for them to
        finish. Only descendants of an Edge this broker launched are stopped
        by force, and only after that wait expires.
        """
        leftover = self._matching_profile_processes()
        if not leftover:
            return
        deadline = self.clock() + max(0.0, self._profile_exit_wait_sec)
        while leftover and self.clock() < deadline:
            remaining = deadline - self.clock()
            await self.sleep(min(self.poll_interval_sec, max(0.01, remaining)))
            leftover = self._matching_profile_processes()
        if not leftover:
            self._owned_children = []
            return
        owned_ids = {id(item) for item in self._owned_children}
        owned_pids = {getattr(item, "pid", None) for item in self._owned_children} - {None}
        force = [
            item for item in leftover
            if id(item) in owned_ids or getattr(item, "pid", None) in owned_pids
        ]
        if force:
            await asyncio.to_thread(self._force_stop_processes, force)

    def _forget_exited_owned(self) -> None:
        process = self._owned_process
        if process is not None and not self._process_alive(process):
            children = self._capture_owned_children(process)
            if children:
                self._owned_children = children
            self._owned_process = None
            self._launched_visible = None
            self._active_visible = None

    def _owned_running(self) -> bool:
        process = self._owned_process
        return process is not None and self._process_alive(process)

    def _wait_until_dead(self, processes: list[Any], grace_sec: float) -> None:
        deadline = time.monotonic() + max(0.0, grace_sec)
        while time.monotonic() < deadline and any(self._process_alive(item) for item in processes):
            time.sleep(0.05)

    def _stop_owned(self, *, grace_sec: float = 10.0) -> int:
        """Stop the Edge process this broker launched, and only that PID.

        Child processes are taken from that PID. Other Edge processes, including
        one already using the dedicated profile, are left running.
        """
        process = self._owned_process
        if process is None:
            return 0
        children = self._capture_owned_children(process)
        for child in self._owned_children:
            if child not in children:
                children.append(child)
        # Graceful first: Browser.close lets Edge flush its cookies and exit with
        # its children. Only a browser that ignores it is stopped by PID below.
        self._close_browser_via_cdp(min(grace_sec, _BROWSER_CLOSE_TIMEOUT_SEC))
        # Wait the full grace whether or not that close request got through:
        # the DevTools port may already be closed because an earlier
        # Browser.close (sent by the broker core for a headless-to-visible
        # switch) is already being honoured, and a failed second close must
        # not skip the wait and go straight to terminate().
        self._wait_until_dead([process, *children], grace_sec)
        if self._process_alive(process):
            try:
                process.terminate()
            except Exception:
                pass
            self._wait_until_dead([process], grace_sec)
        for child in children:
            if self._process_alive(child):
                try:
                    child.terminate()
                except Exception:
                    pass
        targets = [process, *children]
        self._wait_until_dead(targets, min(grace_sec, 3.0))
        for item in targets:
            if self._process_alive(item):
                try:
                    item.kill()
                except Exception:
                    pass
        self._wait_until_dead(targets, min(grace_sec, 3.0))
        if any(self._process_alive(item) for item in targets):
            _raise("edge_broker_edge_launch_failed")
        self._owned_process = None
        self._owned_children = []
        self._launched_visible = None
        self._active_visible = None
        try:
            self.active_port_path.unlink(missing_ok=True)
        except OSError:
            pass
        return 1 + len(children)

    def _profile_has_other_edge(self) -> bool:
        owned = self._owned_process
        owned_pid = getattr(owned, "pid", None)
        for process in self._matching_profile_processes():
            if process is owned:
                continue
            pid = getattr(process, "pid", None)
            if owned_pid is not None and pid == owned_pid:
                continue
            return True
        return False

    def _build_launch_args(self, executable: Path, *, visible: bool) -> list[str]:
        args = [
            str(executable),
            f"--user-data-dir={self.profile_dir}",
            "--remote-debugging-port=0",
        ]
        if not visible:
            args.extend([
                "--headless=new",
                "--window-size=1280,800",
                f"--user-agent={_edge_user_agent(executable)}",
                # Every tab here counts as a hidden one, which Edge gives the lowest priority of Windows. While the
                # workers build and test, such a page gets no time at all and never becomes ready.
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--disable-background-timer-throttling",
            ])
        args.extend([
            "--no-first-run",
            "--no-default-browser-check",
            # The dedicated profile must stay a clean QA browser: Windows auto sign-in would
            # otherwise sync the daily profile's extensions, passwords and autofill into it.
            "--disable-sync",
            "--disable-extensions",
            "about:blank",
        ])
        return args

    def terminate(self, *, grace_sec: float = 10.0) -> int:
        """Stop the Edge processes that run this dedicated profile; never any other Edge.

        An Edge that accepts TCP but never completes the CDP handshake is wedged.
        Closing it lets the next connect attempt launch a fresh one on the same
        profile (logins are persisted in the profile).  Returns how many it stopped.
        A process this broker launched is closed by its PID. The profile scan is
        only for an Edge this process did not start.
        """
        self._validate_profile_dir()
        if self._owned_process is not None:
            return self._stop_owned(grace_sec=grace_sec)
        matched = self._matching_profile_processes()
        if matched and self._close_browser_via_cdp(min(grace_sec, _BROWSER_CLOSE_TIMEOUT_SEC)):
            close_deadline = time.monotonic() + grace_sec
            while time.monotonic() < close_deadline and any(_still_running(item) for item in matched):
                time.sleep(0.2)
        # The browser (parent) process first, so Edge closes its children itself.
        for process in matched:
            try:
                if not _still_running(process):
                    continue
                if not any(a.startswith("--type=") for a in (process.info.get("cmdline") or ())):
                    process.terminate()
            except Exception:
                pass
        deadline = time.monotonic() + grace_sec
        while time.monotonic() < deadline and any(_still_running(p) for p in matched):
            time.sleep(0.2)
        for process in matched:
            if _still_running(process):
                try:
                    process.kill()
                except Exception:
                    pass
        try:
            self.active_port_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._launched_visible = None
        self._active_visible = None
        return len(matched)

    async def _wait_for_devtools_port(self) -> None:
        deadline = self.clock() + self.timeout_sec
        while True:
            if self._available_port() is not None:
                return
            remaining = deadline - self.clock()
            if remaining <= 0:
                _raise("edge_broker_edge_launch_failed")
            await self.sleep(min(self.poll_interval_sec, remaining))

    async def ensure_running(self, *, visible: bool = False) -> None:
        """Reuse a live loopback endpoint or launch Edge once and wait up to 30s.

        Scheduled reads stay headless. A visible login window is a different
        process on the same profile, so the headless process this broker started
        is closed by PID and observed dead before the visible one starts.
        """
        if type(visible) is not bool:
            _raise("edge_broker_edge_launch_failed")
        self._validate_profile_dir()
        if self.profile_migration is not None:
            self.profile_migration(self.local_app_data, self.profile_dir)
        self._forget_exited_owned()

        if visible and self._owned_running() and self._launched_visible is not True:
            await asyncio.to_thread(self._stop_owned)

        live_port = self._available_port()
        if live_port is not None:
            if not visible:
                existing_visibility = self._existing_profile_visibility()
                if existing_visibility is not None:
                    self._active_visible = existing_visibility
                return
            if self._owned_running() and self._launched_visible is True:
                return
            if not self._owned_running() and self._existing_profile_visibility() is not False:
                # A visible Edge, or one this broker did not start and cannot classify.
                # Reuse it. Do not kill it and do not open the profile twice.
                return
            if self._owned_running():
                _raise("edge_broker_edge_launch_failed")
            _raise("edge_broker_profile_in_use")

        if self._owned_running():
            if self._launched_visible == visible:
                await self._wait_for_devtools_port()
                return
            _raise("edge_broker_edge_launch_failed")

        if visible:
            await self._wait_for_leftover_headless_exit()

        if self._profile_has_other_edge() or (
            visible and self._existing_profile_visibility() is False
        ):
            _raise("edge_broker_profile_in_use")

        try:
            self.active_port_path.unlink(missing_ok=True)
        except OSError:
            _raise("edge_broker_edge_launch_failed")

        executable = self._edge_executable()
        args = self._build_launch_args(executable, visible=visible)
        creationflags = 0
        if os.name == "nt":
            creationflags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            launched = self.popen(args, shell=False, creationflags=creationflags)
        except Exception:
            _raise("edge_broker_edge_launch_failed")
        if launched is not None:
            self._owned_process = launched
            self._owned_children = []
            self._launched_visible = visible
        await self._wait_for_devtools_port()
        if self._owned_process is None:
            self._launched_visible = visible
        self._active_visible = visible


def _still_running(process: Any) -> bool:
    try:
        return bool(process.is_running())
    except Exception:
        return False


# edition:personal begin personal-ai
def _gemini_idle_headless(edge: DedicatedEdge, endpoint: str) -> bool:
    """A stale socket is not authority to close a browser with a live turn."""
    import http.client
    try:
        if edge.active_visibility() is not False or _read_devtools_endpoint(edge.active_port_path) != endpoint:
            return False
        port = urlsplit(endpoint).port
        if port is None:
            return False
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", "/json/list")
            response = connection.getresponse()
            if response.status != 200:
                return False
            payload = response.read(1_000_001)
        finally:
            connection.close()
        if len(payload) > 1_000_000:
            return False
        targets = json.loads(payload)
        def idle_target(row):
            if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                return False
            kind, url = row.get("type"), row["url"]
            if kind == "page":
                return url == "about:blank"
            origin = urlsplit(url)
            # Edge's built-in Copilot panel and extension workers can remain
            # after all turn tabs close. They are not user conversation tabs.
            # Unknown targets (including any nonblank page) still prevent recovery.
            return ((kind == "service_worker" and origin.scheme == "chrome-extension"
                     and bool(origin.hostname)) or
                    (kind == "other" and origin.scheme == "https"
                     and origin.netloc == "cr.m365copilotapp.svc.cloud.microsoft"))
        return isinstance(targets, list) and all(idle_target(row) for row in targets)
    except Exception:
        return False


async def _recover_idle_gemini_edge(edge: DedicatedEdge, endpoint: str) -> bool:
    # A graceful restart retains sign-in. Never terminate a visible browser,
    # an unverified endpoint, or a profile with an outstanding answer tab.
    if not await asyncio.to_thread(_gemini_idle_headless, edge, endpoint):
        return False
    if not await asyncio.to_thread(edge._close_browser_via_cdp, 5):
        return False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not await asyncio.to_thread(edge._matching_profile_processes):
            return True
        await asyncio.sleep(.25)
    return False


async def _close_wedged_tabs(endpoint: str) -> bool:
    """Close the tabs that answer nothing. Every new connection waits for all of them, though Edge may not even list them.

    The others stay, with the turns in them.
    """
    from websockets.asyncio.client import connect

    silent, sent = {}, 0
    try:
        async with connect(endpoint, open_timeout=5, max_size=None) as socket:
            async def send(method: str, params: dict[str, Any], **session: str) -> int:
                nonlocal sent
                sent += 1
                await socket.send(json.dumps({"id": sent, "method": method, "params": params, **session}))
                return sent

            await send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True})
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(5):
                    async for raw in socket:
                        message = json.loads(raw)
                        silent.pop(message.get("id"), None)
                        if message.get("method") == "Target.attachedToTarget" and message["params"]["targetInfo"]["type"] == "page":
                            asked = await send("Runtime.evaluate", {"expression": "1"}, sessionId=message["params"]["sessionId"])
                            silent[asked] = message["params"]["targetInfo"]["targetId"]
            closing = {await send("Target.closeTarget", {"targetId": target}) for target in silent.values()}
            async with asyncio.timeout(5):
                while closing:
                    closing.discard(json.loads(await socket.recv()).get("id"))
    except Exception:
        return False
    return bool(silent)


def _launch_apart(args: list[str], *, shell: bool = False, creationflags: int = 0) -> None:
    """Start Edge so that the end of AoiTalk does not end it: outside its Windows job, and not as its child.

    The turns in its tabs go on at Google while AoiTalk restarts, and are listened to again afterwards.
    """
    command = [sys.executable, "-I", "-c", "import subprocess, sys; subprocess.Popen(sys.argv[2:], creationflags=int(sys.argv[1]))",
               str(creationflags), *args]
    hidden, apart = subprocess.CREATE_NO_WINDOW, subprocess.CREATE_BREAKAWAY_FROM_JOB
    try:
        starter = subprocess.Popen(command, shell=shell, creationflags=hidden | apart)
    except OSError:  # A job that does not allow it, like a test's.
        starter = subprocess.Popen(command, shell=shell, creationflags=hidden)
    starter.wait(30)


async def open_gemini_browser(*, visible: bool = False):
    """Attach to the provider-owned Edge profile without touching other browser sessions.

    On a CDP timeout, close the tabs that hang, or recover one demonstrably idle, wedged headless profile.
    The caller releases only its Playwright connection with driver.stop().
    """
    from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
    from filelock import FileLock, Timeout

    root = os.environ.get("LOCALAPPDATA")
    if not root or os.name != "nt":
        _raise("edge_broker_windows_required")
    edge = DedicatedEdge(profile_dir=Path(root) / "AoiTalk" / "gemini-web-profile", popen=_launch_apart)
    edge.profile_dir.mkdir(parents=True, exist_ok=True)
    # Serialize launch/handshake/recovery across readiness threads, quota reads
    # and standalone checks. Do not serialize the actual inference turns.
    lock = FileLock(str(edge.profile_dir / "aoitalk-cdp-connect.lock"), thread_local=False)
    deadline = time.monotonic() + 90
    while True:
        try:
            lock.acquire(timeout=0)
            break
        except Timeout:
            if time.monotonic() >= deadline:
                _raise("edge_broker_cdp_connect_timeout")
            await asyncio.sleep(.2)
    try:
        for retry in range(2):
            await edge.ensure_running(visible=visible)
            endpoint = _read_devtools_endpoint(active_port_path=edge.active_port_path)
            driver = await async_playwright().start()
            try:
                browser = await driver.chromium.connect_over_cdp(endpoint, timeout=15000, no_defaults=True)
                return driver, browser.contexts[0]
            except PlaywrightTimeoutError:
                await _release(driver.stop())
                if visible or retry or not (await _close_wedged_tabs(endpoint) or await _recover_idle_gemini_edge(edge, endpoint)):
                    raise
            except BaseException:
                await _release(driver.stop())
                raise
    finally:
        lock.release()
# edition:personal end personal-ai


def _dedicated_edge_opener(
    dedicated_edge: DedicatedEdge,
    *,
    playwright_factory: Callable[[], Any] | None = None,
) -> Callable[..., Awaitable[RuntimeHandle]]:
    async def open_runtime(*, visible: bool = False) -> RuntimeHandle:
        try:
            handle = await _open_edge_runtime(
                playwright_factory=playwright_factory,
                endpoint_reader=lambda: _read_devtools_endpoint(
                    active_port_path=dedicated_edge.active_port_path
                ),
                cdp_timeout_ms=_CDP_TIMEOUT_MS,
                prelaunch=lambda: dedicated_edge.ensure_running(visible=visible),
                visible=visible,
            )
            # A request that reuses an already-running Edge inherits that Edge's real
            # visibility: reusing a visible Edge for background work is not headless,
            # and mistaking it for headless makes the next login request cut a live
            # connection to perform a switch that has, in effect, already happened.
            actual_visibility = dedicated_edge.active_visibility()
            if actual_visibility is not None:
                handle.visible = actual_visibility
            return handle
        except EdgeBrokerError as exc:
            if exc.code == "edge_broker_cdp_connect_timeout":
                # Edge answers on TCP but never finishes the CDP handshake: it is wedged and
                # retrying against it only repeats the timeout.  Close it; the next attempt
                # launches a fresh one on the same profile.
                try:
                    await asyncio.to_thread(dedicated_edge.terminate)
                except Exception:
                    pass
            raise

    return open_runtime


async def _bounded(
    awaitable: Awaitable[Any],
    seconds: float,
    timeout_code: str,
    *,
    cdp_connected_success: bool,
) -> Any:
    """Await one connect stage; if it never answers, fail with that stage's own code."""
    try:
        return await asyncio.wait_for(awaitable, timeout=seconds)
    except asyncio.TimeoutError:
        _raise(timeout_code, cdp_connected_success=cdp_connected_success)


async def _release(awaitable: Awaitable[Any]) -> None:
    """Best-effort release of a driver or CDP session that must not wait on a dead transport."""
    try:
        await asyncio.wait_for(awaitable, timeout=_DRIVER_STOP_TIMEOUT_SEC)
    except Exception:
        pass


async def _stop_driver(driver: Any, playwright: Any) -> None:
    """Release the Playwright driver; one that never finished starting still owns its subprocess."""
    if driver is not None:
        await _release(driver.stop())
        return
    leave = getattr(playwright, "__aexit__", None)
    if leave is not None:
        await _release(leave(None, None, None))


async def _read_browser_version(browser: Any) -> Any:
    session = await browser.new_browser_cdp_session()
    try:
        return await session.send("Browser.getVersion")
    finally:
        await _release(session.detach())


async def _open_edge_runtime(
    *,
    playwright_factory: Callable[[], Any] | None = None,
    endpoint_reader: Callable[[], str] | None = None,
    cdp_timeout_ms: int = _CDP_TIMEOUT_MS,
    prelaunch: Callable[[], Awaitable[None]] | None = None,
    visible: bool = False,
) -> RuntimeHandle:
    """Make the broker's one CDP connection and bind a local Playwright WebSocket."""
    if playwright_factory is None:
        from playwright.async_api import async_playwright

        playwright_factory = async_playwright
    if endpoint_reader is None:
        _raise("edge_broker_cdp_endpoint_unavailable")
    driver = None
    playwright = None
    stage = "cdp_endpoint_discovery"
    cdp_connected_success = False
    try:
        if prelaunch is not None:
            await prelaunch()
        cdp_endpoint = endpoint_reader()
        registry_dir = playwright_registry_dir()
        try:
            registry_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            _raise("edge_broker_storage_unavailable")
        stage = "playwright_driver_start"
        playwright = playwright_factory()
        env_was_set = "PWTEST_SERVER_REGISTRY" in os.environ
        previous_registry = os.environ.get("PWTEST_SERVER_REGISTRY")
        os.environ["PWTEST_SERVER_REGISTRY"] = str(registry_dir)
        try:
            # Playwright copies the environment when its driver subprocess starts.
            # Restore this process immediately afterwards; the broker itself is
            # a separate process and no parent-process environment is modified.
            stage = "playwright_driver_start"
            driver = await _bounded(
                playwright.start(),
                _DRIVER_START_TIMEOUT_SEC,
                "edge_broker_playwright_driver_start_timeout",
                cdp_connected_success=False,
            )
        finally:
            if env_was_set:
                os.environ["PWTEST_SERVER_REGISTRY"] = previous_registry or ""
            else:
                os.environ.pop("PWTEST_SERVER_REGISTRY", None)
        stage = "cdp_connect"
        browser = await _bounded(
            driver.chromium.connect_over_cdp(
                cdp_endpoint,
                timeout=cdp_timeout_ms,
                no_defaults=True,
            ),
            cdp_timeout_ms / 1000 + _CDP_CONNECT_GRACE_SEC,
            "edge_broker_cdp_connect_timeout",
            cdp_connected_success=False,
        )
        cdp_connected_success = True
        stage = "browser_version"
        version_info = await _bounded(
            _read_browser_version(browser),
            _BROWSER_VERSION_TIMEOUT_SEC,
            "edge_broker_browser_version_timeout",
            cdp_connected_success=True,
        )
        version = _safe_browser_version(version_info.get("product"))
        if not version:
            _raise("edge_broker_version_unavailable", cdp_connected_success=True)
        # Pin this Playwright server to IPv4 loopback. Port 0 requests an
        # ephemeral port; the endpoint is returned only over authenticated IPC.
        stage = "browser_bind"
        bound = await _bounded(
            browser.bind(_BIND_TITLE, host="127.0.0.1", port=0),
            _BROWSER_BIND_TIMEOUT_SEC,
            "edge_broker_browser_bind_timeout",
            cdp_connected_success=True,
        )
        endpoint = bound.get("endpoint") if isinstance(bound, dict) else getattr(bound, "endpoint", None)
        stage = "endpoint_validation"
        try:
            endpoint = _validate_loopback_ws_endpoint(endpoint)
        except EdgeBrokerError:
            _raise("edge_broker_endpoint_validation_failed", cdp_connected_success=True)
        return RuntimeHandle(driver, browser, endpoint, version, visible=visible)
    except asyncio.CancelledError:
        await _stop_driver(driver, playwright)
        raise
    except EdgeBrokerError:
        await _stop_driver(driver, playwright)
        raise
    except Exception as exc:
        # Do not propagate Playwright errors, which can contain local endpoints.
        await _stop_driver(driver, playwright)
        stage_codes = {
            "cdp_endpoint_discovery": "edge_broker_cdp_endpoint_failed",
            "playwright_driver_start": "edge_broker_playwright_driver_start_failed",
            "cdp_connect": "edge_broker_cdp_connect_failed",
            "browser_version": "edge_broker_browser_version_failed",
            "browser_bind": "edge_broker_browser_bind_failed",
            "endpoint_validation": "edge_broker_endpoint_validation_failed",
        }
        if stage == "cdp_connect" and _is_playwright_timeout(exc):
            _raise("edge_broker_cdp_connect_timeout", cdp_connected_success=cdp_connected_success)
        _raise(stage_codes.get(stage, "edge_broker_connect_failed"), cdp_connected_success=cdp_connected_success)


class EdgeBrokerCore:
    """Single-flight state machine, injectable for CPU-only tests."""

    def __init__(
        self,
        state: BrokerState,
        opener: Callable[[], Awaitable[RuntimeHandle]] | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.state = state
        self.phase = state.prepare_startup()
        self.opener = opener or _open_edge_runtime
        self.runtime: RuntimeHandle | None = None
        self.error_code = ""
        self.error_at_utc = None
        self.cdp_connected_success = False
        self._lock = asyncio.Lock()
        self._connect_task: asyncio.Task[None] | None = None
        self._connect_visible = False
        self._opener_supports_visible = self._supports_visible_kwarg(self.opener)
        self._clock = clock or time.monotonic
        self._restart_attempts: list[float] = []
        self._consecutive_failures = 0
        self._next_retry_at: float | None = None
        self._last_failure_code = ""

    @staticmethod
    def _supports_visible_kwarg(opener: Callable[..., Awaitable[RuntimeHandle]]) -> bool:
        try:
            signature = inspect.signature(opener)
        except (TypeError, ValueError):
            return False
        for parameter in signature.parameters.values():
            if parameter.kind == inspect.Parameter.VAR_KEYWORD:
                return True
            if parameter.name == "visible" and parameter.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                return True
        return False

    def _call_opener(self, *, visible: bool) -> Awaitable[RuntimeHandle]:
        if self._opener_supports_visible:
            return self.opener(visible=visible)
        return self.opener()

    def _connected(self) -> bool:
        """The CDP connection is live AND the endpoint handed to clients still accepts.

        Playwright keeps reporting ``is_connected()`` after its driver process dies (a
        restart script that kills node.exe does that), while the bound client endpoint
        is already gone.  Probing the endpoint's loopback port catches that.
        """
        runtime = self.runtime
        if runtime is None:
            return False
        try:
            if not runtime.browser.is_connected():
                return False
            port = urlsplit(runtime.endpoint).port
        except Exception:
            return False
        if port is None:
            return False
        try:
            return bool(_loopback_tcp_probe(port))
        except Exception:
            return False

    def status(self) -> dict[str, Any]:
        """Return value-free broker state without triggering or changing a connect."""
        cdp_connected = self.phase == "ready" and self._connected()
        return {
            "phase": self.phase,
            "mode": "dedicated",
            "error_code": self.error_code or None,
            "error_at_utc": self.error_at_utc,
            "cdp_connected_success": self.cdp_connected_success,
            "cdp_connected": cdp_connected,
            "broker_pid": os.getpid(),
            "status_ipc_supported": True,
        }

    async def ensure_browser(self, wait_sec: float, *, visible: bool = False) -> dict[str, str]:
        if type(wait_sec) not in (int, float) or not math.isfinite(wait_sec):
            return {"phase": "failed", "error": "edge_broker_invalid_timeout"}
        wait_sec = max(0.0, min(float(wait_sec), _MAX_TIMEOUT_SEC))
        visible = bool(visible)
        deadline = self._clock() + wait_sec

        while True:
            wait_for_headless: asyncio.Task[None] | None = None
            async with self._lock:
                reconnect = False
                if self.phase == "connecting" and visible and not self._connect_visible and self._connect_task is not None:
                    wait_for_headless = self._connect_task
                else:
                    if self.phase == "ready":
                        if self.runtime is not None and self._connected():
                            if not visible or self.runtime.visible:
                                return {
                                    "phase": "ready",
                                    "endpoint": self.runtime.endpoint,
                                    "browser_version": self.runtime.browser_version,
                                }
                            # Switch from headless to visible without counting against failure limits.
                            await self._close_runtime_browser()
                            await self._stop_runtime_driver()
                            self.runtime = None
                            self.phase = "idle"
                        else:
                            await self._stop_runtime_driver()
                            self.runtime = None
                            self.phase = "idle"
                            self.error_code = "edge_broker_browser_disconnected"
                            self.error_at_utc = _utc_now()
                            self.cdp_connected_success = True
                            try:
                                self.state.write("idle", cdp_connected_success=True)
                            except EdgeBrokerError:
                                self._mark_failed("edge_broker_storage_unavailable", cdp_connected_success=True)
                                return {"phase": "failed", "error": self.error_code}
                            reconnect = True
                    if self.phase == "failed":
                        if self.runtime is not None:
                            await self._stop_runtime_driver()
                            self.runtime = None
                        reconnect = True
                    if reconnect:
                        now = self._clock()
                        self._restart_attempts = [
                            attempted_at for attempted_at in self._restart_attempts
                            if now - attempted_at < 600.0
                        ]
                        if self._next_retry_at is not None and now < self._next_retry_at:
                            return {"phase": "failed", "error": self.error_code or "edge_broker_failed"}
                        if len(self._restart_attempts) >= 5:
                            self._mark_restart_limit()
                            return {"phase": "failed", "error": "edge_broker_restart_limit"}
                        self._restart_attempts.append(now)
                        if self.runtime is not None:
                            await self._stop_runtime_driver()
                            self.runtime = None
                        try:
                            self.state.write("idle", cdp_connected_success=self.cdp_connected_success)
                        except EdgeBrokerError:
                            self._mark_failed("edge_broker_storage_unavailable", cdp_connected_success=self.cdp_connected_success)
                            return {"phase": "failed", "error": self.error_code}
                        self.phase = "idle"
                        if self.error_code == "edge_broker_restart_limit":
                            self.error_code = self._last_failure_code or "edge_broker_failed"
                    if self.phase == "idle":
                        try:
                            # Persist before starting a connect task; a crash is stale/blocked.
                            self.state.write("connecting", cdp_connected_success=False)
                        except EdgeBrokerError:
                            self._mark_failed("edge_broker_storage_unavailable", cdp_connected_success=False)
                            return {"phase": "failed", "error": self.error_code}
                        self.phase = "connecting"
                        self._connect_visible = visible
                        self._connect_task = asyncio.create_task(self._connect_once(visible=visible))
                        # The caller's wait starts now, not at entry: persisting the
                        # connecting state above can take longer than a short caller
                        # timeout, and a deadline computed before it would return
                        # before the new task has run even once.
                        deadline = self._clock() + wait_sec
                    task = self._connect_task
            if wait_for_headless is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return {"phase": "connecting"}
                try:
                    await asyncio.wait_for(asyncio.shield(wait_for_headless), timeout=remaining)
                except asyncio.TimeoutError:
                    return {"phase": "connecting"}
                continue
            break

        if task is None:
            return {"phase": "failed", "error": "edge_broker_state_invalid"}
        remaining = deadline - self._clock()
        if wait_sec <= 0 or remaining <= 0:
            return {"phase": "connecting"}
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
        except asyncio.TimeoutError:
            return {"phase": "connecting"}
        async with self._lock:
            if self.phase == "ready" and self.runtime is not None:
                return {
                    "phase": "ready",
                    "endpoint": self.runtime.endpoint,
                    "browser_version": self.runtime.browser_version,
                }
            return {"phase": "failed", "error": self.error_code or "edge_broker_failed"}

    async def _connect_once(self, *, visible: bool = False) -> None:
        runtime: RuntimeHandle | None = None
        committed = False
        try:
            try:
                runtime = await asyncio.wait_for(
                    self._call_opener(visible=visible),
                    timeout=_CONNECT_ATTEMPT_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                # Last resort: the stages bound themselves, so this catches what they cannot.
                _raise("edge_broker_connect_timeout")
            endpoint = _validate_loopback_ws_endpoint(runtime.endpoint)
            version = _safe_browser_version(runtime.browser_version)
            if not version:
                _raise("edge_broker_version_unavailable")
            self.state.write("ready", cdp_connected_success=True)
            async with self._lock:
                self.runtime = RuntimeHandle(
                    runtime.driver,
                    runtime.browser,
                    endpoint,
                    version,
                    visible=visible or runtime.visible,
                )
                self.phase = "ready"
                self.error_code = ""
                self.error_at_utc = None
                self.cdp_connected_success = True
                self._restart_attempts.clear()
                self._consecutive_failures = 0
                self._next_retry_at = None
                self._last_failure_code = ""
                committed = True
        except EdgeBrokerError as exc:
            cdp_success = exc.cdp_connected_success
            if cdp_success is None:
                cdp_success = runtime is not None
            self._mark_failed(exc.code, cdp_connected_success=cdp_success)
        except Exception:
            self._mark_failed("edge_broker_connect_failed", cdp_connected_success=runtime is not None)
        finally:
            if runtime is not None and not committed:
                # The attempt cannot be reused. Stop only Playwright's local
                # transport; never close the borrowed browser or its Edge owner.
                await _release(runtime.driver.stop())

    def _mark_failed(self, code: str, *, cdp_connected_success: bool | None = None) -> None:
        self.phase = "failed"
        self.error_code = code if re.fullmatch(r"edge_broker_[a-z0-9_]{1,64}", code) else "edge_broker_failed"
        self.error_at_utc = _utc_now()
        if cdp_connected_success is not None:
            self.cdp_connected_success = cdp_connected_success
        self.cdp_connected_success = bool(self.cdp_connected_success)
        self._last_failure_code = self.error_code
        self._consecutive_failures += 1
        delays = (5.0, 15.0, 45.0, 120.0)
        delay = delays[min(self._consecutive_failures - 1, len(delays) - 1)]
        self._next_retry_at = self._clock() + delay
        try:
            self.state.write(
                "failed",
                error_code=self.error_code,
                error_at_utc=self.error_at_utc,
                cdp_connected_success=self.cdp_connected_success,
            )
        except EdgeBrokerError:
            # The prior connecting marker remains, so a new process fails closed.
            pass

    def _mark_restart_limit(self) -> None:
        self.phase = "failed"
        self._last_failure_code = self._last_failure_code or self.error_code or "edge_broker_failed"
        self.error_code = "edge_broker_restart_limit"
        self.error_at_utc = _utc_now()
        try:
            self.state.write(
                "failed",
                error_code=self.error_code,
                error_at_utc=self.error_at_utc,
                cdp_connected_success=self.cdp_connected_success,
            )
        except EdgeBrokerError:
            pass

    async def _close_runtime_browser(self) -> None:
        """Ask the connected Edge to close itself before a headless/visible switch.

        Stopping only the Playwright driver leaves Edge to be force-stopped by PID
        when the visible instance is launched on the same profile, which can lose
        unflushed cookies and leave child processes holding the profile. A CDP
        ``Browser.close`` makes Edge exit cleanly with its children. Best effort:
        a wedged browser ignores it and the PID path in ``DedicatedEdge`` applies.
        """
        runtime = self.runtime
        if runtime is None:
            return
        try:
            session = await asyncio.wait_for(
                runtime.browser.new_browser_cdp_session(),
                timeout=_DRIVER_STOP_TIMEOUT_SEC,
            )
            try:
                await asyncio.wait_for(
                    session.send("Browser.close"),
                    timeout=_DRIVER_STOP_TIMEOUT_SEC,
                )
            finally:
                await _release(session.detach())
        except Exception:
            pass

    async def _stop_runtime_driver(self) -> None:
        if self.runtime is not None:
            await _release(self.runtime.driver.stop())

    async def shutdown(self) -> None:
        """Stop only the broker's Playwright driver transport, never Edge."""
        if self._connect_task is not None and not self._connect_task.done():
            self._connect_task.cancel()
            try:
                await self._connect_task
            except asyncio.CancelledError:
                pass
        if self.runtime is not None:
            await _release(self.runtime.driver.stop())


def _request_control_sync(address: str, authkey: bytes, wait_sec: float) -> Any:
    connection = None
    try:
        connection = multiprocessing.connection.Client(
            address=address,
            family="AF_PIPE",
            authkey=authkey,
        )
        connection.send({"op": "ensure_browser", "wait_sec": wait_sec})
        if not connection.poll(wait_sec + 1.0):
            _raise("edge_broker_timeout")
        return connection.recv()
    finally:
        if connection is not None:
            connection.close()


def _request_status_sync(address: str, authkey: bytes, wait_sec: float) -> Any:
    """Request diagnostics only; this operation never calls ensure_browser."""
    connection = None
    try:
        connection = multiprocessing.connection.Client(
            address=address,
            family="AF_PIPE",
            authkey=authkey,
        )
        connection.send({"op": "status"})
        if not connection.poll(wait_sec + 1.0):
            _raise("edge_broker_timeout")
        return connection.recv()
    finally:
        if connection is not None:
            connection.close()


async def get_broker_status(timeout_sec: float = 3.0) -> dict[str, Any]:
    """Read authenticated broker diagnostics without triggering an Edge attach."""
    if (
        type(timeout_sec) not in (int, float)
        or not math.isfinite(timeout_sec)
        or not 1 <= timeout_sec <= _MAX_TIMEOUT_SEC
    ):
        _raise("edge_broker_invalid_timeout")
    try:
        address, authkey = await asyncio.to_thread(_read_control_config)
        response = await asyncio.wait_for(
            asyncio.to_thread(_request_status_sync, address, authkey, float(timeout_sec)),
            timeout=float(timeout_sec) + 2.0,
        )
    except EdgeBrokerError:
        raise
    except asyncio.TimeoutError:
        _raise("edge_broker_timeout")
    except Exception:
        _raise("edge_broker_unavailable")
    if not isinstance(response, dict):
        _raise("edge_broker_invalid_response")

    phase = response.get("phase")
    error_code = response.get("error_code")
    error_at_utc = response.get("error_at_utc")
    cdp_success = response.get("cdp_connected_success")
    cdp_connected = response.get("cdp_connected")
    broker_pid = response.get("broker_pid")
    mode = response.get("mode")
    if (
        phase not in _PHASES
        or mode != "dedicated"
        or (error_code is not None and (not isinstance(error_code, str) or not _SAFE_ERROR_CODE.fullmatch(error_code)))
        or (error_at_utc is not None and (not isinstance(error_at_utc, str) or not _SAFE_UTC_TIMESTAMP.fullmatch(error_at_utc)))
        or (cdp_success is not None and type(cdp_success) is not bool)
        or type(cdp_connected) is not bool
        or (broker_pid is not None and (type(broker_pid) is not int or broker_pid <= 0))
        or response.get("status_ipc_supported") is not True
    ):
        _raise("edge_broker_invalid_response")
    return {
        "phase": phase,
        "mode": mode,
        "error_code": error_code,
        "error_at_utc": error_at_utc,
        "cdp_connected_success": cdp_success,
        "cdp_connected": cdp_connected,
        "broker_pid": broker_pid,
        "status_ipc_supported": True,
    }


async def get_browser_endpoint(timeout_sec: float = 30) -> tuple[str, str]:
    """Ask the authenticated per-user broker for its already-bound browser.

    Returns the loopback-only Playwright WebSocket endpoint and safe version. It
    never opens a CDP connection in the AoiTalk manager process.
    """
    if (
        type(timeout_sec) not in (int, float)
        or not math.isfinite(timeout_sec)
        or not 1 <= timeout_sec <= _MAX_TIMEOUT_SEC
    ):
        _raise("edge_broker_invalid_timeout")
    try:
        address, authkey = await asyncio.to_thread(_read_control_config)
        response = await asyncio.wait_for(
            asyncio.to_thread(_request_control_sync, address, authkey, float(timeout_sec)),
            timeout=float(timeout_sec) + 2.0,
        )
    except EdgeBrokerError:
        raise
    except asyncio.TimeoutError:
        _raise("edge_broker_timeout")
    except Exception:
        # Includes IPC errors whose text might contain the private pipe name.
        _raise("edge_broker_unavailable")
    if not isinstance(response, dict):
        _raise("edge_broker_invalid_response")
    phase = response.get("phase")
    if phase == "connecting":
        _raise("edge_broker_connecting")
    if phase == "failed":
        code = response.get("error")
        if isinstance(code, str) and re.fullmatch(r"edge_broker_[a-z0-9_]{1,64}", code):
            _raise(code)
        _raise("edge_broker_failed")
    if phase != "ready":
        _raise("edge_broker_invalid_response")
    endpoint = _validate_loopback_ws_endpoint(response.get("endpoint"))
    if endpoint.casefold() == address.casefold():
        _raise("edge_broker_invalid_endpoint")
    version = _safe_browser_version(response.get("browser_version"))
    if not version:
        _raise("edge_broker_invalid_response")
    return endpoint, version


def _write_control_config(paths: BrokerPaths, address: str) -> None:
    address = _validate_pipe_address(address)
    _atomic_json_write(
        paths.control_file,
        {"version": _CONTROL_PROTOCOL_VERSION, "pipe": address},
    )


def _acquire_single_instance_lock(directory: Path) -> Any:
    if os.name != "nt":
        _raise("edge_broker_windows_required")
    import msvcrt

    try:
        stream = (directory / "broker.lock").open("a+b")
    except OSError:
        _raise("edge_broker_storage_unavailable")
    try:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        try:
            stream.close()
        except OSError:
            pass
        _raise("edge_broker_already_running")
    return stream


def _release_single_instance_lock(stream: Any) -> None:
    import msvcrt

    stream.seek(0)
    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    stream.close()


def reset_state() -> None:
    """Clear persisted broker diagnostics while the broker is stopped."""
    paths = _paths()
    if not paths.directory.exists():
        return
    lock = _acquire_single_instance_lock(paths.directory)
    try:
        try:
            paths.state_file.unlink(missing_ok=True)
        except OSError:
            _raise("edge_broker_storage_unavailable")
    finally:
        try:
            _release_single_instance_lock(lock)
        except Exception:
            pass


async def _handle_client(connection: Any, core: EdgeBrokerCore) -> None:
    try:
        try:
            request = await asyncio.to_thread(connection.recv)
        except Exception:
            return
        if not isinstance(request, dict):
            response: dict[str, Any] = {"phase": "failed", "error": "edge_broker_invalid_request"}
        elif request.get("op") == "status":
            # Diagnostics only: do not call ensure_browser or mutate broker state.
            response = core.status()
        elif request.get("op") == "ensure_browser":
            wait_sec = request.get("wait_sec", 0)
            if type(wait_sec) not in (int, float) or not math.isfinite(wait_sec):
                response = {"phase": "failed", "error": "edge_broker_invalid_timeout"}
            else:
                visible = request.get("visible") is True
                response = await core.ensure_browser(float(wait_sec), visible=visible)
        else:
            response = {"phase": "failed", "error": "edge_broker_invalid_request"}
        try:
            await asyncio.to_thread(connection.send, response)
        except Exception:
            pass
    finally:
        try:
            connection.close()
        except Exception:
            pass


async def _accept_authenticated_client(listener: Any) -> Any | None:
    """Reject bad or disconnected clients without taking down the broker.

    Authentication failures and EOF are properties of an individual pipe
    client. Other accept errors indicate that the listener itself is unhealthy;
    fail once with a fixed code instead of retrying in a tight loop.
    """
    try:
        return await asyncio.to_thread(listener.accept)
    except (multiprocessing.connection.AuthenticationError, EOFError):
        return None
    except Exception:
        _raise("edge_broker_listener_failed")


async def serve() -> None:
    """Run the independent per-user Windows broker until its owner stops it."""
    diagnostics = None
    try:
        diagnostics = _BrokerDiagnostics(_paths().directory)
        diagnostics.start()
    except Exception:
        pass
    if not _enable_console_ctrl_c() and diagnostics is not None:
        try:
            diagnostics._emit("warning: console Ctrl+C initialization failed")
        except Exception:
            pass
    try:
        await _serve_with_diagnostics(diagnostics)
    except EdgeBrokerError as exc:
        if diagnostics is not None:
            diagnostics.transition("failed", exc.code)
        raise
    except Exception:
        if diagnostics is not None:
            diagnostics.transition("failed", "edge_broker_unavailable")
        raise


async def _serve_with_diagnostics(diagnostics: _BrokerDiagnostics | None) -> None:
    if os.name != "nt":
        _raise("edge_broker_windows_required")
    paths = _paths()
    try:
        paths.directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        _raise("edge_broker_storage_unavailable")
    instance_lock = _acquire_single_instance_lock(paths.directory)
    authkey = _load_or_create_authkey(paths)
    state = BrokerState(paths.state_file, diagnostics)
    dedicated_edge = DedicatedEdge()
    core = EdgeBrokerCore(state, opener=_dedicated_edge_opener(dedicated_edge))
    address = _validate_pipe_address(_pipe_address())
    listener = None
    try:
        listener = multiprocessing.connection.Listener(
            address=address,
            family="AF_PIPE",
            authkey=authkey,
        )
        _write_control_config(paths, address)
        tasks: set[asyncio.Task[None]] = set()
        while True:
            connection = await _accept_authenticated_client(listener)
            if connection is None:
                continue
            task = asyncio.create_task(_handle_client(connection, core))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        if listener is not None:
            try:
                listener.close()
            except Exception:
                pass
        await core.shutdown()
        try:
            _release_single_instance_lock(instance_lock)
        except Exception:
            pass


def main() -> None:
    # The pinned import path belongs to this broker, not Edge or its children.
    os.environ.pop("PYTHONPATH", None)
    os.environ.pop("PYTHONSAFEPATH", None)
    parser = argparse.ArgumentParser(prog="src.services.local_browser.cdp_broker")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--reset-state", action="store_true")
    mode.add_argument("--status", action="store_true")
    args = parser.parse_args()
    try:
        if args.reset_state:
            reset_state()
        elif args.status:
            print(json.dumps(asyncio.run(get_broker_status()), sort_keys=True, separators=(",", ":")))
        else:
            asyncio.run(serve())
    except EdgeBrokerError as exc:
        print(exc.code, file=sys.stderr)
        raise SystemExit(2) from None
    except Exception:
        # Driver, pipe, or operating-system errors can include private paths.
        print("edge_broker_unavailable", file=sys.stderr)
        raise SystemExit(2) from None
    except KeyboardInterrupt:
        raise SystemExit(0) from None


if __name__ == "__main__":
    main()
