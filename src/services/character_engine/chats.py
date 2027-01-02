"""Vellium 49be0c0 chats.ts / characters.ts host operations on AoiTalk records.

- Regenerate (generationHandlers.ts regenerateChatReply + replyVariants.ts): the
  tail reply of the active path is set aside (its subtree becomes an inactive
  branch, the original's stashed variant) and the next reply is generated for the
  same user message. The replies are siblings under that user message, so the
  existing branch switch selects a variant. Every speaker's projection is
  re-derived in the same transaction (invalidateDerivedFromMessages).
- Branches (repository.ts listBranches / renameBranch / deleteBranch): AoiTalk's
  Vellium branch is a conversation, so a chat is a fork family linked through
  ``parent_session_id``. A branch's name is its conversation title.
- exportChat.ts, compressChat (contentHandlers.ts) and the first character's scene
  defaults (characterSceneDefaults.ts) use the native port in crates/core.
- characters.ts: the imported card JSON (card_json), the owner's manual order
  (sort_order) and bundled-card updates (replaceIfUnchanged).
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re
from typing import Any
from uuid import UUID

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, Uuid, delete, or_, select

from ...memory.models import Base
from ...memory.models import ConversationMessage as Message
from ...memory.models import ConversationSession as Session
from ...models.ecc_models import Character
from ...native_engine import native
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import utc_now
from .store import EngineError, accepted, encoded, subjects

COMPRESS_SYSTEM = ("Summarize the following roleplay conversation. Preserve key plot points, character details, "
                   "relationships, and important events. Be concise but thorough.")
# defaultSettings.ts: compressionFallbackMessages / compressionMaxTokens.
COMPRESS_FALLBACK_MESSAGES = 8
COMPRESS_MAX_TOKENS = 1024


class CardSource(Base):
    __tablename__ = "character_card_sources"

    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True)
    owner_id = Column(String(128), nullable=False)
    raw = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_card_source/{self.character_id}"

    def read(self) -> str:
        value = decrypt_json_value_if_needed(self.raw, aad=self.key)
        return str(value.get("raw") or "") if isinstance(value, dict) else ""

    def write(self, raw: str) -> None:
        self.raw = encrypt_json_value({"raw": raw}, aad=self.key)
        self.updated_at = utc_now()


class LibraryOrder(Base):
    __tablename__ = "character_library_order"

    owner_id = Column(String(128), primary_key=True)
    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True)
    position = Column(Integer, nullable=False)


class SessionScene(Base):
    __tablename__ = "character_session_scenes"

    session_id = Column(Uuid, ForeignKey("conversation_sessions.id", ondelete="CASCADE"), primary_key=True)
    owner_id = Column(String(128), nullable=False)
    payload = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_session_scene/{self.owner_id}/{self.session_id}"

    def read(self) -> dict:
        value = decrypt_json_value_if_needed(self.payload, aad=self.key)
        return dict(value.get("scene") or {}) if isinstance(value, dict) else {}


def archive(op: str, value: Any) -> Any:
    return json.loads(native().vellium_archive(op, encoded(value)))


async def _db():
    from . import service

    return await service.get_db_session()


def _iso(value: datetime | None) -> str:
    return value.isoformat() + "Z" if value else ""


# ── Regenerate ──────────────────────────────────────────────────────────────


def _active(session_id: UUID):
    return select(Message).where(
        Message.session_id == session_id, Message.deleted_at.is_(None),
        or_(Message.is_active_branch.is_(True), Message.is_active_branch.is_(None)),
        Message.role.in_(["user", "assistant"]),
    ).order_by(Message.created_at, Message.id)


async def regenerate(actor: str, session_id: UUID) -> dict:
    """regenerateChatReply: keep a tail reply as a variant and name the user turn to answer."""
    from ...memory.conversation_repository import ConversationRepository
    from . import service
    from .inference_lane import invalidate
    from .models import Binding

    async with await _db() as db, db.begin():
        await subjects(db, session_id, actor, write=True)
        rows = [row for row in (await db.scalars(_active(session_id))).all() if accepted(row)]
        if not rows:
            raise EngineError(409, "再生成できる発言がありません。")
        tail = rows[-1]
        replaced = None
        if tail.role == "assistant":
            user = next((row for row in rows if row.id == tail.parent_message_id and row.role == "user"), None)
            if user is None:
                raise EngineError(409, "再生成できる発言がありません。")
            await ConversationRepository(session=db)._deactivate_branch_from_message(db, str(tail.id), str(session_id))
            replaced = str(tail.id)
        else:
            user = tail
        await _release_dispatch_keys(db, session_id, actor, user.id)
        await db.flush()
        bindings = (await db.scalars(select(Binding).where(Binding.session_id == session_id).with_for_update())).all()
        refreshed = await service._reproject(db, [row for row in bindings if row.read_policy().enabled])
        message = user.to_dict()
    for person, through in refreshed:
        invalidate(person, through)
    return {"success": True, "message": message, "replaced_message_id": replaced}


async def _release_dispatch_keys(db, session_id: UUID, actor: str, message_id: UUID) -> None:
    """Regeneration answers the same user turn again through the normal dispatch.

    A finished run still owns that turn's client_message_id idempotency key, which would
    replay (or reject) the resend instead of producing a new reply. Its history stays.
    """
    from ...memory.models.agent_runs import AgentRun
    from ..agent_run_service import RUN_ACTIVE_STATUSES

    runs = (await db.scalars(select(AgentRun).where(
        AgentRun.session_id == session_id, AgentRun.user_id == actor,
        AgentRun.trigger_message_id == message_id, AgentRun.client_message_key.is_not(None),
    ).with_for_update())).all()
    if any(run.status in RUN_ACTIVE_STATUSES for run in runs):
        raise EngineError(409, "応答の生成中は再生成できません。")
    for run in runs:
        run.client_message_key = None


# ── Branches (fork family) ──────────────────────────────────────────────────


async def _family(db, actor: str, session_id: UUID) -> tuple[UUID, list[Session]]:
    await subjects(db, session_id, actor)
    top = session_id
    seen = {top}
    while True:
        parent = await db.scalar(select(Session.parent_session_id).where(Session.id == top))
        if parent is None or parent in seen:
            break
        if await db.scalar(select(Session.user_id).where(Session.id == parent)) != actor:
            break
        seen.add(parent)
        top = parent
    # A deleted ancestor keeps the family together; only live conversations are branches.
    root = await db.get(Session, top)
    members = [root] if root is not None and root.deleted_at is None else []
    frontier, visited = [top], {top}
    while frontier:
        rows = (await db.scalars(select(Session).where(
            Session.parent_session_id.in_(frontier), Session.user_id == actor))).all()
        frontier = []
        for row in rows:
            if row.id in visited:
                continue
            visited.add(row.id)
            frontier.append(row.id)
            if row.deleted_at is None:
                members.append(row)
    members.sort(key=lambda row: (row.session_start or datetime.min, str(row.id)))
    return top, members


def _summary(top: UUID, row: Session) -> dict:
    return {"id": str(row.id), "chatId": str(top), "name": row.title or "",
            "parentMessageId": str(row.forked_from_message_id) if row.forked_from_message_id else None,
            "createdAt": _iso(row.session_start)}


def _entries(members: list[Session]) -> list[dict]:
    return [{"chat_id": "", "branch_id": str(row.id), "name": row.title or "",
             "parent_message_id": str(row.forked_from_message_id) if row.forked_from_message_id else None}
            for row in members]


async def list_branches(actor: str, session_id: UUID) -> list[dict]:
    async with await _db() as db:
        top, members = await _family(db, actor, session_id)
        return [_summary(top, row) for row in members]


def _status(result: dict):
    if "status" in result:
        raise EngineError(result["status"], result["error"])


async def rename_branch(actor: str, session_id: UUID, branch_id: UUID, name: Any) -> dict:
    """PATCH /:id/branches/:branchId (whitespace collapsed, 1 to 80 characters)."""
    async with await _db() as db, db.begin():
        top, members = await _family(db, actor, session_id)
        result = archive("rename_branch", {"branches": _entries(members), "id": str(branch_id),
                                           "name": name if isinstance(name, str) else ""})
        _status(result)
        row = next(item for item in members if item.id == branch_id)
        await subjects(db, row.id, actor, write=True)
        row.title = result["name"]
        await db.flush()
        return _summary(top, row)


async def delete_branch(actor: str, session_id: UUID, branch_id: UUID) -> dict:
    """DELETE /:id/branches/:branchId. The branch is its conversation; the last one stays."""
    from ...memory.conversation_repository import ConversationRepository

    async with await _db() as db:
        _, members = await _family(db, actor, session_id)
        _status(archive("delete_branch", {"branches": _entries(members), "id": str(branch_id)}))
        await subjects(db, branch_id, actor, write=True)
    # Soft-deletes the conversation and discards its private character state.
    if not await ConversationRepository().delete_session(str(branch_id), actor_user_id=actor):
        raise EngineError(404, "Branch not found")
    remaining = next(row.id for row in members if row.id != branch_id)
    async with await _db() as db:
        top, rest = await _family(db, actor, remaining)
        branches = [_summary(top, row) for row in rest]
    return {"ok": True, "activeBranchId": branches[0]["id"], "branches": branches}


# ── Export ──────────────────────────────────────────────────────────────────


async def _cards(db, slugs: list[str]) -> list[tuple[Character, str]]:
    from ..character_card_service import _character_to_v2

    out = []
    for slug in slugs:
        character = await db.scalar(select(Character).where(Character.slug == slug))
        if character is None:
            continue
        source = await db.get(CardSource, character.id)
        raw = source.read() if source is not None else ""
        if not raw:
            raw = json.dumps(_character_to_v2(character.to_dict()), ensure_ascii=False)
        out.append((character, raw))
    return out


def _timeline_row(row: Message, group: bool, names: dict[str, str]) -> dict:
    item = {"id": str(row.id), "role": row.role, "content": row.content, "createdAt": _iso(row.created_at),
            "parentId": str(row.parent_message_id) if row.parent_message_id else None,
            "tokenCount": row.token_count or 0, "attachments": []}
    if row.role == "user" and group:
        # sendChatMessage records the persona name only in a multi-character chat.
        item["characterName"] = row.sender_display_name or "User"
    elif row.role == "assistant" and group:
        item["characterName"] = names.get(row.sender_id or "", row.sender_display_name or "")
    return item


async def export_chat(actor: str, session_id: UUID, requested: str | None) -> dict:
    """GET /:id/export/json: the fork family with each branch's active path."""
    from .chat_context import load
    from .lorebooks import _links

    async with await _db() as db:
        top, members = await _family(db, actor, session_id)
        current = next(row for row in members if row.id == session_id)
        slugs = list(current.group_character_names or []) if current.is_group_chat else [current.character_name]
        cards = await _cards(db, [slug for slug in slugs if slug])
        names = {character.slug: character.name for character, _ in cards}
        branches = []
        for row in members:
            rows = [item for item in (await db.scalars(_active(row.id))).all() if accepted(item)]
            branches.append({
                "chat_id": str(top), "branch_id": str(row.id), "config": await load(db, row.id),
                "timeline": [_timeline_row(item, bool(row.is_group_chat), names) for item in rows],
                "name": row.title or "", "created_at": _iso(row.session_start),
                "parent_message_id": str(row.forked_from_message_id) if row.forked_from_message_id else None,
            })
        scene = await db.get(SessionScene, session_id)
        result = archive("export", {
            "chat": {"id": str(top), "title": current.title or "", "created_at": _iso(current.session_start),
                     "character_ids": [str(character.id) for character, _ in cards],
                     "lorebook_ids": await _links(db, session_id), "context_summary": "",
                     "scene_state": {"payload": scene.read(), "updatedAt": _iso(scene.updated_at)}
                     if scene is not None else None},
            "characters": [{"id": str(character.id), "raw": raw} for character, raw in cards],
            "branches": branches, "requested": requested or str(session_id),
            "now": _iso(datetime.utcnow()),
        })
    return result


