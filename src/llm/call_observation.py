"""Non-secret facts about the model calls of ONE caller, carried through context variables (generic: any caller can use it).

Nothing here changes a request, a transport, a model, a route or a charge.  A caller that wants the facts wraps its call in
``observe_call(known_models)`` (or installs a ``CallObserver`` with ``observing`` and a sink with ``call_facts_sink``); the native
runtime reports a few events to the observer that is installed in the current context.  Without an observer every hook is one
``ContextVar.get()`` and a return, so every other caller of the runtime behaves exactly as before.  Observation is diagnostic only:
a hook never raises into the call it observes.

What is recorded (counts, milliseconds and a closed vocabulary only; never a prompt, a response, a header value or a key) is
listed ONCE, with its meaning, in ``CALL_FACTS``: that registry is what ``CallObserver.facts`` emits, what the printed summary
lines label, and what the CALL_METADATA document is generated from.  Two groups to keep apart:

* whole-call counters and sums: ``call_attempts``, ``call_completed``, ``call_retries``, ``call_429``, ``call_retry_after_ms``,
  ``call_cooldown_ms``, ``call_sum_ms``.  ``call_429`` is every 429 that was RECEIVED (also the last one, a 429 that was not
  retried and one that exhausted the attempts); ``call_retries`` is how many sends were RE-sends.  They are different numbers.
* the LAST attempt: ``call_header_ms``, ``call_body_ms``, ``call_incomplete_ms``, ``call_finish``, ``call_model*`` and the token
  counts.  They are reset when an attempt starts, so a value that the last attempt did not produce (it was cancelled, it failed,
  or it reported no usage) is ABSENT, never the value of an earlier attempt, and a token count is never a sum over attempts.

``call_header_ms`` and ``call_body_ms`` bracket a wait that the call layer cannot split any further: header_ms is the time the
provider needed before it started answering, body_ms - header_ms the time the answer took to arrive.  Only the native runtime's
buffered request path reports events; a provider SDK's own internal re-sends (if its max_retries were not 0) are not observable.
"""
from __future__ import annotations

import contextvars
import hashlib
import logging
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, Mapping

logger = logging.getLogger(__name__)

FINISH_VOCABULARY = frozenset({"stop", "length", "tool_calls", "content_filter", "error", "function_call", "other"})
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:/@+-]{1,80}$")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{8}$")


@dataclass(frozen=True)
class CallFact:
    """One fact a CallObserver can emit: its key, the label a printed summary uses, its kind and what it means."""

    key: str
    label: str
    kind: str  # "int" (a non-negative integer) or "text" (a closed vocabulary / charset-checked value)
    meaning: str


