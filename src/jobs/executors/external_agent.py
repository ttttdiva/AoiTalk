"""Execute correlated remote-message turns with durable dispatch and scoped Job tools."""
from __future__ import annotations

from .base import NextTurn

import asyncio
from abc import ABC, abstractmethod
from contextlib import AsyncExitStack
from dataclasses import replace
import json
import time
from uuid import uuid4

from src.services.remote_agent_channel import RemoteAgentChannel, RemoteAgentError, RemoteDispatchRejected, RemoteMessageTooLong
from src.services.outbound_privacy_service import PrivacyError, redact_secret_for_local_display
from ..types import (AttemptHandle, AttemptInput, AttemptProgress, AttemptResult,
                     ExecutorCapabilities, FailureClass, SideEffects, Usage)
from .external_agent_files import (
    file_request, offered_filesystem_tools, perform_file_request, remote_tool_value, withheld_tool_feedback,
)
from .live_dispatch_policy import ModelSendBlocked, require_model_send
from .remote_worker_gateway import Lease, broker, connection_instruction, offered_direct_tools, public_origin
from .tool_bridge import ToolCallOutcome, invoke_job_tool, execute_text_call
from src.tools.adapters import CLIAdapter

_locks: dict[str, asyncio.Lock] = {}


class ExternalAgentExecutor(NextTurn, ABC):
    id: str
    # A provider may require a grace period while it prepares direct workspace operations.
    direct_ack_grace_seconds = 0
    tool_example = '{"file_tool":"tool_name","arguments":{...}}'
    # This provider uses the structured file request even without workspace grants.
    reserves_file_request = False
    local_queue_tools = False
    default_timeout_seconds = 900
    default_idle_seconds = None
    direct_gateway_required = False
    cancel_owned_on_timeout = False

    def __init__(self, context):
        self.context = context
        self.attempts: dict[str, AttemptInput] = {}

    def capabilities(self, route):
        direct = bool(public_origin(self.id))
        # Only these transports use offered_direct_tools and the host's
        # attempt-scoped registry. A provider never receives native PC access.
        scoped = direct or self.local_queue_tools
        return ExecutorCapabilities(
            tools="mcp" if direct else "text_loop", resumable=True, sandbox=False,
            workspace_write=scoped, usage_reporting=False, quota_scope=self.id, billing="subscription",
            structured_output=True, command_evidence=direct, scoped_parallel_read=scoped,
            scoped_workspace_write=scoped, job_tools="all" if scoped else "workspace",
        )

    async def start(self, attempt):
        self.attempts[attempt.attempt_id] = attempt
        return AttemptHandle(attempt.attempt_id, self.id, {"marker": uuid4().hex, "phase": "new", "round": 0, "records": []})

    @abstractmethod
    def _target(self) -> str: ...

    @abstractmethod
    def _channel(self, target: str) -> RemoteAgentChannel: ...

    def _prepare_channel(self, channel, attempt, direct: bool):
        pass

    def _prepare_recovery_channel(self, channel: RemoteAgentChannel) -> None:
        pass

    def _gateway_tools(self, tools):
        return tools

    async def _initial_inputs(self, attempt: AttemptInput) -> list[dict]:
        return []

    def _failed(self, failure, message, state, side=SideEffects.NONE, text="", *, owner_action=None):
        return AttemptResult("failed", text, None, (), Usage() if side != SideEffects.NONE else Usage.known_zero(),
                             side, failure, message, resume_handle=state if side != SideEffects.NONE else None, evidence={"tool_calls": state.get("records", []), **({"owner_action": owner_action} if owner_action else {})})

    def _prompt(self, attempt, marker, tools=(), feedback=None, *, direct=False, delivery_suffix=""):
        if feedback is None:
            parts = [str(redact_secret_for_local_display(attempt.instruction))]
            if tools:
                if attempt.workspace:
                    parts.append("Your assigned Windows workspace is " + attempt.workspace.path +
                                 ". Do not use the cloud VM for these files. Use only the listed AoiTalk tools. For scripts, tests and checks, use the listed tools and select their workspace inputs explicitly.")
                parts.append(CLIAdapter.to_prompt_text(list(tools)).split("[TOOL_CALL:")[0])
                parts.append(f'Return exactly one JSON object {self.tool_example} for each tool call. '
                             'AoiTalk will return the actual result. Do not claim that a file was modified until you receive that result.')
            if attempt.metadata.get("required_workspace_checks"):
                parts.append("Requested PC checks: " +
                             ", ".join(attempt.metadata["required_workspace_checks"]))
        else:
            parts = ["Continue the same assignment. Actual AoiTalk tool result:\n" + feedback,
                     f'For another tool call return one JSON object {self.tool_example}. Otherwise return the final answer.']
        parts.insert(0, f"AoiTalk task reference: {marker}")
        return "\n\n".join(p for p in parts if p)

    def _short_prompt(self, attempt, marker, tools=(), *, delivery_suffix="") -> str | None:
        return None

    def _context_documents(self, attempt):
        return attempt.documents

    def _paged_direct_prompt(self, attempt, marker, lease, delivery_suffix):
        # Keep the original instruction, handoff and documents intact.
        # The private persona/system prompt has never been part of this channel.
        parts = [attempt.instruction]
        if attempt.interrupted_summary:
            parts.append("Interrupted work:\n" + attempt.interrupted_summary)
        parts.extend(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in self._context_documents(attempt))
        content = redact_secret_for_local_display("\n\n".join(parts))
        if len(content) > 768000:
            raise RemoteAgentError(FailureClass.BUDGET_EXCEEDED, "Job context exceeds remote context transfer limit")
        lease.context_pages = tuple(content[i:i+6000] for i in range(0, len(content), 6000))
        compact = replace(attempt, instruction=(
            f"Read the complete assigned Job via read_job_context (pages 1-{len(lease.context_pages)}) "
            "using the Job Gateway below. Read all pages, then perform the assignment and return the required final answer. "
            "Do not substitute a summary for the original instructions."
        ), documents=(), interrupted_summary=None, output_schema=None)
        return self._prompt(compact, marker, direct=True, delivery_suffix=delivery_suffix)

    def _needs_context_gateway(self, attempt) -> bool:
        return False

    def _direct_prompt(self, attempt, marker, lease, delivery_suffix):
        return self._prompt(attempt, marker, direct=True, delivery_suffix=delivery_suffix)

    def _direct_short_prompt(self, attempt, marker, lease, delivery_suffix):
        if lease.context_pages:
            return None
        return self._paged_direct_prompt(attempt, marker, lease, delivery_suffix)

    async def wait(self, handle, *, on_progress):
        attempt = self.attempts.pop(handle.attempt_id)
        return await self._run(handle, attempt, on_progress)

    async def resume(self, handle, attempt, *, on_progress):
        # On recovery, poll the recorded request only. Never repeat a POST or tap.
        if (handle.executor != self.id or handle.state.get("phase") not in ("dispatching", "sent")
                or not handle.state.get("target") or not isinstance(handle.state.get("marker"), str)
                or not handle.state["marker"].strip()):
            return self._failed(FailureClass.INTERRUPTED, "No matching remote dispatch",
                                dict(handle.state), SideEffects.STARTED)
        return await self._run(handle, attempt, on_progress, recovering=True)

    def can_detach(self, attempt, state):
        return (attempt.workspace is None and not self.reserves_file_request
                and state.get("phase") == "sent" and not state.get("remote_gateway")
                and bool(state.get("target") and state.get("marker")))

    async def _run(self, handle, attempt, on_progress, recovering=False):
        state = dict(handle.state)
        side = SideEffects.STARTED if state.get("phase") != "new" else SideEffects.NONE
        target = self._target()
        if not target:
            return self._failed(FailureClass.AUTHENTICATION, "接続が切れているか、設定が終わっていません。つなぎ直すと使えます。", state, side)
        if state.get("target") and state["target"] != target:
            return self._failed(FailureClass.UNAVAILABLE, "Remote target changed; refusing to send again", state, SideEffects.STARTED)
        if state.get("phase") == "tool_running":
            return self._failed(FailureClass.INTERRUPTED, "File operation outcome uncertain; not repeating it", state, side)
        state["records"] = list(state.get("records", []))
        state["target"] = target
        needs_gateway = attempt.workspace is not None or self._needs_context_gateway(attempt)
        offer_job_tools = bool(attempt.tool_ids)
        from .result_submission import submission_schema
        has_result = submission_schema(attempt) is not None
        direct_url = public_origin(self.id) if needs_gateway or offer_job_tools or has_result else ""
        if self.direct_gateway_required and needs_gateway and not direct_url and not recovering:
            return self._failed(FailureClass.UNAVAILABLE, "Direct Job Gateway is not configured", state, side)
        if recovering and state.get("remote_gateway"):
            return self._failed(FailureClass.INTERRUPTED, "Direct Gateway lease ended on restart; the old request will not be resent", state, side)
        # Preserve legacy in-flight attempts on recovery; never change their protocol.
        if recovering:
            direct_url = ""
        registry, tools = await asyncio.to_thread(offered_direct_tools if direct_url or self.local_queue_tools else offered_filesystem_tools, attempt, self.context)
        if direct_url:
            tools = self._gateway_tools(tools)
            if not needs_gateway and not tools and not has_result:
                direct_url = ""
        direct_token = ""
        tool_by_name = {tool.name: tool for tool in tools}
        rounds = attempt.budget.max_tool_rounds
        from src.services.outbound_privacy_service import OutboundPrivacyGateway
        gateway = OutboundPrivacyGateway(self.context.config, user_id=attempt.owner_user_id, session_id=attempt.job_id)

        async def progress(message):
            await on_progress(AttemptProgress(message, side_effects=side, resume_handle={**state, "records": list(state["records"])},
                                              tool_calls=len(state["records"]), tool_records=tuple(state["records"])))

        async def dispatch(prompt, delivery_suffix="", *, shorten=None, withheld_prompt=None):
            require_model_send(self.context.config, attempt)
            nonlocal side
            payload = {"prompt": prompt}
            if state["phase"] == "new":
                inputs = await self._initial_inputs(attempt)
                if inputs:
                    payload["attachments"] = inputs
            try:
                protected = await gateway.protect(payload, provider=self.id, source_kind="external_agent_job")
            except PrivacyError:
                if withheld_prompt is None:
                    raise
                protected = await gateway.protect({"prompt": withheld_prompt}, provider=self.id, source_kind="external_agent_job")
            attachments = protected.payload.get("attachments")
            if "attachments" in payload and (not isinstance(attachments, list) or len(attachments) != len(inputs)):
                raise RemoteAgentError(FailureClass.TOOL_DENIED, "Outbound policy did not retain all Job inputs")
            previous_phase, previous_side = state["phase"], side
            state["phase"] = "dispatching"
            side = SideEffects.STARTED
            await progress(f"{self.id}: dispatching")
            async def send(message):
                nonlocal side
                try:
                    require_model_send(self.context.config, attempt)
                    if turn:
                        await turn.sending(state["marker"])
                        # The shared reservation can wait after the local check.
                        require_model_send(self.context.config, attempt)
                    await channel.send(message, attachments=attachments, use_connector=bool(direct_token and channel.connector_id))
                except (RemoteDispatchRejected, ModelSendBlocked):
                    state["phase"], side = previous_phase, previous_side
                    if turn:
                        turn.pending = False
                    raise

            try:
                await send(protected.payload["prompt"] + delivery_suffix)
            except RemoteMessageTooLong:
                shorter = shorten() if shorten is not None else None
                if not shorter or len(shorter) >= len(prompt):
                    state["phase"], side = previous_phase, previous_side
                    raise
                try:
                    protected = await gateway.protect({"prompt": shorter}, provider=self.id, source_kind="external_agent_job")
                    state["phase"], side = "dispatching", SideEffects.STARTED
                    await send(protected.payload["prompt"] + delivery_suffix)
                except RemoteMessageTooLong:
                    state["phase"], side = previous_phase, previous_side
                    raise
            state["phase"] = "sent"
            await progress(f"{self.id}: sent")
        lock = _locks.setdefault(self.id + ":" + target, asyncio.Lock())
        # edition:personal begin personal-ai
        from src.services.shared_resources import boundary
        from src.services.shared_resources.remote_turn import remote_turn

        # Job-bound VM channels replace the process-local mutex with the shared
        # queue. Standalone transport clients still serialize their own calls.
        if self.id in {"pickle", "cue", "claude_duet"} and boundary._context.get() is not None:
            lock = remote_turn(self.id, self.context.config, target, state)
        # edition:personal end personal-ai
        channel = self._channel(target)
        try:
            async with lock as turn, AsyncExitStack() as stack:
                deadline = time.monotonic() + (attempt.budget.timeout_seconds or self.default_timeout_seconds)
                if direct_url:
                    lease = Lease(attempt, self.context, registry, tools, deadline, state["records"], progress, gateway)
                    attempt = lease.prepare_result()
                self._prepare_channel(channel, attempt, bool(direct_url))
                if recovering:
                    self._prepare_recovery_channel(channel)
                await stack.enter_async_context(channel.session(deadline))
                if side == SideEffects.NONE:
                    if recovering:
                        return self._failed(FailureClass.INTERRUPTED, "No persisted remote dispatch", state)
                    await channel.check_ready()
                    delivery_suffix = ""
                    if direct_url:
                        try:
                            direct_token = await stack.enter_async_context(broker().open(lease))
                        except (RuntimeError, OSError):
                            return self._failed(FailureClass.UNAVAILABLE, "Local Gateway job broker could not start", state, side)
                        state["remote_gateway"] = True
                        delivery_suffix = "\n\n" + connection_instruction(
                            self.id, direct_url, direct_token, attempt.workspace.path if attempt.workspace else None,
                            bool(channel.connector_id), tool_names=tuple(tool.name for tool in lease.tools))
                        from .tool_bridge import job_command_environment_note
                        host_note = job_command_environment_note(attempt, self.context) if attempt.workspace else ""
                        if host_note:
                            delivery_suffix += "\n\n" + host_note
                    prompt_tools = () if direct_url else tools
                    if direct_url:
                        prompt = (self._direct_prompt(attempt, state["marker"], lease, delivery_suffix)
                                  if attempt.workspace or not needs_gateway else self._paged_direct_prompt(attempt, state["marker"], lease, delivery_suffix))
                        shorten = lambda: self._direct_short_prompt(attempt, state["marker"], lease, delivery_suffix)
                    else:
                        prompt = self._prompt(attempt, state["marker"], prompt_tools)
                        shorten = lambda: self._short_prompt(attempt, state["marker"], prompt_tools)
                    await dispatch(prompt, delivery_suffix, shorten=shorten)
                from ..response_timeout import response_timeout_seconds, timeout_result
                idle = self.default_idle_seconds
                if idle:
                    idle = response_timeout_seconds(self.id) or idle
                activity = None
                active_at = time.monotonic()
                last_progress = 0.0
                provisional_done_at = None
                while time.monotonic() < deadline:
                    marker = state["marker"]
                    output = await channel.receive(marker)
                    if turn and output:
                        turn.pending = False
                    if idle:
                        observed = (marker, getattr(channel, "activity", None), len(state["records"]))
                        if direct_url:
                            observed += (len(lease.context_receipts), len(lease.receipts))
                        if output or activity != observed or (direct_url and lease.lock.locked()):
                            if turn and not recovering and activity != observed and (output or observed[1] is not None):
                                await turn.section.progress()
                            activity, active_at = observed, time.monotonic()
                        elif time.monotonic() - active_at >= idle:
                            try:
                                await channel.cancel(marker)
                            except RemoteAgentError:
                                pass
                            return replace(timeout_result(idle, side_effects=side,
                                           extra_evidence={"tool_calls": state["records"]}), resume_handle=state)
                    if output:
                        if direct_url and attempt.workspace is not None and self.direct_ack_grace_seconds and not state["records"]:
                            # Acknowledgment can precede the first workspace receipt.
                            if provisional_done_at is None:
                                provisional_done_at = time.monotonic()
                            if time.monotonic() - provisional_done_at < self.direct_ack_grace_seconds:
                                await asyncio.sleep(3)
                                continue
                        if direct_token:
                            output = output.replace(direct_token, "[expired Job token]")
                        output = gateway.restore(output)
                        call = None
                        outcome = None
                        if not direct_url and (attempt.workspace is not None or self.reserves_file_request):
                            try:
                                call = file_request(output)
                            except ValueError as exc:
                                outcome = ToolCallOutcome.rejected(str(exc))
                        if call is not None or outcome is not None:
                            name, args = (call["name"], call["args"]) if call is not None else ("file_tool", {})
                            if outcome is None:
                                if name not in tool_by_name:
                                    outcome = ToolCallOutcome.rejected("Filesystem tool not granted")
                                elif rounds is not None and state.get("round", 0) >= rounds:
                                    outcome = ToolCallOutcome.rejected("Job tool budget exhausted")
                                else:
                                    require_model_send(self.context.config, attempt)
                                    previous_tool_phase = state["phase"]
                                    state["phase"] = "tool_running"
                                    await progress(f"{self.id}: file operation starting")
                                    try:
                                        require_model_send(self.context.config, attempt)
                                    except ModelSendBlocked:
                                        state["phase"] = previous_tool_phase
                                        raise
                                    outcome = await invoke_job_tool(
                                        lambda: self._perform_tool_request(registry, tools, attempt, call),
                                        side_effect=getattr(tool_by_name[name], "side_effect", None),
                                        attempt=attempt, context=self.context, tool_name=name, arguments=args,
                                    )
                                    state["round"] = state.get("round", 0) + 1
                            state["records"].append(outcome.record(len(state["records"]) + 1, name, args))
                            await progress(f"{self.id}: file operation {name}")
                            state["marker"] = uuid4().hex
                            withheld = json.dumps(withheld_tool_feedback(outcome), ensure_ascii=False)
                            try:
                                feedback = {"name": name, **outcome.feedback()}
                                if "result" in feedback:
                                    feedback["result"] = remote_tool_value(feedback["result"])
                                feedback = redact_secret_for_local_display(feedback)
                                payload = json.dumps(feedback, ensure_ascii=False, default=str)
                                if len(payload) > 6000 and "result" in feedback:
                                    feedback["result"] = str(feedback["result"])[:2500]
                                    feedback["result_truncated"] = True
                                    payload = json.dumps(feedback, ensure_ascii=False, default=str)
                            except (PrivacyError, TypeError, ValueError, RecursionError):
                                payload = withheld
                            await dispatch(self._prompt(attempt, state["marker"], tools, payload),
                                           withheld_prompt=self._prompt(attempt, state["marker"], tools, withheld))
                            continue
                        if direct_url:
                            # Close before evaluating results. The token cannot
                            # authorize another operation after the final answer.
                            lease.closed = True
                            async with lease.lock:
                                pass
                        result = AttemptResult("succeeded", output, None, (), Usage(), SideEffects.COMMITTED,
                                               resume_handle=dict(state), evidence={"tool_calls": state["records"]})
                        return lease.finish_result(result, direct_token) if direct_url else result
                    if time.monotonic() - last_progress >= 20:
                        await progress(f"{self.id}: awaiting result")
                        last_progress = time.monotonic()
                    await asyncio.sleep(5)
                if self.cancel_owned_on_timeout and side != SideEffects.NONE:
                    try:
                        await channel.cancel(state["marker"])
                    except RemoteAgentError:
                        pass
                return self._failed(FailureClass.TIMEOUT if side != SideEffects.NONE else FailureClass.TIMEOUT_PRE_EFFECT,
                                    f"{self.id} response timed out", state, side)
        except ModelSendBlocked as exc:
            failed = self._failed(FailureClass.UNAVAILABLE, "AoiDots model route no longer permits a new send", state, side)
            return replace(failed, evidence={**failed.evidence, "dispatch_block_reason": exc.reason, "new_model_send_blocked": True})
        except RemoteAgentError as exc:
            return self._failed(exc.failure, str(exc), state, side, owner_action=exc.owner_action)
        except PrivacyError:
            return self._failed(FailureClass.TOOL_DENIED, "Outbound privacy policy did not permit this request", state, side)

    async def _perform_tool_request(self, registry, tools, attempt, call):
        if self.local_queue_tools:
            from .external_agent_files import FILE_TOOLS, WORKSPACE_CHECK_TOOLS
            if call["name"] not in FILE_TOOLS | WORKSPACE_CHECK_TOOLS:
                return await execute_text_call(registry, attempt, call, self.context)
        return await perform_file_request(registry, tools, attempt, self.context, call)

    async def cancel(self, handle):
        state = handle.state
        if state.get("phase") not in {"sent", "dispatching"}:
            return
        target = self._target()
        if target and state.get("target") == target:
            try:
                await self._channel(target).cancel(state["marker"])
            except RemoteAgentError:
                pass
