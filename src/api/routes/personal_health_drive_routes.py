"""Owner-only Google Drive health import endpoints."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...services.google_drive_health_service import DriveHealthError, GoogleDriveHealthService, GoogleDriveHealthWorker, STATE_PREFIX, set_active_health_service
from .drive_oauth_callback import DriveOAuthComplete, drive_oauth_callback
from .personal_ledger_routes import require_interactive_owner


class DriveHealthSettings(BaseModel):
    configured: bool
    connected: bool
    email: str | None
    folder_ids: list[str]
    enabled: bool
    imported_files: int
    last_sync_at: str | None
    sync_status: str


class HealthSummaryRow(BaseModel):
    start: str
    end: str
    metric: str
    unit: str
    count: int
    days: int
    missing_days: int
    partial: bool
    min: str
    max: str
    mean: str
    total: str | None
    completed_mean: str | None


class HealthCoverage(BaseModel):
    metric: str
    recorded_days: int
    missing_days: int
    today_recorded: bool | None


class DriveHealthSummary(BaseModel):
    status: str
    period: str
    start: str
    end: str
    skipped_files: int
    rows: list[HealthSummaryRow]
    coverage: list[HealthCoverage]
    conflict_metrics: list[str]
    synced_at: str | None
    unknown_columns: list[str] = Field(default_factory=list)


class DriveHealthChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    confirmed: StrictBool
    metric: Literal["steps", "sleep", "spo2", "heart_rate"]
    period: Literal["day", "week", "month"]
    start: str | None = Field(default=None, max_length=10)
    end: str | None = Field(default=None, max_length=10)


class DriveHealthFolder(BaseModel):
    id: str
    name: str


class DriveHealthConnectResponse(BaseModel):
    authorization_url: str


class DriveHealthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder_ids: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(max_length=200)
    enabled: StrictBool


class DriveHealthDisconnect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delete_history: StrictBool = False


def register_personal_health_drive_routes(app, server):
    service = GoogleDriveHealthService(lambda: server._db_manager.get_session())
    set_active_health_service(service)
    worker = GoogleDriveHealthWorker(service)
    server._register_lifecycle_pair(worker.start, worker.stop)

    async def owner(request: Request) -> UUID:
        return UUID(await require_interactive_owner(server, request))

    async def invoke(awaitable):
        try:
            return await awaitable
        except DriveHealthError as exc:
            raise HTTPException(exc.status, exc.code) from None

    @app.get("/api/personal-health-drive/settings", response_model=DriveHealthSettings)
    async def health_drive_settings(user_id: UUID = Depends(owner)):
        return await invoke(service.settings(user_id))

    @app.get("/api/personal-health-drive/summary", response_model=DriveHealthSummary)
    async def health_drive_summary(response: Response, period: str = "day", start: str | None = None,
                                   end: str | None = None, user_id: UUID = Depends(owner)):
        response.headers["Cache-Control"] = "private, no-store"
        return await invoke(service.summary(user_id, period=period, start=start, end=end))

    @app.post("/api/personal-health-drive/chat-summary", response_model=DriveHealthSummary)
    async def health_chat_summary(payload: DriveHealthChatRequest, request: Request, response: Response,
                                  user_id: UUID = Depends(owner)):
        response.headers["Cache-Control"] = "private, no-store"
        if not payload.confirmed or request.headers.getlist("x-aoitalk-personal-owner") != [str(user_id)]:
            raise HTTPException(403, "health_reference_denied")
        return await invoke(service.private_chat_summary(
            actor=user_id, session_id=payload.session_id, metric=payload.metric,
            period=payload.period, start=payload.start, end=payload.end,
        ))

    @app.post("/api/personal-health-drive/connect", response_model=DriveHealthConnectResponse)
    async def health_drive_connect(user_id: UUID = Depends(owner)):
        return {"authorization_url": await invoke(service.authorize(user_id))}

    # This also handles the existing Calendar redirect URI when the Calendar
    # client configuration is reused. The authenticated browser owner must
    # match the one-time state in their own database row.
    callback = drive_oauth_callback(service, owner, result_key="health_drive", anchor="google-drive-health",
                                    state_prefix=STATE_PREFIX)

    @app.post("/api/personal-health-drive/complete", response_model=DriveHealthSettings)
    async def health_drive_complete(payload: DriveOAuthComplete, user_id: UUID = Depends(owner)):
        # The original state/PKCE verification is unchanged. A different
        # browser account cannot consume another owner's authorization.
        await invoke(service.callback(user_id, **payload.model_dump()))
        return await invoke(service.settings(user_id))

    @app.get("/api/personal-health-drive/folders", response_model=list[DriveHealthFolder])
    async def health_drive_folders(user_id: UUID = Depends(owner)):
        return await invoke(service.folders(user_id))

    @app.patch("/api/personal-health-drive/settings", response_model=DriveHealthSettings)
    async def health_drive_configure(payload: DriveHealthConfig, user_id: UUID = Depends(owner)):
        return await invoke(service.configure(user_id, **payload.model_dump()))

    @app.post("/api/personal-health-drive/sync", response_model=DriveHealthSettings)
    async def health_drive_sync(user_id: UUID = Depends(owner)):
        return await invoke(service.sync(user_id))

    @app.post("/api/personal-health-drive/disconnect", response_model=DriveHealthSettings)
    async def health_drive_disconnect(payload: DriveHealthDisconnect, user_id: UUID = Depends(owner)):
        return await invoke(service.disconnect(user_id, delete_history=payload.delete_history))

    return callback
