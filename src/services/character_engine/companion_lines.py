"""正面の台詞の在庫。所有者とキャラクターごとに、出どころ・使った回数・今使うかを持つ。

最初から入れておく台詞は resources/companion-front/lines.json が正本で、一覧を読むたびに足りない物だけを足す。
消した台詞は行を残し、同じ言葉を二度と入れない。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid, delete, select, text as sql

from ...memory.database import get_db_session
from ...memory.models import Base
from ...models.ecc_models import Character
from . import companion_words as words
from .companion_words import Candidate, Scene, text_key
from .models import utc_now
from .store import EngineError

ACTIVE, OFF, DELETED = "active", "off", "deleted"
#: この日数使っていなければ「新しい」と数える。
FRESH_DAYS = 14
_FRESH_ENOUGH = 4
#: 一場面で同時に使う、作った台詞の数。超えたら多く使った古い物から外す。
MAX_GENERATED = 24
#: 一場面に残す、外した行の数。
MAX_REMOVED = 150
#: 部屋をこの日数開いていない人の分は作らない。
SEEN_DAYS = 7


class CompanionLine(Base):
    __tablename__ = "companion_lines"

    id = Column(Uuid, primary_key=True, default=uuid4)
    owner_id = Column(String(128), nullable=False)
    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), nullable=False)
    scene = Column(String(64), nullable=False)
    text = Column(String(200), nullable=False)
    #: 記号や長音の違いをならした形。重複の照合に使う。
    text_key = Column(String(200), nullable=False)
    face = Column(String(16), nullable=False)
    motion = Column(String(16), nullable=False)
    #: seed、generated、user
    origin = Column(String(16), nullable=False)
    #: active、off、deleted。deleted は同じ言葉を戻さないために残す。
    state = Column(String(16), nullable=False, default=ACTIVE, server_default=sql("'active'"))
    model = Column(String(200), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utc_now)
    used_at = Column(DateTime, nullable=True)
    used_count = Column(Integer, nullable=False, default=0, server_default=sql("0"))

    __table_args__ = (
        UniqueConstraint("owner_id", "character_id", "text_key", name="uq_companion_lines_text"),
        Index("ix_companion_lines_scene", "owner_id", "character_id", "scene"),
    )


class CompanionSettings(Base):
    __tablename__ = "companion_settings"

    owner_id = Column(String(128), primary_key=True)
    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True)
    #: 台詞を自動で増やすか。
    generate = Column(Boolean, nullable=False, default=True, server_default=sql("true"))
    #: この人が最後に部屋を開いていた時刻。どの端末でも同じ行に書く。
    last_seen_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utc_now)


@dataclass(frozen=True)
class Person:
    """設定のうち、台詞作りと読み上げに要る物。"""

    id: UUID
    slug: str
    name: str
    system_prompt: str
    personality_summary: str
    description: str
    example_messages: str

    def card(self) -> dict[str, str]:
        return {"name": self.name, "system_prompt": self.system_prompt, "personality_summary": self.personality_summary,
                "description": self.description, "example_messages": self.example_messages}


async def person(db: Any, *, slug: str | None = None, ident: UUID | None = None) -> Person:
    columns = (Character.id, Character.slug, Character.name, Character.system_prompt, Character.personality_summary,
               Character.description, Character.example_messages)
    row = (await db.execute(select(*columns).where(
        Character.slug == slug if ident is None else Character.id == ident, Character.is_enabled.is_(True)))).first()
    if row is None:
        raise EngineError(404, "キャラクターが見つかりません。")
    return Person(row[0], *(value or "" for value in row[1:]))


def _of(owner: str, character_id: UUID) -> tuple[Any, Any]:
    return CompanionLine.owner_id == owner, CompanionLine.character_id == character_id


async def rows_of(db: Any, owner: str, character_id: UUID) -> list[CompanionLine]:
    return list(await db.scalars(select(CompanionLine).where(*_of(owner, character_id)).order_by(
        CompanionLine.created_at, CompanionLine.id)))


#: 同じ人の同じキャラクターの行を足す処理は、一つずつ行う。
_ADDING: dict[tuple[str, UUID], asyncio.Lock] = {}


def adding(owner: str, character_id: UUID) -> asyncio.Lock:
    return _ADDING.setdefault((owner, character_id), asyncio.Lock())


def _new(owner: str, character_id: UUID, scene: str, said: str, face: str, motion: str, origin: str, **more: Any) -> CompanionLine:
    return CompanionLine(id=uuid4(), owner_id=owner, character_id=character_id, scene=scene, text=said, text_key=text_key(said),
                         face=face, motion=motion, origin=origin, created_at=utc_now(), used_count=0, **{"state": ACTIVE, **more})


async def stocked(owner: str, who: Person) -> list[CompanionLine]:
    """この人の全部の行。最初からある台詞の足りない分を足してから返す。"""
    async with adding(owner, who.id), await get_db_session() as db, db.begin():
        rows = await rows_of(db, owner, who.id)
        known = {row.text_key for row in rows}
        for scene in words.scenes().values():
            for said, face, motion in scene.seeds:
                if (key := text_key(said)) not in known:
                    known.add(key)
                    rows.append(_new(owner, who.id, scene.key, said, face, motion, "seed"))
                    db.add(rows[-1])
        return rows


async def settings_of(db: Any, owner: str, character_id: UUID, *, lock: bool = False) -> CompanionSettings:
    found = await db.get(CompanionSettings, (owner, character_id), with_for_update=lock)
    if found is None:
        found = CompanionSettings(owner_id=owner, character_id=character_id, generate=True, updated_at=utc_now())
        if lock:
            db.add(found)
    return found


def fresh(row: CompanionLine, now: datetime) -> bool:
    return row.used_at is None or row.used_at < now - timedelta(days=FRESH_DAYS)


def counts(rows: Iterable[CompanionLine], now: datetime) -> dict[str, tuple[int, int]]:
    """場面ごとの、使える台詞の数と、そのうち新しい物の数。"""
    active, unused = Counter(), Counter()
    for row in rows:
        if row.state == ACTIVE:
            active[row.scene] += 1
            unused[row.scene] += fresh(row, now)
    return {scene: (count, unused[scene]) for scene, count in active.items()}


def low(rows: Sequence[CompanionLine], scenes: Mapping[str, Scene], now: datetime) -> list[Scene]:
    """台詞が足りない場面。新しい台詞の少ない順。"""
    have = counts(rows, now)
    short = [scene for scene in scenes.values() if not scene.fixed
             and (have.get(scene.key, (0, 0))[0] < scene.stock or have.get(scene.key, (0, 0))[1] < _FRESH_ENOUGH)]
    return sorted(short, key=lambda scene: have.get(scene.key, (0, 0))[1])


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def view(row: CompanionLine, voiced: bool) -> dict[str, Any]:
    return {"id": str(row.id), "scene": row.scene, "text": row.text, "face": row.face, "motion": row.motion, "origin": row.origin,
            "state": row.state, "used_count": row.used_count, "used_at": _iso(row.used_at), "voiced": voiced}


def _checked(said: str, scene_key: str) -> tuple[str, Scene]:
    """所有者が書いた台詞。言葉づかいは本人の自由で、画面が読めない物だけを断る。"""
    scene, said = words.scenes().get(scene_key), " ".join(said.split())
    if scene is None:
        raise EngineError(404, "場面が見つかりません。")
    if not text_key(said):
        raise EngineError(422, "台詞を入れてください。")
    names = set(words._SLOT.findall(said))
    if names - set(scene.slots) or "{" in words._SLOT.sub("", said) or "}" in words._SLOT.sub("", said):
        usable = "、".join("{" + slot + "}" for slot in scene.slots)
        raise EngineError(422, f"この場面で使える印は {usable} です。" if usable else "この場面では { } の印を使えません。")
    return said, scene


async def _same(db: Any, owner: str, character_id: UUID, key: str) -> CompanionLine | None:
    return await db.scalar(select(CompanionLine).where(*_of(owner, character_id), CompanionLine.text_key == key))


async def add(owner: str, who: Person, scene_key: str, said: str, face: str | None, motion: str | None) -> CompanionLine:
    said, scene = _checked(said, scene_key)
    async with adding(owner, who.id), await get_db_session() as db, db.begin():
        same = await _same(db, owner, who.id, text_key(said))
        if same is not None and same.state != DELETED:
            raise EngineError(409, "同じ台詞があります。")
        if same is not None:
            await db.delete(same)
            await db.flush()
        row = _new(owner, who.id, scene.key, said, face or scene.face, motion or scene.motion, "user")
        db.add(row)
        return row


async def owned(db: Any, owner: str, line_id: UUID) -> CompanionLine:
    row = await db.scalar(select(CompanionLine).where(CompanionLine.id == line_id, CompanionLine.owner_id == owner,
                                                      CompanionLine.state != DELETED))
    if row is None:
        raise EngineError(404, "台詞が見つかりません。")
    return row


async def change(owner: str, line_id: UUID, *, said: str | None = None, face: str | None = None, motion: str | None = None,
                 state: str | None = None) -> CompanionLine:
    async with await get_db_session() as db:
        character_id = (await owned(db, owner, line_id)).character_id
    async with adding(owner, character_id), await get_db_session() as db, db.begin():
        row = await owned(db, owner, line_id)
        if said is not None:
            said, _scene = _checked(said, row.scene)
            if said != row.text:
                key = text_key(said)
                if key != row.text_key:
                    same = await _same(db, owner, character_id, key)
                    if same is not None and same.state != DELETED:
                        raise EngineError(409, "同じ台詞があります。")
                    if same is not None:
                        await db.delete(same)
                    # 直す前の言葉は残さない。印だけ残し、最初の台詞や自動の追加で戻らないようにする。
                    before = _new(owner, character_id, row.scene, row.text, row.face, row.motion, row.origin, state=DELETED)
                    row.text_key = key
                    await db.flush()
                    db.add(before)
                row.text, row.origin = said, "user"
        row.face, row.motion, row.state = face or row.face, motion or row.motion, state or row.state
        return row


async def remove(owner: str, line_id: UUID) -> None:
    async with await get_db_session() as db, db.begin():
        (await owned(db, owner, line_id)).state = DELETED


async def used(owner: str, who: Person, ids: Iterable[UUID]) -> None:
    async with await get_db_session() as db, db.begin():
        for row in await db.scalars(select(CompanionLine).where(*_of(owner, who.id), CompanionLine.id.in_(list(ids)))
                                    .with_for_update()):
            row.used_at, row.used_count = utc_now(), row.used_count + 1


async def configure(owner: str, who: Person, *, generate: bool) -> None:
    async with await get_db_session() as db, db.begin():
        found = await settings_of(db, owner, who.id, lock=True)
        found.generate, found.updated_at = generate, utc_now()


async def seen(owner: str, who: Person) -> None:
    async with adding(owner, who.id), await get_db_session() as db, db.begin():
        (await settings_of(db, owner, who.id, lock=True)).last_seen_at = utc_now()


async def keep(owner: str, who: Person, scene: Scene, candidates: Iterable[Candidate], model: str) -> int:
    """作った台詞を選り分けて足す。増えすぎた分は外す。足した数を返す。"""
    async with adding(owner, who.id), await get_db_session() as db, db.begin():
        rows = await rows_of(db, owner, who.id)
        here = [row for row in rows if row.scene == scene.key]
        added = [_new(owner, who.id, scene.key, item.text, item.face or scene.face, scene.motion, "generated", model=model[:200])
                 for item in words.choose(candidates, scene, words.Persona.read(who.system_prompt),
                                          own=[row.text_key for row in here],
                                          others=[row.text_key for row in rows if row.scene != scene.key],
                                          active=[row.text for row in here if row.state == ACTIVE])]
        db.add_all(added)
        made = [row for row in (*here, *added) if row.origin == "generated" and row.state == ACTIVE]
        for row in sorted(made, key=lambda row: (-row.used_count, row.created_at))[:max(0, len(made) - MAX_GENERATED)]:
            row.state = DELETED
        await db.flush()
        # 最初からある台詞の印は消さない。消すと、また足してしまう。
        gone = [row for row in here if row.origin == "generated" and row.state == DELETED]
        if len(gone) > MAX_REMOVED:
            await db.execute(delete(CompanionLine).where(CompanionLine.id.in_([row.id for row in gone[:len(gone) - MAX_REMOVED]])))
        return len(added)
