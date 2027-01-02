"""AgentLLMClient の公開生成 API・ストリームイベント抽出・シーン画像生成 Mixin。

manager.py から責務分割したもの。メソッド本体のロジックは一切変更していない。
"""

import asyncio
import concurrent.futures
import contextvars
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable, Dict, Generator, List, Optional, Union

from ..call_observation import (
    observe_attempt_finished,
    observe_attempt_started,
    observe_http_429,
    observe_terminal,
)
from ..generation_error import ModelOutputIncompleteError, require_complete_model_output
# edition:personal begin free-team
from ..hiapi_thinking import apply_hiapi_thinking
# edition:personal end free-team
from ..multimodal import openai_content_parts
from ..native_runtime import (
    _responses_call_to_chat_tool_call, _responses_function_calls, _responses_input_items,
    responses_output_text,
)
from ..openrouter_provider_routing import (
    enforce_openrouter_zero_price,
    merge_provider_options_into_extra_body,
    openrouter_reasoning_option,
)
from ..conversation_context import normalize_usage, persist_usage_sync
from ...services.outbound_privacy_service import EgressDescriptor, OutboundPrivacyGateway
from ...services.turn_context import (
    AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
    plain_generation_requires_help_prompt,
    get_turn_context,
    usage_ledger_suppressed,
)

logger = logging.getLogger(__name__)

StreamCallback = Callable[[str, Dict[str, Any]], Awaitable[None]]
SteeringCallback = Callable[[], Awaitable[List[str]]]

_SEARCH_TOOL_URL_RE = re.compile(r"https?://[^\s<>()\[\]{}\"'、。]+")
_SEARCH_OUTPUT_LIMIT = 12000
_SEARCH_URL_LIMIT = 20



def _observed_finish_reason(response: Any) -> str | None:
    """The provider's finish reason for the call observer: a chat completion's finish_reason, or a Responses status mapped to the same closed
    vocabulary.  ``None`` when the response says nothing (unknown stays unknown).  Never raises."""

    try:
        if getattr(response, "choices", None) is not None or (isinstance(response, dict) and response.get("choices") is not None):
            from ..provider_terminal import normalize_chat_terminal

            return normalize_chat_terminal(response).get("finish_reason")
        from ..provider_terminal import normalize_responses_terminal

        terminal = normalize_responses_terminal(response)
        state = terminal.get("state")
        if state == "complete":
            return "stop"
        if state == "incomplete":
            return {"max_output_tokens": "length", "content_filter": "content_filter"}.get(terminal.get("incomplete_reason"), "other")
        if state == "interrupted":
            return "error"
    except Exception:
        return None
    return None


def _job_reasoning_content(message: Any, *, gateway_alias: bool = False) -> str | None:
    """Read provider-specific opaque replay state, not user-visible output."""
    # Vercel's response exposes the upstream reasoning_content as reasoning.
    # Accept that alias only for a model whose wire contract requires replay.
    fields = ("reasoning_content", "reasoning") if gateway_alias else ("reasoning_content",)
    for field in fields:
        if isinstance(message, dict):
            value = message.get(field)
            if isinstance(value, str):
                return value
            continue
        value = getattr(message, field, None)
        if isinstance(value, str):
            return value
        extra = getattr(message, "model_extra", None)
        if isinstance(extra, dict) and isinstance(extra.get(field), str):
            return extra[field]
        dump = getattr(message, "model_dump", None)
        if callable(dump):
            try:
                dumped = dump()
            except Exception:
                dumped = None
            if isinstance(dumped, dict) and isinstance(dumped.get(field), str):
                return dumped[field]
    return None


async def _record_async(client, response, **kwargs):
    # Emit terminal callbacks on the originating loop. Only the synchronous
    # storage bridge may wait on a worker thread, with the same turn context.
    pending = []
    client._record_generation_usage(response, _pending_usage=pending, **kwargs)
    for fields in pending:
        try:
            await asyncio.to_thread(persist_usage_sync, client, **fields)
        except Exception:
            logger.debug("generation usage persistence failed", exc_info=True)


