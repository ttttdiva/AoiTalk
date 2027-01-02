"""Explicit, process-owned Qdrant lifecycle; never install or take over.

Two runtimes share this manager: the local Docker container (Linux and
Windows/WSL) and the native Windows qdrant.exe process. Storage and a
verified official image/binary are prepared separately. A new process never
adopts an orphan container or a foreign process; it can remove an exact
managed container only after proving its owner is dead, and it only ever
terminates the native process it started itself.

Windows native stop is a terminate, not a graceful shutdown: qdrant.exe
does not exit cleanly on Ctrl+Break (STATUS_CONTROL_C_EXIT, no normal
shutdown log). WAL recovery on the next start is the safety net.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import ctypes
from contextlib import contextmanager
import hashlib
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

import psutil

from src.runtime_paths import HOME_ROOT
from ..utils import qdrant_readiness


logger = logging.getLogger(__name__)
_LABEL = "io.aoitalk.qdrant."
_SOCKET = "unix:///var/run/docker.sock"
_DOCKER_ENV = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
# OS environment allowlist for a native child: only what qdrant needs to
# resolve DLLs and temp paths. API keys, tokens, and unapproved QDRANT__*
# values are never inherited; Qdrant needs no credentials. Explicit plan
# settings are added on top by _native_environment().
_NATIVE_ENV_ALLOWLIST = frozenset({"SYSTEMROOT", "TEMP", "TMP", "PATH"})
_OWNED_EMBEDDING_COLLECTION = re.compile(
    r"^aoitalk_(?:docs|knowledge|media|conversation_memory)__eg2_[0-9a-f]{16}$"
)
_CONTAINER_NAME_CONFLICT = re.compile(
    r"(?:already\s+in\s+use|name\s+.*(?:conflict|already)|conflict.*name)",
    re.IGNORECASE,
)
_LIFETIME_RECOVERY_ATTEMPTS = 2
_LIFETIME_RECOVERY_DELAY_SECONDS = 0.2
_LIFETIME_RECOVERY_IO_TIMEOUT_SECONDS = 2.0
_ORPHAN_REMOVAL_TIMEOUT_SECONDS = 5.0
# Native Windows runtime: official qdrant.exe v1.16.3, the same version as
# the Docker image. Digests are verified against the GitHub release asset.
_QDRANT_NATIVE_VERSION = "1.16.3"
_QDRANT_NATIVE_ZIP_SHA256 = "a1159282922776a05bdeaad9e90c85d8d1ca0bc90d9e5e4add56133e15748753"
_QDRANT_NATIVE_EXE_SHA256 = "ca7e66811b2ff66d2c226bee60098b9f28a9f34e643ddf6f617b31293a47266a"
_QDRANT_NATIVE_EXE_NAME = "qdrant.exe"
# Native stop is a terminate, not a graceful shutdown: qdrant.exe does not
# exit cleanly on Ctrl+Break (STATUS_CONTROL_C_EXIT, no normal shutdown
# log). Wait, then kill; WAL recovery on the next start is the safety net.
_NATIVE_STOP_TIMEOUT_SECONDS = 15.0
_NATIVE_KILL_TIMEOUT_SECONDS = 5.0

# Windows Job Object: a native child is born into a manager-owned job
# with KILL_ON_JOB_CLOSE, so an abnormal parent exit terminates the child
# instead of orphaning it into the next start's bind conflict. Only the
# child started by this manager is ever put in the job; no unrelated
# process is touched. Python 3.12's subprocess.Popen has no
# lpAttributeList/job_list parameter (verified at runtime), so a minimal
# Win32 helper (CreateProcessW + STARTUPINFOEX +
# PROC_THREAD_ATTRIBUTE_JOB_LIST, Windows 10+) spawns the child already
# in the job. There is no fallback to a post-spawn AssignProcessToJobObject:
# Microsoft documents that a parent dying between spawn and assignment
# still orphans the child, even with CREATE_SUSPENDED. A job creation or
# membership failure is a start failure (fail closed), never a warning.
# The parent's security token and other processes are never changed.
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOBOBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOBOBJECT_BASIC_PROCESS_ID_LIST = 3
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_CREATE_NO_WINDOW = 0x08000000
_STARTF_USESTDHANDLES = 0x00000100
_STILL_ACTIVE = 259
_WAIT_TIMEOUT = 0x00000102
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80


class _JobObjectBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JobObjectIoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _JobObjectExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobObjectBasicLimitInformation),
        ("IoInfo", _JobObjectIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_KERNEL32: object | None = None


def _kernel32():
    """Return the Win32 kernel32 API with explicit 64-bit signatures.

    ctypes.windll defaults would truncate 64-bit HANDLEs to c_int and hide
    failures, so every function used here declares its argtypes, restype,
    and use_last_error explicitly.
    """
    global _KERNEL32
    if _KERNEL32 is not None:
        return _KERNEL32
    if sys.platform != "win32":
        raise QdrantLaunchError("native runtimeはWindows専用です")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
    ]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.QueryInformationJobObject.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.QueryInformationJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.InitializeProcThreadAttributeList.restype = ctypes.c_int
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
    ]
    kernel32.UpdateProcThreadAttribute.restype = ctypes.c_int
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None
    kernel32.CreateProcessW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_wchar_p,
        ctypes.c_void_p, ctypes.POINTER(_ProcessInformation),
    ]
    kernel32.CreateProcessW.restype = ctypes.c_int
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.TerminateProcess.restype = ctypes.c_int
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.GetExitCodeProcess.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.DuplicateHandle.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32, ctypes.c_int,
        ctypes.c_uint32,
    ]
    kernel32.DuplicateHandle.restype = ctypes.c_int
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    _KERNEL32 = kernel32
    return kernel32


def _create_kill_on_close_job() -> int | None:
    """Create a Job Object that kills its processes when the handle closes."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = _kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JobObjectExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job, _JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except (AttributeError, OSError):
        return None


def _assign_process_to_job(job: int | None, process: object) -> bool:
    """Assign one owned child process to a Job Object. Never touches others.

    Kept as a tested primitive only; the start path uses creation-time
    membership (_spawn_native) instead, so a parent dying between spawn and
    assignment cannot orphan the child.
    """
    if not job:
        return False
    handle = getattr(process, "_handle", None)
    if not handle:
        return False
    try:
        return bool(_kernel32().AssignProcessToJobObject(job, handle))
    except (AttributeError, OSError):
        return False


class _JobObjectBasicProcessIdList(ctypes.Structure):
    _fields_ = [
        ("NumberOfAssignedProcesses", ctypes.c_uint32),
        ("NumberOfProcessIdsInList", ctypes.c_uint32),
        ("ProcessIdList", ctypes.c_uint32 * 256),
    ]


def _job_contains_process(job: int | None, pid: int) -> bool:
    """Return True when the given PID is a member of the Job Object."""
    if not job or sys.platform != "win32":
        return False
    try:
        kernel32 = _kernel32()
        info = _JobObjectBasicProcessIdList()
        length = ctypes.c_uint32(0)
        ok = kernel32.QueryInformationJobObject(
            job, _JOBOBJECT_BASIC_PROCESS_ID_LIST,
            ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(length),
        )
        if not ok:
            return False
        return pid in info.ProcessIdList[: info.NumberOfProcessIdsInList]
    except (AttributeError, OSError):
        return False


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", ctypes.c_uint32),
        ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32),
        ("dwYSize", ctypes.c_uint32),
        ("dwXCountChars", ctypes.c_uint32),
        ("dwYCountChars", ctypes.c_uint32),
        ("dwFillAttribute", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16),
        ("cbReserved2", ctypes.c_uint16),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", ctypes.c_void_p),
        ("hStdOutput", ctypes.c_void_p),
        ("hStdError", ctypes.c_void_p),
    ]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", _StartupInfo),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", ctypes.c_void_p),
        ("hThread", ctypes.c_void_p),
        ("dwProcessId", ctypes.c_uint32),
        ("dwThreadId", ctypes.c_uint32),
    ]


class _Win32Process:
    """Minimal Popen-compatible wrapper for a process born into a job.

    The kernel handles are shared between the watcher thread (which waits
    for the exit) and stop() (which terminates and closes). Every wait,
    poll, and terminate duplicates the process handle first, so a
    concurrent close can never invalidate an operation in progress; the
    duplicate keeps the kernel object alive and is closed by its owner.
    close() itself is guarded by a lock and idempotent, so two closers
    cannot double-close. No lock is held during a wait, so terminate()
    is never blocked by an unbounded wait.
    """

    def __init__(self, info: _ProcessInformation, command: list[str]) -> None:
        self._handle = info.hProcess
        self._thread_handle = info.hThread
        self.pid = info.dwProcessId
        self.args = command
        self.returncode: int | None = None
        self._close_lock = threading.Lock()

    def _duplicate_process_handle(self) -> int | None:
        """Return a private duplicate of the process handle, or None.

        The duplicate is owned by the caller and must be closed. None
        means the process was already closed; no kernel call is made then.
        """
        with self._close_lock:
            handle = self._handle
            if not handle:
                return None
            kernel32 = _kernel32()
            current = kernel32.GetCurrentProcess()
            duplicated = ctypes.c_void_p(0)
            ok = kernel32.DuplicateHandle(
                current, handle, current, ctypes.byref(duplicated),
                0, False, 0x00000002,  # DUPLICATE_SAME_ACCESS, not inherited
            )
            if not ok:
                raise OSError(f"DuplicateHandle failed: {ctypes.get_last_error()}")
            return int(duplicated.value)

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        duplicated = self._duplicate_process_handle()
        if duplicated is None:
            return self.returncode
        try:
            code = ctypes.c_uint32()
            if not _kernel32().GetExitCodeProcess(duplicated, ctypes.byref(code)):
                raise OSError(f"GetExitCodeProcess failed: {ctypes.get_last_error()}")
            if code.value == _STILL_ACTIVE:
                return None
            self.returncode = code.value
            return self.returncode
        finally:
            _kernel32().CloseHandle(duplicated)

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is not None:
            return self.returncode
        duplicated = self._duplicate_process_handle()
        if duplicated is None:
            raise OSError("native process handle is already closed")
        try:
            ms = _INFINITE if timeout is None else max(0, int(timeout * 1000))
            result = _kernel32().WaitForSingleObject(duplicated, ms)
            if result == _WAIT_TIMEOUT:
                raise subprocess.TimeoutExpired(self.args, timeout)
            if result != _WAIT_OBJECT_0:
                raise OSError(f"WaitForSingleObject failed: {ctypes.get_last_error()}")
            code = self.poll()
            return code if code is not None else 0
        finally:
            _kernel32().CloseHandle(duplicated)

    def terminate(self) -> None:
        duplicated = self._duplicate_process_handle()
        if duplicated is None:
            raise OSError("native process handle is already closed")
        try:
            if not _kernel32().TerminateProcess(duplicated, 1):
                raise OSError(f"TerminateProcess failed: {ctypes.get_last_error()}")
        finally:
            _kernel32().CloseHandle(duplicated)

    def kill(self) -> None:
        self.terminate()

    def close(self) -> None:
        # Take the handles and null them out under the lock, so a second
        # closer (the watcher and stop() can race here) sees None and
        # becomes a no-op. The CloseHandle calls run after the lock is
        # released; the handles are owned by this close() call by then.
        with self._close_lock:
            handles = (self._thread_handle, self._handle)
            self._thread_handle = None
            self._handle = None
        if sys.platform == "win32":
            kernel32 = _kernel32()
            for handle in handles:
                if handle:
                    kernel32.CloseHandle(handle)


