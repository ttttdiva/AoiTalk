"""Vellium messages.ts DELETE → onMessageDeleted for an AoiTalk conversation.

Deleting one message invalidates everything derived from it at once: each
speaker's stored projection is re-derived from the remaining accepted sources and
pending helper work for the old generation is rejected. The orphaned user turn
is not confirmed again (backfill needs an accepted reply after it).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select

from .inference_lane import invalidate
from .models import Binding


async def message_deleted(session_id: str | UUID) -> None:
    from . import service

    sid = UUID(str(session_id))
    async with await service.get_db_session() as db, db.begin():
        bindings = (await db.scalars(
            select(Binding).where(Binding.session_id == sid).with_for_update()
        )).all()
        live = [row for row in bindings if row.read_policy().enabled]
        refreshed = await service._reproject(db, live)
    for person, through in refreshed:
        invalidate(person, through)
