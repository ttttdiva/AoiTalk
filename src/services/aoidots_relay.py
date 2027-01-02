"""Carry one runtime model request over AoiTalk's admitted transport.

The runtime owns the turn: prompt, tools, compression and same-turn recovery. The host owns
the route, the account and the allowance. Every physical request, including auxiliary
ones and the runtime's own retries, enters here once and is reserved, sent and settled once.
The host never retries, because a hidden second send would break that count.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime
import hashlib
import inspect
import json
import logging
import random
import time
from types import SimpleNamespace
from typing import Any
import uuid

from src.jobs.types import AttemptBudget, AttemptInput, RouteEntry, StepKind

from . import aoidots_files, aoidots_local

logger = logging.getLogger(__name__)
# KT のうち Codex だけは中継を通らない。
RELAYED = ("api_llm", "pool", aoidots_local.EXECUTOR)
ON_RUNTIME = (*RELAYED, "codex")


def on_kt(executor: str, source: str) -> bool:
    """本人が開いた Codex の窓だけは CLI の会話を続ける。招いた API 担当は KT で動く。"""
    return executor in RELAYED or (executor == "codex" and source != "cli_session")


Emit = Callable[[bytes], Awaitable[None]]
# These adapters accept only complete responses.
_COMPLETE_ONLY = frozenset({
    # edition:personal begin free-team
    "hiapi",
    # edition:personal end free-team
})


class RelayRefusal(Exception):
    """An answer the runtime may show or classify, but must not resend by itself."""

    def __init__(self, status_code: int, code: str, message: str, *, body: Any = None, retry_after: str | None = None):
        super().__init__(message)
        self.status_code, self.code, self.body, self.retry_after = status_code, code, body, retry_after

    def payload(self) -> dict[str, Any]:
        if isinstance(self.body, Mapping):
            error = self.body.get("error")
            return {"error": dict(error if isinstance(error, Mapping) else self.body)}
        return {"error": {"message": str(self), "type": "aoitalk_relay", "code": self.code}}


class _Interrupted(RuntimeError):
    """The provider may have processed the request. Never present it as an unsent one."""


def runnable(route: RouteEntry, *, text_only: bool = False, card: bool = False) -> RouteEntry | None:
    """Only a card may use an explicitly permitted prepaid API. Recheck it on each send."""
    from src.jobs.fallback import is_paid_entry
    from src.jobs.prepaid_allowance import AUTO_PROVIDERS

    if not route.model:
        return None
    if is_paid_entry(route):
        return route if (card and route.executor == "api_llm" and route.provider in AUTO_PROVIDERS
                         and route.options.get("prepaid_auto") is True
                         and route.options.get("paid_permitted") is True) else None
    if route.executor == "api_llm" and route.provider or route.executor == aoidots_local.EXECUTOR and route.provider == aoidots_local.PROVIDER:
        return route
    # edition:personal begin free-team
    from src.llm.gemini_free_models import BY_POOL

    pool = route.pool or route.options.get("pool")
    # The Gemma models of these pools take no function calls.
    if route.executor == "pool" and pool in BY_POOL and (text_only or BY_POOL[pool].id.startswith("gemini-")):
        # A saved route keeps only its options, so the pool travels in them.
        return replace(route, provider=route.provider or "routing-profile", model=BY_POOL[pool].id, pool=None,
                       options={**route.options, "pool": pool})
    # edition:personal end free-team
    return None


#: How long one request of a card waits for a turn at a model that takes a few requests a minute, or is overloaded.
_PATIENCE = 180
#: The first request of a turn waits only this long: nothing is done yet, so another model takes over at no loss.
_FIRST = 60


def _begins(payload: Mapping[str, Any]) -> bool:
    """Whether the turn begins with this request. Words that come in later stand right after a tool's result."""
    said = payload.get("messages") or payload.get("input") or ()
    if isinstance(said, str):
        return True
    before = next((item for item in reversed(said) if item.get("role") != "user"), {})
    return bool(said) and said[-1].get("role") == "user" and before.get("role") != "tool" and before.get("type") != "function_call_output"