def _close_native_process(process: object) -> None:
    """Close a Win32-spawned process handle; a no-op for Popen stand-ins."""
    close = getattr(process, "close", None)
    if callable(close) and isinstance(process, _Win32Process):
        close()


def _inheritable_duplicate(handle: int) -> int:
    """Return an inheritable duplicate of a process/file handle."""
    kernel32 = _kernel32()
    current = kernel32.GetCurrentProcess()
    duplicated = ctypes.c_void_p(0)
    ok = kernel32.DuplicateHandle(
        current, handle, current, ctypes.byref(duplicated),
        0, True, 0x00000002,  # DUPLICATE_SAME_ACCESS
    )
    if not ok:
        raise OSError(f"DuplicateHandle failed: {ctypes.get_last_error()}")
    return int(duplicated.value)


def _spawn_native(
    command: list[str],
    *,
    env: dict[str, str],
    log_handle,
    cwd: str,
    job: int | None,
) -> _Win32Process:
    """Spawn a native child already belonging to the manager Job Object.

    CreateProcessW with PROC_THREAD_ATTRIBUTE_JOB_LIST makes the child a
    job member at creation, so no window exists where a dying parent
    orphans it. PROC_THREAD_ATTRIBUTE_HANDLE_LIST additionally limits
    handle inheritance to the 2 dedicated handles (stdin NUL + log file);
    no other inheritable parent handle reaches the child. A missing job,
    a spawn failure, or a failed membership check is a start failure
    (fail closed): the child is terminated and never published as ready.
    If the child cannot be confirmed dead after a membership failure,
    _UnconfirmedChildError carries the live process to the caller instead
    of closing the only handle to it.
    """
    if sys.platform != "win32":
        raise QdrantLaunchError("native runtimeはWindows専用です")
    if not job:
        raise QdrantLaunchError(
            "native QdrantのJob Objectを作成できません。起動を中止します"
        )
    kernel32 = _kernel32()
    import msvcrt

    env_block = "".join(f"{key}={value}\0" for key, value in env.items()) + "\0"
    env_buffer = ctypes.create_unicode_buffer(env_block)
    log_handle_value = msvcrt.get_osfhandle(log_handle.fileno())
    duplicated: list[int] = []
    try:
        out_handle = _inheritable_duplicate(log_handle_value)
        duplicated.append(out_handle)
        with open(os.devnull, "rb") as null_in:
            in_handle = _inheritable_duplicate(msvcrt.get_osfhandle(null_in.fileno()))
            duplicated.append(in_handle)
            size = ctypes.c_size_t(0)
            kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
            attr_list = ctypes.create_string_buffer(size.value)
            if not kernel32.InitializeProcThreadAttributeList(
                attr_list, 2, 0, ctypes.byref(size)
            ):
                raise QdrantLaunchError(
                    "Job Objectのattribute listを作成できません。起動を中止します"
                )
            try:
                job_value = ctypes.c_void_p(job)
                if not kernel32.UpdateProcThreadAttribute(
                    attr_list, 0, _PROC_THREAD_ATTRIBUTE_JOB_LIST,
                    ctypes.byref(job_value), ctypes.sizeof(job_value), None, None,
                ):
                    raise QdrantLaunchError(
                        "Job Objectへの生成時所属を設定できません。起動を中止します"
                    )
                # Only the 2 dedicated handles (stdin NUL + log file) may be
                # inherited: without HANDLE_LIST, bInheritHandles=True would
                # also pass any other inheritable parent handle to the child.
                handles = (ctypes.c_void_p * 2)(in_handle, out_handle)
                if not kernel32.UpdateProcThreadAttribute(
                    attr_list, 0, _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                    ctypes.byref(handles), ctypes.sizeof(handles), None, None,
                ):
                    raise QdrantLaunchError(
                        "継承handleの限定を設定できません。起動を中止します"
                    )
                startup = _StartupInfoEx()
                startup.StartupInfo.cb = ctypes.sizeof(startup)
                startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
                startup.StartupInfo.hStdInput = in_handle
                startup.StartupInfo.hStdOutput = out_handle
                startup.StartupInfo.hStdError = out_handle
                startup.lpAttributeList = ctypes.cast(attr_list, ctypes.c_void_p)
                info = _ProcessInformation()
                cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
                flags = (
                    _EXTENDED_STARTUPINFO_PRESENT
                    | _CREATE_UNICODE_ENVIRONMENT
                    | _CREATE_NO_WINDOW
                )
                ok = kernel32.CreateProcessW(
                    None, cmdline, None, None, True, flags,
                    env_buffer, cwd, ctypes.byref(startup), ctypes.byref(info),
                )
                if not ok:
                    raise QdrantLaunchError(
                        "native Qdrant processを起動できません "
                        f"(Win32 error {ctypes.get_last_error()})"
                    )
                process = _Win32Process(info, command)
            finally:
                kernel32.DeleteProcThreadAttributeList(attr_list)
    finally:
        for handle in duplicated:
            kernel32.CloseHandle(handle)
    if not _job_contains_process(job, process.pid):
        try:
            process.terminate()
            process.wait(timeout=5)
        except Exception as exc:  # noqa: BLE001 - death unconfirmed
            # The child may still be alive: hand the live handle to the
            # caller so a later stop() can verify and terminate it. Closing
            # here would lose the only handle to a live process.
            raise _UnconfirmedChildError(
                "native Qdrant processをJob Objectへ所属させられず、"
                "終了も確認できません。live handleを保持します",
                process,
            ) from exc
        _close_native_process(process)
        raise QdrantLaunchError(
            "native Qdrant processをJob Objectへ所属させられません。起動を中止します"
        )
    return process

# Readiness on the DrvFS storage took 17-33 s on 2026-10-30 and grows with the
# collections; 30 s failed a restart.  The 85 supervisor allows 180 s per start.
_READINESS_TIMEOUT_SECONDS = 90.0
# Background start retries; the last delay repeats until AoiTalk stops.
_RETRY_DELAYS_SECONDS = (10.0, 30.0, 60.0, 120.0, 300.0)
_ENVIRONMENT = (
    "QDRANT__SERVICE__HOST=0.0.0.0",  # Container only; published host is 127.0.0.1.
    "QDRANT__SERVICE__HTTP_PORT=6333",
    "QDRANT__SERVICE__ENABLE_TLS=false",
    "QDRANT__SERVICE__ENABLE_CORS=false",
    "QDRANT__CLUSTER__ENABLED=false",
    "QDRANT__TELEMETRY_DISABLED=true",
    "QDRANT__STORAGE__SNAPSHOTS_PATH=/qdrant/storage/snapshots",
    # The managed Windows/WSL storage is a DrvFS bind mount.  Keep snapshot
    # archive temp files on Linux ext4 so metadata operations do not fail with
    # Qdrant's `failed to query metadata of file` error during backup/restore.
    "QDRANT__STORAGE__TEMP_PATH=/tmp/aoitalk-qdrant-snapshots-temp",
)


class QdrantLaunchError(RuntimeError):
    """No fallback endpoint or storage is safe for this launch."""


class QdrantOwnershipError(QdrantLaunchError):
    """The inspected container no longer matches this manager's ownership."""

class _UnconfirmedChildError(QdrantLaunchError):
    """A child whose death could not be confirmed, carrying the process.

    The caller must register the process as degraded (never close it)
    so a later stop() can verify and terminate it.
    """

    def __init__(self, detail: str, process) -> None:
        super().__init__(detail)
        self.process = process




@dataclass
class _Lifetime:
    process: subprocess.Popen
    generation: int = 0
    stopping: threading.Event = field(default_factory=threading.Event)
    status_lock: threading.Lock = field(default_factory=threading.Lock)
    failure: str | None = None


@dataclass(frozen=True)
class LaunchPlan:
    image: str | None
    storage_path: str
    port: int
    wsl_distribution: str | None = None
    runtime: str = "docker"
    binary: str | None = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def docker(self) -> list[str]:
        if self.runtime != "docker":
            raise QdrantLaunchError("Docker command is only available for docker runtime plans")
        command = ["docker", "--host", _SOCKET]
        if self.wsl_distribution:
            prefix = ["wsl.exe", "--distribution", self.wsl_distribution, "--exec", "env"]
            for name in _DOCKER_ENV:
                prefix.extend(["-u", name])
            return prefix + command
        return command


def _environment_for_plan(plan: LaunchPlan) -> tuple[str, ...]:
    """Return the exact Qdrant environment owned by one launch plan."""
    return _ENVIRONMENT

def _native_validate_storage(storage: str, *, repo_root: Path | None = None) -> None:
    """Validate a Windows absolute storage directory for native runtime.

    Storage is limited to a real directory strictly under the canonical
    repo `data/` directory. Resolving the path first rejects junction and
    symlink escapes out of the repo, and arbitrary Windows absolute paths
    are refused. The repo root defaults to the repo holding this module.
    """
    if not isinstance(storage, str):
        raise QdrantLaunchError("native storage_pathは正規化済みWindows絶対ディレクトリが必要です")
    normalized = str(PureWindowsPath(storage))
    parsed = PureWindowsPath(normalized)
    if (
        not parsed.is_absolute()
        or not re.fullmatch(r"[A-Za-z]:", parsed.drive)
        or ".." in parsed.parts
        or any(c in normalized for c in (",", "\n", "\r", "\0", '"', "*", "?", "<", ">", "|"))
    ):
        raise QdrantLaunchError("native storage_pathは正規化済みWindows絶対ディレクトリが必要です")
    if not Path(normalized).is_dir():
        raise QdrantLaunchError("native storage_pathは既存ディレクトリで指定してください")
    root = (repo_root or _native_repo_root()).resolve()
    data_root = root / "data"
    try:
        resolved = Path(normalized).resolve(strict=True)
    except OSError as exc:
        raise QdrantLaunchError("native storage_pathは既存ディレクトリで指定してください") from exc
    if resolved == data_root or not resolved.is_relative_to(data_root):
        raise QdrantLaunchError("native storage_pathはrepo内のdata以下のディレクトリで指定してください")


