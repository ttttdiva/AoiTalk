"""Vellium 49be0c0 user personas (db/schema.ts user_personas, routes/personas.ts).

A persona is the owner's own character in roleplay: its name replaces {{user}} and its
description, personality and scenario follow the mode's prompt as "[User Persona]"
(buildChatContext appendPersonaInstruction). The original keeps the active persona in
the client and sends it with each request; AoiTalk stores one selection per
conversation and otherwise uses the owner's default persona, so every client and the
preview resolve the same persona on the server. Payloads are encrypted per owner.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text, Uuid, select

from ...memory.models import Base
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import utc_now
from .store import EngineError, subjects

FIELDS = ("name", "description", "personality", "scenario")


class Persona(Base):
    __tablename__ = "character_user_personas"

    id = Column(Uuid, primary_key=True)
    owner_id = Column(String(128), nullable=False)
    payload = Column(Text, nullable=False)
    is_default = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_user_persona/{self.owner_id}/{self.id}"

    def read(self) -> dict:
        value = decrypt_json_value_if_needed(self.payload, aad=self.key)
        fields = value if isinstance(value, dict) else {}
        return {key: str(fields.get(key) or "") for key in FIELDS}

    def write(self, fields: dict) -> None:
        self.payload = encrypt_json_value({key: fields[key] for key in FIELDS}, aad=self.key)
        self.updated_at = utc_now()

    def view(self) -> dict:
        return {"id": str(self.id), **self.read(), "isDefault": bool(self.is_default),
                "createdAt": self.created_at.isoformat() + "Z"}


class SessionPersona(Base):
    __tablename__ = "character_session_personas"

    session_id = Column(Uuid, ForeignKey("conversation_sessions.id", ondelete="CASCADE"), primary_key=True)
    owner_id = Column(String(128), nullable=False)
    persona_id = Column(Uuid, ForeignKey("character_user_personas.id", ondelete="CASCADE"), nullable=False)


class PersonaInput(BaseModel):
    """routes/personas.ts: a name is required; the other fields default to empty."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    description: str = Field(default="", max_length=4000)
    personality: str = Field(default="", max_length=4000)
    scenario: str = Field(default="", max_length=4000)
    isDefault: bool = Field(default=False, strict=True)


class PersonaChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    personaId: UUID | None = None


async def _db():
    from . import service

    return await service.get_db_session()


async def _clear_default(db, owner: str, keep: UUID) -> None:
    for row in (await db.scalars(select(Persona).where(Persona.owner_id == owner, Persona.is_default.is_(True)))):
        if row.id != keep:
            row.is_default = False


async def listing(owner: str) -> list[dict]:
    async with await _db() as db:
        rows = (await db.scalars(select(Persona).where(Persona.owner_id == owner)
                                 .order_by(Persona.created_at, Persona.id))).all()
        return [row.view() for row in rows]


async def create(owner: str, body: PersonaInput) -> dict:
    async with await _db() as db, db.begin():
        now = utc_now()
        row = Persona(id=uuid4(), owner_id=owner, is_default=body.isDefault, created_at=now)
        row.write({**body.model_dump(), "name": body.name.strip()})
        db.add(row)
        await db.flush()
        if body.isDefault:
            await _clear_default(db, owner, row.id)
        return row.view()


async def _owned(db, owner: str, persona_id: UUID, *, lock: bool = False) -> Persona:
    query = select(Persona).where(Persona.id == persona_id, Persona.owner_id == owner)
    row = (await db.scalars(query.with_for_update() if lock else query)).first()
    if row is None:
        raise EngineError(404, "ペルソナが見つかりません。")
    return row


async def update(owner: str, persona_id: UUID, body: PersonaInput) -> dict:
    async with await _db() as db, db.begin():
        row = await _owned(db, owner, persona_id, lock=True)
        row.write({**body.model_dump(), "name": body.name.strip()})
        row.is_default = body.isDefault
        if body.isDefault:
            await _clear_default(db, owner, row.id)
        return row.view()


async def delete(owner: str, persona_id: UUID) -> None:
    async with await _db() as db, db.begin():
        row = await _owned(db, owner, persona_id, lock=True)
        # Explicit, independent of the database enforcing the FK cascade.
        await db.execute(SessionPersona.__table__.delete().where(SessionPersona.persona_id == row.id))
        await db.delete(row)


async def selection(owner: str, session_id: UUID) -> dict:
    async with await _db() as db:
        await subjects(db, session_id, owner)
        row = await db.get(SessionPersona, session_id)
        chosen = row.persona_id if row is not None and row.owner_id == owner else None
        active = await resolve(db, owner, session_id)
        return {"personaId": str(chosen) if chosen else None, "active": active}


async def choose(owner: str, session_id: UUID, choice: PersonaChoice) -> dict:
    async with await _db() as db, db.begin():
        await subjects(db, session_id, owner, write=True)
        row = await db.get(SessionPersona, session_id, with_for_update=True)
        if choice.personaId is None:
            if row is not None:
                await db.delete(row)
        else:
            await _owned(db, owner, choice.personaId)
            if row is None:
                db.add(SessionPersona(session_id=session_id, owner_id=owner, persona_id=choice.personaId))
            else:
                row.owner_id, row.persona_id = owner, choice.personaId
    return await selection(owner, session_id)


async def resolve(db, owner: str, session_id: UUID) -> dict | None:
    """The conversation's persona, else the owner's default, else none (the original's User)."""
    row = await db.get(SessionPersona, session_id)
    persona = None
    if row is not None and row.owner_id == owner:
        persona = (await db.scalars(select(Persona).where(
            Persona.id == row.persona_id, Persona.owner_id == owner))).first()
    if persona is None:
        persona = (await db.scalars(select(Persona).where(
            Persona.owner_id == owner, Persona.is_default.is_(True)).order_by(Persona.created_at))).first()
    return {"id": str(persona.id), **persona.read()} if persona is not None else None


async def discard_session(db, session_id: UUID) -> None:
    await db.execute(SessionPersona.__table__.delete().where(SessionPersona.session_id == session_id))
