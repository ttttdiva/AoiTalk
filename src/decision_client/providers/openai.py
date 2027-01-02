"""OpenAI Decisions API (``POST /v1/decisions``, ``gpt-6-luna``).

Official reference: https://developers.openai.com/api/docs/guides/decisions
Question types map: noul -> predicate, choice -> choice, score -> score.
Metered: the standalone chain only reaches this provider when a free allowance
or an explicit paid permission was proven first (see ``DecisionClient``).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from .. import http
from ..config import Settings, read_key
from ..questions import encoded, options_of, parse_answers
from ..types import DENIED, INVALID, OPENAI_MODEL, QUOTA, UNAVAILABLE, ProviderError
from .base import Call, Provider, Result, auth_failure, http_failure, parse_json, retry_after

OPENAI_ENDPOINT = "https://api.openai.com/v1/decisions"
MAX_QUESTIONS = 400


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _input(state: Any) -> Any:
    if isinstance(state, str):
        return state
    data = state if isinstance(state, dict) or (isinstance(state, list) and all(isinstance(v, dict) for v in state)) else {"items": state}
    return [{"role": "user", "content": [{"type": "input_json", "data": data}]}]


def _question(qid: str, question: Mapping[str, Any]) -> dict[str, Any]:
    kind, criteria = question["type"], question.get("criteria")
    instructions = _text(question["instructions"])
    if kind == "noul":
        extra = [
            f"Criteria for {label}:\n{_text(criteria[label])}"
            for label in ("true", "false")
            if isinstance(criteria, dict) and criteria.get(label) is not None
        ]
        return {"type": "predicate", "name": qid, "instructions": "\n\n".join([instructions, *extra])}
    if kind == "choice":
        return {
            "type": "choice",
            "name": qid,
            "instructions": instructions,
            "choices": [
                {"value": value, **({} if description is None else {"description": _text(description)})}
                for value, description in criteria.items()
            ],
        }
    return {
        "type": "score",
        "name": qid,
        "instructions": instructions,
        "levels": [
            {"label": str(index), **({} if description is None else {"description": _text(description)})}
            for index, description in enumerate(criteria)
        ],
    }


def build_payload(app_id: str, state: Any, questions: Mapping[str, Any]) -> bytes:
    body = {
        "model": OPENAI_MODEL,
        "input": _input(state),
        "questions": [_question(qid, q) for qid, q in questions.items()],
        # Opaque and non-personal: a digest of the application id only.
        "safety_identifier": "aoitalk-" + hashlib.sha256(app_id.encode("utf-8")).hexdigest()[:16],
    }
    return encoded(body)


def _number(value: Any) -> float:
    if type(value) not in (int, float) or isinstance(value, bool) or not 0 <= value <= 1:
        raise ValueError("probability")
    return float(value)


def parse_response(data: Any, questions: Mapping[str, Any]) -> Result:
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        raise ProviderError("invalid_response", INVALID)
    model = data.get("model")
    if not isinstance(model, str) or not (model == OPENAI_MODEL or model.startswith(OPENAI_MODEL + "-")):
        raise ProviderError("invalid_response", INVALID)
    shaped: dict[str, Any] = {}
    refused = False
    try:
        for answer in data["answers"]:
            if not isinstance(answer, dict):
                raise ValueError("answer")
            name, kind = answer.get("name"), answer.get("type")
            if kind == "refusal":
                refused = True
                continue
            if not isinstance(name, str) or name in shaped or name not in questions:
                raise ValueError("name")
            question = questions[name]
            if kind == "predicate" and question["type"] == "noul":
                shaped[name] = {"type": "noul", "noul": _number(answer.get("probability"))}
            elif kind == "choice" and question["type"] == "choice":
                probabilities = {}
                for row in answer["probabilities"]:
                    value = row["value"]
                    if not isinstance(value, str) or value in probabilities:
                        raise ValueError("value")
                    probabilities[value] = _number(row["probability"])
                shaped[name] = {
                    "type": "choice",
                    "choice": answer["choice"],
                    "probabilities": probabilities,
                    "confidence": _number(answer.get("confidence")),
                }
            elif kind == "score" and question["type"] == "score":
                probabilities = {}
                for row in answer["probabilities"]:
                    index = row["value"]
                    if type(index) is not int or str(index) in probabilities:
                        raise ValueError("value")
                    probabilities[str(index)] = _number(row["probability"])
                shaped[name] = {
                    "type": "score",
                    "score": answer["score"],
                    "probabilities": probabilities,
                    "confidence": _number(answer.get("confidence")),
                    "legend": {
                        str(i): ("" if v is None else _text(v)) for i, v in enumerate(question["criteria"])
                    },
                }
            else:
                raise ValueError("kind")
        if refused:
            # A refusal is a policy decision: do not retry the content elsewhere.
            raise ProviderError("refused", DENIED, http_status=200, stop_external=True)
        # Probabilities are rounded to two decimals, so allow rounding error per option.
        width = max((len(options_of(questions[n])) for n in shaped if questions[n]["type"] != "noul"), default=0)
        normalised = parse_answers(
            shaped, questions, require_confidence=True, sum_tolerance=max(0.05, 0.005 * width + 0.01)
        )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        counts = []
        for name in ("input_tokens", "output_tokens"):
            value = usage.get(name, 0)
            if type(value) is not int or not 0 <= value <= 10_000_000:
                raise ValueError("usage")
            counts.append(value)
    except ProviderError:
        raise
    except (AttributeError, TypeError, KeyError, ValueError):
        raise ProviderError("invalid_response", INVALID, http_status=200) from None
    return Result(model, normalised, counts[0], counts[1])


def _error_code(response: Any) -> str:
    try:
        data = json.loads(response.body)
        code = data["error"].get("code") or data["error"].get("type") or ""
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""
    return code if isinstance(code, str) else ""


class OpenAIProvider(Provider):
    name = "openai"
    quota_kind = "openai"

    def enabled(self, settings: Settings) -> bool:
        return settings.openai_enabled

    def key(self, env: Mapping[str, str]) -> str:
        return read_key(env, "OPENAI_DECISION_API_KEY", "OPENAI_API_KEY")

    def send(self, call: Call) -> Result:
        if len(call.questions) > MAX_QUESTIONS:
            raise ProviderError("invalid_request", INVALID)
        payload = build_payload(call.app_id, call.state, call.questions)
        return parse_response(post(call.key, payload, call.timeout), call.questions)


def post(key: str, payload: bytes, timeout: float) -> Any:
    """One ``POST /v1/decisions``. Returns the decoded body or raises a classified error."""
    try:
        response = http.request(
            "POST",
            OPENAI_ENDPOINT,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            body=payload,
            timeout=timeout,
        )
    except http.HttpError as exc:
        raise http_failure(exc) from None
    status = response.status
    if status != 200:
        denied = auth_failure(status)
        if denied:
            raise denied
        code = _error_code(response)
        if status == 429:
            if code == "insufficient_quota":
                raise ProviderError("quota_insufficient", QUOTA, http_status=429, daily=True)
            raise ProviderError("http_429", QUOTA, http_status=429, retry_after=retry_after(response))
        if status == 404:
            raise ProviderError("http_404", UNAVAILABLE, http_status=404)
        if status in (400, 422):
            raise ProviderError("http_400_invalid", INVALID, http_status=status)
        raise ProviderError("http_5xx" if status >= 500 else "http_failed", UNAVAILABLE, http_status=status)
    return parse_json(response)
