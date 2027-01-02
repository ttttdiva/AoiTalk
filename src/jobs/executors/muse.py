from __future__ import annotations

from .base import NextTurn

import asyncio
import inspect
import re
import secrets
import subprocess
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from src.services import work_preemption
from src.services.muse_cli_diagnostics import muse_curl56_cause_matches
from src.services.muse_remote_execution import extract_completion_marker, strip_any_completion_marker

from ..completion import read_completion
from ..types import AttemptHandle, AttemptInput, AttemptProgress, AttemptResult, ExecutorCapabilities, FailureClass, ProgressCallback, RouteEntry, SideEffects, Usage
from ..response_timeout import response_timeout_seconds, timeout_result
from .prompt_fit import fit_documents, _TRIM_NOTICE
from .tool_bridge import grants_capability, job_command_environment_note
from .usage_estimate import UsageMeter
from . import remote_worker_gateway as worker_gateway


from .remote_workspace import _workspace_block

_REPLY_POLL_SECONDS = 30.0
_REPLY_WAIT_CAP_SECONDS = 2 * 60 * 60
# Individual history/receipt operations include provider admission. They
# must not wait indefinitely after a turn has been sent.
_HISTORY_CALL_CAP_SECONDS = 240.0
_COMPLETION_FOLLOW_UP_DELAY_SECONDS = 5 * 60.0
_FOLLOW_UP_RETRY_LIMIT = 2
_UNMARKED_SETTLE_SECONDS = 60.0
_TRANSIENT_LIMIT = 10
_FIT_SCALE = 1_000_000
_FIT_RETRIES = 12
_FOLLOW_UP_TEXT = "直前の依頼（[aoitalk-turn:{previous_nonce}]）への結果が、まだこの会話で確認できません。これは結果回収の依頼であり、新しい作業依頼ではありません。既に行った操作は再実行せず、実測した成果と未完了の事項をこのメッセージへの返信として 1 通で報告してください。"
_COMPLETION_MARKER_INSTRUCTION = (
    "作業が終わったら、最終の報告の最終行に {marker} とだけ書いてください。"
    "「作業を開始しました」などの途中経過の返事には完了の印を書かないでください。"
)
_COMPLETION_FOLLOW_UP_TEXT = (
    "直前の依頼（[aoitalk-turn:{previous_nonce}]）について、まだ完了の印（{marker}）付きの最終の報告が確認できません。"
    "これは結果回収の依頼であり、新しい作業依頼ではありません。既に行った操作を再実行せず、"
    "保存済みの成果と未完了の事項を正確に報告し、報告の最終行に {marker} とだけ書いてください。"
)

def _writable(attempt: AttemptInput) -> bool:
    return bool(attempt.workspace and attempt.workspace.write and grants_capability(attempt.tool_ids, "workspace_write"))


