"""Read-only checks for App writers before moving workspace namespaces offline."""

import os
from pathlib import Path
import sqlite3

from sqlalchemy import text

from src.services.app_storage import _is_storage_link_or_reparse, app_namespace_root


def ensure_app_idle(session, ws: Path) -> None:
    """Reject unfinished or uncertain executions, including remote file handoffs."""
    # blocked is terminal for AppActionRun only. Unknown may still have an
    # execution owner, even if a transport no longer attempts to restart it.
    for table, terminal in (
        ("app_jobs", "'succeeded','failed','cancelled'"),
        ("app_action_runs", "'succeeded','failed','cancelled','blocked'"),
    ):
        count = session.execute(text(
            f"SELECT count(*) FROM {table} WHERE status IS NULL OR status NOT IN ({terminal})"
        )).scalar_one()
        if count:
            raise RuntimeError(f"{count} unfinished or uncertain {table}; cannot move App storage")

    namespace = app_namespace_root(ws, "_app_action_runs")
    path = namespace / "server-actions.sqlite3"
    for file in (path, *(path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        if os.path.lexists(file) and (_is_storage_link_or_reparse(file) or not file.is_file()):
            raise RuntimeError(f"Unexpected App journal file: {file}")
        if file != path and os.path.lexists(file) and not path.exists():
            raise RuntimeError(f"Missing App journal database for {file}")
    if not path.exists():
        return

    # An offline clean database needs no SQLite sidecars. If a WAL remains,
    # use SQLite's normal reader so committed transactions are visible.
    pending_journals = (path.with_name(path.name + suffix) for suffix in ("-wal", "-journal"))
    has_journal = any(file.exists() and file.stat().st_size for file in pending_journals)
    options = "mode=ro" if has_journal else "mode=ro&immutable=1"
    connection = sqlite3.connect(f"{path.absolute().as_uri()}?{options}", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        count, = connection.execute(
            "SELECT count(*) FROM server_action_runs "
            "WHERE status IS NULL OR status NOT IN ('succeeded','failed','cancelled')"
        ).fetchone()
        if count:
            raise RuntimeError(f"{count} unfinished or uncertain local App runs in {path}")
        reservations = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='server_action_reservations'"
        ).fetchone()
        if reservations:
            count, = connection.execute(
                "SELECT count(*) FROM server_action_reservations AS r "
                "LEFT JOIN server_action_runs AS j ON j.run_id=r.run_id "
                "WHERE r.status IS NULL OR (r.status <> 'failed' AND "
                "(r.status <> 'ready' OR j.run_id IS NULL))"
            ).fetchone()
            if count:
                raise RuntimeError(f"{count} pending or uncertain local App reservations in {path}")
    finally:
        connection.close()
