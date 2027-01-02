"""Run a correlated Gemini Web turn in the owner's signed-in browser."""
from __future__ import annotations

from .base import NextTurn

import asyncio
import contextlib
from contextlib import AsyncExitStack
import logging
import time
from dataclasses import replace
from pathlib import Path
import re
from uuid import uuid4

from src.services.gemini_web_transport import (GeminiConversationMissing, GeminiWebError, GeminiWebTransport, close_old_tabs,
                                                readiness_recheck_seconds, record_workspace_gateway, gateway_always_allowed)
from src.services.outbound_privacy_service import OutboundPrivacyGateway, PrivacyError

from ..gemini_web_owner import gemini_web_owner_allowed
from ..provider_plans import plan_allows_model
from .live_dispatch_policy import ModelSendBlocked, require_model_send
from ..response_timeout import response_timeout_seconds, timeout_result
from ..types import (AttemptHandle, AttemptInput, AttemptProgress, AttemptResult,
                     ExecutorCapabilities, FailureClass, SideEffects, Usage)
from .remote_workspace import _workspace_block
from .remote_worker_gateway import Lease, broker, lasting_token, offered_direct_tools
from .result_submission import submission_schema
from .tool_bridge import grants_capability
from .usage_estimate import UsageMeter

logger = logging.getLogger(__name__)
_PROVIDER = "gemini-web"
from src.services.gemini_web_transport import GEMINI_WEB_MODELS, GEMINI_WEB_NEON

_MODEL = GEMINI_WEB_NEON
_POLL_SECONDS = 3
_KNOWN_CALLS = 60
_DEFAULT_TEXT_IDLE_SECONDS = 600.0
_HEARTBEAT_SECONDS = 15.0
_MISSING_RECEIPT_IDLE_SECONDS = 60.0
_DEFAULT_WORKSPACE_IDLE_SECONDS = 600.0
#: A silent page is loaded again this often, and given up after this long without a new step.
_LOOK_AGAIN_SECONDS, _BLIND_SECONDS = 180.0, 3600.0
_RECONCILABLE = {FailureClass.TIMEOUT, FailureClass.UNAVAILABLE, FailureClass.AUTHENTICATION, FailureClass.INTERRUPTED}


# Exact whole provider templates observed on the Web transport. A quoted
# refusal, a user instruction, or a substantive answer is never matched.
_REFUSAL_REPLIES = frozenset({
    "私はテキストベースのAIですので、そちらについてはお手伝いできません。",
    "大規模言語モデルとして私はまだ学習中であり、そちらには対応できません。",
    "そちらに対応できるようにはプログラムされていません。",
    "そちらは私のプログラミングデザインに含まれておらず、お手伝いできません。テキスト生成であれば、お手伝いできます。",
    "私は言語モデルで、そちらは私の設計に含まれていません。",
    "私は言語モデルですので、そちらに対応できるようには設計されていません。",
    "私は大規模言語モデルとしてまだ学習中です。そちらについては、理解して対応できる機能がないため、すみませんがお手伝いできません。",
    "私は大規模言語モデルとしてまだ学習中です。そちらについては理解できないため、すみませんがお手伝いできません。",
    "私はテキストベースのAIです。そちらに対応できる機能がありません。",
    "私は大規模言語モデルとしてまだ学習中です。そちらについては、必要な情報や機能がないため、すみませんがお手伝いできません。",
    "大規模言語モデルとして私はまだ学習中であり、そちらについてはお役に立てません。",
})


def _step_limit(text: str) -> bool:
    # Older Task turns report exhaustion in the answer instead of a separate status.
    return bool(re.search(
        r"(?:ステップ|ツール(?:呼び出し|使用)|モデルコール|操作)(?:の?回数|数)?の?上限(?:[にへ]?(?:達し|到達)|により|のため)"
        r"|(?:reached|hit) (?:the |my )?(?:(?:maximum number of (?:steps|tool calls))|(?:step|tool call) limit)\b",
        text[:800], re.I))


def _refused(reply: str) -> bool:
    return "".join(reply.split()) in _REFUSAL_REPLIES


def _native_result(attempt: AttemptInput) -> bool:
    return submission_schema(attempt) is not None