def _pause(exc: BaseException, tries: int) -> float | None:
    """Seconds until the same request may be sent again. None: waiting does not help. Such a refusal came before any answer."""
    from src.llm.generation_error import daily_rate_limit
    from src.llm.provider_rate_governor import temporary_429

    if daily_rate_limit(exc) is not None or (info := temporary_429(exc)) is None:
        return None
    # Several cards can wait for the same minute. They do not all come back at once.
    return float(info.get("retry_after_seconds") or 5 * 2 ** tries) + random.uniform(0, 5)


def _screened(exc: BaseException | None) -> bool:
    """Whether the provider's own screening refused what was sent, before any answer. The same request is refused again."""
    return getattr(exc, "status_code", None) in (400, 422) and "content safety" in str(exc).casefold()


def told_failure(exc: BaseException) -> dict[str, Any]:
    """A refusal the way the records of all other workers tell it. How long the route rests is worked out from them."""
    from src.jobs.executors.failure import classify_failure, failure_message, quota_evidence
    from src.jobs.executors.live_dispatch_policy import ModelSendBlocked
    from src.jobs.routing import TOO_BUSY
    from src.jobs.types import FailureClass
    from src.services.provider_failure_metadata import extract_provider_failure, retry_after_seconds
    from src.llm.generation_error import daily_rate_limit

    from src.services.agent_route_fallback_policy import RoutePreflightFailure

    # What was refused before sending names its reason only in its cause.
    while isinstance(exc, (RelayRefusal, RoutePreflightFailure)) and exc.__cause__ is not None:
        exc = exc.__cause__
    kind, facts = classify_failure(exc), quota_evidence(exc, classify_failure(exc))
    text, info = failure_message(exc, kind), extract_provider_failure(exc) or {}
    status = info.get("http_status")
    if status in (401, 403) or status == 402 and not isinstance(exc, RelayRefusal) and not info.get("quota_indicated"):
        kind = FailureClass.AUTHENTICATION
    elif status in (404, 410):
        kind = FailureClass.UNAVAILABLE
        facts["route_not_found"] = True
    elif kind is FailureClass.PERMANENT and status is None and isinstance(exc, RuntimeError):
        kind = FailureClass.UNAVAILABLE
    if kind is FailureClass.QUOTA_EXHAUSTED and text == type(exc).__name__:
        text = "無料枠または利用枠を使い切りました。"
    if _screened(exc) or _screened(exc.__cause__):
        kind, text = FailureClass.PERMANENT, "提供元の安全審査が、この依頼の入力を断りました。"
        facts["code"] = "provider_screened"
    if isinstance(exc, ModelSendBlocked):
        facts["dispatch_block_reason"] = exc.reason  # As the executors that send themselves tell it.
    if wait := retry_after_seconds(exc):
        facts["retry_after_seconds"] = wait
    if daily := daily_rate_limit(exc):
        kind = FailureClass.QUOTA_EXHAUSTED
        if daily.reset_at_epoch and daily.reset_at_epoch < 253402300799:
            facts["quota_reset_at"] = datetime.utcfromtimestamp(daily.reset_at_epoch).isoformat() + "Z"
    if until := getattr(exc, "cooldown_until", None):
        facts["retry_after_seconds"] = max(60.0, float(facts.get("retry_after_seconds") or 0),
                                           (until.replace(tzinfo=None) - datetime.utcnow()).total_seconds())
    if kind is FailureClass.RATE_LIMITED:
        text = TOO_BUSY
        facts.setdefault("retry_after_seconds", 600.0)
    # edition:personal begin free-team
    evidence = getattr(exc, "admission_evidence", None)
    if evidence:
        kind = FailureClass.QUOTA_EXHAUSTED
        text = f"request_budget_insufficient: 今日の無料枠の残りが足りません（残り {evidence['available_tokens']:,} トークン）。"
        if evidence["available_tokens"] < evidence["effective_cap_tokens"] / 20:
            now = datetime.utcnow()
            facts["retry_after_seconds"] = 86400 - (now - now.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds()
    # edition:personal end free-team
    return {"failure_class": kind.value, "error": text[:500], "result": facts}


def route_key(route: RouteEntry) -> str:
    """A stable, opaque path segment. It identifies the route and carries no account data."""
    ledger = route.options.get("ledger") or {}
    text = json.dumps([route.key(), route.options.get("billing"), ledger.get("id"),
                       route.options.get("quota_scope"), *filter(None, [route.options.get("privacy")])], ensure_ascii=False)
    # 同じ利用者が同じモデルを使っても、窓口・通常会話・仕事で利用枠の扱いが違う。
    if route.options.get("role") in ("desk", "main"):
        text += route.options["role"]
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def under_policy(route: RouteEntry, mode: str) -> RouteEntry:
    """The route for a conversation or a Project that limits what leaves this PC."""
    options = {key: value for key, value in route.options.items() if key != "privacy"}
    return replace(route, options=options if mode == "direct" else {**options, "privacy": mode})


def _completion_chunk(completion: Mapping[str, Any]) -> dict[str, Any]:
    """The whole answer as one streamed delta, for adapters without streaming."""
    choices = []
    for choice in completion.get("choices") or []:
        delta = dict(choice.get("message") or {})
        if delta.get("tool_calls"):
            delta["tool_calls"] = [{**call, "index": index} for index, call in enumerate(delta["tool_calls"])]
        choices.append({"index": choice.get("index", 0), "delta": delta, "finish_reason": choice.get("finish_reason")})
    return {**{key: value for key, value in completion.items() if key != "choices"},
            "object": "chat.completion.chunk", "choices": choices}


def _response_events(response: Mapping[str, Any]) -> bytes:
    """A complete Responses API answer as the events a streaming client collects."""
    items = [{"type": "response.output_item.done", "output_index": index, "item": item}
             for index, item in enumerate(response.get("output") or [])]
    status = response.get("status")
    if status not in ("incomplete", "failed"):
        status = "completed"
    rows = [{"type": "response.created", "response": {**response, "output": [], "status": "in_progress"}}, *items,
            {"type": "response." + status, "response": dict(response)}]
    return b"".join(_sse({**row, "sequence_number": index}) for index, row in enumerate(rows))


def _sse(value: Any) -> bytes:
    return b"data: " + json.dumps(value, ensure_ascii=False).encode() + b"\n\n"


def make_relay(config: Any, owner: Any, route: RouteEntry) -> RouteRelay:
    from src.aoidots.context_policy import ContextSettings, resolve_policy

    window = aoidots_local.window(config, route.model or "") if route.executor == aoidots_local.EXECUTOR else 0
    try:
        budget = resolve_policy(config, ContextSettings(), provider_key=route.provider or route.executor,
                                base_url="", model_name=route.model).budget
        if not window and budget.source not in {"fallback", "provider-default"}:
            window = budget.context_window_tokens
    except Exception:
        logger.debug("Context window of %s is unknown", route.model, exc_info=True)
    role = (route.options or {}).get("role") or "main"
    return RouteRelay(route, config=config, owner=str(owner), role=role, context_length=window)


class RouteRelay:
    """One pinned route. Build a relay per route, and share it between the sessions pinned to it."""

    def __init__(self, route: RouteEntry, *, config: Any, owner: str = "", role: str = "desk",
                 context_length: int = 0, client_factory: Callable[[AttemptInput], Any] | None = None,
                 record_usage: Callable[..., Awaitable[Any]] | None = None):
        if route.executor not in RELAYED or not route.provider or not route.model:
            raise ValueError("aoidots_route_unsupported")
        self.route, self.config, self.owner, self.role = route, config, owner, role
        self.model, self.key, self.context_length = route.model, route_key(route), context_length
        # OpenAI's reasoning models take function tools only on the Responses API.
        self.api_mode = "codex_responses" if route.provider == "openai" else "chat_completions"
        self.local = route.executor == aoidots_local.EXECUTOR
        self.sees = aoidots_files.sees({"executor": route.executor, "provider": route.provider, "model": route.model})
        self._client_factory, self._record = client_factory, record_usage
        self.refused: tuple[datetime, BaseException] | None = None  # The last one, also after others got through.
        self._parts: OrderedDict[str, list[str]] = OrderedDict()  # Gemini's signed answers, by their first tool call.

    def _attempt(self) -> AttemptInput:
        ident = str(uuid.uuid4())
        ledger = self.route.options.get("ledger") or {}
        # The desk identity makes the live policy refuse every paid route.
        desk = self.role == "desk"
        return AttemptInput(
            attempt_id=ident, job_id=ident, step_id=ident, step_kind=StepKind.TEAM_REPLY, attempt_number=1,
            owner_user_id=self.owner, agent_id="desk" if desk else "aoidots",
            agent_revision_id="desk" if desk else "aoidots", project_id=None,
            route=replace(self.route, pool=self.route.pool or self.route.options.get("pool")),
            system_prompt="", instruction="", documents=(), tool_ids=(), workspace=None, budget=AttemptBudget(),
            metadata={"aoidots_model_policy_role": self.role, "free_only_api": self.route.options.get("billing") == "free",
                      **({"aoidots_model_policy_difficulty": ledger["quality_difficulty"]}
                         if ledger.get("quality_difficulty") else {})},
        )

    def _admit(self) -> Any:
        """Recheck policy with the current settings, then build the billed client for one send."""
        from src.jobs.executors.api_llm import ApiLLMExecutor
        from src.jobs.executors.live_dispatch_policy import require_model_send

        attempt = self._attempt()
        require_model_send(self.config, attempt)
        # edition:personal begin free-team
        if self.route.executor == "pool":
            from src.jobs.executors.pool import PoolExecutor
            return (self._client_factory or PoolExecutor(SimpleNamespace(config=self.config))._create_client)(attempt)
        # edition:personal end free-team
        factory = self._client_factory or ApiLLMExecutor(SimpleNamespace(config=self.config))._create_client
        client = factory(attempt)
        if getattr(client, "_turn_runner", None) is None or getattr(client, "_openai_client", None) is None:
            raise ValueError("aoidots_route_unsupported")
        return client

    async def send(self, raw: bytes, emit: Emit) -> None:
        payload = json.loads(raw)
        if (not isinstance(payload, dict) or payload.get("model") != self.model
                or ("input" in payload) != (self.api_mode == "codex_responses")):
            raise RelayRefusal(422, "route_mismatch", "The session is pinned to another model.")
        client = None
        progress: dict[str, Any] = {"wired": False, "final": None}
        started = time.monotonic()
        from src.jobs.model_ledger import TURN_UNDER_WAY
        from src.services.outbound_privacy_service import reset_privacy_policy_context, set_privacy_policy_context

        # A card gives way at its next request. A conversation that has begun to answer goes on with its model.
        goes_on = self.route.options.get("role") in ("desk", "main") and not _begins(payload)
        under_way = TURN_UNDER_WAY.set((self.route.executor, self.route.provider, self.route.model) if goes_on else None)
        policy = set_privacy_policy_context(
            session_context={"user_id": self.owner}, project_metadata={"privacy_mode": self.route.options.get("privacy")})
        try:
            client = None if self.local else await asyncio.to_thread(self._admit)
            until, tries = time.monotonic() + (min(_FIRST, _PATIENCE) if _begins(payload) else _PATIENCE), 0
            while True:
                try:
                    progress["attempt_started"] = time.monotonic()
                    if self.local:
                        result = await aoidots_local.send(self, payload, emit, progress)
                    elif self.route.executor == "pool":
                        result = await self._pooled(client, payload, progress)
                    else:
                        result = await self._execute(client, payload, emit, progress)
                    break
                except Exception as exc:
                    # A person is waiting for the desk and the chat, so only a card waits for its turn.
                    if self.role in ("desk", "main") or progress["final"] is not None or (
                            pause := _pause(exc, tries)) is None or time.monotonic() + pause > until:
                        raise
                    progress["wired"], tries = False, tries + 1
                    await asyncio.sleep(pause)
            self._record_speed(progress.get("attempt_started"), failed=False)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self._record_speed(progress.get("attempt_started"), failed=True)
            self._rest(exc)
            self.refused = (datetime.utcnow(), exc)
            refusal = self._refusal(exc, progress)
            # Providers can echo the Authorization value in an error or a retry header.
            secret = getattr(getattr(client, "_openai_client", None), "api_key", None)
            if isinstance(secret, str) and secret and secret in str((
                refusal.code, str(refusal), refusal.body, refusal.retry_after,
            )):
                refusal = RelayRefusal(refusal.status_code, "provider_error", "Provider request failed.")
            raise refusal from (exc.__cause__ if refusal is exc else exc)  # Never itself: the cause says why.
        finally:
            TURN_UNDER_WAY.reset(under_way)
            reset_privacy_policy_context(policy)
            if client is not None:
                await self._cleanup(client)
        await self._save_usage(result, payload, int((time.monotonic() - started) * 1000))

        # A disconnected runtime client cannot invalidate a provider receipt.
        if progress["final"] is not None:
            await emit(progress["final"])

    async def _pooled(self, client, payload, progress) -> Any:
        """One turn on a free Gemini model. The pool reserves, sends once and settles by itself."""
        from src.services.free_team_service import FreeTeamQuotaExhausted
        from src.services.provider_failure_metadata import extract_provider_failure
        from src.tools.adapters import _clean_schema_for_gemini

        tools = [{"name": item["function"]["name"], "description": item["function"].get("description") or "",
                  "parameters": _clean_schema_for_gemini(item["function"].get("parameters") or {})}
                 for item in payload.get("tools") or []]
        messages = self._gemini_messages(payload["messages"])
        # A person is waiting for the desk and the chat, so only a card waits for a model.
        card = self.role not in ("desk", "main")
        end = asyncio.get_running_loop().time() + (65 if card else 0)
        while True:
            try:
                progress["attempt_started"] = time.monotonic()
                async with asyncio.timeout(300 if card else 60):
                    limit = payload.get("max_completion_tokens") or payload.get("max_tokens")
                    if self.model.startswith("gemma-") and not tools:
                        answer = {"content": await client.chat_async(messages, max_tokens=limit)}
                    else:
                        answer = await client.generate_job_native_async(messages, tools=tools, max_tokens=limit)
                break
            except TimeoutError as exc:
                raise RelayRefusal(402, "route_unavailable", "The free Gemini model did not answer.") from exc
            except Exception as exc:
                # The free models take a few requests a minute. Nothing was sent, so the same request waits for its turn.
                # A model that rests after a failure is not worth the wait.
                wait = exc.__cause__ or exc
                left = end - asyncio.get_running_loop().time()
                if isinstance(wait, FreeTeamQuotaExhausted) and wait.retry_after_seconds < left:
                    await asyncio.sleep(5)
                    continue
                failure = extract_provider_failure(exc) or {}
                if status := failure.get("http_status"):
                    # Out of allowance or overloaded: another model takes over instead of repeating this one.
                    raise RelayRefusal(402 if status == 429 or status >= 500 else status, "provider_error", "The free Gemini request was refused.",
                                       retry_after=failure.get("retry_after_seconds")) from exc
                raise
        calls = answer.get("tool_calls") or []
        if calls:
            self._parts[calls[0]["id"]] = answer["gemini_parts"]
            while len(self._parts) > 2000:
                self._parts.popitem(last=False)
        seen = client.get_generation_metadata() or {}
        used = seen.get("cache_usage") or {}
        usage = {"prompt_tokens": int(used.get("input_tokens") or 0), "completion_tokens": int(used.get("output_tokens") or 0)}
        value = {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()), "model": self.model,
                 "choices": [{"index": 0, "finish_reason": "tool_calls" if calls else "stop",
                              "message": {"role": "assistant", "content": answer.get("content") or None,
                                          **({"tool_calls": calls} if calls else {})}}],
                 "usage": {**usage, "total_tokens": sum(usage.values())}}
        progress["final"] = (_sse(_completion_chunk(value)) + b"data: [DONE]\n\n" if payload.get("stream") is True
                             else json.dumps(value, ensure_ascii=False).encode())
        return None  # The pool's client already recorded the usage.

    def _gemini_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Gemini wants its own signed parts back. Calls of another model or an earlier process are told as a record.

        The record is never the model's own words: it would copy that form instead of calling the tool.
        """
        def text(content: Any) -> str:
            if isinstance(content, list):
                return "\n".join(str(part.get("text") or "[画像などの添付]") for part in content if isinstance(part, dict))
            return str(content or "")

        found: list[dict[str, Any]] = []
        native: set[str] = set()
        told: dict[str, str] = {}
        results = {message.get("tool_call_id") for message in messages if message.get("role") == "tool"}
        for message in messages:
            role, calls = message.get("role"), message.get("tool_calls") or []
            if role in ("system", "developer"):
                found.append({"role": "system", "content": text(message.get("content"))})
            elif role == "tool" and message.get("tool_call_id") in native:
                found.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": text(message.get("content"))})
            elif role == "tool":
                found.append({"role": "user", "content": f"（ここまでの記録。返事には書かない）{told.get(message.get('tool_call_id', ''), '道具')}の結果:\n"
                              + text(message.get("content"))})
            elif calls and calls[0]["id"] in self._parts and all(call["id"] in results for call in calls):
                native.update(call["id"] for call in calls)
                found.append({"role": "assistant", "content": text(message.get("content")), "tool_calls": calls,
                              "gemini_parts": self._parts[calls[0]["id"]]})
            elif role == "user" and isinstance(message.get("content"), list) and any(
                    isinstance(part, dict) and part.get("type") == "image_url" for part in message["content"]):
                found.append({"role": role, "content": message["content"]})
            else:
                told.update({call["id"]: f"{call['function']['name']} {call['function'].get('arguments') or ''}" for call in calls})
                if (said := text(message.get("content"))) or not calls:
                    found.append({"role": role, "content": said or "(空)"})
        return found

    async def _execute(self, client, payload, emit, progress) -> Any:
        from src.llm.openai_admission import credential_identity
        from src.llm.provider_rate_governor import GOVERNOR, governor_key, is_loopback_endpoint, should_retry_429

        runner = client._turn_runner
        sdk = runner._single_attempt_client()
        identity = credential_identity(runner.client, runner.config)
        base_url = str(getattr(runner.client, "base_url", "") or "")
        key = governor_key(runner.provider_label, base_url, self.model, identity.get("api_key_sha256"))
        governed = not is_loopback_endpoint(base_url)
        streaming = payload.get("stream") is True
        # Allowance estimates describe one completion; streaming is only its delivery.
        reviewed = dict(payload)
        if streaming:
            reviewed.pop("stream")

        from src.llm.provider_extensions import native_reasoning_replay_required
        if "messages" in reviewed and native_reasoning_replay_required(runner.provider_label, self.model):
            # This model refuses an earlier answer without its reasoning, and another model's answer has none.
            reviewed["messages"] = [
                {**message, "reasoning_content": message.get("reasoning_content") or message.get("reasoning") or " "}
                if message.get("role") == "assistant" else message for message in reviewed["messages"]]

        # Only the provider knows what an image costs of the free allowance.
        from src.llm.request_estimate import without_images
        counts = {"input_counter": sdk.responses.input_tokens.count} if (
            self.api_mode == "codex_responses" and without_images(reviewed) != reviewed) else {}

        async def sender(final: Mapping[str, Any]) -> Any:
            return await self._wire(runner, sdk, dict(final), payload, streaming, emit, progress)

        from . import aoidots_speed

        # A person is waiting: another model answers sooner. A route already known to rest is the last one left, so it waits.
        if (governed and self.role in ("desk", "main") and (pause := GOVERNOR.cooldown_remaining(key)) > 10
                and not aoidots_speed.resting(self.route.provider, self.model)):
            aoidots_speed.rest(self.route.provider, self.model, pause)
            raise RelayRefusal(402, "route_busy", "This model takes no request for a while.")
        # Wait for concurrency and cooldown before booking any allowance.
        lease = await GOVERNOR.acquire_async(key, lambda: None) if governed else None
        is_openai = str(runner.provider_label or "").lower() == "openai"
        try:
            return await runner.privacy_gateway.execute(
                reviewed, provider=runner.provider_label, sender=sender, base_url=base_url,
                descriptor=runner._model_egress_descriptor(
                    transport="openai.responses" if self.api_mode == "codex_responses" else "openai.chat.completions",
                    model=self.model),
                source_kind="model_request", model=self.model, credential_identity=identity,
                sdk_max_retries=getattr(sdk, "max_retries", None) if is_openai else None,
                httpx_transport_retries=getattr(sdk, "_aoitalk_httpx_transport_retries", None) if is_openai else None,
                **counts,
            )
        except Exception as exc:
            if governed:
                should_retry_429(exc, 1, key, lambda: None)  # Shares the cooldown. The runtime decides on the retry.
            raise
        finally:
            if lease is not None:
                lease.release()

    async def _wire(self, runner, sdk, body, original, streaming, emit, progress) -> Any:
        from openai import AsyncStream
        from openai.types.chat import ChatCompletion, ChatCompletionChunk
        from openai.types.responses import Response, ResponseStreamEvent
        from src.llm.native_runtime import _stream_with_deadlines

        if runner.provider_label == "openrouter":
            from src.llm.openrouter_provider_routing import enforce_openrouter_zero_price
            body.update(enforce_openrouter_zero_price(
                {"provider": body["provider"]} if "provider" in body else {}, runner.config, self.model))
        responses = self.api_mode == "codex_responses"
        aliases = bool(getattr(runner.privacy_gateway, "_alias_to_raw", None))
        live = streaming and not aliases and runner.provider_label not in _COMPLETE_ONLY
        if live:
            body["stream"] = True
            if not responses:
                body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
            # Restore delivery fields in place, preserving only reviewed values and any budget cap.
            body = {**{name: body[name] for name in original if name in body}, **body}
        elif streaming:
            body.pop("stream_options", None)

        async def call(**options: Any) -> Any:
            async def post() -> Any:
                progress["wired"] = True
                return await sdk.post("/responses" if responses else "/chat/completions", body=body,
                                      cast_to=Response if responses else ChatCompletion, **options)

            identity = getattr(runner.client, "_aoitalk_provider_key_identity", None)
            if identity is None:
                return await post()
            from src.services.provider_key_attribution_service import call_with_provider_key_attribution
            return await call_with_provider_key_attribution(
                post, identity=identity,
                consumer_id=getattr(runner.client, "_aoitalk_provider_key_consumer_id", None) or "base_model:openai")

        def redact(data: bytes) -> bytes:
            secret = getattr(sdk, "api_key", None)
            if isinstance(secret, str) and secret:
                data = data.replace(secret.encode(), b"[redacted]")
            return data

        if not live:
            completion = await call()
            value = completion.model_dump(mode="json", exclude_unset=True)
            if aliases:
                value = runner.privacy_gateway.restore_aliases(value)
            if streaming:
                progress["final"] = redact(_response_events(value) if responses else
                              _sse(_completion_chunk(value)) + b"data: [DONE]\n\n")
            else:
                progress["final"] = redact(json.dumps(value, ensure_ascii=False).encode())
            return completion

        # A model that thinks sends its thoughts. One that sends nothing at all is overloaded, and another one takes over.
        first, idle = runner._stream_deadlines()
        try:
            async with asyncio.timeout(first * 1.5 or None):
                stream = await call(stream=True, stream_cls=AsyncStream[ResponseStreamEvent if responses else ChatCompletionChunk])
        except TimeoutError as exc:
            raise _Interrupted("the model did not begin to answer") from exc
        usage, last = None, None
        try:
            async for chunk in _stream_with_deadlines(stream, first_timeout=first, idle_timeout=idle):
                data = redact(_sse(chunk.model_dump(mode="json", exclude_unset=True)))
                if not responses:
                    last, usage = chunk, chunk.usage or usage
                elif chunk.type in ("response.completed", "response.incomplete", "response.failed"):
                    last = chunk.response
                    progress["final"] = data
                    break
                await emit(data)
        except Exception as exc:
            # An APIConnectionError here would look like an unsent request to the allowance.
            raise _Interrupted("provider stream interrupted") from exc
        finally:
            # Closing the socket cannot change a terminal receipt or replace the
            # original interruption with a seemingly pre-send connection error.
            try:
                await stream.close()
            except Exception:
                logger.debug("runtime provider stream cleanup failed", exc_info=True)
        if last is None:
            raise _Interrupted("provider stream ended early")
        if responses:
            return last
        progress["final"] = b"data: [DONE]\n\n"
        return ChatCompletion.model_construct(
            id=last.id, model=last.model, created=last.created, object="chat.completion", choices=[], usage=usage)

    def _refusal(self, exc: BaseException, progress: Mapping[str, Any]) -> RelayRefusal:
        """Tell the runtime what it can recover from. Only a refused request may be sent again."""
        from openai import APIStatusError
        from src.jobs.executors.failure import classify_failure, provider_refusal_failure
        from src.jobs.executors.live_dispatch_policy import ModelSendBlocked
        from src.jobs.types import FailureClass

        if isinstance(exc, RelayRefusal):
            return exc
        status = exc if isinstance(exc, APIStatusError) else exc.__cause__
        if isinstance(exc, ModelSendBlocked):
            return RelayRefusal(402, "route_blocked", exc.reason)
        known = provider_refusal_failure(exc, self.route.provider)
        kind = known[0] if known else classify_failure(exc, first_request_provider=self.route.provider)
        if kind == FailureClass.QUOTA_EXHAUSTED:
            return RelayRefusal(402, "allowance_exhausted", "The included allowance of this model is exhausted.")
        if isinstance(status, APIStatusError):
            if _screened(status):
                return RelayRefusal(402, "input_screened", "The provider's screening refused this request.")
            if status.status_code == 429:
                # The runtime would wait and send the same again. A card already waited here, and for the desk another model answers.
                # The provider's own words ("retry after 60s") would make it wait, too.
                return RelayRefusal(402, "route_busy", "This model takes no request for a while.")
            return RelayRefusal(status.status_code, str(status.code or "provider_error"), str(status.message),
                                body=status.body, retry_after=status.response.headers.get("retry-after"))
        if progress["wired"]:
            return RelayRefusal(422, "send_outcome_unknown", "The provider connection ended after the request was sent.")
        return RelayRefusal(402, "route_unavailable", type(exc).__name__)

    async def _save_usage(self, result: Any, payload: Mapping[str, Any], latency_ms: int) -> None:
        from src.llm.conversation_context import normalize_usage

        usage = normalize_usage(getattr(result, "usage", None), provider=self.route.provider,
                                resolved_model=getattr(result, "model", None))
        if not usage:
            return
        record = self._record
        if record is None:
            from src.services.token_tracking_service import get_token_tracking_service
            record = get_token_tracking_service().record_usage
        names = {"reported_total_tokens": "total_tokens", **{name: name for name in (
            "provider_reported_cost", "provider_reported_cost_details", "resolved_model", "quota_reservation_id",
            "billing_scope_id", "cache_read_tokens")}}
        try:
            await record(
                provider=self.route.provider, model=self.model, requested_model=self.model,
                input_tokens=int(usage.get("input_tokens") or 0), output_tokens=int(usage.get("output_tokens") or 0),
                cached_tokens=int(usage.get("cached_tokens") or 0), reasoning_tokens=int(usage.get("reasoning_tokens") or 0),
                **{target: usage.get(source) for target, source in names.items()},
                user_id=self.owner or None, agent_run_id=None, agent_name="AoiDots", request_type="aoidots",
                latency_ms=latency_ms, is_streaming=payload.get("stream") is True)
        except Exception:
            logger.warning("runtime usage could not be saved", exc_info=True)

    def _rest(self, exc: BaseException) -> None:
        from src.services.provider_failure_metadata import extract_provider_failure

        from . import aoidots_speed

        info = extract_provider_failure(exc) or {}
        if info.get("http_status") in (400, 413, 422):
            return  # About this request, not about the route.
        from src.services.provider_failure_metadata import retry_after_seconds
        pause = retry_after_seconds(exc) or getattr(exc, "retry_after_seconds", None) or getattr(
            exc.__cause__, "retry_after_seconds", None)
        # The free models look again after a minute, but say when they are really back.
        if until := getattr(exc, "cooldown_until", None) or getattr(exc.__cause__, "cooldown_until", None):
            pause = max(float(pause or 0), (until - datetime.utcnow()).total_seconds())
        # A minute limit is over soon. A spent allowance or a service that is down is not worth a try with every message.
        aoidots_speed.rest(self.route.provider, self.model, float(pause or (60 if info.get("http_status") == 429 else 600)))

    def _record_speed(self, attempt_started: float | None, *, failed: bool) -> None:
        if attempt_started is None:
            return
        try:
            from . import aoidots_speed

            elapsed = max(0.0, time.monotonic() - attempt_started)
            if not failed or elapsed >= aoidots_speed.SLOW_FAILURE:
                aoidots_speed.record(self.route.provider, self.model, elapsed)
        except Exception:
            logger.debug("runtime route speed could not be recorded", exc_info=True)

    @staticmethod
    async def _cleanup(client: Any) -> None:
        for close in (getattr(client, "cleanup", None), getattr(getattr(client, "_openai_client", None), "close", None)):
            try:
                value = close() if callable(close) else None
                if inspect.isawaitable(value):
                    await value
            except Exception:
                logger.debug("runtime relay client cleanup failed", exc_info=True)
