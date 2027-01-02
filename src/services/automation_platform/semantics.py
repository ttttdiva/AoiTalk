"""Use the same closed-set decision step for event triggers and direct runs."""

from uuid import UUID

from sqlalchemy import select

from src.memory.models import AgentRevision, KanbanCard, Project
from src.services.jev_decision_service import MAX_STATE_QUESTION_BYTES, _encoded
from src.services.outbound_privacy_service import (
    reset_privacy_policy_context,
    set_privacy_policy_context,
)
from .decision import evaluate_decision
from .direct import DirectExecutionError
from .sources import read_chat_source


async def evaluate(config, db_manager, owner, agent_id, spec, context, run_id) -> bool:
    async with await db_manager.get_session() as session:
        revision = await session.scalar(
            select(AgentRevision).where(AgentRevision.agent_id == UUID(str(agent_id)))
            .order_by(AgentRevision.version.desc()).limit(1)
        )
        if revision is None:
            raise DirectExecutionError("semantic_revision_required")
        project_id = spec.get("project_id")
        project = await session.get(Project, UUID(str(project_id))) if project_id else None
        session_context = {}
        source_text = "\n".join(f"{key}: {value}" for key, value in context.items())
        if context.get("event_type") == "chat.message" and context.get("message_id"):
            source = await read_chat_source(session, owner, context)
            if source is None:
                return False
            message, conversation = source
            session_context = conversation.context or {}
            source_text = message.content or ""
        elif context.get("card_id"):
            card = await session.get(KanbanCard, UUID(context["card_id"]))
            if card is None or str(card.owner_id) != str(owner):
                return False  # What only a local model may see is not judged by another one.
            source_text = f"{card.title}\n{context.get('status')}\n{card.summary or card.error or ''}"
        project_metadata = project.project_metadata if project else None

    if not source_text.strip():
        return False
    token = set_privacy_policy_context(session_context=session_context, project_metadata=project_metadata or {})
    try:
        question = {
            "type": "noul",
            "instructions": "発生した出来事が次の条件を満たしていますか。\n" + spec["trigger"]["semantic_condition"],
            "criteria": {
                "true": "今回の出来事が条件を満たしている。",
                "false": "条件を満たしていないか、判断に必要な情報が足りない。",
            },
        }
        state = {"event_type": context.get("event_type"), "source": ""}
        remaining = MAX_STATE_QUESTION_BYTES - len(_encoded(question)) - len(_encoded(state))
        lines = []
        for line in source_text.splitlines(keepends=True):
            size = len(_encoded(line)) - 2
            if size <= remaining:
                lines.append(line)
                remaining -= size
        state["source"] = "".join(lines)
        if not state["source"].strip():
            return False
        decision = await evaluate_decision(
            config, str(owner), str(run_id), state, {"matched": question}, purpose="automation_trigger",
        )
        return decision["answers"]["matched"]["noul"] > 0.5
    finally:
        reset_privacy_policy_context(token)
