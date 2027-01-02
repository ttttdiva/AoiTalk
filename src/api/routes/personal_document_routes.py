"""Owner-only Drive scan-folder intake and personal document follow-ups."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.operations import Depends, Query

from ...services.clip_ingest_storage import ClipIngestStorage
from ...services.google_drive_document_service import (
    SCOPE_TRASH, STATE_PREFIX, GoogleDriveDocumentService, GoogleDriveDocumentWorker,
)
from ...services.google_drive_oauth import SCOPE_READONLY, DriveError
from ...services.personal_document_followups import FollowupError, PersonalDocumentFollowupService
from ...services.task_management_service import TaskManagementError
from .drive_oauth_callback import DriveOAuthComplete, drive_oauth_callback
from .personal_ledger_routes import require_interactive_owner


class DocumentDriveSettings(BaseModel):
    configured: bool
    connected: bool
    email: str | None
    can_trash: bool
    folder_id: str | None
    folder_name: str | None
    archive_node_id: str | None
    archive_title: str | None
    recognition: Literal["ai", "local"]
    enabled: bool
    trash_enabled: bool
    last_sync_at: str | None
    sync_status: str
    stored: int
    failed: int
    waiting: int
    excluded: int
    trashed: int


class DocumentDriveConnect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_trash: StrictBool


class DocumentDriveAuthorization(BaseModel):
    authorization_url: str


class DocumentDriveFolder(BaseModel):
    id: str
    name: str


class DocumentDriveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder_id: str = Field(min_length=1, max_length=255)
    enabled: StrictBool
    recognition: Literal["ai", "local"]
    trash_enabled: StrictBool


class DocumentDriveReceipt(BaseModel):
    id: str
    file_id: str
    revision: str
    name: str
    status: Literal["excluded", "pending", "importing", "stored", "failed", "missing"]
    replacement: bool
    duplicate: bool
    error_message: str | None
    topic_node_id: str | None
    preserved: bool
    ocr_status: str | None
    unread_pages: list[int]
    trash_status: Literal["none", "pending", "trashing", "trashed", "blocked"]
    trash_reason: str | None
    updated_at: str


class DocumentDriveReceiptPage(BaseModel):
    items: list[DocumentDriveReceipt]
    has_more: bool


class DocumentFollowup(BaseModel):
    id: str
    topic_node_id: str
    document_title: str
    document_name: str
    kind: Literal["printed_deadline", "suggested_recheck"]
    field_label: str
    suggested_date: str
    printed_date: str
    page_index: int
    basis: str
    action: str
    status: Literal["open", "accepted", "dismissed"]
    task_id: str | None


class DocumentFollowupList(BaseModel):
    items: list[DocumentFollowup]


class DocumentFollowupAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on_date: date | None = None


def register_personal_document_routes(app, server):
    """Register the routes and return this connection's OAuth callback."""

    async def session_factory():
        return await server._db_manager.get_session()

    drive = GoogleDriveDocumentService(
        session_factory,
        storage=lambda: ClipIngestStorage(Path(server._resolve_workspace_root()), create_root=False),
        config=getattr(server, "config", None),
    )
    followups = PersonalDocumentFollowupService(session_factory)
    worker = GoogleDriveDocumentWorker(drive)
    server._register_lifecycle_pair(worker.start, worker.stop)

    async def owner(request: Request) -> UUID:
        return UUID(await require_interactive_owner(server, request))

    async def invoke(awaitable):
        try:
            return await awaitable
        except DriveError as exc:
            raise HTTPException(exc.status, exc.code) from None
        except FollowupError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        except TaskManagementError as exc:
            raise HTTPException(exc.status_code, "タスクを作成できませんでした。") from None

    @app.get("/api/personal-documents/drive/settings", response_model=DocumentDriveSettings)
    async def document_drive_settings(user_id: UUID = Depends(owner)):
        return await invoke(drive.settings(user_id))

    @app.post("/api/personal-documents/drive/connect", response_model=DocumentDriveAuthorization)
    async def document_drive_connect(payload: DocumentDriveConnect, user_id: UUID = Depends(owner)):
        scope = SCOPE_TRASH if payload.allow_trash else SCOPE_READONLY
        return {"authorization_url": await invoke(drive.authorize(user_id, scope=scope))}

    @app.post("/api/personal-documents/drive/complete", response_model=DocumentDriveSettings)
    async def document_drive_complete(payload: DriveOAuthComplete, user_id: UUID = Depends(owner)):
        await invoke(drive.callback(user_id, **payload.model_dump()))
        return await invoke(drive.settings(user_id))

    @app.get("/api/personal-documents/drive/folders", response_model=list[DocumentDriveFolder])
    async def document_drive_folders(query: str = Query(default="", max_length=100), user_id: UUID = Depends(owner)):
        return await invoke(drive.folders(user_id, query=query))

    @app.patch("/api/personal-documents/drive/settings", response_model=DocumentDriveSettings)
    async def document_drive_configure(payload: DocumentDriveConfig, user_id: UUID = Depends(owner)):
        return await invoke(drive.configure(user_id, **payload.model_dump()))

    @app.post("/api/personal-documents/drive/sync", response_model=DocumentDriveSettings)
    async def document_drive_sync(user_id: UUID = Depends(owner)):
        return await invoke(drive.sync(user_id))

    @app.post("/api/personal-documents/drive/disconnect", response_model=DocumentDriveSettings)
    async def document_drive_disconnect(user_id: UUID = Depends(owner)):
        return await invoke(drive.disconnect(user_id))

    @app.get("/api/personal-documents/drive/receipts", response_model=DocumentDriveReceiptPage)
    async def document_drive_receipts(limit: int = Query(default=50, ge=1, le=100),
                                      offset: int = Query(default=0, ge=0, le=100_000),
                                      user_id: UUID = Depends(owner)):
        return await invoke(drive.receipts(user_id, limit=limit, offset=offset))

    @app.post("/api/personal-documents/drive/receipts/{receipt_id}/retry", response_model=DocumentDriveReceipt)
    async def document_drive_retry(receipt_id: UUID, user_id: UUID = Depends(owner)):
        return await invoke(drive.retry(user_id, receipt_id))

    @app.post("/api/personal-documents/drive/receipts/{receipt_id}/trash", response_model=DocumentDriveReceipt)
    async def document_drive_trash(receipt_id: UUID, user_id: UUID = Depends(owner)):
        return await invoke(drive.trash(user_id, receipt_id))

    @app.get("/api/personal-documents/followups", response_model=DocumentFollowupList)
    async def document_followups(status: Literal["open", "accepted", "dismissed"] = "open",
                                 user_id: UUID = Depends(owner)):
        return {"items": await invoke(followups.list(user_id, status=status))}

    @app.post("/api/personal-documents/followups/{followup_id}/accept", response_model=DocumentFollowup)
    async def document_followup_accept(followup_id: UUID, payload: DocumentFollowupAccept,
                                       user_id: UUID = Depends(owner)):
        return await invoke(followups.accept(user_id, followup_id, on_date=payload.on_date))

    @app.post("/api/personal-documents/followups/{followup_id}/dismiss", response_model=DocumentFollowup)
    async def document_followup_dismiss(followup_id: UUID, user_id: UUID = Depends(owner)):
        return await invoke(followups.dismiss(user_id, followup_id))

    return drive_oauth_callback(drive, owner, result_key="document_drive", anchor="personal-documents-drive",
                                state_prefix=STATE_PREFIX)
