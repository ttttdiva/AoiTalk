"""One group character speaks without a new user message (Vellium 49be0c0
generationHandlers.ts nextCharacterTurn). The chat screen asks for one turn at a time;
the automatic conversation between characters is that request repeated.

The speaker answers from its own window of the newest exchange. Every present
character hears the reply, exactly like a reply to a user message.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from ...memory.models import ConversationMessage as Message
from ...memory.models import ConversationSession as Session
from .models import Event
from .store import (
    EngineError, accepted, active_messages, advance, binding_for, conflict, encoded, observe, snapshot, subjects,
)
from .vellium_settings import can_analyze, is_active

logger = logging.getLogger(__name__)

# buildChatContext.ts isAutoConvo, unchanged.
AUTO = ("[IMPORTANT: This is an autonomous conversation between characters. There is NO human user participating. "
        "Do NOT wait for user input, do NOT address the user, do NOT ask questions to the user. Act naturally and "
        "continue the roleplay conversation with the other character(s). Advance the plot, respond to what the other "
        "character said, and keep the story flowing. Be proactive — take actions, express emotions, move the scene "
        "forward.]")


async def _prepare(actor: str, session_id: UUID, slug: str):
    from . import service

    async with await service.get_db_session() as db:
        people = await subjects(db, session_id, actor, write=True)
        person = next((row for row in people if row.slug == slug), None)
        if person is None or not person.group:
            raise EngineError(404, "この会話のキャラクターが見つかりません。")
        started = await binding_for(db, person) is not None
    if not started:
        await service.enable_for_new_chat(actor, session_id)
    turn = await service._prepare_turn(str(session_id), actor, slug, str(uuid4()), draft="")
    if turn is None or turn.engine != "vellium":
        raise EngineError(409, "Vellium が有効な話者の会話で利用できます。")
    if turn.absent:
        raise EngineError(409, "このキャラクターは今この場にいません。")
    from .recall import enrich

    return await enrich(turn)


async def _speak(turn, card: dict, config: Any, auto: bool) -> str:
    from ...llm.group_chat_manager import GroupChatManager, _GroupSpeaker, resolve_group_chat_route
    from . import provider
    from .reaction import _session_context
    from .tools import render, respond

    person = turn.person
    route, source = resolve_group_chat_route(await _session_context(person.session_id), None)
    manager = GroupChatManager(config=config, character_slugs=[person.slug], chat_route=route,
                               chat_route_source=source, user_id=person.owner_id, session_id=str(person.session_id))
    with provider.speaker_response(turn):
        window = provider.current_window()
        client = _GroupSpeaker(manager, person.slug)
        window.verify(client)
        prompt = await window.instructions(client, card=card, lore_start=max(0, len(window.history) - 50))
        if auto:
            prompt += "\n\n" + AUTO
        current = encoded({"witnessed_history": turn.history[-50:], "next_speaker": person.name})

        async def speak(system, extra):
            await window.check_before_send(client)
            return await manager._call_llm(card, system, current + "\n\n" + render(extra) if extra else current)

        text = await respond(window.tools, config, prompt, speak)
    if person.slug in manager.failed_speakers or not str(text or "").strip():
        # _call_llm explains the reason in the text it returns for a failed speaker.
        raise EngineError(502, str(text or "").strip().strip("[]") or "応答を生成できませんでした。")
    return text


async def _record(turn, message_id: UUID, config: Any) -> None:
    """The reply becomes evidence of every present character (ce_participants), then analysis is due."""
    from . import service, vellium
    from .inference_lane import running

    speaker = turn.person
    async with await service.get_db_session() as db:
        people = await subjects(db, speaker.session_id, speaker.owner_id)
    for person in people:
        own = person.character_id == speaker.character_id
        try:
            async with await service.get_db_session() as db, db.begin():
                binding = await binding_for(db, person, lock=True)
                policy = binding.read_policy() if binding else None
                if policy is None or not policy.enabled or not policy.present:
                    continue
                message = (await db.execute(active_messages(person).where(
                    Message.id == message_id, Message.role == "assistant").with_for_update())).scalar_one_or_none()
                if message is None or not accepted(message) or await db.scalar(select(Event.generation).where(
                        Event.session_id == person.session_id, Event.character_id == person.character_id,
                        Event.message_id == message_id).limit(1)) is not None:
                    continue
                if policy.engine != "vellium" or not is_active(policy):
                    from .store import PAUSED

                    observe(db, binding, message, PAUSED if policy.engine == "vellium" else "witnessed")
                    continue
                audit = await vellium.history(db, binding, await snapshot(db, binding))
                recall, facts = None, {}
                if own and turn.control == binding.control_generation:
                    if turn.retrieval:
                        if turn.retrieval["memories"]:
                            recall = {"at": vellium.timestamp(),
                                      "ids": [item["memoryId"] for item in turn.retrieval["memories"]]}
                        audit["ce_retrievals"].append({
                            "message_id": str(message_id), "trace": {**turn.retrieval, "messageId": str(message_id)}})
                    facts = (await service._tool_facts(db, binding, turn, policy, message_id)).get(message_id, {})
                advance(binding, binding.generation,
                        status="running" if binding.analysis_status == "running" and running(person) else "idle")
                observe(db, binding, message, "witnessed" if can_analyze(policy) else "baseline",
                        recall=recall, extra=facts)
                await db.flush()
                due = await vellium.save(db, person, binding, await snapshot(db, binding), audit=audit)
                analyze = bool(due and can_analyze(policy))
            if own and turn.tools is not None and turn.tools.dispatch is not None:
                from . import delegation

                await delegation.dispatch(service.get_db_session, turn.tools.dispatch, person.name)
            if analyze:
                service._schedule_analysis(person, config)
        except Exception as error:
            logger.warning("会話に紐づくキャラクターの観察を保存できませんでした (%s)", type(error).__name__)


async def speak(actor: str, session_id: UUID, slug: str, config: Any, *, auto: bool = False) -> dict:
    from ...llm.group_chat_manager import without_speaker
    from .. import agent_run_service, character_service
    from . import provider
    from .reaction import _repository

    if provider.generating(session_id):
        raise EngineError(409, "応答の生成が終わってからもう一度試してください。")
    turn = await _prepare(actor, session_id, slug)
    card = await character_service.get_character_for_prompt(slug)
    if not card:
        raise conflict()
    text = without_speaker(await _speak(turn, card, config, auto), card.get("name"), turn.person.name)
    text = agent_run_service.sanitize_assistant_display_text(text)
    if not text.strip():
        raise EngineError(502, "応答を生成できませんでした。")
    person = turn.person
    message = await _repository().add_message(
        str(session_id), "assistant", text, metadata={"character_name": person.slug},
        sender_type="character", sender_id=person.slug, sender_display_name=card.get("name") or person.name)
    if message is None:
        raise conflict()
    await _record(turn, message.id, config)
    return message.to_dict()


async def order(actor: str, session_id: UUID) -> list[dict]:
    """The group's characters in roster order, with the one who should speak next first."""
    from . import service

    async with await service.get_db_session() as db:
        people = {row.slug: row for row in await subjects(db, session_id, actor)}
        names = await db.scalar(select(Session.group_character_names).where(Session.id == session_id)) or []
        rows = [people[name] for name in names if name in people]
        away = set()
        for row in rows:
            binding = await binding_for(db, row)
            if binding is not None and not binding.read_policy().present:
                away.add(row.slug)
        last = await db.scalar(select(Message.sender_id).where(
            Message.session_id == session_id, Message.deleted_at.is_(None), Message.role == "assistant",
            Message.is_active_branch.is_not(False), Message.sender_id.in_(names),
        ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
    present = [row for row in rows if row.slug not in away]
    slugs = [row.slug for row in present]
    start = (slugs.index(last) + 1) % len(slugs) if last in slugs else 0
    return [{"slug": row.slug, "name": row.name} for row in [*present[start:], *present[:start]]]
