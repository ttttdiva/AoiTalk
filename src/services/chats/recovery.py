"""A delayed delivery, not a model call or a separate retry loop."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sys

from .. import aoidots_pc_tools, aoidots_verdict as verdict
from . import store


def ready(probe: str, since: str) -> bool:
    if probe != "home-mcp":
        # No trusted endpoint for arbitrary services. Check local connectivity only;
        # the normal route checks still apply. Never follow a URL from a report.
        if sys.platform == "win32":
            import ctypes
            flags = ctypes.c_ulong()
            return bool(ctypes.windll.wininet.InternetGetConnectedState(ctypes.byref(flags), 0))
        return True
    # 80_HomeMCPGateway/scripts/connect_tunnel.ps1 publishes every 30 s.
    try:
        path = aoidots_pc_tools._root() / ".runtime" / "supervisor-status.json"
        status = json.loads(path.read_text(encoding="utf-8-sig"))
        checked = datetime.fromisoformat(status["checked_at"])
        age = datetime.now(timezone.utc) - checked
        return (timedelta() <= age <= timedelta(seconds=90) and checked > datetime.fromisoformat(since)
                and all(status.get(key) is True for key in ("process_running", "healthy", "ready")))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return False


def postpone(member, probe: str, since: str) -> None:
    delay = min(1800, 2 * member.options.get("outage_delay", 30))
    member.options = {**member.options, "outage_delay": delay, "outage": [probe, since]}
    member.state, member.waits_until = "waiting", datetime.utcnow() + timedelta(seconds=delay)
    # A quota becoming available must not shorten a connection backoff.
    member.choice = {**(member.choice or {}), "waits": False}


async def defer(db, chat, member, ident, report):
    note = await store.write(db, chat, store.NOTE,
        "外部接続の復旧待ちです。再開時は同じ作業先で途中の結果を確認し、済んだ操作は繰り返さず未実施分だけ続けてください。",
        kind="note", to=[member.id], client_message_id=f"recovery:{ident}")
    postpone(member, verdict.transport(report) or "external", datetime.now(timezone.utc).isoformat())
    member.error = verdict.line(verdict.RECOVERY, report)
    if member.lead:
        chat.card.error = member.error
    return note
