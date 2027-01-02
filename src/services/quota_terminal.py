"""Run an interactive provider CLI on an owned terminal without opening a desktop window."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import shutil
import signal
import subprocess


@contextmanager
def terminal_process(argv: list[str], *, cwd: Path, capture_output: bool = False):
    """Yield a process with byte streams. Only this invocation and its children are stopped."""
    with ExitStack() as stack:
        if os.name == "nt":
            host = Path(os.environ["SystemRoot"]) / "System32" / "conhost.exe"
            proc = subprocess.Popen(
                [str(host), "--headless", "--width", "120", "--height", "40", *argv],
                cwd=cwd, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if capture_output else subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            import pty

            master, slave = pty.openpty()
            with os.fdopen(slave, "rb", buffering=0) as tty:
                proc = subprocess.Popen(argv, cwd=cwd, stdin=tty, stdout=tty,
                                        stderr=tty, start_new_session=True)
            reader = stack.enter_context(os.fdopen(master, "rb", buffering=0))
            proc.stdin = stack.enter_context(os.fdopen(os.dup(reader.fileno()), "wb", buffering=0))
            if capture_output:
                proc.stdout = reader
            else:
                # Drain render updates so a full PTY buffer cannot block the CLI.
                import threading
                import io
                def drain():
                    try:
                        with open(os.devnull, "wb") as sink:
                            shutil.copyfileobj(reader, sink, io.DEFAULT_BUFFER_SIZE)
                    except (OSError, ValueError):
                        pass
                threading.Thread(target=drain, daemon=True).start()
        try:
            yield proc
        finally:
            if proc.poll() is None:
                if os.name == "nt":
                    killer = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                    subprocess.run([str(killer), "/PID", str(proc.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False)
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            try:
                proc.wait(timeout=3)
            finally:
                for stream in (proc.stdin, proc.stdout):
                    if stream is not None:
                        stream.close()
