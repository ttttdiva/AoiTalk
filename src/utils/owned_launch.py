"""Progress-aware startup waits and exact cleanup of AoiTalk-owned process trees.

2026-11-14 18:47 / 18:54: the disk was saturated, ``next start`` needed minutes
to load its config, the fixed 45 second wait declared the start failed, and the
rollback refused to stop the Next.js tree (a descendant had appeared after the
first identity snapshot).  The orphan then kept port 3002 and made the next
start fail as well.  This module is the shared, dependency-light answer:

* ``wait_for_listener`` waits for as long as the launched tree is alive and
  doing work, and fails at once when the launcher exited, a foreign process
  holds the port, or nothing has moved for a long time.
* ``terminate_live_tree`` / ``terminate_recorded_tree`` stop exactly the
  processes that provably belong to a launch; unrelated processes are never
  touched.
* ``LaunchRecordStore`` / ``reap_stale_launch`` persist who launched what, so
  the next start can remove the leftovers of a boot that is gone.

Only ``psutil`` and the standard library are imported, so ``main.py``'s service
manager and ``scripts/restart_aoitalk.py`` can both use it.
"""

from __future__ import annotations

import json
import logging
import math
import os
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import psutil

logger = logging.getLogger(__name__)

RECORD_SCHEMA = 1
# After a kill, a process object may linger briefly while its handles close.
KILL_GRACE_SECONDS = 10.0
SWEEP_ROUNDS = 3


# --------------------------------------------------------------------------- identity


def _is_windows() -> bool:
    return sys.platform == "win32"


def create_time_tolerance(*, lenient: bool = False) -> float:
    """How far two readings of one process's creation time may differ.

    Windows reads a FILETIME and is exact.  Linux/WSL2 derive it from ``btime``
    in ``/proc/stat`` (whole seconds, re-derived by every reader), so two
    processes can see the same process a second apart.  ``lenient`` is for the
    question "is this launcher still alive?", where a wrong "no" would stop the
    tree of a running boot.
    """
    if _is_windows():
        return 0.05
    return 10.0 if lenient else 2.0


def same_create_time(left: float, right: float, *, lenient: bool = False) -> bool:
    try:
        return abs(float(left) - float(right)) <= create_time_tolerance(lenient=lenient)
    except (TypeError, ValueError, OverflowError):
        return False


def canonical_path(value: object) -> str:
    text = str(value or "").strip().strip('"')
    if not text:
        return ""
    try:
        return os.path.normcase(os.path.abspath(os.path.normpath(text)))
    except (OSError, TypeError, ValueError):
        return ""


@dataclass(frozen=True)
class ProcessIdentity:
    """Immutable launch metadata of one process (a PID alone can be recycled)."""

    pid: int
    create_time: float
    parent_pid: int
    executable: str
    cwd: str
    command_line: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "create_time": self.create_time,
            "parent_pid": self.parent_pid,
            "executable": self.executable,
            "cwd": self.cwd,
            "command_line": list(self.command_line),
        }

    @classmethod
    def from_json(cls, data: Any) -> "ProcessIdentity":
        """Parse a stored identity; anything malformed raises ``ValueError``."""
        if not isinstance(data, dict):
            raise ValueError("identity is not an object")
        command_line = data.get("command_line")
        if not isinstance(command_line, list) or not all(isinstance(item, str) for item in command_line):
            raise ValueError("identity command_line is not a list of strings")
        executable, cwd = data.get("executable"), data.get("cwd")
        if not isinstance(executable, str) or not isinstance(cwd, str):
            raise ValueError("identity executable/cwd are not strings")
        create_time = _json_number(data.get("create_time"))
        if create_time <= 0:
            raise ValueError("identity create_time is not positive")
        pid, parent_pid = _json_int(data.get("pid")), _json_int(data.get("parent_pid"))
        if pid <= 0 or parent_pid < 0:
            raise ValueError("identity pid is out of range")
        return cls(pid, create_time, parent_pid, executable, cwd, tuple(command_line))


def _json_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("not a finite number")
    return number


def _json_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("not an integer")
    return value


