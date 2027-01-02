"""Helpers for reading per-user settings used at prompt-build time."""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from sqlalchemy import select

from ..memory.database import get_database_manager
from ..memory.models import User
from ..memory.user_repository import UserRepository

# edition:personal begin crowdworks
CROWDWORKS_PROFILE_KEY = "crowdworks_applicant_profile"
CROWDWORKS_PROFILE_MAX_CHARS = 2000


async def get_crowdworks_applicant_profile(session, user_id: str) -> dict[str, str]:
    """Read only the authenticated owner's explicitly entered profile."""
    user = await UserRepository.get_by_id(session, UUID(str(user_id)))
    settings = getattr(user, "user_settings", None)
    value = settings.get(CROWDWORKS_PROFILE_KEY) if isinstance(settings, dict) else None
    profile = value.strip()[:CROWDWORKS_PROFILE_MAX_CHARS] if isinstance(value, str) else ""
    return {"profile": profile, "origin": "owner_entered" if profile else "unknown"}
# edition:personal end crowdworks


def get_user_custom_instructions_sync(user_id: Optional[str]) -> Optional[str]:
    """Fetch trimmed custom instructions for a user from user_settings."""
    if not user_id:
        return None

    try:
        user_uuid = UUID(str(user_id))
    except (ValueError, TypeError):
        return None

    session = None
    try:
        db_manager = get_database_manager()
        session = db_manager.get_sync_session()
        user = session.execute(
            select(User).where(User.id == user_uuid)
        ).scalar_one_or_none()
        if not user:
            return None

        settings = user.user_settings or {}
        if not isinstance(settings, dict):
            return None

        value = settings.get("custom_instructions")
        if value is None:
            return None

        text = str(value).strip()
        return text or None
    except Exception:
        return None
    finally:
        if session is not None:
            session.close()
