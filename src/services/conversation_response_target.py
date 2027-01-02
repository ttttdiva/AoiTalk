"""Response-target selection for shared (realtime) conversations.

Pure functions only: given the sender, the structured ``@`` mentions and
the session participants, decide which agent (if any) should respond to one
human message, and which characters should respond alongside it.

Contract: engineering/realtime-chat-contract.md §2 (Task b1735021).

Rules, in order:

* Only a human user message can trigger AI.  Agent/character speech never
  starts an AI turn (this prevents agent-to-agent loops).
* While a conversation restart is being prepared (admission closed), no AI
  work starts at all: no agent and no character responses.
* An explicit ``@Agent`` mention wins.  The mentioned agent must be a
  ``joined`` participant of this session; a mention of an unknown or
  non-participant agent is ignored, and when no mentioned agent qualifies
  the turn is ``skipped_no_mention_target``.  An explicit mention does not
  require ``auto_respond``: being called out by name is the opt-in.
* Without an explicit mention, exactly one ``auto_respond`` + ``joined``
  agent responds.  Two or more auto agents without a mention means no agent
  starts (``skipped_multiple_agents``); the first agent is never picked
  implicitly.  No auto agent at all means ``skipped_no_responder``.
* Characters keep the existing behaviour: every ``auto_respond`` + ``joined``
  character responds (via ``GroupChatManager`` round robin).  They do not
  need the LLM callback, and a busy/cancelling agent run does not stop them.
* The agent handoff additionally needs the LLM callback (``on_user_input``)
  and a session whose previous response is not stuck in cancellation.
  Those gates yield ``skipped_unavailable``; they never gate characters.
* One human message starts at most one AI turn: at most one agent plus the
  character group.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ResponseTargetDecision",
    "select_conversation_response_target",
]

#: ``ai.state`` values for a dispatch / direct-send turn (contract §1).
AI_STATE_QUEUED = "queued"
AI_STATE_SKIPPED_UNAVAILABLE = "skipped_unavailable"
AI_STATE_SKIPPED_ADMISSION_CLOSED = "skipped_admission_closed"
AI_STATE_SKIPPED_NO_RESPONDER = "skipped_no_responder"
AI_STATE_SKIPPED_NO_MENTION_TARGET = "skipped_no_mention_target"
AI_STATE_SKIPPED_MULTIPLE_AGENTS = "skipped_multiple_agents"

AI_STATES = frozenset(
    {
        AI_STATE_QUEUED,
        AI_STATE_SKIPPED_UNAVAILABLE,
        AI_STATE_SKIPPED_ADMISSION_CLOSED,
        AI_STATE_SKIPPED_NO_RESPONDER,
        AI_STATE_SKIPPED_NO_MENTION_TARGET,
        AI_STATE_SKIPPED_MULTIPLE_AGENTS,
    }
)


@dataclass(frozen=True)
class ResponseTargetDecision:
    """The AI response target for one human message.

    ``state`` is the contract ``ai.state`` value.  ``agent_id`` is the one
    agent that may respond, or ``None`` when no agent starts.  ``characters``
    lists the ``auto_respond`` + ``joined`` characters that respond alongside
    the agent (empty when none, or when no AI work starts at all).
    ``reason`` is a short machine-readable explanation for skipped states.
    """

    state: str
    agent_id: str | None
    reason: str | None
    characters: tuple[str, ...] = ()


def _field(value: Any, name: str, default: Any = None) -> Any:
    """Read ORM rows, dataclasses and mapping-shaped rows uniformly."""

    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _participant_is(value: Any, participant_type: str) -> bool:
    return str(_field(value, "participant_type", "") or "").strip() == participant_type


def _participant_joined(value: Any) -> bool:
    return str(_field(value, "status", "") or "").strip() == "joined"


def _participant_auto_respond(value: Any) -> bool:
    return bool(_field(value, "auto_respond", False))


def _participant_id(value: Any) -> str:
    return str(_field(value, "participant_id", "") or "").strip()


def select_conversation_response_target(
    *,
    sender_type: str = "user",
    mentions: Iterable[Mapping[str, Any]] | None = None,
    participants: Iterable[Any] | None = None,
    is_group_chat: bool = True,
    callback_available: bool = True,
    admission_open: bool = True,
    generation_waiting_stop: bool = False,
) -> ResponseTargetDecision:
    """Select the response target for one human message.

    ``mentions`` are the structured mentions (``{"type", "id"}``).  Callers pass
    the raw structured list, not the ``normalize_mentions`` output: that
    normalizer drops ``type=agent`` (an agent is not a resolvable resource
    reference), so only the raw list can carry an explicit @agent mention
    (contract §2).  A mention id is only ever compared against server-side
    joined participants, never echoed to a model, so an untrusted id can at
    most fail to match (``skipped_no_mention_target``).
    ``participants`` are the session participants (ORM rows, dataclasses or
    mappings with ``participant_type`` / ``participant_id`` / ``status`` /
    ``auto_respond``).  ``is_group_chat`` is ``False`` for a personal chat,
    where the canonical session agent always responds and participant
    selection does not apply.  ``callback_available`` is whether the LLM
    callback (``server.on_user_input``) is ready; ``admission_open`` is
    whether conversation restart admission is open; ``generation_waiting_stop``
    is whether the previous response is still being cancelled.
    """

    participant_list = list(participants or [])
    mentioned_agent_ids: list[str] = []
    for mention in mentions or []:
        if not isinstance(mention, Mapping):
            continue
        mention_type = str(mention.get("type") or "").strip().casefold()
        mention_id = str(mention.get("id") or "").strip()
        if mention_type == "agent" and mention_id:
            mentioned_agent_ids.append(mention_id)

    # Agent/character speech never triggers AI, including character replies.
    if str(sender_type or "").strip().casefold() != "user":
        return ResponseTargetDecision(
            state=AI_STATE_SKIPPED_NO_RESPONDER,
            agent_id=None,
            reason="non_user_sender_does_not_trigger_ai",
            characters=(),
        )

    # While restart admission is closed, no AI work starts at all.
    if not admission_open:
        return ResponseTargetDecision(
            state=AI_STATE_SKIPPED_ADMISSION_CLOSED,
            agent_id=None,
            reason="conversation_restart_admission_closed",
            characters=(),
        )

    if not is_group_chat:
        # A personal chat has one canonical session agent; participant
        # selection does not apply.  The run service pins that agent when
        # the turn is queued, so no agent id is selected here.
        characters: tuple[str, ...] = ()
        candidate: str | None = None
    else:
        characters = tuple(
            _participant_id(participant)
            for participant in participant_list
            if _participant_is(participant, "character")
            and _participant_joined(participant)
            and _participant_auto_respond(participant)
            and _participant_id(participant)
        )
        joined_agents = [
            participant
            for participant in participant_list
            if _participant_is(participant, "agent")
            and _participant_joined(participant)
        ]
        auto_agents = [
            participant
            for participant in joined_agents
            if _participant_auto_respond(participant)
        ]
        if mentioned_agent_ids:
            joined_agent_ids = {
                _participant_id(participant)
                for participant in joined_agents
                if _participant_id(participant)
            }
            target = next(
                (
                    mention_id
                    for mention_id in mentioned_agent_ids
                    if mention_id in joined_agent_ids
                ),
                None,
            )
            if target is None:
                return ResponseTargetDecision(
                    state=AI_STATE_SKIPPED_NO_MENTION_TARGET,
                    agent_id=None,
                    reason="mentioned_agent_is_not_a_joined_participant",
                    characters=characters,
                )
            candidate = target
        elif len(auto_agents) == 1:
            candidate = _participant_id(auto_agents[0])
        elif len(auto_agents) >= 2:
            return ResponseTargetDecision(
                state=AI_STATE_SKIPPED_MULTIPLE_AGENTS,
                agent_id=None,
                reason="multiple_auto_respond_agents_without_explicit_mention",
                characters=characters,
            )
        else:
            return ResponseTargetDecision(
                state=AI_STATE_SKIPPED_NO_RESPONDER,
                agent_id=None,
                reason="no_auto_respond_agent",
                characters=characters,
            )

    # The agent handoff needs a ready LLM callback and a session that is not
    # stuck cancelling its previous response.  Characters are unaffected.
    if generation_waiting_stop:
        return ResponseTargetDecision(
            state=AI_STATE_SKIPPED_UNAVAILABLE,
            agent_id=None,
            reason="previous_response_cancellation_pending",
            characters=characters,
        )
    if not callback_available:
        return ResponseTargetDecision(
            state=AI_STATE_SKIPPED_UNAVAILABLE,
            agent_id=None,
            reason="llm_callback_unavailable",
            characters=characters,
        )
    return ResponseTargetDecision(
        state=AI_STATE_QUEUED,
        agent_id=candidate,
        reason=None,
        characters=characters,
    )
