"""Record an owner's existing allowance facts; never enroll or call OpenAI."""
from __future__ import annotations

from typing import Literal

from ...security.handoff import interactive_owner
from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...memory.database import get_db_session
from ...services import openai_confirmation_service as confirmation


class OpenAIConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credential_reference: Literal["openai_api_key"]
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_record_id: str | None = None
    billing_scope_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")
    usage_tier: Literal["tier_1_2", "tier_3_plus"]
    eligible: StrictBool
    enrolled: StrictBool
    source_reference: str = Field(min_length=1, max_length=500)


class OpenAIConfirmationRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_record_id: str


class OpenAIConfirmationCredential(BaseModel):
    reference: str
    configured: bool
    fingerprint: str
    project_id: str
    sdk_organization_id: str
    base_url: str


class OpenAIConfirmationRecord(BaseModel):
    credential_reference: str | None = None
    record_id: str | None = None
    owner_user_id: str | None = None
    actor_user_id: str | None = None
    recorded_at: str | None = None
    source_kind: str | None = None
    source_reference: str | None = None
    eligible: bool | None = None
    enrolled: bool | None = None
    organization_id: str | None = None
    usage_tier: str | None = None
    revoked_at: str | None = None


class OpenAIConfirmationResponse(BaseModel):
    credentials: list[OpenAIConfirmationCredential]
    record: OpenAIConfirmationRecord
    stop_reason: str
    billing_scope_id: str
    usage_tier: str
    provider_attestation: Literal[False] = False


async def require_confirmation_actor(server, request: Request) -> str:
    return await interactive_owner(server, request, admin=True)


def register_openai_confirmation_routes(app: Application, server) -> None:
    async def actor(request: Request) -> str:
        return await require_confirmation_actor(server, request)

    def refresh(openai: dict) -> None:
        # Only non-secret local policy/evidence fields. No runtime restart or SDK
        # rebuild, and no credential purpose/provider setting changes.
        for key in ("complimentary_verification", "billing_scope_id", "usage_tier", "data_sharing_incentive_enabled"):
            server.config.set(f"openai.{key}", openai.get(key))

    @app.get("/api/free-team/openai-confirmation", response_model=OpenAIConfirmationResponse)
    async def read_confirmation(actor_id: str = Depends(actor)):
        session = await get_db_session()
        try:
            return await confirmation.context(session, actor_id)
        except confirmation.ConfirmationError as exc:
            raise HTTPException(exc.status, exc.code) from exc
        finally:
            await session.close()

    @app.put("/api/free-team/openai-confirmation", response_model=OpenAIConfirmationResponse)
    async def save_confirmation(body: OpenAIConfirmationRequest, actor_id: str = Depends(actor)):
        session = await get_db_session()
        try:
            async with session.begin():
                openai = await confirmation.save(session, actor_id, body.model_dump())
            refresh(openai)
            return await confirmation.context(session, actor_id)
        except confirmation.ConfirmationError as exc:
            raise HTTPException(exc.status, exc.code) from exc
        finally:
            await session.close()

    @app.delete("/api/free-team/openai-confirmation", response_model=OpenAIConfirmationResponse)
    async def revoke_confirmation(body: OpenAIConfirmationRevokeRequest, actor_id: str = Depends(actor)):
        session = await get_db_session()
        try:
            async with session.begin():
                openai = await confirmation.revoke(session, actor_id, body.expected_record_id)
            refresh(openai)
            return await confirmation.context(session, actor_id)
        except confirmation.ConfirmationError as exc:
            raise HTTPException(exc.status, exc.code) from exc
        finally:
            await session.close()