# ── Compress ────────────────────────────────────────────────────────────────


async def compress(actor: str, session_id: UUID, body: dict, config: Any) -> dict:
    """compressChat: the owner's local summarize route, else the original fallback lines."""
    from . import analysis, chat_context

    async with await _db() as db:
        await subjects(db, session_id, actor)
        chat_context._authorize(session_id, body.get("branchId"))
        saved = await chat_context.load(db, session_id)
        timeline = [chat_context._row(row) for row in await chat_context._timeline(db, session_id)]
    try:
        route = analysis.analysis_route(config)
    except EngineError:
        route = None
    if route is None or not timeline:
        result = archive("compress_fallback", {"chat_id": str(session_id), "branch_id": str(session_id),
                                               "timeline": timeline, "config": saved,
                                               "limit": COMPRESS_FALLBACK_MESSAGES})
        summary = result["summary"]
    else:
        excluded = set(saved.get("excludedMessageIds") or [])
        prompt = "\n\n".join(f"[{row['role']}]: {row['content']}" for row in timeline if row["id"] not in excluded)
        try:
            summary = str(await analysis.infer_selected(config, route, prompt, owner=actor, system=COMPRESS_SYSTEM,
                                                        max_tokens=COMPRESS_MAX_TOKENS) or "")
        except Exception:
            return {"summary": ""}
        if not summary.strip():
            return {"summary": summary}
    await chat_context.configure(actor, session_id, {"branchId": body.get("branchId"), "config": {"summary": summary}})
    return {"summary": summary}


