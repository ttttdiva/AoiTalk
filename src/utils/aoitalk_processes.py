"""Find and stop AoiTalk main.py processes of one checkout (one boot at a time).

A previous boot can close its ports and still keep running its background
workers (2026-10-30 13:30: PID 57800 survived its shutdown).  Restarts wait for
the process itself, and a new boot stops such a leftover before it starts.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

import psutil

from src.runtime_paths import home_for
from src.utils.owned_launch import tree_fingerprint, wait_while_progressing

logger = logging.getLogger(__name__)


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left)) == os.path.normcase(str(right))


_INTERPRETER = re.compile(r"pythonw?(?:[23](?:\.\d+){0,2}[td]?)?(?:\.exe)?", re.IGNORECASE)
_PYTHON_FLAGS = re.compile(r"-[bBdEIOPqRsSuv]+")


class BootIdentityError(RuntimeError):
    """A captured process can no longer be identified as the intended boot."""


def _script_of(process: psutil.Process) -> Path | None:
    """Read Python's file operand, never a filename passed to a tool or job.

    Both the venv redirector and the actual interpreter use this form. Do
    not resolve arbitrary arguments as filesystem paths (including UNC).
    """
    args = iter(process.cmdline()[1:])
    for argument in args:
        if argument == "--":
            argument = next(args, "")
            break
        if not argument.startswith("-"):
            break
        if argument in ("-X", "-W", "--check-hash-based-pycs"):
            next(args, None)
        elif not (_PYTHON_FLAGS.fullmatch(argument) or argument.startswith(("-X", "-W"))):
            # Module, stdin, inline command, interactive or unknown interpreter.
            return None
    else:
        return None
    path = Path(argument)
    if path.name.lower() not in ("main.py", "restart_aoitalk.py"):
        return None
    if not path.is_absolute():
        path = Path(process.cwd()) / path
    return Path(os.path.normpath(path))


def _matches(process: psutil.Process, name: str | None, target: Path) -> bool:
    if not _INTERPRETER.fullmatch(name or ""):
        return False
    script = _script_of(process)
    return script is not None and _same_path(script, target)


def main_processes(main_py: Path, *, exclude: set[int] = frozenset()) -> list[psutil.Process]:
    """Top-most processes running ``main_py``; a venv launcher hides its interpreter child."""
    target = main_py.resolve()
    found: dict[int, psutil.Process] = {}
    for process in psutil.process_iter(["name"]):
        if process.pid in exclude:
            continue
        try:
            if _matches(process, process.info["name"], target):
                found[process.pid] = process
        except (psutil.Error, OSError):
            continue
    tops = []
    for process in found.values():
        try:
            if process.ppid() not in found:
                tops.append(process)
        except psutil.Error:
            continue
    return tops


def own_lineage() -> set[int]:
    """This process and its ancestors (the venv launcher runs main.py too)."""
    pids = {os.getpid()}
    try:
        pids.update(parent.pid for parent in psutil.Process().parents())
    except psutil.Error:
        pass
    return pids


def _owned_children(process: psutil.Process, main_py: Path | None) -> list[psutil.Process]:
    """Keep the independent Web restart worker and its descendants alive.

    CREATE_BREAKAWAY_FROM_JOB separates the Windows job, but the OS parent
    link still points to the old backend. A recursive PID walk also sees the
    restart worker's venv redirector and any helpers it starts.
    """
    home = home_for(main_py.parent) if main_py else None
    worker = home / "scripts/restart_aoitalk.py" if home else None
    kt = home / "apps/terrarium/venv/Scripts" if home else None
    protected = {os.getpid()}
    by_parent: dict[int, list[int]] = {}
    children = process.children(recursive=True)
    for child in children:
        try:
            by_parent.setdefault(child.ppid(), []).append(child.pid)
            if worker and _matches(child, child.name(), worker):
                protected.add(child.pid)
            # KT owns its own server, its shells and their CLIs. BREAKAWAY
            # separates jobs on Windows but preserves the parent PID chain.
            elif kt and child.name().lower() in ("kt.exe", "python.exe", "pythonw.exe"):
                args = child.cmdline()
                if args and Path(args[0]).parent == kt:
                    protected.add(child.pid)
        except (psutil.Error, OSError):
            protected.add(child.pid)
    # A redirector between the backend and this operator (a published release's
    # venv python) must survive too: ending it ends the operator.
    protected |= own_lineage() & {child.pid for child in children}
    pending = list(protected)
    while pending:
        for pid in by_parent.get(pending.pop(), ()):
            if pid not in protected:
                protected.add(pid)
                pending.append(pid)
    return [child for child in children if child.pid not in protected]


def kill_tree(
    process: psutil.Process, *, timeout: float = 15, main_py: Path | None = None
) -> None:
    """Stop a captured tree only if the original PID and file identity still agree."""
    try:
        if not process.is_running():
            return  # exited or PID reused
        if process.pid == os.getpid():
            raise BootIdentityError("現在の操作プロセスは終了できません")
        if main_py is not None:
            main_py = main_py.resolve()
            if not _matches(process, process.name(), main_py):
                raise BootIdentityError("対象の main.py を再確認できません")
        members = [process, *_owned_children(process, main_py)]
    except psutil.NoSuchProcess:
        return
    except (psutil.Error, OSError) as error:
        raise BootIdentityError("対象プロセスの所有者を再確認できません") from error
    for member in members:
        try:
            member.kill()  # psutil rechecks creation time to guard against PID reuse.
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(members, timeout=timeout)


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


# Keep the same startup ceiling across native and previous backend generations.
STARTING_BOOT_MAX_AGE_SECONDS = 1500.0
# A boot this young is starting by definition: it is still importing (slowly, on
# a loaded disk) and has not yet pointed ``latest.log`` at its own log, so the
# pointer still names the previous boot's, possibly finished, log.
STARTING_BOOT_YOUNG_SECONDS = 120.0
# A fresh log remains a sign of progress even when a dependency is slow.
STARTING_BOOT_LOG_FRESH_SECONDS = 120.0
# A quiet boot (no recent log) is still starting while its process works.
STARTING_BOOT_OBSERVE_SECONDS = 3.0
_SHUTDOWN_LOG_MARKERS = (
    "starting graceful shutdown", "Stopping Axum server", "Stopping FastAPI server",
)
_LOG_TAIL_BYTES = 65536
_APP_LOG_NAME = re.compile(r"^app_(\d{8}_\d{6})\.log$")


def newest_app_log(main_py: Path) -> Path | None:
    pointer = home_for(main_py.parent) / "logs" / "app" / "latest.log"
    try:
        text = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(text) if text else None


def _log_started_at(log: Path) -> float | None:
    """When the boot that owns ``log`` began (``app_<YYYYmmdd_HHMMSS>.log``), local time."""
    match = _APP_LOG_NAME.match(log.name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d_%H%M%S").timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def boot_members(process: psutil.Process, main_py: Path) -> list[psutil.Process]:
    """``process`` and the descendants that run ``main_py`` (a venv launcher hides its interpreter)."""
    members = [process]
    target = main_py.resolve()
    try:
        children = process.children(recursive=True)
    except (psutil.Error, OSError):
        return members
    for child in children:
        try:
            if _matches(child, child.name(), target):
                members.append(child)
        except (psutil.Error, OSError):
            continue
    return members


def boot_progress_fingerprint(
    processes: Iterable[psutil.Process],
    main_py: Path,
    *,
    log: Path | None = None,
    frontend_pids: Sequence[int] = (),
):
    """What changes while a boot starts: its own main.py, its startup log, its Next.js launcher.

    The long-lived services a boot started (Qdrant, llama.cpp, ...) are left out
    on purpose: they keep running and changing while a hung boot waits for them,
    which would hide the hang until the ceiling.  The Next.js launcher's tree is
    included because that is where a slow ``next start`` works.
    """
    pids = [member.pid for process in processes for member in boot_members(process, main_py)]
    own = tree_fingerprint(pids, [log] if log else [], recursive=False) if pids else None
    frontend = tree_fingerprint(frontend_pids) if frontend_pids else None
    return own, frontend


def _boot_is_working(
    process: psutil.Process,
    main_py: Path,
    seconds: float,
    sleep: Callable[[float], None],
) -> bool:
    """Whether the boot's own processes change over ``seconds`` (a quiet log is not a stopped boot)."""
    pids = [member.pid for member in boot_members(process, main_py)]
    first = tree_fingerprint(pids, recursive=False)
    if first is None:
        return False
    sleep(seconds)
    return tree_fingerprint(pids, recursive=False) != first


