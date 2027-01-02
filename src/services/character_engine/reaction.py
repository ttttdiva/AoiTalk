"""A character's own reaction when the work it asked the owner's agents for ends.

The kanban hands over only the identity of a finished
owner-approved request. This module settles the request (only the final result,
via native ``WorkerResult``), then lets the speaker that asked react once, on the
branch that still contains the asking reply, through the ordinary speaker window
(``SpeakerWindow`` and the conversation's own response model). Nothing of the
card's steps, logs or routing crosses. The reaction is a normal assistant message
of the chat, and its observation carries the delivered result (``results``) into
memory, emotion and relationship analysis. When a reaction is not possible the
result stays pending and the speaker's next ordinary reply receives it instead.
No resident process is added: the kanban's own tick drives this.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
import inspect
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from ...memory.models import ConversationMessage as Message
from ...memory.models import ConversationSession as Session
from ...models.ecc_models import Character
from . import delegation
from .inference_lane import running
from .models import Binding, Event, utc_now
from .service import _LORE_TEXT, Turn, _schedule_analysis
from .store import accepted, active_messages, advance, binding_for, conflict, observe, snapshot, subject
from .vellium_settings import can_analyze, has_context, is_active

logger = logging.getLogger(__name__)

#: The observation the speaker receives instead of a user message. The result itself
#: is passed separately as labelled data (``tools.RESULT_LABEL``), never as an instruction.
OBSERVATION = "（依頼した作業の結果が届きました。この会話の中で、あなた自身の言葉で結果に反応してください。）"
_CLIENT_KEY = "character-delegation-reaction:"
# Reaction states kept in the encrypted request payload (one attempt per request).
CLAIMED, POSTED, SKIPPED, FAILED = "claimed", "posted", "skipped", "failed"

_tasks: set[asyncio.Task] = set()


@dataclass(frozen=True)
class ReactionTurn(Turn):
    """A speaker turn without a user message: ``user_message_id`` is the request id."""

    reaction: bool = True


def _db():
    from . import service

    return service.get_db_session()


def _revision(branch_id: str) -> int:
    # The send-time recheck compares this: a changed branch is a conflict.
    return int(branch_id[:13], 16) or 1


async def prepare(owner: str, session_id: UUID, character_id: UUID, request_id: UUID) -> ReactionTurn | None:
    """The asking speaker's window on the current branch, or None when it may not react."""
    from .tools import ToolState

    async with await _db() as db:
        row = await db.get(delegation.Delegation, request_id)
        if (row is None or row.owner_id != owner or row.session_id != session_id
                or row.character_id != character_id or row.status not in (delegation.COMPLETED, delegation.FAILED)):
            return None
        binding = (await db.execute(
            select(Binding).join(Character, Character.id == Binding.character_id)
            .join(Session, Session.id == Binding.session_id)
            .where(
                Binding.session_id == session_id, Binding.character_id == character_id,
                Binding.owner_id == owner, Binding.owner_id == Session.user_id, Session.deleted_at.is_(None),
                Character.is_enabled.is_(True), Character.character_type == "roleplay",
            )
        )).scalar_one_or_none()
        if binding is None:
            return None
        policy = binding.read_policy()
        if not (policy.enabled and policy.present and policy.engine == "vellium" and is_active(policy)):
            return None
        person = await subject(db, session_id, owner, character_id)
        data = await snapshot(db, binding)
        projection = data.project()
        visible = projection["visible_message_ids"]
        delivered = {item["id"] for key in visible for item in data.extras.get(key, {}).get("results", ())}
        if str(row.message_id) not in visible or str(row.id) in delivered:
            return None
        payload = row.read()
        item = {"id": str(row.id), "work": payload["work"],
                "result": payload["result"] if row.status == delegation.COMPLETED else delegation._FAILED_TEXT}
        branch = data.request["scope"]["branch_id"]
        # Earlier searches replay under the owner's current policy, exactly as in a reply.
        tools = ToolState(owner, str(character_id), str(session_id), branch,
                          "web_search" in policy.tools.allowed, None, None, (item,), False)
        history = []
        for key in visible[-100:]:
            message = data.originals[key]
            content, role = message.content, message.role
            if person.group:
                if message.sender_display_name:
                    content = f"[{message.sender_display_name}]: {content}"
                if role == "assistant" and message.sender_id != person.slug:
                    role = "user"
            entry = {"role": role, "content": content, _LORE_TEXT: message.content}
            facts = data.extras.get(key, {})
            if facts.get("results"):
                from .tools import RESULT_LABEL, result_block

                history.append({"role": "user", "content": f"[{RESULT_LABEL}]\n{result_block(facts['results'])}"})
            if facts.get("tools") and role == "assistant":
                entry["tool_history"] = facts["tools"]
            history.append(entry)
        if any("tool_history" in entry for entry in history):
            from .tools import replay

            history = replay(tools, history)
        texts = [entry.pop(_LORE_TEXT, None) for entry in history]
        lore = None
        if policy.vellium.chatMode == "rp":
            from .lorebooks import turn_entries

            if entries := await turn_entries(db, owner, session_id):
                lore = {"entries": entries, "texts": texts, "current": f"{OBSERVATION}\n{item['result']}"}
        notes, trace = "", None
        if has_context(policy):
            from .vellium import window

            result = window(data, person, binding, prompt=True).run()
            notes, trace = result["context"]["text"], result.get("retrieval")
        # One tool-free send: a reaction neither searches nor asks for more work.
        return ReactionTurn(person, binding.generation, row.id, _revision(branch), history, notes, True,
                            "vellium", trace, policy.vellium.chatMode, policy.vellium.prompt_fields(),
                            replace(tools, search=False), lore, control=binding.control_generation)


