"""Vellium 49be0c0 LoreBooks (server/routes/lorebooks.ts, chats.lorebook_ids).

A book belongs to one owner. Its entries are encrypted and normalized by the
native port of server/domain/lorebooks.ts on every write and read. A card import
creates the importer's book with ``source_character_id`` (Vellium's
characters.lorebook_id): the oldest such book of an owner is that character's
default. A conversation keeps an ordered book list shared by all speakers; only
the conversation owner's own books can be attached or used for a reply.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, Uuid, delete, select

from ...memory.database import get_db_session
from ...memory.models import Base
from ...memory.models import ConversationSession as Session
from ...models.ecc_models import Character
from ...native_engine import native
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import utc_now
from .store import EngineError, encoded, subjects

_UNSET: Any = object()


class Lorebook(Base):
    __tablename__ = "character_lorebooks"

    id = Column(Uuid, primary_key=True)
    owner_id = Column(String(128), nullable=False)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    entries = Column(Text, nullable=False)
    source_character_id = Column(Uuid, ForeignKey("characters.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_lorebook/{self.owner_id}/{self.id}"

    def read_entries(self) -> list[dict]:
        try:
            stored = decrypt_json_value_if_needed(self.entries, aad=self.key)
        except Exception:
            return []  # Vellium rowToJson: a malformed payload reads as no entries.
        return normalize(stored.get("entries") if isinstance(stored, dict) else [])

    def write_entries(self, entries: list[dict]):
        # Wrap the list: field_crypto leaves an empty list or object unencrypted.
        self.entries = encrypt_json_value({"entries": entries}, aad=self.key)


class SessionLorebook(Base):
    __tablename__ = "character_session_lorebooks"

    session_id = Column(Uuid, ForeignKey("conversation_sessions.id", ondelete="CASCADE"), primary_key=True)
    lorebook_id = Column(Uuid, ForeignKey("character_lorebooks.id", ondelete="CASCADE"), primary_key=True)
    position = Column(Integer, nullable=False)


def _native(op: str, value: Any) -> Any:
    result = native().vellium_lorebook(op, encoded(value))
    return None if result is None else json.loads(result)


def normalize(entries: Any) -> list[dict]:
    """normalizeLoreBookEntries: arrays and SillyTavern dictionaries alike."""
    return _native("normalize", entries if entries is not None else [])


def parse_card_book(card_data: dict) -> dict | None:
    """parseCharacterLoreBook of a card's ``data`` (None without a usable entry)."""
    return _native("card", card_data) if isinstance(card_data, dict) else None


def as_json(row: Lorebook) -> dict:
    return {
        "id": str(row.id), "name": row.name, "description": row.description or "",
        "entries": row.read_entries(),
        "source_character_id": str(row.source_character_id) if row.source_character_id else None,
        "created_at": row.created_at.isoformat() + "Z", "updated_at": row.updated_at.isoformat() + "Z",
    }


def normalize_id_list(values: Any) -> list[str]:
    """normalizeLorebookIdList: trimmed, non-empty, first occurrence wins."""
    out: list[str] = []
    for value in values if isinstance(values, list) else []:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return out


async def _owned(db, owner: str, book_id: UUID | str, *, lock: bool = False) -> Lorebook:
    try:
        book_id = UUID(str(book_id))
    except ValueError:
        raise EngineError(404, "LoreBook が見つかりません。") from None
    query = select(Lorebook).where(Lorebook.id == book_id, Lorebook.owner_id == owner)
    row = (await db.execute(query.with_for_update() if lock else query)).scalar_one_or_none()
    if row is None:
        raise EngineError(404, "LoreBook が見つかりません。")
    return row


async def _character(db, character_id: UUID | str | None) -> UUID | None:
    if character_id is None:
        return None
    try:
        character_id = UUID(str(character_id))
    except ValueError:
        raise EngineError(422, "元のキャラクターが見つかりません。") from None
    if await db.scalar(select(Character.id).where(Character.id == character_id)) is None:
        raise EngineError(422, "元のキャラクターが見つかりません。")
    return character_id


def _new(owner: str, name: str, description: str, entries: Any, source: UUID | None) -> Lorebook:
    now = utc_now()
    row = Lorebook(id=uuid4(), owner_id=owner, name=name[:200], description=description,
                   source_character_id=source, created_at=now, updated_at=now)
    row.write_entries(normalize(entries))
    return row


async def list_books(owner: str) -> list[dict]:
    async with await get_db_session() as db:
        rows = (await db.execute(select(Lorebook).where(Lorebook.owner_id == owner).order_by(
            Lorebook.updated_at.desc(), Lorebook.created_at.desc(), Lorebook.id))).scalars().all()
        return [as_json(row) for row in rows]


async def get_book(owner: str, book_id: UUID) -> dict:
    async with await get_db_session() as db:
        return as_json(await _owned(db, owner, book_id))


async def create_book(owner: str, *, name: str = "", description: str = "", entries: Any = None,
                      source_character_id: UUID | None = None) -> dict:
    async with await get_db_session() as db, db.begin():
        source = await _character(db, source_character_id)
        row = _new(owner, name.strip() or "New LoreBook", description.strip(), entries, source)
        db.add(row)
        await db.flush()
        return as_json(row)


