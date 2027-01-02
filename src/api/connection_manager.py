"""WebSocket 接続管理 (server.py から移設)"""

import asyncio
import logging
import threading
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

from starlette.websockets import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    """Manages WebSocket connections with per-user session support"""

    def __init__(self) -> None:
        self.active_connections: Set[WebSocket] = set()
        self.connection_contexts: Dict[WebSocket, Dict[str, Optional[str]]] = {}
        self._latest_session_id: Optional[str] = None
        # Legacy shared chat history (for backward compatibility when auth disabled)
        self.chat_history: List[dict] = []
        self.max_history = 100

        # Per-user sessions for multi-user support
        # Maps user_id -> WebSession (when WEB_SESSION_AVAILABLE)
        self.user_sessions: Dict[str, Any] = {}
        self._authorization_checker: Optional[
            Callable[[WebSocket], Awaitable[bool]]
        ] = None
        self._admin_role_checker: Optional[
            Callable[[WebSocket], Awaitable[bool]]
        ] = None
        self._owner_loop: Optional[asyncio.AbstractEventLoop] = None
        self._registration_lock = threading.RLock()
        self._send_queues: Dict[WebSocket, asyncio.Queue] = {}
        self._writer_tasks: Dict[WebSocket, asyncio.Task] = {}
        self._bootstrap_pending: Dict[WebSocket, int] = {}
        self._closing_tasks: Set[asyncio.Task] = set()
        self.max_send_queue = 5000
        self.authorization_cache_seconds = 3.0

    def set_authorization_checker(
        self, checker: Optional[Callable[[WebSocket], Awaitable[bool]]]
    ) -> None:
        """Set the callback used to revalidate authenticated push recipients."""
        self._authorization_checker = checker

    def set_admin_role_checker(
        self, checker: Optional[Callable[[WebSocket], Awaitable[bool]]]
    ) -> None:
        """Set the callback used to evaluate admin role at push time."""
        self._admin_role_checker = checker

    async def connect(
        self,
        websocket: WebSocket,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        is_admin: bool = False,
        include_shared_history: bool = True,
        initial_messages_factory: Optional[Callable[[], List[dict]]] = None,
    ) -> None:
        """Accept new WebSocket connection"""
        await websocket.accept()
        with self._registration_lock:
            self._owner_loop = asyncio.get_running_loop()
            self.active_connections.add(websocket)
            self.connection_contexts[websocket] = {
                "user_id": user_id,
                "session_id": session_id,
                "is_admin": is_admin,
            }
            if session_id:
                self._latest_session_id = session_id
            logger.info(
                f"Client connected. Total connections: {len(self.active_connections)}"
            )

            # Registration, resume snapshot and enqueue all happen without yielding.
            # A broadcast can therefore occur only before the snapshot or after all
            # replay messages have been queued.
            self._send_queues[websocket] = asyncio.Queue()
            self._bootstrap_pending[websocket] = 0
            self._writer_tasks[websocket] = asyncio.create_task(self._writer(websocket))
            try:
                if initial_messages_factory is not None:
                    for message in initial_messages_factory():
                        if not self._enqueue(websocket, message, bootstrap=True):
                            break
                history = self.chat_history if include_shared_history else []
                self._enqueue(websocket, {"type": "chat_history", "data": history}, bootstrap=True)
            except Exception:
                self.disconnect(websocket)
                raise

    def _enqueue(
        self, websocket: WebSocket, message: dict, *, admin_only: bool = False,
        bootstrap: bool = False,
    ) -> bool:
        queue = self._send_queues.get(websocket)
        if queue is None:
            return False
        # Resume may contain more than max_send_queue retained events. Bound
        # live backlog independently, without discarding a valid replay.
        if not bootstrap and queue.qsize() - self._bootstrap_pending[websocket] >= self.max_send_queue:
            logger.warning("WebSocket send queue full; disconnecting slow client")
            self.disconnect(websocket)
            task = asyncio.create_task(self._close_connection(websocket, 1013))
            self._closing_tasks.add(task)
            task.add_done_callback(self._closing_tasks.discard)
            return False
        if bootstrap:
            self._bootstrap_pending[websocket] += 1
        queue.put_nowait((message, admin_only, bootstrap))
        return True

    async def _close_connection(self, websocket: WebSocket, code: int) -> None:
        try:
            await websocket.close(code=code)
        except Exception:
            logger.debug("Failed to close WebSocket", exc_info=True)

    async def _writer(self, websocket: WebSocket) -> None:
        queue = self._send_queues[websocket]
        authorized_until = 0.0
        try:
            while True:
                message, admin_only, bootstrap = await queue.get()
                if bootstrap:
                    self._bootstrap_pending[websocket] -= 1
                now = time.monotonic()
                if self._authorization_checker is not None and now >= authorized_until:
                    if not await self._authorization_checker(websocket):
                        await self._close_connection(websocket, 1008)
                        break
                    authorized_until = time.monotonic() + self.authorization_cache_seconds
                if admin_only:
                    if self._admin_role_checker is None:
                        logger.error("admin_only broadcast requested without admin_role_checker")
                        continue
                    if not await self._admin_role_checker(websocket):
                        continue
                await websocket.send_json(message)
        except asyncio.CancelledError:
            raise
        except (OSError, ConnectionError) as exc:
            logger.info("Client connection lost during broadcast: %s", exc)
        except Exception:
            logger.exception("Error sending WebSocket message")
        finally:
            self.disconnect(websocket)

    async def send(self, websocket: WebSocket, message: dict) -> None:
        """Enqueue a message for one connection without waiting for socket I/O."""
        self._enqueue(websocket, message)

    def disconnect(self, websocket: WebSocket) -> None:
        """Remove WebSocket connection"""
        with self._registration_lock:
            context = self.connection_contexts.get(websocket, {})
            self.active_connections.discard(websocket)
            self.connection_contexts.pop(websocket, None)
            self._send_queues.pop(websocket, None)
            self._bootstrap_pending.pop(websocket, None)
            writer = self._writer_tasks.pop(websocket, None)
            if writer is not None:
                try:
                    current = asyncio.current_task()
                except RuntimeError:
                    current = None
                if writer is not current and not writer.done():
                    writer.cancel()
            if not self.active_connections:
                self._owner_loop = None
            if context.get("session_id") == self._latest_session_id:
                self._latest_session_id = self._resolve_any_active_session_id()
            logger.info(
                f"Client disconnected. Total connections: {len(self.active_connections)}"
            )

    async def disconnect_user(self, user_id: str, code: int = 1008) -> None:
        """Close every WebSocket owned by a user on the socket owner loop."""
        current_loop = asyncio.get_running_loop()
        owner_loop = self._owner_loop
        if owner_loop and owner_loop.is_running() and owner_loop is not current_loop:
            future = asyncio.run_coroutine_threadsafe(
                self._disconnect_user_on_owner_loop(user_id, code), owner_loop
            )
            await asyncio.wrap_future(future)
            return
        await self._disconnect_user_on_owner_loop(user_id, code)

    async def _disconnect_user_on_owner_loop(self, user_id: str, code: int) -> None:
        for connection in list(self.active_connections):
            context = self.connection_contexts.get(connection, {})
            if str(context.get("user_id")) != str(user_id):
                continue
            self.disconnect(connection)
            try:
                await connection.close(code=code)
            except Exception:
                pass

    def _resolve_any_active_session_context(self) -> Optional[Dict[str, Optional[str]]]:
        for context in self.connection_contexts.values():
            session_id = context.get("session_id")
            if session_id:
                return dict(context)
        return None

    def _resolve_any_active_session_id(self) -> Optional[str]:
        context = self._resolve_any_active_session_context()
        return context.get("session_id") if context else None

    def get_latest_session_context(self) -> Optional[Dict[str, Optional[str]]]:
        """Return context for the most recent connected chat session."""
        if self._latest_session_id:
            for context in self.connection_contexts.values():
                if context.get("session_id") == self._latest_session_id:
                    return dict(context)
            self._latest_session_id = None

        context = self._resolve_any_active_session_context()
        self._latest_session_id = context.get("session_id") if context else None
        return context

    def get_latest_session_id(self) -> Optional[str]:
        """Return the most recent connected chat session, if it is still active."""
        context = self.get_latest_session_context()
        return context.get("session_id") if context else None

    async def broadcast(
        self,
        message: dict,
        *,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        admin_only: bool = False,
        prepare: Optional[Callable[[dict], dict]] = None,
    ) -> None:
        """Send message to matching connected clients."""
        current_loop = asyncio.get_running_loop()
        with self._registration_lock:
            owner_loop = self._owner_loop
            if not owner_loop or not owner_loop.is_running() or owner_loop is current_loop:
                self._broadcast_now(message, session_id, user_id, admin_only, prepare)
                return
            future = asyncio.run_coroutine_threadsafe(
                self._broadcast_on_owner_loop(message, session_id, user_id, admin_only, prepare),
                owner_loop,
            )
        await asyncio.wrap_future(future)

    async def _broadcast_on_owner_loop(
        self, message: dict, session_id: Optional[str], user_id: Optional[str],
        admin_only: bool, prepare: Optional[Callable[[dict], dict]],
    ) -> None:
        with self._registration_lock:
            self._broadcast_now(message, session_id, user_id, admin_only, prepare)

    def _broadcast_now(
        self, message: dict, session_id: Optional[str], user_id: Optional[str],
        admin_only: bool, prepare: Optional[Callable[[dict], dict]],
    ) -> None:
        if prepare is not None:
            message = prepare(message)
        target_session_id = session_id
        if target_session_id is None:
            target_session_id = message.get("session_id")
        if target_session_id is None and isinstance(message.get("data"), dict):
            target_session_id = message["data"].get("session_id")
        for connection in list(self.active_connections):
            context = self.connection_contexts.get(connection, {})
            if target_session_id and context.get("session_id") != target_session_id:
                continue
            if user_id and context.get("user_id") != user_id:
                continue
            self._enqueue(connection, message, admin_only=admin_only)

    def add_to_history(self, entry: dict) -> None:
        """Add message to chat history"""
        self.chat_history.append(entry)
        if len(self.chat_history) > self.max_history:
            self.chat_history = self.chat_history[-self.max_history :]

    def clear_history(self) -> None:
        """Clear chat history"""
        self.chat_history.clear()