async def _mark(request_id: UUID, state: str, *, token: str | None = None, **detail) -> str | None:
    """Record the single reaction attempt. Claiming returns a token; a claimed request is never retried."""
    async with await _db() as db, db.begin():
        row = await db.get(delegation.Delegation, request_id, with_for_update=True)
        if row is None:
            return None
        payload = row.read()
        current = payload.get("reaction") or {}
        if state == CLAIMED:
            if current or row.status not in (delegation.COMPLETED, delegation.FAILED):
                return None
            token = str(uuid4())
        elif current.get("token", token) != token or current.get("state") == POSTED:
            return None
        row.save({**payload, "reaction": {"state": state, "token": token, "at": utc_now().isoformat(), **detail}})
        return token


@asynccontextmanager
async def _conversation_client(turn: ReactionTurn, config: Any):
    """The chat's own response route, as an ordinary turn of this conversation resolves it."""
    from ...llm.manager import create_llm_client_for_target
    from ...llm.route_billing import apply_main_route_billing
    from ..model_roles_service import resolve_execution_main_route
    from ..session_llm_generation import cleanup_ephemeral_llm_client
    from ..session_llm_runtime import bind_session_llm_runtime_from_context, reset_session_llm_runtime

    person = turn.person
    context = await _session_context(person.session_id)
    binding = bind_session_llm_runtime_from_context(
        context, user_id=person.owner_id, session_id=str(person.session_id), config=config)
    client = None
    try:
        route = resolve_execution_main_route(config)
        routed = apply_main_route_billing(config, route)
        client = await asyncio.to_thread(
            create_llm_client_for_target, routed, provider=str(route.get("provider") or "").strip().lower(),
            model=str(route.get("model") or "").strip(),
            effort=str(route.get("effort") or route.get("reasoning_effort") or "").strip(),
            provider_options={"ephemeral_session_client": True},
        )
        client.current_session_id, client.session_user_id = str(person.session_id), person.owner_id
        client.character_name, client._privacy_session_context = person.slug, dict(context)
        yield client
    finally:
        reset_session_llm_runtime(binding)
        if client is not None:
            await cleanup_ephemeral_llm_client(client)


async def _session_context(session_id: UUID) -> dict:
    from ...memory.conversation_repository import ConversationRepository

    row = await ConversationRepository().get_session_by_id(str(session_id), with_messages=False)
    return dict(row.context) if row is not None and isinstance(row.context, dict) else {}


