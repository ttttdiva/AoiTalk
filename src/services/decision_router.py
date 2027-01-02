"""Purpose-aware closed-set routing: free Gemini first, then the monthly Jev credit."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from time import perf_counter

from .decision_provider import (
    GEMINI,
    LocalDecisionService,
    effective_decision_order,
    is_local_decision_provider,
    registered_decision_providers,
)
from .decision_receipt_service import (
    _code,
    create_decision_receipt,
    finalize_decision_receipt,
)
from .gemini_decision_service import (
    GeminiDecisionError,
    GeminiDecisionService,
    contains_secret,
)
from .jev_decision_service import JevDecisionService, JevError
from .outbound_privacy_service import PrivacyError, current_effective_privacy_mode
from .torchcast_decision_runtime import TORCHCAST_MODEL, torchcast_runtime

ALIASES = {
    "chat_intent": "intent",
    "search": "search_rank",
    "browser": "browser_scope",
}
#: Purposes that differ from the usual Gemini, then Jev.
ORDERS = {
    "search_rank": (GEMINI,),
    "browser_scope": ("jev",),
}
#: Confidence recorded with the receipt of each purpose.
MIN_CONFIDENCE = {"verification": 0.85, "routing": 0.65, "tool_pack": 0.70}


def _confidence(answer):
    # Legacy noul responses do not require confidence. Never copy arbitrary
    # response fields from those answers into a receipt.
    value = answer.get("confidence")
    return float(value) if type(value) in (int, float) and 0 <= value <= 1 else None


class DecisionRouter:
    def __init__(
        self,
        config,
        gateway,
        *,
        purpose,
        options=None,
        jev_factory=JevDecisionService,
        gemini_factory=GeminiDecisionService,
        stage_external=None,
        order=None,
    ):
        # ``order`` is an explicit, already authorised provider sequence (the
        # application gateway). It never changes the order of 41's own purposes.
        self.explicit_order = tuple(order) if order is not None else None
        self.config, self.gateway = config, gateway
        self.purpose = ALIASES.get(purpose, purpose)
        self.options = options if options is not None else {"purpose": purpose}
        self.jev_factory, self.gemini_factory = jev_factory, gemini_factory
        self.stage_external = stage_external
        self.provider = self.model = next(iter(self.order()), GEMINI)
        self.min_confidence = MIN_CONFIDENCE.get(self.purpose)
        #: The last Jev call and its error, for callers that report why no answer came.
        self.jev_service = self.jev_error = None

    def order(self):
        registered = {spec.id for spec in registered_decision_providers()}
        if self.explicit_order is not None:
            return [
                p for p in dict.fromkeys(self.explicit_order)
                if p in registered
            ]
        if self.purpose in ORDERS:
            return list(ORDERS[self.purpose])
        return effective_decision_order(self.config, default_order=(GEMINI, "jev"))

    @asynccontextmanager
    async def session(self):
        yield self

    def _local_runtime(self, provider):
        runtimes = {TORCHCAST_MODEL: torchcast_runtime}
        return runtimes[provider]

    async def _call(self, provider, state, questions):
        if provider == GEMINI:
            service = self.gemini_factory(self.gateway, purpose=self.purpose)
            return await service.evaluate(state, questions)
        if provider == "jev":
            self.jev_service = self.jev_factory(self.gateway, **self.options)
            return await self.jev_service.evaluate(state, questions)
        service = LocalDecisionService(
            self.config,
            timeout_seconds=self.options.get("timeout_seconds", 12),
            **(
                {"state_question_limit": self.options["state_question_limit"]}
                if "state_question_limit" in self.options
                else {}
            ),
        )
        return await service.evaluate(self._local_runtime(provider), state, questions)

    async def evaluate(self, state, questions):
        start = perf_counter()
        external = (
            self.stage_external is not False
            and current_effective_privacy_mode(self.config) != "local_only"
            and not contains_secret([state, questions, None])
        )
        attempts, result, used = [], None, ""
        for provider in self.order():
            tick = perf_counter()
            attempt = {"provider": provider}
            attempts.append(attempt)
            if not is_local_decision_provider(provider) and not external:
                attempt["outcome"] = "skipped_privacy"
                continue
            if provider != GEMINI and len(questions) > 32:
                attempt["outcome"] = "skipped_too_large"
                continue
            try:
                answer = await self._call(provider, state, questions)
                attempt.update(
                    outcome="ok",
                    model=_code(answer.model),
                    input_tokens=answer.input_tokens,
                    confidence=[
                        _confidence(answer.answers[k])
                        for k in questions
                        if k in answer.answers
                    ],
                )
                if provider == GEMINI:
                    attempt["http_status"] = 200
                result, used = answer, provider
                break
            except PrivacyError:
                external = False
                attempt["outcome"] = "skipped_privacy"
            except GeminiDecisionError as exc:
                attempt.update(
                    outcome=exc.outcome,
                    http_status=exc.http_status,
                    google_status=exc.google_status,
                    block_reason=exc.block_reason,
                )
                if exc.outcome in ("skipped_privacy", "http_400_blocked"):
                    external = False
            except JevError as exc:
                if provider == "jev":
                    self.jev_error = exc
                if exc.code in (
                    "jev_credential_in_payload",
                    "jev_egress_binding_changed",
                ):
                    external = False
                attempt["outcome"] = {
                    "jev_credential_missing": "skipped_no_key",
                    "jev_timeout": "timeout",
                    "jev_rate_limited": "http_429",
                    "jev_request_too_large": "skipped_too_large",
                    "jev_state_too_large": "skipped_too_large",
                    "jev_metered_billing_disabled": "not_allowed",
                    "jev_credential_invalid": "http_401",
                    "jev_access_denied": "http_403",
                    "jev_overloaded": "http_529",
                    "jev_transport_failed": "transport_failed",
                    "torchcast_not_running": "not_running",
                    "torchcast_timeout": "timeout",
                }.get(exc.code, "invalid_response")
            except Exception:
                attempt["outcome"] = "invalid_response"
            finally:
                attempt["latency_ms"] = round((perf_counter() - tick) * 1000, 2)
        receipt = create_decision_receipt(
            decision_kind=self.purpose,
            state=state,
            candidate_ids=(),
            candidate_snapshot=questions,
            shadow_mode=False,
            latency_ms=(perf_counter() - start) * 1000,
        )
        receipt = replace(
            receipt,
            purpose=receipt.decision_kind,
            provider_used=used,
            provider_tried=tuple(a["provider"] for a in attempts),
            attempts=tuple(attempts),
            model=_code(result.model) if result else "",
            mode="active",
            question_count=len(questions),
            min_confidence=self.min_confidence,
        )
        self.receipt = finalize_decision_receipt(
            receipt,
            agreement=None,
            outcome="ok" if result else "unavailable",
            host_action="returned" if result else "abstain",
        )
        if result:
            return result
        # Blocked: the privacy rules refused a provider and nothing was sent to any other one.
        outcomes = [a["outcome"] for a in attempts]
        blocked = "skipped_privacy" in outcomes and all(o.startswith("skipped_") for o in outcomes)
        raise JevError("decision_privacy_blocked" if blocked else "decision_unavailable")
