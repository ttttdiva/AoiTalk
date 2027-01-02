"""What other parts of AoiTalk need to know of a card without the kanban itself.

Every owner check of a running attempt starts here.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID


def launch_id(task: Any) -> str:
    """The request a card was made for. Status and progress do not make a new request; its content or date does."""
    content = [task.title, task.description, str(task.start_at or ""), str(task.end_at or "")]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class ActiveAttempt:
    card: Any
    run: Any
    revision: Any
    owner_id: UUID


async def active_attempt(session: Any, *, card_id, attempt_id, agent_id, revision_id, owner_id) -> ActiveAttempt | None:
    """The supplied identity only selects the rows. A finished or replaced attempt of the card is none.

    A conversation that a CLI answers has no card: there the running turn of the owner's own conversation counts.
    """
    from src.memory.models import Agent, AgentRevision, AgentRun, ChatMember, ChatTurn, ConversationSession, KanbanCard, User

    try:
        card_id, attempt_id, agent_id, revision_id, owner_id = (
            UUID(str(value)) for value in (card_id, attempt_id, agent_id, revision_id, owner_id))
    except (AttributeError, TypeError, ValueError):
        return None
    card = await session.get(KanbanCard, card_id)
    run = await session.get(AgentRun, attempt_id)
    revision = await session.get(AgentRevision, revision_id)
    agent = await session.get(Agent, agent_id)
    owner = await session.get(User, owner_id)
    if card is None and run is not None and (run.run_metadata or {}).get("engine") == "desk":
        talk = await session.get(ConversationSession, card_id)
        if talk is not None and talk.deleted_at is None and str(talk.user_id) == str(owner_id):
            card = SimpleNamespace(id=talk.id, owner_id=owner_id, status="running", run_id=str(run.id), project_id=None)
    if not (card and run and revision and agent and owner and owner.is_active and agent.state == "active"
            and revision.agent_id == agent.id and card.owner_id == owner_id and str(run.user_id) == str(owner_id)
            and card.status == "running" and run.status == "running" and run.job_id == card.id
            and run.project_id == card.project_id and not getattr(card, "folded_into", None)):
        return None
    if getattr(card, "chat_id", None):
        member = await session.get(ChatMember, run.chat_member_id) if run.chat_member_id else None
        from sqlalchemy import select
        active = await session.scalar(select(ChatTurn.id).where(ChatTurn.run_id == run.id,
            ChatTurn.chat_id == card.chat_id, ChatTurn.member_id == run.chat_member_id,
            ChatTurn.stop_at.is_(None), ChatTurn.state.in_(("starting", "running"))))
        if not (active and member and run.agent_id == agent_id and run.agent_revision_id == revision_id
                and member.chat_id == card.chat_id == run.session_id
                and member.state == "running"):
            return None
    elif card.run_id != str(run.id):
        return None
    return ActiveAttempt(card, run, revision, owner_id)
