"""One durable claim per occasion. Empty receipts are retained for deduplication only."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import inspect
import json
from typing import Any
import uuid

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.exc import IntegrityError

from src.api.schemas import chats as shapes
from src.memory.models import DayEffect, DayEntry

from . import shape, store

LEASE = timedelta(minutes=30)


async def session(server: Any) -> Any:
    value = server._db_manager.get_session()
    return await value if inspect.isawaitable(value) else value


async def begin(db: Any, owner: Any, key: str, kind: str) -> DayEntry | None:
    now = datetime.utcnow()
    where = select(DayEntry).where(DayEntry.owner_id == owner, DayEntry.key == key).with_for_update()
    row = await db.scalar(where)
    if row is None:
        try:
            async with db.begin_nested():
                row = DayEntry(owner_id=owner, key=key, kind=kind, at=now, text="")
                db.add(row)
                await db.flush()
            return row
        except IntegrityError:
            row = await db.scalar(where.execution_options(populate_existing=True))
            if row is None:
                raise
    if row.state != "doing" or row.at > now - LEASE:
        return None
    row.at = now
    return row


def _ref(effect):
    return shapes.DiaryRef(kind=effect.target, id=effect.target_id, label=effect.label)


def _view(row, effects=(), *, can_undo=False):
    return shapes.DiaryEntry(
        id=str(row.id), at=row.at.isoformat() + "Z", kind=row.kind, state=row.state,
        text=row.text, refs=row.refs or [], error=shape.problem(row.error),
        can_undo=row.state in ("done", "failed") and (can_undo or any(not e.undo_state for e in effects)),
        effects=[shapes.DiaryEffect(label=e.label, before=e.before, after=e.after, ref=_ref(e),
                                    changed_since=e.undo_state == "changed_since") for e in effects])


async def _effects(db, ident):
    return (await db.scalars(select(DayEffect).where(DayEffect.entry_id == ident)
                             .order_by(DayEffect.target, DayEffect.target_id))).all()


async def publish(server, owner, view):
    await store.publish(server, owner, shapes.event("chat.diary", entry=view))


async def complete(db, row, text, refs=(), error=None):
    changes = await _effects(db, row.id)
    row.refs = list(refs) or [_ref(e).model_dump() for e in changes]
    row.state = "failed" if error else "done"
    row.ended_at, row.error = datetime.utcnow(), error
    row.text = " ".join(text.split())
    return _view(row, can_undo=any(not e.undo_state for e in changes))


async def finish(server: Any, entry_id: Any, text: str, *, refs: Sequence[dict[str, Any]] = (),
                 effects: Sequence[dict[str, Any]] = (), error: str | None = None) -> None:
    async with await session(server) as db:
        row = await db.get(DayEntry, entry_id, with_for_update=True)
        if row is None or row.state != "doing":
            return
        owner = row.owner_id
        for effect in effects:
            values = dict(effect)
            for field in ("before", "after"):
                if values.get(field) is not None and not isinstance(values[field], str):
                    values[field] = json.dumps(values[field], ensure_ascii=False, default=str)
            db.add(DayEffect(entry_id=row.id, **values))
        await db.flush()
        view = await complete(db, row, text, refs, error)
        await db.commit()
    if view.text:
        await publish(server, owner, view)


def _visible(owner):
    return and_(DayEntry.owner_id == owner, DayEntry.state != "doing", DayEntry._text != "")


def cursor_time(value: str) -> datetime:
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc).replace(tzinfo=None) if stamp.tzinfo else stamp
    except (ValueError, OverflowError) as exc:
        raise ValueError("読み込み位置の日時が正しくありません") from exc


async def diary(server: Any, owner: uuid.UUID, *, before: str | None = None, limit: int = 50) -> shapes.DiaryList:
    async with await session(server) as db:
        can = exists().where(DayEffect.entry_id == DayEntry.id, DayEffect.undo_state.is_(None))
        query = select(DayEntry, can).where(_visible(owner))
        if before:
            try:
                cursor = uuid.UUID(before)
            except ValueError:
                query = query.where(DayEntry.at < cursor_time(before))
            else:
                at = await db.scalar(select(DayEntry.at).where(_visible(owner), DayEntry.id == cursor))
                if at is None:
                    raise LookupError("日記が見つかりません")
                query = query.where(or_(DayEntry.at < at, and_(DayEntry.at == at, DayEntry.id < cursor)))
        rows = (await db.execute(query.order_by(DayEntry.at.desc(), DayEntry.id.desc()).limit(limit + 1))).all()
        return shapes.DiaryList(entries=[_view(row, can_undo=ok) for row, ok in rows[:limit]], more=len(rows) > limit)


async def _read(db, owner, ident, *, lock=False):
    stmt = select(DayEntry).where(_visible(owner), DayEntry.id == ident)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise LookupError("日記が見つかりません")
    return row, await _effects(db, ident)


async def entry(server: Any, owner: uuid.UUID, entry_id: uuid.UUID) -> shapes.DiaryEntry:
    async with await session(server) as db:
        return _view(*await _read(db, owner, entry_id))


async def undo(server: Any, owner: uuid.UUID, entry_id: uuid.UUID) -> shapes.DiaryEntry:
    from ..automation_platform.day_effects import restore, restore_rules, undo_order

    async with await session(server) as db:
        row, changes = await _read(db, owner, entry_id, lock=True)
        if row.state == "undone":
            return _view(row, changes)
        if not changes:
            raise ValueError("この記録には元に戻せる変更がありません")
        await restore_rules(db, owner, changes)
        for effect in undo_order(changes):
            if effect.undo_state is None:
                effect.undo_state = "undone" if await restore(server, db, owner, effect) else "changed_since"
        row.state, row.undone_at = "undone", datetime.utcnow()
        if any(e.undo_state == "changed_since" for e in changes):
            row.error = "その後に変更された項目や、今は変更できない項目はそのまま残しました。"
        view = _view(row, changes)
        await db.commit()
    await publish(server, owner, view.model_copy(update={"effects": []}))
    return view
