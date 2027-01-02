"""The Next.js launch of one AoiTalk checkout: its record, its identity, its leftovers.

Light on imports (no ``service_manager``) so that ``main.py``'s start and
``scripts/restart_aoitalk.py`` use the same definition of "a Next.js process
that this checkout launched".
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path, PureWindowsPath
from typing import Callable

from src.utils.logging_config import FILE_ONLY_LOG_EXTRA
from src.utils.owned_launch import (
    LaunchRecordStore,
    ProcessIdentity,
    ReapReport,
    canonical_path,
    create_time_tolerance,
    identity_matches,
    is_port_open,
    read_identity,
    reap_stale_launch,
)

logger = logging.getLogger(__name__)

FRONTEND_ROLE = "frontend"
LAUNCH_RECORD_DIR_ENV = "AOITALK_OWNED_LAUNCH_DIR"
DEFAULT_FRONTEND_HOST = "127.0.0.1"
PORT_RELEASE_SECONDS = 10.0
# A console host is created together with the console process it serves.
CONSOLE_HOST_WINDOW_SECONDS = 10.0
_CONSOLE_HOST_DIRECTORIES = frozenset({"system32", "syswow64"})


def launch_record_store(project_root: Path) -> LaunchRecordStore:
    override = os.environ.get(LAUNCH_RECORD_DIR_ENV, "").strip()
    directory = Path(override) if override else project_root / "cache/owned_launch"
    return LaunchRecordStore(directory)


def is_console_host_of(identity: ProcessIdentity, parent_created: float) -> bool:
    """Whether ``identity`` is the console host that was created with a parent made at ``parent_created``.

    CREATE_NEW_CONSOLE adds a ``conhost.exe`` (a child of the console process)
    that shows nothing of Next in its cwd or command line.  It is accepted only
    as the Windows console host and only when it was created together with its
    parent: a console host that appeared later belongs to somebody else, and
    killing it closes that console and every process in it.
    """
    executable = PureWindowsPath(identity.executable)  # a Windows binary: judged by its Windows path anywhere
    if executable.name.casefold() != "conhost.exe" or executable.parent.name.casefold() not in _CONSOLE_HOST_DIRECTORIES:
        return False
    delay = identity.create_time - parent_created
    return -create_time_tolerance() <= delay <= CONSOLE_HOST_WINDOW_SECONDS


def next_member_predicate(
    frontend_dir: Path, port: int, host: str
) -> Callable[[ProcessIdentity, float], bool]:
    """Whether an unrecorded process is part of this checkout's Next.js launch.

    Used only for children that appeared after the last snapshot of a launch
    whose members are known (``parent_created`` is when the recorded parent was
    created): the cwd, port and host must all match, or it must be the console
    host created with its parent.
    """
    expected_cwd = canonical_path(frontend_dir)
    port_marker = str(int(port))
    host_marker = str(host).casefold()

    def predicate(identity: ProcessIdentity, parent_created: float) -> bool:
        name = PureWindowsPath(identity.executable).name.casefold()
        if name == "conhost.exe":
            return is_console_host_of(identity, parent_created)
        if identity.cwd != expected_cwd:
            return False
        if name in {"tee", "tee.exe"}:
            return True
        command = " ".join(identity.command_line).casefold()
        return (
            port_marker in command
            and host_marker in command
            and any(token in command for token in ("next", "npm"))
        )

    return predicate


def frontend_launcher_pids(project_root: Path, port: int) -> list[int]:
    """The recorded Next.js launcher of this checkout, while it is still that very process.

    What a boot's start progress can be read from: the launcher's tree is where
    a slow ``next start`` works.  Empty when nothing is recorded or the record
    is stale or unreadable.
    """
    try:
        record = launch_record_store(project_root).read(FRONTEND_ROLE, int(port))
        if record is None or not record.members:
            return []
        launcher = record.members[0]
        current = read_identity(launcher.pid)
        return [launcher.pid] if current is not None and identity_matches(launcher, current) else []
    except Exception:  # noqa: BLE001 - progress observation only
        return []


def _wait_port_closed(port: int, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not is_port_open("127.0.0.1", port):
            return True
        time.sleep(0.1)
    return not is_port_open("127.0.0.1", port)


def reap_stale_frontend(project_root: Path, port: int, host: str | None = None) -> ReapReport:
    """Remove the Next.js leftovers of an earlier boot that no longer exists.

    Only processes recorded by an AoiTalk boot that is gone are stopped.  A
    listener that no record proves is never touched; the existing-instance
    check then refuses to start and says who holds the port.  ``host`` defaults
    to the host the record was written with.
    """
    store = launch_record_store(project_root)
    if host is None:
        record = store.read(FRONTEND_ROLE, int(port))
        host = record.host if record is not None else DEFAULT_FRONTEND_HOST
    report = reap_stale_launch(
        store, FRONTEND_ROLE, int(port),
        predicate=next_member_predicate(project_root / "frontend", port, host),
    )
    if report.outcome == "reaped":
        termination = report.termination
        log = logger.warning if termination.killed or termination.survivors else logger.info
        log(
            "Stopped Next.js leftovers of a boot that no longer exists: "
            "killed=%s survivors=%s not_ours=%s kept=%s",
            termination.killed, termination.survivors, termination.skipped, termination.kept,
            extra=FILE_ONLY_LOG_EXTRA,
        )
        if termination.killed:
            _wait_port_closed(int(port), PORT_RELEASE_SECONDS)
    elif report.outcome == "owner_alive":
        logger.info(
            "Next.js launch record of port %s left alone: the boot that made it is alive "
            "(or cannot be told apart from a live one)", port, extra=FILE_ONLY_LOG_EXTRA,
        )
    return report
