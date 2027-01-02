"""投稿・メディア運用の操作 API。共通の Operations ルーターへ登録する。"""
from __future__ import annotations

import hmac
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from src.api.operations import Depends, Query

from ...api.media_operations_setup_routes import PlatformAccountDetailResponse
from ...api.operations_routes import (
    ActionDecisionRequest,
    ActionListResponse,
    ActionResponse,
    AttemptCreateRequest,
    AttemptResponse,
    _invoke,
    _OperationsModel,
    _OperationsResponseModel,
    _with_session,
)
from ...services import operations_service as service
from ...services.media_operations_package_service import build_action_package


class MediaActionPackageAsset(_OperationsModel):
    ordinal: int
    role: str
    status: str
    reference_type: str
    reference_id: str | None = None
    artifact_id: str | None = None
    filename: str | None = None
    archive_path: str | None = None
    extension: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    reason: str | None = None


class MediaActionPackageManifest(_OperationsModel):
    schema_version: Literal["mediaops.action-package.v1"]
    action: dict[str, Any]
    source: dict[str, Any]
    payload: dict[str, Any]
    assets: list[MediaActionPackageAsset]
    status: Literal["verified", "partial"]
    reasons: list[dict[str, Any]]
    receipt: dict[str, Any]
    limits: dict[str, int]


class MediaActionPackagePreview(_OperationsModel):
    manifest: MediaActionPackageManifest
    manifest_sha256: str
    filename: str


class MediaActionCreateRequest(_OperationsModel):
    """Strict wire model for a typed MediaOps manual action proposal."""

    action_type: str | None = Field(default=None, max_length=64)
    # ``operation_key`` is the descriptive alias used by MediaOps clients;
    # the service persists the canonical ``action_type`` value.
    operation_key: str | None = Field(default=None, max_length=64)
    platform: Literal["x", "pixiv", "dlsite", "patreon", "youtube", "instagram", "fanza", "tiktok"]
    content_item_id: str
    content_variant_id: str
    content_variant_revision_id: str
    persona_revision_id: str
    connection_id: str
    platform_account_id: str | None = None
    platform_account_revision_id: str | None = None
    project_id: str | None = None
    content_item_hash: str | None = Field(default=None, max_length=64)
    content_variant_hash: str | None = Field(default=None, max_length=64)
    content_variant_revision_hash: str | None = Field(default=None, max_length=64)
    variant_revision_hash: str | None = Field(default=None, max_length=64)
    content_variant_revision_version: int | None = Field(default=None, ge=1)
    variant_revision_version: int | None = Field(default=None, ge=1)
    persona_revision_hash: str | None = Field(default=None, max_length=64)
    platform_account_revision_hash: str | None = Field(default=None, max_length=64)
    payload: dict[str, Any]
    payload_hash: str | None = Field(default=None, max_length=64)
    artifact_hashes: list[str] = Field(default_factory=list, max_length=100)
    qa: dict[str, Any] = Field(default_factory=dict)
    rights: dict[str, Any] = Field(default_factory=dict)
    schedule: dict[str, Any] = Field(default_factory=dict)
    adapter_target: dict[str, Any] = Field(default_factory=dict)
    execution_mode: Literal["manual", "provider"] = "manual"
    capability_snapshot_id: str | None = None
    capability_snapshot_hash: str | None = Field(default=None, max_length=64)
    adapter_key: str | None = Field(default=None, max_length=128)
    adapter_version: str | None = Field(default=None, max_length=32)
    credential_state_hash: str | None = Field(default=None, max_length=64)
    execution_key: str | None = Field(default=None, max_length=255)
    idempotency_key: str | None = Field(default=None, max_length=255)
    origin_agent_id: str | None = None
    origin_agent_run_id: str | None = None
    origin_work_item_id: str | None = None

    @model_validator(mode="after")
    def require_action_type(self) -> "MediaActionCreateRequest":
        value = self.action_type or self.operation_key
        if not value:
            raise ValueError("action_type or operation_key is required")
        if self.action_type and self.operation_key and self.action_type != self.operation_key:
            raise ValueError("action_type and operation_key must match")
        self.action_type = value
        return self


class MediaBrowserPreparationRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    action_version: int = Field(..., ge=1)
    payload_hash: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    device_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,128}$")
    tab_id: int = Field(..., ge=1)
    idempotency_key: str = Field(..., min_length=1, max_length=255)


class MediaBridgeConnectionPreviewRequest(_OperationsModel):
    owner_user_id: UUID
    project_id: UUID | None
    persona_id: UUID
    expected_account_revision_id: UUID
    expected_account_revision_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    account_ref: str = Field(min_length=2, max_length=32)
    device_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,120}$")
    tab_id: int = Field(ge=1, strict=True)
    browser_context_label: str = Field(min_length=1, max_length=80)
    google_account_label: str | None = Field(default=None, min_length=1, max_length=80)


class MediaBridgeBrowserContext(_OperationsModel):
    context_id: UUID
    context_epoch: UUID


class MediaBridgeConnectionPreviewResponse(_OperationsModel):
    mode: Literal["bridge_manual"]
    owner_user_id: str
    project_id: str | None
    persona_id: str
    persona_display_name: str
    platform_account_id: str
    platform_account_revision_id: str
    platform_account_revision_hash: str
    platform: Literal["x", "youtube"]
    account_display_name: str
    account_ref: str
    device_id: str
    tab_id: int
    browser_context: MediaBridgeBrowserContext
    browser_context_label: str
    google_account_label: str | None
    checked_at: str
    expires_at: str
    preview_token: str
    official_api_verified: Literal[False]
    publication_confirmed: Literal[False]


