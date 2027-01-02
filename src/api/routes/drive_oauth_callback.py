"""Browser return for the owner-bound Google Drive connections.

Google returns to the one registered Calendar redirect URI. The state prefix
selects the connection; the authenticated owner must match its one-time state.
"""
from __future__ import annotations

from urllib.parse import urlencode, urlparse

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse

from ...services.google_drive_oauth import DriveError
from ..public_base_path import with_public_base_path

_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class DriveOAuthComplete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: str = Field(min_length=1, max_length=150)
    code: str | None = Field(default=None, max_length=4096)
    error: str | None = Field(default=None, max_length=256)


def loopback_callback_handoff(redirect_uri: str, request_url: str, *, state, code, error,
                              state_prefix: str, result_key: str):
    """Relay to the known local WebUI; never exchange tokens without owner auth."""
    configured = urlparse(redirect_uri)
    incoming = urlparse(request_url)
    if (configured.scheme, configured.hostname, configured.port, configured.path) != (
        "http", "127.0.0.1", 3000, "/api/google-calendar/oauth/callback"
    ):
        return None
    if (incoming.scheme, incoming.hostname, incoming.port, incoming.path) != (
        configured.scheme, configured.hostname, configured.port, configured.path
    ):
        return None
    if not state or not state.startswith(state_prefix) or len(state) > 150:
        return None
    if len(code or "") > 4096 or len(error or "") > 256:
        return None
    fragment = urlencode({"state": state, "code": code or "", "error": error or ""})
    # Fragment is not sent to the frontend server or its access logs.
    return "http://127.0.0.1:3002" + with_public_base_path("/settings") + f"?{result_key}=complete#" + fragment


def drive_oauth_callback(service, owner, *, result_key: str, anchor: str, state_prefix: str):
    async def callback(request: Request, code=None, state=None, error=None):
        handoff = loopback_callback_handoff(
            service.credentials[2], str(request.url), state=state, code=code, error=error,
            state_prefix=state_prefix, result_key=result_key)
        if handoff:
            return RedirectResponse(handoff, status_code=303, headers=_HEADERS)
        try:
            user_id = await owner(request)
            await service.callback(user_id, code=code, state=state, error=error)
            result = "connected"
        except DriveError as exc:
            result = exc.code
        except HTTPException:
            result = "web_session_required"
        return RedirectResponse(with_public_base_path("/settings") + f"?{result_key}={result}#{anchor}",
                                status_code=303, headers=_HEADERS)

    return callback
