"""What a kanban card may send out of this PC."""
from __future__ import annotations

from typing import Any


async def card_policy(session: Any, card: Any) -> dict[str, Any]:
    """The arguments of ``effective_privacy_mode``: the settings of the card's conversation and Project."""
    from src.memory.models import ConversationSession, Project

    talk = await session.get(ConversationSession, card.conversation_id) if card.conversation_id else None
    project = await session.get(Project, card.project_id) if card.project_id else None
    mine = talk is not None and str(talk.user_id) == str(card.owner_id)
    said = dict((talk.context or {}) if mine else {})
    return {"session_context": {**said, "user_id": str(card.owner_id)},
            "project_metadata": project.project_metadata if project is not None else None}
