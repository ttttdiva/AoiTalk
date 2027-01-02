"""Request-local AoiDots cache policy; never controls opaque provider caches."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import urlsplit

from src.llm.conversation_context import stable_cache_key, stable_json
from src.llm.openai_model_context_registry import openai_model_context_spec


@dataclass(frozen=True)
class CacheScope:
    policy: Any
    owner: Any
    project: Any = None
    session: Any = None
    job: Any = None
    agent: Any = None
    revision: Any = None
    role: Any = None


_current: ContextVar[CacheScope | None] = ContextVar("aoidots_cache_scope", default=None)


@contextmanager
def cache_scope(policy: Any, *, owner: Any, project: Any = None, session: Any = None,
                job: Any = None, agent: Any = None, revision: Any = None,
                role: Any = None) -> Iterator[CacheScope]:
    scope = CacheScope(policy, owner, project, session, job, agent, revision, role)
    token = _current.set(scope)
    try:
        yield scope
    finally:
        _current.reset(token)


def current_cache_scope() -> CacheScope | None:
    return _current.get()


def apply_responses_cache_policy(kwargs: dict[str, Any], *, provider: str, base_url: str) -> None:
    """Apply only to the official OpenAI Responses route, when scoped.

    Admission uses an estimate of instructions and tool schemas, not the
    provider tokenizer. Automatic eligibility remains provider controlled.
    """
    scope = _current.get()
    if scope is None:
        return
    # Scoped off disables AoiTalk-provided hints, not provider automatic caching.
    previous_key = kwargs.pop("prompt_cache_key", None)
    kwargs.pop("prompt_cache_retention", None)

    endpoint = urlsplit(base_url)
    if scope.policy.cache_reuse == "off":
        return
    if (not scope.owner or provider.casefold() != "openai" or endpoint.scheme != "https"
            or endpoint.hostname != "api.openai.com"):
        return
    model = str(kwargs.get("model") or "")
    tools = kwargs.get("tools") or []
    from src.llm.context_snapshot import estimated_tokens
    stable_prefix_estimate = estimated_tokens(kwargs.get("instructions") or "") + estimated_tokens(tools)
    if stable_prefix_estimate < max(1024, scope.policy.cache_min_prefix_tokens or 1024):
        return
    # Exact wire tool schemas include descriptions, parameters and authorization-
    # dependent tool selection. Remaining scope identifiers are hashed only.
    kwargs["prompt_cache_key"] = stable_cache_key(
        user_id=str(scope.owner or ""), session_id=str(scope.session or ""),
        project_id=str(scope.project or ""), character=str(scope.agent or ""),
        model=model, provider=provider, system_prompt=str(kwargs.get("instructions") or ""),
        tool_schemas=tools, branch_fingerprint=stable_json({
            "job": scope.job, "revision": scope.revision, "role": scope.role,
            "turn_scope": previous_key, "wire_tools": tools,
        }),
    )
    # This registry contains the exact documented GPT-5.6+ model IDs. Leave
    # TTL unset for aliases or unknown models even if their names look recent.
    modern = openai_model_context_spec(model) is not None
    if modern and scope.policy.cache_retention in {"short", "long"}:
        kwargs.setdefault("extra_body", {})["prompt_cache_options"] = {
            "mode": "implicit", "ttl": "30m" if scope.policy.cache_retention == "short" else "12h"
        }
