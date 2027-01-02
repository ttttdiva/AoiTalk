"""Read Grok Build's account-level /usage panel on CLI versions without headless usage."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import re
import threading
import time
from datetime import datetime, timedelta, timezone, tzinfo

from .quota_terminal import terminal_process

_VT = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_MONTHS = "January February March April May June July August September October November December".split()
_WEEKLY = re.compile(
    r"Weekly limit(?: \([^)\r\n]{1,80}\))?[\s│]*[█▓▒░■□▉▊▋▌▍▎▏ ]*"
    r"(?P<percent>\d{1,3}(?:\.\d+)?)%[\s│]*Resets:\s*"
    r"(?P<month>[A-Za-z]+) (?P<day>\d{1,2}),\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})(?!\d)",
    re.IGNORECASE,
)


def weekly_usage(panel: str, now: datetime, *, zone: tzinfo | None = None) -> tuple[float, str] | None:
    """The CLI displays a local month/day, without a year, alongside the weekly bar."""
    for match in reversed(list(_WEEKLY.finditer(panel))):
        percent = float(match["percent"])
        if percent > 100:
            continue
        try:
            month = _MONTHS.index(match["month"].title()) + 1
            year = now.astimezone(zone).year
            for candidate_year in (year, year + 1):
                reset = datetime(candidate_year, month, int(match["day"]), int(match["hour"]),
                                 int(match["minute"]), tzinfo=zone).astimezone(timezone.utc)
                if now < reset <= now + timedelta(days=7, minutes=1):
                    return percent, reset.isoformat()
        except ValueError:
            continue
    return None


def read_usage_panel(executable: str, cwd: Path) -> tuple[float, str] | None:
    # The slash-command menu confirms recognition before Enter. Never submit free text.
    deadline = time.monotonic() + 7
    with terminal_process([executable, "--no-alt-screen", "--no-subagents"], cwd=cwd, capture_output=True) as proc:
        chunks: queue.Queue[bytes] = queue.Queue(maxsize=130)

        def read() -> None:
            try:
                while True:
                    block = os.read(proc.stdout.fileno(), 8192)
                    chunks.put_nowait(block)
                    if not block:
                        return
            except (OSError, ValueError, queue.Full):
                return

        threading.Thread(target=read, daemon=True).start()
        data = bytearray()
        stage = 0
        while time.monotonic() < deadline and len(data) < 1024 * 1024:
            try:
                block = chunks.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if not block:
                break
            previous_end = len(data)
            data.extend(block)
            if b"\x1b[6n" in data[max(0, previous_end - 3):]:
                proc.stdin.write(b"\x1b[1;1R")
                proc.stdin.flush()
            panel = _VT.sub("", data.decode("utf-8", "replace"))
            if stage == 0 and re.search(r"│\s*>\s", panel):
                proc.stdin.write(b"/usage")
                proc.stdin.flush()
                stage = 1
            elif stage == 1 and re.search(r"/usage\s*View usage", panel, re.I):
                proc.stdin.write(b"\r")
                proc.stdin.flush()
                stage = 2
            elif stage == 2:
                measured = weekly_usage(panel, datetime.now(timezone.utc))
                if measured:
                    return measured
    return None
