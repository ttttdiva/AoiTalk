from __future__ import annotations

from .base import NextTurn

import asyncio
import hashlib
import inspect
import time
import uuid
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ..response_timeout import response_timeout_seconds, timeout_result
from ..types import AttemptHandle, AttemptInput, AttemptProgress, AttemptResult, ExecutorCapabilities, FailureClass, RouteEntry, SideEffects, Usage
from .prompt_fit import fit_documents, _TRIM_NOTICE
from .remote_workspace import _workspace_block
from .tool_bridge import grants_capability, read_only_chat

if TYPE_CHECKING:
    from .remote_worker_gateway import Lease

_closing_tasks: set[asyncio.Task] = set()


async def _close_after_worker(worker: asyncio.Task, transport: Any) -> None:
    try:
        await worker
    except Exception:
        pass
    finally:
        await asyncio.to_thread(transport.close)




DEFAULT_TIMEOUT_SECONDS = 7200.0
_POLL_INTERVAL_EARLY = 3.0
_POLL_INTERVAL_LATE = 30.0
_POLL_EARLY_SECONDS = 180.0


def _final_reply(replies: list[str], marker: str) -> str | None:
    for reply in reversed(replies):
        body, _, last = reply.rstrip().rpartition("\n")
        if last.strip() == marker:
            return body.strip()
    return None


