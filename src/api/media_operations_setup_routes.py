"""HTTP boundary for MediaOps WS2 setup operations."""

from __future__ import annotations

import json

from typing import (
    Annotated,
    Any,
    Callable,
    Literal,
)

from src.api.operations import Operations, Depends, Header, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
)
from starlette.formparsers import MultiPartException, MultiPartParser

from ..memory.models import (
    MediaPlatform,
    PlatformCapabilityStatus,
    PlatformCredentialStatus,
)
from ..services.media_credential_package import MAX_CREDENTIAL_PACKAGE_BYTES
from ..services.media_credential_vault_service import MediaCredentialVaultService
from ..services.media_operations_setup_service import (
    MediaOperationsSetupService,
)
from ..services.media_provider_readiness_service import MediaProviderReadinessService
from ..services.media_platform_oauth_service import MediaPlatformOAuthService
from .media_operations_routes import (
    _actor,
    _invoke,
    _principal_projection,
    _with_session,
)


ContentPillar = Annotated[
    str,
    Field(
        min_length=1,
        max_length=200,
    ),
]


class _SetupCommandModel(
    BaseModel
):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )


class _SetupResponseModel(
    BaseModel
):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )


class PlatformAccountStateRequest(
    _SetupCommandModel
):
    account_type: str = Field(
        default="profile",
        min_length=1,
        max_length=32,
    )
    display_name: str = Field(
        min_length=1,
        max_length=255,
    )
    remote_url: str | None = Field(
        default=None,
        max_length=2000,
    )
    adapter_ref: str | None = Field(
        default=None,
        max_length=164,
    )
    connection_id: str | None = None
    status: Literal["active", "paused"] = "active"
class PlatformAccountCreateRequest(
    PlatformAccountStateRequest
):
    platform: MediaPlatform
    account_ref: str = Field(
        min_length=1,
        max_length=255,
    )
    project_id: str | None = None
    persona_id: str | None = None


class PlatformAccountRevisionCreateRequest(_SetupCommandModel):
    expected_version: int = Field(ge=1)
    display_name: str = Field(min_length=1, max_length=255)
    # 省略は今のまま、空文字は消す。
    remote_url: str | None = Field(default=None, max_length=2000)


class YouTubeChannelSlotUpdateRequest(
    _SetupCommandModel
):
    expected_version: int = Field(ge=1)
    channel_id: str = Field(
        min_length=24,
        max_length=24,
        pattern=r"^UC[A-Za-z0-9_-]{22}$",
    )
    activate: bool = False


class PlatformAccountRefUpdateRequest(
    _SetupCommandModel
):
    account_ref: str = Field(
        min_length=1,
        max_length=16,
        pattern=r"^@?[A-Za-z0-9_]{1,15}$",
    )
    expected_version: int = Field(
        ge=1,
        strict=True,
    )


class PlatformAccountRevisionResponse(
    _SetupResponseModel
):
    id: str
    platform_account_id: str
    owner_user_id: str
    project_id: str | None
    version: int = Field(
        ge=1
    )
    display_name: str
    publish_capability: (
        PlatformCapabilityStatus
    )
    media_capability: (
        PlatformCapabilityStatus
    )
    analytics_capability: (
        PlatformCapabilityStatus
    )
    credential_status: (
        PlatformCredentialStatus
    )
    remote_url: str | None
    adapter_ref: str | None
    content_hash: str
    created_by: str | None
    created_at: str


class PlatformAccountSummaryResponse(
    _SetupResponseModel
):
    id: str
    owner_user_id: str
    project_id: str | None
    persona_id: str | None
    connection_id: str | None
    account_type: str
    remote_url: str | None
    status: Literal["active", "paused"]
    platform: MediaPlatform
    account_ref: str
    create_hash: str
    created_by: str | None
    created_at: str
    current_revision: (
        PlatformAccountRevisionResponse
    )


class PlatformAccountDetailResponse(
    PlatformAccountSummaryResponse
):
    revisions: list[
        PlatformAccountRevisionResponse
    ] = Field(
        max_length=100
    )
    revision_history_truncated: bool


PlatformAccountListResponse = list[
    PlatformAccountSummaryResponse
]