class GenerationApiMixin:
    def _privacy_gateway_for_generation(self) -> OutboundPrivacyGateway:
        """Return a gateway scoped to the active user/session identity."""

        turn = get_turn_context()
        suppress_automatic_context = bool(
            getattr(turn, "suppress_automatic_context", False)
        )
        user_id = str(
            getattr(self, "session_user_id", None)
            or getattr(turn, "user_id", None)
            or "default_user"
        ).strip()
        session_id = str(
            getattr(self, "current_session_id", None)
            or getattr(turn, "session_id", None)
            or ""
        ).strip()
        runner = getattr(self, "_turn_runner", None)
        if suppress_automatic_context:
            # Direct plain/title/memory helpers may bypass TerminalMode and
            # therefore cannot rely on its provider snapshot.  Never reuse or
            # mutate the ordinary runner gateway for a Help projection;
            # project/session policy and alias tables are intentionally empty.
            gateway = OutboundPrivacyGateway(
                getattr(self, "config", None),
                user_id=user_id,
                session_id=session_id,
                session_context={},
                project_metadata={},
            )
            setattr(gateway, "_aoitalk_help_isolated", True)
            return gateway
        gateway = getattr(runner, "privacy_gateway", None)
        if not isinstance(gateway, OutboundPrivacyGateway) or (
            gateway.user_id != user_id or gateway.session_id != session_id
        ):
            gateway = OutboundPrivacyGateway(
                getattr(self, "config", None),
                user_id=user_id,
                session_id=session_id,
                session_context=(getattr(self, "_privacy_session_context", None) or None),
                project_metadata=(getattr(self, "_privacy_project_metadata", None) or None),
            )
            if runner is not None:
                runner.privacy_gateway = gateway
        else:
            session_context = getattr(self, "_privacy_session_context", None)
            project_metadata = getattr(self, "_privacy_project_metadata", None)
            if session_context or project_metadata:
                gateway.update_policy_context(
                    session_context=session_context,
                    project_metadata=project_metadata,
                )
            else:
                gateway.update_policy_context()
        return gateway

    def _model_egress_descriptor(
        self,
        *,
        transport: str,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        action: str = "model.generate",
    ) -> EgressDescriptor:
        """Build the audit descriptor for a direct provider request."""

        resolved_provider = str(
            provider or getattr(self, "provider_label", "openai") or "openai"
        )
        resolved_model = str(model or getattr(self, "model_name", "") or "")
        resolved_base_url = str(
            base_url
            if base_url is not None
            else getattr(getattr(self, "_openai_client", None), "base_url", "")
            or ""
        )
        return EgressDescriptor(
            action=action,
            transport=transport,
            destination=resolved_base_url,
            provider=resolved_provider,
            model=resolved_model,
        )

    async def _execute_model_request(
        self,
        payload: dict[str, Any],
        *,
        transport: str,
        sender: Callable[[dict[str, Any]], Awaitable[Any]],
        source_kind: str,
        gateway: OutboundPrivacyGateway | None = None,
        provider_key_consumer_id: str | None = None,
    ) -> Any:
        """Run one direct model request inside the privacy transaction."""

        provider = str(getattr(self, "provider_label", "openai") or "openai")
        base_url = str(
            getattr(getattr(self, "_openai_client", None), "base_url", "") or ""
        )
        from ..openai_admission import credential_identity as openai_credential_identity
        model = str(payload.get("model") or getattr(self, "model_name", "") or "")
        if provider == "openai" and transport == "openai.responses":
            # Plain/memory helpers bypass the native agent's ModelSettings.
            # Resolve the same model-supported effort before privacy and quota
            # inspect the exact outbound request.
            effort = self._get_reasoning_effort()
            if effort:
                payload = {**payload, "reasoning": {**(payload.get("reasoning") or {}), "effort": effort}}
        if transport == "openai.responses":
            from ...aoidots.cache_policy import apply_responses_cache_policy, current_cache_scope

            if current_cache_scope() is not None:
                payload = dict(payload)
                apply_responses_cache_policy(payload, provider=provider, base_url=base_url)
        # Output limits are never injected here.  Only an explicit limit (the
        # caller's payload field or runtime.target_max_output_tokens below)
        # reaches the wire; otherwise the provider's own maximum applies and
        # the Free Team reservation bounds it by the documented model maximum.
        from ..generation_budget import constrain_model_request_extra_body, current_generation_budget, record_bounded_model_request
        # Plain/utility requests bypass AgentTurnRunner. Apply the target's
        # allowance here before privacy and quota inspect the outbound body.
        config = getattr(self, "config", None)
        from ...services.runtime_policy_utils import config_get
        # Same explicit-setting semantics as the native runner: a falsy value
        # means "unset", never an injected default.
        limit = config_get(config, "runtime.target_max_output_tokens", None) if config is not None else None
        limit = limit or None
        budget = current_generation_budget.get()
        if limit is not None:
            limits = [int(payload[key]) for key in ("max_output_tokens", "max_completion_tokens", "max_tokens")
                if payload.get(key) is not None]
            limit = min(max(1, int(limit)), *limits) if limits else max(1, int(limit))
            payload = {key: value for key, value in payload.items()
                if key not in {"max_output_tokens", "max_completion_tokens", "max_tokens"}}
            token_key = "max_output_tokens" if transport == "openai.responses" else (
                "max_completion_tokens" if (provider == "kimi" and model == "kimi-k3") or provider == "openai" else "max_tokens")
            payload[token_key] = limit
        if limit is not None or (budget is not None and budget.max_requests is not None):
            payload = constrain_model_request_extra_body(payload)
        request_sends = [0]  # sends of THIS request so far: a send after the first is a re-send (observation only)

        async def bounded_sender(outbound):
            record_bounded_model_request(outbound)
            observe_attempt_started(resend=request_sends[0] > 0)
            request_sends[0] += 1
            returned = False
            try:
                attribution_identity = getattr(
                    getattr(self, "_openai_client", None),
                    "_aoitalk_provider_key_identity",
                    None,
                )
                consumer_id = (
                    provider_key_consumer_id
                    or getattr(self, "_provider_key_consumer_id", None)
                    or "base_model:openai"
                )
                if provider == "openai" and attribution_identity is not None:
                    from ...services.provider_key_attribution_service import (
                        call_with_provider_key_attribution,
                    )

                    response = await call_with_provider_key_attribution(
                        lambda: sender(outbound),
                        identity=attribution_identity,
                        consumer_id=consumer_id,
                    )
                else:
                    response = await sender(outbound)
                returned = True
                return response
            except Exception as error:
                observe_http_429(error)  # a received 429 is counted whether or not anything retries it (observation only)
                raise
            finally:
                observe_attempt_finished(returned=returned)
        active_gateway = gateway or self._privacy_gateway_for_generation()
        client = getattr(self, "_openai_client", None) if provider == "openai" else None
        counter = getattr(getattr(getattr(client, "responses", None), "input_tokens", None), "count", None)
        counter_options = {"input_counter": counter} if callable(counter) and "input" in payload else {}
        return await active_gateway.execute(
            payload,
            provider=provider,
            descriptor=self._model_egress_descriptor(
                transport=transport,
                provider=provider,
                model=model,
                base_url=base_url,
            ),
            sender=bounded_sender,
            base_url=base_url,
            source_kind=source_kind,
            model=model,
            credential_identity=openai_credential_identity(getattr(self, "_openai_client", None)),
            **counter_options,
            sdk_max_retries=(
                getattr(getattr(self, "_openai_client", None), "max_retries", None)
                if provider in {"openai", "anthropic"}
                else None
            ),
            httpx_transport_retries=(
                getattr(getattr(self, "_openai_client", None), "_aoitalk_httpx_transport_retries", None)
                if provider in {"openai", "anthropic"}
                else None
            ),
        )

    """chat/generate_* 系の公開エントリポイント、ストリーム抽出、シーン画像生成。"""

    def _record_generation_usage(
        self,
        response: Any,
        *,
        request_type: str,
        started_at: float | None = None,
        is_streaming: bool = False,
        _pending_usage: list | None = None,
    ) -> dict[str, Any]:
        """Persist one successful ephemeral/provider API response immediately.

        Native chat turns are recorded by ``TurnExecutionMixin``.  This helper
        is intentionally limited to the direct Responses/Chat Completions
        calls in this mixin so those calls are accounted for exactly once.
        Providers may return the served model on the response envelope; pass it
        through ``normalize_usage`` so requested and resolved models remain
        distinguishable in ``TokenUsage``.
        """

        raw_usage = getattr(response, "usage", None)
        resolved_model = getattr(response, "model", None)
        if isinstance(response, dict):
            if raw_usage is None:
                raw_usage = response.get("usage")
            if resolved_model is None:
                resolved_model = response.get("model")
        usage = normalize_usage(
            raw_usage,
            provider=str(getattr(self, "provider_label", "") or ""),
            resolved_model=(str(resolved_model) if resolved_model else None),
        )
        self._capture_ephemeral_usage_if_requested(usage)
        observe_terminal(
            finish_reason=_observed_finish_reason(response),
            usage=usage,
            model=resolved_model,
        )
        suppressed = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppressed and usage_ledger_suppressed():
            # Help is a transient Guide projection. Even opted-in callers may
            # inspect provider usage, but suppressed turns still create no
            # ordinary TokenUsage rows.
            return {}
        # ``normalize_usage({})`` intentionally returns a shape containing
        # ``None`` fields for callers that compare key sets.  Do not turn that
        # shape into a fabricated zero-token TokenUsage row.
        if not usage or all(
            usage.get(key) is None for key in ("input_tokens", "output_tokens", "total_tokens", "provider_reported_cost")
        ):
            return {}
        latency_ms = 0
        if started_at is not None:
            try:
                latency_ms = max(0, int((time.monotonic() - started_at) * 1000))
            except Exception:
                latency_ms = 0
        try:
            fields = dict(
                provider=str(getattr(self, "provider_label", "openai") or "openai"),
                model=str(getattr(self, "model_name", "") or ""),
                usage=usage,
                request_type=request_type,
                latency_ms=latency_ms,
                is_streaming=bool(is_streaming),
            )
            if _pending_usage is None:
                persist_usage_sync(self, **fields)
            else:
                _pending_usage.append(fields)
        except Exception:
            # Usage persistence must never turn a successful internal request
            # into a failed title/memory/plain-text operation.
            logger.debug("generation usage persistence failed", exc_info=True)
        # A Job turn is recorded in token_usage, but keeps the suppressed-turn
        # return value.
        return {} if suppressed else usage

    def _merge_openrouter_usage_extra_body(
        self,
        extra_body: Any,
    ) -> dict[str, Any]:
        """Ensure OpenRouter returns usage/cost metadata for direct calls."""

        merged = dict(extra_body) if isinstance(extra_body, dict) else {}
        usage_option = merged.get("usage")
        usage_option = dict(usage_option) if isinstance(usage_option, dict) else {}
        # ``usage.include`` is required for OpenRouter to include accounting
        # details (including provider-reported cost) on plain completions.
        usage_option["include"] = True
        merged["usage"] = usage_option
        # Plain generation on OpenRouter is always Chat Completions (the Responses branch above is OpenAI only), so the strength travels as
        # ``extra_body.reasoning``.  Present only for a client that was opted in; a value the caller already put in ``extra_body`` wins.
        reasoning_option = openrouter_reasoning_option(getattr(self, "config", None))
        if reasoning_option and "reasoning" not in merged:
            merged["reasoning"] = reasoning_option
        return enforce_openrouter_zero_price(merge_provider_options_into_extra_body(
            merged,
            getattr(self, "config", None),
            str(getattr(self, "model_name", "") or ""),
        ), getattr(self, "config", None), str(getattr(self, "model_name", "") or ""))

    def _enforce_openrouter_outbound(self, outbound: dict[str, Any]) -> dict[str, Any]:
        if getattr(self, "provider_label", "") != "openrouter":
            return outbound
        result = dict(outbound)
        result["extra_body"] = enforce_openrouter_zero_price(result.get("extra_body"), getattr(self, "config", None), result.get("model"))
        return result

    def chat(
        self,
        messages: List[Dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Generate one plain completion from caller-owned role messages.

        This is the ``LLMProvider.chat`` contract: the caller (for example a
        Job ``api_llm`` Attempt) owns the system prompt, the transcript and any
        text tool loop.  It never runs the character Agent, its persona,
        history or Agents SDK tools, so it also works on lightweight clients
        whose ``self.agent`` is intentionally ``None``.  ``temperature`` is
        accepted for protocol compatibility and is not sent, matching
        ``generate_plain_text_async``.
        """
        worker_context = contextvars.copy_context()

        def _run() -> str:
            return asyncio.run(
                self._generate_plain_messages_async(
                    messages, request_type="chat", max_tokens=max_tokens
                )
            )

        # The caller may be a thread that already runs an event loop; use a
        # private loop in a worker that keeps the caller's ContextVars.  Every
        # call therefore gets a new loop, so the client must not keep idle
        # connections between calls: a Job Attempt's client is built with
        # ``reuse_connections=False`` (see ``create_async_openai_client``).
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(worker_context.run, _run).result()

    def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> Generator[str, None, None]:
        # ``stream_chat`` is a lazy compatibility API.  Capture the request
        # ContextVar now, not when the consumer eventually calls ``next``;
        # Help's isolation token is reset as soon as the HTTP turn returns.
        stream_context = contextvars.copy_context()

        def _deferred() -> Generator[str, None, None]:
            result = stream_context.run(
                self.chat,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            yield result

        return _deferred()

    def list_models(self) -> List[Dict[str, Any]]:
        return [{"id": self.model_name}]

    def health_check(self) -> Dict[str, Any]:
        return {"ok": True, "provider": self.provider_label, "model": self.model_name}

    def generate_response(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        image_data: dict = None,
        stream_callback: Optional[StreamCallback] = None,
    ) -> Union[str, Generator[str, None, None]]:
        """Generate response using the AoiTalk-native agent runtime

        Args:
            user_input: User's input text
            temperature: Sampling temperature.
            max_tokens: Maximum tokens.
            stream: Whether to stream.
            image_data: Optional image data.
            stream_callback: Async callback for streaming events

        Returns:
            Generated response
        """
        # The synchronous compatibility API can still be called directly by
        # embeddings/tests.  Help is a Guide-only controller turn; preserve
        # that contract even though the native work is run in a worker thread
        # and the normal async response handler is not involved.
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        worker_context = contextvars.copy_context()
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    worker_context.run,
                    self._run_async_safe,
                    user_input,
                    stream_callback,
                    None,
                    image_data,
                )
                response = future.result()

            print(f"[AgentLLMClient] 応答: {response}")

            if stream:

                def response_generator():
                    yield response

                return response_generator()
            return response

        except concurrent.futures.TimeoutError:
            print(f"[AgentLLMClient] タイムアウトエラー")
            if suppress_automatic_context:
                raise
            personality = {}
            if self.config and str(self.character_name or "").strip():
                try:
                    personality = self.config.get_character_config(self.character_name).get("personality", {})
                except FileNotFoundError:
                    personality = {}
            return personality.get("fallbackReply", "エラーが発生しました")

        except Exception as e:
            print(f"[AgentLLMClient] エラー: {e}")
            import traceback

            traceback.print_exc()
            if suppress_automatic_context:
                raise
            personality = {}
            if self.config and str(self.character_name or "").strip():
                try:
                    personality = self.config.get_character_config(self.character_name).get("personality", {})
                except FileNotFoundError:
                    personality = {}
            return personality.get("fallbackReply", "エラーが発生しました")

    def _extract_stream_tool_call_id(self, item: Any) -> str | None:
        raw_item = getattr(item, "raw_item", None)
        call_id = getattr(raw_item, "call_id", None)
        if call_id:
            return str(call_id)
        if isinstance(raw_item, dict) and raw_item.get("call_id"):
            return str(raw_item["call_id"])
        return None

    def _extract_stream_tool_output_call_id(
        self, item: Any
    ) -> str | None:
        raw_item = getattr(item, "raw_item", None)
        call_id = getattr(raw_item, "call_id", None)
        if call_id:
            return str(call_id)
        if isinstance(raw_item, dict) and raw_item.get("call_id"):
            return str(raw_item["call_id"])
        return None

    def _extract_stream_tool_name(self, item: Any) -> str:
        raw_item = getattr(item, "raw_item", None)
        for attr in ("name", "tool_name"):
            value = getattr(raw_item, attr, None)
            if value:
                return str(value)
        function = getattr(raw_item, "function", None)
        function_name = getattr(function, "name", None)
        if function_name:
            return str(function_name)
        if isinstance(raw_item, dict):
            for key in ("name", "tool_name"):
                value = raw_item.get(key)
                if value:
                    return str(value)
            function_data = raw_item.get("function")
            if isinstance(function_data, dict) and function_data.get("name"):
                return str(function_data["name"])
        return "tool"

    def _extract_stream_tool_arguments(
        self, item: Any
    ) -> dict[str, Any] | None:
        raw_item = getattr(item, "raw_item", None)
        arguments = getattr(raw_item, "arguments", None)
        if arguments is None and isinstance(raw_item, dict):
            arguments = raw_item.get("arguments")
        if isinstance(arguments, str) and arguments.strip():
            try:
                parsed = json.loads(arguments)
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return {"raw": arguments}
        if isinstance(arguments, dict):
            return arguments
        return None

    def _stringify_tool_output(self, output: Any) -> str:
        if output is None:
            return ""
        if isinstance(output, str):
            return output
        try:
            return json.dumps(output, ensure_ascii=False, default=str)
        except Exception:
            return str(output)

    def _build_search_tool_result(
        self,
        tool_name: str,
        tool_args: dict[str, Any] | None,
        output_text: str,
    ) -> dict[str, Any] | None:
        if "search" not in tool_name.lower() or not output_text.strip():
            return None

        urls: list[str] = []
        for match in _SEARCH_TOOL_URL_RE.finditer(output_text):
            url = match.group(0).rstrip(".,;:!?")
            if url not in urls:
                urls.append(url)
            if len(urls) >= _SEARCH_URL_LIMIT:
                break

        query = None
        if tool_args:
            for key in ("query", "q", "search_query", "keyword", "keywords"):
                value = tool_args.get(key)
                if isinstance(value, str) and value.strip():
                    query = value.strip()
                    break

        clipped_output = output_text.strip()
        truncated = len(clipped_output) > _SEARCH_OUTPUT_LIMIT
        if truncated:
            clipped_output = clipped_output[:_SEARCH_OUTPUT_LIMIT].rstrip() + "\n...(省略)"

        return {
            "tool": tool_name,
            "query": query,
            "urls": urls,
            "output": clipped_output,
            "truncated": truncated,
        }

    async def generate_memory_extraction_async(
        self,
        prompt: str,
        *,
        system_prompt: str,
    ) -> str:
        """Generate Dreaming extraction JSON without mutating chat history or using tools."""
        if bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        ):
            system_prompt = AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        if getattr(self, "provider_label", "openai") == "openai":
            # 公式 OpenAI 経路は Responses API を使う（tools なしの単純呼び出し）。
            try:
                # temperature は reasoning 系モデルが拒否するため指定しない。
                # reasoning を含む出力上限を共通送信境界で指定して事前予約する。
                started_at = time.monotonic()
                request_kwargs = {
                    "model": self.model_name,
                    "instructions": system_prompt or "",
                    "input": prompt or "",
                    "store": False,
                }
                gateway = self._privacy_gateway_for_generation()
                response = await self._execute_model_request(
                    request_kwargs,
                    transport="openai.responses",
                    sender=lambda outbound: self._openai_client.responses.create(
                        **outbound
                    ),
                    source_kind="memory_extraction",
                    gateway=gateway,
                )
            except Exception as first_error:
                print(f"[AgentLLMClient] Dreamingメモリ抽出に失敗: {first_error}")
                raise first_error
            await _record_async(
                self,
                response,
                request_type="memory_extraction",
                started_at=started_at,
            )
            return gateway.restore(require_complete_model_output(
                response, responses_output_text(response),
                transport="openai.responses", request_type="memory_extraction",
            ))

        messages = [
            {"role": "system", "content": system_prompt or ""},
            {"role": "user", "content": prompt or ""},
        ]
        kwargs: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
        }
        if getattr(self, "provider_label", "") == "deepseek":
            effort = str(
                self.config.get("deepseek.reasoning_effort", "high")
                if self.config is not None and hasattr(self.config, "get")
                else "high"
            ).strip().lower()
            if effort not in {"none", "high", "max"}:
                effort = "high"
            kwargs["extra_body"] = {
                "thinking": {
                    "type": "disabled" if effort == "none" else "enabled"
                }
            }
            if effort != "none":
                kwargs["reasoning_effort"] = effort
            kwargs["max_tokens"] = 1200
        elif getattr(self, "provider_label", "") == "deepinfra":
            effort = str(
                self.config.get("deepinfra.reasoning_effort", "high")
                if self.config is not None and hasattr(self.config, "get")
                else "high"
            ).strip().lower()
            if effort not in {"none", "low", "medium", "high"}:
                effort = "high"
            kwargs["extra_body"] = {"reasoning_effort": effort}
            kwargs["max_tokens"] = 1200
        elif getattr(self, "provider_label", "") == "kimi" and self.model_name == "kimi-k3":
            kwargs["reasoning_effort"] = "max"
            kwargs["max_completion_tokens"] = 1200
        else:
            kwargs["temperature"] = 0.0
            kwargs["max_tokens"] = 1200
        if getattr(self, "provider_label", "") == "openrouter":
            merged_extra_body = self._merge_openrouter_usage_extra_body(
                kwargs.get("extra_body")
            )
            if merged_extra_body:
                kwargs["extra_body"] = merged_extra_body
        try:
            started_at = time.monotonic()
            gateway = self._privacy_gateway_for_generation()
            response = await self._execute_model_request(
                kwargs,
                transport="openai.chat.completions",
                sender=lambda outbound: self._openai_client.chat.completions.create(
                    **self._enforce_openrouter_outbound(outbound)
                ),
                source_kind="memory_extraction",
                gateway=gateway,
            )
        except Exception as first_error:
            if getattr(self, "provider_label", "") in {"deepseek", "deepinfra", "openrouter"}:
                print(f"[AgentLLMClient] Dreamingメモリ抽出に失敗: {first_error}")
                raise
            # Some OpenAI-compatible providers reject optional sampling params.
            try:
                retry_started_at = time.monotonic()
                retry_kwargs = {"model": self.model_name, "messages": messages}
                response = await self._execute_model_request(
                    retry_kwargs,
                    transport="openai.chat.completions",
                    sender=lambda outbound: self._openai_client.chat.completions.create(
                        **outbound
                    ),
                    source_kind="memory_extraction",
                    gateway=gateway,
                )
            except Exception:
                print(f"[AgentLLMClient] Dreamingメモリ抽出に失敗: {first_error}")
                raise first_error
            await _record_async(
                self,
                response,
                # Compatibility fallback is still part of the same memory
                # extraction operation.  Keep the dashboard category stable
                # so the fallback response does not split totals into a
                # separate generic retry bucket.
                request_type="memory_extraction",
                started_at=retry_started_at,
            )
        else:
            await _record_async(
                self,
                response,
                request_type="memory_extraction",
                started_at=started_at,
            )
        choice = response.choices[0]
        message = choice.message
        return gateway.restore(require_complete_model_output(
            response, str(getattr(message, "content", "") or ""),
            transport="openai.chat.completions", request_type="memory_extraction",
        ))

    async def generate_plain_text_async(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        request_type: str = "plain",
        image_data: Any = None,
    ) -> str:
        """ツールなしのプレーンテキスト応答を生成する。``image_data`` は指示に添える画像。

        公式 OpenAI 経路は Responses API、openrouter などは chat.completions を使う。
        """
        system = system_prompt or (
            "You are a concise Japanese assistant. Follow the user "
            "instruction exactly. Do not call tools and output only "
            "the requested format."
        )
        if plain_generation_requires_help_prompt():
            system = AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        return await self._generate_plain_messages_async(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": openai_content_parts(prompt, image_data)},
            ],
            request_type=request_type,
        )

    def supports_job_native_tools(self) -> bool:
        """The official Claude compatibility endpoint supports auto tools, not forced choice."""
        if getattr(self, "provider_label", "") != "anthropic":
            return False
        client = getattr(self, "_openai_client", None)
        return str(getattr(client, "base_url", "")).rstrip("/") == "https://api.anthropic.com/v1"

    async def generate_job_native_async(
        self, messages: List[Dict[str, Any]], *, tools: List[Dict[str, Any]], max_tokens: int | None = None,
    ) -> Dict[str, Any]:
        """Send one Job tool turn through the normal privacy and quota gateway."""
        system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system" and m.get("content"))
        turns = [dict(m) for m in messages if m.get("role") != "system"]
        if getattr(self, "provider_label", "") == "openai":
            return await self._generate_job_responses(turns, system, tools, max_tokens)
        payload = {"model": self.model_name, "messages": ([{"role": "system", "content": system}] if system else []) + turns,
                   **({"max_tokens": max(1, int(max_tokens))} if max_tokens is not None else {})}
        if tools:
            payload["tools"] = tools
            if self.supports_job_native_tools():
                payload["tool_choice"] = "auto"
                # Claude's compatibility API associates tool results by ID;
                # a catalog-resolved local name is not a tool-message field.
                for turn in turns:
                    if turn.get("role") == "tool":
                        turn.pop("name", None)
        # edition:personal begin free-team
        if getattr(self, "provider_label", "") == "hiapi":
            payload = apply_hiapi_thinking(payload, getattr(self, "config", None), has_tools=bool(tools))
        # edition:personal end free-team
        started_at = time.monotonic()
        gateway = self._privacy_gateway_for_generation()
        response = await self._execute_model_request(
            payload, transport="openai.chat.completions",
            sender=lambda outbound: self._openai_client.chat.completions.create(
                **self._enforce_openrouter_outbound(outbound)
            ),
            source_kind="chat", gateway=gateway,
        )
        await _record_async(self, response, request_type="chat", started_at=started_at)
        provider = getattr(self, "provider_label", "")
        from ..provider_extensions import native_reasoning_replay_required, provider_spec, response_matches_request
        # edition:personal begin free-team
        spec = provider_spec(provider)
        if (tools and spec is not None and spec.substitutes
                and not response_matches_request(self.model_name, getattr(response, "model", None))):
            # The requested native-tool qualification belongs to that model,
            # not to a replacement selected inside this provider.
            raise ModelOutputIncompleteError(
                "free_cloud_native_model_substituted", transport="openai.chat.completions", request_type="chat",
            )
        # edition:personal end free-team
        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        content = str(getattr(message, "content", None) or "")
        calls = [call.model_dump(exclude_none=True) if hasattr(call, "model_dump") else call for call in (getattr(message, "tool_calls", None) or [])]
        # A tool-only continuation is valid, but a truncated response is not.
        require_complete_model_output(response, content or ("tool_calls" if calls else ""),
                                      transport="openai.chat.completions", request_type="chat")
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                continue
            function = call["function"]
            try:
                arguments = json.loads(function.get("arguments"))
                if isinstance(arguments, dict):
                    arguments = gateway.restore_tool_arguments(arguments, tool_name=function.get("name"))
                    function["arguments"] = json.dumps(arguments, ensure_ascii=False)
            except (TypeError, ValueError):
                pass  # The Job loop classifies malformed arguments as invalid output.
        result = {"content": gateway.restore(content), "tool_calls": calls}
        requires_replay = native_reasoning_replay_required(provider, self.model_name)
        reasoning = _job_reasoning_content(message, gateway_alias=requires_replay)
        if isinstance(reasoning, str):
            if requires_replay:
                result["reasoning_content"] = reasoning
            # edition:personal begin free-team
            elif provider == "hiapi":
                from ...services.runtime_policy_utils import config_get
                effort = str(config_get(getattr(self, "config", None), "hiapi.reasoning_effort", "none") or "none").strip().lower()
                if effort in {"high", "max"}:
                    result["reasoning_content"] = reasoning
            # edition:personal end free-team
        return result

    async def _generate_job_responses(self, turns, system, tools, max_tokens):
        """Replay a Job's native Responses items without storing a provider conversation."""
        inputs = []
        for turn in turns:
            inputs.extend(turn.get("responses_items") or _responses_input_items([turn]))
        payload = {"model": self.model_name, "instructions": system, "input": inputs,
                   "store": False, "include": ["reasoning.encrypted_content"],
                   "tools": [{"type": "function", **tool["function"], "strict": False} for tool in tools]}
        if max_tokens is not None:
            payload["max_output_tokens"] = max(1, int(max_tokens))
        started_at = time.monotonic()
        gateway = self._privacy_gateway_for_generation()
        response = await self._execute_model_request(
            payload, transport="openai.responses",
            sender=lambda outbound: self._openai_client.responses.create(**outbound),
            source_kind="chat", gateway=gateway,
        )
        await _record_async(self, response, request_type="chat", started_at=started_at)
        content = responses_output_text(response)
        items = response.output or []
        calls = [_responses_call_to_chat_tool_call(item) for item in _responses_function_calls(items)]
        require_complete_model_output(response, content or ("tool_calls" if calls else ""),
                                      transport="openai.responses", request_type="chat")
        for call in calls:
            function = call["function"]
            try:
                arguments = json.loads(function["arguments"])
            except (TypeError, ValueError):
                continue
            if isinstance(arguments, dict):
                arguments = gateway.restore_tool_arguments(arguments, tool_name=function["name"])
                function["arguments"] = json.dumps(arguments, ensure_ascii=False)
        return {"content": gateway.restore(content), "tool_calls": calls,
                "responses_items": [item.model_dump(exclude_none=True) for item in items]}

    async def _generate_plain_messages_async(
        self,
        messages: List[Dict[str, Any]],
        *,
        request_type: str,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Send role messages as one tool-free provider request.

        System messages are merged into one leading instruction block because
        several OpenAI-compatible providers reject non-leading system turns.
        """
        system = "\n\n".join(
            str(message.get("content") or "")
            for message in messages
            if message.get("role") == "system" and message.get("content")
        )
        turns = [
            {
                "role": "assistant" if message.get("role") == "assistant" else "user",
                "content": message.get("content") or "",
            }
            for message in messages
            if message.get("role") != "system"
        ] or [{"role": "user", "content": ""}]
        if getattr(self, "provider_label", "openai") == "openai":
            # Responses API uses input_text/input_image in place of the
            # chat-completions content parts used by the shared client.
            for turn in turns:
                if isinstance(turn["content"], list):
                    turn["content"] = [
                        {"type": "input_text", "text": part["text"]}
                        if part.get("type") == "text" else
                        {"type": "input_image", "image_url": part["image_url"]["url"]}
                        if part.get("type") == "image_url" else part
                        for part in turn["content"]
                    ]
            started_at = time.monotonic()
            gateway = self._privacy_gateway_for_generation()
            request_kwargs = {
                "model": self.model_name,
                "instructions": system,
                "input": (
                    turns[0]["content"]
                    if len(turns) == 1 and turns[0]["role"] == "user" and isinstance(turns[0]["content"], str)
                    else turns
                ),
                "store": False,
            }
            if max_tokens is not None:
                request_kwargs["max_output_tokens"] = max(1, int(max_tokens))
            response = await self._execute_model_request(
                request_kwargs,
                transport="openai.responses",
                sender=lambda outbound: self._openai_client.responses.create(
                    **outbound
                ),
                source_kind=request_type,
                gateway=gateway,
            )
            await _record_async(
                self,
                response,
                request_type=request_type,
                started_at=started_at,
            )
            return gateway.restore(require_complete_model_output(
                response, responses_output_text(response),
                transport="openai.responses", request_type=request_type,
            ))

        kwargs: Dict[str, Any] = dict(
            model=self.model_name,
            messages=([{"role": "system", "content": system}] if system else []) + turns,
        )
        if max_tokens is not None:
            kwargs[
                "max_completion_tokens"
                if getattr(self, "provider_label", "") == "kimi"
                and self.model_name == "kimi-k3"
                else "max_tokens"
            ] = max(1, int(max_tokens))
        if getattr(self, "provider_label", "") == "deepseek":
            effort = str(
                self.config.get("deepseek.reasoning_effort", "high")
                if self.config is not None and hasattr(self.config, "get")
                else "high"
            ).strip().lower()
            if effort not in {"none", "high", "max"}:
                effort = "high"
            kwargs["extra_body"] = {
                "thinking": {
                    "type": "disabled" if effort == "none" else "enabled"
                }
            }
            if effort != "none":
                kwargs["reasoning_effort"] = effort
        elif getattr(self, "provider_label", "") == "deepinfra":
            effort = str(
                self.config.get("deepinfra.reasoning_effort", "high")
                if self.config is not None and hasattr(self.config, "get")
                else "high"
            ).strip().lower()
            if effort not in {"none", "low", "medium", "high"}:
                effort = "high"
            kwargs["extra_body"] = {"reasoning_effort": effort}
        elif getattr(self, "provider_label", "") == "kimi" and self.model_name == "kimi-k3":
            kwargs["reasoning_effort"] = "max"
        # edition:personal begin free-team
        elif getattr(self, "provider_label", "") == "hiapi":
            kwargs = apply_hiapi_thinking(kwargs, getattr(self, "config", None), has_tools=False)
        # edition:personal end free-team
        elif getattr(self, "config", None) is not None and (
                effort := self.config.get("runtime.target_request_reasoning_effort", None)):
            kwargs["reasoning_effort"] = str(effort)
        if getattr(self, "provider_label", "") == "openrouter":
            merged_extra_body = self._merge_openrouter_usage_extra_body(
                kwargs.get("extra_body")
            )
            if merged_extra_body:
                kwargs["extra_body"] = merged_extra_body
        started_at = time.monotonic()
        gateway = self._privacy_gateway_for_generation()
        response = await self._execute_model_request(
            kwargs,
            transport="openai.chat.completions",
            sender=lambda outbound: self._openai_client.chat.completions.create(
                **self._enforce_openrouter_outbound(outbound)
            ),
            source_kind=request_type,
            gateway=gateway,
        )
        await _record_async(
            self,
            response,
            request_type=request_type,
            started_at=started_at,
        )
        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        return gateway.restore(require_complete_model_output(
            response, str(getattr(message, "content", None) or ""),
            transport="openai.chat.completions", request_type=request_type,
        ))

    def _capture_ephemeral_usage_if_requested(self, usage: Any) -> None:
        """Expose only numeric provider usage to an explicitly opted-in caller.

        This keeps the ordinary text API unchanged and avoids retaining provider
        metadata on clients that do not request a one-call diagnostic snapshot.
        """

        if getattr(self, "_capture_ephemeral_usage_for_caller", False) is not True:
            return
        if not isinstance(usage, dict):
            usage = {}

        def nonnegative_int(value: Any) -> int | None:
            if type(value) is int and 0 <= value <= 1_000_000_000:
                return value
            return None

        input_units = nonnegative_int(usage.get("input_tokens"))
        output_units = nonnegative_int(usage.get("output_tokens"))
        total_source = usage.get("total_tokens_source")
        total_source = total_source if total_source in {"reported", "derived"} else None
        total_units = (
            nonnegative_int(usage.get("total_tokens")) if total_source else None
        )
        self._captured_ephemeral_usage = {
            "usage_present": any(
                value is not None for value in (input_units, output_units, total_units)
            ),
            "usage_input_units": input_units,
            "usage_output_units": output_units,
            "usage_total_units": total_units,
            "usage_total_source": total_source,
        }

    async def generate_title_async(self, prompt: str) -> str:
        """Generate a title through the side-effect-free API and meter it as title."""

        return await self.generate_plain_text_async(
            prompt,
            request_type="title",
        )

    async def generate_response_async(
        self,
        user_input: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        image_data: dict = None,
        stream_callback: Optional[StreamCallback] = None,
        steering_callback: Optional[SteeringCallback] = None,
    ) -> str:
        """Async version of generate_response"""
        from ...services.session_llm_generation import run_session_aware_generation

        return await run_session_aware_generation(
            self,
            self.config,
            user_input,
            stream_callback=stream_callback,
            steering_callback=steering_callback,
            image_data=image_data,
        )

    def generate(self, prompt: str) -> str:
        """Simple synchronous generate method for reasoning mode

        Args:
            prompt: The prompt to generate from

        Returns:
            Generated text
        """
        # Use the existing generate_response method
        return self.generate_response(prompt, stream=False)

    async def generate_async(self, prompt: str) -> str:
        """Simple async generate method for reasoning mode

        Args:
            prompt: The prompt to generate from

        Returns:
            Generated text
        """
        # Use the existing async method
        return await self.generate_response_async(prompt)