async def update_book(owner: str, book_id: UUID, *, name: Any = _UNSET, description: Any = _UNSET,
                      entries: Any = _UNSET, source_character_id: Any = _UNSET) -> dict:
    """PUT /:id. Omitted fields keep their value; a blank name keeps the old one."""
    async with await get_db_session() as db, db.begin():
        row = await _owned(db, owner, book_id, lock=True)
        if isinstance(name, str) and name.strip():
            row.name = name.strip()[:200]
        if isinstance(description, str):
            row.description = description.strip()
        if entries is not _UNSET:
            row.write_entries(normalize(entries))
        if source_character_id is not _UNSET:
            row.source_character_id = await _character(db, source_character_id)
        row.updated_at = utc_now()
        await db.flush()
        return as_json(row)


async def delete_book(owner: str, book_id: UUID) -> None:
    """Also detaches the book from every conversation (the FK cascade, made explicit)."""
    async with await get_db_session() as db, db.begin():
        row = await _owned(db, owner, book_id, lock=True)
        await db.execute(delete(SessionLorebook).where(SessionLorebook.lorebook_id == row.id))
        await db.delete(row)


async def import_world_info(owner: str, data: Any) -> dict:
    parsed = _native("world_info", data) if isinstance(data, dict) else None
    if not parsed:
        raise EngineError(400, "SillyTavern の World Info として読み込めません。")
    async with await get_db_session() as db, db.begin():
        row = _new(owner, parsed["name"], parsed["description"], parsed["entries"], None)
        db.add(row)
        await db.flush()
        return as_json(row)


async def export_world_info(owner: str, book_id: UUID) -> tuple[str, dict]:
    book = await get_book(owner, book_id)
    return book["name"], _native("export_world_info", book)


async def create_from_card(owner: str, character_id: UUID, card_data: dict) -> dict | None:
    """Card import: the card's character_book becomes the importer's default book."""
    parsed = parse_card_book(card_data)
    if not parsed:
        return None
    async with await get_db_session() as db, db.begin():
        row = _new(owner, parsed["name"], parsed["description"], parsed["entries"], character_id)
        db.add(row)
        await db.flush()
        return as_json(row)


async def default_book(db, owner: str, character_id: UUID) -> Lorebook | None:
    return (await db.execute(select(Lorebook).where(
        Lorebook.owner_id == owner, Lorebook.source_character_id == character_id,
    ).order_by(Lorebook.created_at, Lorebook.id).limit(1))).scalar_one_or_none()


async def card_book(owner: str, character_id: UUID) -> dict | None:
    """The owner's default book in Character Card V2 ``character_book`` form."""
    async with await get_db_session() as db:
        row = await default_book(db, owner, character_id)
        return _native("export_card", as_json(row)) if row is not None else None


async def _links(db, session_id: UUID) -> list[str]:
    rows = await db.execute(select(SessionLorebook.lorebook_id).where(
        SessionLorebook.session_id == session_id).order_by(SessionLorebook.position))
    return [str(book) for book in rows.scalars()]


async def session_books(owner: str, session_id: UUID) -> dict:
    async with await get_db_session() as db:
        await subjects(db, session_id, owner)
        return {"lorebook_ids": await _links(db, session_id)}


async def set_session_books(owner: str, session_id: UUID, lorebook_ids: list[str]) -> dict:
    """PATCH /chats/:id/lorebook. Only the owner's own books can be attached."""
    ids = normalize_id_list(lorebook_ids)
    async with await get_db_session() as db, db.begin():
        await subjects(db, session_id, owner, write=True)
        books = [(await _owned(db, owner, value)).id for value in ids]
        await db.execute(delete(SessionLorebook).where(SessionLorebook.session_id == session_id))
        for position, book in enumerate(books):
            db.add(SessionLorebook(session_id=session_id, lorebook_id=book, position=position))
        await db.flush()
        return {"lorebook_ids": [str(book) for book in books]}


async def attach_default(owner: str, session_id: UUID) -> list[str]:
    """New chat without explicit books: the first character's default book (chats.ts POST /)."""
    async with await get_db_session() as db, db.begin():
        room = (await db.execute(select(
            Session.character_name, Session.is_group_chat, Session.group_character_names,
        ).where(Session.id == session_id, Session.user_id == owner, Session.deleted_at.is_(None)))).first()
        if room is None or await _links(db, session_id):
            return []
        names = (room.group_character_names or []) if room.is_group_chat else [room.character_name]
        first = names[0] if names else None
        character = await db.scalar(select(Character.id).where(Character.slug == first)) if first else None
        book = await default_book(db, owner, character) if character else None
        if book is None:
            return []
        db.add(SessionLorebook(session_id=session_id, lorebook_id=book.id, position=0))
        return [str(book.id)]


async def turn_entries(db, owner: str, session_id: UUID) -> list[dict]:
    """getLorebookEntries: the chat's books in order, restricted to the conversation owner."""
    rows = (await db.execute(select(Lorebook).join(
        SessionLorebook, SessionLorebook.lorebook_id == Lorebook.id,
    ).where(SessionLorebook.session_id == session_id, Lorebook.owner_id == owner)
        .order_by(SessionLorebook.position))).scalars().all()
    return [entry for row in rows for entry in row.read_entries()]


async def discard_session(db, session_id: UUID) -> None:
    await db.execute(delete(SessionLorebook).where(SessionLorebook.session_id == session_id))
