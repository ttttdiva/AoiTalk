"""会話キャラクターへの共有プロフィールの明示適用。"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

from ..memory.database import get_db_session
from ..models.ecc_models import Character
from ..shared_characters import SharedCharacterService
from ..shared_characters.contract import verify_adopted_payload, _is_uuid
from .character_service import CharacterError, CharacterNotFoundError, get_character, sync_shared_profile_columns


def _service(factory, owner):
    return SharedCharacterService(factory(owner))


def _checked_revision(service, revision_id):
    if not _is_uuid(str(revision_id)):
        raise CharacterError("無効なrevision IDです", 422)
    revision = service.get_revision(str(revision_id))
    verify_adopted_payload(revision.profile.to_dict(), revision.revision, revision.canonical_checksum)
    if revision.profile.shared_id != revision.shared_id:
        raise CharacterError("revision の共有IDが一致しません", 422)
    return revision


# 会話キャラ(characters)は全ユーザー共通の行で、共有キャラクターの正本は利用者ごとに分離される。
# リンク中の行には適用中の版がsnapshotとして保存済みなので、誰でも内容を確認できる。
# 正本を必要とする操作（版の確認・適用・解除・新版の登録）はリンクを作った利用者だけが行える。
NOT_MANAGER_MESSAGE = (
    "この共有キャラクターは別のユーザーが管理しています。"
    "適用中の版の内容は確認できますが、版の適用・リンク解除・新版の登録は管理しているユーザーが行ってください。"
)


def is_managed_by_other_user(snapshot, owner) -> bool:
    """リンクのsnapshotが、操作ユーザー以外の共有キャラクター正本を指すか。"""
    return not isinstance(snapshot, dict) or snapshot.get("owner_user_id") != owner


def _owner_check(snapshot, owner):
    if is_managed_by_other_user(snapshot, owner):
        raise CharacterError(NOT_MANAGER_MESSAGE, 403)


async def _require_manageable(character_id, owner):
    """リンク済みの行を別ユーザーが管理しているときは、正本へ触れる前に案内付きで拒否する。"""
    try:
        uuid.UUID(character_id)
    except (ValueError, TypeError):
        return  # 無効なIDは後続の処理が422で返す
    char = await get_character(character_id)
    if char.get("shared_character_id"):
        _owner_check(char.get("shared_profile_snapshot"), owner)


async def apply_revision(character_id, owner, factory, revision_id, *, require_link=False):
    await _require_manageable(character_id, owner)
    revision = await asyncio.to_thread(lambda: _checked_revision(_service(factory, owner), revision_id))
    async with await get_db_session() as session:
        try:
            uid = uuid.UUID(character_id)
        except (ValueError, TypeError):
            raise CharacterError("無効なキャラクターIDです", 422)
        char = await session.get(Character, uid, with_for_update=True)
        if char is None:
            raise CharacterNotFoundError(character_id)
        if char.shared_character_id is not None:
            _owner_check(char.shared_profile_snapshot, owner)
        if require_link:
            _owner_check(char.shared_profile_snapshot, owner)
            if str(char.shared_character_id) != revision.shared_id:
                raise CharacterError("リンク先とrevisionが一致しません", 422)
        char.shared_character_id = uuid.UUID(revision.shared_id)
        char.shared_revision_id = uuid.UUID(revision.revision_id)
        char.shared_canonical_checksum = revision.canonical_checksum
        char.shared_profile_snapshot = {"owner_user_id": owner, "revision": revision.revision, "profile": revision.profile.to_dict()}
        # 設定画面とMobile一覧に出す説明・性格・会話例も適用版へ揃える。解除後はこの値を編集元にする。
        sync_shared_profile_columns(char, char.shared_profile_snapshot["profile"])
        char.shared_linked_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(char)
        return char.to_dict()


async def unlink(character_id, owner):
    try:
        uid = uuid.UUID(character_id)
    except (ValueError, TypeError):
        raise CharacterError("無効なキャラクターIDです", 422)
    async with await get_db_session() as session:
        char = await session.get(Character, uid, with_for_update=True)
        if char is None:
            raise CharacterNotFoundError(character_id)
        if char.shared_character_id is not None:
            _owner_check(char.shared_profile_snapshot, owner)
        char.shared_character_id = char.shared_revision_id = None
        char.shared_canonical_checksum = char.shared_profile_snapshot = char.shared_linked_at = None
        await session.commit()
        await session.refresh(char)
        return char.to_dict()


def _link_status(data, owner, factory, *, differences=False):
    snapshot = data.get("shared_profile_snapshot")
    if not data.get("shared_character_id") or not isinstance(snapshot, dict):
        return None
    try:
        verify_adopted_payload(snapshot["profile"], snapshot["revision"], data["shared_canonical_checksum"])
        if snapshot["profile"]["shared_id"] != data["shared_character_id"]:
            raise CharacterError("snapshot の共有IDが一致しません", 422)
    except (KeyError, TypeError) as exc:
        raise CharacterError("適用中の版を検証できません", 422) from exc
    if is_managed_by_other_user(snapshot, owner):
        # 別ユーザーの正本には触れず、行に保存済みの適用版だけを示す。更新有無は分からない。
        return {
            "shared_id": data["shared_character_id"],
            "adopted_revision": snapshot["revision"],
            "revision": snapshot["revision"],
            "checksum": data["shared_canonical_checksum"],
            "profile": snapshot["profile"],
            "head_revision": None,
            "head_revision_id": None,
            "has_update": None,
            "withdrawn": None,
            "differences": {},
            "managed_by_other_user": True,
        }
    service = _service(factory, owner)
    status = service.check_update(data["shared_character_id"], snapshot["revision"])
    status.update(revision=snapshot["revision"], checksum=data["shared_canonical_checksum"], profile=snapshot["profile"], managed_by_other_user=False)
    if differences:
        status["differences"] = {}
        if not status["withdrawn"]:
            head = _checked_revision(service, status["head_revision_id"])
            old = snapshot["profile"]
            new = head.profile.to_dict()
            status["differences"] = {key: {"current": old.get(key), "head": value} for key, value in new.items() if old.get(key) != value}
    return status


async def link_status(data, owner, factory, *, differences=False):
    return await asyncio.to_thread(_link_status, data, owner, factory, differences=differences)


async def create_profile(character_id, owner, factory, body):
    char = await get_character(character_id)
    if char.get("shared_character_id"):
        _owner_check(char.get("shared_profile_snapshot"), owner)
    def register():
        service = _service(factory, owner)
        if body.shared_id:
            head = service.get_head(body.shared_id)
            profile = _checked_revision(service, head.head_revision_id).profile.to_dict()
        else:
            key = body.operation_key.strip() if body.operation_key else ""
            shared_id = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["aoitalk-character-shared-profile", owner, key], ensure_ascii=False))) if key else str(uuid.uuid4())
            profile = {"shared_id": shared_id, "kind": body.kind, "base_shared_id": body.base_shared_id, "management_name": body.management_name or char["name"], "aliases": [], "appearance": "", "representative_asset": None, "owner": "41"}
        defaults = {"name": char["name"].removesuffix("_U1"), "description": char.get("description") or char.get("system_prompt") or "", "personality_summary": char.get("personality_summary") or "", "example_messages": char.get("example_messages") or "", "tone": ""}
        for key, default in defaults.items():
            value = getattr(body, key)
            if value is not None:
                profile[key] = value
            elif not body.shared_id:
                profile[key] = default
        if body.aliases is not None:
            profile["aliases"] = body.aliases
        if body.appearance is not None:
            profile["appearance"] = body.appearance
        if body.management_name is not None:
            profile["management_name"] = body.management_name
        return service.register_profile(profile, expected_revision=body.expected_revision, operation_key=body.operation_key).to_dict()
    return await asyncio.to_thread(register)