def _native_environment(plan: LaunchPlan) -> dict[str, str]:
    """Return the exact Qdrant environment for a native Windows launch plan."""
    storage = str(PureWindowsPath(plan.storage_path))
    return {
        "QDRANT__SERVICE__HOST": "127.0.0.1",
        "QDRANT__SERVICE__HTTP_PORT": str(plan.port),
        "QDRANT__SERVICE__ENABLE_TLS": "false",
        "QDRANT__SERVICE__ENABLE_CORS": "false",
        "QDRANT__CLUSTER__ENABLED": "false",
        "QDRANT__TELEMETRY_DISABLED": "true",
        "QDRANT__STORAGE__STORAGE_PATH": storage,
        "QDRANT__STORAGE__SNAPSHOTS_PATH": storage + "\\snapshots",
        "QDRANT__STORAGE__TEMP_PATH": storage + "\\temp",
    }


def _native_command(plan: LaunchPlan, *, binary: str | None = None, config_path: str | None = None) -> list[str]:
    """Return the native qdrant.exe command for one launch plan."""
    exe = binary if binary is not None else plan.binary
    if exe is None:
        raise QdrantLaunchError("native runtimeにはqdrant.exeのパスが必要です")
    command = [exe]
    if config_path is not None:
        command += ["--config-path", config_path]
    return command + ["--disable-telemetry"]


def _native_binary_sha256(path: str) -> str:
    """Stream-hash a binary without loading it fully into RAM."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _NativeBinaryLock:
    """Hold a qdrant.exe open with share-read while it is verified.

    On Windows, CreateFileW with FILE_SHARE_READ blocks other processes
    from writing to or renaming the file while the handle is held, so the
    verified binary cannot be swapped between the hash check and the
    spawn. Reading and executing the file still work (verified by probe).
    On other platforms this is a no-op context manager.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self.handle: int | None = None

    def __enter__(self) -> "_NativeBinaryLock":
        if sys.platform == "win32":
            handle = _kernel32().CreateFileW(
                self.path, _GENERIC_READ, _FILE_SHARE_READ, None,
                _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None,
            )
            # CreateFileW fails with INVALID_HANDLE_VALUE (-1), which is
            # truthy as c_void_p; only NULL/None would be falsy.
            if not handle or handle == ctypes.c_void_p(-1).value:
                raise QdrantLaunchError("native binaryを検証用に開けません")
            self.handle = int(handle)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.handle:
            _kernel32().CloseHandle(self.handle)
            self.handle = None


@contextmanager
def _native_verified_binary(binary: str):
    """Verify qdrant.exe under a share-read lock; yield the resolved path.

    Order is deliberate: the SHA256 is confirmed BEFORE --version is ever
    executed, so an unverified binary is never run. The lock is held from
    before the hash until the caller spawns, closing the window where the
    verified file could be swapped before startup.
    """
    if not isinstance(binary, str) or PureWindowsPath(binary).name.lower() != _QDRANT_NATIVE_EXE_NAME:
        raise QdrantLaunchError("native binaryはqdrant.exeのパスで指定してください")
    try:
        resolved = Path(binary).resolve(strict=True)
    except OSError as exc:
        raise QdrantLaunchError("native binaryのqdrant.exeが見つかりません。prepareを先に行ってください") from exc
    if resolved.name.lower() != _QDRANT_NATIVE_EXE_NAME or not resolved.is_file():
        raise QdrantLaunchError("native binaryは検証済みqdrant.exeの実体パスで指定してください")
    with _NativeBinaryLock(str(resolved)):
        if _native_binary_sha256(str(resolved)) != _QDRANT_NATIVE_EXE_SHA256:
            raise QdrantLaunchError("native binaryのSHA256が検証済み公式qdrant.exeと一致しません")
        version = _native_binary_version(str(resolved))
        if version != f"qdrant {_QDRANT_NATIVE_VERSION}":
            raise QdrantLaunchError(f"native binaryのversionが{_QDRANT_NATIVE_VERSION}ではありません: {version}")
        yield str(resolved)


def _native_temp_dir(plan: LaunchPlan | None) -> str:
    """Repo-internal dedicated temp for a native child.

    The managed storage temp for a launch plan; a repo-internal fallback
    for the --version probe, which has no plan. The directory is created
    so TEMP/TMP never points at a missing path.
    """
    if plan is not None:
        temp = Path(plan.storage_path) / "temp"
    else:
        temp = _native_repo_root() / "data" / "qdrant-temp"
    temp.mkdir(parents=True, exist_ok=True)
    return str(PureWindowsPath(str(temp)))


def _native_child_env(plan: LaunchPlan | None = None) -> dict[str, str]:
    """Return the OS environment a native child may inherit.

    Allowlist only: SystemRoot/TEMP/TMP/PATH for DLL and temp resolution.
    API keys, tokens, and unapproved QDRANT__* values are never inherited;
    Qdrant needs no credentials. The --version probe and the spawn share
    this helper so neither path leaks a secret. TEMP/TMP are never
    inherited from the parent (they could point Qdrant's generic temp at
    D:/Temp or AppData); they are set explicitly to the repo-internal
    dedicated temp, the same directory QDRANT__STORAGE__TEMP_PATH uses.
    """
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in _NATIVE_ENV_ALLOWLIST
    }
    if plan is not None:
        environment.update(_native_environment(plan))
    temp = _native_temp_dir(plan)
    environment["TEMP"] = temp
    environment["TMP"] = temp
    return environment


