"""Owned Windows process trees and conservative, restartable OS observations.

Only identities produced by spawn_owned are suitable for durable internal evidence.
"""

import ctypes
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from ctypes import wintypes

import psutil

from src.services.app_job_isolation import _resume_windows_process


class _Basic(ctypes.Structure):
    _fields_ = [
        ("user", ctypes.c_longlong),
        ("kernel", ctypes.c_longlong),
        ("period_user", ctypes.c_longlong),
        ("period_kernel", ctypes.c_longlong),
        ("page_faults", wintypes.DWORD),
        ("total", wintypes.DWORD),
        ("active", wintypes.DWORD),
        ("terminated", wintypes.DWORD),
    ]


class _Limits(ctypes.Structure):
    _fields_ = [
        ("user", ctypes.c_longlong),
        ("job_user", ctypes.c_longlong),
        ("flags", wintypes.DWORD),
        ("min_ws", ctypes.c_size_t),
        ("max_ws", ctypes.c_size_t),
        ("active_limit", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
    ]


class _IO(ctypes.Structure):
    _fields_ = [
        (n, ctypes.c_ulonglong)
        for n in (
            "reads",
            "writes",
            "others",
            "read_bytes",
            "write_bytes",
            "other_bytes",
        )
    ]


class _Extended(ctypes.Structure):
    _fields_ = [
        ("basic", _Limits),
        ("io", _IO),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process", ctypes.c_size_t),
        ("peak_job", ctypes.c_size_t),
    ]


def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenJobObjectW.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.GetHandleInformation.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    k.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    k.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    return k


class _BootEnvironment(ctypes.Structure):
    _fields_ = [
        ("identifier", ctypes.c_ubyte * 16),
        ("firmware", wintypes.DWORD),
        ("flags", ctypes.c_ulonglong),
    ]


def _boot_id():
    n = ctypes.WinDLL("ntdll")
    query = n.NtQuerySystemInformation
    query.argtypes = [wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
    query.restype = ctypes.c_long
    info = _BootEnvironment()
    if query(90, ctypes.byref(info), ctypes.sizeof(info), None) != 0:
        raise OSError("Windows boot identity unavailable")
    identifier = uuid.UUID(bytes_le=bytes(info.identifier))
    if identifier.int == 0:
        raise OSError("Windows boot identity unavailable")
    return str(identifier)


def _scope():
    session = wintypes.DWORD()
    k = _kernel()
    if not k.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise ctypes.WinError(ctypes.get_last_error())
    return {"host": socket.gethostname(), "boot": _boot_id(), "session": session.value}


def _query(k, handle, cls, value):
    if not k.QueryInformationJobObject(
        handle, cls, ctypes.byref(value), ctypes.sizeof(value), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return value


def _job_pids(k, handle, capacity):
    class ProcessList(ctypes.Structure):
        _fields_ = [
            ("assigned", wintypes.DWORD),
            ("count", wintypes.DWORD),
            ("pids", ctypes.c_size_t * max(1, capacity)),
        ]

    result = _query(k, handle, 3, ProcessList())
    if result.count > capacity or result.assigned != result.count:
        raise OSError("incomplete job process list")
    return set(result.pids[: result.count])


class OwnedTree:
    def __init__(self, process, handle, identity):
        self.process, self.handle, self.identity = process, handle, identity

    def close(self):
        if self.handle:
            _kernel().CloseHandle(self.handle)
            self.handle = None

    def terminate_and_wait(self, timeout):
        """Terminate owned processes and wait for the job's active count to reach zero."""
        k = _kernel()
        deadline = time.monotonic() + timeout
        try:
            if not k.TerminateJobObject(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            while _query(k, self.handle, 1, _Basic()).active:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("owned Windows process tree did not stop")
                time.sleep(min(0.02, left))
            self.process.wait(max(0, deadline - time.monotonic()))
        finally:
            self.close()


async def spawn_owned(argv, *, record, name=None, **popen_kwargs):
    """Spawn suspended, assign and persist proof before resuming. Caller owns handle.

    record is a trusted async callback which commits identity before returning.
    Other Popen options are passed unchanged; CREATE_SUSPENDED is mandatory.
    """
    if os.name == "posix" and sys.platform.startswith("linux"):
        from ._linux_process_tree import spawn
        return await spawn(argv, record, name, popen_kwargs)
    if os.name != "nt":
        raise OSError("Windows Job Object unavailable")
    k = _kernel()
    name = name or "Local\\AoiTalkResource-" + secrets.token_hex(32)
    if not name.startswith("Local\\AoiTalkResource-") or len(name) != len("Local\\AoiTalkResource-") + 64 or any(c not in "0123456789abcdef" for c in name[-64:]):
        raise ValueError("invalid job name")
    handle = k.CreateJobObjectW(None, name)
    if not handle or ctypes.get_last_error() == 183:
        if handle:
            k.CloseHandle(handle)
        raise OSError("cannot create unique job")
    proc = None
    try:
        handle_flags = wintypes.DWORD()
        if (
            not k.GetHandleInformation(handle, ctypes.byref(handle_flags))
            or handle_flags.value & 1
        ):
            raise OSError("job handle must not be inheritable")
        limits = _Extended()
        limits.basic.flags = 0x2000
        if not k.SetInformationJobObject(
            handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        flags = popen_kwargs.pop("creationflags", 0)
        if flags & (0x01000000 | 0x08000000):
            # CREATE_BREAKAWAY_FROM_JOB is not compatible with owned descendants.
            if flags & 0x01000000:
                raise ValueError("breakaway is forbidden")
        proc = subprocess.Popen(argv, creationflags=flags | 4, **popen_kwargs)
        if not k.AssignProcessToJobObject(handle, wintypes.HANDLE(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
        member = wintypes.BOOL()
        if (
            not k.IsProcessInJob(
                wintypes.HANDLE(int(proc._handle)), handle, ctypes.byref(member)
            )
            or not member.value
        ):
            raise OSError("job membership unavailable")
        actual = _query(k, handle, 9, _Extended())
        if actual.basic.flags & 0x2000 == 0 or actual.basic.flags & (0x800 | 0x1000):
            raise OSError("unsafe job limits")
        if _query(k, handle, 1, _Basic()).active < 1:
            raise OSError("job has no active root process")
        identity = {
            "version": 1,
            "name": name,
            "scope": _scope(),
            "pid": proc.pid,
            "create_time": psutil.Process(proc.pid).create_time(),
            "verified": True,
        }
        await record(identity)
        _resume_windows_process(proc)
        return OwnedTree(proc, handle, identity)
    except BaseException:
        k.CloseHandle(handle)
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        raise


def observe_job(identity):
    """True=OS-confirmed empty/destroyed, False=active, None=unknown.

    Identity must come from trusted persisted internal evidence, never request metadata.
    """
    if not isinstance(identity, dict):
        return None
    if os.name == "posix" and sys.platform.startswith("linux"):
        from ._linux_process_tree import observe
        return observe(identity)
    if os.name != "nt":
        return None
    try:
        name = identity["name"]
        if (
            identity.get("version") != 1
            or identity.get("verified") is not True
            or not isinstance(name, str)
            or not name.startswith("Local\\AoiTalkResource-")
            or len(name) != len("Local\\AoiTalkResource-") + 64
            or any(c not in "0123456789abcdef" for c in name[-64:])
            or type(identity["pid"]) is not int
            or identity["pid"] <= 0
            or not isinstance(identity["create_time"], (float, int))
            or identity["create_time"] <= 0
            or identity["scope"] != _scope()
        ):
            return None
        k = _kernel()
        ctypes.set_last_error(0)
        handle = k.OpenJobObjectW(0x0004, False, name)
        if not handle:
            # A previously verified, unpredictable named job has been destroyed.
            if ctypes.get_last_error() != 2:
                return None
            try:
                root = psutil.Process(identity["pid"])
                if abs(root.create_time() - identity["create_time"]) <= 0.001:
                    return None
            except psutil.NoSuchProcess:
                pass
            return True
        try:
            limits = _query(k, handle, 9, _Extended())
            if not limits.basic.flags & 0x2000 or limits.basic.flags & (0x800 | 0x1000):
                return None
            accounting = _query(k, handle, 1, _Basic())
            pids = _job_pids(k, handle, accounting.active + 16)
            if len(pids) != accounting.active:
                return None
            try:
                root = psutil.Process(identity["pid"])
                if abs(root.create_time() - identity["create_time"]) <= 0.001:
                    if identity["pid"] not in pids:
                        return None
                    process_handle = k.OpenProcess(0x1000, False, identity["pid"])
                    if not process_handle:
                        return None
                    try:
                        member = wintypes.BOOL()
                        if (
                            not k.IsProcessInJob(
                                process_handle, handle, ctypes.byref(member)
                            )
                            or not member.value
                        ):
                            return None
                    finally:
                        k.CloseHandle(process_handle)
            except psutil.NoSuchProcess:
                pass
            return not pids
        finally:
            k.CloseHandle(handle)
    except (KeyError, TypeError, ValueError, OSError, psutil.Error):
        return None


def verify_active_job(name, pid, create_time, scope):
    """Construct trusted identity only after independent active OS verification."""
    identity = {"version": 1, "name": name, "scope": scope, "pid": pid,
                "create_time": create_time, "verified": True}
    if scope != _scope() or abs(psutil.Process(pid).create_time() - create_time) > 0.001:
        raise ValueError("root generation mismatch")
    k = _kernel()
    handle = k.OpenJobObjectW(0x0004, False, name)
    if not handle:
        raise ValueError("job unavailable")
    try:
        limits = _query(k, handle, 9, _Extended())
        accounting = _query(k, handle, 1, _Basic())
        pids = _job_pids(k, handle, accounting.active + 16)
        if not limits.basic.flags & 0x2000 or limits.basic.flags & (0x800 | 0x1000) or not accounting.active or len(pids) != accounting.active or pid not in pids:
            raise ValueError("unsafe or empty job")
        process = k.OpenProcess(0x1000, False, pid)
        if not process:
            raise ValueError("root unavailable")
        try:
            member = wintypes.BOOL()
            if not k.IsProcessInJob(process, handle, ctypes.byref(member)) or not member.value:
                raise ValueError("root is not a member")
            if abs(psutil.Process(pid).create_time() - create_time) > 0.001:
                raise ValueError("root generation changed")
        finally:
            k.CloseHandle(process)
    finally:
        k.CloseHandle(handle)
    return identity


def abandoned_challenge(challenge):
    """Prove the issuing peer is gone and its server-named job is empty."""
    try:
        name, scope, peer = challenge["name"], challenge["scope"], challenge["peer"]
        if scope != _scope() or not name.startswith("Local\\AoiTalkResource-") or len(name) != len("Local\\AoiTalkResource-") + 64 or any(c not in "0123456789abcdef" for c in name[-64:]):
            return False
        try:
            process = psutil.Process(peer["pid"])
            if abs(process.create_time() - peer["create_time"]) <= 0.001:
                return False
        except psutil.NoSuchProcess:
            pass
        k = _kernel()
        ctypes.set_last_error(0)
        handle = k.OpenJobObjectW(0x0004, False, name)
        if not handle:
            return ctypes.get_last_error() == 2
        try:
            limits = _query(k, handle, 9, _Extended())
            accounting = _query(k, handle, 1, _Basic())
            return bool(limits.basic.flags & 0x2000) and not limits.basic.flags & (0x800 | 0x1000) and accounting.active == 0 and not _job_pids(k, handle, 16)
        finally:
            k.CloseHandle(handle)
    except (KeyError, TypeError, ValueError, OSError, psutil.Error):
        return False
