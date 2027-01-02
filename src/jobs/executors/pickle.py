"""Pickle worker through the private Google Sheets task queue."""
from __future__ import annotations

import asyncio
from dataclasses import replace

from src.services.outbound_privacy_service import redact_secret_for_local_display
from src.services.pickle_transport import PickleTransport, pickle_ready, pickle_target
from ..types import FailureClass, SideEffects
from .external_agent import ExternalAgentExecutor
from .pickle_inputs import pickle_input_payload
from .tool_bridge import job_command_environment_note


class PickleChannel:
    connector_id = ""

    def __init__(self, transport: PickleTransport):
        self.transport = transport

    @property
    def activity(self):
        return self.transport.claimed_marker

    def session(self, deadline: float):
        return self.transport.session(deadline)

    async def check_ready(self) -> None:
        await asyncio.to_thread(self.transport.preflight)

    async def send(self, prompt, *, attachments=None, use_connector=False):
        if attachments:
            await asyncio.to_thread(self.transport.send, prompt, attachments)
        else:
            await asyncio.to_thread(self.transport.send, prompt)

    async def receive(self, marker):
        return await asyncio.to_thread(self.transport.result, marker)

    async def cancel(self, marker):
        await asyncio.to_thread(self.transport.cancel, marker)


class PickleExecutor(ExternalAgentExecutor):
    id = "pickle"
    reserves_file_request = True
    local_queue_tools = True
    default_timeout_seconds = 3600
    # One five-minute monitor cycle plus two Sheets polling intervals.
    default_idle_seconds = 330
    cancel_owned_on_timeout = True

    async def resume(self, handle, attempt, *, on_progress):
        marker = handle.state.get("marker")
        if (handle.executor == self.id and handle.state.get("phase") == "withdrawn"
                and handle.state.get("target") and isinstance(marker, str) and marker.strip()):
            # A withdrawn receipt is terminal, not a missing/unknown dispatch.
            # _run returns before creating a channel or reading the old row.
            return await self._run(handle, attempt, on_progress, recovering=True)
        return await super().resume(handle, attempt, on_progress=on_progress)

    async def _run(self, handle, attempt, on_progress, recovering=False):
        if handle.state.get("phase") == "withdrawn":
            return self._failed(FailureClass.UNAVAILABLE, "Pickle turn already withdrawn",
                                handle.state, SideEffects.STARTED)
        result = await super()._run(handle, attempt, on_progress, recovering=recovering)
        # A late Result may contain a local tool request. Once we hand off,
        # never resume that marker, even if Sheets cancellation was uncertain.
        if result.resume_handle and (result.evidence.get("response_timeout")
                                     or result.failure_class == FailureClass.TIMEOUT):
            result = replace(result, resume_handle={**result.resume_handle, "phase": "withdrawn"})
        return result

    def capabilities(self, route):
        return replace(super().capabilities(route), billing="free",
                       command_evidence=True)

    def _target(self):
        return pickle_target(self.context.config) if pickle_ready(self.context.config) else ""

    def _channel(self, target):
        return PickleChannel(PickleTransport(target))

    async def _initial_inputs(self, attempt):
        return await asyncio.to_thread(pickle_input_payload, attempt)

    def _context_documents(self, attempt):
        return ()  # Only the attached files travel, in the input payload.

    def _prompt(self, attempt, marker, tools=(), feedback=None, *, direct=False, delivery_suffix=""):
        prompt = super()._prompt(attempt, marker, tools, feedback)
        reference, _, body = prompt.partition("\n")
        prompt = f"{reference}\nAoiTalk attempt: {attempt.attempt_id}\n{body}"
        if feedback is not None:
            prompt += "\n\nOriginal assignment: " + redact_secret_for_local_display(attempt.instruction)
            prompt += "\nContinue using only the preceding task rows for this same AoiTalk attempt if needed."
        note = job_command_environment_note(attempt, self.context) if attempt.workspace else ""
        if note:
            prompt += "\n\n" + note
        return prompt + ("\n\nWrite your exact answer into the Result cell. "
                         "For a local workspace operation, write one file_tool JSON object "
                         "using the offered tools. Wait for the next correlated task row for "
                         "the actual tool result. Do not claim unverified local operations.")