# The ONE list of the call_* facts.  Order = the order of the printed summary lines.
CALL_FACTS: tuple[CallFact, ...] = (
    CallFact("call_attempts", "tries_llm", "int",
             "Sends started to the provider: the first send and every re-send, over every request the observer covers (a Steward turn can make several: tool rounds)."),
    CallFact("call_completed", "done_llm", "int",
             "Attempts that returned a complete response.  An error status (a 429 included), a transport failure and a cancel do not count."),
    CallFact("call_retries", "retries", "int",
             "Actual RE-sends: sends that followed an earlier send of the same request (after a 429 or a transport failure).  A retry that was decided but cancelled before it was sent is not counted."),
    CallFact("call_429", "n429", "int",
             "HTTP 429 responses RECEIVED: every one, also the last, one that was not retried and one that exhausted the attempts.  Not the number of retries (call_retries)."),
    CallFact("call_retry_after_ms", "retry_after_ms", "int",
             "The largest Retry-After the provider gave on any received 429, in ms.  Absent when none was given."),
    CallFact("call_cooldown_ms", "cooldown_ms", "int",
             "Time spent waiting on the shared rate-limit cooldown before sends, in ms, also a wait that was cancelled.  Absent when 0."),
    CallFact("call_header_ms", "header_ms", "int",
             "LAST attempt: send start -> the response HEADERS arrived (provider-side queueing and reasoning included).  Absent when no header arrived."),
    CallFact("call_body_ms", "body_ms", "int",
             "LAST attempt: send start -> the COMPLETE response arrived.  Absent when the last attempt did not return a complete response (see call_incomplete_ms)."),
    CallFact("call_incomplete_ms", "incomplete_ms", "int",
             "LAST attempt: send start -> the attempt ended WITHOUT a complete response: a failure after the headers had arrived (call_header_ms is then also present), an HTTP error status such as 429, a transport failure, or a cancel at the limit.  Absent when the last attempt returned a complete response."),
    CallFact("call_sum_ms", "sum_ms", "int",
             "ALL attempts: the sum of every attempt's duration, whether it returned or not."),
    CallFact("call_in_tokens", "in_tok", "int",
             "LAST attempt: provider-reported input tokens.  Absent when unknown (cancelled, failed or no usage reported); never carried over from an earlier attempt."),
    CallFact("call_out_tokens", "out_tok", "int",
             "LAST attempt: provider-reported output tokens.  Same rules as call_in_tokens."),
    CallFact("call_total_tokens", "total_tok", "int",
             "LAST attempt: provider-reported total tokens.  Same rules as call_in_tokens.  No fact is a sum over attempts."),
    CallFact("call_reasoning_tokens", "reason_tok", "int",
             "LAST attempt: provider-reported reasoning tokens (usage.completion_tokens_details.reasoning_tokens), the part of the output spent thinking; a provider that counts them in the output tokens (OpenRouter chat completions) makes this a share of call_out_tokens.  Absent when not reported, or when the route has no such field.  Same rules as call_in_tokens."),
    CallFact("call_finish", "finish", "text",
             "LAST attempt: the provider's finish_reason from the normalized terminal, closed vocabulary (stop, length, tool_calls, content_filter, error, function_call, other).  Absent when unknown."),
    CallFact("call_model", "model", "text",
             "LAST attempt: the model id the provider says it answered with, named ONLY when it is one of the caller's configured model ids (known_models) and a plain id; otherwise the value `other`."),
    CallFact("call_model_len", "model_len", "int",
             "Present with call_model=other: the length of the model text that was not named."),
    CallFact("call_model_fp", "model_fp", "text",
             "Present with call_model=other: the first 8 hex digits of the sha256 of that text; a grouping mark for runs, not proof of which model it was (it can collide)."),
)
CALL_FACT_KEYS: tuple[str, ...] = tuple(fact.key for fact in CALL_FACTS)
CALL_INT_LABELS: tuple[tuple[str, str], ...] = tuple((f.key, f.label) for f in CALL_FACTS if f.kind == "int")
CALL_TEXT_LABELS: tuple[tuple[str, str], ...] = tuple((f.key, f.label) for f in CALL_FACTS if f.kind == "text")


def closed_text_fact(key: str, value: Any) -> bool:
    """A text fact may be printed only when it is in the closed finish vocabulary / matches the model-id charset / is a fingerprint."""

    if not isinstance(value, str):
        return False
    if key == "call_finish":
        return value in FINISH_VOCABULARY
    if key == "call_model":
        return bool(MODEL_ID_RE.match(value))  # a configured id, or "other" (``facts`` decides which)
    if key == "call_model_fp":
        return bool(_FINGERPRINT_RE.match(value))
    return False


def _ms(seconds: float | None) -> int | None:
    if seconds is None:
        return None
    try:
        return max(0, int(round(float(seconds) * 1000)))
    except (TypeError, ValueError, OverflowError):
        return None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