# ── Scene state ─────────────────────────────────────────────────────────────


async def init_scene(actor: str, session_id: UUID) -> dict | None:
    """chats.ts POST /: readCharacterSceneDefaults of the first character's card."""
    async with await _db() as db, db.begin():
        room = (await db.execute(select(Session.character_name, Session.is_group_chat, Session.group_character_names)
                                 .where(Session.id == session_id, Session.user_id == actor,
                                        Session.deleted_at.is_(None)))).first()
        if room is None or await db.get(SessionScene, session_id) is not None:
            return None
        names = (room.group_character_names or []) if room.is_group_chat else [room.character_name]
        character = await db.scalar(select(Character.id).where(Character.slug == names[0])) if names else None
        source = await db.get(CardSource, character) if character else None
        scene = archive("scene_defaults", {"raw": source.read(), "chat_id": str(session_id)}) if source else None
        if not scene:
            return None
        row = SessionScene(session_id=session_id, owner_id=actor)
        row.payload = encrypt_json_value({"scene": scene}, aad=row.key)
        row.updated_at = utc_now()
        db.add(row)
        return scene


async def scene_of(db, owner: str, session_id: UUID) -> dict | None:
    row = await db.get(SessionScene, session_id)
    return row.read() if row is not None and row.owner_id == owner else None


