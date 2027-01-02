"""The free models of AoiDots, asked in order when the first model of a character job fails.

Used by the state analysis, the search and context summaries, the reply suggestions and
the group speakers. Order, pauses and quota are those of every other AoiDots run.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
from time import monotonic

logger = logging.getLogger(__name__)


# The routes that answered a character's lines lately go first, so a conversation keeps its voice and pace.
_LINES: dict[str, tuple[float, dict]] = {}
_LINES_FOR = 900


def _line_routes(owner: str) -> dict:
    until, routes = _LINES.get(owner, (0.0, {}))
    if until < monotonic():
        routes = {}
        _LINES[owner] = (monotonic() + _LINES_FOR, routes)
    return routes


async def answer(owner: str, system: str, prompt: str, *, difficulty: str = "light", max_tokens: int = 8000,
                 check: Callable[[str], None] | None = None, background: bool = False, line: bool = False) -> str:
    """The first usable answer. ``check`` raises ValueError for one the caller cannot use.

    ``line`` is what a character says next: someone is waiting, so a slow model is left sooner.
    """
    from ..aoidots_kanban import find_kanban
    from ..automation_platform.direct import DirectExecutionError, generate_text

    board = find_kanban()
    if board is None:
        raise DirectExecutionError("automation_free_model_unavailable")
    agent, _revision = await board._assignees.agent(board.config, owner)
    result = await generate_text(
        board, owner, agent, None, system, prompt, difficulty=difficulty, max_characters=32_768,
        validate_output=check, timeout_seconds=None if background else 240,
        attempt_seconds=30 if line else 45, quick=line,
        route_attempts=_line_routes(owner) if line else None, max_output_tokens=max_tokens)
    logger.info("別の無料モデルが応答しました (%s)", (result.get("model") or {}).get("model"))
    return result["text"]