def _native_binary_version(path: str) -> str:
    """Return the first line of `qdrant.exe --version` output."""
    try:
        result = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=30,
            env=_native_child_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QdrantLaunchError(f"native binaryのversionを確認できません: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise QdrantLaunchError("native binaryのversion確認が失敗しました")
    lines = result.stdout.strip().splitlines()
    if not lines:
        raise QdrantLaunchError("native binaryのversion出力が空です")
    return lines[0].strip()


def _native_verify_binary(binary: str) -> str:
    """Verify a qdrant.exe immediately before execution; return its resolved path.

    This is the same locked check as _native_verified_binary: the path is
    normalized (resolving symlinks/junctions), the resolved name must
    still be qdrant.exe, the SHA256 is confirmed against the verified
    official release, and only then is `--version` run (an unverified
    binary is never executed). A share-read lock is held from before the
    hash until the version check returns, so the verified file cannot be
    swapped between the hash and the version call; the spawn path holds
    the same lock until the child is created, leaving no re-check-only
    race in the whole verify -> version -> spawn window.
    """
    with _native_verified_binary(binary) as resolved:
        return resolved


def _native_repo_root() -> Path:
    """Return the canonical repo root holding this module."""
    return HOME_ROOT


def _native_config_yaml(plan: LaunchPlan) -> str:
    """Return the exact owned YAML for one native launch plan.

    Paths are JSON double-quoted scalars (valid YAML): a `#` in a path
    stays a path character instead of starting a comment, quotes and
    backslashes are escaped, and non-ASCII (e.g. Japanese) is kept
    literally and written as UTF-8.
    """
    storage = str(PureWindowsPath(plan.storage_path)).replace("\\", "/")
    quoted = json.dumps(storage, ensure_ascii=False)
    snapshots = json.dumps(f"{storage}/snapshots", ensure_ascii=False)
    temp = json.dumps(f"{storage}/temp", ensure_ascii=False)
    return (
        "# Managed by AoiTalk; do not edit. Regenerated on every native start.\n"
        "service:\n"
        "  host: 127.0.0.1\n"
        f"  http_port: {plan.port}\n"
        "  grpc_port: null\n"
        "  enable_tls: false\n"
        "  enable_cors: false\n"
        "cluster:\n"
        "  enabled: false\n"
        "telemetry_disabled: true\n"
        "storage:\n"
        f"  storage_path: {quoted}\n"
        f"  snapshots_path: {snapshots}\n"
        f"  temp_path: {temp}\n"
    )


def _native_write_config(plan: LaunchPlan) -> str:
    """Write the owned YAML atomically into storage; return its path."""
    target = Path(plan.storage_path) / "qdrant-managed.yaml"
    content = _native_config_yaml(plan)
    try:
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(target)
    except OSError as exc:
        raise QdrantLaunchError("native Qdrantのowned設定を書き込めません") from exc
    return str(target)


def _uses_wsl_drvfs_storage(plan: LaunchPlan) -> bool:
    """Return whether a Windows WSL plan binds a DrvFS drive mount."""
    return bool(
        plan.wsl_distribution
        and re.match(r"^/mnt/[A-Za-z](?:/|$)", plan.storage_path)
    )


def _apply_drvfs_optimizer_override(plan: LaunchPlan) -> None:
    """Persistently disable Qdrant optimizers for known DrvFS collections.

    Qdrant 1.16.3 accepts the typed zero in its collection PATCH API and
    persists it.  The node-level ``optimizers_overwrite`` setting does not
    update an existing collection's UpdateHandler after restart, so this
    narrow collection-config operation is required for a DrvFS bind mount.
    Only the already-owned local-managed endpoint is reached by callers.
    """
    if not _uses_wsl_drvfs_storage(plan):
        return
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(plan.endpoint + "/collections", timeout=5) as response:
            if response.status != 200:
                raise QdrantLaunchError("Qdrant collection一覧を確認できません")
            listing = json.loads(response.read(64 * 1024))
        entries = (listing.get("result") or {}).get("collections")
        if not isinstance(entries, list):
            raise QdrantLaunchError("Qdrant collection一覧の形式が不正です")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
                raise QdrantLaunchError("Qdrant collection名の形式が不正です")
            if not _OWNED_EMBEDDING_COLLECTION.fullmatch(entry["name"]):
                continue
            request = Request(
                plan.endpoint + "/collections/" + quote(entry["name"], safe=""),
                data=json.dumps({"optimizers_config": {"max_optimization_threads": 0}}).encode(),
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with opener.open(request, timeout=5) as response:
                payload = json.loads(response.read(64 * 1024))
            if response.status != 200 or payload.get("status") != "ok" or payload.get("result") is not True:
                raise QdrantLaunchError("Qdrant collection optimizer設定の更新に失敗しました")
    except QdrantLaunchError:
        raise
    except (OSError, TypeError, ValueError, KeyError, AttributeError) as exc:
        raise QdrantLaunchError("Qdrant collection optimizer設定を確認できません") from exc


def _effective_config(config: object | None) -> dict:
    if config is None:
        return {}
    if isinstance(config, dict):
        return config
    # Normal main.py calls this after DB readiness and Config initialization.
    # A fresh strict read prevents Config's Personal fallback from hiding the
    # stored managed mode when PostgreSQL was unavailable.
    from src.app_config_store import load_app_config_snapshot_sync

    try:
        snapshot = load_app_config_snapshot_sync(bootstrap_config=config)
    except Exception as exc:
        raise QdrantLaunchError(
            "Qdrant起動方式をDBから確認できません。PostgreSQL/設定DBのreadinessを確認してください"
        ) from exc
    initial = getattr(config, "config", None)
    if not isinstance(initial, dict) or initial.get("rag", {}).get("qdrant", {}) != snapshot.get("rag", {}).get("qdrant", {}):
        raise QdrantLaunchError("Qdrant設定がConfig読込後に変わりました。設定を再読込して起動してください")
    return snapshot


def _native_launch_plan(raw: dict, *, is_windows: bool) -> LaunchPlan:
    """Build a native Windows launch plan; never falls back to WSL/Docker."""
    if not is_windows:
        raise QdrantLaunchError("native runtimeはWindowsのみ対応します")
    if raw.get("api_key"):
        raise QdrantLaunchError("local-managedは認証情報を生成/受渡ししません。api_key設定はexternalで管理してください")
    missing = [name for name in ("host", "port", "binary", "storage_path") if raw.get(name) in (None, "")]
    if missing:
        raise QdrantLaunchError("local-managed(native)の明示設定が不足: " + ", ".join(missing))
    if raw["host"] != "127.0.0.1":
        raise QdrantLaunchError("local-managedのhostは127.0.0.1のみ対応します（HTTP）")
    port = raw["port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise QdrantLaunchError("local-managedのportは1024〜65535の整数で指定してください")
    if raw.get("image") is not None:
        raise QdrantLaunchError("native runtimeではimageを指定しません")
    if raw.get("wsl_distribution") is not None:
        raise QdrantLaunchError("native runtimeではwsl_distributionを指定しません。WSLへ暗黙fallbackしません")
    binary = raw["binary"]
    if not isinstance(binary, str) or PureWindowsPath(binary).name.lower() != _QDRANT_NATIVE_EXE_NAME:
        raise QdrantLaunchError("native binaryはqdrant.exeのパスで指定してください")
    if not Path(binary).is_file():
        raise QdrantLaunchError("native binaryのqdrant.exeが見つかりません。prepareを先に行ってください")
    storage = raw["storage_path"]
    if not isinstance(storage, str):
        raise QdrantLaunchError("native storage_pathは正規化済みWindows絶対ディレクトリが必要です")
    _native_validate_storage(storage)
    return LaunchPlan(
        None,
        str(PureWindowsPath(storage)),
        port,
        None,
        runtime="native",
        binary=str(PureWindowsPath(binary)),
    )


def launch_plan(config: object | None, *, is_windows: bool) -> LaunchPlan | None:
    rag = _effective_config(config).get("rag", {})
    if not isinstance(rag, dict):
        raise QdrantLaunchError("rag は設定オブジェクトで指定してください")
    raw = rag.get("qdrant", {})
    if not isinstance(raw, dict):
        raise QdrantLaunchError("rag.qdrant は設定オブジェクトで指定してください")
    mode = raw.get("mode", "external")
    if mode == "external":
        return None  # Includes legacy local_path embedded storage.
    if mode != "local-managed":
        raise QdrantLaunchError("rag.qdrant.mode は external / local-managed のいずれかです")
    if raw.get("local_path") is not None:
        raise QdrantLaunchError("local-managed と embedded local_path は併用できません")
    runtime = raw.get("runtime", "docker")
    if runtime not in ("docker", "native"):
        raise QdrantLaunchError("rag.qdrant.runtime は docker / native のいずれかです")
    if runtime == "native":
        return _native_launch_plan(raw, is_windows=is_windows)
    missing = [name for name in ("host", "port", "image", "storage_path") if raw.get(name) in (None, "")]
    if missing:
        raise QdrantLaunchError("local-managedの明示設定が不足: " + ", ".join(missing))
    if raw["host"] != "127.0.0.1":
        raise QdrantLaunchError("local-managedのhostは127.0.0.1のみ対応します（HTTP）")
    port = raw["port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise QdrantLaunchError("local-managedのportは1024〜65535の整数で指定してください")
    image = raw["image"]
    if not isinstance(image, str) or not re.fullmatch(r"qdrant/qdrant:v1\.16\.3@sha256:[0-9a-f]{64}", image):
        raise QdrantLaunchError("imageは公式 qdrant/qdrant:v1.16.3@sha256:<確認済み64桁digest> が必要です")
    if raw.get("api_key"):
        raise QdrantLaunchError("local-managedは認証情報を生成/受渡ししません。api_key設定はexternalで管理してください")
    storage = raw["storage_path"]
    if not isinstance(storage, str) or not storage.startswith("/") or any(c in storage for c in (",", "\n", "\r", "\0", "\\")) or str(PurePosixPath(storage)) != storage or ".." in PurePosixPath(storage).parts or storage == "/":
        raise QdrantLaunchError("storage_pathはDockerホスト内の正規化済み絶対ディレクトリが必要です")
    distro = raw.get("wsl_distribution")
    if is_windows:
        if not isinstance(distro, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", distro):
            raise QdrantLaunchError("Windowsでは既存のwsl_distributionを明示してください")
    elif distro:
        raise QdrantLaunchError("Linuxではwsl_distributionを指定しないでください")
    if not is_windows and (not Path(storage).is_dir() or str(Path(storage).resolve()) != storage):
        raise QdrantLaunchError("storage_pathは既存ディレクトリの実体パスで指定してください")
    return LaunchPlan(image, storage, port, distro if is_windows else None)


def _owner_host_labels() -> dict[str, str]:
    """Scope PID observations to the same host and Linux PID namespace."""
    labels = {"owner-platform": sys.platform, "owner-host": socket.gethostname()}
    if sys.platform == "linux":
        try:
            # A procfs inherited from an outer PID namespace must not make
            # psutil's absent-PID result look like proof about our namespace.
            if os.readlink("/proc/self") != str(os.getpid()):
                return labels
            boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            namespace = os.readlink("/proc/self/ns/pid")
        except OSError:
            return labels  # Launch may continue, but orphan recovery cannot.
        if re.fullmatch(r"[0-9a-f-]{36}", boot_id) and re.fullmatch(r"pid:\[[0-9]+\]", namespace):
            labels.update({"owner-boot-id": boot_id, "owner-pid-namespace": namespace})
    return labels


def _owner_process_labels() -> dict[str, str]:
    """Record a scoped local process identity, not a credential/remote PID.

    Creation time is diagnostic only: psutil's Linux wall-clock calculation
    can move after clock adjustments, so a changed time never proves death.
    """
    try:
        created = psutil.Process(os.getpid()).create_time()
        labels = _owner_host_labels()
    except (psutil.Error, OSError) as exc:
        raise QdrantLaunchError("Qdrant所有元processの識別情報を取得できません") from exc
    return {**labels, "owner-pid": str(os.getpid()), "owner-created": repr(created)}


def _owner_process_is_dead(labels: dict) -> bool:
    """Return True only when the scoped PID is conclusively absent.

    PID reuse conservatively blocks recovery, even if the current process is
    unrelated. A Linux PID is meaningful only in the same boot/namespace.
    """
    if sys.platform not in {"win32", "linux"}:
        return False
    try:
        scope = _owner_host_labels()
        if sys.platform == "linux" and not {"owner-boot-id", "owner-pid-namespace"} <= scope.keys():
            return False
        if any(labels.get(_LABEL + key) != value for key, value in scope.items()):
            return False
        raw_pid = labels.get(_LABEL + "owner-pid", "")
        raw_created = labels.get(_LABEL + "owner-created", "")
        if (
            not isinstance(raw_pid, str) or not re.fullmatch(r"[1-9][0-9]*", raw_pid)
            or not isinstance(raw_created, str)
        ):
            return False
        pid = int(raw_pid)
        created = float(raw_created)
        if pid > 2**31 - 1 or not math.isfinite(created) or created <= 0:
            return False
        psutil.Process(pid).create_time()
        return False  # Existing PID is never evidence of a dead owner.
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError, ValueError, TypeError, OverflowError):
        return False  # Access denied or malformed labels are not proof of death.


def create_command(plan: LaunchPlan, owner: str, name: str) -> list[str]:
    command = plan.docker + [
        "create", "--pull=never", "--rm", "--name", name, "--restart=no",
        "--publish", f"127.0.0.1:{plan.port}:6333/tcp",
        "--mount", f"type=bind,src={plan.storage_path},dst=/qdrant/storage",
    ]
    for key, value in {"owner": owner, "endpoint": plan.endpoint, "storage": plan.storage_path, **_owner_process_labels()}.items():
        command.extend(["--label", _LABEL + key + "=" + value])
    for value in _environment_for_plan(plan):
        command.extend(["--env", value])
    return command + [plan.image]


def container_name(plan: LaunchPlan) -> str:
    """Return the deterministic Docker name used as the cross-process guard."""
    return "aoitalk-qdrant-" + hashlib.sha256(plan.storage_path.encode()).hexdigest()[:24]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ready(plan: LaunchPlan) -> bool:
    # Never let ambient proxies or redirects send this local probe elsewhere.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(plan.endpoint + "/readyz", timeout=1) as response:
            if response.status != 200:
                return False
        with opener.open(plan.endpoint + "/", timeout=1) as response:
            identity = json.loads(response.read(8192))
        return identity.get("title") == "qdrant - vector search engine" and identity.get("version") == "1.16.3"
    except (OSError, ValueError, AttributeError):
        return False


def _native_listen_owned(plan: LaunchPlan, pid: int) -> bool:
    """Return True when the owned child PID LISTENs on 127.0.0.1:port.

    An HTTP ready response alone is not enough: after the port-free check
    another Qdrant could bind the port, and its ready would be accepted as
    ours. The owned child PID must hold the LISTEN socket itself.
    """
    try:
        process = psutil.Process(pid)
        for connection in process.net_connections(kind="inet"):
            local = connection.laddr
            if (
                connection.status == "LISTEN"
                and local.ip == "127.0.0.1"
                and local.port == plan.port
            ):
                return True
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
        return False
    return False


class ManagedQdrant:
    def __init__(self) -> None:
        self.owner = uuid.uuid4().hex  # Not a credential; lifecycle identity only.
        self.plan: LaunchPlan | None = None
        self.container_id: str | None = None
        self.image_id: str | None = None
        self._lock = threading.RLock()
        # Lifecycle I/O is serialized separately from the short state lock so
        # Docker/Qdrant timeouts cannot block health status projection.
        self._lifecycle_lock = threading.RLock()
        self._lifetime: _Lifetime | None = None
        self._failure: str | None = None
        self._configured_mode: str | None = None
        self._container_running: bool | None = None
        self._generation = 0
        self._supervisor_recovery_used = 0
        self._ownership_unknown = False
        self._native_process: subprocess.Popen | _Win32Process | None = None
        self._native_created: float | None = None
        self._native_running = False
        self._native_ready = False
        self._native_recovery_used = 0
        self._native_log_handle = None
        self._native_job_handle: int | None = None

    @property
    def lifetime_error(self) -> str | None:
        return self._failure

    @property
    def healthy(self) -> bool:
        lifetime = self._lifetime
        supervisor_attached = bool(
            lifetime
            and not lifetime.stopping.is_set()
            and lifetime.process.poll() is None
        )
        if self.plan is not None and self.plan.runtime == "native":
            # Popen alive alone is not healthy: readiness is published only
            # after the HTTP readiness probe and the ownership re-check.
            return bool(
                self._native_process is not None
                and self._native_process.poll() is None
                and self._native_ready
                and not self.lifetime_error
            )
        return bool(
            self.container_id
            and self.plan
            and not self.lifetime_error
            and (not self.plan.wsl_distribution or supervisor_attached)
        )

    def status(self) -> dict[str, object]:
        """Return a no-I/O lifecycle projection for diagnostics and health routes.

        The projection intentionally reports the last observed state.  It does
        not probe Docker or Qdrant from a request handler, and it never turns a
        degraded managed dependency into a process-wide liveness failure.
        """
        with self._lock:
            plan = self.plan
            lifetime = self._lifetime
            supervisor_attached = bool(
                lifetime
                and not lifetime.stopping.is_set()
                and lifetime.process.poll() is None
            )
            supervisor_state = (
                "attached"
                if supervisor_attached
                else "detached"
                if plan and plan.wsl_distribution
                else "not-required"
                if plan
                else "none"
            )
            native_process = self._native_process
            native_running = bool(
                native_process is not None and native_process.poll() is None
            )
            if self._configured_mode != "local-managed":
                state = "external" if self._configured_mode == "external" else "unknown"
            elif self._failure:
                state = "degraded"
            elif plan is not None and plan.runtime == "native":
                if native_process is None:
                    state = "stopped"
                elif not native_running:
                    state = "degraded"
                elif self.healthy:
                    state = "ready"
                else:
                    state = "starting"
            elif not self.container_id or not plan:
                state = "stopped"
            elif plan.wsl_distribution and lifetime and lifetime.process.poll() is not None:
                state = "degraded"
            elif self.healthy:
                state = "ready"
            else:
                state = "starting"
            reason = self._failure
            if (
                reason is None
                and state == "degraded"
                and plan
                and plan.wsl_distribution
                and lifetime
                and lifetime.process.poll() is not None
            ):
                reason = "WSL Qdrant foreground supervisorが終了し、container状態を再確認中です"
            if (
                reason is None
                and state == "degraded"
                and plan is not None
                and plan.runtime == "native"
                and native_process is not None
                and not native_running
            ):
                reason = "native Qdrant processが終了しました。WAL回復のためAoiTalkを正常終了して再起動してください"
            ownership = (
                "unknown"
                if self._ownership_unknown
                else "owned"
                if (self.container_id or native_process is not None) and plan
                else "none"
            )
            return {
                "mode": self._configured_mode or "unknown",
                "state": state,
                "endpoint": plan.endpoint if plan else None,
                "runtime": plan.runtime if plan else None,
                "container_owned": bool(self.container_id and plan),
                "container_running": self._container_running,
                "native_pid": native_process.pid if native_process is not None else None,
                "native_running": native_running,
                "native_ready": bool(self._native_ready),
                "native_recovery_used": self._native_recovery_used,
                "ownership": ownership,
                "supervisor": supervisor_state,
                "error": reason,
            }

    def _remember_container_state(self, info: dict) -> None:
        state = info.get("State")
        with self._lock:
            self._container_running = state.get("Running") is True if isinstance(state, dict) else None

    def _state_snapshot(self, lifetime: _Lifetime | None = None) -> tuple[LaunchPlan, str, int] | None:
        """Read lifecycle identity under the short state lock only."""
        with self._lock:
            current = self._lifetime
            if lifetime is not None and (
                current is not lifetime
                or lifetime.stopping.is_set()
                or lifetime.generation != self._generation
            ):
                return None
            if self.plan is None or (self.container_id is None and self._native_process is None):
                return None
            return self.plan, self.container_id, self._generation

    def _discard_local_state(self, *, ownership_unknown: bool, error: str | None = None) -> None:
        """Drop local handles without touching an unverified container."""
        with self._lock:
            self.container_id = None
            self.plan = None
            self.image_id = None
            self._container_running = None
            self._native_process = None
            self._native_created = None
            self._native_running = False
            self._native_ready = False
            if ownership_unknown:
                self._ownership_unknown = True
            if error:
                self._failure = error

    def _mark_lifetime_stopping(self, lifetime: _Lifetime | None = None) -> None:
        with self._lock:
            target = lifetime or self._lifetime
            if target is not None:
                target.stopping.set()
            self._generation += 1

    def _record_lifetime_failure(self, lifetime: _Lifetime, detail: str) -> None:
        with lifetime.status_lock:
            if lifetime.stopping.is_set() or lifetime.failure:
                return
            lifetime.failure = f"WSL Qdrant foreground supervisorが予期せず終了しました ({detail})。AoiTalkを正常終了して再起動してください"
            with self._lock:
                self._failure = lifetime.failure
            logger.error("%s", lifetime.failure)

    def _watch_lifetime(self, lifetime: _Lifetime) -> None:
        try:
            code = lifetime.process.wait()
            detail = f"exit={code}"
        except Exception as exc:
            detail = type(exc).__name__
        if lifetime.stopping.is_set():
            return
        # Serialize lifecycle transitions without holding the short state lock
        # across Docker/Qdrant I/O.  Health projection can therefore remain
        # responsive while recovery waits on a 15-second Docker inspect.
        with self._lifecycle_lock:
            snapshot = self._state_snapshot(lifetime)
            if snapshot is None:
                return
            plan, cid, generation = snapshot
            recovery_reason = "container状態を確認できません"
            ownership_verified = False
            reattached = False
            if plan.wsl_distribution:
                for attempt in range(_LIFETIME_RECOVERY_ATTEMPTS):
                    if attempt:
                        time.sleep(_LIFETIME_RECOVERY_DELAY_SECONDS)
                    if self._state_snapshot(lifetime) is None:
                        return
                    try:
                        info = self._inspect(
                            plan, cid, timeout=_LIFETIME_RECOVERY_IO_TIMEOUT_SECONDS
                        )
                        self._assert_owned(info, plan)
                        ownership_verified = True
                        self._remember_container_state(info)
                        if self._state_snapshot(lifetime) is None:
                            return
                    except QdrantOwnershipError:
                        ownership_verified = False
                        recovery_reason = "container所有権検証に失敗しました"
                        break
                    except QdrantLaunchError:
                        ownership_verified = False
                        recovery_reason = "container状態を確認できません"
                        continue
                    if not info.get("State", {}).get("Running"):
                        recovery_reason = "containerが停止しています"
                        break
                    if not _ready(plan):
                        recovery_reason = "containerは稼働中ですがreadyではありません"
                        break
                    if self._state_snapshot(lifetime) is None:
                        return
                    # TOCTOU guard: readiness alone is insufficient. Reinspect
                    # the same CID and ownership after the HTTP probe.
                    try:
                        ready_info = self._inspect(
                            plan, cid, timeout=_LIFETIME_RECOVERY_IO_TIMEOUT_SECONDS
                        )
                        self._assert_owned(ready_info, plan)
                        ownership_verified = True
                        self._remember_container_state(ready_info)
                        if self._state_snapshot(lifetime) is None:
                            return
                        if not ready_info.get("State", {}).get("Running"):
                            recovery_reason = "ready確認後にcontainerが停止しました"
                            break
                    except QdrantOwnershipError:
                        ownership_verified = False
                        recovery_reason = "container所有権検証に失敗しました"
                        break
                    except QdrantLaunchError:
                        ownership_verified = False
                        recovery_reason = "ready確認後のcontainer検証に失敗しました"
                        break
                    with self._lock:
                        if self._generation != generation or self._lifetime is not lifetime:
                            return
                        if self._supervisor_recovery_used >= 1:
                            recovery_reason = "foreground supervisor再接続上限に達しました"
                            break
                        self._supervisor_recovery_used += 1
                    try:
                        self._start_lifetime(plan, cid)
                    except QdrantLaunchError:
                        recovery_reason = "foreground supervisor再接続に失敗しました"
                        break
                    with self._lock:
                        new_lifetime = self._lifetime
                        stale_reattach = (
                            self._generation != generation
                            or new_lifetime is None
                            or new_lifetime.generation != generation
                            or new_lifetime.stopping.is_set()
                        )
                        if stale_reattach and new_lifetime is not None:
                            new_lifetime.stopping.set()
                    if stale_reattach:
                        return
                    lifetime.stopping.set()
                    reattached = True
                    logger.warning(
                        "WSL Qdrant foreground supervisorが終了しました (%s) が、"
                        "owned containerはreadyのため再接続しました",
                        detail,
                    )
                    break
            if reattached:
                return
            if self._state_snapshot(lifetime) is None:
                return
            self._record_lifetime_failure(lifetime, f"{detail}; {recovery_reason}")
            if ownership_verified:
                self.stop()  # Verify ownership and normally stop Docker.
                return
            # An ownership mismatch or an unverified Docker state must never
            # trigger Docker operations against a potentially foreign target.
            safe_error = (
                "Qdrant containerの所有権を検証できないため、container操作を行わず"
                "ローカル参照を破棄しました"
            )
            self._mark_lifetime_stopping(lifetime)
            self._release_lifetime()
            self._discard_local_state(ownership_unknown=True, error=safe_error)

    def _start_lifetime(self, plan: LaunchPlan, cid: str) -> None:
        if not plan.wsl_distribution:
            return
        environment = {key: value for key, value in os.environ.items() if key not in _DOCKER_ENV}
        try:
            process = subprocess.Popen(
                plan.docker + ["wait", cid], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise QdrantLaunchError(f"WSL Qdrant foreground supervisorを起動できません: {type(exc).__name__}") from exc
        with self._lock:
            lifetime = _Lifetime(process, generation=self._generation)
            self._lifetime = lifetime
        threading.Thread(target=self._watch_lifetime, args=(lifetime,), name="aoitalk-qdrant-lifetime", daemon=True).start()
        self._require_lifetime(plan)
        logger.info("WSL Qdrant foreground supervisorを開始しました")

    def _require_lifetime(self, plan: LaunchPlan) -> None:
        if self.lifetime_error:
            raise QdrantLaunchError(self._failure)
        if plan.wsl_distribution and self._lifetime is None:
            raise QdrantLaunchError("WSL Qdrant foreground supervisorがありません")
        if self._lifetime and self._lifetime.stopping.is_set():
            raise QdrantLaunchError("所有Qdrant foreground supervisorのcleanupが未完了です")
        if (
            plan.wsl_distribution
            and self._lifetime
            and self._lifetime.process.poll() is not None
        ):
            raise QdrantLaunchError(
                "WSL Qdrant foreground supervisorが予期せず終了しました。container状態を再確認中です"
            )

    def _release_lifetime(self) -> None:
        lifetime = self._lifetime
        if lifetime is None:
            return
        lifetime.stopping.set()
        process = lifetime.process
        try:
            try:
                process.wait(timeout=5)  # Docker stop comes first; natural exit.
            except subprocess.TimeoutExpired:
                logger.warning("所有Qdrant wait clientの終了待機がtimeoutしました")
                process.terminate()  # This owned client only; never stop WSL.
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired) as exc:
            with self._lock:
                self._failure = f"所有Qdrant wait clientのcleanupに失敗しました: {type(exc).__name__}"
            logger.error("%s", self._failure)
            raise QdrantLaunchError(self._failure) from exc
        finally:
            if process.poll() is not None:
                with self._lock:
                    if self._lifetime is lifetime:
                        self._lifetime = None

    def _execute(self, command: list[str], *, timeout: float = 15) -> str:
        environment = {key: value for key, value in os.environ.items() if key not in _DOCKER_ENV}
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False, env=environment)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise QdrantLaunchError(f"ローカルQdrant準備コマンドを実行できません: {type(exc).__name__}") from exc
        if result.returncode:
            # No credentials are included in these commands.
            raise QdrantLaunchError(f"ローカルQdrant準備コマンド失敗: {result.stderr.strip()[:600]}")
        return result.stdout.strip()

    def _run(self, plan: LaunchPlan, *args: str, timeout: float = 15) -> str:
        return self._execute(plan.docker + list(args), timeout=timeout)

    def _validate_wsl_storage(self, plan: LaunchPlan) -> None:
        if not plan.wsl_distribution:
            return
        prefix = ["wsl.exe", "--distribution", plan.wsl_distribution, "--exec"]
        # This first WSL command may also cold-start the distribution. Keep
        # ordinary Docker commands bounded at 15s, but allow its boot here.
        canonical = self._execute(prefix + ["realpath", "-e", "--", plan.storage_path], timeout=45)
        if canonical != plan.storage_path:
            raise QdrantLaunchError("storage_pathは指定WSL内の実体パスで指定してください")
        self._execute(prefix + ["test", "-d", plan.storage_path])

    def _inspect(self, plan: LaunchPlan, container_id: str, *, timeout: float = 15) -> dict:
        try:
            result = json.loads(
                self._run(
                    plan,
                    "inspect",
                    "--type",
                    "container",
                    container_id,
                    timeout=timeout,
                )
            )
            if len(result) != 1 or result[0].get("Id") != container_id:
                raise ValueError("container ID mismatch")
            return result[0]
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise QdrantLaunchError("Dockerのcontainer検証結果が不正です") from exc

    def _assert_owned(self, info: dict, plan: LaunchPlan) -> None:
        self._assert_container_contract(
            info, plan, owner=self.owner, container_id=self.container_id,
            image_id=self.image_id,
        )

    @staticmethod
    def _assert_container_contract(
        info: dict, plan: LaunchPlan, *, owner: str,
        container_id: str | None, image_id: str | None,
    ) -> None:
        config = info.get("Config", {})
        host = info.get("HostConfig", {})
        labels = config.get("Labels") or {}
        mounts = info.get("Mounts") or []
        expected_ports = {"6333/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(plan.port)}]}
        network = info.get("NetworkSettings") or {}
        running = info.get("State", {}).get("Running") is True
        valid = (
            info.get("Id") == container_id
            and info.get("Image") == image_id
            and config.get("Image") == plan.image
            and all(labels.get(_LABEL + key) == value for key, value in {"owner": owner, "endpoint": plan.endpoint, "storage": plan.storage_path}.items())
            and host.get("PortBindings") == expected_ports
            and host.get("PublishAllPorts") is False
            and host.get("Privileged") is False
            and host.get("NetworkMode") in ("default", "bridge")
            and host.get("RestartPolicy", {}).get("Name") in ("no", "")
            and host.get("AutoRemove") is True
            and (not running or {key: value for key, value in (network.get("Ports") or {}).items() if value} == expected_ports)
            and (not running or set(network.get("Networks") or {}) == {"bridge"})
            and not host.get("Binds")
            and len(mounts) == 1
            and mounts[0].get("Type") == "bind"
            and mounts[0].get("Source") == plan.storage_path
            and mounts[0].get("Destination") == "/qdrant/storage"
            and mounts[0].get("RW") is True
            and {value for value in config.get("Env", []) if value.startswith("QDRANT_")} == set(_environment_for_plan(plan))
        )
        if not valid:
            raise QdrantOwnershipError(
                "Qdrant containerの所有権/endpoint/storage/image/公開設定が一致しません。操作を拒否します"
            )

    def _recover_dead_owner(self, plan: LaunchPlan, info: dict, image_id: str) -> None:
        """Stop only one exact managed CID whose original process is dead.

        No adoption, volume removal, force removal, name-based stop, or port
        fallback is allowed. Legacy containers lack process identity and still
        need a manual ownership check. Recheck the immutable CID immediately
        before mutation, and never publish the old container as locally owned.
        """
        cid = info.get("Id")
        labels = (info.get("Config") or {}).get("Labels") or {}
        owner = labels.get(_LABEL + "owner")
        if (
            not isinstance(cid, str) or not re.fullmatch(r"[0-9a-f]{64}", cid)
            or info.get("Name") != "/" + container_name(plan)
            or not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{32}", owner)
            or owner == self.owner
        ):
            raise QdrantLaunchError("指定storageを使う別containerがあります。停止/採用は行いません")
        self._assert_container_contract(
            info, plan, owner=owner, container_id=cid, image_id=image_id,
        )
        if not _owner_process_is_dead(labels):
            raise QdrantLaunchError(
                "指定storageを使う別containerの所有元が終了したことを確認できません。停止/採用は行いません"
            )
        current = self._inspect(plan, cid, timeout=2)
        self._assert_container_contract(
            current, plan, owner=owner, container_id=cid, image_id=image_id,
        )
        if (
            current.get("Name") != "/" + container_name(plan)
            or (current.get("Config") or {}).get("Labels") != labels
            or not _owner_process_is_dead(labels)
        ):
            raise QdrantOwnershipError("Qdrant orphanの所有元を再検証できません。操作を拒否します")
        if current.get("State", {}).get("Running"):
            self._run(plan, "stop", "--time", "15", cid, timeout=20)
        else:
            self._run(plan, "rm", cid, timeout=5)
        # --rm removal may finish shortly after stop returns. Never race a new
        # create against removal; the verification has one short total budget.
        deadline = time.monotonic() + _ORPHAN_REMOVAL_TIMEOUT_SECONDS
        while True:
            budget = deadline - time.monotonic()
            if budget <= 0:
                raise QdrantLaunchError("所有元が終了したQdrant containerの削除を確認できません")
            remaining = self._run(
                plan, "ps", "--all", "--quiet", "--no-trunc", timeout=min(2, budget),
            ).split()
            if cid not in remaining:
                break
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        logger.warning("所有元が終了したQdrant containerを停止・削除しました（bind storageは保持）: %s", cid)

    def _name_conflict_detail(self, plan: LaunchPlan, name: str) -> str | None:
        """Describe a fixed-name race without adopting or stopping its owner."""
        try:
            candidates = self._run(
                plan,
                "ps",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                f"name=^/{name}$",
            ).split()
            if len(candidates) != 1 or not re.fullmatch(r"[0-9a-f]{64}", candidates[0]):
                return None
            info = self._inspect(plan, candidates[0])
            labels = (info.get("Config") or {}).get("Labels") or {}
            owner = labels.get(_LABEL + "owner")
            state = "稼働中" if (info.get("State") or {}).get("Running") else "停止済み"
            if owner == self.owner:
                return None
            return (
                f"Qdrant container名 {name} は別AoiTalk実行が所有する{state}containerと競合しました。"
                f"endpoint={plan.endpoint}。既存containerは採用・停止していません。"
            )
        except (QdrantLaunchError, TypeError, AttributeError, ValueError):
            return None

    def start(self, config: object | None, *, is_windows: bool, timeout: float = _READINESS_TIMEOUT_SECONDS, reserved_ports: set[int] | None = None) -> bool:
        with self._lifecycle_lock:
            if self.lifetime_error:
                raise QdrantLaunchError(self._failure)
            plan = launch_plan(config, is_windows=is_windows)
            if plan is None:
                if self.container_id or self._native_process is not None:
                    raise QdrantLaunchError("稼働中のmanaged設定を切り替えず、AoiTalkを正常終了してから再起動してください")
                with self._lock:
                    self._configured_mode = "external"
                return False
            with self._lock:
                self._configured_mode = "local-managed"
            if plan.port in (reserved_ports or set()):
                raise QdrantLaunchError("Qdrant portがAoiTalkのFastAPI/frontend/Caddy用portと重複しています")
            if plan.runtime == "native":
                return self._start_native(plan, timeout)
            if self._native_process is not None:
                raise QdrantLaunchError("native Qdrantが稼働中です。設定変更はAoiTalkを正常終了してから再起動してください")
            if self.container_id:
                if plan != self.plan:
                    raise QdrantLaunchError("同一AoiTalk実行中のQdrant設定変更は再起動が必要です")
                info = self._inspect(plan, self.container_id)
                self._assert_owned(info, plan)
                self._remember_container_state(info)
                self._require_lifetime(plan)
                if not info.get("State", {}).get("Running") or not _ready(plan):
                    raise QdrantLaunchError("所有Qdrant serverがreadyではありません")
                _apply_drvfs_optimizer_override(plan)
                self._require_lifetime(plan)
                return False
            self._validate_wsl_storage(plan)
            version = self._run(plan, "version", "--format", "{{.Server.Version}}")
            if not re.match(r"\d+\.", version) or int(version.split(".", 1)[0]) < 28:
                raise QdrantLaunchError("loopback公開の安全性のため既存Docker Engine 28以上が必要です")
            try:
                image_info = json.loads(self._run(plan, "image", "inspect", plan.image))
                valid_image = isinstance(image_info, list) and len(image_info) == 1 and re.fullmatch(r"sha256:[0-9a-f]{64}", image_info[0].get("Id", ""))
            except (TypeError, ValueError, AttributeError):
                image_info = []
                valid_image = False
            expected_digest = "qdrant/qdrant@" + plan.image.split("@", 1)[1]
            if not valid_image or expected_digest not in (image_info[0].get("RepoDigests") or []):
                raise QdrantLaunchError("指定digestの公式imageがlocalにありません。初回準備を別途行ってください")
            # Inspect every storage user before any cleanup. Multiple users or
            # foreign/live/unverifiable owners always fail closed.
            ids = self._run(plan, "ps", "--all", "--quiet", "--no-trunc").split()
            storage_users = []
            for container_id in ids:
                info = self._inspect(plan, container_id)
                if any(mount.get("Source") == plan.storage_path for mount in info.get("Mounts", [])):
                    storage_users.append(info)
            if len(storage_users) > 1:
                raise QdrantLaunchError("指定storageを使う別containerが複数あります。停止/採用は行いません")
            if storage_users:
                self._recover_dead_owner(plan, storage_users[0], image_info[0]["Id"])
            # Host-side check never kills or takes over the listening process.
            with socket.socket() as probe:
                probe.settimeout(0.3)
                if probe.connect_ex(("127.0.0.1", plan.port)) == 0:
                    raise QdrantLaunchError(f"Qdrant port {plan.port} は既に使用中です。既存processは操作しません")
            with self._lock:
                self.image_id = image_info[0]["Id"]
                self.plan = plan
                self._generation += 1
                generation = self._generation
                self._supervisor_recovery_used = 0
                self._ownership_unknown = False
            # Docker name uniqueness is the atomic guard against two app
            # launches racing to mount the same storage on different ports.
            name = container_name(plan)
            command = create_command(plan, self.owner, name)
            try:
                try:
                    cid = self._run(plan, *command[len(plan.docker):])
                except QdrantLaunchError as exc:
                    if _CONTAINER_NAME_CONFLICT.search(str(exc)):
                        detail = self._name_conflict_detail(plan, name)
                        if detail:
                            logger.warning("%s", detail)
                            raise QdrantLaunchError(detail) from exc
                    raise
                if not re.fullmatch(r"[0-9a-f]{64}", cid):
                    raise QdrantLaunchError("Docker createが正しいcontainer IDを返しませんでした")
                with self._lock:
                    self.container_id = cid
                info = self._inspect(plan, cid)
                self._assert_owned(info, plan)
                self._remember_container_state(info)
                self._run(plan, "start", cid)
                with self._lock:
                    self._container_running = True
                self._start_lifetime(plan, cid)
                started = time.monotonic()
                deadline = started + timeout
                while time.monotonic() < deadline:
                    if self._generation != generation:
                        # stop() was called (AoiTalk is stopping) during the wait.
                        raise QdrantLaunchError("AoiTalkの停止要求により、Qdrantの起動を中止しました")
                    self._require_lifetime(plan)
                    info = self._inspect(plan, cid)
                    self._assert_owned(info, plan)
                    self._remember_container_state(info)
                    if not info.get("State", {}).get("Running"):
                        raise QdrantLaunchError("所有Qdrant serverがreadiness前に終了しました")
                    if _ready(plan):
                        # TOCTOU guard: verify the same CID and ownership after
                        # the HTTP readiness probe before publishing ready.
                        ready_info = self._inspect(plan, cid)
                        self._assert_owned(ready_info, plan)
                        self._remember_container_state(ready_info)
                        if not ready_info.get("State", {}).get("Running"):
                            raise QdrantLaunchError("ready確認後にcontainerが停止しました")
                        self._require_lifetime(plan)
                        _apply_drvfs_optimizer_override(plan)
                        logger.info("Qdrant ready: %.1fs", time.monotonic() - started)
                        return True
                    time.sleep(0.2)
                raise QdrantLaunchError(f"Qdrant readiness timeout: {plan.endpoint}。storageを確認してください")
            except BaseException as exc:
                try:
                    if self.container_id is None:
                        # create may succeed in the daemon but lose its reply.
                        # Recover only this name AND this process's owner label.
                        candidates = self._run(plan, "ps", "--all", "--quiet", "--no-trunc", "--filter", f"name=^/{name}$", "--filter", f"label={_LABEL}owner={self.owner}").split()
                        if len(candidates) == 1 and re.fullmatch(r"[0-9a-f]{64}", candidates[0]):
                            self.container_id = candidates[0]
                    self.stop()
                except QdrantLaunchError as cleanup:
                    raise QdrantLaunchError(f"{exc}; 所有containerのcleanupも失敗: {cleanup}") from exc
                raise

    def stop(self) -> None:
        # Publish shutdown intent before waiting for a recovery transition.
        # A watcher blocked in bounded Docker I/O will observe the generation
        # fence and skip reattach/cleanup when it returns. The intent is
        # published before waiting for the lifecycle lock: a stop issued
        # while the watcher is inside slow recovery must fence it now, not
        # after the lock is released. Start and stop share one lifecycle
        # lock, so a stop during a native start cannot race the readiness
        # publication (the native branch runs inside it).
        with self._lock:
            lifetime = self._lifetime
            if lifetime:
                lifetime.stopping.set()
            self._generation += 1
        with self._lifecycle_lock:
            with self._lock:
                native = self.plan is not None and self.plan.runtime == "native"
            if native:
                self._stop_native()
                return
            with self._lock:
                lifetime = self._lifetime
            if not self.container_id or not self.plan:
                self._release_lifetime()
                with self._lock:
                    self.container_id = None
                    self.plan = None
                    self.image_id = None
                    self._container_running = None
                return
            plan, cid = self.plan, self.container_id
            try:
                # A missing container is normal for --rm after a server-side exit.
                ids = self._run(plan, "ps", "--all", "--quiet", "--no-trunc").split()
                if cid in ids:
                    info = self._inspect(plan, cid)
                    self._assert_owned(info, plan)
                    if info.get("State", {}).get("Running"):
                        self._run(plan, "stop", "--time", "15", cid, timeout=20)
                    else:
                        # Storage is a bind mount and is never removed.
                        self._run(plan, "rm", cid)
                    remaining = self._run(plan, "ps", "--all", "--quiet", "--no-trunc").split()
                    if cid in remaining:
                        info = self._inspect(plan, cid)
                        self._assert_owned(info, plan)
                        if info.get("State", {}).get("Running"):
                            raise QdrantLaunchError("所有Qdrant containerの停止を確認できませんでした")
            except QdrantOwnershipError:
                safe_error = (
                    "Qdrant containerの所有権を検証できないため、container操作を行わず"
                    "ローカル参照を破棄しました"
                )
                self._discard_local_state(ownership_unknown=True, error=safe_error)
                raise
            finally:
                self._release_lifetime()
            with self._lock:
                self.container_id = None
                self.plan = None
                self.image_id = None
                self._container_running = None
            if self._failure:
                logger.info("所有Qdrantのcleanupを完了しました。異常状態は保持され、新しいAoiTalkプロセスでの再起動が必要です")

    def _close_native_log(self) -> None:
        """Close the owned native process log handle, if any."""
        with self._lock:
            handle = self._native_log_handle
            self._native_log_handle = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _watch_native(self, process: subprocess.Popen | _Win32Process, generation: int) -> None:
        """Record an unexpected native process exit as a lifetime failure.

        A native process has no supervisor to reattach. An exit that is not
        covered by a newer generation (stop() or a new start) means the next
        start needs a new AoiTalk process, so WAL recovery is explicit.
        If the watcher cannot confirm the exit (wait() failed and the
        process is still alive), the live handle and the degraded state
        are kept so a later stop() can still verify and terminate the
        child; the state is never discarded while survival is unknown.
        """
        exited = True
        try:
            code = process.wait()
            detail = f"exit={code}"
        except Exception as exc:  # noqa: BLE001 - record any watcher failure
            detail = type(exc).__name__
            exited = False
        with self._lock:
            if self._native_process is not process or self._generation != generation:
                return
            if not exited:
                try:
                    alive = process.poll() is None
                except Exception as exc:  # noqa: BLE001 - poll failure is unknown
                    # Death is unconfirmed: keep the handle and the plan so
                    # a later stop() can verify and terminate the child.
                    # Ready is cleared and the failure recorded; the state
                    # is never discarded while survival is unknown.
                    self._failure = (
                        "native Qdrant processの生存を確認できません "
                        f"({type(exc).__name__})。live handleを保持し、停止照合が可能です"
                    )
                    self._native_ready = False
                    logger.error("%s", self._failure)
                    return
                if alive:
                    self._failure = (
                        "native Qdrant processの終了を確認できません "
                        f"({detail})。live handleを保持し、停止照合が可能です"
                    )
                    logger.error("%s", self._failure)
                    return
            self._failure = (
                "native Qdrant processが予期せず終了しました "
                f"({detail})。WAL回復のためAoiTalkを正常終了して再起動してください"
            )
            logger.error("%s", self._failure)
        self._close_native_log()
        self._discard_local_state(ownership_unknown=False)
        _close_native_process(process)

    def _start_native(self, plan: LaunchPlan, timeout: float) -> bool:
        """Start the owned native qdrant.exe process and wait for readiness.

        The spawn generation is captured before the spawn and never bumped
        by this start: a stop() published while spawning is detected after
        the spawn, the unregistered child is terminated, and the start
        aborts instead of publishing ready and losing the stop.
        """
        if plan.binary is None:
            raise QdrantLaunchError("native runtimeにはqdrant.exeのパスが必要です")
        if not Path(plan.binary).is_file():
            raise QdrantLaunchError("native binaryのqdrant.exeが見つかりません。prepareを先に行ってください")
        _native_validate_storage(plan.storage_path)
        with self._lock:
            existing = self._native_process
            if existing is not None and existing.poll() is None:
                if plan != self.plan:
                    raise QdrantLaunchError("同一AoiTalk実行中のQdrant設定変更は再起動が必要です")
                if not _ready(plan) or not _native_listen_owned(plan, existing.pid):
                    raise QdrantLaunchError("所有Qdrant serverがreadyではありません")
                # Re-entry on the same owned child: it is ready now.
                self._native_ready = True
                return False
            if existing is not None:
                # A previous native process died without a watcher handoff.
                # This start performs WAL recovery; count it explicitly.
                self._native_recovery_used += 1
                self._native_process = None
                self._native_created = None
                self._native_running = False
                self._native_ready = False
                logger.warning(
                    "前回native Qdrant processの異常終了を検出しました。WAL回復を伴う再起動です"
                )
            # Capture the generation before the spawn; it is the fence for
            # a stop() published while the child is being created.
            spawn_generation = self._generation
        with socket.socket() as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", plan.port)) == 0:
                raise QdrantLaunchError(f"Qdrant port {plan.port} は既に使用中です。既存processは操作しません")
        # Job creation failure is a start failure (fail closed): without a
        # job, an abnormal parent exit would orphan the child.
        job = self._native_job_object()
        if job is None:
            raise QdrantLaunchError(
                "native QdrantのJob Objectを作成できません。起動を中止します"
            )
        log_path = Path(plan.storage_path) / "qdrant-native.log"
        try:
            log_handle = open(log_path, "ab")
        except OSError as exc:
            raise QdrantLaunchError("native Qdrant logを開けません") from exc
        # Owned config first, then verify the binary under a share-read
        # lock and spawn inside the same lock, so the verified file cannot
        # be swapped before startup.
        config_path = _native_write_config(plan)
        # OS environment allowlist (same helper as the --version probe):
        # only what the child needs for DLL and temp resolution. API keys,
        # tokens, and unapproved QDRANT__* values are never inherited.
        environment = _native_child_env(plan)
        try:
            with _native_verified_binary(plan.binary) as verified_binary:
                process = _spawn_native(
                    _native_command(plan, binary=verified_binary, config_path=config_path),
                    env=environment,
                    log_handle=log_handle,
                    cwd=plan.storage_path,
                    job=job,
                )
        except _UnconfirmedChildError as exc:
            # Death unconfirmed: keep the child registered as degraded
            # (self.plan set) so a later stop() can verify and terminate
            # it. The log handle stays owned by the manager.
            with self._lock:
                self.plan = plan
                self._native_process = exc.process
                self._native_log_handle = log_handle
                self._native_ready = False
                self._failure = str(exc)
            logger.error("%s", exc)
            raise
        except QdrantLaunchError:
            log_handle.close()
            raise
        except OSError as exc:
            log_handle.close()
            raise QdrantLaunchError(f"native Qdrant processを起動できません: {type(exc).__name__}") from exc
        with self._lock:
            if self._generation != spawn_generation:
                # A stop was published while spawning: terminate the child
                # that was never registered, instead of losing the stop.
                try:
                    process.terminate()
                    process.wait(timeout=_NATIVE_STOP_TIMEOUT_SECONDS)
                except Exception:  # noqa: BLE001 - keep the child for stop()
                    self.plan = plan
                    self._native_process = process
                    self._native_log_handle = log_handle
                    self._native_ready = False
                    self._failure = (
                        "起動中の停止によりspawnしたnative Qdrant processの"
                        "終了を確認できません。live handleを保持します"
                    )
                    logger.error("%s", self._failure)
                    raise QdrantLaunchError("AoiTalkの停止要求により、Qdrantの起動を中止しました")
                _close_native_process(process)
                log_handle.close()
                raise QdrantLaunchError("AoiTalkの停止要求により、Qdrantの起動を中止しました")
            self.plan = plan
            self._native_process = process
            self._native_created = time.monotonic()
            self._native_running = True
            self._native_ready = False
            self._native_log_handle = log_handle
            self._ownership_unknown = False
        threading.Thread(
            target=self._watch_native, args=(process, spawn_generation),
            name="aoitalk-qdrant-native-watch", daemon=True,
        ).start()
        started = time.monotonic()
        deadline = started + timeout
        try:
            while time.monotonic() < deadline:
                with self._lock:
                    if self._generation != spawn_generation:
                        raise QdrantLaunchError("AoiTalkの停止要求により、Qdrantの起動を中止しました")
                if process.poll() is not None:
                    raise QdrantLaunchError(
                        f"所有native Qdrant processがreadiness前に終了しました (exit={process.poll()})"
                    )
                if _ready(plan):
                    # Ownership guard: publish ready only after confirming
                    # the same owned child (same object, same generation)
                    # is still alive after the HTTP readiness probe AND
                    # holds the LISTEN socket on 127.0.0.1:port itself.
                    # An HTTP ready from another server bound to the port
                    # after the port-free check is never accepted.
                    with self._lock:
                        if (
                            self._native_process is not process
                            or process.poll() is not None
                            or self._generation != spawn_generation
                            or not _native_listen_owned(plan, process.pid)
                        ):
                            raise QdrantLaunchError(
                                "ready確認後にnative Qdrant processの所有を確認できません"
                            )
                        self._native_ready = True
                    logger.info("Qdrant ready (native): %.1fs", time.monotonic() - started)
                    return True
                time.sleep(0.2)
            raise QdrantLaunchError(f"Qdrant readiness timeout: {plan.endpoint}。storageを確認してください")
        except BaseException:
            try:
                self._stop_native()
            except QdrantLaunchError as cleanup:
                logger.warning("native Qdrantの起動失敗後のcleanupに失敗しました: %s", cleanup)
            raise

    def _native_job_object(self) -> int | None:
        """Return the manager-owned Job Object handle, creating it once."""
        with self._lock:
            if self._native_job_handle is None:
                self._native_job_handle = _create_kill_on_close_job()
            return self._native_job_handle

    def _stop_native(self) -> None:
        """Terminate only the native process started by this manager.

        qdrant.exe does not exit cleanly on Ctrl+Break, so stop is a
        terminate (then kill), never a graceful shutdown claim. WAL recovery
        on the next start is the safety net.

        Ownership rule: the live handle and the plan are cleared only after
        the process is confirmed dead. If terminate/kill raises or times
        out, the handle and the degraded state are kept and the error is
        raised; cleanup is never reported complete while survival is
        unknown.
        """
        with self._lock:
            # Fence the native watcher before touching the process: an
            # exit observed after this bump is a stop, not a lifetime
            # failure. Without the bump, the watcher could record a
            # spurious failure for a stop-initiated terminate.
            self._generation += 1
            process = self._native_process
        if process is None:
            self._close_native_log()
            with self._lock:
                self.plan = None
                self.image_id = None
                self._container_running = None
                self._native_ready = False
            return
        failure: str | None = None
        terminated = False
        if process.poll() is None:
            try:
                process.terminate()
                terminated = True
            except OSError as exc:
                failure = (
                    "native Qdrant processのterminateに失敗しました "
                    f"({type(exc).__name__})。live handleを保持し、cleanupは未完了です"
                )
            else:
                try:
                    process.wait(timeout=_NATIVE_STOP_TIMEOUT_SECONDS)
                except (subprocess.TimeoutExpired, TimeoutError):
                    logger.warning("native Qdrant processのterminateがtimeoutしたためkillします")
                    try:
                        process.kill()
                    except OSError as exc:
                        failure = (
                            "native Qdrant processのkillに失敗しました "
                            f"({type(exc).__name__})。live handleを保持し、cleanupは未完了です"
                        )
                    else:
                        try:
                            process.wait(timeout=_NATIVE_KILL_TIMEOUT_SECONDS)
                        except (subprocess.TimeoutExpired, TimeoutError):
                            failure = (
                                "native Qdrant processのkill後も終了を確認できません。"
                                "live handleを保持し、cleanupは未完了です"
                            )
                except OSError as exc:
                    failure = (
                        "native Qdrant processの終了待機に失敗しました "
                        f"({type(exc).__name__})。live handleを保持し、cleanupは未完了です"
                    )
        if failure is not None or process.poll() is None:
            detail = failure or (
                "native Qdrant processの終了を確認できません。"
                "live handleを保持し、cleanupは未完了です"
            )
            with self._lock:
                self._failure = detail
                self._native_ready = False
            logger.error("%s", detail)
            raise QdrantLaunchError(detail)
        if terminated:
            logger.info(
                "native Qdrant processをterminateで停止しました（graceful終了ではありません）。"
                "次回起動時にWAL回復を確認します"
            )
        self._close_native_log()
        _close_native_process(process)
        with self._lock:
            self._native_process = None
            self._native_created = None
            self._native_running = False
            self._native_ready = False
            self.plan = None
            self.image_id = None
            self._container_running = None
        if self._failure:
            logger.info("所有Qdrantのcleanupを完了しました。異常状態は保持され、新しいAoiTalkプロセスでの再起動が必要です")

_managed_qdrant = ManagedQdrant()


_background_lock = threading.Lock()
_background: dict[str, object] = {"thread": None, "stop": None, "attempts": 0, "error": None, "gave_up": False}


def start_managed_qdrant(config: object | None, *, is_windows: bool, reserved_ports: set[int] | None = None) -> bool:
    return _managed_qdrant.start(config, is_windows=is_windows, reserved_ports=reserved_ports)


def start_managed_qdrant_background(
    config: object | None, *, is_windows: bool, reserved_ports: set[int] | None = None
) -> None:
    """Start managed Qdrant without holding up AoiTalk, retrying until it is ready.

    FastAPI and Next.js start at once.  Until Qdrant is ready its users report
    it as preparing (``qdrant_readiness``); a failed start is retried here
    instead of stopping AoiTalk.  Only a lifetime failure, which needs a new
    AoiTalk process anyway, ends the retries.
    """
    stop = threading.Event()
    qdrant_readiness.mark_pending()

    def run() -> None:
        delays = iter(_RETRY_DELAYS_SECONDS)
        while not stop.is_set():
            with _background_lock:
                _background["attempts"] = int(_background["attempts"]) + 1
            try:
                _managed_qdrant.start(config, is_windows=is_windows, reserved_ports=reserved_ports)
            except Exception as exc:
                fatal = _managed_qdrant.lifetime_error is not None
                with _background_lock:
                    _background["error"] = str(exc)[:600] or type(exc).__name__
                    _background["gave_up"] = fatal
                if fatal:
                    logger.error("Qdrantを起動できません。AoiTalkを再起動するまで再試行しません: %s", exc)
                    return
                delay = next(delays, _RETRY_DELAYS_SECONDS[-1])
                logger.warning("Qdrantの起動に失敗しました。%.0f秒後に再試行します: %s", delay, exc)
                stop.wait(delay)
                continue
            if stop.is_set():
                # AoiTalk began stopping while this start ran.
                _managed_qdrant.stop()
                return
            with _background_lock:
                _background["error"] = None
            qdrant_readiness.mark_ready()
            return

    thread = threading.Thread(target=run, name="managed-qdrant-start", daemon=True)
    with _background_lock:
        _background.update(thread=thread, stop=stop, attempts=0, error=None, gave_up=False)
    thread.start()


def stop_managed_qdrant() -> None:
    with _background_lock:
        thread, stop = _background["thread"], _background["stop"]
        _background.update(thread=None, stop=None)
    if stop is not None:
        stop.set()
    try:
        _managed_qdrant.stop()
        if thread is not None and thread is not threading.current_thread():
            # A start that was not interrupted ends within its readiness wait.
            thread.join(_READINESS_TIMEOUT_SECONDS + 60)
            _managed_qdrant.stop()
    finally:
        qdrant_readiness.mark_idle()


def managed_qdrant_status() -> dict[str, object]:
    """Return the process-local Qdrant lifecycle projection without probing."""
    status = _managed_qdrant.status()
    with _background_lock:
        background = dict(_background)
    if qdrant_readiness.starting() and status.get("mode") != "external":
        status["mode"] = "local-managed"
        status["state"] = (
            "failed" if background["gave_up"] else "retrying" if background["error"] else "starting"
        )
        status["error"] = background["error"] or status.get("error")
        status["attempts"] = background["attempts"]
    return status
