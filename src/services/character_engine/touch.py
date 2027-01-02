"""Front-screen touches kept with the speaker's binding.

Only the fact (part, reaction, count) is stored, encrypted beside the owner's
controls. The native replay derives memory, relationship and emotion changes.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from ...memory.database import get_db_session
from .store import EngineError, binding_for, snapshot, subject
from .vellium import control_scope, timestamp
from .vellium_settings import is_active

Part = Literal["head", "cheek", "horn", "hand", "sleeve", "lock", "chest", "hip"]
Reaction = Literal["accept", "rough", "guard", "avoid"]

# Stored touch entries per binding; the oldest leave first. Owner controls are never dropped.
LIMIT = 512
COUNT_LIMIT = 999


def add_touch(controls: list[dict], visible: list[str], part: str, reaction: str) -> list[dict]:
    """Count the touch at the current point of the conversation.

    Entries of the same point merge until an owner control intervenes, so a later
    reset never swallows a touch made after it.
    """
    position, scope = len(visible), control_scope(visible)
    updated = list(controls)
    for index in range(len(updated) - 1, -1, -1):
        entry = updated[index]
        touch = entry.get("touch")
        if not touch or entry["position"] != position or entry["scope"] != scope:
            break
        if touch["part"] == part and touch["reaction"] == reaction:
            updated[index] = {**entry, "touch": {**touch, "count": min(touch["count"] + 1, COUNT_LIMIT)}}
            return updated
    updated.append({"id": str(uuid4()), "position": position, "scope": scope, "createdAt": timestamp(),
                    "touch": {"part": part, "reaction": reaction, "count": 1}})
    touches = [index for index, entry in enumerate(updated) if "touch" in entry]
    dropped = set(touches[:max(len(touches) - LIMIT, 0)])
    return [entry for index, entry in enumerate(updated) if index not in dropped]


async def record(actor: str, session_id: UUID, character_id: UUID, part: Part, reaction: Reaction) -> None:
    """A touch is not an owner edit: the generation stays, so a reply or analysis
    already in flight is not discarded."""
    async with await get_db_session() as db, db.begin():
        person = await subject(db, session_id, actor, character_id, write=True)
        binding = await binding_for(db, person, lock=True)
        policy = binding.read_policy() if binding else None
        if policy is None or policy.engine != "vellium" or not is_active(policy) or not policy.present:
            raise EngineError(404, "触れ合いを記録できる状態ではありません。")
        visible = (await snapshot(db, binding)).project()["visible_message_ids"]
        binding.save_controls(add_touch(binding.controls(), visible, part, reaction))
