"""Per-session conversation notification mute routes (Task b1735021 §4).

Registered by the lead in ``server.py`` / ``server_parts`` via
``register_conversation_notification_routes`` (same shape as
``register_conversation_dispatch_routes``).

- ``GET /api/conversations/{session_id}/notification-mute`` -> ``{muted}``
- ``PUT /api/conversations/{session_id}/notification-mute`` ``{muted}`` ->
  ``{muted}``

Only participants with read access to the session may read or change its
mute state. A mute suppresses notification delivery only; it never affects
message history, WebSocket delivery, or sync.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel

from ...services.conversation_notification_service import (
    is_conversation_muted,
    set_conversation_muted,
)
from ..router_helpers import cookie_auth_dependency
from ..uuid_http import parse_uuid_or_400

if TYPE_CHECKING:
    from ..server import WebChatServer


class NotificationMutePayload(BaseModel):
    muted: bool


def register_conversation_notification_routes(
    app: Application, server: "WebChatServer"
) -> None:
    """Register the per-session notification-mute routes."""

    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def _require_session_read_access(session_id: str, request: Request) -> str:
        user_info = await server._get_user_info_from_request(request)
        user_id = str((user_info or {}).get("id") or "default_user")
        if not await server._websocket_session_allowed(session_id, user_id):
            raise HTTPException(status_code=403, detail="Access denied")
        return user_id

    @app.get("/api/conversations/{session_id}/notification-mute")
    async def get_conversation_notification_mute(
        session_id: str,
        request: Request,
        _: None = Depends(require_auth),
    ) -> dict[str, Any]:
        parsed_session_id = parse_uuid_or_400(session_id, "session_id")
        user_id = await _require_session_read_access(session_id, request)
        db_manager = server._db_manager
        if db_manager is None:
            raise HTTPException(status_code=503, detail="Database unavailable")
        db_session = await db_manager.get_session()
        try:
            return {
                "muted": await is_conversation_muted(
                    db_session,
                    session_id=parsed_session_id,
                    user_id=user_id,
                )
            }
        finally:
            await db_session.close()

    @app.put("/api/conversations/{session_id}/notification-mute")
    async def put_conversation_notification_mute(
        session_id: str,
        payload: NotificationMutePayload,
        request: Request,
        _: None = Depends(require_auth),
    ) -> dict[str, Any]:
        parsed_session_id = parse_uuid_or_400(session_id, "session_id")
        user_id = await _require_session_read_access(session_id, request)
        db_manager = server._db_manager
        if db_manager is None:
            raise HTTPException(status_code=503, detail="Database unavailable")
        db_session = await db_manager.get_session()
        try:
            return {
                "muted": await set_conversation_muted(
                    db_session,
                    session_id=parsed_session_id,
                    user_id=user_id,
                    muted=payload.muted,
                    commit=True,
                )
            }
        finally:
            await db_session.close()