async def _group_speak(turn: ReactionTurn, config: Any) -> str:
    """The group speaker path of ``GroupChatManager.generate_responses``, for one speaker."""
    from ...llm.group_chat_manager import GroupChatManager, _GroupSpeaker, resolve_group_chat_route
    from .. import character_service
    from . import provider
    from .store import encoded
    from .tools import RESULT_LABEL, result_block, render, respond

    person = turn.person
    route, source = resolve_group_chat_route(await _session_context(person.session_id), None)
    manager = GroupChatManager(config=config, character_slugs=[person.slug], chat_route=route,
                               chat_route_source=source, user_id=person.owner_id, session_id=str(person.session_id))
    with provider.speaker_response(turn):
        window = provider.current_window()
        client = _GroupSpeaker(manager, person.slug)
        window.verify(client)
        card = await character_service.get_character_for_prompt(person.slug)
        if not card:
            raise conflict()
        prompt = await window.instructions(client, card=card, lore_start=max(0, len(window.history) - 50))
        current = encoded({"current_message": OBSERVATION, "previous_replies": [],
                           "witnessed_history": turn.history[-50:]})
        current = f"{current}\n\n[{RESULT_LABEL}]\n{result_block(window.tools.results)}"

        async def speak(system, extra):
            await window.check_before_send(client)
            return await manager._call_llm(card, system, current + "\n\n" + render(extra) if extra else current)

        return await respond(window.tools, config, prompt, speak)


async def _speak(turn: ReactionTurn, config: Any) -> str:
    if turn.person.group:
        return await _group_speak(turn, config)
    from ..session_llm_generation import _direct_generate_response_async
    from . import provider

    async with _conversation_client(turn, config) as client:
        with provider.speaker_response(turn):
            # The same dispatch as an ordinary reply of this speaker (explicit_completion).
            return await _direct_generate_response_async(client, OBSERVATION)


def _repository():
    from ...memory.conversation_repository import get_conversation_repository

    return get_conversation_repository()


async def _post(turn: ReactionTurn, text: str, token: str):
    """Save the reaction; the request is marked posted inside the same insert transaction."""
    from ...memory.conversation_repository import ConversationMessageAuthorizationRejected

    person, request_id = turn.person, turn.user_message_id
    message_id = uuid4()

    async def authorize(tx) -> bool:
        row = await tx.get(delegation.Delegation, request_id, with_for_update=True)
        if row is None:
            return False
        payload = row.read()
        if (payload.get("reaction") or {}).get("token") != token or payload["reaction"].get("state") != CLAIMED:
            return False
        binding = await binding_for(tx, person, lock=True)
        policy = binding.read_policy() if binding else None
        if (policy is None or binding.control_generation > turn.generation or not policy.enabled
                or not policy.present or policy.engine != "vellium" or not is_active(policy)):
            return False
        asking = await tx.scalar(active_messages(person).where(Message.id == row.message_id))
        if asking is None or not accepted(asking):
            return False
        row.save({**payload, "reaction": {**payload["reaction"], "state": POSTED, "message_id": str(message_id)}})
        return True

    group = person.group
    try:
        return await _repository().add_message(
            str(person.session_id), "assistant", text,
            metadata={"client_message_id": f"{_CLIENT_KEY}{request_id}", "character_reaction": "delegation",
                      **({"character_name": person.slug} if group else {})},
            sender_type="character" if group else None, sender_id=person.slug if group else None,
            sender_display_name=person.name if group else None,
            message_id=str(message_id), authorize_in_transaction=authorize,
        )
    except ConversationMessageAuthorizationRejected:
        return None


