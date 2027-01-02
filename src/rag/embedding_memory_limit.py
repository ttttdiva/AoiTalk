"""Hard commit limit for the private embedding worker process.

On 2026-11-15 the worker (CPU torch, fp32) committed about 195 GB of virtual memory while
embedding one Task description of ~120,000 tokens: the tokenizer has no maximum length
(``model_max_length`` is 1e30) and attention memory grows with the square of the sequence.
The system's 184 GB of commit was exhausted, PostgreSQL could not allocate shared memory and
the whole service went down.  Whatever a caller sends, this worker must fail alone: on
Windows it puts itself into a Job Object whose per-process commit limit makes the oversized
allocation raise ``MemoryError`` inside the worker (which answers "input too large") instead
of taking the machine with it.

This module is imported by the worker script (as a sibling top-level module, like
``embedding_identity``) and by the host.
"""

from __future__ import annotations

import os
import sys

COMMIT_LIMIT_ENV = "AOITALK_EMBEDDING_WORKER_COMMIT_LIMIT_BYTES"
DEFAULT_COMMIT_LIMIT_BYTES = 16 * 1024**3
MINIMUM_COMMIT_LIMIT_BYTES = 1024**3


def commit_limit_from_environment(environ=None) -> int | None:
    """The configured limit in bytes; ``None`` when disabled (``0``/``off``) or not applicable."""
    environ = os.environ if environ is None else environ
    raw = str(environ.get(COMMIT_LIMIT_ENV, "")).strip().lower()
    if raw in {"0", "off", "none", "disabled"}:
        return None
    if not raw:
        return DEFAULT_COMMIT_LIMIT_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_COMMIT_LIMIT_BYTES
    return max(MINIMUM_COMMIT_LIMIT_BYTES, value)


def limit_current_process_commit(limit_bytes: int | None) -> bool:
    """Put this process in a Job Object with a per-process commit limit.

    Returns whether a limit is in force.  Only Windows has this mechanism; elsewhere (and on
    any failure) the process simply runs without it.
    """
    if not limit_bytes or sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return False
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x00000100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.ProcessMemoryLimit = int(limit_bytes)
        if not kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits)  # JobObjectExtendedLimitInformation
        ):
            return False
        # The job handle is deliberately kept open for the life of the process.
        return bool(kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()))
    except Exception:
        return False
