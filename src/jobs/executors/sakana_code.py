"""Sakana Code worker with AoiDots-scoped tools and per-turn credit reservations. Never expose a billable key to the CLI."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json

import httpx

from src.services import sakana_code_budget as credit
from src.services.outbound_privacy_service import OutboundPrivacyGateway, PrivacyError
from src.services.sakana_code_cli import run_cli
from ..team_composition import harness_paused
from ..types import (
    AttemptProgress, AttemptResult,
    FailureClass, SideEffects, Usage,
)
from .live_dispatch_policy import ModelSendBlocked, require_model_send
from .cli_base import CLIExecutor
from .tool_bridge import ToolDenied, has_unparsed_tool_markup, parse_text_calls, prepare_cli

PROVIDER = "sakana-code"


async def _post(key, payload):
    async with httpx.AsyncClient(trust_env=False, timeout=540) as client:
        async with client.stream("POST", credit.API + "/responses", json=payload,
                                 headers={"Authorization": "Bearer " + key}) as response:
            response.raise_for_status()
            data = bytearray()
            async for block in response.aiter_bytes():
                data.extend(block)
                if len(data) > 8 * 1024 * 1024:
                    raise ValueError("Oversized response")
            return bytes(data)


def _completed(data, model):
    # Never pass tool calls or intermediate SSE events back to the local agent.
    results = []
    for line in data.decode().splitlines():
        if not line.startswith("data:") or line[5:].strip() == "[DONE]":
            continue
        event = json.loads(line[5:])
        if event["type"] == "response.completed":
            results.append(event["response"])
        elif event["type"] in ("response.failed", "error", "response.incomplete"):
            raise ValueError("Failed response")
    result, = results
    if result["status"] != "completed" or result["model"] not in (
            model, *({"fugu-max": ("fugu-max-v1.0", "fugu-max-v2.0"),
                      "sakana-namazu": ("sakana-namazu-v1.0",)}[model])):
        raise ValueError("Unexpected model or status")
    messages = [item for item in result["output"] if item["type"] != "reasoning"]
    message, = messages
    if message["type"] != "message" or message["role"] != "assistant":
        raise ValueError("Not a text message")
    text = "".join(part["text"] for part in message["content"] if part["type"] == "output_text")
    if not text.strip():
        raise ValueError("Empty message")
    tokens = result["usage"]
    final = dict(id=result["id"], model=model, status="completed",
                 output=[dict(type="message", role="assistant", content=[dict(type="output_text", text=text)])],
                 usage=tokens)
    events = [{"type": "response.output_text.delta", "delta": text},
              {"type": "response.completed", "response": final}]
    wire = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return wire.encode(), tokens


async def _reserve_before_dispatch(owner, model, cost, tokens_left, on_progress):
    # Cancelling a thread await does not stop the SQLite reservation. Reap it
    # and refund only while it is certain that no HTTP request has started.
    pending = asyncio.create_task(asyncio.to_thread(credit.reserve, owner, model, cost, tokens_left))
    try:
        reservation = await asyncio.shield(pending)
        await on_progress(AttemptProgress("Sakana Code に送信します。", side_effects=SideEffects.STARTED,
                                          dispatched_provider=PROVIDER, dispatched_model=model))
        return reservation
    except (Exception, asyncio.CancelledError):
        try:
            _, receipt, _ = await pending
        except Exception:
            pass
        else:
            await asyncio.shield(asyncio.to_thread(credit.settle, receipt, 0, 0))
        raise


def build_prompt(attempt, context):
    _, tools = prepare_cli(attempt, context, None, "text_loop")
    parts = [attempt.system_prompt]
    if tools:
        parts.extend((tools, "AoiDots が上記のツールを実行します。ツールを使うターンは呼び出しだけを出力し、"
                     "文字列引数は引用符で囲んでください。作業場所は指定されたワークスペースです。"
                     "Tool results は既に実行済みの結果です。結果を確認してから次の操作か最終回答を返してください。"))
    parts.extend(f"[{doc.kind}: {doc.title}]\n{doc.text}" for doc in attempt.documents)
    parts.extend((attempt.interrupted_summary, attempt.instruction))
    return "\n\n".join(filter(None, parts))


class SakanaCodeExecutor(CLIExecutor):
    id = "sakana_code"
    tools = "text_loop"
    quota_scope = id
    supports_resume = False
    supports_sandbox = False

    def capabilities(self, route):
        return replace(super().capabilities(route), billing="free", native_workspace=False,
                       command_evidence=True, scoped_workspace_write=True, scoped_parallel_read=True)

    def _native_shell_enabled(self, attempt):
        # Keep the isolated CLI away from the host. The Job bridge owns all effects.
        return False

    async def resume(self, handle, attempt, *, on_progress):
        return AttemptResult("failed", "", None, (), Usage(provider=PROVIDER, model=attempt.route.model),
                             SideEffects.STARTED, FailureClass.INTERRUPTED, "中断した送信は再実行しません。")

    async def wait(self, handle, *, on_progress):
        attempt = self._attempts.pop(handle.attempt_id, None)
        if attempt is None or handle.attempt_id in self._cancelled:
            if attempt is not None:
                self._cancelled.discard(handle.attempt_id)
            return AttemptResult("failed", "", None, (), Usage.known_zero(), SideEffects.NONE,
                                 FailureClass.CANCELLED, "送信待ちの試行がありません。")
        result = await self._run_with_result_submission(handle, attempt, on_progress, False)
        return replace(result, usage=replace(result.usage, provider=PROVIDER))

    async def _run_once(self, handle, attempt, on_progress, resume):
        model = attempt.route.model
        side = SideEffects.NONE
        usage = Usage.known_zero(provider=PROVIDER, model=model)

        def failure(kind, message):
            return AttemptResult("failed", "", None, (), usage, side, kind, message)

        async def send(body):
            nonlocal usage, side
            if side != SideEffects.NONE or body["model"] != model:
                raise ValueError("Unexpected dispatch")
            items = body["input"]
            if not items or not all(item["role"] in ("system", "developer", "user")
                                    and isinstance(item["content"], str) for item in items):
                raise ValueError("Expected text input")
            prior = self._inflight_usage[handle.attempt_id]
            cost, tokens_left = attempt.budget.max_cost_micros, attempt.budget.max_tokens
            if cost is not None:
                cost -= prior.input_tokens * credit.INPUT_RATE + prior.output_tokens * credit.OUTPUT_RATE
            if tokens_left is not None:
                tokens_left -= prior.input_tokens + prior.output_tokens
            key, receipt, output_limit = await _reserve_before_dispatch(
                attempt.owner_user_id, model, cost, tokens_left, on_progress)
            # Admission may change while the credit reservation/progress
            # awaits. Refund this hold only because no request was sent.
            try:
                require_model_send(self.context.config, attempt)
            except ModelSendBlocked:
                await asyncio.shield(asyncio.to_thread(credit.settle, receipt, 0, 0))
                raise
            side = SideEffects.STARTED
            usage = Usage(provider=PROVIDER, model=model, requests=1, requests_known=True)
            payload = dict(model=model, stream=True, max_output_tokens=output_limit,
                           input=[dict(role=i["role"], content=i["content"]) for i in items])
            if model == "fugu-max":
                payload["reasoning"] = {"effort": "high"}
            wire, tokens = _completed(await _post(key, payload), model)
            n_in, n_out = tokens["input_tokens"], tokens["output_tokens"]
            if n_out > output_limit:
                raise ValueError("Output budget violated")
            await asyncio.to_thread(credit.settle, receipt, n_in, n_out)
            usage = Usage(input_tokens=n_in, output_tokens=n_out, requests=1, provider=PROVIDER, model=model,
                          requests_known=True, input_known=True, output_known=True)
            return wire

        try:
            if (harness_paused(self.context.config, self.id, attempt.route.provider)
                    or attempt.route.provider != PROVIDER or model not in credit.MODELS or attempt.route.effort
                    or not credit.sakana_code_ready(self.context.config, model)):
                return failure(FailureClass.UNAVAILABLE, "Sakana Code の付与枠または接続が未確認です。")
            require_model_send(self.context.config, attempt)
            if any(doc.kind == "human_image" for doc in attempt.documents):
                return failure(FailureClass.TOOL_DENIED, "Sakana Code は画像入力に未対応です。")
            privacy = OutboundPrivacyGateway(self.context.config, session_id=attempt.job_id,
                                             user_id=attempt.owner_user_id)
            protected = await privacy.protect({"prompt": build_prompt(attempt, self.context)}, provider=PROVIDER, model=model,
                                              base_url=credit.API, source_kind="external_agent_job")
            async with asyncio.timeout(min(attempt.budget.timeout_seconds or 600, 600)):
                output = privacy.restore(await run_cli(model, protected.payload["prompt"], send))
            if not usage.input_known or side != SideEffects.STARTED:
                return failure(FailureClass.INVALID_OUTPUT, "完了を確認できません。")
            calls = parse_text_calls(output) or has_unparsed_tool_markup(output)
            if calls and not attempt.tool_ids:
                return failure(FailureClass.TOOL_DENIED, "ツールの実行権限がありません。")
            return AttemptResult("succeeded", output, None, (), usage, SideEffects.COMMITTED,
                                 final_message_text=None if calls else output)
        except ModelSendBlocked as exc:
            return failure(FailureClass.UNAVAILABLE, exc.reason)
        except ToolDenied as exc:
            return failure(FailureClass.TOOL_DENIED, str(exc))
        except PrivacyError:
            return failure(FailureClass.TOOL_DENIED, "外部送信が許可されていません。")
        except credit.CreditUnavailable as exc:
            return failure(FailureClass.QUOTA_EXHAUSTED, str(exc))
        except httpx.HTTPStatusError as exc:
            kind = {401: FailureClass.AUTHENTICATION, 403: FailureClass.AUTHENTICATION,
                    402: FailureClass.QUOTA_EXHAUSTED, 429: FailureClass.RATE_LIMITED}
            return failure(kind.get(exc.response.status_code, FailureClass.UNAVAILABLE), "Sakana API 接続エラー")
        except (TimeoutError, httpx.TimeoutException):
            return failure(FailureClass.TIMEOUT if side != SideEffects.NONE else FailureClass.TIMEOUT_PRE_EFFECT,
                           "Sakana Code の実行がタイムアウトしました。")
        except Exception:
            return failure(FailureClass.UNAVAILABLE, "Sakana Code の実行結果を確認できません。")
