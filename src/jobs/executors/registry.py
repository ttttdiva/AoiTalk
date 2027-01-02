from __future__ import annotations

from typing import TYPE_CHECKING

from ..harness_routes import executor_id_for_provider as executor_id_for_provider
from .base import Executor
from .context import ExecutorContext


if TYPE_CHECKING:
    from .api_llm import ApiLLMExecutor


class ExecutorRegistry:
    def __init__(self) -> None:
        self._executors: dict[str, Executor | ApiLLMExecutor] = {}

    def register(self, executor: Executor | ApiLLMExecutor) -> None:
        if executor.id in self._executors:
            raise ValueError(f"executor already registered: {executor.id}")
        self._executors[executor.id] = executor

    def get(self, executor_id: str) -> Executor | ApiLLMExecutor:
        return self._executors[executor_id]

    def ids(self) -> tuple[str, ...]:
        return tuple(self._executors)


def build_default_registry(context: ExecutorContext) -> ExecutorRegistry:
    from .api_llm import ApiLLMExecutor
    from .local_llm import LocalLLMExecutor
    # edition:personal begin free-team
    from .pool import PoolExecutor
    # edition:personal end free-team
    from .claude_code import ClaudeCodeExecutor
    # edition:personal begin personal-ai
    from .claude_duet import ClaudeDuetExecutor
    # edition:personal end personal-ai
    from .codex import CodexExecutor
    # edition:personal begin personal-ai
    from .gemini_web import GeminiWebExecutor
    # edition:personal end personal-ai
    from .sakana_code import SakanaCodeExecutor
    # edition:personal begin personal-ai
    from .sakana_web import SakanaWebExecutor
    # edition:personal end personal-ai
    from .antigravity import AntigravityExecutor
    from .grok import GrokExecutor
    # edition:personal begin personal-ai
    from .grok_bot import GrokBotExecutor
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    from .muse import MuseExecutor
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    from .gpt_dots import GptDotsExecutor
    # edition:personal end personal-ai
    from .mistral_vibe import MistralVibeExecutor
    from .opencode_free import OpenCodeFreeExecutor
    # edition:personal begin personal-ai
    from .cue import CueExecutor
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    from .pickle import PickleExecutor
    # edition:personal end personal-ai
    # edition:personal begin media
    from src.services.agent_media_generation_job import AgentMediaGenerationExecutor
    # edition:personal end media
    # edition:personal begin personal-ai
    if context.muse_adapter is None:
        from .context import build_muse_adapter
        context.muse_adapter = build_muse_adapter(context)
    # edition:personal end personal-ai
    registry = ExecutorRegistry()
    for cls in (
        ApiLLMExecutor,
        LocalLLMExecutor,
        # edition:personal begin free-team
        PoolExecutor,
        # edition:personal end free-team
        ClaudeCodeExecutor,
        # edition:personal begin personal-ai
        ClaudeDuetExecutor,
        # edition:personal end personal-ai
        CodexExecutor,
        AntigravityExecutor,
        # edition:personal begin personal-ai
        GeminiWebExecutor,
        SakanaWebExecutor,
        # edition:personal end personal-ai
        SakanaCodeExecutor,
        GrokExecutor,
        # edition:personal begin personal-ai
        GrokBotExecutor,
        MuseExecutor,
        GptDotsExecutor,
        # edition:personal end personal-ai
        MistralVibeExecutor,
        OpenCodeFreeExecutor,
        # edition:personal begin personal-ai
        CueExecutor,
        PickleExecutor,
        # edition:personal end personal-ai
        # edition:personal begin media
        AgentMediaGenerationExecutor,
        # edition:personal end media
    ):
        registry.register(cls(context))
    return registry


#: Pure agent inference/coding executors (excludes domain batch workers).
AGENT_EXECUTOR_IDS: frozenset[str] = frozenset({
    "api_llm", "local_llm", "pool", "claude_code", "codex", "antigravity",
    "sakana_code", "grok", "mistral_vibe", "opencode_free",
    # edition:personal begin personal-ai
    "gemini_web", "sakana_web", "claude_duet", "grok_bot", "muse", "gpt_dots",
    "cue", "pickle",
    # edition:personal end personal-ai
})
