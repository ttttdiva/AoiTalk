"""``DecisionClient``: 41 when it is there, otherwise Jev -> OpenAI -> Gemini -> Torchcast.

A normal negative answer is a success and ends the chain. Only failures fall
through, and a denial (authentication, policy, review, safety refusal) is never
routed around.
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import replace
from typing import Any, Iterable, Mapping, Sequence

from . import log
from .config import Settings
from .egress import contains_secret
from .gateway import Absent, GatewayClient
from .ledger import Ledger, QuotaDenied, QuotaPolicy
from .providers.base import Call, Provider
from .providers.gemini import GeminiProvider
from .providers.jev import JevProvider
from .providers.openai import OpenAIProvider
from .providers.torchcast import TorchcastProvider
from .questions import state_question_limit, validate_request
from .types import (
    COOLDOWN,
    DEFAULT_TIMEOUT_S,
    DENIED,
    INVALID,
    MAX_TIMEOUT_S,
    OK,
    QUOTA,
    UNAVAILABLE,
    Attempt,
    Decision,
    DecisionInvalid,
    ProviderError,
    failure,
)

_APP = re.compile(r"[A-Za-z0-9._\-]{1,64}\Z")
_PURPOSE = re.compile(r"[A-Za-z0-9._\-]{1,96}\Z")
_REQUEST = re.compile(r"[A-Za-z0-9_\-]{8,64}\Z")
# Routes that were simply not configured say nothing about an outage.
_BORING = {"skipped_disabled", "skipped_no_key", "skipped_deadline", "torchcast_not_running"}
_REPLAY_TTL = 600.0
_REPLAY_MAX = 256


def default_providers() -> tuple[Provider, ...]:
    return (JevProvider(), OpenAIProvider(), GeminiProvider(), TorchcastProvider())


class DecisionClient:
    def __init__(
        self,
        app_id: str,
        config: Any = None,
        *,
        env: Mapping[str, str] | None = None,
        providers: Sequence[Provider] | None = None,
        ledger: Ledger | None = None,
        gateway: GatewayClient | None = None,
        clock=time.monotonic,
    ) -> None:
        if not isinstance(app_id, str) or not _APP.match(app_id):
            raise ValueError("app_id must match [A-Za-z0-9._-]{1,64}")
        self.app_id = app_id
        self._env = os.environ if env is None else env
        self.settings = Settings.load(config, self._env)
        self._providers = tuple(providers) if providers is not None else default_providers()
        self._ledger = ledger if ledger is not None else Ledger(self.settings.state_dir / "ledger.sqlite3")
        self._gateway = gateway if gateway is not None else GatewayClient(self.settings, app_id)
        self._clock = clock
        self._replays: OrderedDict[tuple[str, str], tuple[float, Decision]] = OrderedDict()
        self._lock = threading.Lock()

    # -- public ---------------------------------------------------------------------

    async def evaluate(
        self,
        purpose_id: str,
        state: Any,
        questions: Mapping[str, Any],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        request_id: str | None = None,
        media: Any = None,
        limits: Mapping[str, Any] | None = None,
    ) -> Decision:
        return await asyncio.to_thread(
            self.evaluate_sync, purpose_id, state, questions,
            timeout_s=timeout_s, request_id=request_id, media=media, limits=limits,
        )

    def evaluate_sync(
        self,
        purpose_id: str,
        state: Any,
        questions: Mapping[str, Any],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        request_id: str | None = None,
        media: Any = None,
        limits: Mapping[str, Any] | None = None,
    ) -> Decision:
        """``limits={"state_question_bytes": N}`` raises the per-question size ceiling (<= 48000)."""
        started = self._clock()
        rid = request_id if isinstance(request_id, str) and _REQUEST.match(request_id) else uuid.uuid4().hex
        try:
            decision = self._evaluate(purpose_id, state, questions, timeout_s, rid, media, limits, started)
        except Exception:  # noqa: BLE001 - contract: a call never raises
            decision = failure(UNAVAILABLE, "internal_error", request_id=rid)
        decision = replace(decision, request_id=rid, latency_ms=(self._clock() - started) * 1000)
        log.write(self.settings, self.app_id, purpose_id if isinstance(purpose_id, str) else "", decision)
        return decision

    def status(self) -> dict[str, Any]:
        """Which routes could answer right now. Keys and URLs are never included."""
        settings = self.settings
        base = self._gateway.base_url()
        gateway = {
            "enabled": settings.gateway_enabled and not settings.standalone_only,
            "registered": bool(self._gateway.token()),
            "reachable": self._gateway.reachable(base) if settings.gateway_enabled and not settings.standalone_only else False,
        }
        snapshot = self._ledger.snapshot()
        routes = {}
        for provider in self._providers:
            held, reason = self._ledger.hold_remaining(provider.name)
            routes[provider.name] = {
                "enabled": provider.enabled(settings),
                "key": (not provider.needs_key) or bool(provider.key(self._env)),
                "external": provider.external,
                "cooldown_seconds": round(held),
                "cooldown_reason": reason,
                "usage_today": snapshot.get("today", {}).get(provider.name, {}),
            }
        return {"app_id": self.app_id, "gateway": gateway, "routes": routes}

    # -- internals ------------------------------------------------------------------

    def _evaluate(
        self,
        purpose_id: Any,
        state: Any,
        questions: Any,
        timeout_s: Any,
        rid: str,
        media: Any,
        limits: Any,
        started: float,
    ) -> Decision:
        if not isinstance(purpose_id, str) or not _PURPOSE.match(purpose_id):
            return failure(INVALID, "purpose_id", request_id=rid)
        if type(timeout_s) not in (int, float) or isinstance(timeout_s, bool) or not 0 < timeout_s <= MAX_TIMEOUT_S:
            return failure(INVALID, "timeout_s", request_id=rid)
        if media:
            return failure(INVALID, "media_unsupported", request_id=rid)
        try:
            ceiling = state_question_limit(limits)
            state, questions = validate_request(state, questions, ceiling)
        except DecisionInvalid as exc:
            return failure(INVALID, exc.code, request_id=rid)
        replay = self._replay(purpose_id, rid)
        if replay is not None:
            return replay
        if self.settings.gateway_enabled and not self.settings.standalone_only:
            outcome = self._gateway.decide(
                purpose_id, rid, state, questions, float(timeout_s), {"state_question_bytes": ceiling}
            )
            if not isinstance(outcome, Absent):
                return self._remember(purpose_id, rid, outcome)
        deadline = started + float(timeout_s)
        return self._remember(purpose_id, rid, self._standalone(state, questions, rid, deadline))

    def _replay(self, purpose_id: str, rid: str) -> Decision | None:
        now = self._clock()
        with self._lock:
            entry = self._replays.get((purpose_id, rid))
            if entry is None or entry[0] < now:
                return None
            return replace(entry[1], replayed=True)

    def _remember(self, purpose_id: str, rid: str, decision: Decision) -> Decision:
        if decision.ok:
            with self._lock:
                self._replays[(purpose_id, rid)] = (self._clock() + _REPLAY_TTL, decision)
                while len(self._replays) > _REPLAY_MAX:
                    self._replays.popitem(last=False)
        return decision

    def _standalone(self, state: Any, questions: Mapping[str, Any], rid: str, deadline: float) -> Decision:
        settings = self.settings
        attempts: list[Attempt] = []
        categories: list[tuple[str, str]] = []
        external = settings.external_allowed
        reviewed = False
        eligible = [p for p in self._providers if self._eligible(p)]
        for provider in self._providers:
            remaining = deadline - self._clock()
            tick = self._clock()

            def record(outcome: str, category: str, status: int | None = None) -> None:
                attempts.append(Attempt(provider.name, outcome, (self._clock() - tick) * 1000, status))
                categories.append((outcome, category))

            if not provider.enabled(settings):
                record("skipped_disabled", UNAVAILABLE)
                continue
            if provider.external and not external:
                record("skipped_privacy", DENIED)
                continue
            key = provider.key(self._env) if provider.needs_key else ""
            if provider.needs_key and not key:
                record("skipped_no_key", UNAVAILABLE)
                continue
            if remaining <= 0.25:
                record("skipped_deadline", UNAVAILABLE)
                continue
            if provider.external and not reviewed:
                reviewed = True
                if contains_secret([state, questions], self._env):
                    external = False
                    record("skipped_privacy", DENIED)
                    continue
            held, reason = self._ledger.hold_remaining(provider.name)
            if held > 0:
                if reason == "not_running":
                    record("torchcast_not_running", UNAVAILABLE)
                else:
                    record("cooldown", {"quota_exhausted": QUOTA, "denied": DENIED}.get(reason, COOLDOWN))
                continue
            # Leave time for the routes behind this one: half the remainder, at least 3 s.
            behind = eligible[eligible.index(provider) + 1 :] if provider in eligible else []
            budget = remaining if not behind else max(min(remaining, 3.0), remaining * 0.5)
            estimate = max(1, (len(str((state, questions))) + 2) // 3)
            try:
                token, billing = self._ledger.begin(
                    provider.name, rid, self.app_id, estimate, self._policy(provider)
                )
            except QuotaDenied as exc:
                record(exc.code, exc.category)
                continue
            except Exception:  # noqa: BLE001 - metered providers fail closed without a ledger
                if provider.quota_kind != "none":
                    record("ledger_unavailable", QUOTA)
                    continue
                token, billing = 0, "none"
            try:
                result = provider.send(
                    Call(settings, key, state, questions, budget, rid, self.app_id, billing, self._env)
                )
            except ProviderError as exc:
                self._ledger.finish(provider.name, token, exc.outcome, retry_after=exc.retry_after, daily=exc.daily)
                record(exc.outcome, exc.category, exc.http_status)
                if exc.stop_external:
                    external = False
                continue
            except Exception:  # noqa: BLE001 - an adapter bug must not look like an answer
                self._ledger.finish(provider.name, token, "invalid_response")
                record("internal_error", UNAVAILABLE)
                continue
            spent = result.input_tokens + result.output_tokens
            self._ledger.finish(provider.name, token, OK, tokens=spent if spent > 0 else None)
            attempts.append(Attempt(provider.name, OK, (self._clock() - tick) * 1000, 200 if provider.external else None))
            return Decision(
                status=OK,
                answers=result.answers,
                model=result.model,
                route=provider.name,
                provider=provider.name,
                attempts=tuple(attempts),
                usage={"input_tokens": result.input_tokens, "output_tokens": result.output_tokens},
            )
        return self._failure(attempts, categories)

    def _eligible(self, provider: Provider) -> bool:
        if not provider.enabled(self.settings):
            return False
        if provider.needs_key and not provider.key(self._env):
            return False
        return not (provider.external and not self.settings.external_allowed)

    def _policy(self, provider: Provider) -> QuotaPolicy:
        s = self.settings
        if provider.quota_kind == "gemini":
            return QuotaPolicy("gemini", rpm=s.gemini_rpm_cap, tpm=s.gemini_tpm_cap, rpd=s.gemini_daily_request_cap)
        if provider.quota_kind == "openai":
            return QuotaPolicy(
                "openai",
                free_daily_tokens=s.openai_complimentary_daily_tokens,
                allow_paid=s.openai_allow_paid,
                paid_daily_request_cap=s.openai_paid_daily_request_cap,
            )
        return QuotaPolicy("none")

    @staticmethod
    def _failure(attempts: Iterable[Attempt], categories: list[tuple[str, str]]) -> Decision:
        """Pick the status from the routes that really failed; unconfigured ones do not dilute it."""
        rows = tuple(attempts)
        meaningful = [(o, c) for o, c in categories if o not in _BORING]
        if not meaningful:
            return Decision(status=UNAVAILABLE, reason_code="no_route", attempts=rows)
        kinds = {c for _, c in meaningful}
        status = next(iter(kinds)) if len(kinds) == 1 else UNAVAILABLE
        return Decision(status=status, reason_code=meaningful[0][0], attempts=rows)

    # -- context management ---------------------------------------------------------

    def close(self) -> None:
        return None

    def __enter__(self) -> "DecisionClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    async def __aenter__(self) -> "DecisionClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.close()