def read_identity(pid: int) -> ProcessIdentity | None:
    """Read exact process metadata, returning ``None`` on any uncertainty."""
    try:
        process = psutil.Process(int(pid))
        if not process.is_running():
            return None
        created = float(process.create_time())
        if not math.isfinite(created) or created <= 0:
            return None
        executable = canonical_path(process.exe())
        cwd = canonical_path(process.cwd())
        command_line = tuple(str(value) for value in process.cmdline())
        parent_pid = int(process.ppid())
        if int(process.pid) <= 0 or parent_pid < 0 or not executable or not cwd:
            return None
        return ProcessIdentity(
            pid=int(process.pid),
            create_time=created,
            parent_pid=parent_pid,
            executable=executable,
            cwd=cwd,
            command_line=command_line,
        )
    except (psutil.Error, OSError, TypeError, ValueError, OverflowError):
        return None


def identity_matches(expected: ProcessIdentity, current: ProcessIdentity) -> bool:
    """Compare every reusable identity field except the mutable parent PID."""
    return (
        expected.pid == current.pid
        and same_create_time(expected.create_time, current.create_time)
        and expected.executable == current.executable
        and expected.cwd == current.cwd
        and expected.command_line == current.command_line
    )


def capture_tree(root_pid: int, *, strict: bool = False) -> tuple[ProcessIdentity, ...] | None:
    """The launcher and its current descendants, root first.

    ``strict`` returns ``None`` when any member cannot be read; otherwise an
    unreadable descendant (it may have just ended) is left out.
    """
    try:
        root = psutil.Process(int(root_pid))
        processes = [root, *root.children(recursive=True)]
    except (psutil.Error, OSError, TypeError, ValueError):
        return None
    identities: list[ProcessIdentity] = []
    for process in processes:
        identity = read_identity(int(process.pid))
        if identity is None:
            if strict or process is root:
                return None
            continue
        identities.append(identity)
    return tuple(identities)


def describe_process(pid: int) -> dict[str, Any]:
    """Name and cwd only: another application's command line may hold secrets."""
    try:
        process = psutil.Process(int(pid))
        name = process.name()
        try:
            cwd = process.cwd()
        except (psutil.Error, OSError):
            cwd = None
        return {"pid": int(pid), "name": name, "cwd": cwd}
    except (psutil.Error, OSError, ValueError):
        return {"pid": int(pid), "name": None, "cwd": None}


def listener_pids(port: int) -> set[int] | None:
    """PIDs listening on ``port``; ``None`` when the OS would not tell."""
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError):
        return None
    pids: set[int] = set()
    for connection in connections:
        if connection.status != psutil.CONN_LISTEN:
            continue
        if getattr(connection.laddr, "port", None) != port:
            continue
        if connection.pid is None:
            return None
        pids.add(int(connection.pid))
    return pids


def port_holders(*ports: int) -> list[dict[str, Any]]:
    """Who listens on the ports (for failure reports)."""
    holders: list[dict[str, Any]] = []
    for port in ports:
        pids = listener_pids(port)
        if pids is None:
            holders.append({"port": port, "pid": None, "name": "unknown"})
            continue
        for pid in sorted(pids):
            holders.append({"port": port, **describe_process(pid)})
    return holders


