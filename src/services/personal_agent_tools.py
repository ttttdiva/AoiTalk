"""Static personal profiles and bounded, unregistered private adapters.

The production registry is ``src.llm.runtime_tool_registry``, not the legacy
global registry. These profile definitions remain ``disabled_design_only``
and never autostart or install a profile-wide tool set. A separately gated
current-turn deadline candidate is injected by the Chat execution adapter
only after its canonical user message is bound. The signed-cookie owner route
continues to invoke adapters directly with an exact selected Agent binding,
current-authority callback, and a session-bound OutboundPrivacyGateway. That path is adapter-only: it calls no LLM, creates no
AgentRun/WorkItem, and emits no generative response. Reads and staged-draft
writes await the current authority and privacy guard after every database
await before decode, return, or commit.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from .personal_draft_service import digest, normalize_proposal
from .personal_async_guard import run_personal_guard
from .personal_ledger_service import (
    LedgerPermissionError, LedgerValidationError, MAX_STATE_ENTRIES,
    agent_actor_from_turn_context, derive_state, _SLUG_RE,
)
from .turn_context import TurnContext, get_turn_context


@dataclass(frozen=True)
class PersonalAgentProfile:
    id: str
    priority: int
    kinds: tuple[str, ...]
    tools: tuple[str, ...]
    registration_state: str = "disabled_design_only"
    autostart: bool = False
    disabled_integrations: tuple[tuple[str, str], ...] = ()


PERSONAL_AGENT_PROFILES = (
    PersonalAgentProfile("personal-firearms-admin", 1, ("deadline",),
        ("private.ledger.state", "private.draft.propose")),
    PersonalAgentProfile("personal-ammunition-bookkeeper", 2, ("inventory",),
        ("private.ledger.state", "private.draft.propose")),
    PersonalAgentProfile("personal-finance-reviewer", 3, ("finance",), (),
        disabled_integrations=(("moneytree", "needs_provider_onboarding"),
                               ("mf_me", "official_client_access_unverified"))),
    PersonalAgentProfile("personal-career-planner", 4, ("career",), ()),
)
_PROFILES = {p.id: p for p in PERSONAL_AGENT_PROFILES}


@dataclass(frozen=True)
class _LocalBinding:
    turn: TurnContext
    profile: PersonalAgentProfile
    gateway: Any
    provider: str
    base_url: str | None
    current_authority_guard: Callable[[], Any]


_binding: ContextVar[_LocalBinding | None] = ContextVar("personal_agent_local_binding", default=None)


def _check_gateway(binding):
    # This is a server-owned resolved gateway, not a model label or arbitrary dict.
    from .outbound_privacy_service import OutboundPrivacyGateway

    if not isinstance(binding.gateway, OutboundPrivacyGateway):
        raise LedgerPermissionError("server gateway required")
    if binding.gateway.user_id != binding.turn.user_id or binding.gateway.session_id != binding.turn.session_id:
        raise LedgerPermissionError("gateway does not match authenticated turn")


@contextmanager
def bind_personal_agent_local_route(*, profile_id, gateway, provider, base_url=None,
                                    allow_external_fallback, current_authority_guard):
    """Server controller hook; never expose as a tool or accept client flags.

    Bound to this exact immutable TurnContext. Rebinding another user/turn
    invalidates it. No ambient owner/route fallback.
    This hook does not invoke the gateway, mint grants or register an agent.
    """
    turn = get_turn_context()
    if type(turn) is not TurnContext or not turn.user_id or not turn.session_id:
        raise LedgerPermissionError("trusted authenticated turn required")
    if turn.project_id or allow_external_fallback is not False:
        raise LedgerPermissionError("private scope and disabled fallback required")
    if not callable(current_authority_guard):
        raise LedgerPermissionError("current Agent authority guard required")
    profile = _PROFILES.get(profile_id)
    if profile is None:
        raise LedgerPermissionError("unknown personal profile")
    binding = _LocalBinding(turn, profile, gateway, provider, base_url, current_authority_guard)
    _check_gateway(binding)
    token = _binding.set(binding)
    try:
        yield
    finally:
        _binding.reset(token)


class PersonalAgentTools:
    """Internal adapter only. No model-provided owner/actor/profile/route fields."""

    def __init__(self, ledger_service, draft_service, *, enabled=False):
        self.ledger = ledger_service
        self.drafts = draft_service
        self.enabled = enabled

    def _authorize(self, name, kind):
        if self.enabled is not True:
            raise LedgerPermissionError("personal agent capability disabled")
        binding = _binding.get()
        turn = get_turn_context()
        if binding is None or binding.turn is not turn or type(turn) is not TurnContext:
            raise LedgerPermissionError("trusted local turn binding required")
        if name not in binding.profile.tools or kind not in binding.profile.kinds:
            raise LedgerPermissionError("personal profile scope denied")
        _check_gateway(binding)  # Re-check before any DB read or decryption.
        return agent_actor_from_turn_context()

    async def _authorize_current(self, name, kind):
        binding = _binding.get()
        turn = get_turn_context()
        actor = self._authorize(name, kind)
        allowed = await run_personal_guard(binding.current_authority_guard)
        if allowed is False:
            raise LedgerPermissionError("current Agent authority denied")
        if _binding.get() is not binding or get_turn_context() is not turn:
            raise LedgerPermissionError("turn binding changed during authority check")
        if self._authorize(name, kind) != actor:
            raise LedgerPermissionError("turn binding changed during authority check")
        return actor

    def _pinned_guard(self, name, kind, actor):
        """Guard pinned to the binding/turn/actor active at call start; run right after every await."""
        started, turn = _binding.get(), get_turn_context()

        async def guard():
            current = await self._authorize_current(name, kind)
            if _binding.get() is not started or get_turn_context() is not turn or current != actor:
                raise LedgerPermissionError("turn binding changed during call")

        return guard

    async def ledger_state(self, *, ledger, subject_key=None):
        actor = await self._authorize_current("private.ledger.state", ledger)
        if subject_key is not None and (not isinstance(subject_key, str) or not _SLUG_RE.fullmatch(subject_key)):
            raise LedgerValidationError("invalid subject key")
        # SQL filters kind and subject before decrypting, and refuses truncation.
        guard = self._pinned_guard("private.ledger.state", ledger, actor)
        entries = await self.ledger.list_entries(actor=actor, ledger=ledger, subject_key=subject_key,
                                                limit=MAX_STATE_ENTRIES, guard=guard)
        await run_personal_guard(guard)  # Policy/owner may change during the awaited DB read.
        state = derive_state(entries)
        result = {
            "deadlines": [{
                "subject_key": d.subject_key, "label": d.label, "candidate_entry_id": str(d.candidate_entry_id),
                "due_date": d.due_date, "status": d.status,
                "candidate_origin": "agent_observation" if d.candidate_actor_kind == "agent" else "user_entered",
                "completed_on": d.completed_on, "confirm_digest": d.confirm_digest,
                "needs_review": list(d.needs_review),
            } for d in state.deadlines],
            "inventory": [{
                "subject_key": i.subject_key, "label": i.label,
                "balances": [{"unit": unit, "balance": balance} for unit, balance in i.balances],
                "needs_review": list(i.needs_review),
            } for i in state.inventory],
        }
        return {"snapshot_digest": digest(result), **result}

    async def propose(self, *, evidence_ref, proposal, idempotency_key):
        kind = proposal.get("kind") if isinstance(proposal, dict) else None
        actor = await self._authorize_current("private.draft.propose", kind)
        guard = self._pinned_guard("private.draft.propose", kind, actor)
        result = await self.drafts.propose(actor=actor, evidence_ref=evidence_ref,
            proposal=normalize_proposal(proposal), idempotency_key=idempotency_key, guard=guard)
        await run_personal_guard(guard)
        return result