class MediaBridgeConnectionSaveRequest(_OperationsModel):
    preview_token: str = Field(min_length=1, max_length=8192)
    confirmed: Literal[True]
    idempotency_key: str = Field(min_length=1, max_length=220)

    @model_validator(mode="before")
    @classmethod
    def explicit_boolean_confirmation(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("confirmed") is not True:
            raise ValueError("confirmed must be the explicit boolean true")
        return value


class MediaBridgeConnectionReceipt(_OperationsModel):
    binding_revision_id: str
    account_revision_hash: str
    connection_id: str
    connection_version: int
    owner_user_id: str
    project_id: str | None
    persona_id: str
    platform_account_id: str
    platform: Literal["x", "youtube"]
    account_ref: str
    device_id: str
    tab_id: int
    browser_context: MediaBridgeBrowserContext
    browser_context_label: str
    google_account_label: str | None
    saved_at: str


class MediaBridgeConnectionSaveResponse(_OperationsModel):
    mode: Literal["bridge_manual"]
    account: PlatformAccountDetailResponse
    binding_receipt: MediaBridgeConnectionReceipt
    readback_binding_matches: bool
    official_api_verified: Literal[False]
    publication_confirmed: Literal[False]


class MediaBrowserPreparationInspectRequest(_OperationsModel):
    preparation_id: UUID
    expected_version: int = Field(..., ge=1)


class MediaBrowserPreparationResponse(_OperationsResponseModel):
    id: str
    action_id: str
    owner_user_id: str
    project_id: str | None
    action_version: int
    action_state_version: int
    payload_hash: str
    platform: str
    platform_account_id: str
    platform_account_revision_id: str
    device_id: str
    tab_id: int
    content_sha256: str
    text_sha256: str | None
    metadata_sha256: str | None
    status: Literal["preparing", "awaiting_final_confirmation", "uncertain", "blocked"]
    phase: str
    version: int
    lease_expires_at: str | None
    error_code: str | None
    publication_confirmed: Literal[False]
    automatic_retry_allowed: Literal[False]
    current_action_matches: bool
    current_approval_valid: bool
    created_at: str
    finished_at: str | None


class MediaBrowserPreparationEnvelope(_OperationsResponseModel):
    preparation: MediaBrowserPreparationResponse | None
    publication_confirmed: Literal[False]


class ProviderRecoveryRequest(_OperationsModel):
    expected_version: int = Field(..., ge=1)
    resume: bool = False


class MediaAdapterStatusResponse(_OperationsResponseModel):
    schema_version: str
    provider_calls: bool = False
    platforms: dict[str, dict[str, Any]] = Field(default_factory=dict)


def register_operations_routes(router, *, get_db_manager, require_auth_dependency, current_actor,
                               protected, operations) -> None:
    async def media_call(method_name: str, actor: Any, *args: Any, **kwargs: Any) -> Any:
        """Invoke one MediaOps action method through the shared DB boundary."""

        method = getattr(operations, method_name, None)
        if not callable(method):
            raise HTTPException(status_code=503, detail="MediaOps action service is unavailable")
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(method, session, actor, *args, **kwargs),
        )

    @router.get(
        "/media/adapter-status",
        response_model=MediaAdapterStatusResponse,
        operation_id="media_operations_adapter_status",
    )
    @protected
    async def media_adapter_status(
        request: Request,
        platform_account_id: UUID | None = Query(default=None),
        device_id: str | None = Query(default=None, min_length=1, max_length=120),
        tab_id: int | None = Query(default=None, ge=1),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        if platform_account_id is None and device_id is None and tab_id is None:
            return await media_call("get_media_adapter_status", actor)
        return await media_call("get_media_adapter_status", actor, platform_account_id=platform_account_id,
            device_id=device_id, tab_id=tab_id)

    @router.get(
        "/media/actions",
        response_model=ActionListResponse,
        operation_id="media_operations_list_actions",
    )
    @protected
    async def list_media_actions(
        request: Request,
        project_id: str | None = None,
        action_type: str | None = Query(default=None, max_length=64),
        platform: str | None = Query(default=None, max_length=16),
        status: str | None = Query(default=None, max_length=32),
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await media_call(
            "list_media_actions",
            actor,
            project_id=project_id,
            action_type=action_type,
            platform=platform,
            status=status,
            limit=limit,
            offset=offset,
        )

    @router.post(
        "/media/actions",
        response_model=ActionResponse,
        operation_id="media_operations_propose_action",
    )
    @protected
    async def create_media_action(
        payload: MediaActionCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        data = payload.model_dump(exclude_unset=True)
        action_type = data.pop("action_type", None) or data.pop("operation_key", None)
        idempotency_key = data.pop("idempotency_key", None) or request.headers.get("idempotency-key")
        if not idempotency_key:
            raise HTTPException(status_code=422, detail="idempotency_key is required")
        return await media_call(
            "create_media_action",
            actor,
            action_type=action_type,
            idempotency_key=idempotency_key,
            **data,
        )

    @router.get(
        "/media/actions/{action_id}",
        response_model=ActionResponse,
        operation_id="media_operations_get_action",
    )
    @protected
    async def get_media_action(
        action_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await media_call("get_action", actor, action_id)

    @router.post(
        "/media/actions/{action_id}/approve",
        response_model=ActionResponse,
        operation_id="media_operations_approve_action",
    )
    @protected
    async def approve_media_action(
        action_id: str,
        payload: ActionDecisionRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await media_call(
            "approve_action",
            actor,
            action_id,
            expected_version=payload.expected_version,
            action_version=payload.action_version,
            payload_hash=payload.payload_hash,
            artifact_hashes=payload.artifact_hashes,
            reason=payload.reason,
        )

    @router.post("/media/platform-accounts/{account_id}/bridge-connection/preview",
        response_model=MediaBridgeConnectionPreviewResponse, operation_id="media_operations_preview_bridge_connection")
    async def preview_media_bridge_connection(account_id: UUID, payload: MediaBridgeConnectionPreviewRequest,
        request: Request, response: Response, _: Any = Depends(require_auth_dependency)) -> Any:
        response.headers["Cache-Control"] = "no-store"
        actor = await current_actor(request)
        return await media_call("preview_media_bridge_connection", actor, account_id, **payload.model_dump(mode="json"))

    @router.post("/media/platform-accounts/{account_id}/bridge-connection",
        response_model=MediaBridgeConnectionSaveResponse, operation_id="media_operations_save_bridge_connection")
    async def save_media_bridge_connection(account_id: UUID, payload: MediaBridgeConnectionSaveRequest,
        request: Request, response: Response, _: Any = Depends(require_auth_dependency)) -> Any:
        response.headers["Cache-Control"] = "no-store"
        actor = await current_actor(request)
        return await media_call("save_media_bridge_connection", actor, account_id, **payload.model_dump())

    @router.post(
        "/media/actions/{action_id}/browser-preparation",
        response_model=MediaBrowserPreparationResponse,
        operation_id="media_operations_prepare_browser_action",
    )
    async def prepare_media_browser_action(action_id: UUID, payload: MediaBrowserPreparationRequest,
        request: Request, _: Any = Depends(require_auth_dependency)) -> Any:
        actor = await current_actor(request)
        return await media_call("prepare_media_browser_action", actor, action_id, **payload.model_dump())

    @router.get(
        "/media/actions/{action_id}/browser-preparation",
        response_model=MediaBrowserPreparationEnvelope,
        operation_id="media_operations_get_browser_preparation",
    )
    async def get_media_browser_preparation(action_id: UUID, request: Request,
        _: Any = Depends(require_auth_dependency)) -> Any:
        actor = await current_actor(request)
        return await media_call("get_media_browser_preparation", actor, action_id)

    @router.post(
        "/media/actions/{action_id}/browser-preparation/inspect",
        response_model=MediaBrowserPreparationResponse,
        operation_id="media_operations_inspect_browser_preparation",
    )
    async def inspect_media_browser_preparation(action_id: UUID, payload: MediaBrowserPreparationInspectRequest,
        request: Request, _: Any = Depends(require_auth_dependency)) -> Any:
        actor = await current_actor(request)
        return await media_call("inspect_media_browser_preparation", actor, action_id, **payload.model_dump())

    @router.post(
        "/media/actions/{action_id}/attempts",
        response_model=AttemptResponse,
        operation_id="media_operations_execute_action",
    )
    @protected
    async def execute_media_action(
        action_id: str,
        payload: AttemptCreateRequest,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await media_call(
            "create_attempt",
            actor,
            action_id,
            expected_version=payload.expected_version,
            provider_attempt_ref=payload.provider_attempt_ref,
            executor_type=payload.executor_type,
            execution_mode=payload.execution_mode,
            execution_key=payload.execution_key,
        )

    @router.post(
        "/media/actions/{action_id}/provider-recovery", response_model=ActionResponse,
        operation_id="media_operations_recover_provider_action",
    )
    @protected
    async def recover_media_provider_action(
        action_id: str, payload: ProviderRecoveryRequest, request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await media_call("recover_provider_action", actor, action_id,
                                expected_version=payload.expected_version, resume=payload.resume)

    async def action_package(session: Any, actor: Any, action_id: str, version: int, digest: str) -> Any:
        return await build_action_package(
            session, actor, action_id,
            expected_action_version=version, expected_payload_hash=digest, operations=operations,
        )

    @router.get(
        "/actions/{action_id}/package",
        response_model=MediaActionPackagePreview,
        response_model_exclude_unset=True,
        operation_id="operations_preview_media_action_package",
    )
    @protected
    async def preview_media_action_package(
        action_id: str,
        request: Request,
        response: Response,
        expected_action_version: int = Query(..., ge=1),
        expected_payload_hash: str = Query(..., pattern="^[0-9a-f]{64}$"),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        manifest, _data = await _with_session(
            get_db_manager,
            lambda session: _invoke(action_package, session, actor, action_id, expected_action_version, expected_payload_hash),
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {
            "manifest": manifest,
            "manifest_sha256": service.sha256_json(manifest),
            "filename": f"mediaops-{UUID(action_id)}-v{expected_action_version}.zip",
        }

    @router.get(
        "/actions/{action_id}/package/content",
        response_class=Response,
        responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}},
        operation_id="operations_download_media_action_package",
    )
    @protected
    async def download_media_action_package(
        action_id: str,
        request: Request,
        expected_action_version: int = Query(..., ge=1),
        expected_payload_hash: str = Query(..., pattern="^[0-9a-f]{64}$"),
        expected_manifest_sha256: str = Query(..., pattern="^[0-9a-f]{64}$"),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        manifest, data = await _with_session(
            get_db_manager,
            lambda session: _invoke(action_package, session, actor, action_id, expected_action_version, expected_payload_hash),
        )
        if not hmac.compare_digest(service.sha256_json(manifest), expected_manifest_sha256):
            raise HTTPException(status_code=409, detail="package contents changed; reload the package preview")
        return Response(
            content=data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="mediaops-{UUID(action_id)}-v{expected_action_version}.zip"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
                "Cache-Control": "private, no-store",
                "X-MediaOps-Manifest-SHA256": expected_manifest_sha256,
            },
        )