class MediaCredentialCapabilitiesResponse(_SetupResponseModel):
    identity: str
    publish: str
    media: str
    analytics: str


class MediaCredentialResponse(_SetupResponseModel):
    id: str
    platform_account_id: str
    connection_id: str
    owner_user_id: str
    project_id: str | None
    platform: str | None = None
    account_ref: str | None = None
    connection_type: Literal["cookie_export", "api_token", "oauth"]
    revision: int = Field(ge=1)
    status: Literal[
        "verification_pending",
        "verified",
        "invalid",
        "unsupported",
        "disabled",
        "key_unavailable",
    ]
    capabilities: MediaCredentialCapabilitiesResponse
    verification_code: str | None
    verification_started_at: str | None
    verification_completed_at: str | None
    last_verified_at: str | None
    disabled_at: str | None
    created_by: str | None
    created_at: str | None
    updated_at: str | None


class MediaCredentialAuditResponse(_SetupResponseModel):
    id: str
    credential_id: str
    platform_account_id: str
    owner_user_id: str
    project_id: str | None
    event_type: Literal["add", "rotate", "verify", "disable", "rekey"]
    actor_id: str | None
    actor_type: str
    sequence: int = Field(ge=1)
    snapshot: dict[str, Any]
    status: str | None = None
    revision: int | None = None
    verification_code: str | None = None
    created_at: str | None


class MediaCredentialRevisionRequest(_SetupCommandModel):
    expected_revision: int = Field(ge=1)


class _BoundedCredentialMultipartParser(MultiPartParser):
    """Multipart parser that keeps the credential file in memory only.

    Starlette's default parser rolls files to a disk-backed temporary file at
    1 MiB.  Credential uploads must never leave plaintext on disk, so the
    spool threshold is raised to the hard 2 MiB package limit and each file
    part is counted before it is queued for writing.  The route still closes
    every returned UploadFile in a ``finally`` block.
    """

    spool_max_size = MAX_CREDENTIAL_PACKAGE_BYTES

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._credential_file_size = 0

    def on_part_begin(self) -> None:
        super().on_part_begin()
        self._credential_file_size = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        chunk = data[start:end]
        if getattr(self._current_part, "file", None) is not None:
            self._credential_file_size += len(chunk)
            if self._credential_file_size > MAX_CREDENTIAL_PACKAGE_BYTES:
                raise MultiPartException("credential package is too large")
        super().on_part_data(data, start, end)


async def _bounded_request_stream(request: Request):
    """Yield request bytes with a bounded multipart/JSON envelope."""

    # Allow a modest envelope for multipart boundaries and command fields,
    # while ensuring chunked requests cannot bypass the package limit.
    envelope_limit = MAX_CREDENTIAL_PACKAGE_BYTES + 128 * 1024
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > envelope_limit:
            raise HTTPException(status_code=413, detail="credential package is too large")
        yield chunk


