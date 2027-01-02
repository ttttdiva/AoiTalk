"""Give each Windows CLI its own lifetime, including processes inheriting its pipes."""
from __future__ import annotations

import asyncio
import ctypes
import os
import subprocess

from src.shared_local_runtime import windows_job as win


async def spawn_cli(*cmd: str, **kwargs) -> asyncio.subprocess.Process:
    if os.name != "nt":
        return await asyncio.create_subprocess_exec(*cmd, **kwargs)

    kernel = win._kernel32()
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError()
    process = None
    try:
        limits = win._ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = win.KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
            job, win.EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            raise ctypes.WinError()

        # No CLI code may create children until membership is established.
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW | 0x4  # CREATE_SUSPENDED
        process = await asyncio.create_subprocess_exec(*cmd, **kwargs)
        handle = int(getattr(process, "_transport").get_extra_info("subprocess")._handle)
        if not kernel.AssignProcessToJobObject(job, handle):
            raise ctypes.WinError()

        # Popen closes the initial thread handle. Resume the suspended process by its owned handle.
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = [win.HANDLE]
        resume.restype = ctypes.c_long
        if status := resume(handle):
            raise OSError(f"NtResumeProcess failed: {status:#x}")
        # Process.wait() also waits for pipe EOF, which a grandchild can keep open indefinitely.
        exited = getattr(asyncio.get_running_loop(), "_proactor").wait_for_handle(handle)
        exited.add_done_callback(lambda _: kernel.CloseHandle(job))
        return process
    except BaseException:
        kernel.CloseHandle(job)
        if process is not None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        raise
