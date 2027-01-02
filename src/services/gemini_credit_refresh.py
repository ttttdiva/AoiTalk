"""Refresh an enrolled owner's Gemini credit evidence only while that owner has work."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from src.memory.models import FreeTeamGeminiCreditEvidence, User
from . import local_browser
from .free_team_service import (
    FreeTeamUnavailableError, gemini_browser_sync_scope, gemini_observation_state,
    record_gemini_observation,
)
from .gemini_credit_fx import POLICY, read_quote
from .local_browser.notify import configured_owner_user_id


async def read_owner_balance(**scope):
    from .gemini_credit_dedicated import observe_dedicated_gemini_credits
    return await observe_dedicated_gemini_credits(**scope)


async def identify_owner_balance(**scope):
    from .gemini_credit_dedicated import identify_dedicated_gemini_credits
    return await identify_dedicated_gemini_credits(**scope)


async def _authorized(session, record_id: str, owner: str, *, automatic: bool, for_write: bool) -> bool:
    if configured_owner_user_id() != owner or not local_browser.is_enabled():
        return False
    try:
        user_id = uuid.UUID(owner)
    except ValueError:
        return False
    allowed = select(User.id).where(User.id == user_id, User.is_active.is_(True), User.role == "admin")
    if for_write:
        # Hold the verified authority through commit without conflicting with ordinary foreign-key references.
        allowed = allowed.with_for_update(read=True, nowait=True)
    try:
        user_id = await session.scalar(allowed)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise FreeTeamUnavailableError("credit_owner_authorization_busy") from None
        raise
    if user_id is None:
        return False
    if not automatic:
        return True
    record = await session.get(FreeTeamGeminiCreditEvidence, uuid.UUID(record_id))
    grant = (record.payload or {}).get("automatic_refresh") if record else None
    return grant == {"policy": POLICY, "owner": owner}


async def sync_owner_credit(get_session, config, owner: str, *, automatic: bool = False):
    async with await get_session() as session, session.begin():
        evidence_id, billing, project, fingerprint = await gemini_browser_sync_scope(
            session, config=config, allow_owner_enrolment=not automatic)
        if not await _authorized(session, evidence_id, owner, automatic=automatic, for_write=False):
            raise FreeTeamUnavailableError("credit_refresh_not_authorized")
    try:
        quote = await asyncio.to_thread(read_quote)
    except ValueError as exc:
        raise FreeTeamUnavailableError(str(exc)) from None
    identified = None
    if fingerprint:
        observation = await read_owner_balance(billing_account_id=billing, project_id=project, google_account_fingerprint=fingerprint)
    elif not automatic:
        identified, observation = await identify_owner_balance(billing_account_id=billing, project_id=project)
    else:
        raise FreeTeamUnavailableError("credit_admin_confirmation_required")
    async with await get_session() as session, session.begin():
        if not await _authorized(session, evidence_id, owner, automatic=automatic, for_write=True):
            raise FreeTeamUnavailableError("credit_refresh_not_authorized")
        await record_gemini_observation(session, "gemini-promo", {}, "system:gemini_credit_refresh" if automatic else owner,
            config=config, browser_observation=observation, expected_evidence_id=evidence_id,
            bank_quote=quote, refresh_owner=owner, identified_account=identified)
        await session.flush()
        checked_at = datetime.now(timezone.utc)
        result = await gemini_observation_state(session, "gemini-promo", config=config)
    # Publish only after the evidence is durable. This also updates the allocation of running cards after an owner sync.
    from src.jobs import quota_status
    await quota_status.publish_promo_credit(result, checked_at)
    return result