def is_port_open(host: str, port: int, timeout_seconds: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return True
    except OSError:
        return False


# --------------------------------------------------------------------------- progress


def tree_fingerprint(
    root_pids: Iterable[int],
    log_paths: Sequence[Path] = (),
    *,
    recursive: bool = True,
) -> tuple | None:
    """Everything that changes while a launched tree makes progress.

    CPU time, completed I/O operations, resident memory, threads, the member
    set, and the size of its log files.  A saturated disk delays every I/O but
    completions still arrive; a hung process changes none of these.  ``None``
    means the tree is gone.  ``recursive=False`` looks at the given processes
    only (a boot's own main.py, not the long-lived services it started).
    """
    members: list[psutil.Process] = []
    seen: set[int] = set()
    for root_pid in root_pids:
        try:
            root = psutil.Process(int(root_pid))
            candidates = [root, *root.children(recursive=True)] if recursive else [root]
        except (psutil.Error, OSError, ValueError):
            continue
        for process in candidates:
            if process.pid not in seen:
                seen.add(process.pid)
                members.append(process)
    if not members:
        return None
    rows: list[tuple[int, float]] = []
    cpu = 0.0
    io_operations = 0
    rss = 0
    threads = 0
    for process in members:
        try:
            with process.oneshot():
                times = process.cpu_times()
                cpu += float(times.user) + float(times.system)
                rss += int(process.memory_info().rss)
                threads += int(process.num_threads())
                rows.append((process.pid, round(process.create_time(), 3)))
                try:
                    counters = process.io_counters()
                    io_operations += (
                        int(counters.read_count) + int(counters.write_count) + int(counters.other_count)
                    )
                except (psutil.Error, AttributeError, NotImplementedError, OSError):
                    pass
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            rows.append((process.pid, 0.0))
    sizes = []
    for path in log_paths:
        try:
            sizes.append(Path(path).stat().st_size)
        except OSError:
            sizes.append(-1)
    return (tuple(sorted(rows)), round(cpu, 3), io_operations, rss // (256 * 1024), threads, tuple(sizes))


class ProgressTracker:
    """Remembers when a fingerprint last changed.  Unobservable means progressing."""

    def __init__(self, fingerprint: Callable[[], Any], *, clock: Callable[[], float] = time.monotonic):
        self._fingerprint = fingerprint
        self._clock = clock
        self.started = clock()
        self.last_change = self.started
        self._last: Any = object()

    def observe(self) -> bool:
        now = self._clock()
        try:
            current = self._fingerprint()
        except Exception:  # noqa: BLE001 - a failed observation is not evidence of a stall
            current = None
        changed = current is None or current != self._last
        self._last = current
        if changed:
            self.last_change = now
        return changed

    def idle_seconds(self) -> float:
        return self._clock() - self.last_change

    def elapsed(self) -> float:
        return self._clock() - self.started


@dataclass(frozen=True)
class WaitOutcome:
    """How a wait ended.  ``reason`` is machine readable, ``describe`` human readable."""

    ready: bool
    reason: str  # ready | launcher_exited | port_conflict | stalled | ceiling
    waited_seconds: float
    idle_seconds: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)

    def describe(self) -> str:
        waited = f"{self.waited_seconds:.0f}s"
        if self.reason == "ready":
            return f"listener ready after {waited}"
        if self.reason == "launcher_exited":
            return f"the launcher exited with code {self.detail.get('exit_code')} after {waited}"
        if self.reason == "port_conflict":
            holders = ", ".join(
                f"PID {holder.get('pid')} ({holder.get('name')}, cwd {holder.get('cwd')})"
                for holder in self.detail.get("holders", [])
            )
            return (
                f"port {self.detail.get('port')} is held by {holders or 'another process'} "
                f"outside the launched process tree (waited {waited})"
            )
        if self.reason == "stalled":
            return (
                f"no process activity for {self.idle_seconds:.0f}s "
                f"(limit {self.detail.get('stall_seconds'):.0f}s, waited {waited}, "
                f"tree pids {self.detail.get('tree_pids')})"
            )
        return (
            f"still not listening after {waited} (ceiling {self.detail.get('ceiling_seconds'):.0f}s, "
            f"last activity {self.idle_seconds:.0f}s ago, tree pids {self.detail.get('tree_pids')})"
        )


def _tree_pids(root_pid: int) -> set[int]:
    try:
        root = psutil.Process(int(root_pid))
        return {int(root.pid), *(int(child.pid) for child in root.children(recursive=True))}
    except (psutil.Error, OSError, ValueError):
        return set()


def wait_for_listener(
    launcher: Any,
    host: str,
    port: int,
    *,
    stall_seconds: float,
    ceiling_seconds: float,
    log_paths: Sequence[Path] = (),
    poll_seconds: float = 0.5,
    stable_seconds: float = 1.0,
    conflict_seconds: float = 1.0,
    probe: Callable[[str, int], bool] = is_port_open,
    listeners: Callable[[int], set[int] | None] = listener_pids,
    tree_pids: Callable[[int], set[int]] = _tree_pids,
    fingerprint: Callable[[Iterable[int], Sequence[Path]], Any] = tree_fingerprint,
    on_wait: Callable[[float, float], None] | None = None,
    heartbeat_seconds: float = 30.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> WaitOutcome:
    """Wait for ``launcher``'s tree to listen on ``port``.

    There is no fixed start-up deadline.  The wait lasts while the launcher is
    alive and its tree keeps changing (see ``tree_fingerprint``).  It ends at
    once when the launcher exited, when a process outside the launched tree
    holds the port, or when nothing has changed for ``stall_seconds``;
    ``ceiling_seconds`` bounds the whole wait.  ``on_wait(elapsed, idle)`` is
    called every ``heartbeat_seconds`` so a long start leaves a trace.
    """
    tracker = ProgressTracker(lambda: fingerprint([launcher.pid], log_paths), clock=clock)
    open_since: float | None = None
    conflict_since: float | None = None
    last_heartbeat = tracker.started
    while True:
        now = clock()
        if on_wait is not None and now - last_heartbeat >= heartbeat_seconds:
            last_heartbeat = now
            on_wait(tracker.elapsed(), tracker.idle_seconds())
        exit_code = launcher.poll()
        if exit_code is not None:
            return WaitOutcome(False, "launcher_exited", tracker.elapsed(), tracker.idle_seconds(),
                               {"exit_code": exit_code})
        tracker.observe()
        if probe(host, port):
            open_since = open_since if open_since is not None else now
            members = tree_pids(launcher.pid)
            owners = listeners(port)
            if owners and members and not (owners & members):
                conflict_since = conflict_since if conflict_since is not None else now
                if now - conflict_since >= conflict_seconds:
                    return WaitOutcome(
                        False, "port_conflict", tracker.elapsed(), tracker.idle_seconds(),
                        {"port": port, "holders": [describe_process(pid) for pid in sorted(owners)]},
                    )
            else:
                conflict_since = None
                if now - open_since >= stable_seconds:
                    return WaitOutcome(True, "ready", tracker.elapsed(), tracker.idle_seconds(),
                                       {"listener_pids": sorted(owners or ())})
        else:
            open_since = None
            conflict_since = None
        if tracker.idle_seconds() >= stall_seconds:
            return WaitOutcome(False, "stalled", tracker.elapsed(), tracker.idle_seconds(),
                               {"stall_seconds": stall_seconds,
                                "tree_pids": sorted(tree_pids(launcher.pid))})
        if tracker.elapsed() >= ceiling_seconds:
            return WaitOutcome(False, "ceiling", tracker.elapsed(), tracker.idle_seconds(),
                               {"ceiling_seconds": ceiling_seconds,
                                "tree_pids": sorted(tree_pids(launcher.pid))})
        sleep(poll_seconds)


@dataclass(frozen=True)
class ProgressWait:
    value: Any
    reason: str  # ready | no_process | stalled | ceiling
    waited_seconds: float
    idle_seconds: float


def wait_while_progressing(
    done: Callable[[], Any],
    fingerprint: Callable[[], Any],
    *,
    alive: Callable[[], bool],
    stall_seconds: float,
    ceiling_seconds: float,
    poll_seconds: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> ProgressWait:
    """Wait until ``done()`` returns a truthy value, for as long as ``alive()`` and progressing."""
    tracker = ProgressTracker(fingerprint, clock=clock)
    while True:
        value = done()
        if value:
            return ProgressWait(value, "ready", tracker.elapsed(), tracker.idle_seconds())
        if not alive():
            return ProgressWait(None, "no_process", tracker.elapsed(), tracker.idle_seconds())
        tracker.observe()
        if tracker.idle_seconds() >= stall_seconds:
            return ProgressWait(None, "stalled", tracker.elapsed(), tracker.idle_seconds())
        if tracker.elapsed() >= ceiling_seconds:
            return ProgressWait(None, "ceiling", tracker.elapsed(), tracker.idle_seconds())
        sleep(poll_seconds)


# --------------------------------------------------------------------------- termination


# ``predicate(identity, parent_created)``: whether an unrecorded process whose
# (recorded) parent was created at ``parent_created`` is part of the launch.
MemberPredicate = Callable[["ProcessIdentity", float], bool]


@dataclass
class TerminationReport:
    killed: list[int] = field(default_factory=list)
    survivors: list[int] = field(default_factory=list)
    skipped: list[int] = field(default_factory=list)  # identity did not match: not ours
    # Everything left alone because it could not be proven ours, with the reason
    # (``pid_reused``, ``identity_changed``, ``unreadable``, ``parent_pid_reused``,
    # ``parent_unreadable``).  An orphan left behind is less harmful than a wrong kill.
    kept: list[dict[str, Any]] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.survivors


def _depth(pid: int, parents: dict[int, int]) -> int:
    depth = 0
    seen: set[int] = set()
    while pid in parents and pid not in seen:
        seen.add(pid)
        pid = parents[pid]
        depth += 1
    return depth


def _leaf_first(pids: Iterable[int], parents: dict[int, int]) -> list[int]:
    return sorted(pids, key=lambda pid: _depth(pid, parents), reverse=True)


def _kill_if_same(pid: int, create_time: float) -> bool:
    """Kill ``pid`` only while it is still the process created at ``create_time``."""
    try:
        process = psutil.Process(pid)
        if not same_create_time(process.create_time(), create_time):
            return False
        process.kill()
        return True
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError):
        return False


def _is_gone(pid: int, create_time: float) -> bool:
    try:
        process = psutil.Process(pid)
        if not same_create_time(process.create_time(), create_time):
            return True
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError):
        return False


def _wait_gone(targets: dict[int, float], timeout: float, *, sleep=time.sleep, clock=time.monotonic) -> list[int]:
    """Block until the targets ended; return the pids still alive."""
    deadline = clock() + timeout
    pending = dict(targets)
    while pending:
        pending = {pid: created for pid, created in pending.items() if not _is_gone(pid, created)}
        if not pending or clock() >= deadline:
            break
        sleep(0.05)
    return sorted(pending)


def _ppid_map() -> dict[int, int]:
    """``{pid: parent pid}`` of every process in one call.

    A per-process scan (``process_iter`` with ``create_time``) costs about 30 ms
    for each process Windows will not open, 20 seconds for a whole machine.
    """
    try:
        return dict(psutil._psplatform.ppid_map())  # noqa: SLF001 - the one-shot map psutil itself uses
    except Exception:  # noqa: BLE001 - not available on this platform/version
        return {process.pid: process.ppid() for process in psutil.process_iter()}


def _parent_standing(pid: int, recorded_created: float) -> str:
    """What is at ``pid`` now compared with the member recorded at ``recorded_created``.

    ``same`` (alive, its children are really its children), ``gone`` (dead: its
    orphans keep its PID as their parent), ``other`` (the PID was reused by an
    unrelated process) or ``unknown`` (the OS would not tell).
    """
    try:
        current = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return "gone"
    except (psutil.Error, OSError):
        return "unknown"
    return "same" if same_create_time(recorded_created, current) else "other"


def _discover_descendants(
    known: dict[int, float],
    predicate: MemberPredicate | None,
    report: TerminationReport | None = None,
) -> list[ProcessIdentity]:
    """Alive processes below ``known`` members that no snapshot lists (transitively).

    A process counts only when its parent PID is a known member that is older
    than it, and (when given) ``predicate`` also accepts its identity.  A parent
    PID that now belongs to a different, living process (or that the OS will not
    describe) contributes nothing: its children cannot be told from the new
    owner's.  Those are recorded in ``report.kept``.
    """
    children: dict[int, list[int]] = {}
    for pid, ppid in _ppid_map().items():
        children.setdefault(ppid, []).append(pid)
    found: list[ProcessIdentity] = []
    seen = set(known)
    frontier = dict(known)
    while frontier:
        following: dict[int, float] = {}
        for parent_pid, parent_created in frontier.items():
            candidates = [pid for pid in children.get(parent_pid, ()) if pid not in seen]
            if not candidates:
                continue
            standing = _parent_standing(parent_pid, parent_created)
            if standing in ("other", "unknown"):
                if report is not None:
                    entry = {
                        "pid": parent_pid,
                        "reason": "parent_pid_reused" if standing == "other" else "parent_unreadable",
                        "children": sorted(candidates),
                    }
                    if entry not in report.kept:  # the sweep looks at the same parents again
                        report.kept.append(entry)
                continue
            for pid in candidates:
                identity = read_identity(pid)
                if (
                    identity is None
                    or identity.create_time < parent_created - create_time_tolerance()
                    or (predicate is not None and not predicate(identity, parent_created))
                ):
                    continue
                seen.add(pid)
                found.append(identity)
                following[pid] = identity.create_time
        frontier = following
    return found


def _kill_identities(identities: Sequence[ProcessIdentity], report: TerminationReport) -> None:
    """Kill processes whose identity was just read, leaf first, and wait for them."""
    parents = {identity.pid: identity.parent_pid for identity in identities}
    by_pid = {identity.pid: identity for identity in identities}
    targets: dict[int, float] = {}
    for pid in _leaf_first(by_pid, parents):
        identity = by_pid[pid]
        if _kill_if_same(identity.pid, identity.create_time):
            report.killed.append(identity.pid)
            targets[identity.pid] = identity.create_time
        else:
            report.survivors.append(identity.pid)
    report.survivors.extend(_wait_gone(targets, KILL_GRACE_SECONDS))


def _sweep(
    known: dict[int, float],
    predicate: MemberPredicate | None,
    report: TerminationReport,
    *,
    rounds: int = SWEEP_ROUNDS,
) -> None:
    """Stop descendants spawned after the last snapshot of ``known`` members."""
    for _ in range(rounds):
        found = _discover_descendants(known, predicate, report)
        if not found:
            return
        _kill_identities(found, report)
        known.update({identity.pid: identity.create_time for identity in found})


def terminate_live_tree(
    root_pid: int,
    *,
    predicate: MemberPredicate | None = None,
) -> TerminationReport:
    """Stop a launcher that the caller still holds (its PID cannot be recycled) and its tree.

    Every descendant of a live, caller-owned root is the caller's own.  Children
    that appear while the tree is being stopped are swept afterwards; those must
    also satisfy ``predicate`` because their parents are already gone.
    """
    report = TerminationReport()
    try:
        root = psutil.Process(int(root_pid))
        members = [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return report
    except (psutil.Error, OSError, ValueError):
        report.survivors.append(int(root_pid))
        return report
    created: dict[int, float] = {}
    parents: dict[int, int] = {}
    for member in members:
        try:
            created[member.pid] = member.create_time()
            parents[member.pid] = member.ppid()
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            created[member.pid] = 0.0
    targets: dict[int, float] = {}
    for pid in _leaf_first(created, parents):
        if _kill_if_same(pid, created[pid]):
            report.killed.append(pid)
            targets[pid] = created[pid]
        else:
            report.survivors.append(pid)
    report.survivors.extend(_wait_gone(targets, KILL_GRACE_SECONDS))
    _sweep({pid: value for pid, value in created.items() if value > 0}, predicate, report)
    return report


def terminate_recorded_tree(
    records: Sequence[ProcessIdentity],
    *,
    predicate: MemberPredicate | None,
) -> TerminationReport:
    """Stop recorded members that are still the same processes, then their stray children.

    Children that the snapshot does not list are looked up before any member
    dies (an orphan can no longer be traced to its parent on every platform) and
    must satisfy ``predicate``; a recorded PID that now belongs to another
    process yields none.  What is left alone is listed in ``report.kept``.
    """
    report = TerminationReport()
    known = {record.pid: record.create_time for record in records}
    strays = _discover_descendants(known, predicate, report)
    matched: list[ProcessIdentity] = []
    for record in records:
        current = read_identity(record.pid)
        if current is None:
            if not _is_gone(record.pid, record.create_time):
                report.skipped.append(record.pid)  # alive but unreadable: not provably ours
                report.kept.append({"pid": record.pid, "reason": "unreadable"})
        elif identity_matches(record, current):
            matched.append(record)
        else:
            report.skipped.append(record.pid)
            same_process = same_create_time(record.create_time, current.create_time)
            report.kept.append({"pid": record.pid, "reason": "identity_changed" if same_process else "pid_reused"})
    _kill_identities([*strays, *matched], report)
    _sweep(known, predicate, report)
    return report


def kill_listed_trees(pids: Iterable[int]) -> TerminationReport:
    """Kill each process and its whole tree (for main.py leftovers the caller identified)."""
    report = TerminationReport()
    for pid in pids:
        partial = terminate_live_tree(pid)
        report.killed.extend(partial.killed)
        report.survivors.extend(partial.survivors)
        report.skipped.extend(partial.skipped)
        report.kept.extend(partial.kept)
    return report


# --------------------------------------------------------------------------- records


@dataclass(frozen=True)
class LaunchRecord:
    role: str
    port: int
    host: str
    owner: ProcessIdentity
    launched_at: float
    members: tuple[ProcessIdentity, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": RECORD_SCHEMA,
            "role": self.role,
            "port": self.port,
            "host": self.host,
            "owner": self.owner.to_json(),
            "launched_at": self.launched_at,
            "members": [member.to_json() for member in self.members],
        }

    @classmethod
    def from_json(cls, data: Any) -> "LaunchRecord":
        """Parse a stored record; anything malformed raises ``ValueError``."""
        if not isinstance(data, dict):
            raise ValueError("launch record is not an object")
        if data.get("schema") != RECORD_SCHEMA:
            raise ValueError("unsupported launch record schema")
        role, host, members = data.get("role"), data.get("host"), data.get("members")
        if not isinstance(role, str) or not isinstance(host, str) or not isinstance(members, list):
            raise ValueError("launch record fields have the wrong type")
        port = _json_int(data.get("port"))
        if not 0 < port < 65536:
            raise ValueError("launch record port is out of range")
        return cls(
            role=role,
            port=port,
            host=host,
            owner=ProcessIdentity.from_json(data.get("owner")),
            launched_at=_json_number(data.get("launched_at")),
            members=tuple(ProcessIdentity.from_json(item) for item in members),
        )


class LaunchRecordStore:
    """One JSON file per launched role and port, written atomically."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def path(self, role: str, port: int) -> Path:
        return self.directory / f"{role}-{int(port)}.json"

    def write(self, record: LaunchRecord) -> None:
        target = self.path(record.role, record.port)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(record.to_json(), ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, target)

    def read(self, role: str, port: int) -> LaunchRecord | None:
        """The stored record, or ``None`` (no record, an unreadable file, a malformed one).

        Never raises: a broken record must not stop a rollback or a shutdown.  A
        malformed record is discarded; one that merely could not be read right now
        (a locked file) is left for the next attempt.
        """
        target = self.path(role, port)
        try:
            raw = target.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("Launch record %s could not be read: %s", target, type(exc).__name__)
            return None
        try:
            return LaunchRecord.from_json(json.loads(raw.decode("utf-8")))
        except Exception as exc:  # noqa: BLE001 - any malformed content means "no record"
            logger.warning("Malformed launch record %s was discarded: %s", target, type(exc).__name__)
            self.remove(role, port)
            return None

    def remove(self, role: str, port: int) -> None:
        try:
            self.path(role, port).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("Launch record %s could not be removed: %s", self.path(role, port), exc)


def current_identity() -> ProcessIdentity | None:
    return read_identity(os.getpid())


def owner_is_alive(owner: ProcessIdentity) -> bool:
    """Whether the process that made a record (identified by PID and creation time) still runs.

    Only a PID that no longer exists, or that now belongs to a process created at
    a clearly different time, counts as gone.  Anything the OS will not tell
    (access denied, an unreadable command line) counts as alive: the record's
    tree is then left alone rather than stopped under a running boot.
    """
    try:
        process = psutil.Process(owner.pid)
        created = float(process.create_time())
    except psutil.NoSuchProcess:
        return False
    except Exception:  # noqa: BLE001 - cannot tell: alive
        return True
    if not math.isfinite(created):
        return True
    if not same_create_time(owner.create_time, created, lenient=True):
        return False
    try:
        return process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except Exception:  # noqa: BLE001
        return True


@dataclass
class ReapReport:
    outcome: str  # none | owner_alive | reaped
    termination: TerminationReport = field(default_factory=TerminationReport)


def reap_stale_launch(
    store: LaunchRecordStore,
    role: str,
    port: int,
    *,
    predicate: Callable[[ProcessIdentity], bool] | None,
) -> ReapReport:
    """Stop what a launcher that no longer exists left behind.

    A record whose owner process is still alive (or cannot be told apart from
    one) belongs to a running boot and is left alone.  Otherwise the recorded
    members that are provably the same processes (PID, creation time,
    executable, cwd and command line) are stopped together with their stray
    children, and only those whose parent is still provably the recorded member
    or gone; nothing else is touched.
    """
    record = store.read(role, port)
    if record is None:
        return ReapReport("none")
    if owner_is_alive(record.owner):
        return ReapReport("owner_alive")
    termination = terminate_recorded_tree(record.members, predicate=predicate)
    if termination.clean:
        # Members that no longer match were recycled PIDs, not ours: the record is spent.
        store.remove(role, port)
    return ReapReport("reaped", termination)
