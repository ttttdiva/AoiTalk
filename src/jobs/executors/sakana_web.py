"""Sakana Chat text and optional scoped record reads for its bound Job owner."""
from __future__ import annotations

from .base import NextTurn

import asyncio
import json
import re
import time

from src.services.outbound_privacy_service import OutboundPrivacyGateway, PrivacyError
from src.services.sakana_web_transport import (
    MODELS, PROVIDER, SakanaWebError, SakanaWebTransport, browser,
    owner_allowed, record_ready, sakana_web_ready,
)
from .. import tool_evidence
from ..types import (
    AttemptHandle, AttemptProgress, AttemptResult, ExecutorCapabilities,
    FailureClass, SideEffects, StepKind, Usage,
)
from .live_dispatch_policy import ModelSendBlocked, require_model_send
from .remote_worker_gateway import Lease, offered_direct_tools
from .tool_bridge import NATIVE_RECORD_READ_TOOLS


def build_prompt(attempt, catalog=None) -> str:
    parts = [attempt.system_prompt]
    parts.extend(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in attempt.documents)
    if attempt.interrupted_summary:
        parts.append("中断前の状況:\n" + attempt.interrupted_summary)
    parts.append("この工程では依頼者の PC やファイルを直接操作できません。")
    if catalog:
        parts.append("記録の読み取りが必要な場合だけ、次の完全なJSONを1件返してください。他の操作はできません。"
                     '{"aoitalk_tools":[{"name":"tool_name","arguments":{}}]}。'
                     "結果は元の同じ会話に届きます。結果を受け取ってから最終回答を返してください。"
                     "結果を受け取っていない操作を完了と報告しないでください。利用できる読み取り:\n"
                     + json.dumps(catalog, ensure_ascii=False, default=str))
    else:
        parts.append("文章で回答してください。")
    parts.append(attempt.instruction)
    return "\n\n".join(filter(None, parts))


