"""Owner-approved work that a roleplay character hands to the owner's agents.

The character never runs the work. A request in its reply is admitted under the
owner's limits (native ``admit_delegation``), then becomes a card of the owner's kanban
that waits for the owner's approval before any work starts. When the card ends,
only its final result crosses back (native ``WorkerResult``), to the speaker and
branch that asked. The card's steps, logs and routing never reach the character.
The end of the card starts the speaker's own reaction (reaction.py); when that is not
possible the next reply picks the result up here (``sync`` / ``pending``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, String, Text, Uuid, func, select

from ...memory.models import Base
from ...native_engine import native
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import Binding, Policy, utc_now
from .store import encoded

logger = logging.getLogger(__name__)

# admitted: row saved with the reply, card not made yet. error: the card could not
# be made; it does not count against the limits.
ADMITTED, WAITING, COMPLETED, FAILED, ERROR = "admitted", "waiting", "completed", "failed", "error"
_DAY = timedelta(days=1)
_RESULT_CHARS = 4000
_FAILED_TEXT = "（依頼した作業は完了しませんでした）"


class Delegation(Base):
    __tablename__ = "character_engine_delegations"

    id = Column(Uuid, primary_key=True)
    owner_id = Column(String(128), nullable=False)
    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), nullable=False)
    session_id = Column(Uuid, ForeignKey("conversation_sessions.id", ondelete="CASCADE"), nullable=False)
    # The accepted reply that asked. Only branches containing it receive the result.
    message_id = Column(Uuid, ForeignKey("conversation_messages.id", ondelete="CASCADE"), nullable=False)
    card_id = Column("job_id", String(64), nullable=True)
    status = Column(String(24), nullable=False)
    reserved_cost = Column(BigInteger, nullable=False)
    payload = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_engine_delegation/{self.owner_id}/{self.session_id}/{self.character_id}/{self.id}"

    def read(self) -> dict[str, Any]:
        return dict(decrypt_json_value_if_needed(self.payload, aad=self.key))

    def save(self, value: dict[str, Any]):
        self.payload = encrypt_json_value(value, aad=self.key)
        self.updated_at = utc_now()


def _epoch(value: datetime) -> int:
    return int(value.replace(tzinfo=UTC).timestamp())


def limits(policy: Policy) -> dict[str, Any]:
    tools = policy.tools
    return {"delegation": tools.delegation, "delegation_limit": tools.delegation_limit,
            "min_interval_secs": tools.min_interval_secs, "delegation_budget": tools.delegation_budget}


async def ledger(db, owner_id: str, character_id: UUID, now: datetime) -> dict[str, Any]:
    """Owner-and-character totals across all chats and branches."""
    counted = (Delegation.owner_id == owner_id, Delegation.character_id == character_id, Delegation.status != ERROR)
    count, reserved = (await db.execute(select(func.count(), func.coalesce(func.sum(Delegation.reserved_cost), 0))
                                        .where(*counted, Delegation.created_at > now - _DAY))).one()
    last = await db.scalar(select(func.max(Delegation.created_at)).where(*counted))
    return {"dispatched": int(count), "reserved": int(reserved), "last_dispatch": _epoch(last) if last else None}


def admit(policy: Policy, current: dict[str, Any], now: datetime) -> int:
    """Reserved cost, or ValueError naming the limit."""
    return native().vellium_admit_delegation(encoded(limits(policy)), encoded(current), _epoch(now))


async def reserve(db, binding: Binding, assistant: UUID, work: str, policy: Policy) -> Delegation | None:
    """Admit inside the reply's transaction. The profile row serializes the owner's chats."""
    from .layers import load

    now = utc_now()
    await load(db, binding.owner_id, binding.character_id, lock=True)
    try:
        cost = admit(policy, await ledger(db, binding.owner_id, binding.character_id, now), now)
    except ValueError as reason:
        logger.info("キャラクターの作業依頼を受け付けませんでした (%s)", reason)
        return None
    row = Delegation(id=uuid4(), owner_id=binding.owner_id, character_id=binding.character_id,
                     session_id=binding.session_id, message_id=assistant, status=ADMITTED,
                     reserved_cost=cost, created_at=now)
    row.save({"work": work})
    db.add(row)
    return row


SOURCE = "character"


async def add_card(owner_id: str, *, title: str, body: str, request: str) -> str:
    """A card that starts only after the owner has read it and answered."""
    from ..aoidots_kanban import get_kanban

    card = await get_kanban().add(
        owner_id, title, body, key=f"character-delegation:{request}", source=SOURCE, source_ref=request, start=False,
        error="会話中のキャラクターからの依頼です。始めてよければ、返事をしてください。")
    return str(card.id)


async def outcome(owner_id: str, card_id: str) -> tuple[str, str]:
    """Status and final result text of the owner's card."""
    from ..aoidots_kanban import get_kanban

    card = await get_kanban().get(owner_id, card_id)
    return card.status, card.summary or ""


