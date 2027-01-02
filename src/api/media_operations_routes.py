"""Authenticated HTTP boundary for typed Media Operations."""

from __future__ import annotations

from typing import Annotated, Any, Callable, Literal
from uuid import UUID

from src.api.operations import Operations, Depends, Header, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError

from ..memory.models import MediaPlatform
from ..services import media_operations_service as service
from .request_principal import (
    _maybe_await,
    _actor,
    _with_session,
    _principal_projection,
)


ContentPillar = Annotated[
    str,
    Field(min_length=1, max_length=200),
]


class _MediaCommandModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )


class _MediaResponseModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )


class MediaCharacterPatchRequest(_MediaCommandModel):
    """Optimistic partial Character revision update."""

    expected_revision_id: UUID
    expected_revision_version: int = Field(ge=1)
    expected_revision_content_hash: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )

    # Defaults are intentionally ``None`` while ``exclude_unset`` at the
    # route boundary preserves whether a caller omitted a field or explicitly
    # requested a clear operation.
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    summary: str | None = Field(default=None, max_length=4000)
    voice: str | None = Field(default=None, max_length=4000)
    audience: str | None = Field(default=None, max_length=4000)
    platforms: list[MediaPlatform] | None = Field(default=None, max_length=8)
    content_pillars: list[ContentPillar] | None = Field(default=None, max_length=20)
    positioning: str | None = Field(default=None, max_length=2000)
    creative_direction: str | None = Field(default=None, max_length=4000)
    allowed_subjects: list[str] | None = Field(default=None, max_length=40)
    prohibited_subjects: list[str] | None = Field(default=None, max_length=40)
    sensitive_policy: str | None = Field(default=None, max_length=32)
    ip_policy: str | None = Field(default=None, max_length=32)
    disclosure_policy: str | None = Field(default=None, max_length=32)
    kpi_objectives: list[str] | None = Field(default=None, max_length=20)
    locale: str | None = Field(default=None, max_length=64)
    timezone: str | None = Field(default=None, max_length=64)
    research_policy: dict[str, Any] | None = Field(default=None)

    @model_validator(mode="after")
    def _require_revision_change(self) -> "MediaCharacterPatchRequest":
        expected = {
            "expected_revision_id",
            "expected_revision_version",
            "expected_revision_content_hash",
        }
        if not (self.model_fields_set - expected):
            raise ValueError(
                "at least one character revision field is required"
            )
        return self


class UrlPersonaResourceProvenance(
    _MediaCommandModel
):
    type: Literal["url"]
    url: str = Field(
        min_length=1,
        max_length=4000,
    )


class ArtifactPersonaResourceProvenance(
    _MediaCommandModel
):
    type: Literal["artifact"]
    sha256: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-fA-F]{64}$",
    )
    mime_type: str = Field(
        min_length=1,
        max_length=255,
    )


class StoredArtifactPersonaResourceProvenance(
    _MediaCommandModel
):
    type: Literal["stored_artifact"]
    artifact_id: UUID


PersonaResourceProvenance = Annotated[
    UrlPersonaResourceProvenance
    | ArtifactPersonaResourceProvenance
    | StoredArtifactPersonaResourceProvenance,
    Field(discriminator="type"),
]


class PersonaResourceCreateRequest(
    _MediaCommandModel
):
    resource_kind: Literal[
        "profile",
        "reference",
        "asset",
        "persona_bible",
        "character_bible",
        "world_bible",
        "visual_style_reference",
        "reference_image",
        "posting_rule",
        "platform_rule",
        "sensitive_rule",
        "forbidden_content_rule",
        "ip_rights_rule",
        "monetization_rule",
        "kpi_definition",
        "experiment_policy",
        "topic_source",
        "idea_bank",
        "high_performing_content",
        "supporting_document",
    ]
    platform: MediaPlatform | None = None
    label: str | None = Field(
        default=None,
        max_length=255,
    )
    provenance: PersonaResourceProvenance


class PersonaRevisionResponse(
    _MediaResponseModel
):
    id: str
    persona_id: str
    owner_user_id: str
    project_id: str | None
    version: int = Field(ge=1)
    display_name: str
    summary: str | None
    voice: str | None
    audience: str | None
    positioning: str | None
    creative_direction: str | None
    allowed_subjects: list[str]
    prohibited_subjects: list[str]
    sensitive_policy: str | None
    ip_policy: str | None
    disclosure_policy: str | None
    kpi_objectives: list[str]
    locale: str | None
    timezone: str | None
    research_policy: dict[str, Any]
    platforms: list[MediaPlatform] = Field(
        max_length=8
    )
    content_pillars: list[str] = Field(
        max_length=20
    )
    content_hash: str
    created_by: str | None
    created_at: str


class PersonaSummaryResponse(
    _MediaResponseModel
):
    id: str
    owner_user_id: str
    project_id: str | None
    state: Literal["draft", "active", "paused", "archived"]
    parent_brand_ref: str | None
    create_hash: str
    created_by: str | None
    created_at: str
    current_revision: PersonaRevisionResponse


class PersonaDetailResponse(
    PersonaSummaryResponse
):
    revisions: list[
        PersonaRevisionResponse
    ] = Field(max_length=100)
    revision_history_truncated: bool


class UrlPersonaResourceProvenanceResponse(
    _MediaResponseModel
):
    type: Literal["url"]
    url: str


class ArtifactPersonaResourceProvenanceResponse(
    _MediaResponseModel
):
    type: Literal["artifact"]
    sha256: str
    mime_type: str


