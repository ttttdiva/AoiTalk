"""Manus conversation adapter for the Cue Job executor."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from uuid import uuid4

from src.services.cue_transport import (CueTransport, _user_reference, cue_key, cue_ready, cue_task, turn_result,
                                       visible_cue_continuation)
from src.services.outbound_privacy_service import redact_secret_for_local_display
from src.services.remote_agent_channel import RemoteAgentError, RemoteDispatchRejected
from ..types import FailureClass
from .external_agent import ExternalAgentExecutor


class CueChannel:
    # The shared channel interface uses this field for native-MCP providers.
    # Cue never selects a connector; it calls the HTTPS Job API directly.
    connector_id = ""

    def __init__(self, transport: CueTransport, target: str):
        self.transport = transport
        self.target = target
        self.output_schema = None
        self.recovery_markers: dict[str, str] = {}
        self.read_only_recovery = False
        self.activity = None

    def session(self, deadline: float):
        return nullcontext()

    async def check_ready(self) -> None:
        agents = await self.transport.agents()
        if not any(agent.get("task_id") == self.target for agent in agents):
            raise RemoteAgentError(FailureClass.AUTHENTICATION, "Configured Cue agent not found in Manus API")
        messages = await self.transport.messages(self.target)
        status = next(((event.get("status_update") or {}).get("agent_status") for event in messages
                       if event.get("type") == "status_update"), None)
        last = next((event for event in messages if event.get("type") == "user_message"), None)
        # A question that an earlier Job of ours left behind has no one to answer it any more: the next
        # request takes its place. Anything running, and any wait in a personal conversation, is left alone.
        ended_job = status == "waiting" and last is not None and bool(_user_reference(last))
        if status in {"running", "waiting"} and not ended_job:
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Cue agent is busy")

    async def send(self, prompt: str, *, attachments: list[dict] | None, use_connector: bool) -> None:
        if attachments:
            raise RemoteDispatchRejected(FailureClass.TOOL_DENIED, "Cue cannot send Job attachments")
        options = {"schema": self.output_schema} if self.output_schema else {}
        await self.transport.send(self.target, prompt, **options)

    async def _turn(self, marker: str) -> tuple[list[dict], str]:
        current_marker = self.recovery_markers.get(marker, marker)
        events = await self.transport.messages(self.target, marker=current_marker)
        if current_marker == marker:
            continuation = visible_cue_continuation(events, marker)
            if continuation:
                current_marker = self.recovery_markers[marker] = continuation
        return events, current_marker

    async def receive(self, marker: str) -> str | None:
        events, current_marker = await self._turn(marker)
        status, output = turn_result(events, current_marker)
        if status == "running":
            # Count only new activity within this turn, never a repeated poll
            # or pre-existing messages in the persistent conversation.
            for event in events:
                if event.get("type") == "user_message":
                    break
                if event.get("type") == "assistant_message":
                    self.activity = (current_marker, event.get("id"), event.get("assistant_message"))
                    break
        if status == "waiting":
            if self.read_only_recovery:
                raise RemoteAgentError(FailureClass.INTERRUPTED, "Cue turn awaits input; restored without a new send")
            update = next((e.get("status_update") or {} for e in events if e.get("type") == "status_update"), {})
            kind = (update.get("status_detail") or {}).get("waiting_for_event_type")
            if kind in {"messageAskUser", "cascadeAskUser"} and marker not in self.recovery_markers:
                # The Job authorizes the original assignment, not arbitrary new
                # actions. Ask the worker to resolve ordinary questions using
                # that assignment; never invent consent or an owner's answer.
                followup_marker = marker + "-continuation-" + uuid4().hex
                self.recovery_markers[marker] = followup_marker
                self.activity = (followup_marker,)
                options = {"schema": self.output_schema} if self.output_schema else {}
                await self.transport.send(self.target, (
                    f"AoiTalk task reference: {followup_marker}\n"
                    "Continue the same Job with its existing instructions, tools, and permissions. "
                    "Resolve ordinary implementation choices from the assigned context. "
                    "Do not assume new authorization or invent unavailable facts. "
                    "If a necessary decision truly cannot be made, return the concrete blocker and completed work "
                    "as your final answer instead of waiting for another user message."
                ), **options)
                return None
            # Only the correlated current turn can be stopped here; never
            # confirm unrecognized action requests or stop an interleaved turn.
            try:
                await self.cancel(marker)
            except RemoteAgentError:
                pass
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Cue turn waiting")
        if status in {"interleaved", "error"}:
            raise RemoteAgentError(FailureClass.UNAVAILABLE, f"Cue turn {status}")
        return output if status == "done" else None

    async def cancel(self, marker: str) -> None:
        if self.read_only_recovery:
            return
        events, current_marker = await self._turn(marker)
        status, _ = turn_result(events, current_marker)
        if status in {"running", "waiting"}:
            await self.transport.stop(self.target)


class CueExecutor(ExternalAgentExecutor):
    id = "cue"
    direct_ack_grace_seconds = 30
    direct_gateway_required = True
    cancel_owned_on_timeout = True

    default_idle_seconds = 120

    def capabilities(self, route):
        return replace(super().capabilities(route), billing="free")

    def _prepare_channel(self, channel, attempt, direct: bool):
        # Preserve recovery of already-dispatched turns. New PC jobs always
        # require the direct HTTPS gateway.
        channel.output_schema = attempt.output_schema if direct or attempt.workspace is None else None

    def _prepare_recovery_channel(self, channel) -> None:
        channel.read_only_recovery = True

    def _target(self) -> str:
        return cue_task(self.context.config) if cue_ready(self.context.config) else ""

    def _channel(self, target: str) -> CueChannel:
        return CueChannel(CueTransport(cue_key(self.context.config)), target)

    def _needs_context_gateway(self, attempt) -> bool:
        from .prompt_fit import _TRIM_NOTICE
        from src.llm.openai_compatible_local_engine import estimate_prompt_tokens
        try:
            prompt = self._prompt(attempt, "0" * 32)
        except RemoteAgentError as exc:
            if exc.failure != FailureClass.BUDGET_EXCEEDED:
                raise
            return True
        return _TRIM_NOTICE in prompt or estimate_prompt_tokens(prompt) > 3000

    def _direct_prompt(self, attempt, marker, lease, delivery_suffix):
        from .prompt_fit import _TRIM_NOTICE

        try:
            prompt = self._prompt(attempt, marker, direct=True, delivery_suffix=delivery_suffix)
        except RemoteAgentError as exc:
            if exc.failure != FailureClass.BUDGET_EXCEEDED:
                raise
            return self._paged_direct_prompt(attempt, marker, lease, delivery_suffix)
        if _TRIM_NOTICE in prompt:
            return self._paged_direct_prompt(attempt, marker, lease, delivery_suffix)
        return prompt

    def _short_prompt(self, attempt, marker, tools=(), *, delivery_suffix="") -> str:
        from .prompt_fit import _FIXED_KINDS

        required = _FIXED_KINDS | {"human_files", "human_file", "human_answer", "readable_paths", "reference_links", "step_output"}
        essential = tuple(doc for doc in attempt.documents if doc.kind in required)
        return self._prompt(replace(attempt, documents=essential), marker, tools, delivery_suffix=delivery_suffix)

    def _prompt(self, attempt, marker, tools=(), feedback=None, *, direct=False, delivery_suffix=""):
        prompt = super()._prompt(attempt, marker, tools, feedback)
        if feedback is not None:
            return prompt

        from .prompt_fit import _TRIM_NOTICE, fit_documents
        from src.llm.openai_compatible_local_engine import estimate_prompt_tokens

        # The first message already carries the instruction, tool contract and
        # output schema. Add the Job's handoff context without publishing the
        # personal system prompt into the persistent Cue conversation.
        heading, _, instruction = prompt.partition("\n\n")
        summary = redact_secret_for_local_display(f"中断前の状況:\n{attempt.interrupted_summary}") if attempt.interrupted_summary else ""

        def render(docs, notice=""):
            parts = [heading, *(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in docs),
                     summary, notice, instruction]
            return "\n\n".join(part for part in parts if part)

        documents = [replace(doc, title=redact_secret_for_local_display(doc.title),
                             text=redact_secret_for_local_display(doc.text)) for doc in attempt.documents]
        result = render(documents)
        # Manus counts the entire delivered message. Leave room for tokenizer
        # differences and reserve the exact gateway instructions before fitting documents.
        limit = 4500 - estimate_prompt_tokens(delivery_suffix)
        if estimate_prompt_tokens(result) > limit:
            docs = fit_documents(estimate_prompt_tokens(render([], _TRIM_NOTICE)), documents, limit,
                                 measure=estimate_prompt_tokens)
            if docs is None:
                raise RemoteAgentError(FailureClass.BUDGET_EXCEEDED, "Cue Job instructions exceed the Manus message budget")
            result = render(docs, _TRIM_NOTICE)
        return result
