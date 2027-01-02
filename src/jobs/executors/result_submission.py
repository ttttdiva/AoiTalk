"""Attempt-local result receipts. Submission does not write any domain data.

The existing controller still validates and settles the result under its Job
lease, then applies Docs/Task/memory changes via the existing authorized paths.
The loopback broker grants only this one result slot, not host or user access.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
import time
from typing import Any, Awaitable, Callable, Mapping

from jsonschema import ValidationError, SchemaError, validate

from ..types import AttemptInput, AttemptResult, FailureClass, SideEffects, Usage

logger = logging.getLogger(__name__)

JOB_BROKER_PORT = 8769
#: Evidence of a host-side outage: the Job broker did not start and nothing was sent.
BROKER_UNAVAILABLE = "job_broker_unavailable_before_send"
TOOL_NAME = "submit_job_result"
TOKEN_ENV = "AOITALK_JOB_RESULT_TOKEN"
TOKEN_META = "structured_result_token"
#: The AoiTalk tools a CLI gets besides its own, by name, and the credential of the lease that carries them.
LENT_TOOLS = "lent_tools"
TOOLS_UNREACHED = "lent_tools_unreached"
LENT_TOKEN_ENV = "AOITALK_LENT_TOOLS_TOKEN"
LENT_TOKEN_META = "lent_tools_token"
MAX_BYTES = 1024 * 1024


def submission_schema(attempt: AttemptInput) -> Mapping[str, Any] | None:
    return getattr(attempt, "output_schema", None)


_SAFE_REJECTION_FIELDS = frozenset({
    "steps", "kind", "metadata", "policy_role", "required_capabilities",
    "resume_steps", "replacements", "depends_on", "completion", "verification_passed",
    "remaining", "scope_reason", "summary", "handoff", "publication", "evidence",
})
_SAFE_REJECTION_RULES = frozenset({
    "additionalProperties", "allOf", "anyOf", "const", "enum", "maxItems", "maxLength",
    "maximum", "minItems", "minLength", "minimum", "oneOf", "pattern", "required",
    "type", "uniqueItems",
})


def _schema_rejection_hint(error: ValidationError) -> str:
    # The exception's message/instance contain untrusted submitted values.
    # Even schema property names can be caller-defined: use product-owned
    # field names and validator keywords only, never copy arbitrary paths.
    rule = error.validator if error.validator in _SAFE_REJECTION_RULES else None
    fields = [part for part in error.absolute_schema_path if part in _SAFE_REJECTION_FIELDS][-4:]
    path = ".".join(fields)
    detail = " / ".join(part for part in (path, rule) if part)
    return f"提出形式の不一致: {detail}。" if detail else "提出形式が指定スキーマに一致しません。"


class ResultEnvelopeRejected(ValueError):
    """The outer tool arguments were rejected before receiving a result."""


@dataclass
class ResultSlot:
    schema: Mapping[str, Any]
    deadline: float
    rejected: bool = False
    rejection_hint: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: bool = False
    value: dict[str, Any] | None = None
    digest: str | None = None
    on_received: Callable[[str], Awaitable[None]] | None = None

    def definition(self):
        from src.tools.core import ToolDefinition, ToolParam

        return ToolDefinition(
            name=TOOL_NAME, description="Submit the assigned result for controller validation; no domain writes.",
            function=self.submit,
            parameters=[ToolParam("result", "object", schema=dict(self.schema))],
        )

    def describe_rejection(self, message: str, *, invalid_json: bool = False) -> str:
        hint = ("提出ツールの引数を有効なJSONオブジェクトにしてください。" if invalid_json
                else self.rejection_hint)
        return f"{message} {hint}" if hint else message

    def submit_arguments(self, args: dict) -> dict:
        if not isinstance(args, dict) or set(args) != {"result"}:
            self.rejected = True
            self.rejection_hint = "結果は result 引数だけに入れてください。"
            raise ResultEnvelopeRejected("Only the result argument is allowed")
        return self.submit(args["result"])

    async def dispatch(self, payload: dict) -> dict:
        async with self.lock:
            if self.closed or time.monotonic() >= self.deadline:
                raise PermissionError("Job result lease is no longer active")
            if set(payload) != {"action", "result"} or payload.get("action") != "submit_result":
                raise PermissionError("Only submission of this attempt's result is allowed")
            receipt = self.submit(payload["result"])
            if self.on_received is not None:
                await self.on_received(receipt["receipt"])
            return receipt

    def submit(self, value: Any) -> dict:
        self.rejected = True
        self.rejection_hint = None
        if self.closed or time.monotonic() >= self.deadline:
            raise PermissionError("Job result lease is no longer active")
        if not isinstance(value, dict):
            self.rejection_hint = "result はオブジェクトである必要があります。"
            raise ValueError("Result must be an object")
        try:
            encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
            if len(encoded.encode("utf-8")) > MAX_BYTES:
                raise ValueError("Result exceeds size limit")
            validate(value, self.schema)
        except ValidationError as exc:
            self.rejection_hint = _schema_rejection_hint(exc)
            raise ValueError("Result does not match the assigned schema") from exc
        except SchemaError as exc:
            raise ValueError("Result does not match the assigned schema") from exc
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        # A later valid submission replaces the earlier one. The controller
        # applies only the final result after the normal fenced settlement.
        self.value = json.loads(encoded)
        self.digest = digest
        self.rejected = False
        return {"success": True, "receipt": digest, "state": "received_for_validation"}


def make_slot(schema: Mapping[str, Any], timeout: float | None = None) -> ResultSlot:
    return ResultSlot(schema, time.monotonic() + (timeout if timeout is not None else float("inf")))


def attempt_slot(attempt: AttemptInput) -> ResultSlot | None:
    schema = submission_schema(attempt)
    if schema is None:
        return None
    return make_slot(schema, attempt.budget.timeout_seconds)


def prepare_attempt(attempt: AttemptInput, channel: str, token: str = "") -> AttemptInput:
    schema = submission_schema(attempt)
    if schema is None:
        return attempt
    if channel == "mcp":
        transport = "aoitalk_result の submit_job_result ツールを実際に呼び出し、result 引数に提出データを渡してください。"
    elif channel == "http":
        from .remote_worker_gateway import local_job_url
        transport = (
            "接続済みの依頼者PC上のHTTPクライアントで、次のループバックURLにPOSTしてください。"
            "既存のPC接続機能を使います。"
            f" URL: {local_job_url()}、Content-Type: application/json。"
            'リクエスト本文: {"token":"' + token + '","action":"submit_result","result":<提出データのオブジェクト>}。'
            "token は自動発行済みの提出先識別用認証情報です。"
        )
    elif channel == "gateway":
        transport = "Job Gateway の submit_job_result を実際に呼び出し、result 引数に提出データを渡してください。"
    elif channel == "opencode":
        transport = "aoidots_submit_job_result を実際に呼び出し、result 引数に提出データを渡してください。"
    else:
        raise ValueError("unknown result channel")
    rule = "【結果の提出】作業と検証を終えたら、" + transport
    if channel == "gateway":
        rule += "未受領の外形拒否として明示的に訂正を案内された場合だけ、作業を繰り返さず、結果提出だけを新しいrequest_idで一度訂正してください。"
    rule += "最終回答は自然文で報告できます。本文は提出として扱いません。提出不能・結果不明時は再送せず、その旨を明示してください。"
    if channel != "opencode":
        rule += "\nresult 引数のスキーマ: " + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    instruction = attempt.instruction or ""
    return replace(
        attempt, output_schema=None,
        instruction=instruction + "\n\n" + rule,
        metadata={**attempt.metadata, "structured_result_channel": channel,
                  **({TOKEN_META: token} if channel == "mcp" else {})},
    )


def submission_failure(channel: str, message: str, result: AttemptResult | None = None, *,
                       unresolved: bool = False) -> AttemptResult:
    if result is None:
        result = AttemptResult("failed", "", None, (), Usage.known_zero(), SideEffects.NONE)
    evidence = dict(result.evidence or {})
    if unresolved:
        evidence["remote_turn_unresolved"] = True
    evidence.pop("structured_result_receipt", None)
    failure = FailureClass.INVALID_OUTPUT if evidence.get("result_unaccepted") else FailureClass.UNAVAILABLE
    return replace(result, status="failed", failure_class=failure,
                   error_message=message, output_json=None,
                   evidence={**evidence, "structured_result_channel": channel,
                             "structured_result_failed": True})


def broker_unavailable(channel: str, message: str) -> AttemptResult:
    return submission_failure(channel, message, AttemptResult(
        "failed", "", None, (), Usage.known_zero(), SideEffects.NONE, evidence={BROKER_UNAVAILABLE: True}))


def finish(slot: ResultSlot, result: AttemptResult, *, channel: str, records=None) -> AttemptResult:
    evidence = {**(result.evidence or {}), "structured_result_channel": channel}
    evidence.pop("structured_result_receipt", None)
    if not result.succeeded:
        return replace(result, evidence=evidence, output_json=None)
    if slot.rejected:
        return submission_failure(channel, slot.describe_rejection("提出データを受理できませんでした。"),
                                  replace(result, evidence={**evidence, "result_unaccepted": True}))
    if slot.value is not None and slot.digest is not None:
        evidence["structured_result_receipt"] = slot.digest
        # The submitted object stays on the step as its structured result;
        # the controller reads it from there (agent_submit retry context).
        return replace(result, output_json=slot.value, evidence=evidence)
    return submission_failure(channel, "結果提出の受領証を確認できません。提出は未確認です。", result)


def _redact(value: Any, token: str) -> Any:
    if isinstance(value, str):
        return value.replace(token, "[temporary-result-token]")
    if isinstance(value, Mapping):
        return {_redact(k, token): _redact(v, token) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, token) for v in value]
    if isinstance(value, tuple):
        return tuple(_redact(v, token) for v in value)
    return value


def codex_progress(callback, slot, token):
    """Record the broker receipt before returning it to the submitting CLI."""
    from ..types import AttemptProgress

    async def received(digest):
        await callback(AttemptProgress("提出を受領し、CLIの終了を待っています", cli_submission_digest=digest))

    slot.on_received = received
    return protected_progress(callback, token)


def protected_progress(callback, token: str):
    async def report(progress):
        # Prompts, provider echoes and resume state can be recorded by the engine.
        await callback(replace(progress, **{
            name: _redact(getattr(progress, name), token) for name in (
                "summary", "partial_output", "prompt_text", "prompt_manifest",
                "transcript", "resume_handle", "tool_records", "tool_denials",
            )
        }))
    return report


@asynccontextmanager
async def direct_submission(attempt: AttemptInput, channel: str):
    """Open the receipt slot before dispatch. Never dispatch a schema on broker failure."""
    from contextlib import AsyncExitStack
    from .remote_worker_gateway import broker

    slot = attempt_slot(attempt)
    if slot is None:
        raise ValueError("a result schema is required")
    async with AsyncExitStack() as stack:
        try:
            token = await stack.enter_async_context(broker().open(slot))
        except (OSError, RuntimeError):
            logger.warning("Job broker could not start (port %s)", JOB_BROKER_PORT, exc_info=True)
            yield None
            return
        yield prepare_attempt(attempt, channel, token), slot, token


def complete_direct(slot: ResultSlot, result: AttemptResult, channel: str, token: str) -> AttemptResult:
    # An accidentally echoed credential must never be applied as a memory or
    # written to the persistent result/transcript. Do not rewrite a submitted
    # schema value silently; reject it if it contains the transient token.
    contains_token = slot.value is not None and token in json.dumps(slot.value, ensure_ascii=False)
    result = replace(result, output_text=_redact(result.output_text, token),
                     output_json=_redact(result.output_json, token),
                     evidence=_redact(result.evidence, token), resume_handle=_redact(result.resume_handle, token),
                     error_message=_redact(result.error_message, token),
                     final_message_text=_redact(result.final_message_text, token))
    if contains_token:
        return submission_failure(channel, "結果に一時的な認証情報が含まれています。", result, unresolved=True)
    return finish(slot, result, channel=channel)