PersonaResourceProvenanceResponse = Annotated[
    UrlPersonaResourceProvenanceResponse
    | ArtifactPersonaResourceProvenanceResponse,
    Field(discriminator="type"),
]


class PersonaResourceResponse(
    _MediaResponseModel
):
    id: str
    persona_id: str
    owner_user_id: str
    project_id: str | None
    resource_kind: Literal[
        "profile",
        "reference",
        "asset",
        "persona_bible",
        "character_bible",
        "world_bible",
        "visual_style_reference",
        "reference_image",
        "posting_rule",
        "platform_rule",
        "sensitive_rule",
        "forbidden_content_rule",
        "ip_rights_rule",
        "monetization_rule",
        "kpi_definition",
        "experiment_policy",
        "topic_source",
        "idea_bank",
        "high_performing_content",
        "supporting_document",
    ]
    platform: MediaPlatform | None
    label: str | None
    provenance: PersonaResourceProvenanceResponse
    resource_hash: str
    created_by: str | None
    created_at: str


PersonaListResponse = list[
    PersonaSummaryResponse
]
PersonaResourceListResponse = list[
    PersonaResourceResponse
]


def _raise_http_error(exc: Exception) -> None:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(
        exc,
        service.MediaOperationsError,
    ):
        raise HTTPException(
            status_code=int(
                getattr(
                    exc,
                    "status_code",
                    400,
                )
                or 400
            ),
            detail=str(exc),
        ) from exc
    if isinstance(exc, IntegrityError):
        raise HTTPException(
            status_code=409,
            detail=(
                "media operation conflicts "
                "with an existing record"
            ),
        ) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(
            status_code=403,
            detail=(
                str(exc)
                or "media operation access denied"
            ),
        ) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc
    raise exc


async def _invoke(
    method: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Any:
    try:
        return await _maybe_await(
            method(*args, **kwargs)
        )
    except Exception as exc:
        _raise_http_error(exc)
        raise AssertionError("unreachable")


def create_media_operations_router(
    get_db_manager: Callable[[], Any],
    get_user_from_request: Callable[..., Any],
    require_auth_dependency: Callable[..., Any],
) -> Operations:
    router = Operations(
        prefix="/api/operations/media",
        tags=["operations-media"],
    )
    media = service.MediaOperationsService()

    async def current_actor(
        request: Request,
    ) -> dict[str, Any]:
        user = await _actor(
            get_user_from_request,
            request,
        )
        return _principal_projection(user)

    @router.get(
        "/characters/{character_id}",
        response_model=PersonaDetailResponse,
        operation_id="media_get_character",
    )
    async def get_character(
        character_id: str,
        request: Request,
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                media.get_character,
                session,
                actor,
                character_id,
            ),
        )

    @router.patch(
        "/characters/{character_id}",
        response_model=PersonaDetailResponse,
        operation_id="media_patch_character",
    )
    async def patch_character(
        character_id: str,
        payload: MediaCharacterPatchRequest,
        request: Request,
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=255),
        ],
        _: Any = Depends(require_auth_dependency),
    ) -> Any:
        actor = await current_actor(request)
        values = payload.model_dump(mode="json", exclude_unset=True)
        expected_revision_id = values.pop("expected_revision_id")
        expected_revision_version = values.pop("expected_revision_version")
        expected_revision_content_hash = values.pop(
            "expected_revision_content_hash"
        )
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                media.patch_character,
                session,
                actor,
                character_id,
                expected_revision_id=expected_revision_id,
                expected_revision_version=expected_revision_version,
                expected_revision_content_hash=expected_revision_content_hash,
                idempotency_key=idempotency_key,
                **values,
            ),
        )

    @router.get(
        "/personas",
        response_model=PersonaListResponse,
        operation_id="media_list_personas",
    )
    async def list_personas(
        request: Request,
        project_id: str | None = Query(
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
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                media.list_personas,
                session,
                actor,
                project_id=project_id,
                limit=limit,
                offset=offset,
            ),
        )

    @router.get(
        "/personas/{persona_id}",
        response_model=PersonaDetailResponse,
        operation_id="media_get_persona",
    )
    async def get_persona(
        persona_id: str,
        request: Request,
        _: Any = Depends(
            require_auth_dependency
        ),
    ) -> Any:
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                media.get_persona,
                session,
                actor,
                persona_id,
            ),
        )

    @router.get(
        "/personas/{persona_id}/resources",
        response_model=(
            PersonaResourceListResponse
        ),
        operation_id=(
            "media_list_persona_resources"
        ),
    )
    async def list_persona_resources(
        persona_id: str,
        request: Request,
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
        actor = await current_actor(request)
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                media.list_persona_resources,
                session,
                actor,
                persona_id,
                limit=limit,
                offset=offset,
            ),
        )

    @router.post(
        "/personas/{persona_id}/resources",
        response_model=PersonaResourceResponse,
        operation_id=(
            "media_attach_persona_resource"
        ),
    )
    async def attach_persona_resource(
        persona_id: str,
        payload: PersonaResourceCreateRequest,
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
        actor = await current_actor(request)
        data = payload.model_dump(
            mode="json"
        )
        return await _with_session(
            get_db_manager,
            lambda session: _invoke(
                media.attach_persona_resource,
                session,
                actor,
                persona_id,
                **data,
                idempotency_key=(
                    idempotency_key
                ),
            ),
        )

    return router