async def dispatch(get_db_session, row_id: UUID, name: str) -> None:
    """After the reply commits. A failed creation releases the reservation."""
    async with await get_db_session() as db, db.begin():
        row = await db.get(Delegation, row_id, with_for_update=True)
        if row is None or row.status != ADMITTED:
            return
        work = row.read()["work"]
        owner = row.owner_id
    try:
        card_id = await add_card(
            owner, title=f"{name}からの依頼"[:120],
            body=f"会話中のキャラクター「{name}」が依頼した作業です。\n\n{work}", request=str(row_id))
        status = WAITING
    except Exception as error:
        logger.warning("キャラクターからの依頼で仕事のチャットを始められませんでした (%s)", type(error).__name__)
        card_id, status = None, ERROR
    async with await get_db_session() as db, db.begin():
        row = await db.get(Delegation, row_id, with_for_update=True)
        if row is not None and row.status == ADMITTED:
            row.card_id, row.status = card_id, status
            row.updated_at = utc_now()


async def sync(get_db_session, owner_id: str, session_id: UUID, character_id: UUID) -> None:
    """Pull the finished cards of this speaker's chat. Only the final result is kept."""
    async with await get_db_session() as db:
        waiting = (await db.execute(select(Delegation.id, Delegation.card_id).where(
            Delegation.owner_id == owner_id, Delegation.session_id == session_id,
            Delegation.character_id == character_id, Delegation.status == WAITING,
        ))).all()
    outcomes = {}
    for row_id, card_id in waiting:
        try:
            status, text = await outcome(owner_id, card_id)
        except LookupError:
            status, text = "cancelled", ""
        except Exception as error:
            logger.warning("依頼した仕事の状態を確認できませんでした (%s)", type(error).__name__)
            continue
        result = None
        if status == "done":
            try:
                result = native().vellium_worker_result(encoded({"result": text[:_RESULT_CHARS]}))
            except ValueError:
                status = "failed"
        if result is not None or status in {"failed", "cancelled"}:
            outcomes[row_id] = result
    if not outcomes:
        return
    async with await get_db_session() as db, db.begin():
        for row_id, result in outcomes.items():
            row = await db.get(Delegation, row_id, with_for_update=True)
            if row is None or row.status != WAITING:
                continue
            if result is None:
                row.status = FAILED
                row.updated_at = utc_now()
            else:
                row.save({**row.read(), "result": result})
                row.status = COMPLETED


async def pending(db, binding: Binding, visible: list[str], delivered: set[str]) -> list[dict[str, str]]:
    """Finished requests of an earlier reply on this branch, not yet seen by the speaker."""
    present = set(visible)
    rows = (await db.scalars(select(Delegation).where(
        Delegation.owner_id == binding.owner_id, Delegation.session_id == binding.session_id,
        Delegation.character_id == binding.character_id, Delegation.status.in_((COMPLETED, FAILED)),
    ).order_by(Delegation.updated_at, Delegation.id))).all()
    results = []
    for row in rows:
        if str(row.message_id) not in present or str(row.id) in delivered:
            continue
        payload = row.read()
        results.append({"id": str(row.id), "work": payload["work"],
                        "result": payload["result"] if row.status == COMPLETED else _FAILED_TEXT})
    return results
