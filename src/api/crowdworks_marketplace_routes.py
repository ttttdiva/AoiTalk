"""CrowdWorks の応募条件の作成、ログイン画面、受注の確認。"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any
from uuid import UUID

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, Field

from .agent_action_policy_routes import policy_actor
from ..services import local_browser
from ..services.agent_action_policy_service import ActionPolicyError
from ..services.local_browser.notify import configured_owner_user_id
from ..services.marketplace.crowdworks_bootstrap import CrowdWorksBootstrapService


class ApplicationSetup(BaseModel):
    connection_id: UUID


class FulfillmentConfirmationRequest(BaseModel):
    """人が受注制作の前提を確認した記録。AI はこの値を作らない。"""

    materials_confirmed: bool = False
    identity_confirmed: bool = False
    #: 契約上の納期が日付で分からないとき、人が「納期の定めが無い（相談）」ことを確認した。
    delivery_deadline_confirmed: bool = False
    #: 人が確認した契約上の納期（``YYYY-MM-DD`` か ISO-8601 日時。日付だけならその日の終わり、JST）。
    delivery_deadline_at: str | None = Field(default=None, max_length=40)
    #: 顧客から受領した素材（名称・保管場所のメモ）。制作条件に「人が登録した受領済み素材」として渡る。
    received_materials: list[str] = Field(default_factory=list, max_length=20)
    note: str = Field(default="", max_length=2000)
    #: 前提が揃ったとき、開始前確認で止まっている受注 Job を続行させる。
    resume: bool = True


class FulfillmentBlocking(BaseModel):
    code: str
    message: str


class FulfillmentPreflight(BaseModel):
    passed: bool
    blocking: list[FulfillmentBlocking] = Field(default_factory=list)
    checked_at: str | None = None
    stage: str | None = None


class FulfillmentDeadline(BaseModel):
    """契約上の納期。``status``: ok / passed / invalid / unconfirmed（未確認）/ confirmed_none（人が確認済みで日付なし）。"""

    delivery_deadline_at: str | None = None
    status: str
    source: str | None = None
    evidence: str | None = None
    confirmed_by_human: bool = False
    delivery_estimate: str | None = None


class FulfillmentAiUsage(BaseModel):
    status: str
    evidence: str | None = None


class FulfillmentMaterials(BaseModel):
    required: list[str] = Field(default_factory=list)
    confirmed: bool = False
    received: list[str] = Field(default_factory=list)
    note: str | None = None


class FulfillmentPersonalInfo(BaseModel):
    required: bool = False
    items: list[str] = Field(default_factory=list)
    profile_present: bool = False


class FulfillmentConditions(BaseModel):
    worker_kind: str | None = None
    deadline: FulfillmentDeadline
    ai_usage: FulfillmentAiUsage
    materials: FulfillmentMaterials
    personal_info: FulfillmentPersonalInfo


class FulfillmentConfirmation(BaseModel):
    materials_confirmed: bool = False
    identity_confirmed: bool = False
    delivery_deadline_confirmed: bool = False
    received_materials: list[str] = Field(default_factory=list)
    note: str | None = None
    confirmed_by: str | None = None
    confirmed_at: str | None = None


class FulfillmentStatus(BaseModel):
    opportunity_id: str
    title: str | None = None
    status: str | None = None
    workflow_stage: str | None = None
    worker_kind: str | None = None
    fulfillment_card_id: str | None = None
    fulfillment_card_status: str | None = None
    fulfillment_blocked_reason: str | None = None
    #: いま開始前確認が止める理由（人が解消できるもの）。空なら前提は揃っている。
    blocking: list[FulfillmentBlocking] = Field(default_factory=list)
    conditions: FulfillmentConditions | None = None
    #: 受注カードが最後に記録した開始前確認。
    preflight: FulfillmentPreflight | None = None
    preflight_history: list[FulfillmentPreflight] = Field(default_factory=list)
    decision: dict[str, Any] | None = None
    decision_history: list[dict[str, Any]] = Field(default_factory=list)
    confirmation: FulfillmentConfirmation | None = None
    review_artifact_version_ids: list[str] = Field(default_factory=list)
    #: 受注カードが止まって返事を待っている理由。
    question: str | None = None


class FulfillmentStatusEnvelope(BaseModel):
    success: bool
    result: FulfillmentStatus


class FulfillmentConfirmationResult(FulfillmentConfirmation):
    #: 前提が揃って、止まっていた受注 Job を続行させたか。
    resumed: bool = False


class FulfillmentConfirmationEnvelope(BaseModel):
    success: bool
    result: FulfillmentConfirmationResult


def create_crowdworks_marketplace_router(
    get_db_manager,
    get_user_from_request,
    require_auth_dependency,
    *,
    config=None,
):
    manager = get_db_manager() if callable(get_db_manager) else get_db_manager
    service = CrowdWorksBootstrapService(
        manager,
        config=config,
    )
    router = Operations(
        prefix="/api/marketplace/crowdworks",
        tags=["marketplace-crowdworks"],
        dependencies=[Depends(require_auth_dependency)],
    )

    async def actor(request: Request):
        return await policy_actor(request, get_user_from_request)

    @router.post("/setup")
    async def setup(request: Request, payload: ApplicationSetup):
        """接続の応募条件を作る。作った直後は停止中。"""
        user_id = await actor(request)
        try:
            return {"success": True, "policy": await service.setup(user_id, payload.connection_id)}
        except ActionPolicyError as exc:
            raise HTTPException(exc.status_code, exc.code) from None

    @router.post("/open-login-browser")
    async def open_login_browser(request: Request):
        """持ち主のログイン操作のために専用 Edge を見える窓で開く。"""
        user_id = await actor(request)
        configured_owner = configured_owner_user_id()
        if not configured_owner or configured_owner.casefold() != str(user_id).casefold():
            raise HTTPException(403, "browser_owner_mismatch")
        if not local_browser.is_enabled():
            raise HTTPException(409, "browser_unavailable")
        try:
            result = await asyncio.to_thread(
                local_browser.LocalBrowserLogin().open_login_browser,
                "https://crowdworks.jp/",
            )
            return {"success": True, "result": result}
        except Exception as exc:
            code = getattr(exc, "code", None)
            if isinstance(code, str) and code:
                raise HTTPException(409, code) from None
            if isinstance(exc, RuntimeError) and str(exc) in {
                "browser_unavailable",
                "browser_not_ready",
                "browser_context_unavailable",
            }:
                raise HTTPException(409, str(exc)) from None
            raise HTTPException(503, "login_browser_open_failed") from None

    async def session_scope():
        session = manager.get_session()
        return await session if inspect.isawaitable(session) else session

    async def owned_opportunity(session, opportunity_id: str, user_id):
        from ..memory.models.operations import EngagementOpportunity

        try:
            identifier = UUID(str(opportunity_id))
        except ValueError:
            raise HTTPException(404, "opportunity_not_found") from None
        row = await session.get(EngagementOpportunity, identifier, populate_existing=True)
        if row is None or str(row.owner_user_id) != str(user_id):
            raise HTTPException(404, "opportunity_not_found")
        return row

    @router.get(
        "/opportunities/{opportunity_id}/fulfillment",
        response_model=FulfillmentStatusEnvelope,
        operation_id="crowdworks_fulfillment_get",
    )
    async def fulfillment(opportunity_id: str, request: Request):
        """受注カード・開始前確認（いまの状態と最後の記録）・採用判定・人の確認記録。"""
        from ..services.marketplace.crowdworks_fulfillment_confirmation import fulfillment_status

        user_id = await actor(request)
        session = await session_scope()
        try:
            row = await owned_opportunity(session, opportunity_id, user_id)
            return {"success": True, "result": await fulfillment_status(session, row)}
        finally:
            await session.close()

    @router.post(
        "/opportunities/{opportunity_id}/fulfillment-confirmation",
        response_model=FulfillmentConfirmationEnvelope,
        operation_id="crowdworks_fulfillment_confirm",
    )
    async def confirm_fulfillment(opportunity_id: str, body: FulfillmentConfirmationRequest, request: Request):
        """顧客素材の受領・本人確認書類の用意・契約上の納期を人が確認したことを記録する。

        制作の開始前確認は次の実行でこの記録を読み直す。前提が揃っていて受注カードが
        開始前確認で止まっていれば、続行させる（``resume``）。
        """
        from ..services.marketplace.crowdworks_fulfillment_confirmation import (
            FulfillmentConfirmationError,
            record_confirmation,
        )

        user_id = await actor(request)
        session = await session_scope()
        try:
            row = await owned_opportunity(session, opportunity_id, user_id)
            result = await record_confirmation(
                session, row, confirmed_by=str(user_id),
                materials_confirmed=body.materials_confirmed, identity_confirmed=body.identity_confirmed,
                delivery_deadline_confirmed=body.delivery_deadline_confirmed,
                delivery_deadline_at=body.delivery_deadline_at, received_materials=body.received_materials,
                note=body.note, resume=body.resume,
            )
            return {"success": True, "result": result}
        except FulfillmentConfirmationError as exc:
            await session.rollback()
            raise HTTPException(exc.status_code, exc.code) from None
        except BaseException:
            await session.rollback()
            raise
        finally:
            await session.close()

    return router


__all__ = ["create_crowdworks_marketplace_router"]
