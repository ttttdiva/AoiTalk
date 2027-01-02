"""Global AoiDots context settings and per-request resolution."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.jobs.team_composition import setting
from src.llm.context_budget import ContextBudget, build_context_budget, resolve_context_budget
from src.llm.openai_model_context_registry import openai_model_context_spec

logger = logging.getLogger(__name__)
SETTING_KEY = "aoidots.context_settings"
#: Where a long conversation is summed up unless the owner set a point. All of it is sent again with each request, and
#: what the CLIs and the runtime do by themselves only starts at 360,000 tokens and more.
COMPACT_AT = 150_000
UNPUBLISHED_SOURCES = frozenset({"fallback", "provider-default"})


class ContextSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    max_output_tokens: int | None = Field(default=None, ge=1)
    context_window_tokens: int | None = Field(default=None, ge=1024, le=1_050_000)
    compaction_percent: int | None = Field(default=None, ge=1, le=100)
    retain_history_tokens: int | None = Field(default=None, ge=1)
    cache_min_prefix_tokens: int | None = Field(default=None, ge=1)
    cache_reuse: Literal["auto", "off"] = "auto"
    cache_retention: Literal["auto", "short", "long"] = "auto"


def settings(config: Any) -> ContextSettings:
    try:
        saved = setting(config, SETTING_KEY, {}) or {}
        # A setting that no longer exists may still be saved.
        return ContextSettings.model_validate({key: value for key, value in dict(saved).items() if key in ContextSettings.model_fields})
    except ValidationError:
        logger.warning("Invalid persisted AoiDots context settings")
        return ContextSettings()


@dataclass(frozen=True)
class ResolvedPolicy:
    budget: ContextBudget
    max_output_tokens: int | None
    compaction_percent: int
    retain_history_tokens: int
    window_known: bool = True


def resolve_policy(config: Any, policy: ContextSettings, *, provider_key: str,
                   base_url: str, model_name: str | None, api_key: str | None = None,
                   requested_max_tokens: int | None = None) -> ResolvedPolicy:
    """Resolve per active route; automatic output is not an imposed cap."""
    limits = [value for value in (requested_max_tokens, policy.max_output_tokens)
              if value is not None and value > 0]
    spec = openai_model_context_spec(model_name) if provider_key == "openai" else None
    if spec and spec.max_output_tokens is not None and limits:
        limits.append(spec.max_output_tokens)
    from src.llm.context_budget import gemini_pool_limits
    from src.llm.gemini_model_contract import GEMINI_SYNCHRONOUS_OUTPUT_LIMITS
    from src.llm.provider_extensions import provider_spec

    model = str(model_name or "").removeprefix("models/")
    pool = gemini_pool_limits(config, model) if provider_key == "routing-profile" else None
    if limits:
        if provider_key in {"gemini", "routing-profile"}:
            limits.extend(n for n in (GEMINI_SYNCHRONOUS_OUTPUT_LIMITS.get(model), pool and pool[1]) if n)
        cloud = provider_spec(provider_key)
        if cloud:
            limits.extend(m.output for m in cloud.models if m.id == model_name and m.output)
    output = min(limits) if limits else None
    budget = resolve_context_budget(config=config, provider_key=provider_key,
                                    base_url=base_url, model_name=model_name, api_key=api_key,
                                    requested_max_tokens=output, pool_limits=pool)
    # A user ceiling can narrow a known window. It must not enlarge the active
    # model's limit or a smaller managed runtime allocation.
    window = budget.context_window_tokens
    source = budget.source
    if spec is not None and spec.context_window_tokens < window:
        window = spec.context_window_tokens
        source = "official-registry"
    if policy.context_window_tokens is not None and (
        policy.context_window_tokens <= window or source in UNPUBLISHED_SOURCES
    ):
        window = min(policy.context_window_tokens, spec.context_window_tokens) if spec else policy.context_window_tokens
        source = "aoidots-setting"
    # A guessed window is not a ceiling: it must not cap the output.
    if output is not None and source not in UNPUBLISHED_SOURCES:
        output = min(output, max(1, window - max(384, int(window * .06)) - 1))
    # Auto keeps the provider's generation allowance. Reserve room for output
    # in the compaction plan, including reasoning tokens where the provider
    # counts them in that allowance.
    reserve = output or (min(spec.max_output_tokens, int(window * .10))
                         if spec and spec.max_output_tokens else budget.response_tokens)
    if window != budget.context_window_tokens or source != budget.source or reserve != budget.response_tokens:
        budget = build_context_budget(
            context_window_tokens=window, source=source, config=config, provider_key=provider_key,
            requested_max_tokens=reserve, response_tokens_override=reserve,
        )
    # Automatic history keeps room for large tool replies: 40% of the window up
    # to 64,000 tokens, never below the former 16% share.
    window = budget.context_window_tokens
    return ResolvedPolicy(budget=budget, max_output_tokens=output,
                          window_known=budget.source not in UNPUBLISHED_SOURCES,
                          compaction_percent=policy.compaction_percent or 80,
                          retain_history_tokens=policy.retain_history_tokens
                          or max(1, int(window * .16), min(64_000, int(window * .40))))