class GrokBotExecutor(NextTurn):
    """Grok Bot turn; only an explicit per-attempt sentinel completes it.

    With a workspace the Bot uses its own Desktop connection. AoiTalk never
    interprets model text as a command for the owner's PC.
    """

    id = "grok_bot"

    def __init__(self, context: Any) -> None:
        self.context = context
        self._pending: dict[str, AttemptInput] = {}
        self._desktop_leases: dict[str, Lease | None] = {}

    def _desktop_tools_allowed(self, attempt=None):
        from src.services.grok_bot_chat_service import resolve_grok_bot_chat_settings
        from src.services.outbound_privacy_service import current_effective_privacy_mode
        from ..team_composition import setting
        from .tool_bridge import job_native_shell_allowed, native_windows_owner_allowed

        config = getattr(self.context, "config", None)
        owner = (attempt.owner_user_id if attempt is not None else
                 str(setting(config, "agent_jobs.native_windows_owner_user_id", "") or "").strip())
        if (not native_windows_owner_allowed(config, owner)
                or current_effective_privacy_mode(config) != "direct"):
            return False
        settings, _ = resolve_grok_bot_chat_settings(config)
        if settings is None or settings.binding_for(owner) is None:
            return False
        if attempt is None:
            return True
        workspace = attempt.workspace
        return bool(attempt.route.executor == self.id
                    and not attempt.metadata.get("local_only")
                    and attempt.metadata.get("aoidots_adult_privacy_mode", "direct") == "direct"
                    and workspace and workspace.path and workspace.write and workspace.commands
                    and grants_capability(attempt.tool_ids, "workspace_write")
                    and job_native_shell_allowed(attempt, self.context))

    async def _desktop_job_is_direct(self, attempt):
        """The Desktop can see raw files, so re-read the owning session and Project after any conversation wait."""
        from src.memory.models import KanbanCard
        from src.jobs.card_privacy import card_policy
        from src.services.outbound_privacy_service import effective_privacy_mode

        factory = getattr(self.context, "session_factory", None)
        if factory is None:
            return False
        session = factory()
        if inspect.isawaitable(session):
            session = await session
        try:
            card = await session.get(KanbanCard, uuid.UUID(str(attempt.job_id)))
            return (card is not None and str(card.owner_id) == str(attempt.owner_user_id)
                    and str(card.project_id or "") == str(attempt.project_id or "")
                    and effective_privacy_mode(self.context.config, **await card_policy(session, card)) == "direct")
        finally:
            await session.close()

    def capabilities(self, route: RouteEntry, attempt: Any = None, workspace: Any = None) -> ExecutorCapabilities:
        # The Desktop itself cannot be sandboxed. Its local Job broker is
        # available only to an already authorized Windows owner.
        relay = (attempt is not None or workspace is None) and self._desktop_tools_allowed(attempt)
        if workspace is None and attempt is not None:
            workspace = getattr(attempt, "workspace", None)
        if attempt is None and workspace is None:
            workspace_write = True
        else:
            workspace_write = bool(workspace and workspace.write and (
                attempt is None or grants_capability(attempt.tool_ids, "workspace_write")))
        if attempt is not None:
            workspace_write = relay
        return ExecutorCapabilities(tools="native" if relay and attempt is not None else "none",
                                    resumable=False, sandbox=False, workspace_write=workspace_write,
                                    usage_reporting=False, quota_scope="grok_bot", billing="subscription", structured_output=True,
                                    job_tools="all" if relay else "none", owner_desktop=True)

    async def start(self, attempt: AttemptInput) -> AttemptHandle:
        from .result_submission import submission_schema
        if submission_schema(attempt) is not None or attempt.workspace:
            self._pending[attempt.attempt_id] = attempt
            return AttemptHandle(attempt.attempt_id, self.id, {"marker": f"[[AOITALK_DONE:{uuid.uuid4().hex}]]"})
        return self._build_handle(attempt)

    def _build_handle(self, attempt: AttemptInput, *, marker: str | None = None) -> AttemptHandle:
        marker = marker or f"[[AOITALK_DONE:{uuid.uuid4().hex}]]"
        nonce = marker.removeprefix("[[AOITALK_DONE:").removesuffix("]]")
        from src.services.grok_bot_chat_service import MAX_PROMPT_BYTES

        previous = attempt.resume_handle or {}
        continuing = previous.get("over") is True
        workspace = _workspace_block(attempt, grok_desktop=True)
        place = hashlib.sha256(workspace.encode()).hexdigest() if workspace else None
        documents = () if continuing else attempt.documents

        def build(documents, notice=False):
            parts = [attempt.metadata.get("work_name"), "" if continuing else attempt.system_prompt]
            parts.extend(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in documents)
            if not continuing and attempt.interrupted_summary:
                parts.append(f"中断前の状況:\n{attempt.interrupted_summary}")
            if not continuing or previous.get("place") != place:
                parts.append(workspace or ("結果は接続済みPCのAPIで提出できます。既存の作業範囲は変更しません。"
                             if attempt.metadata.get("structured_result_channel") == "http" else
                             "決まった作業場所はありません。依頼に必要な時だけ、接続済みの依頼者の PC をあなた自身の操作機能で使ってください。"))
            if notice:
                parts.append(_TRIM_NOTICE)
            parts.append(attempt.instruction)
            parts.append(f"受け取ったら、まず識別子 {nonce} を含めて一言返してください。最終回答は一つのメッセージにまとめ、その最後の行に {marker} とだけ書いてください。")
            return "\n\n".join(filter(None, parts))

        prompt = build(documents)
        original_bytes = len(prompt.encode("utf-8"))
        evidence = {}
        if original_bytes > MAX_PROMPT_BYTES:
            fixed_bytes = len(build([], notice=True).encode("utf-8"))
            documents = fit_documents(fixed_bytes, list(documents), MAX_PROMPT_BYTES, measure=lambda text: len(text.encode("utf-8")))
            if documents is not None:
                prompt = build(documents, notice=True)
                evidence = {"prompt_trimmed": True, "prompt_bytes": len(prompt.encode("utf-8")),
                            "prompt_original_bytes": original_bytes}
        return AttemptHandle(attempt.attempt_id, self.id, {"marker": marker, "prompt": prompt,
                             "place": place,
                             "owner_id": attempt.owner_user_id, "schema": attempt.output_schema,
                             "timeout": attempt.budget.timeout_seconds, "evidence": evidence,
                             "workspace": attempt.workspace.path if attempt.workspace is not None else None,
                             "direct_result": attempt.metadata.get("structured_result_channel") == "http"})

    async def wait(self, handle: AttemptHandle, *, on_progress: Any) -> AttemptResult:
        from .result_submission import (broker_unavailable, complete_direct, direct_submission,
                                        protected_progress, submission_failure)
        from src.services.grok_bot_chat_service import resolve_grok_bot_chat_settings

        attempt = self._pending.pop(handle.attempt_id, None)
        if attempt is not None:
            if read_only_chat(attempt):
                return AttemptResult("failed", "", None, (), Usage.known_zero(provider="grok-bot"), SideEffects.NONE,
                                     FailureClass.UNAVAILABLE, "Grok Bot の PC 接続を読み取り専用にできません。")
            if attempt.workspace:
                if not self._desktop_tools_allowed(attempt):
                    return AttemptResult("failed", "", None, (), Usage.known_zero(provider="grok-bot"), SideEffects.NONE,
                                         FailureClass.TOOL_DENIED, "Grok Bot の本人接続または作業権限を確認できません。")
                self._desktop_leases[attempt.attempt_id] = None
                try:
                    return await self._wait(self._build_handle(attempt, marker=handle.state["marker"]),
                                            on_progress=on_progress, desktop_attempt=attempt)
                finally:
                    self._desktop_leases.pop(attempt.attempt_id, None)
            settings, _ = resolve_grok_bot_chat_settings(self.context.config)
            # Only a bound desktop account gets the attempt-local receipt slot.
            # This is not a host-command grant or a general AoiTalk credential.
            if settings is not None and settings.binding_for(attempt.owner_user_id) is not None:
                async with direct_submission(attempt, "http") as opened:
                    if opened is None:
                        return broker_unavailable("http", "結果提出先を開始できません。依頼は送信していません。")
                    prepared, slot, token = opened
                    from src.services.grok_bot_chat_service import MAX_PROMPT_BYTES
                    direct_handle = self._build_handle(prepared, marker=handle.state["marker"])
                    if len(direct_handle.state["prompt"].encode("utf-8")) > MAX_PROMPT_BYTES:
                        return submission_failure("http", "結果の提出に必要な入力が Grok Bot の上限を超えました。")
                    result = await self._wait(direct_handle, on_progress=protected_progress(on_progress, token))
                    result = replace(result, evidence={**dict(result.evidence or {}), **direct_handle.state.get("evidence", {})})
                    return complete_direct(slot, result, "http", token)
            return AttemptResult("failed", "", None, (), Usage.known_zero(provider="grok-bot"), SideEffects.NONE,
                                 FailureClass.UNAVAILABLE, "Grok Bot の binding がありません。")
        if "prompt" not in handle.state or handle.state.get("schema") is not None or handle.state.get("direct_result"):
            return submission_failure("http", "結果提出先が失効したため、再送しません。", unresolved=True)
        result = await self._wait(handle, on_progress=on_progress)
        return replace(result, evidence={**dict(result.evidence or {}), **handle.state.get("evidence", {})})

    async def _desktop_turn(self, attempt, marker, dispatch, on_progress, failure):
        """Open the attempt credential only inside the conversation scope."""
        from src.services.grok_bot_chat_service import MAX_PROMPT_BYTES
        from src.services.outbound_privacy_service import OutboundPrivacyGateway
        from . import remote_worker_gateway as worker
        from .result_submission import _redact, protected_progress

        registry, tools = await asyncio.to_thread(worker.offered_direct_tools, attempt, self.context)
        if registry is None or not tools:
            return failure(FailureClass.TOOL_DENIED, "Grok Bot に許可されたツールがありません。")
        records = []

        async def report(message):
            await progress(AttemptProgress(message, side_effects=SideEffects.STARTED,
                                           tool_calls=len(records), tool_records=tuple(records)))

        privacy = OutboundPrivacyGateway(self.context.config, user_id=attempt.owner_user_id, session_id=attempt.job_id)
        timeout = attempt.budget.timeout_seconds
        lease = worker.Lease(attempt, self.context, registry, tools,
                             time.monotonic() + (DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout),
                             records, report, privacy)
        prepared = lease.prepare_result()
        async with AsyncExitStack() as stack:
            try:
                token = await stack.enter_async_context(worker.broker().open(lease))
            except (RuntimeError, OSError):
                return failure(FailureClass.UNAVAILABLE, "ツールの接続を開始できません。依頼は未送信です。")
            if attempt.attempt_id not in self._desktop_leases:
                return failure(FailureClass.CANCELLED, "Grok Bot への依頼は送信前に取り消されました。")
            self._desktop_leases[attempt.attempt_id] = lease
            progress = protected_progress(on_progress, token)
            previous = attempt.resume_handle or {}
            if previous.get("over") and previous.get("place"):
                instruction = f'\n\n今回の接続先: POST {worker.local_job_url()} {{"token":"{token}","action":"list"}}'
            else:
                instruction = (
                    f"\n\n接続済みの依頼者 PC で、この作業専用の {worker.local_job_url()} に JSON を POST します。"
                    f'一覧は {{"token":"{token}","action":"list"}}。'
                    '実行は同じ token と "action":"call", "request_id":"操作ごとの一意なID", '
                    '"name":"ツール名", "arguments":{...} を指定します。'
                    "応答不明の操作は同じID・引数で照合してください。"
                    "token はこの接続だけに使い、回答やファイルに残さないでください。"
                )
            if lease.result_slot is not None:
                instruction += "構造化結果の提出には一覧の submit_job_result を使います。"
            live = self._build_handle(replace(prepared, instruction=prepared.instruction + instruction), marker=marker)
            if len(live.state["prompt"].encode("utf-8")) > MAX_PROMPT_BYTES:
                return failure(FailureClass.INVALID_OUTPUT, "ツール接続に必要な入力が Grok Bot の上限を超えました。")
            live.state["direct_result"] = True
            live.state["desktop_tools"] = True
            result = await dispatch(live, progress)
        if lease.pending_calls:
            result = replace(result, status="failed", failure_class=FailureClass.INTERRUPTED,
                             side_effects=SideEffects.STARTED, error_message="ツールの実行結果を確認できません。",
                             evidence={**result.evidence, "remote_turn_unresolved": True})
        elif attempt.attempt_id not in self._desktop_leases:
            result = replace(result, status="failed", failure_class=FailureClass.CANCELLED,
                             error_message="Grok Bot のツール接続は取り消されました。")
        result = replace(result, evidence={**result.evidence, **live.state["evidence"], "tool_calls": records})
        if lease.result_slot is None:
            return replace(result, output_text=_redact(result.output_text, token), evidence=_redact(result.evidence, token),
                           output_json=_redact(result.output_json, token), resume_handle=_redact(result.resume_handle, token),
                           final_message_text=_redact(result.final_message_text, token),
                           error_message=_redact(result.error_message, token))
        return lease.finish_result(result, token)

    async def _wait(self, handle: AttemptHandle, *, on_progress: Any, desktop_attempt=None) -> AttemptResult:
        from src.services import grok_bot_desktop
        from src.services.grok_bot_chat_service import MAX_PROMPT_BYTES, resolve_grok_bot_chat_settings
        from src.services.grok_native_transport import GrokBotTransport

        def failure(kind: FailureClass, message: str, effects: SideEffects = SideEffects.NONE, text: str = "") -> AttemptResult:
            usage = Usage.known_zero(provider="grok-bot") if effects == SideEffects.NONE else Usage(provider="grok-bot")
            return AttemptResult("failed", text, None, (), usage, effects, kind, message)

        settings, _ = resolve_grok_bot_chat_settings(self.context.config)
        if settings is None or settings.binding_for(handle.state["owner_id"]) is None:
            return failure(FailureClass.UNAVAILABLE, "Grok Bot の binding がありません。")
        if len(handle.state["prompt"].encode("utf-8")) > MAX_PROMPT_BYTES:
            return failure(FailureClass.INVALID_OUTPUT, "Grok Bot の入力上限を超えました。")
        desktop = await asyncio.to_thread(grok_bot_desktop.ensure_grok_bot_desktop, self.context.config)
        if not desktop.ready:
            kind = FailureClass.AUTHENTICATION if desktop.code == "signed_out" else FailureClass.UNAVAILABLE
            return failure(kind, desktop.message)
        if desktop.launched:
            await on_progress(AttemptProgress("Grok Bot のデスクトップアプリを起動しました"))
        factory = getattr(self.context, "grok_bot_transport_factory", GrokBotTransport)
        try:
            transport = factory(settings)
        except Exception:
            return failure(FailureClass.UNAVAILABLE, "Grok Bot に接続できません。")
        from src.services.shared_resources.boundary import resource_section
        from src.services.shared_resources.targets import conversation_target

        target = conversation_target("grok_bot")
        entered = False
        try:
            async with resource_section(target, operation_id="grok_bot_turn") as section:
                async def dispatch(live, progress):
                    nonlocal entered
                    if desktop_attempt is not None:
                        current, _ = resolve_grok_bot_chat_settings(self.context.config)
                        if (current != settings or not self._desktop_tools_allowed(desktop_attempt)
                                or not await self._desktop_job_is_direct(desktop_attempt)):
                            return failure(FailureClass.TOOL_DENIED, "Grok Bot の接続または作業権限が変更されました。")
                    entered = True
                    result = await self._execute_transport(live, progress, transport, section, failure)
                    if result.succeeded or result.side_effects != SideEffects.NONE:
                        place = live.state.get("place")
                        return replace(result, resume_handle={"over": True, **({"place": place} if place else {})})
                    return result

                if desktop_attempt is not None:
                    return await self._desktop_turn(desktop_attempt, handle.state["marker"], dispatch, on_progress, failure)
                return await dispatch(handle, on_progress)
        finally:
            if not entered:
                await asyncio.to_thread(transport.close)

    async def _execute_transport(self, handle, on_progress, transport, section, failure):
        operation = "aoijob-" + uuid.uuid4().hex
        identity = {"execution": operation}
        effects = SideEffects.NONE
        timed_out = False
        worker = None
        watch = {
            "executor": self.id,
            "operation_id": operation,
            "marker": str(handle.state["marker"]),
            "owner_id": str(handle.state["owner_id"]),
            "direct_result": bool(handle.state.get("direct_result")),
        }
        try:
            # Mark the dispatch boundary before entering the transport so an
            # interrupted send is never treated as definitely unsent.
            await section.begin_operation(adapter="grok_bot", identity=identity)
            from .. import transcript as job_transcript
            prompt_value = str(handle.state.get("prompt") or "")
            await on_progress(AttemptProgress("Grok Bot に送信します", side_effects=SideEffects.STARTED,
                                              prompt_text=prompt_value or None,
                                              prompt_manifest=job_transcript.prompt_manifest([("指示と文脈", prompt_value)], trimmed=handle.state.get("evidence")) if prompt_value else None))
            if handle.state.get("desktop_tools") and handle.attempt_id not in self._desktop_leases:
                await section.finish_operation(adapter="grok_bot", identity=identity, confirmed=True)
                return failure(FailureClass.CANCELLED, "Grok Bot への依頼は送信前に取り消されました。")
            idle_limit = response_timeout_seconds("grok_bot")
            execute_for_job = getattr(transport, "execute_for_job", None)
            if idle_limit is not None and callable(execute_for_job):
                loop = asyncio.get_running_loop()
                sent = loop.create_future()

                def on_sent() -> None:
                    def mark() -> None:
                        if not sent.done():
                            sent.set_result(loop.time())
                    loop.call_soon_threadsafe(mark)

                execution = worker = asyncio.create_task(asyncio.to_thread(execute_for_job, operation, handle.state["prompt"], on_sent))
                done, _ = await asyncio.wait({execution, sent}, return_when=asyncio.FIRST_COMPLETED)
                if sent in done and execution not in done:
                    try:
                        result = await asyncio.wait_for(asyncio.shield(execution), max(0.0, idle_limit - (loop.time() - sent.result())))
                    except asyncio.TimeoutError:
                        timed_out = True
                        return timeout_result(idle_limit, side_effects=SideEffects.STARTED, extra_evidence={"late_result_watch": watch})
                else:
                    result = await execution
                start = sent.result() if sent.done() else time.monotonic()
            else:
                result = await asyncio.to_thread(transport.execute, operation, handle.state["prompt"])
                start = time.monotonic()
            deadline_start = time.monotonic()
            last_text = ""
            timeout = handle.state.get("timeout")
            deadline = deadline_start + (float(timeout) if timeout is not None else DEFAULT_TIMEOUT_SECONDS)
            acknowledged = False
            last_peer_activity = start
            seen_peer_activity_ms = 0
            peer_busy_reported = False
            while True:
                if result.get("send_attempted") and result.get("delivery_status") != "rejected":
                    effects = SideEffects.STARTED
                code = str(result.get("code") or "").upper()
                status = result.get("status")
                if result.get("delivery_status") == "rejected":
                    await section.finish_operation(adapter="grok_bot", identity=identity, confirmed=True)
                if "USAGE_LIMIT" in code or "QUOTA" in code:
                    return failure(FailureClass.QUOTA_EXHAUSTED, "Grok Bot の利用上限に達しました。", effects)
                if "AUTH" in code or status in (401, 403):
                    return failure(FailureClass.AUTHENTICATION, "Grok Bot のサインインを確認してください。", effects)
                if result.get("delivery_status") == "rejected":
                    return failure(FailureClass.UNAVAILABLE, "Grok Bot が送信を受け付けませんでした。", effects)
                replies = [x for x in result.get("replies", []) if isinstance(x, str)]
                own_tool_activity = (
                    int(result.get("tool_entries_observed") or 0) > 0
                    or int(result.get("non_text_entries_observed") or 0) > 0
                )
                if any(replies) or own_tool_activity:
                    acknowledged = True
                    peer_busy_reported = False
                    last_peer_activity = time.monotonic()
                else:
                    activity_ms = int(result.get("latest_peer_activity_ms") or 0)
                    if activity_ms > seen_peer_activity_ms:
                        seen_peer_activity_ms = activity_ms
                        last_peer_activity = time.monotonic()
                        if not peer_busy_reported:
                            peer_busy_reported = True
                            await on_progress(AttemptProgress(
                                "相手は別の作業中",
                                side_effects=effects,
                                transcript=({"kind": "status", "code": "peer_busy", "text": "相手は別の作業中"},),
                            ))
                    elif (bool(result.get("peer_active")) or bool(result.get("peer_busy"))) and not peer_busy_reported:
                        peer_busy_reported = True
                        await on_progress(AttemptProgress(
                            "相手は別の作業中",
                            side_effects=effects,
                            transcript=({"kind": "status", "code": "peer_busy", "text": "相手は別の作業中"},),
                        ))
                text = "\n\n".join(replies).strip()
                if text != last_text:
                    last_text = text
                    if text:
                        from .. import transcript as job_transcript
                        await on_progress(AttemptProgress("Grok Bot の応答", partial_output=text, side_effects=effects,
                                                          transcript=({"kind": "message", "text": job_transcript._clip(text.strip(), job_transcript.MESSAGE_LIMIT)},)))
                marker = str(handle.state["marker"])
                output = _final_reply(replies, marker)
                if output is not None:
                    await section.finish_operation(adapter="grok_bot", identity=identity, confirmed=True)
                    if not output:
                        return failure(FailureClass.INVALID_OUTPUT, "Grok Bot の最終回答が空でした。", effects)
                    return AttemptResult("succeeded", output, None, (), Usage(provider="grok-bot"), effects)
                now = time.monotonic()
                if now >= deadline:
                    return failure(FailureClass.INVALID_OUTPUT, "Grok Bot の完了印を確認できませんでした。", effects, last_text)
                if not acknowledged and idle_limit is not None and now - last_peer_activity >= idle_limit:
                    return timeout_result(idle_limit, text=last_text, side_effects=effects, extra_evidence={"late_result_watch": watch})
                remaining = deadline - now
                if not acknowledged and idle_limit is not None:
                    remaining = min(remaining, max(0.0, idle_limit - (now - last_peer_activity)))
                poll_interval = _POLL_INTERVAL_EARLY if now - deadline_start < _POLL_EARLY_SECONDS else _POLL_INTERVAL_LATE
                await asyncio.sleep(min(poll_interval, max(0.0, remaining)))
                if not acknowledged and idle_limit is not None:
                    try:
                        worker = asyncio.create_task(asyncio.to_thread(transport.reconcile, operation))
                        result = await asyncio.wait_for(asyncio.shield(worker),
                                                        max(0.0, idle_limit - (time.monotonic() - last_peer_activity)))
                    except asyncio.TimeoutError:
                        timed_out = True
                        return timeout_result(idle_limit, text=last_text, side_effects=effects, extra_evidence={"late_result_watch": watch})
                else:
                    result = await asyncio.to_thread(transport.reconcile, operation)
        except asyncio.CancelledError:
            raise
        except Exception:
            return failure(FailureClass.UNAVAILABLE, "Grok Bot に接続できません。", effects)
        finally:
            if timed_out:
                task = asyncio.create_task(_close_after_worker(worker, transport))
                _closing_tasks.add(task)
                task.add_done_callback(_closing_tasks.discard)
            else:
                await asyncio.to_thread(transport.close)

    async def resume(self, handle: AttemptHandle, attempt: AttemptInput, *, on_progress: Any) -> AttemptResult:
        return AttemptResult("failed", "", None, (), Usage(provider="grok-bot"), SideEffects.STARTED,
                             FailureClass.UNAVAILABLE, "Grok Bot の中断した工程は再開できません。")

    async def cancel(self, handle: AttemptHandle) -> None:
        self._pending.pop(handle.attempt_id, None)
        lease = self._desktop_leases.pop(handle.attempt_id, None)
        if lease is not None:
            lease.closed = True
