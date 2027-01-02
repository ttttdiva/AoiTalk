"""Provider contract shared by the standalone chain."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..config import Settings
from ..http import HttpError, Response
from ..types import (
    DENIED,
    INVALID,
    MAX_RESPONSE_BYTES,
    UNAVAILABLE,
    ProviderError,
)


@dataclass(frozen=True)
class Call:
    settings: Settings
    key: str
    state: Any
    questions: Mapping[str, Any]
    timeout: float
    request_id: str
    app_id: str
    billing: str = "none"
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    model: str
    answers: dict[str, Any]
    input_tokens: int = 0
    output_tokens: int = 0


class Provider:
    name = ""
    external = True
    needs_key = True
    quota_kind = "none"

    def enabled(self, settings: Settings) -> bool:
        raise NotImplementedError

    def key(self, env: Mapping[str, str]) -> str:
        return ""

    def send(self, call: Call) -> Result:
        raise NotImplementedError


def http_failure(exc: HttpError) -> ProviderError:
    """Transport faults carry no body; classify by kind only."""
    if exc.kind == "timeout":
        return ProviderError("timeout", UNAVAILABLE)
    if exc.kind == "too_large":
        return ProviderError("invalid_response", INVALID)
    return ProviderError("transport_failed", UNAVAILABLE)


def parse_json(response: Response) -> Any:
    if len(response.body) > MAX_RESPONSE_BYTES:
        raise ProviderError("invalid_response", INVALID, http_status=response.status)
    try:
        return json.loads(response.body)
    except (ValueError, UnicodeError, RecursionError):
        raise ProviderError("invalid_response", INVALID, http_status=response.status) from None


def retry_after(response: Response) -> float:
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return 0.0
    if value.isdecimal():
        return min(float(int(value)), 3600.0)
    try:
        from email.utils import parsedate_to_datetime
        import time

        return min(max(0.0, parsedate_to_datetime(value).timestamp() - time.time()), 3600.0)
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def auth_failure(status: int) -> ProviderError | None:
    if status == 401:
        return ProviderError("http_401", DENIED, http_status=status)
    if status == 403:
        return ProviderError("http_403", DENIED, http_status=status)
    return None
