"""生成メディアの永続化・配信・Roleplay 画像生成。"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import desc, func, select

from ..memory.database import get_db_session
from ..memory.models.conversations import ConversationMessage, ConversationSession
from ..memory.models.generated_media import GeneratedMedia
from .generated_media_triggers import coerce_trigger, should_generate_roleplay_image
from .generated_media_storage import (
    ensure_media_online, get_media_root, remove_media, resolve_path, write_media,
)
from .outbound_privacy_service import OutboundPrivacyGateway
from .scene_image import studio_client
from .storage_io import StorageError

logger = logging.getLogger(__name__)

STORAGE_ROOT = Path("data/generated_media")
SCENE_IMAGE_ENGINE = "studio-novelai-v5"


def _storage_root() -> Path:
    return get_media_root(STORAGE_ROOT).require_online()


def _relative_path(storage_key: str, extension: str) -> str:
    return f"generated_media/{storage_key}{extension}"


def _absolute_path(relative_path: str) -> Path:
    return resolve_path(relative_path, STORAGE_ROOT)


def media_public_url(media_id: str) -> str:
    return f"/api/generated-media/{media_id}"


def generated_image_tag(media_id: str) -> str:
    return f"[GENERATED_IMAGE:{media_id}]"


def _content_contains_tag(content: str, tag: str) -> bool:
    return bool(tag) and tag.casefold() in (content or "").casefold()


def merge_generated_image_tags(content: str, tags: list[str]) -> str:
    """本文末尾へ未付与の [GENERATED_IMAGE:<id>] タグを重複なく結合する。"""
    merged = content or ""
    for raw_tag in tags:
        tag = str(raw_tag or "").strip()
        if not tag or _content_contains_tag(merged, tag):
            continue
        merged = f"{merged}\n\n{tag}".strip() if merged else tag
    return merged


async def get_succeeded_media_tags_for_message(
    session_id: str,
    message_id: str,
) -> list[str]:
    """指定メッセージへ紐付く成功済み生成画像のタグ一覧を作成順で返す。"""
    session_uid = _parse_uuid(session_id)
    message_uid = _parse_uuid(message_id)
    if session_uid is None or message_uid is None:
        return []
    async with await get_db_session() as session:
        rows = (
            await session.execute(
                select(GeneratedMedia.id)
                .where(
                    GeneratedMedia.context_type == "conversation",
                    GeneratedMedia.context_id == str(session_uid),
                    GeneratedMedia.bind_type == "message",
                    GeneratedMedia.bind_id == str(message_uid),
                    GeneratedMedia.status == "succeeded",
                )
                .order_by(GeneratedMedia.created_at.asc())
            )
        ).scalars().all()
        return [generated_image_tag(str(media_id)) for media_id in rows if media_id]


async def append_generated_image_tag_to_message(
    *,
    session_id: str,
    message_id: str,
    tag: str,
    retries: int = 6,
    retry_delay: float = 0.15,
) -> bool:
    """確定済み assistant メッセージへ生成画像タグを冪等に追記保存する。

    テキスト応答の永続化より先に画像生成が完了したレースに備え、
    対象行がまだ存在しない場合は短いバックオフで再試行する。
    """
    session_uid = _parse_uuid(session_id)
    message_uid = _parse_uuid(message_id)
    clean_tag = str(tag or "").strip()
    if session_uid is None or message_uid is None or not clean_tag:
        return False

    attempts = max(1, int(retries))
    delay = max(0.01, float(retry_delay))

    for attempt in range(attempts):
        async with await get_db_session() as session:
            with session.no_autoflush:
                conversation = await session.scalar(
                    select(ConversationSession)
                    .where(
                        ConversationSession.id == session_uid,
                        ConversationSession.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
                if conversation is None:
                    return False

                message = await session.scalar(
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.id == message_uid,
                        ConversationMessage.session_id == session_uid,
                        ConversationMessage.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
                if message is not None:
                    if message.role != "assistant":
                        return False
                    existing = message.content or ""
                    merged = merge_generated_image_tags(existing, [clean_tag])
                    if merged != existing:
                        message.content = merged
                        message.updated_at = datetime.utcnow()
                        await session.flush()
                        await session.commit()
                    return True

        if attempt + 1 < attempts:
            await asyncio.sleep(delay * (2 ** min(attempt, 3)))

    return False


async def get_media_record(media_id: str) -> GeneratedMedia | None:
    uid = _parse_uuid(media_id)
    if uid is None:
        return None
    async with await get_db_session() as session:
        return await session.get(GeneratedMedia, uid)


async def user_can_access_media(user_id: str, media: GeneratedMedia, *, session=None) -> bool:
    if not user_id:
        return False
    if str(media.owner_user_id) == str(user_id):
        return True
    if media.context_type == "conversation":
        from ..memory.models.conversations import ConversationSession

        async def conversation_owner(database):
            session_row = await database.get(
                ConversationSession, _parse_uuid(media.context_id), populate_existing=True
            )
            if session_row is None:
                return False
            return str(session_row.user_id) == str(user_id)
        if session is not None:
            return await conversation_owner(session)
        async with await get_db_session() as database:
            return await conversation_owner(database)
    return False


async def get_last_successful_scene_state(
    context_type: str,
    context_id: str,
) -> tuple[str | None, int]:
    """直近成功メディアの scene と、その後の user-assistant 往復数を返す。"""
    async with await get_db_session() as session:
        last_media = (
            await session.execute(
                select(GeneratedMedia)
                .where(
                    GeneratedMedia.context_type == context_type,
                    GeneratedMedia.context_id == context_id,
                    GeneratedMedia.status == "succeeded",
                )
                .order_by(desc(GeneratedMedia.created_at))
                .limit(1)
            )
        ).scalar_one_or_none()

        if last_media is None:
            return None, 0

        previous_scene = ""
        prompt_meta = last_media.prompt_meta or {}
        if isinstance(prompt_meta, dict):
            previous_scene = str(prompt_meta.get("scene") or "")

        since = last_media.created_at
        if since is None:
            return previous_scene or None, 0

        user_turns = (
            await session.execute(
                select(func.count())
                .select_from(ConversationMessage)
                .where(
                    ConversationMessage.session_id == _parse_uuid(context_id),
                    ConversationMessage.role == "user",
                    ConversationMessage.created_at > since,
                )
            )
        ).scalar_one()
        return previous_scene or None, int(user_turns or 0)


async def purge_stale_generated_media(
    now: datetime | None = None,
    failed_after_days: int = 7,
) -> dict[str, int]:
    """failed/pending の古い生成メディアを削除する。

    succeeded は bind/context がある限り保持する方針のため、この関数では削除しない。
    """
    current = now or datetime.utcnow()
    cutoff = current - timedelta(days=max(1, int(failed_after_days)))
    deleted_rows = 0
    deleted_files = 0
    try:
        await ensure_media_online(STORAGE_ROOT)
    except StorageError:
        # Disconnection is not proof that a generated-media file is absent.
        return {"deleted_rows": 0, "deleted_files": 0}

    async with await get_db_session() as session:
        stale = (
            await session.execute(
                select(GeneratedMedia).where(
                    GeneratedMedia.status.in_(("failed", "pending")),
                    GeneratedMedia.created_at < cutoff,
                )
            )
        ).scalars().all()

        for media in stale:
            try:
                if await remove_media(media.relative_path, STORAGE_ROOT):
                    deleted_files += 1
            except StorageError as exc:
                logger.warning("生成メディアの削除を保留: %s", exc)
                continue
            await session.delete(media)
            deleted_rows += 1

        if deleted_rows:
            await session.commit()

    return {"deleted_rows": deleted_rows, "deleted_files": deleted_files}


async def get_recent_scene_selections(session_id: str, limit: int = 8) -> list[dict[str, str]]:
    """会話で直近に使ったプロンプト仕様の選択を新しい順で返す。"""
    async with await get_db_session() as session:
        rows = (
            await session.execute(
                select(GeneratedMedia.prompt_meta)
                .where(
                    GeneratedMedia.context_type == "conversation",
                    GeneratedMedia.context_id == str(session_id),
                )
                .order_by(desc(GeneratedMedia.created_at))
                .limit(limit)
            )
        ).scalars().all()
    selections = []
    for meta in rows:
        selection = meta.get("selection") if isinstance(meta, dict) else None
        if isinstance(selection, dict):
            selections.append(selection)
    return selections


async def should_attempt_roleplay_generation(
    *,
    character_data: dict[str, Any] | None,
    scene_description: str,
    session_id: str,
) -> bool:
    char = character_data or {}
    if not bool(char.get("auto_image_gen")):
        return False
    if not studio_client.is_scene_image_studio_available():
        return False

    previous_scene, turns_since_last = await get_last_successful_scene_state(
        "conversation",
        session_id,
    )
    return should_generate_roleplay_image(
        trigger=coerce_trigger(char.get("image_gen_trigger")),
        interval=int(char.get("image_gen_interval") or 5),
        scene_description=scene_description,
        previous_scene=previous_scene,
        turns_since_last_success=turns_since_last,
    )


async def generate_roleplay_scene_media(
    *,
    owner_user_id: str,
    session_id: str,
    message_id: str,
    scene_description: str,
    positive_prompt: str,
    negative_prompt: str,
    seed: int,
    selection: dict[str, str],
    gateway: OutboundPrivacyGateway,
    scene_state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """73 で Roleplay シーン画像を生成し、永続 media レコードを返す。"""
    if not owner_user_id or not session_id or not message_id:
        return None

    media_id = uuid.uuid4()
    storage_key = uuid.uuid4().hex
    extension = ".png"
    relative = _relative_path(storage_key, extension)
    prompt_meta = {
        "scene": scene_description,
        "prompt": positive_prompt,
        "negative": negative_prompt,
        "engine": SCENE_IMAGE_ENGINE,
        "model": studio_client.MODEL_ID,
        "seed": seed,
        "selection": selection,
    }
    if scene_state is not None:
        prompt_meta["scene_state"] = scene_state

    async with await get_db_session() as session:
        record = GeneratedMedia(
            id=media_id,
            owner_user_id=str(owner_user_id),
            context_type="conversation",
            context_id=str(session_id),
            bind_type="message",
            bind_id=str(message_id),
            storage_key=storage_key,
            mime_type="image/png",
            relative_path=relative,
            status="pending",
            prompt_meta=prompt_meta,
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)

    try:
        started = time.monotonic()
        image = await studio_client.generate_scene_image(
            positive_prompt,
            negative_prompt,
            seed=seed,
            idempotency_key=f"aoitalk-scene:{media_id}",
            gateway=gateway,
        )
        image_bytes, mime_type = image.data, image.mime_type
        if image.extension != extension:
            extension = image.extension
            relative = _relative_path(storage_key, extension)
        await write_media(relative, image_bytes, STORAGE_ROOT)
        prompt_meta = {
            **prompt_meta,
            "studio_run_id": image.run_id,
            "studio_asset_id": image.asset_id,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }

        async with await get_db_session() as session:
            persisted = await session.get(GeneratedMedia, media_id)
            if persisted is None:
                return None
            persisted.status = "succeeded"
            persisted.mime_type = mime_type
            persisted.byte_size = len(image_bytes)
            persisted.relative_path = relative
            persisted.prompt_meta = prompt_meta
            persisted.updated_at = datetime.utcnow()
            await session.commit()
            await session.refresh(persisted)
            from .media_index_worker import notify_media_source
            notify_media_source(owner_user_id, "generated_media", persisted.id)
            return _event_payload(persisted, session_id=session_id, message_id=message_id)
    except Exception as exc:
        logger.warning("Roleplay 画像生成に失敗しました: %s", exc)
        async with await get_db_session() as session:
            persisted = await session.get(GeneratedMedia, media_id)
            if persisted is not None:
                persisted.status = "failed"
                persisted.error_message = str(exc)
                persisted.updated_at = datetime.utcnow()
                await session.commit()
        return None


def resolve_media_file(media: GeneratedMedia, *, create_root=True) -> Path | None:
    if media.status != "succeeded":
        return None
    if not create_root:
        from dataclasses import replace
        from .generated_media_storage import media_relative_path
        root = replace(get_media_root(STORAGE_ROOT), legacy_default=False)
        path = root.resolve(media_relative_path(media.relative_path))
        # Preserve permission/I/O failures instead of treating is_file() false
        # as an original gap. A missing child is distinct from an offline root.
        import stat
        try:
            info = path.stat()
        except FileNotFoundError:
            root.require_online()
            return None
        if not stat.S_ISREG(info.st_mode):
            raise StorageError("invalid_media_path", "生成メディアの原本が通常ファイルではありません", 400)
        return path
    path = _absolute_path(media.relative_path)
    if not path.exists():
        # Distinguish a missing child file from a disconnected configured root.
        _storage_root()
        return None
    root = _storage_root().resolve()
    if root not in path.parents and path != root:
        return None
    return path


def _event_payload(
    media: GeneratedMedia,
    *,
    session_id: str,
    message_id: str,
) -> dict[str, Any]:
    media_id = str(media.id)
    tag = generated_image_tag(media_id)
    return {
        "content": tag,
        "tag": tag,
        "media_id": media_id,
        "session_id": session_id,
        "message_id": message_id,
        "image_url": media_public_url(media_id),
        "status": media.status,
    }


def _parse_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None
