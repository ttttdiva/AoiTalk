"""Windows-only, local Playwright profile exclusion for a lost legacy awaiter."""

import os
import json
import subprocess
from pathlib import Path, PureWindowsPath
from uuid import UUID

import psutil

from . import HOME_ROOT, _DRAINING, native


def _secure_system(process) -> bool:
    # psutil may expose the Windows Secure System kernel process with an
    # empty executable name. Confirm the OS identity, not a name heuristic.
    if process.ppid() != 4 or abs(process.create_time() - psutil.boot_time()) > 5:
        return False
    pid, created = int(process.pid), process.create_time()
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (f"Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' | "
              "Select-Object ProcessId,ParentProcessId,Name,ExecutablePath | ConvertTo-Json -Compress")
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=3, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    row = json.loads(result.stdout)
    return (isinstance(row, dict) and row.get("ProcessId") == pid
            and row.get("ParentProcessId") == 4 and row.get("Name") == "Secure System"
            and row.get("ExecutablePath") is None and psutil.Process(pid).create_time() == created)


def _idle(owner: UUID) -> bool:
    # Node receives the profile on stdin. Exclude every surviving worker
    # before taking a fresh Chromium census so a pending launch cannot race it.
    for workers in (True, False):
        pids = psutil.pids()
        if os.getpid() not in pids:
            return False
        for pid in pids:
            try:
                process = psutil.Process(pid)
                name = process.name().casefold()
                if not name:
                    if _secure_system(process):
                        continue
                    return False
                if workers:
                    if name != "node.exe":
                        continue
                    argv = process.cmdline()
                    if len(argv) < 2 or any(PureWindowsPath(a).name.casefold() == "worker.mjs" for a in argv):
                        return False
                elif name in {"chrome.exe", "chromium.exe", "chrome-headless-shell.exe", "headless_shell.exe"}:
                    argv = process.cmdline()
                    if not argv or any(str(owner) in a.casefold() for a in argv):
                        return False
                    # The managed launcher always supplies an absolute user-data-dir.
                    # Refuse ambiguous, relative or abbreviated paths.
                    paths = [a.partition("=")[2] for a in argv if a.casefold().startswith("--user-data-dir")]
                    if len(paths) != 1 or not PureWindowsPath(paths[0]).is_absolute() or "~" in paths[0]:
                        return False
            except psutil.NoSuchProcess as exc:
                if exc.pid != pid or psutil.pid_exists(pid) is not False:
                    return False
    return True


def hold_idle_profiles(owner: UUID, barrier) -> bool:
    if os.name != "nt" or _DRAINING:
        return False
    try:
        data = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data").resolve(strict=True)
        guard = native().lock_managed_profiles(data, str(owner))
        barrier.callback(guard.close)
        return _idle(owner) and not _DRAINING
    except (AttributeError, KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError, psutil.Error):
        return False
