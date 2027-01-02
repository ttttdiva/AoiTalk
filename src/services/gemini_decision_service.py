"""Gemini Decisions API. Only the dedicated decision credential may authenticate."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from functools import partial
from typing import Any

import httpx

from .decision_quota import DecisionQuotaLedger, QuotaDenied
from .jev_decision_service import JevDecision, JevError, _probability, parse_decision
from .outbound_privacy_service import EgressDescriptor, OutboundPrivacyGateway

GEMINI_DECISION_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
GEMINI_DECISION_MODEL = "gemini-decision-2"
MAX_REQUEST_BYTES = 400_000
MAX_RESPONSE_BYTES = 2_000_000
MAX_INPUT_TOKENS = 262_144
MAX_QUESTIONS = 1000
_KEY = "GEMINI_DECISION_API_KEY"
_BLOCKS = ("safety", "other", "blocklist", "prohibited_content", "image_safety")
_STATUSES = (
    "RESOURCE_EXHAUSTED",
    "PERMISSION_DENIED",
    "UNAUTHENTICATED",
    "INVALID_ARGUMENT",
    "FAILED_PRECONDITION",
    "INTERNAL",
    "UNAVAILABLE",
    "DEADLINE_EXCEEDED",
)


class GeminiDecisionError(JevError):
    def __init__(
        self,
        code,
        *,
        http_status=None,
        google_status=None,
        block_reason=None,
        retry_after=0.0,
        daily=False,
    ):
        self.outcome = code
        self.http_status = http_status
        self.google_status = google_status if google_status in _STATUSES else None
        self.block_reason = None
        self.daily = daily
        if code == "http_400_blocked":
            self.block_reason = block_reason if block_reason in _BLOCKS else "other"
            code = f"gemini_decision_blocked:{self.block_reason}"
        super().__init__(code, retry_after=retry_after)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def contains_secret(payload: Any) -> bool:
    # Skip unrelated Google credentials even during the environmental secret scan.
    try:
        text = _json(payload)
    except (ValueError, TypeError, RecursionError):
        return True
    for name in os.environ:
        if not re.search("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", name, re.I):
            continue
        if name != _KEY and re.search("GOOGLE|GEMINI|PROMO", name, re.I):
            continue
        value = os.environ.get(name, "").strip()
        if value and (name == _KEY or len(value) >= 8):
            if value in text or _json(value)[1:-1] in text:
                return True
    return False


def _text(value):
    if isinstance(value, str) and value:
        return value
    if isinstance(value, (dict, list)):
        return _json(value)
    raise ValueError


def _question(q):
    kind = q["type"]
    criteria = q.get("criteria")
    if kind == "noul":
        criteria = criteria if criteria is not None else {}
        if not isinstance(criteria, dict) or set(criteria) - {"true", "false"}:
            raise ValueError
        rubric = {f"{k}_description": _text(v) for k, v in criteria.items()}
    elif kind == "choice" and isinstance(criteria, dict) and 2 <= len(criteria) <= 255:
        if any(not isinstance(k, str) or not 1 <= len(k) <= 128 for k in criteria):
            raise ValueError
        rubric = {k: _text(k if v is None else v) for k, v in criteria.items()}
    elif kind == "score" and isinstance(criteria, list) and 2 <= len(criteria) <= 255:
        rubric = [_text(v) for v in criteria]
    else:
        raise ValueError
    converted = {"type": kind, "instructions": _text(q["instructions"])}
    if rubric:
        converted["criteria"] = rubric
    return converted


def build_payload(state, questions, media=None):
    if not isinstance(questions, dict) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ValueError
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", k) for k in questions):
        raise ValueError
    block = {"type": "text", "text": _text(state)}
    content = state if isinstance(state, str) else block
    if media:
        for item in media:
            if item["type"] not in ("image", "audio", "video", "document"):
                raise ValueError
            if bool(item.get("data")) == bool(item.get("uri")):
                raise ValueError
            if (
                item["type"] in ("video", "document")
                and item.get("resolution") == "ultra_high"
            ):
                raise ValueError
        content = [block, *media]
    return {
        "model": GEMINI_DECISION_MODEL,
        "input": content,
        "questions": {k: _question(q) for k, q in questions.items()},
    }


def _retry_delay(value):
    if not value:
        return 0.0
    try:
        return (
            float(int(value))
            if value.isdecimal()
            else max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        )
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def _check_status(data, status, retry):
    feedback = data.get("prompt_feedback")
    reason = feedback.get("block_reason") if isinstance(feedback, dict) else None
    error = data.get("error")
    if not reason and status == 200 and error is None:
        return
    error = error if isinstance(error, dict) else {}
    google = error.get("status")
    detail = _json(error).lower()
    if reason or (
        status == 400
        and re.search(r"safety|blocked|prohibited.content|blocklist", detail)
    ):
        code = "http_400_blocked"
        reason = reason or "safety"
    elif status == 401 or google == "UNAUTHENTICATED":
        code = "http_401"
    elif (
        status == 403
        or google == "PERMISSION_DENIED"
        or re.search(r"api.key.invalid|api key not valid|api.key.expired", detail)
    ):
        code = "http_403"
    elif status == 429 or google == "RESOURCE_EXHAUSTED":
        code = "http_429"
    elif status == 400:
        code = "http_400_invalid"
    else:
        code = "http_5xx" if status >= 500 else "invalid_response"
    raise GeminiDecisionError(
        code,
        http_status=status,
        google_status=google,
        block_reason=reason,
        retry_after=_retry_delay(retry),
        daily=bool(re.search(r"per.?day|daily|rpd\b", detail)),
    )


def parse_gemini_decision(data, questions) -> JevDecision:
    """Reuse the closed-space validator, retaining the supplied confidence unchanged."""
    try:
        _check_status(data, 200, None)
        usage = data.get("usage", {})
        for answer in data["answers"].values():
            _probability(answer["confidence"])
        return parse_decision(
            {
                "answers": data["answers"],
                "model": GEMINI_DECISION_MODEL,
                "usage": {
                    "input_tokens": usage.get("total_input_tokens", 0),
                    "output_tokens": usage.get("total_output_tokens", 0),
                },
            },
            questions,
            expected_model=GEMINI_DECISION_MODEL,
        )
    except GeminiDecisionError:
        raise
    except (AttributeError, TypeError, KeyError, ValueError, JevError):
        raise GeminiDecisionError("invalid_response", http_status=200) from None


class GeminiDecisionService:
    provider = model = GEMINI_DECISION_MODEL

    def __init__(
        self,
        gateway: OutboundPrivacyGateway,
        *,
        purpose,
        transport=None,
        ledger=None,
    ):
        self.gateway = gateway
        self.purpose = purpose
        self.transport = transport
        self.ledger = ledger if ledger is not None else DecisionQuotaLedger()
        self.timeout = 12 if purpose == "decision" else 5

    @asynccontextmanager
    async def session(self):
        yield self

    async def _request(self, key, body):
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        async with httpx.AsyncClient(
            transport=self.transport, timeout=self.timeout, trust_env=False
        ) as client:
            async with client.stream(
                "POST", GEMINI_DECISION_ENDPOINT, content=body, headers=headers
            ) as res:
                raw = bytearray()
                async for chunk in res.aiter_bytes():
                    if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise GeminiDecisionError(
                            "invalid_response", http_status=res.status_code
                        )
                    raw.extend(chunk)
                try:
                    data = json.loads(raw)
                except (ValueError, RecursionError):
                    data = None
                if not isinstance(data, dict):
                    data = {}
                _check_status(data, res.status_code, res.headers.get("Retry-After"))
                return data

    async def _send(self, final, *, shape):
        key = os.environ.get(_KEY, "").strip()
        if not key:
            raise GeminiDecisionError("skipped_no_key")
        if (
            set(final) != {"model", "input", "questions"}
            or final["model"] != self.model
            or hashlib.sha256(_json(final["questions"]).encode()).hexdigest() != shape
            or contains_secret(final)
        ):
            raise GeminiDecisionError("skipped_privacy")
        body = _json(final).encode()
        estimate = (len(body) + 2) // 3
        if len(body) > MAX_REQUEST_BYTES or estimate > MAX_INPUT_TOKENS:
            raise GeminiDecisionError("skipped_too_large")
        try:
            # Compare structure independently of redacted text or changing descriptions.
            schema = sorted(
                (qid, q["type"], len(q.get("criteria", {})))
                for qid, q in final["questions"].items()
            )
            token = await asyncio.to_thread(
                self.ledger.reserve, key, self.purpose, _json(schema), estimate
            )
        except QuotaDenied as exc:
            raise GeminiDecisionError(exc.code) from None
        except Exception:
            raise GeminiDecisionError("skipped_quota") from None
        count = None
        try:
            async with asyncio.timeout(self.timeout):
                raw = await self._request(key, body)
            usage = raw.get("usage")
            if isinstance(usage, dict):
                value = usage.get("total_input_tokens")
                if type(value) is int and 0 <= value <= 10_000_000:
                    count = value
            decision = parse_gemini_decision(raw, final["questions"])
        except GeminiDecisionError as exc:
            failure = exc
        except (TimeoutError, httpx.TimeoutException):
            failure = GeminiDecisionError("timeout")
        except Exception:
            failure = GeminiDecisionError("invalid_response")
        else:
            await asyncio.to_thread(self.ledger.finish, token, "ok", count)
            return decision
        await asyncio.to_thread(
            self.ledger.finish,
            token,
            failure.outcome,
            count,
            retry_after=failure.retry_after,
            daily=failure.daily,
        )
        raise failure

    async def evaluate(self, state, questions, *, media=None) -> JevDecision:
        key = os.environ.get(_KEY, "").strip()
        if not key:
            raise GeminiDecisionError("skipped_no_key")
        try:
            if contains_secret([state, questions, media]):
                raise GeminiDecisionError("skipped_privacy")
            payload = build_payload(state, questions, media)
            shape = hashlib.sha256(_json(payload["questions"]).encode()).hexdigest()
        except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
            raise GeminiDecisionError("skipped_too_large") from None

        descriptor = EgressDescriptor(
            action="gemini_decision",
            tool=self.purpose,
            transport="https.post",
            destination=GEMINI_DECISION_ENDPOINT,
            provider="gemini_decision",
            model=self.model,
        )
        try:
            return await self.gateway.execute(
                payload,
                provider=descriptor.provider,
                descriptor=descriptor,
                sender=partial(self._send, shape=shape),
                base_url="https://generativelanguage.googleapis.com",
                source_kind=self.purpose,
                model=self.model,
            )
        except GeminiDecisionError:
            raise
        except Exception:
            raise GeminiDecisionError("skipped_privacy") from None