def _git_stdout(workspace_path: str, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=workspace_path,
            capture_output=True,
            timeout=10,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.decode("utf-8", errors="replace").strip()


def _workspace_git_head(workspace_path: str | None) -> str | None:
    if not workspace_path:
        return None
    path = Path(str(workspace_path))
    if not path.is_dir():
        return None
    head = _git_stdout(str(path), "rev-parse", "HEAD")
    return head or None


def _workspace_new_commit(
    workspace_path: str | None,
    *,
    initial_head: str | None,
    base_ref: str | None,
) -> str | None:
    """Return current HEAD if the workspace git repo gained at least one commit."""
    if not workspace_path:
        return None
    path = Path(str(workspace_path))
    if not path.is_dir():
        return None
    head = _git_stdout(str(path), "rev-parse", "HEAD")
    if not head:
        return None
    baseline = initial_head
    if not baseline and base_ref:
        baseline = _git_stdout(str(path), "rev-parse", "--verify", f"{base_ref}^{{commit}}")
    if not baseline or head == baseline:
        return None
    count_text = _git_stdout(str(path), "rev-list", "--count", f"{baseline}..{head}")
    if not count_text:
        return None
    try:
        return head if int(count_text) >= 1 else None
    except ValueError:
        return None


def _supports_kwarg(callback: Any, name: str) -> bool:
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return False
    if name in signature.parameters:
        return True
    return any(param.kind is inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values())


def _outcome_progress_items(outcome: Any) -> list[tuple[str, str]]:
    result = outcome.result if isinstance(getattr(outcome, "result", None), Mapping) else {}
    items: list[tuple[str, str]] = []
    raw_list = result.get("progress_messages")
    if isinstance(raw_list, (list, tuple)):
        for entry in raw_list:
            if isinstance(entry, Mapping):
                text = str(entry.get("text") or "").strip()
                if text:
                    items.append((str(entry.get("message_id") or ""), text))
    if not items:
        interim = result.get("interim_assistant_text")
        if isinstance(interim, str) and interim.strip():
            items.append((str(result.get("interim_assistant_message_id") or ""), interim.strip()))
    return items


class MuseExecutor(NextTurn):
    """Run a remote turn through the injected, durable Muse adapter."""

    id = "muse"

    def __init__(self, context: Any) -> None:
        self.context = context
        self.adapter = getattr(context, "muse_adapter", None)
        self._scoped_pending: dict[str, tuple[AttemptInput, tuple[Any, list] | None]] = {}
        self._scoped_active: dict[str, worker_gateway.Lease] = {}

    def _send_allowed(self) -> bool:
        from ..model_ledger import route_enabled
        return route_enabled(getattr(self.context, "config", None), self.id, "muse-remote", "muse-chat")

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities:
        scoped = bool(self.adapter is not None and worker_gateway.public_origin(self.id))
        return ExecutorCapabilities(tools="mcp" if scoped else "none", resumable=True, sandbox=False, workspace_write=True,
                                    usage_reporting=False, quota_scope="muse", billing="subscription", structured_output=True,
                                    command_evidence=scoped, scoped_parallel_read=scoped,
                                    scoped_workspace_write=scoped, job_tools="all" if scoped else "none")

    @staticmethod
    def can_resume_handle(state: Mapping[str, Any]) -> bool:
        # A process-local Job lease cannot survive a restart. Do not replay the
        # old Muse turn or grant it a new token; the engine keeps its workspace.
        return isinstance(state, Mapping) and not bool(state.get("muse_scoped_gateway"))

    async def start(self, attempt: AttemptInput) -> AttemptHandle:
        if "muse_reconcile_only" in attempt.metadata:
            raise ValueError("reconciliation must resume an existing Muse attempt")
        if "muse_job_reply" in attempt.metadata:
            receipt, marker = attempt.metadata["muse_job_reply"]
            # No new gateway lease, prompt or tool dispatch for a lost reply.
            handle = self._build_handle(attempt, marker=marker, initial_head=None)
            claim = handle.state["claim"]
            claim["metadata"].update(current_run_id=receipt["original_run_id"], prompt="")
            return replace(handle, state={**handle.state, "muse_job_reply": receipt})
        marker = f"[[AOITALK_DONE:{secrets.token_hex(16)}]]"
        if (attempt.resume_handle or {}).get("over"):
            attempt = replace(attempt, system_prompt="", documents=(), interrupted_summary=None)
        initial_head = await asyncio.to_thread(
            _workspace_git_head,
            attempt.workspace.path if attempt.workspace is not None else None,
        )
        origin = worker_gateway.public_origin(self.id)
        from .result_submission import submission_schema
        offered = None
        if attempt.workspace is None and origin and self.adapter is not None and attempt.tool_ids:
            # An empty catalog still uses the resumable text-only transport.
            offered = await asyncio.to_thread(worker_gateway.offered_direct_tools, attempt, self.context)
        if (attempt.workspace is not None or (offered and offered[1])
                or (origin and self.adapter is not None and submission_schema(attempt) is not None)):
            self._scoped_pending[attempt.attempt_id] = (attempt, offered)
            return AttemptHandle(attempt.attempt_id, self.id, {
                "attempt_id": attempt.attempt_id, "muse_scoped_gateway": True,
                "completion_marker": marker, "workspace_initial_head": initial_head,
            })
        return self._build_handle(attempt, marker=marker, initial_head=initial_head)

    def _build_handle(
        self,
        attempt: AttemptInput,
        *,
        marker: str | None,
        initial_head: str | None,
        scoped_instruction: str | None = None,
    ) -> AttemptHandle:
        def build(documents, notice=False):
            parts = [attempt.system_prompt]
            parts.extend(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in documents)
            if attempt.interrupted_summary:
                parts.append(f"中断前の状況:\n{attempt.interrupted_summary}")
            parts.append(_workspace_block(attempt) if scoped_instruction is None else scoped_instruction)
            if notice:
                parts.append(_TRIM_NOTICE)
            parts.append(attempt.instruction)
            if marker:
                parts.append(_COMPLETION_MARKER_INSTRUCTION.format(marker=marker))
            return "\n\n".join(filter(None, parts))

        prompt, evidence, input_too_long = self._fit_prompt(build, list(attempt.documents))
        claim = {"work_item_id": attempt.attempt_id, "source_id": attempt.attempt_id,
                 "execution_adapter": "remote_agent_turn", "required_capabilities": ["remote_agent_delegate"],
                 "metadata": {"owner_id": attempt.owner_user_id, "agent_id": attempt.agent_id,
                              "agent_revision_id": attempt.agent_revision_id, "execution_target": "remote_muse",
                              "prompt": prompt,
                              "remote_target_key": attempt.metadata.get("chat_member_id")
                              or attempt.metadata.get("conversation_session_id")}}
        return AttemptHandle(attempt.attempt_id, self.id, {"claim": claim,
                                                            "timeout_seconds": attempt.budget.timeout_seconds,
                                                            "evidence": evidence,
                                                            "input_too_long": input_too_long,
                                                            "workspace_writable": _writable(attempt),
                                                            "workspace_path": str(attempt.workspace.path) if attempt.workspace is not None else None,
                                                            "workspace_git_base_ref": attempt.workspace.git_base_ref if attempt.workspace is not None else None,
                                                            "workspace_initial_head": initial_head,
                                                            "job_id": attempt.job_id,
                                                            "step_id": attempt.step_id,
                                                            "completion_marker": marker})

    def _fit_prompt(self, build, documents: list) -> tuple[str, dict[str, Any], bool]:
        """Fit the prompt into the Muse send limits before anything is sent.

        Uses the same document trimming as the other text executors
        (``prompt_fit.fit_documents``): memory first, then low-priority
        documents; instructions, rules and review feedback stay intact.
        """
        from src.services.muse_remote_execution import muse_prompt_fits, muse_send_limits, muse_text_wire_bytes

        client = getattr(self.adapter, "client", None)
        prompt = build(documents)
        if muse_prompt_fits(prompt, client):
            return prompt, {}, False
        original_bytes = muse_text_wire_bytes(prompt)
        fixed = build([], notice=True)
        if not muse_prompt_fits(fixed, client):
            return prompt, {"prompt_original_bytes": original_bytes}, True
        max_chars, max_bytes, max_argv, executable = muse_send_limits(client)
        argv_overhead = len(subprocess.list2cmdline([executable, "send", "", "--thread", "t" * 256, "--wait", "600"])) + 1
        argv_budget = max(1, max_argv - argv_overhead)
        nonce_prefix = "[aoitalk-turn:" + "0" * 36 + "]\n"

        def ceil_ratio(value: int, limit: int) -> int:
            return -(-value * _FIT_SCALE // limit)

        def measure(text: str) -> int:
            # Each limit normalised to the same scale; the max per part is an
            # upper bound for every limit of the joined prompt.
            wire = muse_text_wire_bytes(text) - 2
            argv = len(text.encode("utf-16-le", errors="surrogatepass")) // 2 + text.count('"') + text.count("\\")
            return max(ceil_ratio(len(text), max_chars), ceil_ratio(wire, max_bytes), ceil_ratio(argv, argv_budget))

        limit = _FIT_SCALE
        for _ in range(_FIT_RETRIES):
            fitted = fit_documents(measure(nonce_prefix) + measure(fixed), documents, limit, measure=measure)
            if fitted is None:
                break
            candidate = build(fitted, notice=True)
            if muse_prompt_fits(candidate, client):
                return candidate, {"prompt_trimmed": True, "prompt_bytes": muse_text_wire_bytes(candidate),
                                   "prompt_original_bytes": original_bytes}, False
            limit = int(limit * 0.97)
        return prompt, {"prompt_original_bytes": original_bytes}, True

    async def wait(self, handle: AttemptHandle, *, on_progress: ProgressCallback) -> AttemptResult:
        if "muse_job_reply" in handle.state:
            return await self._run(handle, on_progress=on_progress, resume=True, reconcile_only=True,
                                   reconciliation_marker=handle.state["muse_job_reply"])
        if handle.state.get("muse_scoped_gateway"):
            pending = self._scoped_pending.pop(handle.attempt_id, None)
            if pending is None:
                return self._failed(FailureClass.CANCELLED, "Muse の作業接続は送信前に終了しました。",
                                    usage=Usage.known_zero(provider="muse-remote"))
            attempt, offered = pending
            return await self._run_scoped(handle, attempt, on_progress, offered)
        result = await self._run(handle, on_progress=on_progress, resume=False)
        evidence = handle.state.get("evidence") if isinstance(handle.state, Mapping) else None
        if evidence:
            result = replace(result, evidence={**dict(result.evidence or {}), **evidence})
        return result

    def _scoped_prompt_handle(self, attempt, lease, *, marker, initial_head, instruction):
        from .job_context import project_documents

        documents, lease.context_pages = project_documents(attempt)
        if (lease.context_pages and attempt.metadata.get("report_only") is True
                and attempt.metadata.get("decision_only") is True
                and attempt.workspace is None and not attempt.tool_ids):
            # A report with no work authority need not fetch its own saved
            # context a second time when the same authorized inputs fit in full.
            inline = self._build_handle(attempt, marker=marker, initial_head=initial_head,
                                        scoped_instruction=instruction)
            if not inline.state.get("input_too_long") and not inline.state.get("evidence", {}).get("prompt_trimmed"):
                lease.context_pages = ()
                return inline
        page_note = ("\n提出・最終回答の前に全ページを取得してください。" + lease.context_hint()
                     if lease.context_pages else "")
        return self._build_handle(replace(attempt, documents=documents), marker=marker,
                                  initial_head=initial_head, scoped_instruction=instruction + page_note)

    async def _run_scoped(self, handle: AttemptHandle, attempt: AttemptInput,
                          on_progress: ProgressCallback, offered=None) -> AttemptResult:
        """Use the existing Job-scoped broker, never Muse's unrestricted PC tools."""
        origin = worker_gateway.public_origin(self.id)
        if self.adapter is None or not origin:
            return self._failed(FailureClass.UNAVAILABLE, "Muse の Gateway が構成されていません。",
                                usage=Usage.known_zero(provider="muse-remote"))
        registry, tools = offered or await asyncio.to_thread(worker_gateway.offered_direct_tools, attempt, self.context)
        from .result_submission import submission_schema
        if (registry is None or not tools) and (attempt.workspace or submission_schema(attempt) is None):
            return self._failed(FailureClass.TOOL_DENIED, "Muse に許可された作業ツールがありません。",
                                usage=Usage.known_zero(provider="muse-remote"))

        from src.services.outbound_privacy_service import OutboundPrivacyGateway
        privacy = OutboundPrivacyGateway(self.context.config, user_id=attempt.owner_user_id, session_id=attempt.job_id)
        records: list[dict[str, Any]] = []
        token = ""
        continuation = dict(handle.state)

        def redact(value):
            if isinstance(value, str):
                return value.replace(token, "[expired Job token]") if token else value
            if isinstance(value, Mapping):
                return {redact(k): redact(v) for k, v in value.items()}
            if isinstance(value, (tuple, list)):
                return [redact(v) for v in value]
            return value

        async def report(item: AttemptProgress):
            if item.resume_handle is not None:
                continuation.update(redact(item.resume_handle))
            continuation["muse_scoped_gateway"] = True
            continuation["in_flight_call"] = bool(lease.pending_calls)
            # Progress retains only the tail. Keep unresolved writes visible
            # even when subsequent calls push them out of that window.
            from ..tool_evidence import unconfirmed_effect
            if any(unconfirmed_effect(record) for record in records):
                continuation["unconfirmed_operation"] = True
            await on_progress(replace(
                item, summary=redact(item.summary), partial_output=redact(item.partial_output),
                prompt_text=redact(item.prompt_text), prompt_manifest=redact(item.prompt_manifest),
                transcript=tuple(redact(item.transcript)), resume_handle=dict(continuation),
                tool_calls=len(records), tool_records=tuple(redact(records)),
                tool_denials=tuple(redact(item.tool_denials)),
            ))

        async def tool_progress(message):
            await report(AttemptProgress(message, side_effects=SideEffects.STARTED))

        lease = worker_gateway.Lease(
            attempt, self.context, registry, tools,
            time.monotonic() + (attempt.budget.timeout_seconds or _REPLY_WAIT_CAP_SECONDS),
            records, tool_progress, privacy,
        )
        attempt = lease.prepare_result()
        async with AsyncExitStack() as stack:
            try:
                token = await stack.enter_async_context(worker_gateway.broker().open(lease))
            except (RuntimeError, OSError):
                return self._failed(FailureClass.UNAVAILABLE, "Muse の Gateway を起動できませんでした。",
                                    usage=Usage.known_zero(provider="muse-remote"))
            self._scoped_active[handle.attempt_id] = lease
            try:
                path = attempt.workspace.path if attempt.workspace else None
                place = [path, _writable(attempt)]
                previous = attempt.resume_handle or {}
                if previous.get("over") and previous.get("place") == place:
                    instruction = f"今回の専用 Gateway: POST {origin}/api\nAuthorization: Bearer {token}"
                else:
                    instruction = worker_gateway.connection_instruction(self.id, origin, token, path)
                    instruction += "\n\nPC の操作は上記の専用 Gateway のみに限定してください。他の PC 操作コネクタは使用しないでください。"
                    host_note = job_command_environment_note(attempt, self.context) if attempt.workspace else ""
                    if host_note:
                        instruction += "\n\n" + host_note
                marker = handle.state.get("completion_marker")
                initial_head = handle.state.get("workspace_initial_head")
                private = self._scoped_prompt_handle(attempt, lease, marker=marker, initial_head=initial_head,
                                                     instruction=instruction)
                if private.state.get("input_too_long") or private.state.get("evidence", {}).get("prompt_trimmed"):
                    # Reuse the broker's authorized, paged context instead of
                    # dropping review findings or sending an oversized turn.
                    context = "\n\n".join(filter(None, [
                        attempt.system_prompt, *(f"[{d.kind}: {d.title}]\n{d.text}" for d in attempt.documents),
                        attempt.interrupted_summary or "", attempt.instruction,
                    ]))
                    if len(context) > 768000:
                        return self._failed(FailureClass.BUDGET_EXCEEDED, "Muse の文脈が転送上限を超えています。",
                                            usage=Usage.known_zero(provider="muse-remote"))
                    lease.context_pages = tuple(context[i:i+6000] for i in range(0, len(context), 6000))
                    compact = replace(attempt, system_prompt="", documents=(), interrupted_summary=None,
                                      instruction=f"read_job_context の全 {len(lease.context_pages)} ページを取得し、元の指示と出力条件に従って作業してください。")
                    private = self._build_handle(compact, marker=marker, initial_head=initial_head,
                                                 scoped_instruction=instruction + "\n" + lease.context_hint())
                # The adapter can deliver only this verified live Job credential
                # after applying the ordinary outbound privacy policy to the prompt.
                claim = private.state["claim"]
                claim = {**claim, "metadata": {**claim["metadata"], "job_gateway_token": token}}
                private = replace(private, state={**private.state, "claim": claim})
                # The Job gateway's calls and results never pass through the Muse
                # text, so count them from the recorded tool calls (once each).
                meter = UsageMeter(tool_records=records)
                result = await self._run(private, on_progress=report, resume=False, meter=meter)
            finally:
                lease.closed = True
                async with lease.lock:
                    pass
                self._scoped_active.pop(handle.attempt_id, None)

        evidence = {**redact(result.evidence or {}), "tool_calls": redact(records)}
        result = replace(result, output_text=redact(result.output_text), output_json=redact(result.output_json),
                         error_message=redact(result.error_message), resume_handle=None, evidence=evidence)
        # A Task or Docs receipt is valid even when a checkout is also available.
        result = lease.finish_result(result, token)
        if result.succeeded and (
                lease.missing_workspace_receipt() or lease.missing_context_pages()):
            return replace(result, status="failed", failure_class=FailureClass.INVALID_OUTPUT,
                           error_message="Muse の作業または文脈取得の実測証跡が不足しています。")
        return replace(result, resume_handle={"over": True, "place": place}) if result.succeeded else result

    async def resume(self, handle: AttemptHandle, attempt: AttemptInput, *, on_progress: ProgressCallback) -> AttemptResult:
        if handle.executor != self.id:
            # No remote turn was started for this handle.
            return self._failed(FailureClass.UNAVAILABLE, "Muse の再開情報が実行手段と一致しません。", SideEffects.STARTED,
                                usage=Usage.known_zero(provider="muse-remote"))
        if (handle.state.get("muse_scoped_gateway") or
                attempt.workspace is not None):
            return self._failed(FailureClass.INTERRUPTED, "Muse の接続は再起動で終了しました。以前の依頼は再送しません。",
                                SideEffects.STARTED, usage=Usage(provider="muse-remote"))
        original = str(handle.state.get("attempt_id") or "") if isinstance(handle.state, Mapping) else ""
        if not original:
            original = handle.attempt_id
        marker = attempt.metadata.get("muse_reconcile_only")
        reconcile_only = "muse_reconcile_only" in attempt.metadata
        if reconcile_only and (not isinstance(marker, Mapping) or marker.get("version") != 1
                or str(marker.get("original_run_id") or "") != original
                or attempt.route.executor != "muse" or not attempt.metadata.get("conversation_session_id")
                or not isinstance(handle.state, Mapping)
                or not original):
            return self._failed(FailureClass.UNAVAILABLE, "Muse の履歴照合情報が一致しません。", SideEffects.STARTED,
                                usage=Usage.known_zero(provider="muse-remote"))
        # Recovery must look up the original work/run identity, even when the
        # engine supplies a new attempt id for the recovery operation.
        restored_metadata = {k: v for k, v in attempt.metadata.items() if k != "muse_reconcile_only"}
        saved_marker = (
            str(handle.state.get("completion_marker") or "").strip() or None
            if isinstance(handle.state, Mapping) else None
        )
        saved_initial_head = (
            str(handle.state.get("workspace_initial_head") or "").strip() or None
            if isinstance(handle.state, Mapping) else None
        )
        restored = self._build_handle(
            replace(attempt, attempt_id=original, metadata=restored_metadata),
            marker=saved_marker,
            initial_head=saved_initial_head,
        )
        return await self._run(restored, on_progress=on_progress, resume=True, reconcile_only=reconcile_only,
                               reconciliation_marker=marker if reconcile_only else None,
                               followed_up=bool(handle.state.get("muse_followed_up")) if isinstance(handle.state, Mapping) else False,
                               follow_up_sent=bool(handle.state.get("muse_follow_up_sent")) if isinstance(handle.state, Mapping) else False)

    def _marker_kwargs(
        self,
        callback: Any,
        *,
        completion_marker: str | None,
        accept_without_marker: bool = False,
    ) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if completion_marker and _supports_kwarg(callback, "completion_marker"):
            extra["completion_marker"] = completion_marker
        if accept_without_marker and _supports_kwarg(callback, "accept_without_marker"):
            extra["accept_without_marker"] = True
        return extra

    async def _run(self, handle: AttemptHandle, *, on_progress: ProgressCallback, resume: bool,
                   reconcile_only: bool = False, reconciliation_marker: Mapping[str, Any] | None = None,
                   auth_retried: bool = False,
                   followed_up: bool = False, follow_up_sent: bool = False,
                   meter: UsageMeter | None = None) -> AttemptResult:
        # Muse returns text only, so its Usage stays unmeasured. Attach a separate,
        # labelled size estimate of the text this Attempt itself exchanged (never a
        # known value, never read by budgets or quota). A resumed or read-only
        # reconciling Attempt does not re-send the prompt, so it counts no input.
        meter = meter if meter is not None else UsageMeter()
        result = await self._run_turn(handle, on_progress=on_progress, resume=resume,
                                      reconcile_only=reconcile_only, reconciliation_marker=reconciliation_marker,
                                      auth_retried=auth_retried, followed_up=followed_up,
                                      follow_up_sent=follow_up_sent, meter=meter)
        if not resume and not reconcile_only and result.side_effects != SideEffects.NONE:
            claim = handle.state.get("claim") if isinstance(handle.state, Mapping) else None
            metadata = claim.get("metadata") if isinstance(claim, Mapping) else None
            meter.sent((metadata or {}).get("prompt"), key="prompt")
        meter.received(str(result.output_text or "").strip())
        if result.succeeded:
            result = replace(result, resume_handle={"over": True})
        return result if result.usage is None else replace(result, usage=meter.apply(result.usage))

    async def _run_turn(self, handle: AttemptHandle, *, on_progress: ProgressCallback, resume: bool,
                        reconcile_only: bool = False, reconciliation_marker: Mapping[str, Any] | None = None,
                        auth_retried: bool = False,
                        followed_up: bool = False, follow_up_sent: bool = False,
                        meter: UsageMeter) -> AttemptResult:
        state = handle.state
        if self.adapter is None:
            return self._failed(FailureClass.UNAVAILABLE, "Muse adapter が構成されていません。", usage=Usage.known_zero(provider="muse-remote"))
        if not resume and not reconcile_only and state.get("input_too_long"):
            # Even the instruction, rules and review feedback alone exceed the
            # Muse send limit: do not send; the same closed code the adapter
            # uses lets the engine move to the next route.
            return self._failed(FailureClass.UNAVAILABLE, "input_too_long", SideEffects.NONE,
                                usage=Usage.known_zero(provider="muse-remote"))
        claim = state["claim"]
        metadata = claim["metadata"]
        resolver = getattr(self.context, "resolve_muse_authority", None)
        if resolver is None:
            return self._failed(FailureClass.UNAVAILABLE, "Muse の Agent 権限を取得できません。", usage=Usage.known_zero(provider="muse-remote"))
        try:
            scope = ({"job_id": state.get("job_id"), "step_id": state.get("step_id"), "attempt_id": handle.attempt_id}
                     if _supports_kwarg(resolver, "job_id") else {})
            authority = await resolver(metadata["owner_id"], metadata["agent_id"], metadata["agent_revision_id"], **scope)
        except Exception:
            return self._failed(FailureClass.UNAVAILABLE, "Muse の Agent 権限を取得できません。", usage=Usage.known_zero(provider="muse-remote"))
        if authority is None:
            return self._failed(FailureClass.UNAVAILABLE, "Muse の Agent revision が見つかりません。", usage=Usage.known_zero(provider="muse-remote"))
        # The adapter's legacy check treats a revision's whole capability
        # ceiling as authority exercised by this turn.  A Muse turn has no
        # local tools; pass only the delegation capability actually exercised,
        # and only if it is present in the independently loaded ceiling.
        # Never manufacture remote delegation from the claim itself.
        if not isinstance(authority, Mapping):
            return self._failed(FailureClass.UNAVAILABLE, "Muse の Agent 権限が不正です。", usage=Usage.known_zero(provider="muse-remote"))
        ceiling = authority.get("capabilities")
        job_team_allowed = getattr(self.context, "config", None) is not None and self._send_allowed()
        if not job_team_allowed and (not isinstance(ceiling, (list, tuple, set, frozenset)) or "remote_agent_delegate" not in ceiling):
            return self._failed(FailureClass.TOOL_DENIED, "Muse の委譲権限がありません。", usage=Usage.known_zero(provider="muse-remote"))
        authority = dict(authority)
        authority["capabilities"] = ["remote_agent_delegate"]
        for alias in ("required_capabilities", "allowed_capabilities"):
            if alias in authority:
                values = authority[alias]
                if not job_team_allowed and (not isinstance(values, (list, tuple, set, frozenset)) or "remote_agent_delegate" not in values):
                    return self._failed(FailureClass.TOOL_DENIED, "Muse の委譲権限がありません。", usage=Usage.known_zero(provider="muse-remote"))
                authority[alias] = ["remote_agent_delegate"]
        completion_marker = str(state.get("completion_marker") or "").strip() or None
        active_marker = None if reconcile_only else completion_marker
        initial_head = str(state.get("workspace_initial_head") or "").strip() or None
        continuation = {
            "attempt_id": handle.attempt_id,
            **({"muse_followed_up": True} if followed_up else {}),
            **({"muse_follow_up_sent": True} if follow_up_sent else {}),
            **({"completion_marker": completion_marker} if completion_marker else {}),
            **({"workspace_initial_head": initial_head} if initial_head else {}),
        }
        # The adapter controls the exact send boundary. Conservatively persist
        # STARTED before handing over control, so an ambiguous send cannot replay.
        async def report_started():
            from .. import transcript as job_transcript
            prompt_value = str(metadata.get("prompt") or "")
            sending = not resume and not reconcile_only and bool(prompt_value)
            if sending:
                meter.sent(prompt_value, key="prompt")
            prompt_args = ({"prompt_text": prompt_value,
                            "prompt_manifest": job_transcript.prompt_manifest([("指示と文脈", prompt_value)], trimmed=state.get("evidence")),
                            # Persist the size estimate with the send, so an Attempt cut off
                            # here still shows what it handed over (replaced by the final one).
                            "usage": meter.progress_usage(Usage(provider="muse-remote"))}
                           if sending else {})
            await on_progress(AttemptProgress("Muse の履歴を照合しています" if resume else "Muse に送信します", side_effects=SideEffects.STARTED, resume_handle=continuation, **prompt_args))
        if not resume and not reconcile_only and not self._send_allowed():
            return self._failed(FailureClass.UNAVAILABLE, "Muse は無効です", usage=Usage.known_zero(provider="muse-remote"))
        awaiting_existing_reply = False
        seen_interim_keys: set[tuple[str, str]] = set()
        last_interim_text = ""
        try:
            admitted = None
            from src.services.muse_remote_execution import MuseRemoteExecutionAdapter
            if isinstance(self.adapter, MuseRemoteExecutionAdapter):
                admitted = asyncio.Event()
            else:
                await report_started()
            admission_args = {"_admitted_event": admitted, "_on_admitted": report_started} if admitted is not None else {}
            if reconcile_only:
                marker_args = ({"completion_marker": completion_marker} if "muse_job_reply" in state else {})
                operation = self.adapter.reconcile(claim, current_authority=authority, preserve_binding=True,
                                                   **marker_args, **admission_args)
            elif resume:
                marker_args = self._marker_kwargs(self.adapter.reconcile, completion_marker=active_marker)
                operation = self.adapter.reconcile(claim, current_authority=authority, **admission_args, **marker_args)
            else:
                marker_args = self._marker_kwargs(self.adapter.execute, completion_marker=active_marker)
                if admitted is not None and auth_retried:
                    # Only a proven unsent turn can reach execute after refresh.
                    admission_args["_after_auth_refresh"] = True
                operation = self.adapter.execute(claim, current_authority=authority, **admission_args, **marker_args)
            task = asyncio.create_task(operation)
            timeout = state.get("timeout_seconds")
            deadline = asyncio.get_running_loop().time() + (max(0.0, float(timeout)) if timeout is not None else _REPLY_WAIT_CAP_SECONDS)
            idle_limit = response_timeout_seconds("muse")
            idle_deadline = asyncio.get_running_loop().time() + idle_limit if idle_limit is not None else None
            outcome = await self._wait_task(task, handle=handle, deadline=deadline, idle_deadline=idle_deadline,
                                            idle_limit=idle_limit, continuation=continuation, on_progress=on_progress,
                                            admitted=admitted if not resume and not reconcile_only else None)
            if isinstance(outcome, AttemptResult):
                return outcome
            outcome_metadata = outcome.metadata if isinstance(outcome.metadata, Mapping) else {}
            diagnostic = outcome_metadata.get("reconciliation_diagnostic")
            if (resume and not reconcile_only and not followed_up and diagnostic == "turn_not_in_history"
                    and self._send_allowed()
                    and isinstance(outcome.result, Mapping) and outcome.result.get("send_attempted") is False):
                outcome = await self.adapter.send_pinned_turn(claim, current_authority=authority)
                outcome_metadata = outcome.metadata if isinstance(outcome.metadata, Mapping) else {}
                diagnostic = outcome_metadata.get("reconciliation_diagnostic")
            outcome_result = outcome.result if isinstance(outcome.result, Mapping) else {}
            initial_unmarked_success = False
            if (not reconcile_only and active_marker and outcome.classification == "succeeded"
                    and outcome_metadata.get("history_reconciled") is not False):
                raw_text = str(outcome_result.get("assistant_text") or "")
                matched, _ = extract_completion_marker(raw_text, active_marker)
                initial_unmarked_success = not matched
            # The send response can be lost after Muse accepted the turn.
            # Keep this attempt's lease open for bounded history reconciliation.
            # Never replay the prompt or issue a replacement credential.
            lost_gateway_reply = (
                handle.attempt_id in self._scoped_active
                and outcome.classification == "uncertain"
                and outcome.error_code == "cli_process_failed"
                and outcome_result.get("send_attempted") is True
                and muse_curl56_cause_matches(outcome_metadata.get("cause"))
            )
            needs_wait = (
                not reconcile_only
                and (
                    (resume and diagnostic in {"pinned_turn_sent", "turn_not_in_history", "history_unavailable"})
                    or (outcome.classification == "uncertain"
                        and outcome.error_code == "send_response_uncorrelated"
                        and isinstance(outcome.result, Mapping) and outcome.result.get("send_attempted") is True)
                    or lost_gateway_reply
                    or initial_unmarked_success
                )
            )
            if needs_wait:
                awaiting_existing_reply = True
                waited = await self._await_reply(
                    handle, claim, authority, outcome,
                    deadline=deadline, idle_deadline=idle_deadline, idle_limit=idle_limit,
                    continuation=continuation, on_progress=on_progress,
                    completion_marker=active_marker,
                    seen_interim_keys=seen_interim_keys,
                    initial_followed_up=followed_up,
                    initial_follow_up_sent=follow_up_sent,
                    meter=meter,
                )
                if isinstance(waited, AttemptResult):
                    return waited
                outcome, last_interim_text = waited
        except asyncio.CancelledError:
            if work_preemption.shutdown_requested():
                suspend = getattr(self.adapter, "suspend", None)
                if callable(suspend):
                    await suspend(handle.attempt_id)
            else:
                await self.adapter.cancel(handle.attempt_id)
            if "task" in locals():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise
        except Exception:
            return self._failed(FailureClass.UNAVAILABLE, "Muse の実行または履歴照合に失敗しました。", SideEffects.STARTED, continuation, Usage(provider="muse-remote"))
        result = outcome.result if isinstance(outcome.result, Mapping) else {}
        metadata = outcome.metadata if isinstance(outcome.metadata, Mapping) else {}
        if awaiting_existing_reply and result.get("send_attempted") is False:
            result = {**result, "send_attempted": True}
        if not reconcile_only and outcome.classification != "succeeded" and outcome.error_code == "remote_authentication_failed":
            if not auth_retried:
                from src.services.muse_sign_in_service import refresh_from_profile
                try:
                    refreshed = await refresh_from_profile()
                except Exception:
                    refreshed = False
                if refreshed:
                    # A failed send can still have reached the remote side.
                    # Only retry execute when the adapter proves it did not;
                    # otherwise recover the same attempt through history.
                    retry_resume = resume or result.get("send_attempted") is not False
                    return await self._run(handle, on_progress=on_progress, resume=retry_resume,
                                           reconcile_only=reconcile_only, reconciliation_marker=reconciliation_marker,
                                           auth_retried=True,
                                           followed_up=bool(continuation.get("muse_followed_up")),
                                           follow_up_sent=bool(continuation.get("muse_follow_up_sent")))
            sent = result.get("send_attempted")
            return self._failed(FailureClass.UNAVAILABLE, "Muse のサインインが切れています。",
                                SideEffects.NONE if sent is False else SideEffects.STARTED, continuation,
                                Usage.known_zero(provider="muse-remote") if sent is False else Usage(provider="muse-remote"))
        if reconcile_only:
            from src.services.muse_cli_diagnostics import safe_reconcile_error, sanitize_reconcile_cause
            from src.services.muse_reconcile_receipt import valid_receipt
            if outcome.classification != "succeeded":
                code = safe_reconcile_error(outcome.error_code)
                cause = sanitize_reconcile_cause(metadata.get("cause") or result.get("cause"))
                evidence = {"muse_reconcile_cause": cause} if cause else {}
                # Read-only reconciliation made no new model call.
                return AttemptResult("failed", "", None, (), Usage.known_zero(provider="muse-remote"), SideEffects.STARTED,
                                     FailureClass.UNAVAILABLE, code, continuation, evidence)
            receipt = metadata.get("muse_reconcile_receipt")
            text = result.get("assistant_text")
            if (not valid_receipt(receipt) or receipt != reconciliation_marker
                    or metadata.get("history_reconciled") is not True
                    or not isinstance(text, str) or not text.strip()):
                return self._failed(FailureClass.UNAVAILABLE, "muse_reconciliation_unconfirmed", SideEffects.STARTED, continuation, Usage.known_zero(provider="muse-remote"))
            if "muse_job_reply" in state:
                matched, cleaned = extract_completion_marker(text, completion_marker)
                if not matched or not cleaned.strip():
                    return self._failed(FailureClass.UNAVAILABLE, "muse_reconciliation_unconfirmed",
                                        SideEffects.STARTED, usage=Usage.known_zero(provider="muse-remote"))
                # The old Gateway's submission slot was volatile. Preserve
                # evidence for the next worker, never certify its free text.
                cleaned = re.sub(r"(?<![\w-])[A-Za-z0-9_-]{43}(?![\w-])", "[redacted]", cleaned)
                return AttemptResult(
                    "failed", cleaned, None, (), Usage.known_zero(provider="muse-remote"), SideEffects.STARTED,
                    FailureClass.INVALID_OUTPUT, "前回の最終報告を履歴から回収しました。実施済み操作は繰り返さず、"
                    "報告と現状を照合して未達分だけを続けてください。",
                    evidence={"result_unaccepted": True, "structured_result_channel": "gateway",
                              "muse_job_reply": dict(receipt)},
                )
            if completion_marker:
                matched, cleaned = extract_completion_marker(text, completion_marker)
                if matched:
                    text = cleaned
            else:
                text = strip_any_completion_marker(text)
            # Read-only reconciliation: no new model call, so no new usage.
            return AttemptResult("succeeded", text, None, (), Usage.known_zero(provider="muse-remote"),
                                 SideEffects.STARTED, resume_handle=continuation,
                                 evidence={"muse_reconcile_receipt": dict(receipt)})
        sent = result.get("send_attempted")
        effects = SideEffects.NONE if sent is False else SideEffects.STARTED
        if outcome.classification != "succeeded" or metadata.get("history_reconciled") is False:
            code = ("Muse の VM が起動しませんでした。しばらくしてからやり直してください。"
                    if outcome.error_code == "remote_vm_unavailable" else str(outcome.error_code or "muse_unconfirmed"))
            failure = (FailureClass.CANCELLED if outcome.classification == "cancelled"
                       else FailureClass.RATE_LIMITED if code == "remote_rate_limited"
                       else FailureClass.TIMEOUT_PRE_EFFECT if sent is False and "timeout" in code
                       else FailureClass.UNAVAILABLE)
            # No send was attempted: a proven zero.  Otherwise the remote
            # turn ran with unreported usage: unknown, never a known zero.
            usage = Usage.known_zero(provider="muse-remote") if sent is False else Usage(provider="muse-remote")
            failed = self._failed(failure, code, effects, continuation, usage)
            if code == "cli_process_failed":
                from src.services.muse_cli_diagnostics import sanitize_cause

                cause = sanitize_cause(metadata.get("cause") or result.get("cause"))
                if cause:
                    return replace(failed, evidence={"muse_cli_cause": cause,
                                                     "muse_not_sent": sent is False})
            if sent is False and outcome.error_code == "remote_vm_unavailable":
                return replace(failed, evidence={"muse_vm_unavailable_before_send": True})
            return failed
        # Record any progress messages delivered alongside the final marked message.
        for msg_id, interim in _outcome_progress_items(outcome):
            key = (msg_id, interim)
            if key not in seen_interim_keys:
                seen_interim_keys.add(key)
                last_interim_text = interim
                meter.received(interim)
                from .. import transcript as job_transcript
                await on_progress(AttemptProgress(
                    "Muse の途中経過",
                    partial_output=interim,
                    side_effects=SideEffects.STARTED,
                    resume_handle=continuation,
                    transcript=({"kind": "message", "text": job_transcript._clip(interim, job_transcript.MESSAGE_LIMIT)},),
                ))
        raw_text = str(result.get("assistant_text") or "")
        text = raw_text
        if active_marker:
            matched, cleaned = extract_completion_marker(raw_text, active_marker)
            if matched:
                text = cleaned or last_interim_text
        else:
            text = strip_any_completion_marker(raw_text)
        if state.get("workspace_writable"):
            effects = SideEffects.STARTED
        from .. import transcript as job_transcript
        msg_events = ({"kind": "message", "text": job_transcript._clip(text.strip(), job_transcript.MESSAGE_LIMIT), "final": True},) if text.strip() else ()
        await on_progress(AttemptProgress("Muse の応答", partial_output=text, side_effects=effects, resume_handle=continuation, transcript=msg_events))
        return AttemptResult("succeeded", text, None, (), Usage(provider="muse-remote"), effects, resume_handle=continuation)

    async def _wait_task(self, task, *, handle, deadline, idle_deadline, idle_limit, continuation, on_progress, admitted=None):
        while not task.done():
            now = asyncio.get_running_loop().time()
            remaining = None if deadline is None else deadline - now
            if remaining is not None and remaining <= 0:
                if admitted is not None and not admitted.is_set():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return self._failed(FailureClass.UNAVAILABLE, "Muse の実行枠を取得できませんでした。", SideEffects.NONE, usage=Usage.known_zero(provider="muse-remote"))
                await self.adapter.cancel(handle.attempt_id)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                # The remote turn was dispatched: unreported usage is
                # unknown, never a known zero.
                return self._failed(FailureClass.TIMEOUT, "Muse の応答待ちがタイムアウトしました。", SideEffects.STARTED, continuation, Usage(provider="muse-remote"))
            idle_remaining = None if idle_deadline is None else idle_deadline - now
            if idle_remaining is not None and idle_remaining <= 0:
                if admitted is not None and not admitted.is_set():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return self._failed(FailureClass.UNAVAILABLE, "Muse の実行枠を取得できませんでした。", SideEffects.NONE, usage=Usage.known_zero(provider="muse-remote"))
                await self.adapter.cancel(handle.attempt_id)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return timeout_result(idle_limit, side_effects=SideEffects.STARTED)
            wait_for = min(value for value in (30.0, remaining, idle_remaining) if value is not None)
            done, _ = await asyncio.wait({task}, timeout=wait_for)
            if not done and (admitted is None or admitted.is_set()) and (deadline is None or asyncio.get_running_loop().time() < deadline):
                await on_progress(AttemptProgress("Muse の応答を待っています", side_effects=SideEffects.STARTED, resume_handle=continuation))
        return await task

    async def _conservative_completion(
        self,
        text: str,
        *,
        handle: AttemptHandle,
        claim: Mapping[str, Any],
        authority: Mapping[str, Any] | None,
        continuation: Mapping[str, Any],
        on_progress: ProgressCallback,
        completion_marker: str | None,
        remaining_seconds: float | None = None,
    ) -> AttemptResult | None:
        """Recover a terminal report only with separately verified results."""
        state = handle.state if isinstance(handle.state, Mapping) else {}
        if remaining_seconds is not None and remaining_seconds <= 0:
            return None
        completion, _ = read_completion(None, text, require_resolution=True)
        if completion == "complete" and state.get("workspace_writable"):
            commit = await asyncio.to_thread(
                _workspace_new_commit, state.get("workspace_path"),
                initial_head=state.get("workspace_initial_head"),
                base_ref=state.get("workspace_git_base_ref"),
            )
            if not commit:
                return None
            evidence = {"kind": "workspace_commit", "workspace_commit": commit}
        else:
            return None

        reconcile = getattr(self.adapter, "reconcile", None)
        if not callable(reconcile) or not _supports_kwarg(reconcile, "expected_unmarked_text"):
            return None
        marker_args = self._marker_kwargs(reconcile, completion_marker=completion_marker, accept_without_marker=True)
        if not marker_args.get("accept_without_marker"):
            return None
        await on_progress(AttemptProgress("Muse の成果証跡と最終報告を照合中",
                                          side_effects=SideEffects.STARTED, resume_handle=continuation))
        try:
            if remaining_seconds is not None and remaining_seconds <= 0:
                return None
            timeout = min(_HISTORY_CALL_CAP_SECONDS, remaining_seconds) if remaining_seconds is not None else _HISTORY_CALL_CAP_SECONDS
            recovered = await asyncio.wait_for(reconcile(
                claim, current_authority=authority, expected_unmarked_text=text, **marker_args
            ), timeout=max(0.01, timeout))
        except Exception:
            return None
        if (getattr(recovered, "classification", None) != "succeeded"
                or (getattr(recovered, "metadata", None) or {}).get("history_reconciled") is not True):
            return None
        actual = str((getattr(recovered, "result", None) or {}).get("assistant_text") or "")
        matched, cleaned = extract_completion_marker(actual, completion_marker)
        if (cleaned if matched else actual).strip() != text.strip():
            return None
        from .. import transcript as job_transcript
        msg_events = ({"kind": "message", "text": job_transcript._clip(text.strip(), job_transcript.MESSAGE_LIMIT), "final": True},)
        await on_progress(AttemptProgress(
            "Muse の結果を照合しました", partial_output=text, side_effects=SideEffects.STARTED,
            resume_handle=continuation, transcript=msg_events,
        ))
        return AttemptResult(
            "succeeded", text, None, (), Usage(provider="muse-remote"), SideEffects.STARTED,
            resume_handle=continuation,
            evidence={
                "completion_without_marker": True,
                "completion_reason": "相関済みの最終応答と独立した成果証跡を確認",
                "completion_verification": evidence,
                "workspace_commit": commit,
            },
        )

    async def _await_reply(
        self,
        handle,
        claim,
        authority,
        outcome,
        *,
        deadline,
        idle_deadline,
        idle_limit,
        continuation,
        on_progress,
        completion_marker: str | None = None,
        seen_interim_keys: set[tuple[str, str]] | None = None,
        initial_followed_up: bool = False,
        initial_follow_up_sent: bool = False,
        meter: UsageMeter | None = None,
    ):
        meter = meter if meter is not None else UsageMeter()
        loop = asyncio.get_running_loop()
        limit = deadline if deadline is not None else loop.time() + _REPLY_WAIT_CAP_SECONDS

        def remaining_budget():
            bounds = [limit]
            if not had_response and idle_deadline is not None:
                bounds.append(idle_deadline)
            return max(0.0, min(bounds) - loop.time())

        async def bounded_call(callback, *args, **kwargs):
            return await asyncio.wait_for(callback(*args, **kwargs),
                                          timeout=max(0.01, min(_HISTORY_CALL_CAP_SECONDS, remaining_budget())))
        transient = 0
        followed_up = bool(initial_follow_up_sent)
        follow_up_blocked = bool(initial_followed_up or initial_follow_up_sent)
        follow_up_failures = 0
        had_response = False
        last_interim_text = ""
        last_interim_at: float | None = None
        if seen_interim_keys is None:
            seen_interim_keys = set()

        while True:
            result = outcome.result if isinstance(getattr(outcome, "result", None), Mapping) else {}
            metadata = outcome.metadata if isinstance(getattr(outcome, "metadata", None), Mapping) else {}
            diagnostic = metadata.get("reconciliation_diagnostic")

            # Record any unseen interim assistant replies as progress + transcript.
            progress_items = _outcome_progress_items(outcome)
            if (not progress_items and completion_marker
                    and getattr(outcome, "classification", None) == "succeeded"):
                raw_text = str(result.get("assistant_text") or "").strip()
                if raw_text and not extract_completion_marker(raw_text, completion_marker)[0]:
                    progress_items = [(str(result.get("assistant_message_id") or ""), raw_text)]
            for msg_id, interim in progress_items:
                key = (msg_id, interim)
                if key not in seen_interim_keys:
                    seen_interim_keys.add(key)
                    had_response = True
                    last_interim_text = interim
                    last_interim_at = loop.time()
                    meter.received(interim)
                    from .. import transcript as job_transcript
                    msg_events = ({"kind": "message", "text": job_transcript._clip(interim, job_transcript.MESSAGE_LIMIT)},)
                    await on_progress(AttemptProgress(
                        "Muse の途中経過",
                        partial_output=interim,
                        side_effects=SideEffects.STARTED,
                        resume_handle=continuation,
                        transcript=msg_events,
                    ))

            if getattr(outcome, "classification", None) == "succeeded":
                raw_text = str(result.get("assistant_text") or "")
                if not completion_marker or extract_completion_marker(raw_text, completion_marker)[0]:
                    return outcome, last_interim_text
                # Adapter returned an unmarked reply without supporting completion_marker; treat as awaiting.
                diagnostic = "awaiting_completion_marker"

            now = loop.time()
            if deadline is not None and now >= deadline:
                if completion_marker and last_interim_text:
                    conservative = await self._conservative_completion(
                        last_interim_text,
                        handle=handle,
                        claim=claim,
                        authority=authority,
                        continuation=continuation,
                        on_progress=on_progress,
                        completion_marker=completion_marker,
                        remaining_seconds=remaining_budget(),
                    )
                    if conservative is not None:
                        return conservative
                await self.adapter.cancel(handle.attempt_id)
                if completion_marker and last_interim_text:
                    return AttemptResult(
                        "failed",
                        last_interim_text,
                        None,
                        (),
                        Usage(provider="muse-remote"),
                        SideEffects.STARTED,
                        FailureClass.TIMEOUT,
                        "Muse の完了の印が予算時間内に確認できませんでした。",
                        continuation,
                        {"completion_marker_missing": True},
                    )
                return self._failed(FailureClass.TIMEOUT, "Muse の応答待ちがタイムアウトしました。", SideEffects.STARTED, continuation, Usage(provider="muse-remote"))
            if not had_response and idle_deadline is not None and now >= idle_deadline:
                await self.adapter.cancel(handle.attempt_id)
                return timeout_result(idle_limit, side_effects=SideEffects.STARTED)
            if deadline is None and limit is not None and now >= limit:
                if completion_marker and last_interim_text:
                    conservative = await self._conservative_completion(
                        last_interim_text,
                        handle=handle,
                        claim=claim,
                        authority=authority,
                        continuation=continuation,
                        on_progress=on_progress,
                        completion_marker=completion_marker,
                        remaining_seconds=remaining_budget(),
                    )
                    if conservative is not None:
                        return conservative
                await self.adapter.cancel(handle.attempt_id)
                if completion_marker and last_interim_text:
                    return AttemptResult(
                        "failed",
                        last_interim_text,
                        None,
                        (),
                        Usage(provider="muse-remote"),
                        SideEffects.STARTED,
                        FailureClass.TIMEOUT,
                        f"Muse の完了の印が {_REPLY_WAIT_CAP_SECONDS // 60} 分以内に届きませんでした。",
                        continuation,
                        {"completion_marker_missing": True},
                    )
                return self._failed(FailureClass.TIMEOUT, f"Muse の返信が {_REPLY_WAIT_CAP_SECONDS // 60} 分以内に届きませんでした。", SideEffects.STARTED, continuation, Usage(provider="muse-remote"))

            vm_sleeping = metadata.get("vm_was_sleeping") is True
            if completion_marker and last_interim_text and (
                vm_sleeping
                or (last_interim_at is not None and now - last_interim_at >= _UNMARKED_SETTLE_SECONDS)
            ):
                conservative = await self._conservative_completion(
                    last_interim_text,
                    handle=handle,
                    claim=claim,
                    authority=authority,
                    continuation=continuation,
                    on_progress=on_progress,
                    completion_marker=completion_marker,
                    remaining_seconds=remaining_budget(),
                )
                if conservative is not None:
                    return conservative

            idle_seen = (
                getattr(outcome, "error_code", None) == "send_response_uncorrelated"
                and diagnostic in {"history_nonterminal", "history_unconfirmed", "awaiting_completion_marker"}
                and vm_sleeping
            )
            stalled_interim = bool(
                completion_marker
                and diagnostic == "awaiting_completion_marker"
                and last_interim_at is not None
                and now - last_interim_at >= _COMPLETION_FOLLOW_UP_DELAY_SECONDS
            )
            can_follow_up = (
                not followed_up
                and not follow_up_blocked
                and follow_up_failures <= _FOLLOW_UP_RETRY_LIMIT
            )
            if (idle_seen and (followed_up or can_follow_up)) or (stalled_interim and can_follow_up):
                if idle_seen and followed_up:
                    if completion_marker and last_interim_text:
                        return AttemptResult(
                            "failed",
                            last_interim_text,
                            None,
                            (),
                            Usage(provider="muse-remote"),
                            SideEffects.STARTED,
                            FailureClass.UNAVAILABLE,
                            "Muse は作業を終えて休止しましたが、完了の印付きの最終の報告を確認できませんでした（催促にも完了の印がありませんでした）。",
                            continuation,
                            {"completion_marker_missing": True},
                        )
                    return self._failed(FailureClass.UNAVAILABLE, "Muse は作業を終えて休止しましたが、この依頼への返信を会話で確認できませんでした（催促にも返信がありませんでした）。", SideEffects.STARTED, continuation, Usage(provider="muse-remote"))
                follow = getattr(self.adapter, "follow_up", None)
                if callable(follow) and self._send_allowed():
                    if completion_marker and last_interim_text:
                        follow_text = _COMPLETION_FOLLOW_UP_TEXT.replace("{marker}", completion_marker)
                    elif completion_marker:
                        follow_text = _FOLLOW_UP_TEXT + f" 最終の報告の最終行に {completion_marker} とだけ書いてください。"
                    else:
                        follow_text = _FOLLOW_UP_TEXT
                    continuation["muse_followed_up"] = True
                    await on_progress(AttemptProgress("Muse に最終報告の回収を依頼中",
                                                      side_effects=SideEffects.STARTED, resume_handle=continuation))
                    try:
                        sent = await bounded_call(follow, claim, current_authority=authority, text=follow_text)
                    except asyncio.TimeoutError:
                        # Delivery is uncertain. Never repeat the follow-up.
                        follow_up_blocked = True
                        continuation["muse_followed_up"] = True
                        await on_progress(AttemptProgress("Muse の報告回収を照合中（催促の送信結果未確定）",
                                                          side_effects=SideEffects.STARTED, resume_handle=continuation))
                        continue
                    sent_result = sent.result if isinstance(getattr(sent, "result", None), Mapping) else {}
                    sent_metadata = sent.metadata if isinstance(getattr(sent, "metadata", None), Mapping) else {}
                    sent_diagnostic = sent_metadata.get("reconciliation_diagnostic")
                    if sent_diagnostic == "follow_up_sent":
                        followed_up = True
                        follow_up_blocked = True
                        continuation["muse_followed_up"] = True
                        continuation["muse_follow_up_sent"] = True
                        await on_progress(AttemptProgress("Muse に返信の催促を送りました", side_effects=SideEffects.STARTED, resume_handle=continuation))
                        last_interim_at = loop.time()
                    elif getattr(sent, "classification", None) == "blocked" or sent_diagnostic == "follow_up_ineligible":
                        if sent_result.get("send_attempted") is True:
                            continuation["muse_followed_up"] = True
                        return sent, last_interim_text
                    elif sent_result.get("send_attempted") is False:
                        continuation.pop("muse_followed_up", None)
                        follow_up_failures += 1
                    else:
                        follow_up_blocked = True
                        continuation["muse_followed_up"] = True

            summary = "Muse の最終報告を回収・照合中" if had_response or followed_up or follow_up_blocked else "Muse の応答を待っています"
            await on_progress(AttemptProgress(summary, side_effects=SideEffects.STARTED, resume_handle=continuation))
            await asyncio.sleep(min(_REPLY_POLL_SECONDS, remaining_budget()))
            if remaining_budget() <= 0:
                continue
            reconcile_kwargs = self._marker_kwargs(self.adapter.reconcile, completion_marker=completion_marker)
            try:
                outcome = await bounded_call(self.adapter.reconcile, claim, current_authority=authority, **reconcile_kwargs)
            except asyncio.TimeoutError:
                transient += 1
                if transient >= _TRANSIENT_LIMIT or remaining_budget() <= 0:
                    return self._failed(FailureClass.TIMEOUT, "Muse の履歴照合がタイムアウトしました。依頼は再送しません。",
                                        SideEffects.STARTED, continuation, Usage(provider="muse-remote"))
                continue
            metadata = outcome.metadata if isinstance(getattr(outcome, "metadata", None), Mapping) else {}
            if getattr(outcome, "classification", None) == "succeeded":
                continue
            if (getattr(outcome, "error_code", None) == "send_response_uncorrelated"
                    and metadata.get("reconciliation_diagnostic") in {"history_nonterminal", "history_unconfirmed", "turn_not_in_history", "awaiting_completion_marker"}):
                transient = 0
            elif metadata.get("reconciliation_diagnostic") == "history_unavailable":
                transient += 1
                if transient >= _TRANSIENT_LIMIT:
                    return outcome, last_interim_text
            else:
                return outcome, last_interim_text

    @staticmethod
    def _failed(failure: FailureClass, message: str, effects: SideEffects = SideEffects.NONE,
                continuation: Mapping[str, Any] | None = None, usage: Usage | None = None) -> AttemptResult:
        # Default is unknown: callers with a proven zero must pass it in.
        return AttemptResult("failed", "", None, (), usage or Usage(), effects, failure, message, continuation)

    async def cancel(self, handle: AttemptHandle) -> None:
        if self._scoped_pending.pop(handle.attempt_id, None) is not None:
            return
        lease = self._scoped_active.get(handle.attempt_id)
        if lease is not None:
            lease.closed = True
        if self.adapter is not None:
            await self.adapter.cancel(handle.attempt_id)
