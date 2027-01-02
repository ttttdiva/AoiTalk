"""Closed-set question validation and answer normalisation shared by every route."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping

from .types import (
    MAX_QUESTIONS,
    MAX_REQUEST_BYTES,
    MAX_STATE_QUESTION_BYTES,
    DecisionInvalid,
)

_QID = re.compile(r"[A-Za-z0-9_]{1,64}\Z")
_KINDS = ("choice", "score", "noul")
_TEXTLIKE = (str, dict, list)


def encoded(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise DecisionInvalid("request_not_json") from None


MIN_STATE_QUESTION_BYTES = 1_000


def state_question_limit(limits: Any) -> int:
    """Per-call ceiling for ``state + one question``: default 24,000, never above the 48,000 total."""
    if limits is None:
        return MAX_STATE_QUESTION_BYTES
    value = limits.get("state_question_bytes", MAX_STATE_QUESTION_BYTES) if isinstance(limits, dict) else None
    if type(value) is not int or not MIN_STATE_QUESTION_BYTES <= value <= MAX_REQUEST_BYTES:
        raise DecisionInvalid("limits")
    return value


def validate_request(
    state: Any, questions: Any, state_question_bytes: int = MAX_STATE_QUESTION_BYTES
) -> tuple[Any, dict[str, Any]]:
    """Return a detached copy. Raise ``DecisionInvalid`` for anything out of contract."""
    if not isinstance(state, _TEXTLIKE):
        raise DecisionInvalid("state_type")
    if not isinstance(questions, dict) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise DecisionInvalid("question_count")
    for qid, question in questions.items():
        if not isinstance(qid, str) or not _QID.match(qid):
            raise DecisionInvalid("question_id")
        if not isinstance(question, dict) or set(question) - {"type", "instructions", "criteria"}:
            raise DecisionInvalid("question_shape")
        instructions = question.get("instructions")
        if not isinstance(instructions, _TEXTLIKE) or not instructions:
            raise DecisionInvalid("question_instructions")
        kind, criteria = question.get("type"), question.get("criteria")
        if kind == "choice":
            if not isinstance(criteria, dict) or not 2 <= len(criteria) <= 255:
                raise DecisionInvalid("choice_criteria")
            if any(not isinstance(k, str) or not k or len(k) > 80 for k in criteria):
                raise DecisionInvalid("choice_criteria")
            if any(v is not None and not isinstance(v, _TEXTLIKE) for v in criteria.values()):
                raise DecisionInvalid("choice_criteria")
        elif kind == "score":
            if not isinstance(criteria, list) or not 2 <= len(criteria) <= 10:
                raise DecisionInvalid("score_criteria")
            if any(not isinstance(v, _TEXTLIKE) for v in criteria):
                raise DecisionInvalid("score_criteria")
        elif kind == "noul":
            if criteria is not None and (not isinstance(criteria, dict) or set(criteria) - {"true", "false"}):
                raise DecisionInvalid("noul_criteria")
        else:
            raise DecisionInvalid("question_type")
    payload = {"state": state, "questions": questions}
    body = encoded(payload)
    if len(body) > MAX_REQUEST_BYTES:
        raise DecisionInvalid("request_too_large")
    state_bytes = len(encoded(state))
    if any(state_bytes + len(encoded(q)) > state_question_bytes for q in questions.values()):
        raise DecisionInvalid("state_too_large")
    detached = json.loads(body)
    return detached["state"], detached["questions"]


def _probability(value: Any) -> float:
    if type(value) not in (int, float) or isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("probability")
    return float(value)


def options_of(question: Mapping[str, Any]) -> list[str]:
    criteria = question["criteria"]
    if question["type"] == "choice":
        return list(criteria)
    return [str(i) for i in range(len(criteria))]


def parse_answers(
    answers: Any,
    questions: Mapping[str, Any],
    *,
    require_confidence: bool = True,
    sum_tolerance: float | None = None,
) -> dict[str, Any]:
    """Validate every answer against the caller-owned closed answer space.

    Returns the normalised contract shape or raises ``ValueError``. The message
    is never exposed; callers map any ``ValueError`` to ``invalid_response``.
    """
    if not isinstance(answers, dict) or set(answers) != set(questions):
        raise ValueError("answer_keys")
    result: dict[str, Any] = {}
    for qid, question in questions.items():
        answer = answers[qid]
        kind = question["type"]
        if not isinstance(answer, dict) or answer.get("type") != kind:
            raise ValueError("answer_type")
        if kind == "noul":
            result[qid] = {"type": "noul", "noul": _probability(answer.get("noul"))}
            continue
        confidence = _probability(answer.get("confidence")) if require_confidence or "confidence" in answer else 0.0
        options = options_of(question)
        probabilities = answer.get("probabilities")
        if not isinstance(probabilities, dict) or set(probabilities) != set(options):
            raise ValueError("probability_keys")
        values = {key: _probability(probabilities[key]) for key in options}
        tolerance = sum_tolerance if sum_tolerance is not None else 0.05
        if abs(sum(values.values()) - 1.0) > tolerance:
            raise ValueError("probability_sum")
        if kind == "choice":
            choice = answer.get("choice")
            if not isinstance(choice, str) or choice not in values:
                raise ValueError("choice_value")
            if values[choice] + 0.011 < max(values.values()):
                raise ValueError("choice_not_max")
            result[qid] = {
                "type": "choice",
                "choice": choice,
                "probabilities": values,
                "confidence": confidence,
            }
        else:
            score = answer.get("score")
            if (
                type(score) not in (int, float)
                or isinstance(score, bool)
                or not math.isfinite(score)
                or not 0 <= score <= len(options) - 1
            ):
                raise ValueError("score_value")
            legend = answer.get("legend")
            if not isinstance(legend, dict) or set(legend) != set(options):
                raise ValueError("score_legend")
            result[qid] = {
                "type": "score",
                "score": float(score),
                "probabilities": values,
                "confidence": confidence,
                "legend": {key: str(legend[key]) for key in options},
            }
    return result


def usage_of(data: Any, *names: str) -> dict[str, int]:
    """Pick the first valid pair of token counters from a provider ``usage`` object."""
    usage = data.get("usage") if isinstance(data, dict) else None
    pairs = names or ("input_tokens", "output_tokens")
    result = {"input_tokens": 0, "output_tokens": 0}
    if isinstance(usage, dict):
        for key, name in zip(("input_tokens", "output_tokens"), pairs):
            value = usage.get(name, 0)
            if type(value) is int and 0 <= value <= 10_000_000:
                result[key] = value
    return result