async def put_scene(actor: str, session_id: UUID, scene: dict) -> dict:
    """rp.ts POST /scene-state: the owner replaces the conversation's scene state."""
    async with await _db() as db, db.begin():
        await subjects(db, session_id, actor, write=True)
        row = await db.get(SessionScene, session_id)
        if row is None:
            row = SessionScene(session_id=session_id, owner_id=actor)
            db.add(row)
        elif row.owner_id != actor:
            raise EngineError(404, "場面の状態がありません。")
        row.payload = encrypt_json_value({"scene": scene}, aad=row.key)
        row.updated_at = utc_now()
    return scene


async def get_scene(actor: str, session_id: UUID) -> dict:
    async with await _db() as db:
        await subjects(db, session_id, actor)
        scene = await scene_of(db, actor, session_id)
    if scene is None:
        raise EngineError(404, "場面の状態がありません。")
    return scene


# ── Character library ───────────────────────────────────────────────────────


async def remember_card(owner: str, character_id: UUID, raw: str) -> None:
    async with await _db() as db, db.begin():
        row = await db.get(CardSource, character_id)
        if row is None:
            row = CardSource(character_id=character_id, owner_id=owner)
            db.add(row)
        row.write(raw)


async def ordered(owner: str, characters: list[dict]) -> list[dict]:
    """ORDER BY sort_order: unordered (new) characters first, newest first."""
    async with await _db() as db:
        rows = (await db.execute(select(LibraryOrder.character_id, LibraryOrder.position)
                                 .where(LibraryOrder.owner_id == owner))).all()
    position = {str(row.character_id): row.position for row in rows}

    def key(item):
        placed = position.get(str(item.get("id")))
        created = str(item.get("created_at") or "")
        return (placed is not None, placed or 0, not created, _invert(created), str(item.get("id")))

    return sorted(characters, key=key)


