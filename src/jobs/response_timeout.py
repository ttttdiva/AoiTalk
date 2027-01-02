"""Idle response limits shared by job executors."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .types import AttemptResult, FailureClass, SideEffects, Usage


#: Minutes a route may stay silent before it is withdrawn. Every other route waits.
RESPONSE_TIMEOUT_MINUTES = {
    # edition:personal begin personal-ai
    "gpt_dots": 50,  # It looks for new requests every 30 minutes.
    "grok_bot": 15,
    # edition:personal end personal-ai
}


def response_timeout_seconds(team_id: str) -> float | None:
    """Seconds a route may stay silent before it is withdrawn; None = wait as before."""
    minutes = RESPONSE_TIMEOUT_MINUTES.get(team_id)
    return minutes * 60.0 if minutes else None


def timeout_result(
    seconds: float,
    text: str = "",
    side_effects: SideEffects = SideEffects.NONE,
    *,
    extra_evidence: Mapping[str, Any] | None = None,
) -> AttemptResult:
    minutes = seconds / 60
    evidence: dict[str, Any] = {"response_timeout": True, "response_timeout_minutes": minutes}
    if extra_evidence:
        evidence.update(extra_evidence)
    return AttemptResult("failed", text, None, (), Usage(), side_effects, FailureClass.UNAVAILABLE,
                         f"{minutes:g} 分間応答が無かったため、この担当への依頼を取り下げました。",
                         evidence=evidence)