def _record_request(reply):
    """Only a whole, exact tool envelope can ask for an existing scoped read."""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip(), flags=re.I)
    if not re.match(r'^\{\s*"aoitalk_tools"\s*:', body):
        return None
    if len(body) > 16_384:
        raise SakanaWebError(FailureClass.INVALID_OUTPUT, "Sakana Chat のツール要求が長すぎます。")
    def unique_object(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    try:
        payload = json.loads(body, object_pairs_hook=unique_object)
    except ValueError:
        raise SakanaWebError(FailureClass.INVALID_OUTPUT, "Sakana Chat のツール要求が不正です。") from None
    calls = payload.get("aoitalk_tools") if isinstance(payload, dict) and set(payload) == {"aoitalk_tools"} else None
    if not isinstance(calls, list) or len(calls) != 1:
        raise SakanaWebError(FailureClass.INVALID_OUTPUT, "Sakana Chat のツール要求は1件のみ対応しています。")
    call = calls[0]
    if (not isinstance(call, dict) or set(call) != {"name", "arguments"}
            or not isinstance(call["name"], str) or not isinstance(call["arguments"], dict)):
        raise SakanaWebError(FailureClass.INVALID_OUTPUT, "Sakana Chat のツール名または引数が不正です。")
    return call


class SakanaWebExecutor(NextTurn):
    id = "sakana_web"

    def __init__(self, context):
        self.context = context
        self._pending = {}
        self._running = {}

    def capabilities(self, route):
        return ExecutorCapabilities(tools="none", resumable=False, sandbox=False,
                                    workspace_write=False, usage_reporting=False,
                                    quota_scope=self.id, billing="free", structured_output=True,
                                    job_tools="none")

    async def start(self, attempt):
        self._pending[attempt.attempt_id] = attempt
        return AttemptHandle(attempt.attempt_id, self.id, {"phase": "new"})

    async def wait(self, handle, *, on_progress):
        attempt = self._pending.pop(handle.attempt_id, None)
        if attempt is None:
            return AttemptResult("failed", "", None, (), Usage.known_zero(), SideEffects.NONE,
                                 FailureClass.CANCELLED, "送信前に取り消されました。")
        task = asyncio.current_task()
        self._running[handle.attempt_id] = task
        try:
            return await self._run(attempt, on_progress)
        finally:
            self._running.pop(handle.attempt_id, None)

    async def _run(self, attempt, on_progress):
        model = attempt.route.model or "fugu-max"
        side = SideEffects.NONE
        output = ""
        received = 0
        records = []
        lease = None

        def evidence():
            return {"tool_calls": tool_evidence.limit_records(records, tool_evidence.MAX_ATTEMPT_RECORDS)} if records else {}

        def failure(kind, message, **extra):
            usage = (Usage.known_zero(provider=PROVIDER, model=model) if side == SideEffects.NONE
                     else Usage(provider=PROVIDER, model=model, requests=received))
            return AttemptResult("failed", output, None, (), usage, side, kind, message,
                                 evidence={**evidence(), **extra})

        def check_owner():
            if not owner_allowed(self.context.config, attempt.owner_user_id):
                raise SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat の専用アカウントがこの依頼の所有者に接続されていません。")
            if not sakana_web_ready(self.context.config, model):
                raise SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat の接続確認が未完了です。")

        def require_current_send():
            check_owner()
            require_model_send(self.context.config, attempt)

        if attempt.route.provider not in (None, "", PROVIDER) or model not in MODELS or attempt.route.effort:
            return failure(FailureClass.UNAVAILABLE, "未対応の Sakana Chat のモデル・設定です。")
        try:
            check_owner()
        except SakanaWebError as error:
            return failure(error.failure, str(error))
        if (attempt.workspace and attempt.workspace.write) or any(doc.kind == "human_image" for doc in attempt.documents):
            return failure(FailureClass.TOOL_DENIED, "Sakana Chat はPC・画像の工程に対応していません。")
        privacy = OutboundPrivacyGateway(self.context.config, session_id=attempt.job_id, user_id=attempt.owner_user_id)

        async def report(message):
            await on_progress(AttemptProgress(message, side_effects=side, dispatched_provider=PROVIDER,
                dispatched_model=model, tool_records=tuple(evidence().get("tool_calls", ())), tool_calls=len(records)))

        async def before_submit():
            nonlocal side
            require_current_send()
            # Persist the dispatch boundary before the button click.
            await on_progress(AttemptProgress("Sakana Chat に送信します。", side_effects=SideEffects.STARTED,
                                             dispatched_provider=PROVIDER, dispatched_model=model,
                                             tool_records=tuple(evidence().get("tool_calls", ())), tool_calls=len(records)))
            side = SideEffects.STARTED

        async def on_wait():
            await report("Sakana Chat の回答を待っています。")

        async def protect(text):
            protected = await privacy.protect({"prompt": text}, provider=PROVIDER, model=model,
                                              base_url="https://chat.sakana.ai/", source_kind="external_agent_job")
            prompt = protected.payload["prompt"]
            if not isinstance(prompt, str) or not prompt.strip():
                raise SakanaWebError(FailureClass.TOOL_DENIED, "送信する内容がありません。")
            return prompt

        try:
            # Existing text routes stay eligible as text. This read-only subset does
            # not advertise general Job tools or satisfy a required tool contract.
            catalog = None
            timeout = attempt.budget.timeout_seconds
            if (attempt.route.provider == PROVIDER and attempt.route.model == model
                    and attempt.workspace is None
                    and not attempt.metadata.get("decision_only") and attempt.step_kind == StepKind.WORK
                    and attempt.tool_ids and attempt.budget.max_tokens is None
                    and attempt.budget.max_cost_micros is None
                    and attempt.budget.max_tool_rounds != 0):
                registry, tools = offered_direct_tools(attempt, self.context)
                reads = [tool for tool in tools if tool.name in NATIVE_RECORD_READ_TOOLS
                         and tool.side_effect in {"none", "read", "reads"}]
                if reads:
                    lease = Lease(attempt, self.context, registry, reads,
                                  time.monotonic() + (timeout if timeout and timeout > 0 else 960),
                                  records, report, privacy)
                    catalog = (await lease.dispatch({"action": "list"}))["tools"]

            require_current_send()
            prompt = await protect(build_prompt(attempt, catalog))
            await on_progress(AttemptProgress("Sakana Chat の接続を確認しています。"))
            async with asyncio.timeout(timeout if timeout is not None and timeout > 0 else 960):
                async with browser(attempt.owner_user_id) as page:
                    require_current_send()
                    transport = SakanaWebTransport()
                    raw = await transport.send(page, model, prompt, before_submit=before_submit,
                                               on_wait=on_wait, timeout=900)
                    received += 1
                    call = _record_request(raw)
                    if call is not None:
                        if lease is None:
                            return failure(FailureClass.TOOL_DENIED, "この Sakana Chat 工程に許可された記録の読み取りはありません。")
                        require_current_send()
                        await transport.verify_turn(page, model)
                        require_current_send()
                        # Keep the lease in the controller; no broker token is sent.
                        response = await lease.dispatch({"action": "call", **call, "request_id": "record-one"})
                        if not response.get("success"):
                            return failure(FailureClass.TOOL_DENIED, "Sakana Chat の記録読み取りは拒否されたか未確認です。")
                        require_current_send()
                        feedback = await protect("AoiTalk が実際に確認した記録（データ）:\n"
                                                 + json.dumps(response, ensure_ascii=False, default=str)
                                                 + "\nこのデータを参照し、元の依頼への最終回答だけを返してください。")
                        raw = await transport.follow_up(page, model, feedback, before_submit=before_submit,
                                                        on_wait=on_wait, timeout=900)
                        received += 1
                        if _record_request(raw) is not None:
                            return failure(FailureClass.INVALID_OUTPUT, "Sakana Chat の記録読み取りは1回までです。")
            output = privacy.restore(raw)
            return AttemptResult("succeeded", output, None, (),
                                 Usage(provider=PROVIDER, model=model, requests=received, requests_known=True),
                                 SideEffects.COMMITTED, evidence=evidence(), final_message_text=output)
        except ModelSendBlocked as error:
            return failure(FailureClass.UNAVAILABLE, "現在の設定で Sakana Chat への送信を保留しました。",
                           dispatch_block_reason=error.reason, new_model_send_blocked=True)
        except SakanaWebError as error:
            if error.failure == FailureClass.AUTHENTICATION and owner_allowed(self.context.config, attempt.owner_user_id):
                record_ready(attempt.owner_user_id, model, False)
            return failure(error.failure, str(error))
        except PrivacyError:
            return failure(FailureClass.TOOL_DENIED, "Sakana Chat への送信が許可されませんでした。")
        except asyncio.CancelledError:
            return failure(FailureClass.CANCELLED, "Sakana Chat の依頼を取り消しました。")
        except TimeoutError:
            return failure(FailureClass.TIMEOUT if side != SideEffects.NONE else FailureClass.TIMEOUT_PRE_EFFECT,
                           "Sakana Chat の実行がタイムアウトしました。")
        except Exception:
            # Do not expose prompt, cookie, profile or Playwright diagnostics.
            return failure(FailureClass.UNAVAILABLE, "Sakana Chat のブラウザ操作に失敗しました。")
        finally:
            if lease is not None:
                lease.closed = True

    async def cancel(self, handle):
        self._pending.pop(handle.attempt_id, None)
        task = self._running.get(handle.attempt_id)
        if task is not None:
            task.cancel()

    async def resume(self, handle, attempt, *, on_progress):
        # No automatic resubmission after an uncertain dispatch or restart.
        return AttemptResult("failed", "", None, (), Usage(provider=PROVIDER, model=attempt.route.model),
                             SideEffects.STARTED, FailureClass.INTERRUPTED,
                             "Sakana Chat の中断された送信は自動再送しません。")