async def record(turn: ReactionTurn, message_id: UUID) -> tuple[int, bool]:
    """Witness the reaction with the delivered result, like ``service.record_turn`` for a reply."""
    from . import vellium

    person = turn.person
    async with await _db() as db, db.begin():
        current = await subject(db, person.session_id, person.owner_id, person.character_id, write=True)
        binding = await binding_for(db, person, lock=True)
        if not binding or current != person or binding.control_generation > turn.generation:
            raise conflict()
        policy = binding.read_policy()
        if not (policy.enabled and policy.present and policy.engine == "vellium" and is_active(policy)):
            raise conflict()
        message = (await db.execute(active_messages(person).where(
            Message.id == message_id, Message.role == "assistant").with_for_update())).scalar_one_or_none()
        if message is None or not accepted(message) or (person.group and message.sender_id != person.slug):
            raise conflict()
        if await db.scalar(select(Event.generation).where(
            Event.session_id == person.session_id, Event.character_id == person.character_id,
            Event.message_id == message_id,
        ).limit(1)) is not None:
            raise conflict()
        audit = await vellium.history(db, binding, await snapshot(db, binding))
        recall = None
        if turn.retrieval and turn.control == binding.control_generation:
            if turn.retrieval["memories"]:
                recall = {"at": vellium.timestamp(), "ids": [item["memoryId"] for item in turn.retrieval["memories"]]}
            audit["ce_retrievals"].append({"message_id": str(message_id),
                                           "trace": {**turn.retrieval, "messageId": str(message_id)}})
        advance(binding, binding.generation,
                status="running" if binding.analysis_status == "running" and running(person) else "idle")
        kind = "witnessed" if can_analyze(policy) else "baseline"
        observe(db, binding, message, kind, recall=recall, extra={"results": list(turn.tools.results)})
        await db.flush()
        due = await vellium.save(db, person, binding, await snapshot(db, binding), audit=audit)
        return binding.generation, bool(due and can_analyze(policy))


async def react(request_id: UUID, *, card_id: str, owner: str, config: Any, broadcast=None):
    """Settle a finished request and post the asking speaker's reaction once. Never raises."""
    try:
        async with await _db() as db:
            row = await db.get(delegation.Delegation, request_id)
            if row is None or row.owner_id != str(owner) or row.card_id != str(card_id):
                return None
            session_id, character_id, status = row.session_id, row.character_id, row.status
        if status == delegation.WAITING:
            await delegation.sync(_db, owner, session_id, character_id)
        turn = await prepare(owner, session_id, character_id, request_id)
        token = await _mark(request_id, CLAIMED)
        if token is None:
            return None  # Already attempted (a repeated delivery), or not finished.
        if turn is None:
            # Deleted chat, another branch, disabled or absent speaker, or already delivered.
            await _mark(request_id, SKIPPED, token=token, reason="ineligible")
            return None
    except Exception as error:
        logger.warning("依頼した作業の結果を会話に届けられませんでした (%s)", type(error).__name__)
        return None
    try:
        from ..agent_run_service import sanitize_assistant_display_text

        text = sanitize_assistant_display_text(await _speak(turn, config))
        if not text.strip():
            raise ValueError("empty")
        message = await _post(turn, text, token)
    except Exception as error:
        # Not posted: the speaker's next ordinary reply receives the result.
        logger.info("依頼した作業への反応を生成できませんでした。次の応答で結果を渡します (%s)", type(error).__name__)
        await _mark(request_id, FAILED, token=token, reason=type(error).__name__)
        return None
    if message is None:
        await _mark(request_id, SKIPPED, token=token, reason="superseded")
        return None
    try:
        _, due = await record(turn, message.id)
        if due:
            _schedule_analysis(turn.person, config)
    except Exception as error:
        logger.warning("依頼した作業への反応を観測として記録できませんでした (%s)", type(error).__name__)
    if broadcast is not None:
        try:
            value = broadcast(message.to_dict())
            if inspect.isawaitable(value):
                await value
        except Exception:
            logger.warning("依頼した作業への反応を画面へ通知できませんでした", exc_info=True)
    return message


def schedule(request_id: UUID, *, card_id: str, owner: str, config: Any, broadcast=None) -> asyncio.Task:
    """Called when the card has ended. Nobody waits for the model."""
    task = asyncio.create_task(react(request_id, card_id=card_id, owner=owner, config=config, broadcast=broadcast),
                               name="character-delegation-reaction")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task
