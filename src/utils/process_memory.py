"""Cheap process and system memory observations for stall diagnostics.

A garbage collection of a multi-GB heap that touches pages the operating system has taken
away from the process (trimmed working set, memory pressure) waits for them to be read
back; the process's page-fault counter then jumps.  Putting the counters next to a slow
collection tells "paging" from "finalizer blocked in a system call" from "plain traversal".

Nothing here raises: an unavailable counter is reported as ``None``.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass

GIB = 1024**3

#: A collection that faulted at least this many pages per second was waiting for pages.
HEAVY_PAGING_FAULTS_PER_SECOND = 5000.0
#: Below this duration the per-second rate is noise (a 50 ms collection touching 2k pages reads as
#: 40k/s), so no paging verdict is given.
PAGING_VERDICT_MIN_SECONDS = 0.5


@dataclass(frozen=True)
class MemorySample:
    taken_at: float  # time.perf_counter()
    working_set: int | None
    private: int | None
    page_faults: int | None
    system_available: int | None = None
    commit_free: int | None = None


def _system_counters() -> tuple[int | None, int | None]:
    """Physical memory available and commit still free, machine-wide (Windows)."""
    if sys.platform != "win32":
        try:
            import psutil

            return int(psutil.virtual_memory().available), None
        except Exception:
            return None, None
    try:
        import ctypes

        class PerformanceInfo(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("CommitTotal", ctypes.c_size_t),
                ("CommitLimit", ctypes.c_size_t),
                ("CommitPeak", ctypes.c_size_t),
                ("PhysicalTotal", ctypes.c_size_t),
                ("PhysicalAvailable", ctypes.c_size_t),
                ("SystemCache", ctypes.c_size_t),
                ("KernelTotal", ctypes.c_size_t),
                ("KernelPaged", ctypes.c_size_t),
                ("KernelNonpaged", ctypes.c_size_t),
                ("PageSize", ctypes.c_size_t),
                ("HandleCount", ctypes.c_ulong),
                ("ProcessCount", ctypes.c_ulong),
                ("ThreadCount", ctypes.c_ulong),
            ]

        info = PerformanceInfo()
        info.cb = ctypes.sizeof(info)
        if not ctypes.WinDLL("psapi").GetPerformanceInfo(ctypes.byref(info), info.cb):
            return None, None
        page = int(info.PageSize)
        return (
            int(info.PhysicalAvailable) * page,
            max(0, int(info.CommitLimit) - int(info.CommitTotal)) * page,
        )
    except Exception:
        return None, None


_process = None


def sample(*, system: bool = False) -> MemorySample:
    """Current process counters (about 2 microseconds); ``system=True`` adds machine-wide ones."""
    global _process
    working_set = private = faults = None
    try:
        if _process is None:
            import psutil

            _process = psutil.Process()
        info = _process.memory_info()
        working_set = int(info.rss)
        private = int(getattr(info, "private", getattr(info, "vms", 0)))
        faults = getattr(info, "num_page_faults", None)
        faults = int(faults) if faults is not None else None
    except Exception:
        pass
    available = commit_free = None
    if system:
        available, commit_free = _system_counters()
    return MemorySample(time.perf_counter(), working_set, private, faults, available, commit_free)


def _gib(value: int | None) -> str:
    return "?" if value is None else f"{value / GIB:.2f}"


def describe_pause(before: MemorySample | None, after: MemorySample | None, elapsed: float) -> str:
    """One fragment for a GC-pause warning: page faults, working set, private bytes, system memory."""
    if before is None or after is None:
        return "memory counters unavailable"
    parts = []
    if before.page_faults is not None and after.page_faults is not None:
        delta = max(0, after.page_faults - before.page_faults)
        window = max(after.taken_at - before.taken_at, elapsed, 1e-6)
        rate = delta / window
        if window < PAGING_VERDICT_MIN_SECONDS:
            parts.append(f"page faults +{delta} (too short for a paging verdict)")
        else:
            verdict = "heavy paging" if rate >= HEAVY_PAGING_FAULTS_PER_SECOND else "light paging"
            parts.append(f"page faults +{delta} ({rate:.0f}/s, {verdict})")
    parts.append(f"working set {_gib(before.working_set)}->{_gib(after.working_set)} GiB")
    parts.append(f"private {_gib(before.private)}->{_gib(after.private)} GiB")
    if after.system_available is not None or after.commit_free is not None:
        parts.append(
            f"system available {_gib(after.system_available)} GiB, commit free {_gib(after.commit_free)} GiB"
        )
    return ", ".join(parts)