class CallObserver:
    """The facts of the model calls made while it is installed (a whole phase: generation, repair, candidate review)."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        # whole-call counters and sums
        self.attempts = 0
        self.completed = 0
        self.retries = 0
        self.rate_limited = 0
        self.retry_after_ms = 0
        self.cooldown_ms = 0
        self.sum_ms = 0
        # the LAST attempt (reset by attempt_started)
        self.header_ms: int | None = None
        self.body_ms: int | None = None
        self.incomplete_ms: int | None = None
        self.finish: str | None = None
        self.model: str | None = None
        self.in_tokens: int | None = None
        self.out_tokens: int | None = None
        self.total_tokens: int | None = None
        self.reasoning_tokens: int | None = None
        self._attempt_started: float | None = None

    # ---- events (all called through the module-level functions below, which never raise)
    def attempt_started(self, resend: bool = False) -> None:
        """A send is starting.  ``resend``: an earlier send of the same request already happened (this one is a re-send)."""

        self.attempts += 1
        if resend:
            self.retries += 1
        self._attempt_started = self._clock()
        # Everything the LAST attempt can say starts unknown: a value that this attempt never produces must not be an earlier one's.
        self.header_ms = None
        self.body_ms = None
        self.incomplete_ms = None
        self.finish = None
        self.model = None
        self.in_tokens = None
        self.out_tokens = None
        self.total_tokens = None
        self.reasoning_tokens = None

    def header_received(self) -> None:
        if self._attempt_started is not None and self.header_ms is None:
            self.header_ms = _ms(self._clock() - self._attempt_started)

    def attempt_finished(self, returned: bool = True) -> None:
        if self._attempt_started is None:  # no attempt in flight (a late or a repeated event): nothing to add
            return
        elapsed = _ms(self._clock() - self._attempt_started) or 0
        self._attempt_started = None
        self.sum_ms += elapsed
        if returned:
            self.completed += 1
            self.body_ms = elapsed
        else:
            self.incomplete_ms = elapsed

    def cooldown_waited(self, seconds: float) -> None:
        self.cooldown_ms += _ms(seconds) or 0

    def rate_limit_received(self, retry_after_seconds: float | None = None) -> None:
        """An HTTP 429 arrived (whether or not it will be retried)."""

        self.rate_limited += 1
        self.retry_after_ms = max(self.retry_after_ms, _ms(retry_after_seconds) or 0)

    def terminal(self, *, finish_reason: Any, usage: Mapping[str, Any] | None, model: Any) -> None:
        """The normalized terminal of the attempt that just returned.  Every field is assigned: what it does not carry is unknown."""

        reason = str(finish_reason or "").strip().casefold() if finish_reason is not None else ""
        self.finish = (reason if reason in FINISH_VOCABULARY else "other") if reason else None
        if isinstance(usage, Mapping):
            self.in_tokens = _count(usage.get("input_tokens"))
            self.out_tokens = _count(usage.get("output_tokens"))
            self.total_tokens = _count(usage.get("total_tokens"))
            self.reasoning_tokens = _count(usage.get("reasoning_tokens"))
        else:
            self.in_tokens = self.out_tokens = self.total_tokens = self.reasoning_tokens = None
        # The raw string stays in this object (never printed by itself): ``facts`` decides what may leave.
        text = model.strip() if isinstance(model, str) else ""
        self.model = text[:1000] if text else None

    def facts(self, known_models: Any = None) -> dict[str, Any]:
        """Scalar facts only (int or a closed string), keyed by ``CALL_FACT_KEYS``; a value that was never observed is absent.

        ``known_models``: the model ids the caller knows to be configured.  The answering model is named only when it is in this
        collection; otherwise (also when no collection is given) it is reported as ``other`` with its length and fingerprint.
        """

        facts: dict[str, Any] = {}
        if self.attempts or self.rate_limited or self.cooldown_ms:
            facts["call_attempts"] = self.attempts
            facts["call_completed"] = self.completed
            facts["call_retries"] = self.retries
            facts["call_429"] = self.rate_limited
        if self.retry_after_ms:
            facts["call_retry_after_ms"] = self.retry_after_ms
        if self.cooldown_ms:
            facts["call_cooldown_ms"] = self.cooldown_ms
        for key, value in (
            ("call_header_ms", self.header_ms),
            ("call_body_ms", self.body_ms),
            ("call_incomplete_ms", self.incomplete_ms),
            ("call_sum_ms", self.sum_ms if self.attempts else None),
            ("call_in_tokens", self.in_tokens),
            ("call_out_tokens", self.out_tokens),
            ("call_total_tokens", self.total_tokens),
            ("call_reasoning_tokens", self.reasoning_tokens),
            ("call_finish", self.finish),
        ):
            if value is not None:
                facts[key] = value
        if self.model is not None:
            if known_models is not None and self.model in known_models and MODEL_ID_RE.match(self.model):
                facts["call_model"] = self.model
            else:
                facts["call_model"] = "other"
                facts["call_model_len"] = len(self.model)
                facts["call_model_fp"] = hashlib.sha256(self.model.encode("utf-8")).hexdigest()[:8]
        return {key: facts[key] for key in CALL_FACT_KEYS if key in facts}


current_call_observer: contextvars.ContextVar[CallObserver | None] = contextvars.ContextVar("llm_call_observer", default=None)
# Where a caller wants the facts delivered when one of its calls ends (a callable taking the facts dict).
current_call_sink: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = contextvars.ContextVar(
    "llm_call_sink", default=None
)


@contextmanager
def observing(observer: CallObserver) -> Iterator[CallObserver]:
    token = current_call_observer.set(observer)
    try:
        yield observer
    finally:
        current_call_observer.reset(token)


@contextmanager
def call_facts_sink(sink: Callable[[dict[str, Any]], None]) -> Iterator[None]:
    token = current_call_sink.set(sink)
    try:
        yield
    finally:
        current_call_sink.reset(token)


def deliver(observer: CallObserver, known_models: Any = None) -> None:
    """Hand the observer's facts to the sink installed in this context (if any); never raises."""

    sink = current_call_sink.get()
    if sink is None:
        return
    try:
        sink(observer.facts(known_models))
    except Exception:  # observation must never fail a call; a bug in a sink is still visible at debug level
        logger.debug("call facts sink failed", exc_info=True)


