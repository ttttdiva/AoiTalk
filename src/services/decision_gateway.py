"""Authenticated loopback Decision gateway for registered local applications.

Other local applications of the same user ask 41 for closed-set decisions here
instead of each holding their own provider logic. 41 stays the authority: the existing
``DecisionRouter`` picks the provider, the outbound privacy gateway reviews the
payload, and the existing quota ledger meters Gemini. A registered
``app_id x purpose_id`` is required; a refusal is final and is never routed around.

Contract: ``engineering/decision_client.md``.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ..decision_client import config as client_config
from ..decision_client import log as client_log
from ..decision_client.questions import parse_answers, state_question_limit, validate_request
from ..decision_client.types import (
    CONTRACT,
    COOLDOWN,
    DENIED,
    INVALID,
    JEV_MODEL,
    MAX_STATE_QUESTION_BYTES,
    MAX_TIMEOUT_S,
    OK,
    QUOTA,
    UNAVAILABLE,
    Attempt,
    Decision,
    DecisionInvalid,
    failure,
)
from .decision_provider import GEMINI, TORCHCAST_MODEL
from .decision_router import DecisionRouter
from .jev_decision_service import JevError
from .torchcast_decision_runtime import torchcast_runtime

_log = logging.getLogger(__name__)
SERVICE = "aoitalk-decision-gateway"
_KEY = re.compile(r"[A-Za-z0-9_\-]{43}\Z")
_APP = re.compile(r"[A-Za-z0-9._\-]{1,64}\Z")
_PURPOSE = re.compile(r"[A-Za-z0-9._\-]{1,96}\Z")
_REQUEST = re.compile(r"[A-Za-z0-9_\-]{8,64}\Z")
_NAMES = {GEMINI: "gemini", "jev": "jev", TORCHCAST_MODEL: "torchcast"}
# Providers a registration may exclude, whether or not 41 can call them.
_EXCLUDABLE = frozenset({*_NAMES.values(), "openai", "d1"})
_KINDS = frozenset({"choice", "score", "noul"})
_REPLAY_TTL, _REPLAY_MAX = 600.0, 512

# Attempt outcome -> failure category. Anything unlisted is an outage.
_CATEGORY = {
    "skipped_privacy": DENIED, "http_400_blocked": DENIED, "blocked": DENIED, "refused": DENIED,
    "http_401": DENIED, "http_403": DENIED,
    "skipped_quota": QUOTA, "http_429": QUOTA, "quota_exhausted": QUOTA, "quota_insufficient": QUOTA,
    "ledger_unavailable": QUOTA,
    "skipped_cooldown": COOLDOWN, "cooldown": COOLDOWN,
}
# Routes that were simply not configured say nothing about an outage or a refusal.
_BORING = frozenset({"skipped_disabled", "skipped_no_key", "not_allowed", "not_running", "skipped_too_large"})


@dataclass(frozen=True)
class Purpose:
    kinds: frozenset = frozenset({"choice"})
    min_questions: int = 1
    max_questions: int = 32
    external_allowed: bool = True
    exclude_providers: frozenset = frozenset()
    # Public provider names ("jev" / "gemini" / "torchcast") in the order this
    # purpose wants them tried; empty keeps 41's own preference.
    provider_order: tuple = ()
    # Ask the next provider only when the first answers a weak "neither"
    # (probability or confidence below 0.85); every other answer stands.
    escalate_weak_neither: bool = False
    state_question_bytes: int = MAX_STATE_QUESTION_BYTES


# Built-in registrations. ``data/decision_gateway/registry.json`` may add more.
DEFAULT_REGISTRY: dict[str, dict[str, Purpose]] = {
    # edition:personal begin integrations
    # EventMonitor burns the monthly Jev credit first and keeps the stronger,
    # scarcer Gemini Decision 2 for a weak "neither" or a Jev outage; the
    # local model never answers it, so a cloud outage stays visible to the
    # app's own LLM fallback (owner direction, 2026-12-24).
    "event-monitor": {
        "event_announcement_preclassify": Purpose(
            provider_order=("jev", "gemini"),
            escalate_weak_neither=True,
            exclude_providers=frozenset({"torchcast"}),
        )
    },
    "event-autopin": {"catalog_post_candidate": Purpose()},
    # edition:personal end integrations
    "home-mcp-gateway": {
        "browser_candidate_select": Purpose(
            max_questions=1, exclude_providers=frozenset({"gemini"}), state_question_bytes=48_000
        )
    },
    # edition:personal begin voice
    "irodori-studio": {
        "speech_tag_director": Purpose(kinds=frozenset({"choice", "noul"}), state_question_bytes=48_000)
    },
    # edition:personal end voice
}


def _purpose(raw: Any) -> Purpose | None:
    if not isinstance(raw, Mapping):
        return None
    kinds = raw.get("types", ["choice"])
    exclude = raw.get("exclude_providers", [])
    order = raw.get("provider_order", [])
    escalate = raw.get("escalate_weak_neither", False)
    limits = raw.get("limits") if isinstance(raw.get("limits"), Mapping) else {}
    size = limits.get("state_question_bytes", MAX_STATE_QUESTION_BYTES)
    low, high = raw.get("min_questions", 1), raw.get("max_questions", 32)
    if (
        not isinstance(kinds, list) or not kinds or set(kinds) - _KINDS
        or not isinstance(exclude, list) or set(exclude) - _EXCLUDABLE
        or not isinstance(order, list) or set(order) - set(_NAMES.values())
        or len(order) != len(set(order))
        or type(size) is not int or not MAX_STATE_QUESTION_BYTES <= size <= 48_000
        or type(low) is not int or type(high) is not int or not 1 <= low <= high <= 32
        or type(raw.get("external_allowed", True)) is not bool
        or type(escalate) is not bool
    ):
        return None
    return Purpose(
        kinds=frozenset(kinds), min_questions=low, max_questions=high,
        external_allowed=raw.get("external_allowed", True),
        exclude_providers=frozenset(exclude), provider_order=tuple(order),
        escalate_weak_neither=escalate, state_question_bytes=size,
    )


def load_registry(path: Path | None) -> dict[str, dict[str, Purpose]]:
    """Defaults plus the operator's additions. A malformed entry is skipped, never widened."""
    registry = {app: dict(purposes) for app, purposes in DEFAULT_REGISTRY.items()}
    if path is None:
        return registry
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return registry
    apps = raw.get("apps") if isinstance(raw, Mapping) else None
    for app_id, entry in (apps.items() if isinstance(apps, Mapping) else ()):
        purposes = entry.get("purposes") if isinstance(entry, Mapping) else None
        if not isinstance(app_id, str) or not _APP.match(app_id) or not isinstance(purposes, Mapping):
            continue
        for purpose_id, spec in purposes.items():
            parsed = _purpose(spec)
            if isinstance(purpose_id, str) and _PURPOSE.match(purpose_id) and parsed is not None:
                registry.setdefault(app_id, {})[purpose_id] = parsed
    return registry


def registry_path() -> Path:
    from .agent_storage import data_root

    return data_root() / "decision_gateway" / "registry.json"


def provision(registry: Mapping[str, Any], *, base_url: str, directory: Path | None = None) -> None:
    """Create each registered application's key (never replaced) and publish the endpoint."""
    directory = directory or client_config.gateway_dir()
    clients = directory / "clients"
    clients.mkdir(parents=True, exist_ok=True)
    for app_id in registry:
        path = clients / f"{app_id}.key"
        if path.is_symlink():
            continue
        try:
            with path.open("x", encoding="ascii", newline="\n") as stream:
                stream.write(secrets.token_urlsafe(32) + "\n")
        except FileExistsError:
            pass
    body = {"contract": CONTRACT, "base_url": base_url, "boot_id": uuid.uuid4().hex, "pid": os.getpid()}
    temporary = directory / f"endpoint.json.{os.getpid()}.tmp"
    temporary.write_text(json.dumps(body), encoding="utf-8", newline="\n")
    os.replace(temporary, directory / "endpoint.json")


def app_for_token(header: str, registry: Mapping[str, Any], directory: Path | None = None) -> str:
    """The registered application whose key matches ``Authorization``; '' when none does."""
    clients = (directory or client_config.gateway_dir()) / "clients"
    try:
        supplied = header.encode("latin-1")
    except UnicodeError:
        return ""
    found = ""
    for app_id in registry:
        try:
            key = (clients / f"{app_id}.key").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            continue
        if _KEY.match(key) and hmac.compare_digest(supplied, ("Bearer " + key).encode("ascii")):
            found = app_id
    return found


def _weak_neither(answers: Mapping[str, Any]) -> bool:
    """A "neither" the answering provider itself is not sure about."""
    for answer in answers.values():
        if not isinstance(answer, Mapping) or answer.get("choice") != "neither":
            continue
        probabilities = answer.get("probabilities")
        probability = probabilities.get("neither") if isinstance(probabilities, Mapping) else None
        confidence = answer.get("confidence")
        if (
            type(probability) not in (int, float) or probability < 0.85
            or type(confidence) not in (int, float) or confidence < 0.85
        ):
            return True
    return False


def provider_order(
    exclude: frozenset, preferred: tuple = (), *, torchcast_status: str | None = None
) -> list[str]:
    """The purpose's preferred order, then 41's own, minus the purpose's exclusions.

    The local model joins only while it is running, wherever the preference
    puts it; providers the preference does not name keep 41's own order after it.
    """
    running = (torchcast_status or torchcast_runtime.status) == "running"
    by_name = {name: provider for provider, name in _NAMES.items()}
    order = [by_name[name] for name in preferred if name in by_name]
    for provider in (GEMINI, "jev", TORCHCAST_MODEL):
        if provider not in order:
            order.append(provider)
    if not running:
        order = [p for p in order if p != TORCHCAST_MODEL]
    return [p for p in order if _NAMES[p] not in exclude]


@dataclass
class _Entry:
    expires: float
    decision: Decision


@dataclass
class DecisionGateway:
    config: Any
    registry: dict[str, dict[str, Purpose]] = field(default_factory=lambda: load_registry(None))
    privacy_factory: Any = None
    router_factory: Any = DecisionRouter
    clock: Any = time.monotonic

    def __post_init__(self) -> None:
        self._replays: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
        self._inflight: dict[tuple[str, str], asyncio.Task] = {}
        self._settings = client_config.Settings.load(None, os.environ)

    # -- public ---------------------------------------------------------------------

    async def decide(self, app_id: str, body: Any) -> dict[str, Any]:
        started = self.clock()
        rid = body.get("request_id") if isinstance(body, Mapping) else None
        rid = rid if isinstance(rid, str) and _REQUEST.match(rid) else uuid.uuid4().hex
        purpose_id = body.get("purpose_id") if isinstance(body, Mapping) else ""
        try:
            decision = await self._decide(app_id, body, rid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the envelope never carries a raw error
            _log.warning("Decision gateway failure: %s", type(exc).__name__)
            decision = failure(UNAVAILABLE, "internal_error", request_id=rid)
        decision = Decision(
            status=decision.status, answers=decision.answers, model=decision.model, route="41",
            provider=decision.provider, reason_code=decision.reason_code, attempts=decision.attempts,
            usage=decision.usage, request_id=rid, latency_ms=(self.clock() - started) * 1000,
            replayed=decision.replayed,
        )
        client_log.write(self._settings, app_id, purpose_id if isinstance(purpose_id, str) else "", decision)
        return decision.to_dict()

    # -- internals ------------------------------------------------------------------

    async def _decide(self, app_id: str, body: Any, rid: str) -> Decision:
        if not isinstance(body, Mapping) or body.get("contract") != CONTRACT:
            return failure(INVALID, "contract", request_id=rid)
        if body.get("app_id") != app_id:
            return failure(DENIED, "app_mismatch", request_id=rid)
        purpose_id, timeout_s = body.get("purpose_id"), body.get("timeout_s", 12.0)
        if not isinstance(purpose_id, str) or not _PURPOSE.match(purpose_id):
            return failure(INVALID, "purpose_id", request_id=rid)
        purpose = self.registry.get(app_id, {}).get(purpose_id)
        if purpose is None:
            return failure(DENIED, "purpose_not_registered", request_id=rid)
        if type(timeout_s) not in (int, float) or not 0 < timeout_s <= MAX_TIMEOUT_S:
            return failure(INVALID, "timeout_s", request_id=rid)
        try:
            requested = state_question_limit(body.get("limits") or None)
            ceiling = min(max(requested, MAX_STATE_QUESTION_BYTES), purpose.state_question_bytes)
            state, questions = validate_request(body.get("state"), body.get("questions"), ceiling)
        except DecisionInvalid as exc:
            return failure(INVALID, exc.code, request_id=rid)
        if not purpose.min_questions <= len(questions) <= purpose.max_questions:
            return failure(DENIED, "question_count_not_allowed", request_id=rid)
        if any(q["type"] not in purpose.kinds for q in questions.values()):
            return failure(DENIED, "question_type_not_allowed", request_id=rid)
        key = (app_id, rid)
        entry = self._replays.get(key)
        if entry is not None and entry.expires > self.clock():
            d = entry.decision
            return Decision(**{**d.__dict__, "replayed": True})
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(
                self._route(app_id, purpose_id, purpose, rid, state, questions, float(timeout_s), ceiling)
            )
            self._inflight[key] = task
            task.add_done_callback(lambda _t, k=key: self._inflight.pop(k, None))
        # A retry with the same request_id joins the running call: one provider request, one charge.
        decision = await asyncio.shield(task)
        if decision.ok:
            self._replays[key] = _Entry(self.clock() + _REPLAY_TTL, decision)
            while len(self._replays) > _REPLAY_MAX:
                self._replays.popitem(last=False)
        return decision

    def _privacy(self, app_id: str):
        if self.privacy_factory is not None:
            return self.privacy_factory(app_id)
        from .outbound_privacy_service import OutboundPrivacyGateway

        return OutboundPrivacyGateway(self.config, session_id=f"decision-gateway:{app_id}")

    async def _route(
        self, app_id: str, purpose_id: str, purpose: Purpose, rid: str, state: Any,
        questions: dict[str, Any], timeout_s: float, ceiling: int,
    ) -> Decision:
        order = provider_order(purpose.exclude_providers, purpose.provider_order)
        if not order:
            return failure(UNAVAILABLE, "no_route", request_id=rid)
        privacy = self._privacy(app_id)
        per_provider = max(1.0, min(timeout_s, 12.0))
        # Escalation walks the order one provider at a time; otherwise the
        # router owns the whole sequence and its failure handling.
        steps = [[provider] for provider in order] if purpose.escalate_weak_neither else [order]
        weak: Decision | None = None
        attempts: tuple[Attempt, ...] = ()
        usage = {"input_tokens": 0, "output_tokens": 0}
        try:
            async with asyncio.timeout(timeout_s):
                for step in steps:
                    router = self.router_factory(
                        self.config, privacy, purpose="decision", order=step,
                        options={
                            "purpose": "decision", "model": JEV_MODEL,
                            "timeout_seconds": per_provider, "max_retries": 0,
                            "state_question_limit": ceiling,
                        },
                        stage_external=None if purpose.external_allowed else False,
                    )
                    try:
                        result = await router.evaluate(state, questions)
                    except JevError:
                        failed = self._failed(router, rid)
                        attempts += failed.attempts
                        if weak is not None:
                            break
                        if step is steps[-1]:
                            return Decision(
                                status=failed.status, reason_code=failed.reason_code,
                                attempts=attempts, request_id=rid,
                            )
                        continue
                    receipt = getattr(router, "receipt", None)
                    provider = _NAMES.get(getattr(receipt, "provider_used", ""), "")
                    attempts += self._attempts(receipt)
                    if not provider or provider in purpose.exclude_providers:
                        return failure(DENIED, "provider_excluded", request_id=rid)
                    try:
                        answers = parse_answers(
                            dict(result.answers), questions, require_confidence=False
                        )
                    except ValueError:
                        return failure(INVALID, "invalid_response", request_id=rid)
                    usage["input_tokens"] += int(result.input_tokens or 0)
                    usage["output_tokens"] += int(result.output_tokens or 0)
                    decision = Decision(
                        status=OK, answers=answers, model=str(result.model), route="41",
                        provider=provider, attempts=attempts, usage=dict(usage),
                        request_id=rid,
                    )
                    if step is steps[-1] or not _weak_neither(answers):
                        return decision
                    weak = decision
        except TimeoutError:
            if weak is None:
                return failure(UNAVAILABLE, "timeout", request_id=rid)
        assert weak is not None
        return Decision(
            status=weak.status, answers=weak.answers, model=weak.model, route=weak.route,
            provider=weak.provider, attempts=attempts, usage=dict(usage), request_id=rid,
        )

    @staticmethod
    def _attempts(receipt: Any) -> tuple[Attempt, ...]:
        rows = []
        for item in getattr(receipt, "attempts", ()) or ():
            status = item.get("http_status")
            rows.append(Attempt(
                _NAMES.get(item.get("provider"), "unknown"), str(item.get("outcome") or "invalid_response"),
                float(item.get("latency_ms") or 0.0), status if type(status) is int else None,
            ))
        return tuple(rows)

    def _failed(self, router: Any, rid: str) -> Decision:
        attempts = self._attempts(getattr(router, "receipt", None))
        meaningful = [a.outcome for a in attempts if a.outcome not in _BORING]
        if not meaningful:
            return Decision(status=UNAVAILABLE, reason_code="no_route", attempts=attempts, request_id=rid)
        kinds = {_CATEGORY.get(outcome, UNAVAILABLE) for outcome in meaningful}
        status = next(iter(kinds)) if len(kinds) == 1 else UNAVAILABLE
        return Decision(status=status, reason_code=meaningful[0], attempts=attempts, request_id=rid)