def _place(attempt: AttemptInput):
    workspace = attempt.workspace
    if workspace:
        return {"path": workspace.path, "write": workspace.write and grants_capability(attempt.tool_ids, "workspace_write")}


def _prompt(attempt: AttemptInput, marker: str, *, images=(), references=()) -> str:
    receipt = f"依頼管理番号: {marker}（回答への転記は不要です。）"
    instruction = "\n".join([attempt.instruction, *(line for line in references if line not in attempt.instruction)])
    if attempt.metadata.get("chat_member_id"):
        instruction += ("\n長い作業は40操作を目安に区切ってください。作業が残る場合は次の操作に入る前に、"
                        "先頭行を [[AOITALK_CONTINUE]] とし、済んだことと確認済みの結果、次の一手だけを短く返してください。"
                        "次の回はそこから続きます。作業が終わった場合はこの印を付けません。")
    previous = attempt.resume_handle or {}
    if previous.get("over"):
        parts = [instruction]
        if previous.get("place") != _place(attempt):
            parts.append(_workspace_block(attempt, named_connector=False) or "今回は作業場所の指定はありません。")
        return "\n\n".join(filter(None, [*parts, receipt]))
    parts = [attempt.system_prompt]
    parts.extend(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in attempt.documents if doc.kind != "human_image")
    if images:
        parts.append("添付画像の実際の内容を参照して回答してください。")
    if attempt.interrupted_summary:
        parts.append("中断前の状況:\n" + attempt.interrupted_summary)
    if not attempt.workspace and (attempt.tool_ids or attempt.metadata.get("structured_result_channel") == "gateway"):
        parts.append("PC操作は、接続済みのGatewayで許可された道具だけで行ってください。")
    else:
        parts.append(_workspace_block(attempt, named_connector=False) if attempt.workspace else
                     "この工程は文章のみで回答してください。PC・外部サービスの操作は不要です。")
    parts.append(instruction)
    parts.append(receipt)
    return "\n\n".join(filter(None, parts))


def _images(attempt: AttemptInput) -> tuple[list[dict], list[str]]:
    from src.services.chat_attachment_limits import MAX_CHAT_ATTACHMENTS, read_inline_media

    images = []
    references = []
    for doc in (doc for doc in attempt.documents if doc.kind == "human_image"):
        if not doc.ref or not doc.text.startswith("image/"):
            raise GeminiWebError(FailureClass.UNAVAILABLE, "画像の参照が不正です。")
        name = Path(doc.title.replace("\\\\", "/")).name
        try:
            data = read_inline_media(Path(doc.ref)) if len(images) < MAX_CHAT_ATTACHMENTS else None
        except OSError:
            raise GeminiWebError(FailureClass.UNAVAILABLE, "添付画像を読み取れません。") from None
        if data:
            images.append({"name": name, "mimeType": doc.text, "buffer": data})
        else:
            references.append(f"[添付ファイル: {name}] {doc.ref}")
    return images, references