async def _read_credential_multipart(request: Request, *, require_fields: set[str]) -> dict[str, Any]:
    """Read a bounded upload without retaining filename/path metadata."""

    content_type = request.headers.get("content-type", "").lower()
    if content_type.startswith("multipart/"):
        declared = request.headers.get("content-length")
        if declared:
            try:
                if int(declared) > MAX_CREDENTIAL_PACKAGE_BYTES + 64 * 1024:
                    raise HTTPException(status_code=413, detail="credential package is too large")
            except ValueError:
                raise HTTPException(status_code=400, detail="invalid content-length") from None
        parser: _BoundedCredentialMultipartParser | None = None
        parsed = False
        try:
            parser = _BoundedCredentialMultipartParser(
                request.headers,
                _bounded_request_stream(request),
                max_files=1,
                max_fields=16,
                max_part_size=32 * 1024,
            )
            form = await parser.parse()
            parsed = True
        except HTTPException:
            raise
        except MultiPartException as exc:
            if "too large" in str(exc).casefold() or "maximum size" in str(exc).casefold():
                raise HTTPException(status_code=413, detail="credential package is too large") from None
            raise HTTPException(status_code=422, detail="invalid credential multipart payload") from None
        except Exception:
            raise HTTPException(status_code=422, detail="invalid credential multipart payload") from None
        finally:
            # Starlette only closes its pending file handles for
            # MultiPartException/OSError.  Our bounded request stream raises
            # HTTPException for an oversized chunk, so explicitly close any
            # files that were created before that envelope error.  The normal
            # success path keeps the returned UploadFile alive until the
            # bounded read below closes it.
            if parser is not None and not parsed:
                for pending in getattr(parser, "_files_to_close_on_error", ()):
                    try:
                        pending.close()
                    except Exception:
                        pass
        upload_items = [
            (str(key), value)
            for key, value in form.multi_items()
            if callable(getattr(value, "read", None))
        ]
        if len(upload_items) != 1 or upload_items[0][0] not in {"file", "package"}:
            for _, candidate in upload_items:
                try:
                    await candidate.close()
                except Exception:
                    pass
            raise HTTPException(status_code=422, detail="credential file is required")
        values = {str(key): value for key, value in form.multi_items() if not callable(getattr(value, "read", None))}
        upload = upload_items[0][1]
        try:
            raw = await upload.read(MAX_CREDENTIAL_PACKAGE_BYTES + 1)
            if len(raw) > MAX_CREDENTIAL_PACKAGE_BYTES:
                raise HTTPException(status_code=413, detail="credential package is too large")
        finally:
            for _, candidate in upload_items:
                try:
                    await candidate.close()
                except Exception:
                    pass
        values["package"] = raw
        missing = [field for field in require_fields if field not in values or values[field] in (None, "")]
        if missing:
            raise HTTPException(status_code=422, detail=f"{missing[0]} is required")
        return values
    try:
        chunks: list[bytes] = []
        async for chunk in _bounded_request_stream(request):
            chunks.append(bytes(chunk))
        raw = b"".join(chunks)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="invalid credential payload") from None
    try:
        import json

        decoded = json.loads(raw.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=422, detail="invalid credential JSON payload") from None
    if not isinstance(decoded, dict):
        raise HTTPException(status_code=422, detail="credential payload must be an object")
    if "package" in decoded and isinstance(decoded["package"], (dict, list)):
        import json

        try:
            decoded["package"] = json.dumps(
                decoded["package"],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError, MemoryError):
            # Never let malformed Unicode or pathological nesting turn a
            # client payload into a 500 response (or expose serializer detail).
            raise HTTPException(status_code=422, detail="invalid credential JSON payload") from None
    missing = [field for field in require_fields if field not in decoded or decoded[field] in (None, "")]
    if missing:
        raise HTTPException(status_code=422, detail=f"{missing[0]} is required")
    return decoded