def boot_is_starting(
    process: psutil.Process,
    main_py: Path,
    *,
    now: float | None = None,
    observe_seconds: float = STARTING_BOOT_OBSERVE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Whether ``process`` is a boot that has not finished starting (not a leftover).

    A leftover outlived its own shutdown: it is old, its own log ended with the
    shutdown, or it has done nothing for a long time.  Anything else is
    starting, so a doubtful boot is never stopped:

    * an unreadable process, and one younger than ``STARTING_BOOT_YOUNG_SECONDS``
      (``latest.log`` may still name the previous boot's log);
    * one whose own log (named after its start, never an older boot's) is fresh;
    * one whose log is quiet or missing while the process itself keeps changing.
    """
    now = time.time() if now is None else now
    try:
        created = float(process.create_time())
    except Exception:  # noqa: BLE001 - cannot tell: not provably a leftover
        return True
    age = now - created
    if age >= STARTING_BOOT_MAX_AGE_SECONDS:
        return False
    if age < STARTING_BOOT_YOUNG_SECONDS:
        return True
    log = newest_app_log(main_py)
    started = _log_started_at(log) if log is not None else None
    if log is not None and started is not None and started >= created - 2.0:
        # The log is this boot's own (it began after the process did).
        try:
            fresh = now - log.stat().st_mtime <= STARTING_BOOT_LOG_FRESH_SECONDS
            with log.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - _LOG_TAIL_BYTES))
                tail = handle.read().decode("utf-8", errors="replace")
        except OSError:
            return True
        if any(marker in tail for marker in _SHUTDOWN_LOG_MARKERS):
            return False
        if fresh:
            return True
    return _boot_is_working(process, main_py, observe_seconds, sleep)


def stop_previous_boot(
    main_py: Path,
    ports: tuple[int, ...],
    *,
    grace_seconds: float = 90,
    stall_seconds: float = 300,
    ceiling_seconds: float = STARTING_BOOT_MAX_AGE_SECONDS,
    frontend_port: int | None = None,
) -> list[int]:
    """Stop another boot of ``main_py`` that holds none of ``ports``.

    One that serves the ports is a running AoiTalk and is left to the
    existing-instance check.  One without them is either still starting or a
    leftover that outlived its shutdown.  A boot is given ``grace_seconds`` to
    bind; after that it is still waited for while it is provably starting
    (``boot_is_starting``) and it keeps changing (its own main.py, its log and,
    when ``frontend_port`` is given, its Next.js launcher; see
    ``boot_progress_fingerprint``), up to ``stall_seconds`` of no activity or
    ``ceiling_seconds`` in total.  The leftover is killed with its children.
    Returns the killed PIDs.
    """
    deadline = time.monotonic() + grace_seconds
    others = main_processes(main_py, exclude=own_lineage())
    while others and time.monotonic() < deadline:
        if any(_listening(port) for port in ports):
            return []
        time.sleep(2)
        others = [process for process in others if process.is_running()]
    starting = [process for process in others if boot_is_starting(process, main_py)]
    if starting and not any(_listening(port) for port in ports):
        def running() -> list[psutil.Process]:
            return [process for process in starting if process.is_running()]

        def fingerprint():
            frontend_pids: Sequence[int] = ()
            if frontend_port is not None:
                from src.utils.frontend_launch import frontend_launcher_pids

                frontend_pids = frontend_launcher_pids(home_for(main_py.parent), frontend_port)
            return boot_progress_fingerprint(
                running(), main_py, log=newest_app_log(main_py), frontend_pids=frontend_pids
            )

        wait_while_progressing(
            lambda: any(_listening(port) for port in ports) or not running(),
            fingerprint,
            alive=lambda: bool(running()),
            stall_seconds=stall_seconds,
            ceiling_seconds=ceiling_seconds,
        )
        others = [process for process in others if process.is_running()]
    if not others or any(_listening(port) for port in ports):
        return []
    killed = [process.pid for process in others]
    logger.warning("前の boot の main.py (PID %s) がポートを閉じたまま残っていたため、終了させます", killed)
    for process in others:
        kill_tree(process, main_py=main_py)
    return killed
