"""Server-local bridge with the same surface as ``RemoteControlBridge``.

Browser consumers (``BrowserAgentService`` and the site workflows) only need ``await request(command, **params)``,
``browser_backend`` and ``operation_lock``.  This object satisfies that surface
by driving the dedicated Edge profile in-process instead of sending commands to
a PC Bridge over WSS, so the callers do not change.

The dispatch hooks keep the hub's meaning: ``dispatch_preflight`` runs first and
may raise (nothing was sent); ``dispatch_gate`` runs last and, when supplied,
turns a rejection into a blocked, not-executed result.  Run-level exclusivity is
the callers' ``operation_lock``; the backend is not reentrant for concurrent runs.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from pc_bridge.sites import AUTO_OPEN_ORIGINS

from .runtime import LocalBrowserRuntime, LocalBrowserUnavailable

LOCAL_DEVICE_ID = "local"
BROWSER_UNAVAILABLE = "browser_unavailable"
TARGET_SELECTION_REQUIRED = "agent_browser_target_selection_required"
# The one dedicated Edge is shared by every consumer (``BrowserAgentService`` and
# the site workflows).  These codes all mean this run cannot use the adapter's
# current connection yet and has to choose its own tab again; the session ones
# also require rebuilding the connection first, because an interrupted consumer
# can leave the shared adapter holding a run or a tab it never released.
TARGET_RESELECT_CODES = frozenset({
    TARGET_SELECTION_REQUIRED,
    "agent_browser_session_faulted",
    "agent_browser_run_mismatch",
    "agent_browser_run_active",
    "agent_browser_target_changed",
    "agent_browser_target_gone",
    "agent_browser_target_mismatch",
    "agent_browser_targets_invalid",
    "agent_browser_target_binding_failed",
    "agent_browser_tab_handle_invalid",
    "agent_browser_rebind_pending",
    "agent_browser_epoch_changed",
})
SESSION_RESET_CODES = frozenset({
    "agent_browser_run_mismatch",
    "agent_browser_run_active",
    "agent_browser_rebind_pending",
    "agent_browser_epoch_changed",
    "agent_browser_session_faulted",
})
# Origins the bridge may open a missing tab for. The dedicated profile is the server's own
# browser, but opening arbitrary origins on a model's say-so stays out of scope.
OPEN_IF_MISSING_ORIGINS = AUTO_OPEN_ORIGINS
# Opening the site's tab goes through the shared broker connection, and the first
# attempt after the broker attaches to an already-running Edge can miss the new
# page even though the CDP target was created.  That single failure used to end
# the whole scan at the browser step, so the open is retried; nothing else is.
OPEN_TARGET_ATTEMPTS = 3
OPEN_TARGET_RETRY_SECONDS = 0.5
OPEN_TARGET_RETRY_CODES = frozenset({
    "agent_browser_target_open_failed",
    "agent_browser_outcome_unknown",
})
_logger = logging.getLogger(__name__)


def _origin(url: Any) -> str | None:
    if not isinstance(url, str) or not url:
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"{parsed.scheme}://{host}" + (f":{port}" if port else "")


def _general_commands() -> frozenset[str]:
    # Imported lazily: the allowlist lives next to the Bridge protocol and is stdlib-only.
    from pc_bridge.browser_commands import GENERAL_BROWSER_COMMANDS

    return frozenset(GENERAL_BROWSER_COMMANDS)


class LocalBrowserBridge:
    """Dedicated-profile browser exposed through the Bridge-shaped interface."""

    browser_backend = "agent_browser"
    device_id = LOCAL_DEVICE_ID
    # The local backend has no WSS epoch; callers that pin a connection treat it as constant.
    connection_epoch = 0
    supports_material_state_guard = False
    # Local end_run also drains a Playwright tab-close worker and verifies
    # that no dedicated tabs remain. Unlike a remote receipt, this can
    # legitimately outlast five seconds under server scheduling pressure.
    site_cleanup_timeout = 30

    def __init__(self, runtime: LocalBrowserRuntime | None = None) -> None:
        self.runtime = runtime or LocalBrowserRuntime()
        self.operation_lock = threading.Lock()
        self.owner: str | None = None
        self._site_run_id: str | None = None

    def _close_site_tabs(self) -> int:
        from .login import LocalBrowserLogin

        # The adapter is bound to the old target. Discard its local connection
        # before closing the page, so the next run can select a fresh target.
        self.runtime.close()
        return LocalBrowserLogin().close_site_tabs()

    async def _finish_site_run(self) -> None:
        # Drain cleanup even if the caller is cancelled: the operation lock
        # must not be released while a worker can still close pages.
        pending = asyncio.create_task(asyncio.to_thread(self._close_site_tabs))
        cancellation = None
        while True:
            try:
                count = await asyncio.shield(pending)
                _logger.info("Site run cleanup closed %d dedicated tabs", count)
                break
            except asyncio.CancelledError as exc:
                if pending.cancelled():
                    raise
                cancellation = exc
            except Exception:
                _logger.warning("Site dedicated tab cleanup failed", exc_info=True)
                if cancellation is None:
                    raise
                break
        if cancellation is not None:
            raise cancellation

    async def request(
        self,
        command: str,
        *,
        dispatch_preflight: Any = None,
        dispatch_gate: Any = None,
        **params: Any,
    ) -> dict[str, Any]:
        from pc_bridge.edge import EdgeBridgeError

        if command not in _general_commands():
            raise EdgeBridgeError("bridge_browser_command_unavailable")
        run_id = params.get("run_id")
        if command == "resolve_tab" and isinstance(run_id, str) and _origin(params.get("url")) in OPEN_IF_MISSING_ORIGINS:
            # Track even a failed/cancelled first navigation: end_run still
            # needs to clean up the page opened during target selection.
            self._site_run_id = run_id
        if command == "end_run" and self._site_run_id is not None and run_id == self._site_run_id:
            self._site_run_id = None
            try:
                try:
                    backend = self.runtime.get_backend()
                except LocalBrowserUnavailable:
                    raise EdgeBridgeError(BROWSER_UNAVAILABLE) from None
                return await backend.request(command, **params)
            finally:
                await self._finish_site_run()
        try:
            backend = self.runtime.get_backend()
        except LocalBrowserUnavailable:
            raise EdgeBridgeError(BROWSER_UNAVAILABLE) from None
        try:
            if dispatch_preflight is not None:
                await dispatch_preflight()
            if dispatch_gate is not None:
                dispatch_gate()
        except Exception:
            if dispatch_gate is None:
                raise
            return {
                "ok": False,
                "executed": False,
                "execution_status": "blocked",
                "error": "bridge_dispatch_preflight_rejected",
            }
        try:
            result = await backend.request(command, **params)
            if (command == "resolve_tab" and isinstance(run_id, str) and isinstance(result, dict)
                    and _origin(result.get("url")) in OPEN_IF_MISSING_ORIGINS):
                self._site_run_id = run_id
            return result
        except EdgeBridgeError as exc:
            origin = _origin(params.get("url"))
            code = str(exc)
            if command != "resolve_tab" or code not in TARGET_RESELECT_CODES:
                raise
            if code in SESSION_RESET_CODES:
                # Rebuild this connection before choosing a tab again: the
                # shared adapter's run/tab state came from someone else.
                await asyncio.to_thread(self.runtime.close)
                try:
                    backend = self.runtime.get_backend()
                except LocalBrowserUnavailable:
                    raise EdgeBridgeError(BROWSER_UNAVAILABLE) from None
            _logger.info("Local bridge re-selected its own tab after %s", code)
        # The Bridge exe picked its tab at setup; here the first resolve_tab
        # does it.  This is AoiTalk's own dedicated profile, so with no URL
        # the existing tab is selected instead of asking the owner to pick
        # one in a setup screen before ordinary chat can read tab names.
        await asyncio.to_thread(self._select_target, backend, origin)
        result = await backend.request(command, **params)
        if (isinstance(run_id, str) and isinstance(result, dict)
                and _origin(result.get("url")) in OPEN_IF_MISSING_ORIGINS):
            self._site_run_id = run_id
        return result

    def _select_target(self, backend: Any, origin: str | None) -> None:
        """Select the tab whose origin matches, opening one for an allowed origin if missing.

        With no origin, select the oldest existing tab of the dedicated
        profile (the same deterministic choice as duplicate origins).
        """
        from pc_bridge.edge import EdgeBridgeError

        try:
            rows = backend.local_setup("discover_targets", {}).get("targets")
        except EdgeBridgeError as exc:
            if str(exc) != "agent_browser_no_targets":
                raise
            rows = []
        matches = _matching_tabs(rows, origin) if origin else _all_tabs(rows)
        if not matches and origin in OPEN_IF_MISSING_ORIGINS:
            matches = _open_target_tab(backend, origin)
        if not matches:
            raise EdgeBridgeError("browser_target_not_found")
        # More than one tab of the same origin is normal in the dedicated profile (a
        # stray login tab). Use the oldest handle so repeated runs pick the same tab.
        chosen = min(matches)
        result = backend.local_setup("select_target", {"tab_id": chosen})
        if not isinstance(result, dict) or result.get("selected") is not True:
            raise EdgeBridgeError("browser_target_selection_unverified")


def _open_target_tab(backend: Any, origin: str) -> list[int]:
    """Open the site's tab and return the matching tab handles.

    The dedicated broker creates the page over the connection it shares with
    every other consumer, so the first attempt right after it attaches to an
    already-running Edge can fail while the tab is in fact being opened.  Only
    that open is retried: one transient failure here used to stop the whole run
    at the browser step, and the run needs just one usable tab.
    """
    from pc_bridge.edge import EdgeBridgeError

    last: EdgeBridgeError | None = None
    for attempt in range(OPEN_TARGET_ATTEMPTS):
        if attempt:
            time.sleep(OPEN_TARGET_RETRY_SECONDS * attempt)
        try:
            opened = backend.local_setup("open_target", {"url": origin + "/"})
        except EdgeBridgeError as exc:
            if str(exc) not in OPEN_TARGET_RETRY_CODES:
                raise
            last = exc
            continue
        matches = _matching_tabs(opened.get("targets") if isinstance(opened, dict) else None, origin)
        if matches:
            return matches
        last = None
    if last is not None:
        raise last
    return []


def _all_tabs(rows: Any) -> list[int]:
    if not isinstance(rows, list):
        return []
    return [
        row["tab_id"]
        for row in rows
        if isinstance(row, dict) and type(row.get("tab_id")) is int
    ]


def _matching_tabs(rows: Any, origin: str) -> list[int]:
    if not isinstance(rows, list):
        return []
    return [
        row["tab_id"]
        for row in rows
        if isinstance(row, dict) and row.get("origin") == origin and type(row.get("tab_id")) is int
    ]


_bridge: LocalBrowserBridge | None = None
_bridge_lock = threading.Lock()


def bridge() -> LocalBrowserBridge:
    """Return the process-wide local bridge (one dedicated Edge, one run at a time)."""
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = LocalBrowserBridge()
        return _bridge
