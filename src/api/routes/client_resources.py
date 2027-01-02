"""Shared Chat resources. Pricing and attachment writes use their existing owners."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
from pathlib import Path
import re
from typing import Any
from uuid import UUID

import regex
from pydantic import BaseModel, StrictBool, field_validator
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from ..operations import Application, Depends
from ..uploads import UploadSource, register_upload_routes, upload_source
from ...services.upload_staging import workspace_upload_directory
from ..router_helpers import (
    await_task_completion_before_cancellation, cookie_auth_dependency,
    restart_work_admission_dependency,
)
from ...services.pricing.catalog import load_catalog_file
from ...services.thumbnail_service import build_image_thumbnail

log = logging.getLogger(__name__)
PICTURES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp"}


class ChatAttachment(BaseModel):
    name: str
    path: str
    size: int


# A grapheme alone could also be a letter, a bare digit or a stray modifier.
_PICTURE = r"(?:(?=\p{Extended_Pictographic})\p{Emoji}\ufe0f?|\p{Emoji_Modifier_Base}\ufe0f?\p{Emoji_Modifier})"
_EMOJI = regex.compile(
    rf"{_PICTURE}(?:\u200d{_PICTURE})*"
    r"|\p{Regional_Indicator}{2}|[0-9#*]\ufe0f?\u20e3"
    r"|\U0001f3f4[\U000e0061-\U000e007a]+\U000e007f"
)


class MessageReactionIn(BaseModel):
    emoji: str
    on: StrictBool

    @field_validator("emoji")
    @classmethod
    def single_emoji(cls, value: str) -> str:
        if not _EMOJI.fullmatch(value):
            raise ValueError("絵文字を1つ指定してください。")
        return value


class ReactionUser(BaseModel):
    id: str
    name: str


class MessageReaction(BaseModel):
    emoji: str
    users: list[ReactionUser]


class MessageReactions(BaseModel):
    reactions: list[MessageReaction]


class IncentiveCatalog(BaseModel):
    models: list[str]
    catalog_version: str | None


def _attachment_name(raw: str) -> str:
    # [[file:path|label]] and the file explorer share the same leaf name.
    leaf = raw.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = re.sub(r'[\x00-\x1f:*?"<>|\[\]]', "", leaf).strip()[:180].rstrip(". ")
    if not cleaned or cleaned.split(".")[0].strip().upper() in {
        "CON", "PRN", "AUX", "NUL", *("COM" + str(i) for i in range(10)), *("LPT" + str(i) for i in range(10)),
    }:
        return "uploaded-file"
    return cleaned


def _store(root: Path, owner: UUID, upload: UploadSource) -> ChatAttachment:
    from ...tools.file_explorer.file_explorer_service import (
        upload_file_stream, workspace_root_context,
    )

    directory = f"_users/user_{owner}/attachments"
    name = _attachment_name(upload.name)
    source = Path(name)
    with workspace_root_context(root):
        for suffix in range(1000):
            filename = name if not suffix else f"{source.stem}-{suffix}{source.suffix}"
            result = upload_file_stream(directory, filename, upload.path, allow_overwrite=False)
            if result.get("success"):
                saved = result["name"]
                return ChatAttachment(name=saved, path=f"{directory}/{saved}", size=upload.size)
            if result.get("code") != "already_exists":
                raise HTTPException(400, "添付ファイルを保存できません。")
    raise HTTPException(409, "同名のファイルが多いため別名で保存してください。")


def _sent_file(root: Path, attachments: Any, index: int, *, sender: Any, project: Any) -> Path | None:
    """The stored path came from a client: only the sender's own files and the Project's are sent files."""
    if not isinstance(attachments, list) or not 0 <= index < len(attachments):
        return None
    item = attachments[index]
    raw = item.get("path") if isinstance(item, dict) else None
    if not isinstance(raw, str):
        return None
    root = Path(root).resolve()
    owners = [root / "_users" / f"user_{sender}"]
    if project:
        owners.append(root / "_projects" / f"project_{project}")
    try:
        target = (root / raw.replace("\\", "/")).resolve(strict=True)
    except (OSError, ValueError):
        return None
    return target if target.is_file() and any(target.is_relative_to(owner) for owner in owners) else None


def _file_response(path: Path, size: int | None) -> Response:
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
    if size and kind in PICTURES:
        try:
            data, thumbnail = build_image_thumbnail(path, max(32, min(1024, size)), format_policy="files")
            return Response(data, media_type=thumbnail, headers=headers)
        except Exception as error:
            log.warning("Attachment picture could not be resized (%s)", type(error).__name__)
    shown = kind in PICTURES or kind.startswith(("video/", "audio/")) or kind == "application/pdf"
    return FileResponse(path, media_type=kind, filename=path.name, headers=headers,
                        content_disposition_type="inline" if shown else "attachment")


def register_client_resources(app: Application, server: Any) -> None:
    register_upload_routes(app, server)
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    @app.get("/api/pricing/openai-free-models", response_model=IncentiveCatalog)
    async def openai_free_models(response: Response, _: None = Depends(require_auth)):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            document = await asyncio.to_thread(load_catalog_file)
        except (ValueError, OSError) as error:
            log.warning("Pricing catalog unavailable (%s)", type(error).__name__)
            raise HTTPException(503, "料金カタログを確認できません。") from None
        return IncentiveCatalog(
            models=list(dict.fromkeys(
                name for group in document.free_incentive_groups.values() for name in group
            )),
            catalog_version=document.catalog_version,
        )

    @app.post("/api/user/attachments", response_model=ChatAttachment)
    async def upload_personal_attachment(
        request: Request,
        _: None = Depends(require_auth),
        _work: None = Depends(restart_work_admission_dependency(server)),
    ):
        info = await server._get_user_info_from_request(request)
        if not info or not info.get("id"):
            raise HTTPException(401, "認証が必要です。")
        owner = UUID(str(info["id"]))
        root = server._resolve_workspace_root()
        async with upload_source(request, owner, directory=workspace_upload_directory(root)) as source:
            return await await_task_completion_before_cancellation(
                asyncio.to_thread(_store, root, owner, source)
            )

    @app.put("/api/conversations/{session_id}/messages/{message_id}/reactions", response_model=MessageReactions)
    async def set_message_reaction(
        session_id: UUID,
        message_id: UUID,
        payload: MessageReactionIn,
        request: Request,
        _: None = Depends(require_auth),
    ):
        from ...memory.conversation_repository import ConversationRepository

        info = await server._get_user_info_from_request(request) or {}
        if not info.get("id") and server.auth_enabled:
            raise HTTPException(401, "認証が必要です。")
        reader = str(info.get("id") or "default_user")
        name = str(info.get("display_name") or info.get("username") or reader)
        result = await ConversationRepository().set_message_reaction(
            session_id, message_id, reader, name, payload.emoji, payload.on,
        )
        if result is None:
            raise HTTPException(404, "メッセージが見つかりません。")
        reactions, changed = result
        if changed:
            data = {"session_id": str(session_id), "message_id": str(message_id), "reactions": reactions}
            try:
                await server._broadcast_session_event({"type": "message_reactions", "data": data}, str(session_id))
            except Exception:
                log.warning("Failed to broadcast message reactions", exc_info=True)
        return MessageReactions(reactions=reactions)

    @app.get("/api/conversations/{session_id}/messages/{message_id}/attachments/{index}")
    async def conversation_attachment(
        session_id: UUID,
        message_id: UUID,
        index: int,
        request: Request,
        size: int | None = None,
        _: None = Depends(require_auth),
    ):
        """A file sent in a conversation, for everyone who can read that conversation."""
        from ...memory.conversation_repository import ConversationRepository

        info = await server._get_user_info_from_request(request)
        reader = str((info or {}).get("id") or "default_user")
        repository = ConversationRepository()
        missing = HTTPException(404, "添付ファイルが見つかりません。")
        if not await repository.user_has_session_access(str(session_id), reader):
            raise missing
        conversation = await repository.get_session_by_id(str(session_id), with_messages=False)
        message = await repository.get_message_by_id(str(message_id))
        if (
            conversation is None or message is None or message.deleted_at is not None
            or str(message.session_id) != str(session_id)
        ):
            raise missing
        metadata = message.message_metadata if isinstance(message.message_metadata, dict) else {}
        path = _sent_file(
            server._resolve_workspace_root(), metadata.get("attachments"), index,
            sender=message.sender_id if message.role == "user" and message.sender_id else conversation.user_id,
            project=conversation.project_id,
        )
        if path is None:
            raise missing
        return await asyncio.to_thread(_file_response, path, size)
