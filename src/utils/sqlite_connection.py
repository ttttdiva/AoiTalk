"""SQLite connections that are closed when their ``with`` block ends.

``with sqlite3.connect(...) as db:`` only commits or rolls back; the connection stays
open.  In CPython 3.12 a connection also sits in a reference cycle (its statement
cache), so it is not freed when the last reference goes away but whenever the cyclic
garbage collector next runs -- on whichever thread happens to allocate at that moment,
very often the event-loop thread.  Closing a WAL-mode database then checkpoints and
flushes it, which on a saturated disk blocked the server loop for up to 90 s
(2026-11-15: 19 collections of 5-121 s that freed between 15 and 17,000 objects).

``connect()`` returns a connection whose ``with`` block closes it, so the thread that
used a connection pays for closing it.  A connection that is nevertheless garbage
collected unclosed is closed there, and the event is recorded (never logged from the
collector itself) for the event-loop watchdog to report with where it was opened.
"""

from __future__ import annotations

import collections
import os
import sqlite3
import sys
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class UnclosedConnectionReport:
    database: str
    opened_in: str
    close_seconds: float


_reports: collections.deque[UnclosedConnectionReport] = collections.deque(maxlen=64)


def drain_unclosed_connection_reports() -> list[UnclosedConnectionReport]:
    """Connections the garbage collector had to close since the last call."""
    drained = []
    while True:
        try:
            drained.append(_reports.popleft())
        except IndexError:
            return drained


def _opened_in() -> str:
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    if frame is None:
        return "?"
    code = frame.f_code
    return f"{os.path.basename(code.co_filename)}:{frame.f_lineno} {code.co_qualname}"


class ClosingConnection(sqlite3.Connection):
    """``with`` commits/rolls back like the stdlib connection and then closes."""

    def __init__(self, database, *args, **kwargs):
        super().__init__(database, *args, **kwargs)
        try:
            self._database = os.fspath(database)
        except TypeError:
            self._database = repr(database)
        self._opened_in = _opened_in()

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()

    def __del__(self):
        try:
            self.total_changes  # raises ProgrammingError once the connection is closed
        except Exception:
            return
        started = time.perf_counter()
        try:
            self.close()
        except Exception:
            pass
        _reports.append(
            UnclosedConnectionReport(
                getattr(self, "_database", "?"),
                getattr(self, "_opened_in", "?"),
                time.perf_counter() - started,
            )
        )


def connect(database, *args, **kwargs) -> ClosingConnection:
    """``sqlite3.connect`` returning a connection that its ``with`` block closes."""
    kwargs["factory"] = ClosingConnection
    return sqlite3.connect(database, *args, **kwargs)
