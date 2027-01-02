"""Client for 41's authenticated loopback Decision gateway.

"Absent" (41 is not there: use the standalone chain) is only ever concluded
*before* a request is sent. Once 41 answered, or once a request left, the result
is authoritative and never routed around.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping

from . import http
from .config import DEFAULT_GATEWAY_URL, Settings
from .questions import parse_answers
from .types import (
    CONTRACT,
    DENIED,
    INVALID,
    STATUSES,
    UNAVAILABLE,
    Decision,
    failure,
)

HEALTH_PATH = "/api/decision-gateway/v1/health"
DECIDE_PATH = "/api/decision-gateway/v1/decide"
_KEY = re.compile(r"[A-Za-z0-9_\-]{43}\Z")
_BASE = re.compile(r"http://127\.0\.0\.1:\d{1,5}\Z")
_HEALTH_TTL = 15.0  # a healthy gateway is probed at most this often
_DOWN_TTL = 3.0  # a missing one is re-probed quickly so recovery is noticed
_ID = re.compile(r"[A-Za-z0-9._\-]{1,64}\Z")


@dataclass(frozen=True)
class Absent:
    """41 cannot serve this call and nothing was sent."""

    reason: str


class GatewayClient:
    def __init__(self, settings: Settings, app_id: str, *, clock=time.monotonic) -> None:
        self.settings = settings
        self.app_id = app_id
        self._clock = clock
        self._lock = threading.Lock()
        self._health: tuple[float, bool] | None = None

    # -- discovery ----------------------------------------------------------------

    def base_url(self) -> str:
        if self.settings.gateway_url:
            return self.settings.gateway_url
        try:
            endpoint = json.loads((self.settings.gateway_dir / "endpoint.json").read_text(encoding="utf-8"))
            url = endpoint.get("base_url") if isinstance(endpoint, dict) else None
            if isinstance(url, str) and _BASE.match(url.rstrip("/")):
                return url.rstrip("/")
        except (OSError, ValueError):
            pass
        return DEFAULT_GATEWAY_URL

    def token(self) -> str:
        path = (
            Path(self.settings.token_file)
            if self.settings.token_file
            else self.settings.gateway_dir / "clients" / f"{self.app_id}.key"
        )
        try:
            value = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return ""
        return value if _KEY.match(value) else ""

    def reachable(self, base: str) -> bool:
        """``/health`` of a real gateway, cached briefly so a downed 41 costs one probe."""
        now = self._clock()
        with self._lock:
            cached = self._health
            if cached is not None and now - cached[0] < (_HEALTH_TTL if cached[1] else _DOWN_TTL):
                return cached[1]
        ok = False
        try:
            response = http.request(
                "GET", base + HEALTH_PATH, timeout=self.settings.connect_timeout_s * 2,
                connect_timeout=self.settings.connect_timeout_s, max_bytes=4096,
            )
            data = json.loads(response.body) if response.status == 200 else None
            ok = isinstance(data, dict) and data.get("service") == "aoitalk-decision-gateway" and data.get("contract") == CONTRACT
        except (http.HttpError, ValueError):
            ok = False
        with self._lock:
            self._health = (now, ok)
        return ok

    def forget_health(self) -> None:
        with self._lock:
            self._health = None

    # -- call ---------------------------------------------------------------------

    def decide(
        self,
        purpose_id: str,
        request_id: str,
        state: Any,
        questions: Mapping[str, Any],
        timeout_s: float,
        limits: Mapping[str, int] | None = None,
    ) -> Decision | Absent:
        if not self.settings.gateway_enabled:
            return Absent("gateway_disabled")
        token = self.token()
        if not token:
            return Absent("not_registered")
        base = self.base_url()
        if not self.reachable(base):
            return Absent("gateway_unreachable")
        body = json.dumps(
            {
                "contract": CONTRACT,
                "app_id": self.app_id,
                "purpose_id": purpose_id,
                "request_id": request_id,
                "state": state,
                "questions": questions,
                "timeout_s": timeout_s,
                "limits": dict(limits or {}),
            },
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        started = self._clock()
        try:
            response = http.request(
                "POST",
                base + DECIDE_PATH,
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                body=body,
                timeout=timeout_s + 3.0,
                connect_timeout=self.settings.connect_timeout_s,
                max_bytes=4_000_000,
            )
        except http.HttpError as exc:
            if exc.phase == "connect":
                self.forget_health()
                return Absent("gateway_unreachable")
            # The request may have been processed (and metered) already.
            reason = "gateway_timeout" if exc.kind == "timeout" else "gateway_connection_lost"
            return self._lost(reason, request_id, started)
        try:
            data = json.loads(response.body)
        except (ValueError, RecursionError):
            data = None
        enveloped = isinstance(data, dict) and data.get("contract") == CONTRACT and data.get("status") in STATUSES
        if response.status in (401, 403):
            reason = "gateway_auth_failed" if response.status == 401 else "gateway_forbidden"
            if isinstance(data, dict) and isinstance(data.get("reason_code"), str) and _ID.match(data["reason_code"]):
                reason = data["reason_code"]
            return failure(DENIED, reason, request_id=request_id, route="41", latency_ms=self._ms(started))
        if not enveloped:
            if response.status in (404, 502, 503, 504):
                # A proxy or an older 41 without the gateway: nothing reached the decision layer.
                self.forget_health()
                return Absent("gateway_unavailable")
            return self._lost("gateway_invalid_response", request_id, started, status=INVALID)
        return self._decision(data, request_id, started, questions)

    def _lost(self, reason: str, request_id: str, started: float, *, status: str = UNAVAILABLE) -> Decision:
        return failure(status, reason, request_id=request_id, route="41", latency_ms=self._ms(started))

    def _ms(self, started: float) -> float:
        return (self._clock() - started) * 1000

    def _decision(
        self, data: dict[str, Any], request_id: str, started: float, questions: Mapping[str, Any]
    ) -> Decision:
        try:
            decision = Decision.from_dict(data)
        except (KeyError, TypeError, ValueError):
            return self._lost("gateway_invalid_response", request_id, started, status=INVALID)
        if decision.ok:
            # Never trust the shape of an answer set blindly, even from 41.
            try:
                answers = parse_answers(dict(decision.answers), questions, require_confidence=False)
            except ValueError:
                return self._lost("gateway_invalid_response", request_id, started, status=INVALID)
            return replace(
                decision, answers=answers, route="41", request_id=request_id, latency_ms=self._ms(started)
            )
        return Decision(
            status=decision.status,
            reason_code=decision.reason_code or "gateway_" + decision.status,
            attempts=decision.attempts,
            request_id=request_id,
            route="41",
            provider=decision.provider,
            latency_ms=self._ms(started),
            replayed=decision.replayed,
        )
