"""Gemini Decision v2. Only the dedicated decision credential may authenticate.

Mirrors the wire handling of 41's ``gemini_decision_service`` (a parity test pins them).
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .. import http
from ..config import Settings, read_key
from ..egress import DEDICATED_GEMINI
from ..questions import parse_answers
from ..types import DENIED, GEMINI_MODEL, INVALID, QUOTA, UNAVAILABLE, ProviderError
from .base import Call, Provider, Result, http_failure, parse_json, retry_after

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
_BLOCKS = ("safety", "other", "blocklist", "prohibited_content", "image_safety")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _text(value: Any) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, (dict, list)):
        return _json(value)
    raise ValueError("text")


def _question(question: Mapping[str, Any]) -> dict[str, Any]:
    kind = question["type"]
    criteria = question.get("criteria")
    if kind == "noul":
        criteria = criteria if criteria is not None else {}
        rubric: Any = {f"{k}_description": _text(v) for k, v in criteria.items()}
    elif kind == "choice":
        rubric = {k: _text(k if v is None else v) for k, v in criteria.items()}
    else:
        rubric = [_text(v) for v in criteria]
    converted = {"type": kind, "instructions": _text(question["instructions"])}
    if rubric:
        converted["criteria"] = rubric
    return converted


def build_payload(state: Any, questions: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "model": GEMINI_MODEL,
        "input": state if isinstance(state, str) else {"type": "text", "text": _text(state)},
        "questions": {qid: _question(q) for qid, q in questions.items()},
    }


def classify(status: int, data: dict, retry: str | None, response_retry: float) -> ProviderError | None:
    feedback = data.get("prompt_feedback")
    reason = feedback.get("block_reason") if isinstance(feedback, dict) else None
    error = data.get("error")
    if not reason and status == 200 and error is None:
        return None
    error = error if isinstance(error, dict) else {}
    google = error.get("status")
    detail = _json(error).lower()
    if reason or (status == 400 and re.search(r"safety|blocked|prohibited.content|blocklist", detail)):
        return ProviderError("blocked", DENIED, http_status=status, stop_external=True)
    if status == 401 or google == "UNAUTHENTICATED":
        return ProviderError("http_401", DENIED, http_status=status)
    if (
        status == 403
        or google == "PERMISSION_DENIED"
        or re.search(r"api.key.invalid|api key not valid|api.key.expired", detail)
    ):
        return ProviderError("http_403", DENIED, http_status=status)
    if status == 429 or google == "RESOURCE_EXHAUSTED":
        return ProviderError(
            "http_429",
            QUOTA,
            http_status=status,
            retry_after=response_retry,
            daily=bool(re.search(r"per.?day|daily|rpd\b", detail)),
        )
    if status == 400:
        return ProviderError("http_400_invalid", INVALID, http_status=status)
    return ProviderError("http_5xx" if status >= 500 else "invalid_response", UNAVAILABLE if status >= 500 else INVALID, http_status=status)


def parse_response(data: Any, questions: Mapping[str, Any]) -> Result:
    if not isinstance(data, dict):
        raise ProviderError("invalid_response", INVALID, http_status=200)
    failure = classify(200, data, None, 0.0)
    if failure:
        raise failure
    try:
        answers = data["answers"]
        if not isinstance(answers, dict):
            raise ValueError("answers")
        for answer in answers.values():
            confidence = answer["confidence"]
            if type(confidence) not in (int, float) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
                raise ValueError("confidence")
        normalised = parse_answers(answers, questions, require_confidence=False)
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        counts = []
        for name in ("total_input_tokens", "total_output_tokens"):
            value = usage.get(name, 0)
            if type(value) is not int or not 0 <= value <= 10_000_000:
                raise ValueError("usage")
            counts.append(value)
    except (AttributeError, TypeError, KeyError, ValueError):
        raise ProviderError("invalid_response", INVALID, http_status=200) from None
    return Result(GEMINI_MODEL, normalised, counts[0], counts[1])


class GeminiProvider(Provider):
    name = "gemini"
    quota_kind = "gemini"

    def enabled(self, settings: Settings) -> bool:
        return settings.gemini_enabled and settings.gemini_billing_expectation == "free"

    def key(self, env: Mapping[str, str]) -> str:
        return read_key(env, DEDICATED_GEMINI)

    def send(self, call: Call) -> Result:
        body = _json(build_payload(call.state, call.questions)).encode("utf-8")
        try:
            response = http.request(
                "POST",
                GEMINI_ENDPOINT,
                headers={"x-goog-api-key": call.key, "Content-Type": "application/json"},
                body=body,
                timeout=call.timeout,
            )
        except http.HttpError as exc:
            raise http_failure(exc) from None
        try:
            data = json.loads(response.body)
        except (ValueError, RecursionError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        failure = classify(response.status, data, response.headers.get("retry-after"), retry_after(response))
        if failure:
            raise failure
        return parse_response(data, call.questions)