def _invert(text: str) -> str:
    # Descending creation time inside the ascending sort key.
    return "".join(chr(0x10FFFF - ord(ch)) for ch in text)


async def reorder(owner: str, ids: Any, characters: list[dict]) -> list[dict]:
    """PATCH /reorder: every character exactly once."""
    values = [str(value or "").strip() for value in ids] if isinstance(ids, list) else []
    values = [value for value in values if value]
    if not values or len(values) > 10000 or len(set(values)) != len(values):
        raise EngineError(400, "characterIds must be a non-empty list of unique character IDs")
    existing = {str(item["id"]) for item in characters}
    if len(values) != len(existing) or any(value not in existing for value in values):
        raise EngineError(400, "characterIds must contain every character exactly once")
    async with await _db() as db, db.begin():
        await db.execute(delete(LibraryOrder).where(LibraryOrder.owner_id == owner))
        for index, value in enumerate(values):
            db.add(LibraryOrder(owner_id=owner, character_id=UUID(value), position=index + 1))
    return await ordered(owner, characters)


_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_CARD_FIELDS = ("name", "description", "personality_summary", "first_message", "example_messages",
                "scenario", "system_prompt", "alternate_greetings")


def valid_replacement(value: Any) -> bool:
    return (isinstance(value, dict) and isinstance(value.get("id"), str) and bool(value["id"])
            and isinstance(value.get("sha256"), str) and bool(_SHA256.fullmatch(value["sha256"])))


async def upgrade_card(owner: str, replacement: dict, raw: str, card: dict) -> dict | None:
    """replaceIfUnchanged: update in place only an unedited card imported from the same bytes.

    The character's ID, avatar, order and chat references stay. Its linked book is
    replaced only while it still equals the previous card's book.
    """
    from ..character_card_service import _v2_to_character_data
    from .lorebooks import default_book, normalize, parse_card_book

    try:
        character_id = UUID(replacement["id"])
    except ValueError:
        return None
    async with await _db() as db, db.begin():
        character = await db.get(Character, character_id, with_for_update=True)
        source = await db.get(CardSource, character_id, with_for_update=True)
        if character is None:
            raise EngineError(404, "Character not found")
        previous = source.read() if source is not None else ""
        if not previous or hashlib.sha256(previous.encode("utf-8")).hexdigest() != replacement["sha256"]:
            return character.to_dict()
        old = json.loads(previous)
        before = _v2_to_character_data(old)
        if any((getattr(character, key) or ("" if key != "alternate_greetings" else [])) != before.get(key)
               for key in _CARD_FIELDS):
            return character.to_dict()  # Edited after the import: the card JSON no longer matches.
        after = _v2_to_character_data(card)
        for key in _CARD_FIELDS:
            setattr(character, key, after.get(key))
        source.write(raw)
        book = await default_book(db, owner, character_id)
        old_book = parse_card_book(old.get("data", old)) if isinstance(old, dict) else None
        new_book = parse_card_book(card.get("data", card))
        if book is not None and old_book and new_book and (
                book.name, book.description or "", book.read_entries()) == (
                old_book["name"], old_book["description"], normalize(old_book["entries"])):
            book.name = new_book["name"][:200]
            book.description = new_book["description"]
            book.write_entries(normalize(new_book["entries"]))
            book.updated_at = utc_now()
        await db.flush()
        return {**character.to_dict(), "lorebook_id": str(book.id) if book is not None else None}
