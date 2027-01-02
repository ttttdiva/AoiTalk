"""Closed-set Decision steps, independent of the generative Job harness."""
from __future__ import annotations

import json

from src.services.jev_decision_service import JevError, validate_questions, MAX_REQUEST_BYTES, MAX_STATE_QUESTION_BYTES
from .direct import DirectExecutionError


def validate_decision(parameters):
    if not isinstance(parameters, dict) or set(parameters) - {"questions", "input", "external_allowed"}:
        raise DirectExecutionError("automation_decision_parameters_invalid")
    if "external_allowed" in parameters and type(parameters["external_allowed"]) is not bool:
        raise DirectExecutionError("automation_decision_parameters_invalid")
    questions = parameters.get("questions")
    try:
        validate_questions(questions)
    except JevError as exc:
        raise DirectExecutionError("automation_decision_questions_invalid") from exc
    for question in questions.values():
        # Each option must explain its meaning, not merely repeat its ID.
        criteria = question.get("criteria")
        values = criteria.values() if isinstance(criteria, dict) else criteria if isinstance(criteria, list) else ()
        if question["type"] == "noul" and (not isinstance(criteria, dict) or set(criteria) != {"true", "false"}):
            raise DirectExecutionError("automation_decision_criteria_required")
        for value in values:
            if not isinstance(value, str) or len(value.strip()) < 12:
                raise DirectExecutionError("automation_decision_criteria_required")
        if question["type"] == "choice" and any(str(k).strip().casefold() == str(v).strip().casefold()
                                                for k, v in criteria.items()):
            raise DirectExecutionError("automation_decision_criteria_required")
    if len(json.dumps(parameters, ensure_ascii=False).encode("utf-8")) > MAX_STATE_QUESTION_BYTES:
        raise DirectExecutionError("automation_decision_parameters_too_large")


async def evaluate_decision(config, owner, run_id, state, questions, *, purpose="decision", external_allowed=None):
    """Keep the caller-defined answer space and use the existing privacy/usage path."""
    from src.services.decision_provider import selected_decision_service
    from src.services.outbound_privacy_service import OutboundPrivacyGateway
    validate_decision({"questions": questions})
    if len(json.dumps({"state":state,"questions":questions}, ensure_ascii=False).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise DirectExecutionError("automation_decision_input_too_large")
    service = selected_decision_service(
        config, OutboundPrivacyGateway(config, user_id=owner, session_id=run_id),
        purpose="decision", decision_purpose=purpose, external_allowed=external_allowed, timeout_seconds=12, max_retries=0,
    )
    try:
        async with service.session():
            result = await service.evaluate(state, questions)
    except JevError as exc:
        raise DirectExecutionError(exc.code) from exc
    return {"model": result.model, "answers": dict(result.answers),
            "input_tokens": result.input_tokens, "output_tokens": result.output_tokens}


async def run_decision(runtime, ctx, parameters, previous):
    validate_decision(parameters)
    await runtime.assert_direct_current(ctx.run_id)
    result = await evaluate_decision(runtime.config, ctx.owner, ctx.run_id,
        {"input": parameters.get("input", {}), "previous": previous, "trigger": ctx.facts},
        parameters["questions"], **({"external_allowed": parameters["external_allowed"]} if "external_allowed" in parameters else {}))
    await runtime.assert_direct_current(ctx.run_id)
    return result
