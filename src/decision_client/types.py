"""Shared value types. Pure standard library, Python 3.10+, relative imports only."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

CONTRACT = 1

OK = "ok"
DENIED = "denied"
QUOTA = "quota"
COOLDOWN = "cooldown"
UNAVAILABLE = "unavailable"
INVALID = "invalid"
STATUSES = (OK, DENIED, QUOTA, COOLDOWN, UNAVAILABLE, INVALID)

ROUTES = ("41", "jev", "openai", "gemini", "torchcast")

JEV_MODEL = "jev-1.14.0"
OPENAI_MODEL = "gpt-6-luna"
GEMINI_MODEL = "gemini-decision-2"
TORCHCAST_MODEL = "torchcast-decision-4b-v1.3"

MAX_REQUEST_BYTES = 48_000
MAX_STATE_QUESTION_BYTES = 24_000
MAX_QUESTIONS = 32
MAX_RESPONSE_BYTES = 2_000_000
DEFAULT_TIMEOUT_S = 12.0
MAX_TIMEOUT_S = 30.0


class ProviderError(Exception):
    """A classified provider failure. Never carries a body, URL, key or raw message."""

    def __init__(
        self,
        outcome: str,
        category: str = UNAVAILABLE,
        *,
        http_status: int | None = None,
        retry_after: float = 0.0,
        daily: bool = False,
        stop_external: bool = False,
    ) -> None:
        super().__init__(outcome)
        self.outcome = outcome
        self.category = category
        self.http_status = http_status
        self.retry_after = retry_after
        self.daily = daily
        # A policy refusal must never be retried through another cloud provider.
        self.stop_external = stop_external


class DecisionInvalid(ValueError):
    """The request itself is malformed. Carries a stable code only."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Attempt:
    route: str
    outcome: str
    latency_ms: float = 0.0
    http_status: int | None = None

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "route": self.route,
            "outcome": self.outcome,
            "latency_ms": round(self.latency_ms, 1),
        }
        if self.http_status is not None:
            row["http_status"] = self.http_status
        return row


@dataclass(frozen=True)
class Decision:
    """The only value ``DecisionClient.evaluate`` returns. Failures are statuses."""

    status: str
    answers: Mapping[str, Any] = field(default_factory=dict, repr=False)
    model: str = ""
    route: str = ""
    provider: str = ""
    reason_code: str = ""
    attempts: tuple[Attempt, ...] = ()
    usage: Mapping[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    request_id: str = ""
    latency_ms: float = 0.0
    replayed: bool = False
    contract: int = CONTRACT

    @property
    def ok(self) -> bool:
        return self.status == OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract": self.contract,
            "status": self.status,
            "answers": dict(self.answers),
            "model": self.model,
            "route": self.route,
            "provider": self.provider,
            "reason_code": self.reason_code,
            "attempts": [a.to_dict() for a in self.attempts],
            "usage": dict(self.usage),
            "request_id": self.request_id,
            "latency_ms": round(self.latency_ms, 1),
            "replayed": self.replayed,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Decision":
        """Rebuild from a gateway/CLI envelope. Shape errors are the caller's to catch."""
        attempts = tuple(
            Attempt(
                route=str(a.get("route", "")),
                outcome=str(a.get("outcome", "")),
                latency_ms=float(a.get("latency_ms", 0.0) or 0.0),
                http_status=a.get("http_status") if type(a.get("http_status")) is int else None,
            )
            for a in (data.get("attempts") or ())
            if isinstance(a, Mapping)
        )
        usage = data.get("usage") if isinstance(data.get("usage"), Mapping) else {}
        return cls(
            status=str(data["status"]),
            answers=dict(data.get("answers") or {}),
            model=str(data.get("model") or ""),
            route=str(data.get("route") or ""),
            provider=str(data.get("provider") or ""),
            reason_code=str(data.get("reason_code") or ""),
            attempts=attempts,
            usage={
                "input_tokens": _count(usage.get("input_tokens")),
                "output_tokens": _count(usage.get("output_tokens")),
            },
            request_id=str(data.get("request_id") or ""),
            latency_ms=float(data.get("latency_ms", 0.0) or 0.0),
            replayed=data.get("replayed") is True,
            contract=int(data.get("contract", CONTRACT)),
        )


def _count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= 10_000_000 else 0


def failure(
    status: str,
    reason: str,
    *,
    request_id: str = "",
    attempts: tuple[Attempt, ...] = (),
    latency_ms: float = 0.0,
    route: str = "",
) -> Decision:
    return Decision(
        status=status,
        reason_code=reason,
        attempts=attempts,
        request_id=request_id,
        latency_ms=latency_ms,
        route=route,
    )