@contextmanager
def observe_call(known_models: Any = None, *, clock: Callable[[], float] | None = None) -> Iterator[CallObserver]:
    """Observe the model calls made inside the block and, however the block ends (a result, an error, a cancel), deliver the
    facts to the sink installed in this context.  The generic entry point: a caller needs nothing else.
    """

    observer = CallObserver(clock=clock)
    with observing(observer):
        try:
            yield observer
        finally:
            deliver(observer, known_models)


def known_model_ids(config: Any, extra: Iterable[Any] = ()) -> frozenset[str]:
    """The model ids the operator configured: every ``model`` / ``llm_model`` value of the configuration, plus ``extra`` (e.g. a
    resolved route's model).  Only these may be NAMED in a log or a phase record; the id a provider reports that is not one of them
    (e.g. whichever model a free router picked) is reported as ``other`` with a length and a fingerprint.  Never raises: an odd
    configuration only makes the set smaller.
    """

    found: set[str] = set()

    def take(value: Any) -> None:
        if isinstance(value, str):
            text = value.strip()
            if MODEL_ID_RE.match(text) and len(found) < 300:
                found.add(text)

    try:
        for value in extra:
            take(value)
    except Exception:
        pass
    try:
        raw = getattr(config, "config", config)
        stack: list[tuple[Any, int]] = [(raw, 0)]
        while stack:
            node, depth = stack.pop()
            if not isinstance(node, Mapping) or depth > 6:
                continue
            for key, value in list(node.items()):
                if isinstance(key, str) and key.casefold() in {"model", "llm_model"}:
                    take(value)
                elif isinstance(value, Mapping):
                    stack.append((value, depth + 1))
    except Exception:
        pass
    return frozenset(found)


