"""Exact-match context windows for hosted API routes whose model list publishes none.

A value belongs here only for the provider, endpoint and model ID it was
confirmed for.  A relay that serves the same vendor model (Mistral,
OpenCode Go, ...) has limits of its own, so it never inherits the vendor's
number, and a route pointed at another endpoint (a proxy) gets nothing.

Routes with no entry stay unknown: ``resolve_context_budget`` reports the
generic ``fallback`` window for them.
Do not add a number for such a route without a source for that provider.
At the time of writing one of these is
``mistral`` ``deepseek-v4-1-flash-1017`` (the Vibe CLI table in
``cli_backends.mistral_vibe`` belongs to a different provider and is not
evidence for the API).

OpenCode Go needs no entry: its published catalog (``opencode_go.MODELS``)
already carries every model's window and is read through the static catalog.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

# Update whenever an entry is reviewed.  Metadata only, never a matcher.
MODEL_CONTEXT_REGISTRY_SNAPSHOT = "2026-12-18"

ANTHROPIC_ENDPOINT = "https://api.anthropic.com/v1"


@dataclass(frozen=True)
class RegisteredContext:
    """Confirmed window of one exact model ID at one exact endpoint."""

    provider: str
    model: str
    endpoint: str
    context_window_tokens: int
    basis: str
    snapshot: str = MODEL_CONTEXT_REGISTRY_SNAPSHOT


MODEL_CONTEXT_REGISTRY: Mapping[tuple[str, str], RegisteredContext] = MappingProxyType({
    ("anthropic", "claude-sonnet-5-6"): RegisteredContext(
        provider="anthropic",
        model="claude-sonnet-5-6",
        endpoint=ANTHROPIC_ENDPOINT,
        context_window_tokens=1_000_000,
        basis="Anthropic 本家（api.anthropic.com）の公称コンテキスト長",
    ),
})


def _normalize_endpoint(value: object) -> str:
    return str(value or "").strip().rstrip("/").casefold()


def registered_context_window_tokens(provider: str | None, model: str | None,
                                     endpoint: object = None) -> int | None:
    """Window for an exact (provider, model) at its registered endpoint, else None.

    ``endpoint`` is the endpoint actually in use.  Empty means the provider's
    own default, which is the registered one.
    """
    entry = MODEL_CONTEXT_REGISTRY.get((str(provider or ""), str(model or "")))
    if entry is None:
        return None
    if (_normalize_endpoint(endpoint) or _normalize_endpoint(entry.endpoint)) != _normalize_endpoint(entry.endpoint):
        return None
    return entry.context_window_tokens
