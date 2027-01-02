"""Conversation-scoped people projection and profile appearance notifications."""
from __future__ import annotations

import hashlib
import io
import logging
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from PIL import Image, ImageOps
from sqlalchemy import or_, select
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from ...memory.conversation_repository import ConversationRepository
from ...memory.models import ConversationMessage, ConversationParticipant, ConversationSession, User
from ...memory.user_repository import UserRepository
from ..operations import Depends, Operations

logger = logging.getLogger(__name__)
NAME_FONTS = frozenset({"gothic", "round", "mincho", "hand", "mono"})
NAME_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")
APPEARANCE_KEYS = frozenset({"name_color", "name_font"})


def appearance(settings: Any) -> dict:
    if not isinstance(settings, dict):
        settings = {}
    color, font = settings.get("name_color"), settings.get("name_font")
    return {
        "name_color": color.lower() if isinstance(color, str) and NAME_COLOR.fullmatch(color) else None,
        "name_font": font if isinstance(font, str) and font in NAME_FONTS else None,
    }


def validate_appearance_patch(patch: dict) -> None:
    for key in APPEARANCE_KEYS.intersection(patch):
        value = patch[key]
        if value is None:
            continue
        if key == "name_color" and isinstance(value, str) and NAME_COLOR.fullmatch(value):
            patch[key] = value.lower()
        elif key == "name_font" and isinstance(value, str) and value in NAME_FONTS:
            continue
        else:
            raise HTTPException(422, f"Invalid {key}")


def _uuid(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def avatar_version(relative: str) -> str:
    # Uploads use unique names; the version changes even when identical bytes
    # are re-uploaded. Never disclose the account's workspace path.
    return hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24]


def person(user, session_id) -> dict:
    relative = getattr(user, "avatar_path", None)
    return {
        "id": str(user.id),
        "name": user.display_name or user.username,
        "avatar_url": (
            f"/api/conversations/{session_id}/people/{user.id}/avatar?v={avatar_version(relative)}"
            if relative else None
        ),
        **appearance(getattr(user, "user_settings", None)),
    }


async def _visible_people(session, session_id: UUID, viewer_id: str):
    """Joined participants and authors of surviving posts, not invited users."""
    repo = ConversationRepository(session)
    if not await repo.user_has_session_access(str(session_id), viewer_id):
        raise HTTPException(404, "Conversation not found")
    row = await session.get(ConversationSession, session_id)
    if row is None:
        raise HTTPException(404, "Conversation not found")
    people = {str(row.user_id): ("user", "")}
    for p in await repo.get_session_participants(str(session_id)):
        if p.status == "joined":
            people[str(p.participant_id)] = (p.participant_type, p.display_name or "")
    authors = await session.execute(
        select(ConversationMessage.sender_id, ConversationMessage.sender_type, ConversationMessage.sender_display_name)
        .where(ConversationMessage.session_id == session_id,
               ConversationMessage.deleted_at.is_(None), ConversationMessage.sender_id.is_not(None))
        .distinct()
    )
    for identifier, kind, label in authors.all():
        if identifier and kind in ("user", "character", "agent"):
            people.setdefault(str(identifier), (kind, label or ""))
    return people


async def conversation_people(session, session_id: UUID, viewer_id: str):
    people = await _visible_people(session, session_id, viewer_id)
    ids = [uid for identifier, (kind, _) in people.items()
           if kind == "user" and (uid := _uuid(identifier)) is not None]
    users = {}
    if ids:
        result = await session.execute(select(User).where(User.id.in_(ids)))
        users = {str(user.id): user for user in result.scalars().all()}
    # Characters already have a caller-scoped avatar catalog; never return raw
    # stored paths or invent access to somebody else's private character image.
    chars = [identifier for identifier, (kind, _) in people.items() if kind == "character"]
    avatars = {}
    if chars:
        try:
            from ...services.character_picker_icons import character_avatar_urls
            avatars = await character_avatar_urls(viewer_id, chars)
        except Exception:
            logger.warning("Conversation character avatar lookup failed")
    return [
        person(users[identifier], session_id)
        if kind == "user" and identifier in users else {
            "id": identifier,
            "name": label or identifier,
            "avatar_url": avatars.get(identifier) if kind == "character" else None,
            "name_color": None,
            "name_font": None,
        }
        for identifier, (kind, label) in people.items()
    ]


