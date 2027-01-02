"""Register the personal Google Drive connections behind one OAuth redirect URI."""
from __future__ import annotations

from starlette.requests import Request

from ...services.google_drive_document_service import STATE_PREFIX as DOCUMENT_STATE
from ...services.google_drive_health_service import STATE_PREFIX as HEALTH_STATE
from .personal_document_routes import register_personal_document_routes
from .personal_health_drive_routes import register_personal_health_drive_routes
from .personal_health_routes import register_personal_health_routes


def register_personal_drive_routes(app, server):
    """Return each connection's callback keyed by its OAuth state prefix."""

    register_personal_health_routes(app, server)
    callbacks = {
        HEALTH_STATE: register_personal_health_drive_routes(app, server),
        DOCUMENT_STATE: register_personal_document_routes(app, server),
    }

    @app.get("/api/personal-health-drive/oauth/callback")
    async def health_drive_callback(request: Request, code: str | None = None,
                                    state: str | None = None, error: str | None = None):
        # Either connection may be using this registered redirect URI.
        prefix = DOCUMENT_STATE if (state or "").startswith(DOCUMENT_STATE) else HEALTH_STATE
        return await callbacks[prefix](request, code, state, error)

    return callbacks
