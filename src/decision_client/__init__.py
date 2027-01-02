"""AoiTalk Decision client (vendored as ``aoitalk_decision``). Standard library only.

    from aoitalk_decision import DecisionClient
    decision = await DecisionClient("my-app").evaluate("purpose", state, questions)

Contract: ``contract.md`` in the rollout directory / ``engineering/decision_client.md`` in 41.
"""

from pathlib import Path as _Path

from .client import DecisionClient
from .types import (
    CONTRACT,
    COOLDOWN,
    DENIED,
    GEMINI_MODEL,
    INVALID,
    JEV_MODEL,
    OK,
    OPENAI_MODEL,
    QUOTA,
    STATUSES,
    TORCHCAST_MODEL,
    UNAVAILABLE,
    Attempt,
    Decision,
)

try:
    __version__ = (_Path(__file__).with_name("VERSION")).read_text(encoding="utf-8").strip()
except OSError:  # pragma: no cover - a broken vendor copy is reported by ``vendor check``
    __version__ = "0+unknown"

__all__ = [
    "Attempt",
    "CONTRACT",
    "COOLDOWN",
    "DENIED",
    "Decision",
    "DecisionClient",
    "GEMINI_MODEL",
    "INVALID",
    "JEV_MODEL",
    "OK",
    "OPENAI_MODEL",
    "QUOTA",
    "STATUSES",
    "TORCHCAST_MODEL",
    "UNAVAILABLE",
    "__version__",
]
