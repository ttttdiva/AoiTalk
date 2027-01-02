"""Static model-harness identities shared by team selection and Job routing.

A configured provider name, the selected team member, and the executor that runs
an attempt can differ. Reading these identities never constructs a transport.
"""
from __future__ import annotations

from dataclasses import dataclass

from .types import RoutePlan


@dataclass(frozen=True)
class HarnessRoute:
    executor: str
    provider_aliases: tuple[str, ...] = ()
    # General model nominations may be inherited by a child or use ledger fallbacks.
    general_nomination: bool = True
    # A nominated account/session already represents this executor in the plan.
    single_session: bool = False


_HARNESSES = (
    HarnessRoute("api_llm"),
    HarnessRoute("local_llm", ("ollama", "sglang", "openai_compatible_local")),
    HarnessRoute("pool", ("routing-profile",)),
    HarnessRoute("claude_code", ("claude-cli",)),
    # edition:personal begin personal-ai
    HarnessRoute("claude_duet", ("claude-duet",), single_session=True),
    # edition:personal end personal-ai
    HarnessRoute("codex", ("codex-cli",)),
    HarnessRoute("antigravity", ("antigravity-cli",)),
    HarnessRoute("grok", ("grok-cli",)),
    # edition:personal begin personal-ai
    HarnessRoute("gemini_web", ("gemini-web",), single_session=True),
    # edition:personal end personal-ai
    HarnessRoute("sakana_code", ("sakana-code",), single_session=True),
    # edition:personal begin personal-ai
    HarnessRoute("sakana_web", ("sakana-web",), single_session=True),
    HarnessRoute("grok_bot", ("grok-bot",), single_session=True),
    HarnessRoute("muse", ("muse-remote", "muse-chat"), single_session=True),
    HarnessRoute("gpt_dots", ("gpt-dots",), single_session=True),
    # edition:personal end personal-ai
    HarnessRoute("mistral_vibe", ("mistral-vibe-cli",), general_nomination=False),
    HarnessRoute("opencode_free", ("opencode-free-cli",)),
    HarnessRoute("cue", ("cue",), general_nomination=False),
    HarnessRoute("pickle", ("pickle",), single_session=True),
)
_BY_EXECUTOR = {route.executor: route for route in _HARNESSES}
_BY_PROVIDER = {alias: route.executor for route in _HARNESSES for alias in route.provider_aliases}


def executor_id_for_provider(provider: str) -> str:
    name = str(provider or "").strip().casefold()
    if name == "pool":
        return "pool"
    if name in {"local", "llama.cpp", "llamacpp", "lmstudio"} or name.startswith(("local-", "local_")):
        return "local_llm"
    return _BY_PROVIDER.get(name, "api_llm")


def team_route_id(executor: str, provider: str | None = None) -> str:
    """API teams select a provider; other teams select their named harness."""
    name = str(provider or "").strip().casefold()
    return _BY_PROVIDER.get(name, name if executor == "api_llm" else executor)


# These are actual execution identities, not vendor or display-model names.
# Generic API and pool entries stay outside even if they serve the same model.
JOB_SCOPE_HARNESSES = (
    "claude_code",
    "codex",
    "antigravity",
    # edition:personal begin personal-ai
    "gemini_web",
    # edition:personal end personal-ai
)


def job_scope_harness(executor: str | None, provider: str | None) -> str | None:
    # At dispatch a named executor owns the actual transport. Do not let an
    # old or inconsistent provider label exempt that executor's saved attempt.
    if executor in JOB_SCOPE_HARNESSES:
        return executor
    if executor not in (None, "", "api_llm") or not provider:
        return None
    member = _BY_PROVIDER.get(str(provider).strip().casefold())
    return member if member in JOB_SCOPE_HARNESSES else None


def job_scope_harness_catalog(rows):
    result = []
    for ident in JOB_SCOPE_HARNESSES:
        aliases = _BY_EXECUTOR[ident].provider_aliases
        members = [row for row in rows if row["executor"] == ident and row["route"].get("provider") in aliases]
        if not members:
            continue
        allowances = {tuple(sorted(set(row.get("allowance_ids") or ()))) for row in members}
        billing = {row.get("funding_class") or row["cost_tier"] for row in members}
        # Prove a common existing quota label only inside this exact harness
        # and funding class. Never join another executor on a vendor/model name.
        common = next(iter(allowances)) if len(allowances) == 1 and len(billing) == 1 else ()
        result.append({"id": ident, "providers": list(aliases), "ledger_ids": [row["id"] for row in members],
                       "funding_classes": sorted(billing), "shared_allowance_ids": list(common)})
    return result


def allows_general_nomination(executor: str) -> bool:
    route = _BY_EXECUTOR.get(executor)
    return route is not None and route.general_nomination


def append_nominated_fallbacks(plan: RoutePlan, fallback: RoutePlan) -> RoutePlan:
    """Keep the nominated routes and append distinct fallback routes in ledger order."""
    entries = list(plan.entries)
    seen = {entry.key() for entry in entries}
    nominated_sessions = {
        entry.executor for entry in entries
        if (harness := _BY_EXECUTOR.get(entry.executor)) and harness.single_session
    }
    for candidate in fallback.entries:
        if candidate.key() in seen or candidate.executor in nominated_sessions:
            continue
        seen.add(candidate.key())
        entries.append(candidate)
    return RoutePlan(entries, fallback.fallback_on, fallback.allow_paid_fallback)
