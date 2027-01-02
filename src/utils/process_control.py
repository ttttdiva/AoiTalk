"""Process cleanup shared by local subprocess users."""
from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess


def terminate_process_tree(process: asyncio.subprocess.Process) -> None:
    """Terminate a local process and its Windows child tree."""
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                capture_output=True,
                timeout=30,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            process.kill()
    except Exception:
        with contextlib.suppress(Exception):
            process.kill()