def _hook(name: str, *args: Any, **kwargs: Any) -> None:
    observer = current_call_observer.get()
    if observer is None:
        return
    try:
        getattr(observer, name)(*args, **kwargs)
    except Exception:  # observation must never fail a call; a bug in an observer is still visible at debug level
        logger.debug("call observer hook %s failed", name, exc_info=True)


def observe_attempt_started(resend: bool = False) -> None:
    _hook("attempt_started", resend)


def observe_attempt_finished(returned: bool = True) -> None:
    _hook("attempt_finished", returned)


def observe_header_received() -> None:
    _hook("header_received")


def observe_cooldown_waited(seconds: float) -> None:
    _hook("cooldown_waited", seconds)


def observe_rate_limit(retry_after_seconds: float | None = None) -> None:
    _hook("rate_limit_received", retry_after_seconds)


# Optional request-local sink for durable provider model provenance. Independent of
# the diagnostic observer so installing it does not hide an existing observer.
response_model_sink: contextvars.ContextVar[Callable[[Any], None] | None] = contextvars.ContextVar(
    "llm_response_model_sink", default=None
)


def observe_terminal(*, finish_reason: Any, usage: Mapping[str, Any] | None, model: Any) -> None:
    _hook("terminal", finish_reason=finish_reason, usage=usage, model=model)
    sink = response_model_sink.get()
    if sink is not None:
        try:
            sink(model)
        except Exception:
            logger.debug("response model observation failed", exc_info=True)


def observe_http_429(error: BaseException) -> None:
    """Report a received HTTP 429 (with its Retry-After, when the failure carries one) to the observer of this call.

    The one place that decides "is this error a 429" and "what Retry-After did it carry"; every request path that reports to an observer calls it
    from its failure handler.  It never raises and changes nothing: a failure to read the error only means no Retry-After is recorded.
    """

    if current_call_observer.get() is None:
        return
    try:
        from .agent_run_budget import is_http_429_error

        if not is_http_429_error(error):
            return
    except Exception:
        return
    retry_after = None
    try:
        from ..services.provider_failure_metadata import extract_provider_failure

        failure = extract_provider_failure(error)  # a dict: {http_status, retry_after_seconds?, ...} or None
        retry_after = failure.get("retry_after_seconds") if isinstance(failure, dict) else None
    except Exception:
        retry_after = None
    observe_rate_limit(retry_after)


def format_call_facts(facts: Any, *, names: str = "key", separator: str = " ") -> str:
    """``call_attempts=1 call_429=0 ...`` from a facts dict: registered integers, then the closed text facts; nothing else is ever printed.

    ``names``: ``"key"`` (the canonical ``call_*`` names) or ``"label"`` (the short labels of the Steward's summary line).
    """

    if not isinstance(facts, Mapping):
        return ""
    parts = []
    for fact in CALL_FACTS:
        value = facts.get(fact.key)
        printable = (
            isinstance(value, int) and not isinstance(value, bool)
            if fact.kind == "int"
            else closed_text_fact(fact.key, value)
        )
        if printable:
            parts.append(f"{fact.key if names == 'key' else fact.label}={value}")
    return separator.join(parts)


def install_header_timing(client: Any) -> bool:
    """Time the arrival of the response headers on an EPHEMERAL SDK client with an httpx response hook.

    Only a hook is added: no request, header, transport, retry or timeout setting is touched.  The hook runs in the task that
    sends the request, so it finds the observer of that call; with no observer it does nothing.  Best effort: a client without
    the expected shape (fakes, other providers) is left alone and ``False`` is returned.
    """

    try:
        http = getattr(getattr(client, "_openai_client", None), "_client", None)
        hooks = getattr(http, "event_hooks", None)
        if not isinstance(hooks, dict):
            return False

        async def on_response(_response: Any) -> None:
            observe_header_received()

        hooks.setdefault("response", []).append(on_response)
        return True
    except Exception:
        return False
