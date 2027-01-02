"""Observe CLI workspaces without running Git or file I/O on the HTTP loop."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import signal
import subprocess
from threading import Event

_CREATE_SUSPENDED = 0x00000004


def _capture(cwd: Path, stopped: Event, *args: str) -> bytes | None:
    if stopped.is_set():
        return None
    # The worker owns the process from creation through reap. Cancellation can
    # arrive while Windows CreateProcess is still waiting to return the handle.
    flags = 0
    job = None
    if os.name == "nt":
        # Git for Windows can start a second git.exe that inherits stdout.
        # Establish ownership before the launcher can spawn any descendants.
        from src.llm.codex_task_completion import (
            CodexTaskProtocolError,
            _WindowsProcessJob,
        )

        flags = subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED
    with subprocess.Popen(
        ["git", "--no-optional-locks", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=os.name == "posix",
    ) as child:
        try:
            if stopped.is_set():
                return None
            if os.name == "nt":
                job = _WindowsProcessJob(child)
                try:
                    job.resume()
                except CodexTaskProtocolError:
                    return None
            while not stopped.is_set():
                try:
                    output, _ = child.communicate(timeout=0.1)
                except subprocess.TimeoutExpired:
                    # Poll for cancellation only. There is no new deadline
                    # for valid work on a large repository.
                    continue
                return output if child.returncode == 0 else None
            return None
        finally:
            if job is not None:
                job.close()
            if child.returncode is None:
                try:
                    if os.name == "posix":
                        os.killpg(child.pid, signal.SIGKILL)
                    elif job is None:
                        child.kill()
                except ProcessLookupError:
                    pass
                child.communicate()


def _untracked_digest(path: Path, stopped: Event) -> bytes:
    digest = hashlib.sha256()
    try:
        if path.is_symlink():
            digest.update(os.fsencode(os.readlink(path)))
        else:
            with path.open("rb") as source:
                while not stopped.is_set() and (chunk := source.read(65536)):
                    digest.update(chunk)
    except OSError:
        # A concurrent removal or replacement is itself a change.
        digest.update(b"<unreadable>")
    return digest.digest()


def _snapshot(cwd: Path, stopped: Event) -> str | None:
    try:
        status = _capture(
            cwd,
            stopped,
            "status",
            "--porcelain=v2",
            "--branch",
            "-z",
            "--untracked-files=all",
            "--no-ahead-behind",
        )
        if status is None:
            return None
        digest = hashlib.sha256()
        seen_head = staged = unstaged = False
        records = iter(status.split(b"\0"))
        for record in records:
            if stopped.is_set():
                return None
            if not record:
                continue
            if record.startswith(b"# "):
                # Only the commit matters, including an unborn HEAD. A change
                # to a remote tracking branch is not an edit by this CLI.
                if not record.startswith(b"# branch.oid "):
                    continue
                seen_head = True
            elif record.startswith(b"? "):
                digest.update(_untracked_digest(cwd / os.fsdecode(record[2:]), stopped))
            elif record.startswith((b"1 ", b"2 ", b"u ")):
                # Porcelain v2 has XY = index and worktree status. A second
                # edit can leave XY unchanged, so include each dirty side's
                # binary diff. Keep both comparisons for conflicts/submodules.
                if len(record) < 6 or record[4:5] != b" ":
                    return None
                both = record.startswith(b"u ") or record[5:6] == b"S"
                staged |= both or record[2:3] != b"."
                unstaged |= both or record[3:4] != b"."
                if record.startswith(b"2 "):
                    # A rename/copy's original name is a separate NUL field,
                    # even when the filename itself looks like a status line.
                    original = next(records, None)
                    if not original:
                        return None
                    record += b"\0" + original
            else:
                return None
            digest.update(record)
            digest.update(b"\0")
        if not seen_head:
            return None
        for needed, args in (
            (unstaged, ("diff", "--binary")),
            (staged, ("diff", "--cached", "--binary")),
        ):
            if needed:
                patch = _capture(cwd, stopped, *args)
                if patch is None:
                    return None
                digest.update(patch)
            digest.update(b"\0")
        return digest.hexdigest()
    except OSError:
        return None


async def workspace_snapshot(cwd: str) -> str | None:
    """Keep the attempt alive until its owned Git process has been reaped."""
    stopped = Event()
    worker = asyncio.get_running_loop().run_in_executor(
        None, _snapshot, Path(cwd), stopped
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        stopped.set()
        # A second Stop must not orphan an in-flight spawn or its pipe reader.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise
