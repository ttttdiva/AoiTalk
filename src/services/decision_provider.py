"""The application's decision backend: free Gemini first, then the monthly Jev credit."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .torchcast_decision_runtime import TORCHCAST_MODEL
from .jev_decision_service import (
    MAX_REQUEST_BYTES,
    MAX_STATE_QUESTION_BYTES,
    JevDecision,
    JevDecisionService,
    JevError,
    _encoded,
    parse_decision,
    validate_questions,
)

GEMINI = "gemini-decision-2"
DECISION_ROUTER_CONFIG_KEY = "decision_router"
DecisionProvider = Literal["gemini-decision-2", "jev", "torchcast-decision-4b-v1.3"]


@dataclass(frozen=True)
class DecisionProviderSpec:
    id: str
    label: str
    kind: Literal["cloud", "local"]
    default_enabled: bool
    cost_label: str


LOCAL_DECISION_PROVIDERS: tuple[DecisionProviderSpec, ...] = (
    DecisionProviderSpec(
        id=TORCHCAST_MODEL,
        label="Torchcast Decision 4B v1.3.1",
        kind="local",
        default_enabled=False,
        cost_label="ローカル実行",
    ),
)

REGISTERED_DECISION_PROVIDERS: tuple[DecisionProviderSpec, ...] = (
    DecisionProviderSpec(
        id=GEMINI,
        label="Gemini Decision 2",
        kind="cloud",
        default_enabled=True,
        cost_label="無料枠",
    ),
    DecisionProviderSpec(
        id="jev",
        label="Jev",
        kind="cloud",
        default_enabled=True,
        cost_label="月次クレジット",
    ),
    *LOCAL_DECISION_PROVIDERS,
)


def registered_decision_providers() -> tuple[DecisionProviderSpec, ...]:
    """Return real, registered decision providers in default fallback order."""
    return REGISTERED_DECISION_PROVIDERS


def is_local_decision_provider(provider: str) -> bool:
    return any(spec.id == provider and spec.kind == "local" for spec in REGISTERED_DECISION_PROVIDERS)


def default_decision_router_config() -> list[dict[str, Any]]:
    return [
        {"id": spec.id, "enabled": spec.default_enabled}
        for spec in registered_decision_providers()
    ]


def _read_config_section(config: Any, key: str) -> Any:
    if config is None:
        return None
    if isinstance(config, Mapping):
        return config.get(key)
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key)
        except Exception:
            return None
    mapping = getattr(config, "config", None)
    if isinstance(mapping, Mapping):
        return mapping.get(key)
    return None


def normalize_decision_router_config(raw: Any, *, strict: bool = False) -> list[dict[str, Any]]:
    """Normalize persisted or submitted provider list against registered providers."""
    specs = {spec.id: spec for spec in registered_decision_providers()}
    entries: Any = raw.get("providers") if isinstance(raw, Mapping) else raw
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, Mapping):
                if strict:
                    raise ValueError("providers entries must be objects")
                continue
            pid = item.get("id")
            if not isinstance(pid, str) or pid not in specs:
                if strict:
                    raise ValueError(f"unknown_decision_provider:{pid}")
                continue
            if pid in seen:
                if strict:
                    raise ValueError(f"duplicate_decision_provider:{pid}")
                continue
            enabled_raw = item.get("enabled")
            if strict and type(enabled_raw) is not bool:
                raise ValueError(f"invalid_enabled_flag:{pid}")
            enabled = enabled_raw if isinstance(enabled_raw, bool) else specs[pid].default_enabled
            seen.add(pid)
            result.append({"id": pid, "enabled": enabled})
    elif strict and entries is not None:
        raise ValueError("providers must be a list")

    for spec in registered_decision_providers():
        if spec.id not in seen:
            result.append({"id": spec.id, "enabled": spec.default_enabled})
    return result


def effective_decision_order(
    config: Any,
    *,
    default_order: tuple[str, ...] = (GEMINI, "jev"),
) -> list[str]:
    """Return enabled provider IDs in configured order, or default_order if unset."""
    raw = _read_config_section(config, DECISION_ROUTER_CONFIG_KEY)
    if not isinstance(raw, Mapping) or not isinstance(raw.get("providers"), list):
        return list(default_order)
    normalized = normalize_decision_router_config(raw)
    return [item["id"] for item in normalized if item["enabled"]]


def provider_prefix(provider: str) -> str:
    return {GEMINI: "gemini_decision", TORCHCAST_MODEL: "torchcast"}.get(provider, "jev")


def evaluator_provider(evaluator: Any) -> DecisionProvider:
    value = getattr(evaluator, "provider", None)
    return value if value in (TORCHCAST_MODEL, GEMINI) else "jev"


def result_provider(result: JevDecision, fallback: str) -> str:
    model = getattr(result, "model", None)
    if model in (TORCHCAST_MODEL, GEMINI):
        return model
    return "jev" if isinstance(model, str) and model.startswith("jev-") else fallback


class LocalDecisionService:
    """One request to the local Torchcast runtime that other applications share."""

    provider = model = TORCHCAST_MODEL

    def __init__(self, config: Any, *, timeout_seconds: float = 12.0,
                 state_question_limit: int = MAX_STATE_QUESTION_BYTES) -> None:
        self.config = config
        self.state_question_limit = min(max(state_question_limit, MAX_STATE_QUESTION_BYTES), MAX_REQUEST_BYTES)
        self._prefix = provider_prefix(self.provider)
        self.timeout_seconds = timeout_seconds

    async def evaluate(self, runtime: Any, state: Any, questions: dict[str, Any]) -> JevDecision:
        if not isinstance(state, (str, dict, list)):
            raise JevError(f"{self._prefix}_invalid_request")
        if any(
            isinstance(question, dict)
            and (question.get("type") not in ("choice", "score", "noul") or "multiple" in question)
            for question in (questions.values() if isinstance(questions, dict) else ())
        ):
            raise JevError(f"{self._prefix}_unsupported_question")
        try:
            validate_questions(questions)
            payload = _encoded({"model": self.model, "state": state, "questions": questions})
            state_bytes = len(_encoded(state))
            if len(payload) > MAX_REQUEST_BYTES or any(
                state_bytes + len(_encoded(question)) > self.state_question_limit
                for question in questions.values()
            ):
                raise JevError(f"{self._prefix}_request_too_large")
        except JevError as exc:
            raise JevError(exc.code.replace("jev_", f"{self._prefix}_", 1)) from None
        secret = os.environ.get("JEV_API_KEY", "").strip()
        if secret and secret.encode("utf-8") in payload:
            raise JevError(f"{self._prefix}_credential_in_payload")
        data = await runtime.evaluate(self.config, payload, timeout=self.timeout_seconds)
        try:
            decision = parse_decision(data, json.loads(payload)["questions"], expected_model=self.model)
        except JevError:
            raise JevError(f"{self._prefix}_invalid_response") from None
        return decision


def selected_decision_service(
    config: Any,
    gateway: Any,
    *,
    jev_factory: Callable[..., JevDecisionService] = JevDecisionService,
    **kwargs: Any,
) -> Any:
    from .decision_router import DecisionRouter

    stage_external = kwargs.pop("external_allowed", None)
    purpose = kwargs.pop("decision_purpose", None) or kwargs.get("purpose", "browser")
    return DecisionRouter(config, gateway, jev_factory=jev_factory, purpose=purpose,
                          options=kwargs, stage_external=stage_external)