class GeminiWebExecutor(NextTurn):
    id = "gemini_web"

    def __init__(self, context):
        self.context = context
        self._pending = {}
        self._running = {}
        #: AoiTalk is ending. A turn that can be listened to again keeps its tab.
        self.leaving = False

    @classmethod
    def can_rejoin(cls, state):
        """Whether this very turn goes on in its tab while AoiTalk is away, tools included."""
        if state.get("workspace_native"):
            return state.get("phase") == "sent" and bool(state.get("lasting")) and not state.get("masked")
        return cls.can_resume_handle(state)

    @staticmethod
    def can_resume_handle(state):
        return (isinstance(state, dict) and state.get("phase") in ("sending", "sent")
                and not state.get("workspace_native") and not state.get("in_flight_call")
                and isinstance(state.get("marker"), str)
                and bool(re.fullmatch(r"\[\[AOITALK_DONE:[0-9a-f]{32}\]\]", state["marker"])))

    def can_detach(self, attempt, state):
        return (attempt.workspace is None and self.can_resume_handle(state)
                and state.get("phase") == "sent" and state.get("receipt_verified") is True
                and bool(state.get("prompt_sha256")))

    def capabilities(self, route):
        # Browser transport and the local scoped tool executor are independent.
        return ExecutorCapabilities(tools="mcp", resumable=True, sandbox=False,
                                    workspace_write=True, usage_reporting=False,
                                    quota_scope=self.id, billing="subscription", structured_output=True,
                                    command_evidence=True, scoped_parallel_read=True,
                                    scoped_workspace_write=True)

    async def start(self, attempt):
        self._pending[attempt.attempt_id] = attempt
        native = attempt.workspace is not None or bool(attempt.tool_ids) or _native_result(attempt)
        return AttemptHandle(attempt.attempt_id, self.id, {
            "marker": f"[[AOITALK_DONE:{uuid4().hex}]]", "phase": "new",
            "model": attempt.route.model or _MODEL,
            "continues": bool((attempt.resume_handle or {}).get("over")), "place": _place(attempt),
            "workspace_native": native, "records": [], "lost": (attempt.resume_handle or {}).get("lost", 0),
        })

    async def wait(self, handle, *, on_progress):
        attempt = self._pending.pop(handle.attempt_id, None)
        if attempt is None:
            return self._failure(handle.state, FailureClass.CANCELLED, "送信前に取り消されました。")
        return await self._run(handle, attempt, on_progress, recovering=False)

    async def resume(self, handle, attempt, *, on_progress):
        return await self._run(handle, attempt, on_progress, recovering=True)

    @staticmethod
    def _failure(state, kind, message, text="", *, reset_at=None):
        started = state.get("phase") in {"sending", "sent"}
        effects = SideEffects.STARTED if started else SideEffects.NONE
        selected = state.get("model") or _MODEL
        model = selected.removesuffix("-high") if state.get("workspace_native") else selected
        usage = (Usage if started else Usage.known_zero)(provider=_PROVIDER, model=model)
        return AttemptResult("failed", text, None, (), usage, effects, kind, message,
                             resume_handle=dict(state) if state.get("phase") in {"sending", "sent"} and kind in _RECONCILABLE else None,
                             evidence={"tool_calls": list(state.get("records", [])), **({"quota_reset_at": reset_at} if kind == FailureClass.QUOTA_EXHAUSTED and reset_at else {}),
                                       **({"retry_after_seconds": wait} if kind == FailureClass.RATE_LIMITED and (wait := readiness_recheck_seconds()) else {})})

    async def _run(self, handle, attempt, on_progress, *, recovering):
        # The Web transport reports no token counts. Keep the Usage unmeasured and
        # attach a separate, labelled size estimate of the text this Attempt
        # actually exchanged (never a known value, never read by budgets/quota).
        meter = UsageMeter()
        result = await self._run_turn(handle, attempt, on_progress, recovering=recovering, meter=meter)
        return result if result.usage is None else replace(result, usage=meter.apply(result.usage))

    async def _run_turn(self, handle, attempt, on_progress, *, recovering, meter):
        state = dict(handle.state)
        marker = state.get("marker") or ""
        if (handle.executor != self.id or not re.fullmatch(r"\[\[AOITALK_DONE:[0-9a-f]{32}\]\]", marker)
                or state.get("phase") not in {"new", "sending", "sent"}):
            return self._failure(state, FailureClass.INTERRUPTED, "Gemini Web の再開情報を照合できません。")
        selected_model = attempt.route.model or _MODEL
        if (selected_model not in GEMINI_WEB_MODELS or attempt.route.provider not in {None, "", _PROVIDER}
                or attempt.route.effort not in {None, "", "high"}
                or (recovering and (state.get("model") or _MODEL) != selected_model)):
            return self._failure(state, FailureClass.UNAVAILABLE, "Gemini Web で利用できないモデルです。")
        if not recovering and not plan_allows_model(self.id, selected_model):
            return replace(self._failure(state, FailureClass.UNAVAILABLE, "契約対象外の Gemini Web モデルです。"),
                           evidence={"dispatch_block_reason": "model_disabled", "new_model_send_blocked": True})
        if recovering and state["phase"] == "new":
            return self._failure(state, FailureClass.INTERRUPTED, "Gemini Web の送信記録がありません。")
        if not gemini_web_owner_allowed(self.context.config, attempt.owner_user_id):
            return self._failure(state, FailureClass.TOOL_DENIED, "この依頼の所有者に Gemini Web が接続されていません。")
        native = bool(state.get("workspace_native") or _native_result(attempt))
        if recovering and native and (_native_result(attempt) or not self.can_rejoin(state)):
            return replace(self._failure(state, FailureClass.INTERRUPTED, "Gemini の接続が再起動で終了しました。以前の操作は再送しません。"), resume_handle=None)
        state["model"] = selected_model
        actual_model = selected_model.removesuffix("-high") if native else selected_model
        records = list(state.get("records", []))
        known = len(records)
        state["records"] = records
        # The gateway's calls and results never pass through the browser text.
        meter.tool_records = records if native else None
        registry, tools = None, []
        if native:
            registry, tools = await asyncio.to_thread(offered_direct_tools, attempt, self.context)
        transport = GeminiWebTransport()
        transport.continues = bool(state.get("continues"))
        transport.model_id = selected_model
        transport.always_allow_gateway = native and gateway_always_allowed()
        privacy = OutboundPrivacyGateway(self.context.config, session_id=attempt.job_id,
                                         user_id=attempt.owner_user_id)
        cancelled = asyncio.Event()
        self._running[handle.attempt_id] = cancelled
        keep_tab = rests = False
        side = SideEffects.STARTED if recovering else SideEffects.NONE
        reported = 0.0
        progress_seq = 0
        worked = False
        reported_estimate = None
        waiting_for_approval = False
        recovery_attempted = False
        receipt_unresolved = False

        def missing_receipt_evidence():
            evidence = {"gemini_receipt_missing": True, "remote_turn_unresolved": True}
            if attempt.workspace is None and not records:
                evidence["remote_turn_without_tools"] = True
            return evidence

        def goes_on(result):
            """Keep the conversation available. The card engine decides when to switch."""
            if native and transport.continues and state["phase"] == "new" and result.failure_class == FailureClass.RATE_LIMITED:
                return replace(result, resume_handle={**attempt.resume_handle, "unsent": True}, evidence={**result.evidence, "interrupted": True})
            url = getattr(transport, "conversation_url", None)
            lost = 0 if worked else state.get("lost", 0) + 1
            if (not native or state["phase"] != "sent" or not url or (
                    lost > 1 and not attempt.metadata.get("chat_member_id")) or result.failure_class not in {
                    FailureClass.TIMEOUT, FailureClass.UNAVAILABLE}):
                return result
            return replace(result, failure_class=FailureClass.INTERRUPTED,
                           evidence={**result.evidence, "interrupted": True, "card_stop": result.failure_class.value},
                           resume_handle={"over": True, "conversation_url": url, "model": selected_model,
                                          "place": state.get("place"), "lost": lost})

        async def progress(message, *, beat=False):
            nonlocal reported, reported_estimate, progress_seq
            # The regular sign of life says nothing about the page. Counting it would keep a stalled turn forever.
            progress_seq += not beat
            # Gateway calls run concurrently with the browser's progress
            # heartbeat. Persist the lease state even on heartbeat updates.
            checkpoint = {**state, "records": list(records)}
            if native and lease is not None:
                checkpoint["in_flight_call"] = bool(lease.pending_calls)
                # Without these a call repeated after a restart could be done twice.
                checkpoint["calls"] = dict([*lease.earlier.items(), *((key, value[0]) for key, value in lease.receipts.items())][-_KNOWN_CALLS:])
                checkpoint["masked"] = bool(getattr(privacy, "_alias_to_raw", None))
            # Persist the size estimate only when it changed, so an interrupted
            # Attempt keeps what it exchanged without a Job recompute per heartbeat.
            usage = None
            if meter.signature != reported_estimate:
                reported_estimate = meter.signature
                usage = meter.progress_usage(Usage(provider=_PROVIDER, model=actual_model))
            await on_progress(AttemptProgress(message, side_effects=side, resume_handle=checkpoint,
                                              tool_calls=len(records), tool_records=tuple(records),
                                              dispatched_provider=_PROVIDER if state["phase"] == "sent" else None,
                                              dispatched_model=actual_model if state["phase"] == "sent" else None,
                                              usage=usage))
            reported = asyncio.get_running_loop().time()

        try:
            idle = response_timeout_seconds(self.id)
            if idle is None:
                idle = _DEFAULT_WORKSPACE_IDLE_SECONDS if attempt.workspace is not None else _DEFAULT_TEXT_IDLE_SECONDS
            # Explicit Job budgets are wall-clock deadlines; the configured
            # response timeout measures inactivity, not total task duration.
            timeout = attempt.budget.timeout_seconds
            lease = None
            token = None
            if native:
                # Reuse the same scoped permission checks, receipts and privacy
                # as the direct Gateway, without publishing a token or server.
                deadline = time.monotonic() + timeout if timeout is not None else float("inf")
                lease = Lease(attempt, self.context, registry, tools, deadline, records, progress, privacy,
                              echo_token=True, earlier=dict(state.get("calls") or {}) if recovering else {})
            async with asyncio.timeout(timeout), AsyncExitStack() as stack:
                if native:
                    attempt = lease.prepare_result()
                    same = None
                    if lease.result_slot is None:
                        try:
                            same = await asyncio.to_thread(lasting_token, marker)
                        except Exception:
                            logger.warning("This Gemini turn will not outlive a restart", exc_info=True)
                    state["lasting"] = same is not None
                    token = await stack.enter_async_context(broker().open(lease, same))
                await progress("Gemini Web の接続とモデルを確認しています。")
                if cancelled.is_set():
                    return self._failure(state, FailureClass.CANCELLED, "Gemini Web の依頼を取り消しました。")
                try:
                    options = {}
                    if transport.continues and not recovering:
                        previous = attempt.resume_handle or {}
                        if not previous.get("conversation_url") or previous.get("model") != selected_model:
                            raise GeminiConversationMissing()
                        options["conversation"] = previous["conversation_url"]
                    await transport.open(marker, workspace=attempt.workspace is not None,
                                         resume=recovering, task_mode=native, **options)
                except GeminiWebError as exc:
                    if recovering:
                        keep_tab = True
                        failed = self._failure(state, FailureClass.INTERRUPTED,
                                               "元の Gemini Web タブを特定できないため再送しません。")
                        return replace(failed, evidence={**failed.evidence, **missing_receipt_evidence()})
                    if exc.failure == FailureClass.UNAVAILABLE and not isinstance(exc, GeminiConversationMissing):
                        failed = self._failure(state, exc.failure, f"gemini_web_not_ready: {exc}")
                        if getattr(exc, "model_unavailable", False):
                            failed = replace(failed, evidence={**failed.evidence, "route_not_found": True})
                        return failed
                    raise
                if recovering:
                    transport.expected_digest = state.get("prompt_sha256")
                    transport.receipt_verified = bool(state.get("receipt_verified", state["phase"] == "sent"))

                def require_dispatch():
                    if not gemini_web_owner_allowed(self.context.config, attempt.owner_user_id):
                        raise ModelSendBlocked("owner_scope")
                    require_model_send(self.context.config, attempt)

                async def dispatch(prompt, images=()):
                    require_dispatch()
                    payload = {"prompt": prompt}
                    if images:
                        payload["images"] = list(images)
                    protected = await privacy.protect(payload, provider=_PROVIDER,
                                                      model=actual_model, source_kind="external_agent_job")
                    async def before_submit(digest):
                        nonlocal side
                        if cancelled.is_set():
                            raise GeminiWebError(FailureClass.CANCELLED, "Gemini Web の送信を取り消しました。")
                        require_dispatch()
                        previous_phase, previous_side = state["phase"], side
                        previous_digest = state.get("prompt_sha256")
                        state["prompt_sha256"] = digest
                        state["phase"] = "sending"
                        side = SideEffects.STARTED
                        await progress("Gemini Web に依頼を送信します。")
                        try:
                            if cancelled.is_set():
                                raise GeminiWebError(FailureClass.CANCELLED, "Gemini Web の送信を取り消しました。")
                            require_dispatch()
                        except (ModelSendBlocked, GeminiWebError):
                            state["phase"], side = previous_phase, previous_side
                            if previous_digest is None:
                                state.pop("prompt_sha256", None)
                            else:
                                state["prompt_sha256"] = previous_digest
                            await progress("Gemini Web の次の送信は行っていません。")
                            raise
                        # The text actually handed to the browser, once per turn.
                        meter.sent(prompt_text, key="turn")
                    if images:
                        approved = protected.payload.get("images")
                        if not isinstance(approved, list) or len(approved) != len(images):
                            raise PrivacyError("approved image payload is incomplete")
                        if any(not isinstance(item, dict) or not isinstance(item.get("buffer"), bytes)
                               or not item.get("name") or not str(item.get("mimeType", "")).startswith("image/")
                               for item in approved):
                            raise PrivacyError("approved image payload is invalid")
                        require_dispatch()
                        await transport.attach_images(approved)
                    prompt_text = protected.payload["prompt"]
                    if native and transport.continues:
                        prompt_text += f"\n\njob_token: {token} (今回の分。使い方は前と同じです。)"
                    elif native:
                        prompt_text += ("\n\n道具は、接続済みの Home MCP Gateway のネイティブ MCP で使ってください。"
                                        "まず list_job_tools(job_token) で使える道具を確かめ、call_job_tool(job_token, name, arguments, request_id) で呼びます。"
                                        "request_id は操作ごとに変え、結果が分からない提出は再送しないでください。"
                                        "Job broker unavailable は AoiTalk の再起動中というだけで、失敗ではありません。"
                                        "少し待って同じ request_id で呼び直し、数分は繰り返してください。それを理由に作業をやめないでください。"
                                        "クラウド VM のローカルファイルや他の PC 操作経路は使わないでください。"
                                        "job_token は今回だけ有効で、各応答にも入ります。回答や記憶には残さないでください。\njob_token: " + token)
                        from .tool_bridge import job_command_environment_note
                        host_note = job_command_environment_note(attempt, self.context) if attempt.workspace else None
                        if host_note:
                            prompt_text += "\n\n" + host_note
                    await transport.send(prompt_text, before_submit=before_submit)
                    state["phase"] = "sent"
                    state["receipt_verified"] = True
                    await progress("Gemini Web が依頼を受け付けました。")

                if not recovering:
                    images, references = await asyncio.to_thread(_images, attempt)
                    await dispatch(_prompt(attempt, marker, images=images, references=references), images)
                last_activity = asyncio.get_running_loop().time()
                last_observation = None
                shown = (0, 0)
                looked = moved = last_activity
                reloaded = False
                while not cancelled.is_set():
                    status, reply = await transport.poll()
                    # The latest reading of this turn's reply replaces the earlier partial one.
                    meter.received(reply, key="turn")
                    if attempt.workspace is not None:
                        # Gemini thinking/status text keeps changing while no
                        # tool call is made, so counting the page observation
                        # as activity lets a stalled workspace turn run past
                        # the idle limit forever. Only tool calls, the answer
                        # itself and executor progress count as activity here.
                        activity = getattr(transport, "activity", shown)
                        if activity > shown:
                            worked, shown, moved = True, activity, asyncio.get_running_loop().time()
                            await progress(f"Gemini Web が作業しています（操作 {activity[0]} 回）。")
                        worked = worked or bool(records[known:])
                        observation = (status, len(records), progress_seq)
                    else:
                        observation = (getattr(transport, "observation", None), status, reply, len(records))
                    now = asyncio.get_running_loop().time()
                    missing_receipt = (status == "receipt_missing" and state["phase"] == "sent"
                                       and not native and attempt.workspace is None and not records)
                    if missing_receipt:
                        receipt_unresolved = True
                    elif transport.recovery_turn_verified:
                        receipt_unresolved = False
                    idle_limit = (min(idle, _MISSING_RECEIPT_IDLE_SECONDS) if idle is not None else _MISSING_RECEIPT_IDLE_SECONDS) if missing_receipt else idle
                    if observation != last_observation or (native and lease.pending_calls):
                        last_observation = observation
                        last_activity = now
                    elif (native and attempt.workspace is not None and hasattr(transport, "look_again")
                          and min(now - last_activity, now - looked) >= _LOOK_AGAIN_SECONDS and now - moved < _BLIND_SECONDS):
                        found = await transport.look_again()
                        looked = asyncio.get_running_loop().time()
                        if found == "limited":  # Google turns the page away, not the work. That time says nothing about the turn.
                            last_activity = looked - _LOOK_AGAIN_SECONDS
                        elif found == "seen":
                            # It may have gone on unseen. Loaded for the first time, the page can show the same work in fewer steps.
                            if transport.activity > shown or not reloaded and transport.activity != shown:
                                worked, shown, moved, last_activity = True, transport.activity, looked, looked
                            reloaded = True
                    elif idle_limit is not None and now - last_activity >= idle_limit:
                        if missing_receipt or (recovery_attempted and not transport.recovery_turn_verified):
                            if not recovery_attempted:
                                recovery_attempted = True
                                if await transport.recover_current_turn():
                                    last_activity = asyncio.get_running_loop().time()
                                    last_observation = None
                                    await progress("Gemini Web の元の会話を確認しています。")
                                    continue
                            keep_tab = True
                            result = self._failure(state, FailureClass.TIMEOUT,
                                f"Gemini Web の受領済みの依頼が {idle_limit:g} 秒間ホーム画面から消失しました。再送せず元のタブを保持します。")
                            return replace(result, evidence={**result.evidence, **missing_receipt_evidence()})
                        # A text-only turn cannot commit Job tools or Docs updates.
                        # Retire this exact tab and use the common idle-timeout
                        # result so the engine can try another non-paid route.
                        # Do not turn a Job wall deadline or a workspace/MCP
                        # attempt into an automatically replayable text request.
                        if not native and attempt.workspace is None and not records:
                            result = timeout_result(
                                idle_limit, side_effects=side,
                                extra_evidence={"tool_calls": [], "gemini_idle_timeout": True},
                            )
                            return replace(
                                result, usage=Usage(provider=_PROVIDER, model=actual_model),
                                error_message=f"Gemini Web が {idle_limit / 60:g} 分間進展しなかったため、依頼を取り下げました。",
                            )
                        raise TimeoutError("Gemini Web idle response")
                    if status == "approval" and not waiting_for_approval:
                        await progress("Gemini Task の Home MCP Gateway 承認を処理しています。" if transport.always_allow_gateway else "Gemini のツール実行承認を待っています。")
                    waiting_for_approval = status == "approval"
                    if status in ("done", "step_limit"):
                        body, separator, last = reply.rstrip().rpartition("\n")
                        raw = (body if separator and last.strip() == marker else reply).strip()
                        if token:
                            raw = raw.replace(token, "[expired Job token]")
                        output = privacy.restore(raw)
                        if _refused(raw):
                            failure = self._failure(state, FailureClass.INVALID_OUTPUT,
                                                    "Gemini Web がこの依頼への対応を辞退しました。", output)
                            return replace(failure, evidence={
                                **failure.evidence, "result_unaccepted": True,
                                "provider_error": {"error_code": "model_refusal", "provider": _PROVIDER},
                            }, usage=Usage(provider=_PROVIDER, model=actual_model,
                                           requests=1, requests_known=True))
                        if native:
                            lease.closed = True
                            async with lease.lock:
                                pass
                        if native and attempt.workspace and any(r.get("ok") is True for r in records):
                            record_workspace_gateway(True)
                        usage = Usage(provider=_PROVIDER, model=actual_model, requests=1, requests_known=True)
                        if attempt.metadata.get("chat_member_id"):
                            checkpoint = output.strip().startswith("[[AOITALK_CONTINUE]]")
                            if checkpoint or status == "step_limit" or _step_limit(output):
                                rests = True
                                summary = output.strip().removeprefix("[[AOITALK_CONTINUE]]").strip()[:1600]
                                return AttemptResult("interrupted", summary, None, (), usage, SideEffects.COMMITTED,
                                    evidence={"tool_calls": list(records), "card_stop": (
                                        "checkpoint" if checkpoint and status != "step_limit" else "step_limit")},
                                    resume_handle={"over": True, "conversation_url": getattr(transport, "conversation_url", None),
                                                   "model": selected_model, "place": state.get("place")})
                        result = AttemptResult("succeeded", output, None, (), usage, SideEffects.COMMITTED,
                                               evidence={"tool_calls": list(records)})
                        if native:
                            result = lease.finish_result(result, token)
                        if result.succeeded:
                            rests = True
                            return replace(result, resume_handle={
                                "over": True, "conversation_url": getattr(transport, "conversation_url", None),
                                "model": selected_model, "place": state.get("place"),
                            })
                        return result
                    if asyncio.get_running_loop().time() - reported >= _HEARTBEAT_SECONDS:
                        await progress("Gemini Task のツール承認を処理しています。" if waiting_for_approval else
                                       f"Gemini Web が作業しています（操作 {shown[0]} 回）。" if shown[0] else
                                       "Gemini Web の回答を待っています。", beat=True)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(cancelled.wait(), timeout=_POLL_SECONDS)
                return self._failure(state, FailureClass.CANCELLED, "Gemini Web の回答待ちを取り消しました。")
        except ModelSendBlocked as exc:
            # Retain the old tab and verified receipt without replaying tools.
            keep_tab = not native and side != SideEffects.NONE
            result = self._failure(state, FailureClass.UNAVAILABLE, "現在の設定でGemini Webへの次の送信を保留しました。")
            if side != SideEffects.NONE:
                result = replace(result, side_effects=side,
                                 usage=Usage(provider=_PROVIDER, model=actual_model,
                                             requests=1, requests_known=True))
            return replace(result, evidence={**result.evidence, "dispatch_block_reason": exc.reason,
                                             "new_model_send_blocked": True})
        except GeminiWebError as exc:
            keep_tab = not native and state.get("phase") in {"sending", "sent"} and exc.failure in _RECONCILABLE
            if isinstance(exc, GeminiConversationMissing) and side == SideEffects.NONE:
                failed = self._failure(state, exc.failure, str(exc))
                return replace(failed, evidence={**failed.evidence, "gemini_conversation_missing": True})
            if receipt_unresolved:
                keep_tab = True
                result = self._failure(state, FailureClass.TIMEOUT, "Gemini Web の元の会話を確認できません。再送せず元のタブを保持します。")
                return replace(result, evidence={**result.evidence, **missing_receipt_evidence()})
            return goes_on(self._failure(state, exc.failure, str(exc), reset_at=getattr(exc, "reset_at", None)))
        except (PermissionError, ValueError):
            return self._failure(state, FailureClass.UNAVAILABLE, "Gemini Web の会話接続を継続できません。")
        except PrivacyError:
            return self._failure(state, FailureClass.TOOL_DENIED, "外部送信の設定により送信できません。")
        except TimeoutError:
            keep_tab = not native and state.get("phase") in {"sending", "sent"}
            kind = FailureClass.TIMEOUT if side == SideEffects.STARTED else FailureClass.TIMEOUT_PRE_EFFECT
            if receipt_unresolved:
                result = self._failure(state, kind, "Gemini Web の受領済みの依頼を確認できないまま期限に達しました。再送せず元のタブを保持します。")
                return replace(result, evidence={**result.evidence, **missing_receipt_evidence()})
            return goes_on(self._failure(state, kind, "Gemini Web の応答待ちがタイムアウトしました。"))
        except asyncio.CancelledError:
            keep_tab = (self.leaving or not native) and state["phase"] in {"sending", "sent"}
            raise
        finally:
            self._running.pop(handle.attempt_id, None)
            with contextlib.suppress(GeminiWebError):
                await transport.close(keep_tab=keep_tab, rests=rests)

    async def close_old_tabs(self, known):
        """What an AoiTalk that has ended left open, but for the turns in ``known``."""
        try:
            if closed := await close_old_tabs(known):
                logger.info("Closed %d Gemini tabs that nobody waits for", closed)
        except Exception:
            logger.warning("Old Gemini tabs could not be closed", exc_info=True)

    async def cancel(self, handle):
        self._pending.pop(handle.attempt_id, None)
        if event := self._running.get(handle.attempt_id):
            event.set()