def _credential_upload_openapi(
    *,
    multipart_required: list[str],
    multipart_properties: dict[str, Any],
    json_required: list[str] | None = None,
    json_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an exact per-operation upload schema.

    A single permissive schema was previously shared by add/create/rotate.
    That made generated clients believe fields such as ``platform`` or
    ``expected_revision`` were accepted everywhere.  Keep each operation's
    contract honest while the runtime parser remains strict as well.
    """

    json_required = json_required or ["connection_type", "package"]
    json_properties = json_properties or {
        "connection_type": {"type": "string", "enum": ["cookie_export", "api_token", "oauth"]},
        "package": {"type": ["object", "array", "string"]},
    }
    return {
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": multipart_required,
                        "properties": multipart_properties,
                    }
                },
                "application/json": {
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": json_required,
                        "properties": json_properties,
                    }
                },
            },
        }
    }


_CREATE_CREDENTIAL_OPENAPI = _credential_upload_openapi(
    multipart_required=["connection_type", "file"],
    multipart_properties={
        "connection_type": {"type": "string", "enum": ["cookie_export", "api_token", "oauth"]},
        "file": {"type": "string", "format": "binary"},
    },
)
_ROTATE_CREDENTIAL_OPENAPI = _credential_upload_openapi(
    multipart_required=["connection_type", "expected_revision", "file"],
    multipart_properties={
        "connection_type": {"type": "string", "enum": ["cookie_export", "api_token", "oauth"]},
        "expected_revision": {"type": "integer", "minimum": 1},
        "file": {"type": "string", "format": "binary"},
    },
    json_required=["connection_type", "expected_revision", "package"],
    json_properties={
        "connection_type": {"type": "string", "enum": ["cookie_export", "api_token", "oauth"]},
        "expected_revision": {"type": "integer", "minimum": 1},
        "package": {"type": ["object", "array", "string"]},
    },
)


class MediaOAuthMetadataResponse(_SetupResponseModel):
    platform_account_id: str
    project_id: str
    platform: Literal["x", "youtube"]
    account_ref: str
    account_revision: int
    credential_revision: int
    configured: bool
    blockers: list[str]
    required_scopes: list[str]
    redirect_uri: str | None = None
    client_ref: str | None = None
    external_checks: list[str]


class MediaOAuthStartRequest(_SetupCommandModel):
    expected_account_revision: int = Field(ge=1)
    expected_credential_revision: int = Field(ge=0)


class MediaOAuthStartResponse(_SetupResponseModel):
    authorization_url: str
    expires_at: str
    platform_account_id: str
    project_id: str
    platform: Literal["x", "youtube"]
    account_ref: str


class MediaOAuthCallbackRequest(_SetupCommandModel):
    state: str = Field(min_length=32, max_length=500)
    code: str | None = Field(default=None, min_length=1, max_length=8192)
    error: str | None = Field(default=None, min_length=1, max_length=256)


class MediaOAuthCallbackResponse(_SetupResponseModel):
    status: Literal["connected", "connection_failed", "consent_denied"]
    platform_account_id: str
    credential: MediaCredentialResponse | None = None


def create_media_operations_setup_router(
    get_db_manager: Callable[[], Any],
    get_user_from_request: Callable[..., Any],
    require_auth_dependency: Callable[..., Any],
) -> Operations:
    router = Operations(
        prefix="/api/operations/media",
        tags=["operations-media"],
    )
    setup = (
        MediaOperationsSetupService()
    )
    from .media_brand_portfolio_routes import create_media_brand_portfolio_router
    router.include_router(create_media_brand_portfolio_router(
        get_db_manager, get_user_from_request, require_auth_dependency,
    ))
    credential_vault = MediaCredentialVaultService()
    provider_readiness = MediaProviderReadinessService()
    oauth = MediaPlatformOAuthService(vault=credential_vault)

    async def current_actor(
        request: Request,
    ) -> dict[str, Any]:
        user = await _actor(
            get_user_from_request,
            request,
        )
        return _principal_projection(
            user
        )

    @router.get("/platform-accounts/{account_id}/oauth", response_model=MediaOAuthMetadataResponse,
                operation_id="media_platform_oauth_metadata")
    async def oauth_metadata(account_id: str, request: Request, _: Any = Depends(require_auth_dependency)):
        actor = await current_actor(request)
        return await _with_session(get_db_manager, lambda session: _invoke(oauth.metadata, session, actor, account_id))

    @router.post("/platform-accounts/{account_id}/oauth/start", response_model=MediaOAuthStartResponse,
                 operation_id="media_platform_oauth_start")
    async def oauth_start(account_id: str, payload: MediaOAuthStartRequest, request: Request,
                          response: Response, _: Any = Depends(require_auth_dependency)):
        actor = await current_actor(request)
        response.headers["Cache-Control"] = "no-store"
        return await _with_session(get_db_manager, lambda session: _invoke(oauth.start, session, actor, account_id,
            expected_account_revision=payload.expected_account_revision,
            expected_credential_revision=payload.expected_credential_revision))

    @router.post("/oauth/callback", response_model=MediaOAuthCallbackResponse,
                 operation_id="media_platform_oauth_callback", openapi_extra={"requestBody": {"required": True,
                 "content": {"application/json": {"schema": MediaOAuthCallbackRequest.model_json_schema()}}}})
    async def oauth_callback(request: Request, response: Response, _: Any = Depends(require_auth_dependency)):
        actor = await current_actor(request)
        response.headers["Cache-Control"] = "no-store"
        # Parse privately: default validation errors echo the authorization
        # code in their input field. This route only returns bounded errors.
        try:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 16 * 1024:
                    raise ValueError()
            payload = MediaOAuthCallbackRequest.model_validate(json.loads(body))
            if (payload.code is None) == (payload.error is None):
                raise ValueError()
        except (ValueError, ValidationError):
            raise HTTPException(status_code=422, detail="OAuth callback is invalid") from None
        return await _with_session(get_db_manager, lambda session: _invoke(oauth.callback, session, actor,
            state=payload.state, code=payload.code, error=payload.error))

    @router.get(
        "/platform-accounts",
        response_model=(
            PlatformAccountListResponse
        ),
        operation_id=(
            "media_list_platform_accounts"
        ),
    )
    async def list_platform_accounts(
        request: Request,
        project_id: str | None = Query(
            default=None
        ),
        persona_id: str | None = Query(
            default=None
        ),
        limit: int = Query(
            default=100,
            ge=1,
            le=100,
        ),
        offset: int = Query(
            default=0,
            ge=0,
        ),
        _: Any = Depends(
            require_auth_dependency
        ),
    ) -> Any:
        actor = await current_actor(
            request
        )
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                setup.list_platform_accounts,
                session,
                actor,
                project_id=project_id,
                persona_id=persona_id,
                limit=limit,
                offset=offset,
            ),
        )

    @router.post(
        "/platform-accounts",
        response_model=(
            PlatformAccountDetailResponse
        ),
        operation_id=(
            "media_create_platform_account"
        ),
    )
    async def create_platform_account(
        payload: PlatformAccountCreateRequest,
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(
                alias="Idempotency-Key",
                min_length=1,
                max_length=255,
            ),
        ],
        _: Any = Depends(
            require_auth_dependency
        ),
    ) -> Any:
        actor = await current_actor(
            request
        )
        data = payload.model_dump(
            mode="json"
        )
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                setup.create_platform_account,
                session,
                actor,
                **data,
                idempotency_key=(
                    idempotency_key
                ),
            ),
        )

    @router.get(
        "/platform-accounts/{account_id}",
        response_model=(
            PlatformAccountDetailResponse
        ),
        operation_id=(
            "media_get_platform_account"
        ),
    )
    async def get_platform_account(
        account_id: str,
        request: Request,
        _: Any = Depends(
            require_auth_dependency
        ),
    ) -> Any:
        actor = await current_actor(
            request
        )
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                setup.get_platform_account,
                session,
                actor,
                account_id,
            ),
        )

    @router.post(
        "/platform-accounts/{account_id}/youtube-channel",
        response_model=PlatformAccountDetailResponse,
        operation_id="media_update_youtube_channel_slot",
    )
    async def update_youtube_channel_slot(
        account_id: str,
        payload: YouTubeChannelSlotUpdateRequest,
        request: Request,
        response: Response,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=220),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        response.headers["Cache-Control"] = "no-store"
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                setup.update_youtube_channel_slot,
                session,
                actor,
                account_id,
                expected_version=payload.expected_version,
                channel_id=payload.channel_id,
                activate=payload.activate,
                idempotency_key=idempotency_key,
            ),
        )

    @router.post(
        "/platform-accounts/{account_id}/account-ref",
        response_model=PlatformAccountDetailResponse,
        operation_id="media_update_platform_account_ref",
    )
    async def update_platform_account_ref(
        account_id: str,
        payload: PlatformAccountRefUpdateRequest,
        request: Request,
        response: Response,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=220),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        response.headers["Cache-Control"] = "no-store"
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                setup.update_platform_account_ref,
                session,
                actor,
                account_id,
                account_ref=payload.account_ref,
                expected_version=payload.expected_version,
                idempotency_key=idempotency_key,
            ),
        )

    @router.post(
        "/platform-accounts/{account_id}/revisions",
        response_model=(
            PlatformAccountRevisionResponse
        ),
        operation_id=(
            "media_append_platform_account_revision"
        ),
    )
    async def append_platform_account_revision(
        account_id: str,
        payload: (
            PlatformAccountRevisionCreateRequest
        ),
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(
                alias="Idempotency-Key",
                min_length=1,
                max_length=255,
            ),
        ],
        _: Any = Depends(
            require_auth_dependency
        ),
    ) -> Any:
        actor = await current_actor(
            request
        )
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                setup.append_platform_account_revision,
                session,
                actor,
                account_id,
                **payload.model_dump(mode="json"),
                idempotency_key=(
                    idempotency_key
                ),
            ),
        )

    @router.post(
        "/platform-accounts/{account_id}/credential",
        response_model=MediaCredentialResponse,
        operation_id="media_create_platform_credential",
        openapi_extra=_CREATE_CREDENTIAL_OPENAPI,
    )
    async def create_platform_credential(
        account_id: str,
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=255),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        values = await _read_credential_multipart(request, require_fields={"connection_type", "package"})
        allowed = {"connection_type", "package"}
        if set(values) - allowed:
            raise HTTPException(status_code=422, detail="credential command contains an unknown field")
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                credential_vault.create_credential,
                session,
                actor,
                account_id,
                package=values["package"],
                connection_type=values["connection_type"],
                idempotency_key=idempotency_key,
            ),
        )

    @router.get(
        "/platform-accounts/{account_id}/credential",
        response_model=MediaCredentialResponse | None,
        operation_id="media_get_platform_credential",
        description=(
            "Returns the credential projection of an existing platform account. "
            "An account without a registered credential is a normal state and "
            "returns 200 with a null body; 404 means the account itself is unknown."
        ),
    )
    async def get_platform_credential(
        account_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(credential_vault.find_credential, session, actor, account_id),
        )

    @router.post(
        "/platform-accounts/{account_id}/credential/rotate",
        response_model=MediaCredentialResponse,
        operation_id="media_rotate_platform_credential",
        openapi_extra=_ROTATE_CREDENTIAL_OPENAPI,
    )
    async def rotate_platform_credential(
        account_id: str,
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=255),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        values = await _read_credential_multipart(request, require_fields={"connection_type", "expected_revision", "package"})
        allowed = {"connection_type", "expected_revision", "package"}
        if set(values) - allowed:
            raise HTTPException(status_code=422, detail="credential command contains an unknown field")
        try:
            expected_revision = int(values["expected_revision"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="expected_revision must be an integer") from None
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                credential_vault.rotate_credential,
                session,
                actor,
                account_id,
                expected_revision=expected_revision,
                package=values["package"],
                connection_type=values["connection_type"],
                idempotency_key=idempotency_key,
            ),
        )

    @router.post(
        "/platform-accounts/{account_id}/credential/verify",
        response_model=MediaCredentialResponse,
        operation_id="media_verify_platform_credential",
    )
    async def verify_platform_credential(
        account_id: str,
        payload: MediaCredentialRevisionRequest,
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=255),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)

        async def verify_and_refresh(session: Any) -> Any:
            result = await _invoke(
                credential_vault.verify_credential,
                session,
                actor,
                account_id,
                expected_revision=payload.expected_revision,
                idempotency_key=idempotency_key,
            )
            if isinstance(result, dict) and result.get("status") == "verified":
                await _invoke(
                    provider_readiness.refresh,
                    session,
                    actor,
                    account_id,
                )
            return result

        return await _with_session(get_db_manager, verify_and_refresh)

    @router.post(
        "/platform-accounts/{account_id}/credential/disable",
        response_model=MediaCredentialResponse,
        operation_id="media_disable_platform_credential",
    )
    async def disable_platform_credential(
        account_id: str,
        payload: MediaCredentialRevisionRequest,
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=255),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                credential_vault.disable_credential,
                session,
                actor,
                account_id,
                expected_revision=payload.expected_revision,
                idempotency_key=idempotency_key,
            ),
        )

    @router.get(
        "/platform-accounts/{account_id}/provider-readiness",
        operation_id="media_get_provider_readiness",
    )
    async def get_provider_readiness(
        account_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                provider_readiness.get,
                session,
                actor,
                account_id,
            ),
        )

    @router.post(
        "/platform-accounts/{account_id}/provider-readiness/refresh",
        operation_id="media_refresh_provider_readiness",
    )
    async def refresh_provider_readiness(
        account_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                provider_readiness.refresh,
                session,
                actor,
                account_id,
            ),
        )

    @router.get(
        "/platform-accounts/{account_id}/credential/audit",
        response_model=list[MediaCredentialAuditResponse],
        operation_id="media_list_platform_credential_audit",
    )
    async def list_platform_credential_audit(
        account_id: str,
        request: Request,
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                credential_vault.list_credential_audit,
                session,
                actor,
                account_id,
                limit=limit,
                offset=offset,
            ),
        )

    return router