def _thumbnail(root: Path, user_id: UUID, relative: str) -> bytes:
    # Reuse the account avatar's safe path and image validation.
    from .user_avatar import _read

    original = _read(root, user_id, relative)
    try:
        with Image.open(io.BytesIO(original.body)) as image:
            preview = ImageOps.exif_transpose(image).convert("RGBA")
            preview.thumbnail((128, 128), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            preview.save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError) as exc:
        raise HTTPException(415, "Invalid avatar image") from exc


async def publish_person_change(get_db_manager, broadcaster, user_id) -> None:
    """Only send to users who still share a readable group with this profile."""
    if broadcaster is None:
        return
    uid = _uuid(user_id)
    if uid is None:
        return
    try:
        session = await get_db_manager().get_session()
        try:
            user = await UserRepository.get_by_id(session, uid)
            if user is None:
                return
            ident = str(uid)
            p = ConversationParticipant
            m = ConversationMessage
            c = ConversationSession
            sessions = (await session.execute(
                select(c.id, c.user_id).where(
                    c.deleted_at.is_(None), c.is_group_chat.is_(True),
                    or_(c.user_id == ident,
                        c.id.in_(select(p.session_id).where(
                            p.participant_type == "user", p.participant_id == ident, p.status == "joined")),
                        c.id.in_(select(m.session_id).where(
                            m.sender_type == "user", m.sender_id == ident, m.deleted_at.is_(None))))
                )
            )).all()
            repo = ConversationRepository(session)
            deliveries = {}
            for sid, owner in sessions:
                participants = await repo.get_session_participants(str(sid))
                ids = {str(owner), *(str(p.participant_id) for p in participants
                                     if p.participant_type == "user" and p.status == "joined")}
                for recipient in ids - deliveries.keys():
                    if _uuid(recipient) and await repo.user_has_session_access(str(sid), recipient):
                        deliveries[recipient] = person(user, sid)
        finally:
            await session.close()
        for recipient, data in deliveries.items():
            try:
                await broadcaster({"type": "chat.person", "data": data}, user_id=recipient)
            except Exception:
                logger.warning("Conversation person event delivery failed")
    except Exception:
        # The settings/profile transaction has already committed. Live updates
        # are best-effort; the authorized GET is the source of truth.
        logger.warning("Conversation person event failed")


def register_conversation_people_routes(router: Operations, ctx, root: Path) -> None:
    auth = ctx.require_auth_dependency

    @router.get("/conversations/{session_id}/people")
    async def get_people(session_id: UUID, request: Request, _auth=Depends(auth)):
        viewer, _ = await ctx.get_current_user(request)
        session = await ctx.get_db_manager().get_session()
        try:
            return {"people": await conversation_people(session, session_id, str(viewer))}
        finally:
            await session.close()

    @router.get("/conversations/{session_id}/people/{user_id}/avatar")
    async def get_avatar(session_id: UUID, user_id: UUID, request: Request, v: str | None = None,
                         _auth=Depends(auth)):
        viewer, _ = await ctx.get_current_user(request)
        session = await ctx.get_db_manager().get_session()
        try:
            people = await _visible_people(session, session_id, str(viewer))
            if people.get(str(user_id), (None,))[0] != "user":
                raise HTTPException(404, "Person not found")
            user = await UserRepository.get_by_id(session, user_id)
            relative = user.avatar_path if user else None
        finally:
            await session.close()
        if not relative or (v is not None and v != avatar_version(relative)):
            raise HTTPException(404, "Avatar not found")
        data = await run_in_threadpool(_thumbnail, root, user_id, relative)
        return Response(data, media_type="image/png", headers={
            "Cache-Control": "private, max-age=31536000, immutable" if v else "private, no-cache",
            "X-Content-Type-Options": "nosniff",
        })
