from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import replace
import logging
import time

from .. import tool_evidence
from ..types import AttemptProgress, AttemptResult, FailureClass, SideEffects, Usage
from . import remote_worker_gateway as gateway
from .cli_base import CLIExecutor
from .result_submission import BROKER_UNAVAILABLE, LENT_TOKEN_META, LENT_TOOLS, TOOLS_UNREACHED, protected_progress, _redact

logger = logging.getLogger(__name__)


class NativeJobExecutor(CLIExecutor):
    """The provider manages the loop with its own tools."""

    async def _run_loop(self, handle, attempt, on_progress, resume):
        if self.tools != "native":
            return await super()._run_loop(handle, attempt, on_progress, resume)
        if (attempt.metadata or {}).get(LENT_TOOLS):
            return await run_lent_tools(self, handle, attempt, on_progress, resume)
        return await self._run_once(handle, attempt, on_progress, resume)


async def run_lent_tools(executor, handle, attempt, on_progress, resume):
    """The CLI works with its own tools and gets the named AoiTalk tools over MCP for this attempt."""
    from src.services.outbound_privacy_service import OutboundPrivacyGateway
    from .tool_bridge import build_job_registry

    registry, records = build_job_registry(attempt, executor.context), []
    tools = [tool for name in attempt.metadata[LENT_TOOLS] if (tool := registry.get(name)) is not None]

    async def progress(_message):
        """The CLI's own stream already tells what it does."""

    lease = gateway.Lease(
        attempt, executor.context, registry, tools, time.monotonic() + (attempt.budget.timeout_seconds or float("inf")),
        records, progress, OutboundPrivacyGateway(executor.context.config, user_id=attempt.owner_user_id, session_id=attempt.job_id))
    async with AsyncExitStack() as stack:
        try:
            token = await stack.enter_async_context(gateway.broker().open(lease))
        except (RuntimeError, OSError):
            logger.warning("Job broker could not start", exc_info=True)
            return AttemptResult("failed", "", None, (), Usage.known_zero(provider=executor.id, model=attempt.route.model),
                                 SideEffects.NONE, FailureClass.UNAVAILABLE, "AoiTalkの道具を渡せませんでした。",
                                 evidence={BROKER_UNAVAILABLE: True})
        result = await executor._run_once(
            handle, replace(attempt, metadata={**attempt.metadata, LENT_TOKEN_META: token}),
            protected_progress(on_progress, token), resume)
    if not lease.reached:  # The CLI started without them, so it could not do all that it was asked.
        result = replace(result, evidence={**(result.evidence or {}), TOOLS_UNREACHED: True})
    return _with_records(lease, result, records, token)


def _with_records(lease, result, records, token):
    """The tools the attempt used, and no trace of the credential."""
    evidence = dict(result.evidence or {})
    if records:
        merged = [*evidence.get("tool_calls", ()), *records]
        evidence["tool_calls"] = tool_evidence.limit_records(
            [dict(item, n=i) for i, item in enumerate(merged, 1)], tool_evidence.MAX_ATTEMPT_RECORDS)
    if lease.pending_calls:
        result = replace(result, status="failed", failure_class=FailureClass.UNAVAILABLE,
                         side_effects=SideEffects.STARTED, error_message="操作結果が不明です。再送前に状態を確認してください。")
    if lease.result_slot is not None:
        return lease.finish_result(replace(result, evidence=evidence), token)
    return replace(result, evidence=_redact(evidence, token), **{
        key: _redact(getattr(result, key), token) for key in
        ("output_text", "output_json", "final_message_text", "error_message", "resume_handle")
    })


async def run_direct_tools(executor, handle, attempt, on_progress, resume):
    """Lend the attempt's tools to an authorized local HTTP client."""
    # Never execute examples in a final report as text requests.
    if not attempt.tool_ids or attempt.workspace is None:
        return await executor._run_once(handle, attempt, on_progress, resume)
    initial = Usage.known_zero(provider=executor.id, model=attempt.route.model)
    if attempt.budget.measured_usage_exhausted(initial):
        return AttemptResult("failed", "", None, (), initial, SideEffects.NONE,
                             FailureClass.BUDGET_EXCEEDED, "明示された利用予算に達しました")
    registry, tools = gateway.offered_direct_tools(attempt, executor.context)
    if attempt.metadata.get("aoidots_native_host"):
        # A card's CLI has its own files and shell. It gets only what was lent to it on top.
        tools = [tool for tool in tools if tool.name in attempt.metadata.get(LENT_TOOLS, ())]
        if not tools:
            return await executor._run_once(handle, attempt, on_progress, resume)
    from src.services.outbound_privacy_service import OutboundPrivacyGateway

    records = []
    deadline = time.monotonic() + (attempt.budget.timeout_seconds or float("inf"))
    privacy = OutboundPrivacyGateway(executor.context.config, user_id=attempt.owner_user_id, session_id=attempt.job_id)

    async def progress(message):
        recent = tool_evidence.limit_records(records, tool_evidence.MAX_ATTEMPT_RECORDS)
        await report(AttemptProgress(summary=message, side_effects=SideEffects.STARTED,
                                     tool_records=tuple(recent), tool_calls=len(records)))

    lease = gateway.Lease(attempt, executor.context, registry, tools, deadline, records, progress, privacy)
    async with AsyncExitStack() as stack:
        try:
            token = await stack.enter_async_context(gateway.broker().open(lease))
        except (RuntimeError, OSError):
            logger.warning("Job broker could not start", exc_info=True)
            return AttemptResult("failed", "", None, (), initial, SideEffects.NONE,
                                 FailureClass.UNAVAILABLE, "追加ツールに接続できません。",
                                 evidence={BROKER_UNAVAILABLE: True})
        report = protected_progress(on_progress, token)
        prepared = lease.prepare_result()
        note = (f"\n追加のツールはローカルの HTTP クライアントで {gateway.local_job_url()} に POST してください。"
                'Content-Type: application/json。まず {"token":"' + token + '","action":"list"} で確認し、'
                '{"token":"' + token + '","action":"call","name":"ツール名","arguments":{},"request_id":"操作ごとの一意なID"}'
                " で呼び出します。token は今回限りで、回答に含めないでください。")
        current = replace(prepared, instruction=prepared.instruction + note)
        result = await executor._run_once(handle, current, report, resume)
    return _with_records(lease, result, records, token)
