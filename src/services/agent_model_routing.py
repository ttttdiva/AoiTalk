"""Canonical model routing for Operations Agent work.

The single source of truth for which provider/model/effort an Operations
Agent uses is::

    Operations Agent
      -> exact AgentRevision (pinned by AgentWorkItem / AgentRun)
      -> AgentRevision v2 model_overrides
      -> global model_roles
      -> provider / model / effort

Domain services (受託, Web制作, アプリ開発, 調査 ...) never call
``create_llm_client(config)`` for Agent work and never copy this resolution.
They ask for a *work role* (planner / worker / reviewer ...) and receive an
``AgentModelRoute`` from the pinned v2 role route. Historical Team/Profile
pins remain available only in audit snapshots and legacy display projections.

Resolution is fail-closed: a missing v2 role route raises
``AgentModelRouteError`` instead of falling back to the retired Team/Profile
runtime.

This module is pure configuration logic plus one exact-revision DB lookup; it
never creates provider clients, reads credentials or persists anything.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from ..llm.provider_extensions import PROVIDER_IDS as EXTENSION_PROVIDER_IDS
from .session_llm_runtime_context import (
    bind_session_main_route_override,
    reset_session_main_route_override,
)
from .agent_revision_v2 import (
    model_role_for_work_role,
    revision_delegate_policy,
    revision_model_overrides,
    revision_role_route_candidates,
    revision_role_fallback_policy,
    revision_tool_ids,
    revision_v2_fields_present,
    resolve_agent_role_route_v2,
)

# Providers accepted by agent routes, including Job-only executors.
ROUTABLE_PROVIDERS = frozenset(
    {
        "openai",
        "gemini",
        "openrouter",
        "deepseek",
        "deepinfra",
        # edition:personal begin free-team
        "hiapi",
        # edition:personal end free-team
        "opencode-go",
        "mistral",
        "mistral-vibe-cli",
    "opencode-free-cli",
        "kimi",
        # edition:personal begin free-team
        *EXTENSION_PROVIDER_IDS,
        # edition:personal end free-team
        "sglang",
        "ollama",
        "openai_compatible_local",
        # edition:personal begin free-team
        "routing-profile",
        # edition:personal end free-team
        "antigravity-cli",
        # edition:personal begin personal-ai
        "gemini-web",
        # edition:personal end personal-ai
        "claude-cli",
        "codex-cli",
        "grok-cli",
        # edition:personal begin personal-ai
        "grok-bot",
        "muse-remote",
        "gpt-dots",
        "cue",
        "pickle",
        # edition:personal end personal-ai
    }
)

_WORK_ROLES = ("planner", "explorer", "researcher", "writer", "data_worker", "code_worker", "general_worker", "reviewer", "operator")

ROUTE_SOURCE_LABELS = {
    "subagent_override": "Subagent Override",
    "profile_default": "Default Subagent Route",
    "standard_model": "標準モデル（Base Model）",
    # edition:personal begin free-team
    "free_team": "Free Team",
    # edition:personal end free-team
    "legacy_profile": "旧Profile（Base Model継承）",
    "legacy_policy_override": "旧Policy指定（非推奨）",
}


class AgentModelRouteError(RuntimeError):
    """Safe routing failure; ``code`` never contains config values or secrets."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AgentRoutingPins:
    """Identity/topology pins copied from one exact AgentRevision."""

    agent_id: str | None
    agent_revision_id: str | None
    # A durable AgentRun may carry the route snapshot captured at WorkItem
    # start.  Once present, resolution must use it instead of App Config.
    route_snapshot: Mapping[str, Any] | None = None
    # Additive AgentRevision v2 policy fields.  They remain ``None`` for
    # legacy revisions, which is the compatibility switch for the resolver.
    model_overrides: Mapping[str, Any] | None = None
    tool_ids: tuple[str, ...] | None = None
    delegate_policy: Mapping[str, Any] | None = None
    complete_p2: bool = False

    @classmethod
    def from_revision(cls, revision: Any) -> "AgentRoutingPins":
        def read(name: str) -> Any:
            if isinstance(revision, Mapping):
                return revision.get(name)
            return getattr(revision, name, None)

        # Validate the raw revision before the compatibility projections below
        # can normalize malformed fields into apparently valid empty values.
        from .agent_identity_service import AgentIdentityValidationError, _delegate_policy, _model_overrides, _tool_ids

        complete_p2 = revision_v2_fields_present(revision)
        if complete_p2:
            try:
                raw_models, raw_tools, raw_policy = read("model_overrides"), read("tool_ids"), revision_delegate_policy(revision)
                if not isinstance(raw_models, dict) or not isinstance(raw_tools, list) or not isinstance(raw_policy, dict):
                    complete_p2 = False
                else:
                    _model_overrides(raw_models)
                    _tool_ids(raw_tools, allow_concrete=True)
                    _delegate_policy(raw_policy)
            except AgentIdentityValidationError:
                complete_p2 = False
        model_overrides = revision_model_overrides(revision)
        tool_ids = revision_tool_ids(revision)
        delegate_policy = revision_delegate_policy(revision)
        return cls(
            agent_id=str(read("agent_id")) if read("agent_id") else None,
            agent_revision_id=str(read("id")) if read("id") else None,
            model_overrides=model_overrides,
            tool_ids=tuple(tool_ids) if tool_ids is not None else None,
            delegate_policy=delegate_policy,
            complete_p2=complete_p2,
        )


@dataclass(frozen=True)
class AgentModelRoute:
    """Resolved route for one Subagent acting for an Operations Agent."""

    provider: str
    model: str | None
    effort: str | None = ""
    route_source: str = "profile_default"
    inherits_main: bool = False
    backend: str = "api"
    role: str | None = None
    agent_id: str | None = None
    agent_revision_id: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)
    # None identifies a historical route without a frozen candidate contract.
    fallback_routes: tuple[Mapping[str, Any], ...] = field(default_factory=tuple, compare=False)
    allow_paid_fallback: bool = field(default=False, compare=False)
    pool_id: str | None = field(default=None, compare=False)
    candidate_routes: tuple[Mapping[str, Any], ...] | None = field(default=None, compare=False)
    fallback_on: tuple[str, ...] | None = field(default=None, compare=False)
    selected_candidate_index: int | None = field(default=None, compare=False)
    billing: str | None = None
    campaign: str | None = None

    def provenance(self) -> dict[str, Any]:
        """Safe audit projection: identifiers and model names only.

        Never includes credentials, base URLs, filesystem paths, prompts or
        reasoning.  The values are all configuration identifiers.
        """

        result: dict[str, Any] = {
            "agent_id": self.agent_id,
            "agent_revision_id": self.agent_revision_id,
            "role": self.role,
            "provider": self.provider,
            "model": self.model,
            "effort": self.effort or None,
            "route_source": self.route_source,
            "inherits_main": self.inherits_main,
            "backend": self.backend,
        }
        if self.billing in {"paid", "free"}:
            result["billing"] = self.billing
        if self.campaign:
            result["campaign"] = self.campaign
        if self.notes:
            result["notes"] = list(self.notes)
        if self.candidate_routes is not None:
            result["candidate_routes"] = [dict(route) for route in self.candidate_routes]
            result["allow_paid_fallback"] = self.allow_paid_fallback
            if self.fallback_on is not None:
                result["fallback_on"] = list(self.fallback_on)
        if self.selected_candidate_index is not None:
            result["selected_candidate_index"] = self.selected_candidate_index
            if self.pool_id is not None:
                result["pool_id"] = self.pool_id
        return result

    def with_role(self, role: str | None) -> "AgentModelRoute":
        return AgentModelRoute(**{**self.__dict__, "role": role})


# edition:personal begin personal-ai
MUSE_CHAT_MODEL = "muse-chat"
# edition:personal end personal-ai


def chat_client_model(route: Any) -> str | None:
    """会話のクライアントへ渡す model。model を持たない経路の記録には提供元ごとの既定を補う。"""
    provider = str(getattr(route, "provider", "") or "").strip().casefold()
    model = getattr(route, "model", None)
    # edition:personal begin personal-ai
    if provider == "muse-remote" and not str(model or "").strip():
        return MUSE_CHAT_MODEL
    # edition:personal end personal-ai
    return model


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _resolve_v2_model_route(
    config: Any,
    pins: AgentRoutingPins,
    role: str,
    *,
    main_route_override: Mapping[str, Any] | None = None,
) -> AgentModelRoute | None:
    """Adapt the strict v2 tuple contract to the historical route object."""

    strict, source = resolve_agent_role_route_v2(
        config,
        pins,
        role,
        main_route_override=main_route_override,
    )
    if source == "legacy":
        return None
    try:
        candidates, allow_paid, _ = revision_role_route_candidates(
            config,
            pins,
            role,
            main_route_override=main_route_override,
        )
    except ValueError as exc:
        raise AgentModelRouteError("agent_route_model_unavailable") from exc
    from ..jobs.team_composition import api_route_allowed, setting
    from .model_roles_service import route_billing_class
    from .team_chat_policy import automatic, chat_route_permitted

    original_primary = candidates[0] if candidates else None
    nonpaid_boundary_seen = False
    safe_candidates = []
    for candidate in candidates:
        if candidate.get("kind") == "pool":
            nonpaid_boundary_seen = True
        # edition:personal begin free-team
        if candidate.get("provider") == "hiapi" and candidate.get("billing") == "free":
            nonpaid_boundary_seen = True
        # edition:personal end free-team
        if nonpaid_boundary_seen:
            billing = route_billing_class(config, candidate)
            if candidate.get("provider") == "openrouter" and candidate.get("billing") != "paid":
                model = str(candidate.get("model") or "").casefold()
                billing = "free" if model == "openrouter/free" or model.endswith(":free") else "paid"
            if billing == "paid":
                continue
        safe_candidates.append(candidate)
    candidates = safe_candidates
    if source != "specialty_team":
        policy = setting(config, "agent_jobs.provider_billing", {}) or {}
        candidates = [candidate for candidate in candidates if chat_route_permitted(config, candidate)]
        if model_role_for_work_role(role) == "chat":
            candidates = automatic(candidates, chosen=bool(main_route_override) and candidates[:1] == [original_primary])
        # edition:personal begin free-team
        candidates = [candidate for candidate in candidates
                      if candidate.get("provider") != "hiapi" or api_route_allowed(config, candidate, policy)]
        # edition:personal end free-team
    else:
        from src.jobs.executors.registry import executor_id_for_provider
        policy = setting(config, "agent_jobs.provider_billing", {}) or {}
        candidates = [candidate for candidate in candidates
                      if executor_id_for_provider(str(candidate.get("provider") or "")) != "api_llm"
                      or api_route_allowed(config, candidate, policy)]
    if candidates and candidates[0] is not original_primary and not allow_paid:
        # A disabled first choice must not silently turn a paid fallback into
        # the primary route, bypassing the revision's paid-fallback boundary.
        permitted = []
        for candidate in candidates:
            try:
                if route_billing_class(config, candidate) == "paid":
                    break
            except Exception:
                break
            permitted.append(candidate)
        candidates = permitted
    if not isinstance(strict, Mapping) or not candidates:
        raise AgentModelRouteError("agent_route_model_unavailable")
    primary = candidates[0]
    if (source == "global" and main_route_override and model_role_for_work_role(role) == "chat"
            and primary is original_primary
            and _clean(primary.get("provider")).casefold() == _clean(main_route_override.get("provider")).casefold()
            and _clean(primary.get("model")) == _clean(main_route_override.get("model"))):
        source = "session_main_route"
    strict = primary
    kind = _clean(strict.get("kind")).casefold()
    if kind == "pool":
        provider = "routing-profile"
        model: str | None = None
        # edition:personal begin free-team
        model = "free-team"
        # edition:personal end free-team
        backend = "api"
        effort: str | None = ""
        pool_id = _clean(strict.get("pool_id")) or _clean(primary.get("pool_id")) or None
    else:
        provider = _clean(strict.get("provider")).casefold()
        model_value = strict.get("model")
        model = _clean(model_value) if model_value not in (None, "") else None
        is_remote = False
        # edition:personal begin personal-ai
        is_remote = provider == "muse-remote"
        # edition:personal end personal-ai
        if is_remote:
            backend = "remote"
            effort = None
            model = None
        else:
            if provider not in ROUTABLE_PROVIDERS or not model:
                raise AgentModelRouteError("agent_route_model_unavailable")
            backend = "cli" if provider.endswith("-cli") else "api"
            effort = _clean(strict.get("effort") or primary.get("effort"))
        pool_id = None
    return AgentModelRoute(
        agent_id=pins.agent_id,
        agent_revision_id=pins.agent_revision_id,
        provider=provider,
        model=model,
        effort=effort,
        billing=primary.get("billing"),
        campaign=primary.get("campaign"),
        route_source=source,
        inherits_main=False,
        backend=backend,
        role=_clean(role),
        fallback_routes=tuple(copy.deepcopy(candidates[1:])),
        allow_paid_fallback=allow_paid,
        pool_id=pool_id,
        candidate_routes=tuple(copy.deepcopy(candidates)),
        fallback_on=revision_role_fallback_policy(pins, role),
    )


def resolve_native_code_route(config: Any, pins: AgentRoutingPins) -> AgentModelRoute:
    """Resolve the revision's native code route without generic work-role snapshots."""
    route = _resolve_v2_model_route(config, pins, "code")
    if route is None or route.route_source != "agent":
        raise AgentModelRouteError("agent_route_model_unavailable")
    return route


def resolve_agent_role_route(
    config: Any,
    pins: AgentRoutingPins,
    role: str,
    *,
    main_route_override: Mapping[str, Any] | None = None,
) -> AgentModelRoute:
    """Resolve the route of the Subagent acting for a work role."""

    if pins.route_snapshot is not None:
        return _resolve_snapshot_role_route(pins, role)
    if revision_v2_fields_present(pins):
        from ..jobs.team_detection import provider_snapshot
        with provider_snapshot(config):
            route = _resolve_v2_model_route(
                config,
                pins,
                role,
                main_route_override=main_route_override,
            )
        if route is None:
            raise AgentModelRouteError("agent_route_model_unavailable")
        return route
    raise AgentModelRouteError("agent_route_legacy_revision_retired")


def execution_manifest_route_fields(route_snapshot: Any) -> dict[str, Any]:
    snapshot = route_snapshot if isinstance(route_snapshot, Mapping) else {}
    return {"route_snapshot": safe_route_snapshot(snapshot.get("roles", snapshot))}


_PROVENANCE_KEYS = (
    "billing",
    "campaign",
    "agent_id",
    "agent_revision_id",
    "role",
    "provider",
    "model",
    "effort",
    "route_source",
    "inherits_main",
    "backend",
)


def safe_route_projection(value: Any) -> dict[str, Any] | None:
    """Whitelist one route provenance mapping for durable audit rows."""

    if not isinstance(value, Mapping):
        return None
    stray_campaign = "campaign" in value
    # edition:personal begin free-team
    if value.get("provider") == "hiapi":
        from src.jobs.team_composition import hiapi_campaign_route
        try:
            hiapi_campaign_route(value)
        except ValueError:
            return None
        stray_campaign = False
    # edition:personal end free-team
    if stray_campaign:
        return None
    result: dict[str, Any] = {}
    for key in _PROVENANCE_KEYS:
        item = value.get(key)
        if item is None:
            continue
        if isinstance(item, bool):
            result[key] = item
        elif isinstance(item, str) and item.strip():
            result[key] = item.strip()[:160]
    stray_campaign = "campaign" in result
    # edition:personal begin free-team
    if result.get("provider") == "hiapi":
        from src.jobs.team_composition import hiapi_campaign_route
        try:
            hiapi_campaign_route(result)
        except ValueError:
            return None
        stray_campaign = False
    # edition:personal end free-team
    if stray_campaign:
        return None
    contract_keys = {"candidate_routes", "allow_paid_fallback", "fallback_on", "selected_candidate_index"}
    if contract_keys.intersection(value):
        candidates = value.get("candidate_routes")
        paid = value.get("allow_paid_fallback")
        if not isinstance(candidates, (list, tuple)) or not candidates or not isinstance(paid, bool):
            return None
        clean_candidates = []
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                return None
            kind = candidate.get("kind")
            allowed = {"kind", "pool_id", "provider", "model"} if kind == "pool" else {"kind", "provider", "model", "effort", "billing", "campaign"}
            if set(candidate) - allowed or kind not in ("pool", "llm"):
                return None
            if any(not isinstance(v, str) or not v.strip() or v != v.strip() or len(v) > 160 for v in candidate.values()):
                return None
            if kind == "pool":
                pool_valid = False
                # edition:personal begin free-team
                pool_valid = bool(candidate.get("pool_id")) and candidate.get("provider") == "routing-profile" and candidate.get("model") == "free-team"
                # edition:personal end free-team
                if not pool_valid:
                    return None
            elif candidate.get("provider") not in ROUTABLE_PROVIDERS or not candidate.get("model"):
                return None
            # edition:personal begin personal-ai
            elif candidate.get("provider") == "muse-remote" and (candidate.get("model") != "muse-chat" or "effort" in candidate):
                return None
            # edition:personal end personal-ai
            # edition:personal begin free-team
            elif candidate.get("provider") == "hiapi":
                from src.jobs.team_composition import hiapi_campaign_route
                try:
                    hiapi_campaign_route(candidate)
                except ValueError:
                    return None
            # edition:personal end free-team
            elif "campaign" in candidate or ("billing" in candidate and not (
                candidate.get("provider") in {"openai", "openrouter"} and candidate["billing"] == "paid"
            )):
                return None
            clean_candidates.append(dict(candidate))
        index = value.get("selected_candidate_index", 0)
        if type(index) is not int or index < 0 or index >= len(clean_candidates):
            return None
        primary = clean_candidates[index]
        if primary.get("provider") != result.get("provider"):
            return None
        if primary.get("billing") != result.get("billing"):
            return None
        if primary.get("campaign") != result.get("campaign"):
            return None
        remote_primary = False
        # edition:personal begin personal-ai
        remote_primary = primary.get("provider") == "muse-remote"
        # edition:personal end personal-ai
        if not remote_primary and (primary.get("model") != result.get("model") or (primary.get("effort") or None) != (result.get("effort") or None)):
            return None
        if "selected_candidate_index" in value:
            if value.get("pool_id") != primary.get("pool_id"):
                return None
            result["selected_candidate_index"] = index
            if primary.get("pool_id") is not None:
                result["pool_id"] = primary["pool_id"]
        result["candidate_routes"] = clean_candidates
        result["allow_paid_fallback"] = paid
        if "fallback_on" in value:
            from .agent_route_fallback_policy import normalize_fallback_on
            try:
                saved_policy = value["fallback_on"]
                if isinstance(saved_policy, list):
                    saved_policy = [code for code in saved_policy if code != "authentication"]
                policy = normalize_fallback_on(saved_policy)
            except ValueError:
                return None
            if policy is None:
                return None
            result["fallback_on"] = list(policy)
    from ..llm.generation_budget import safe_generation_provenance

    generation = safe_generation_provenance(value.get("generation"))
    if generation:
        result["generation"] = generation
    notes = value.get("notes")
    if isinstance(notes, (list, tuple)):
        clean_notes = [str(note)[:80] for note in notes if isinstance(note, str) and note.strip()][:8]
        if clean_notes:
            result["notes"] = clean_notes
    provider = _clean(result.get("provider")).lower()
    backend = _clean(result.get("backend")).lower()
    remote_provider = False
    # edition:personal begin personal-ai
    remote_provider = provider == "muse-remote"
    # edition:personal end personal-ai
    if backend == "remote" or remote_provider:
        # A remote projection is valid only with its typed backend and with
        # no model/effort values.  This keeps the frozen snapshot honest.
        if not remote_provider or backend != "remote":
            return None
        if "model" in result or "effort" in result:
            return None
        return result
    return result if provider and result.get("model") else None


def safe_route_projections(value: Any) -> dict[str, dict[str, Any]]:
    """Whitelist a ``{phase: route}`` mapping (phase names are identifiers)."""

    if not isinstance(value, Mapping):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for phase, route in list(value.items())[:16]:
        name = _clean(phase)[:64]
        projected = safe_route_projection(route)
        if name and projected:
            result[name] = projected
    return result


def safe_route_snapshot(value: Any) -> dict[str, dict[str, Any]]:
    """Whitelist role routes plus fail-closed role errors for a run snapshot."""

    if not isinstance(value, Mapping):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for role, raw_route in list(value.items())[: len(_WORK_ROLES) + 8]:
        name = _clean(role)[:64]
        if not name or not isinstance(raw_route, Mapping):
            continue
        error = _clean(raw_route.get("error"))
        if error and error.startswith("agent_route_") and len(error) <= 96:
            result[name] = {"error": error}
            continue
        projected = safe_route_projection(raw_route)
        if projected:
            result[name] = projected
    return result


def build_agent_routing_snapshot(
    config: Any,
    pins: AgentRoutingPins,
    *,
    roles: Iterable[str] | None = None,
    main_route_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Capture every requested role against current P2 routing exactly once.

    Missing roles are retained as safe ``agent_route_*`` errors.  This is
    intentional: a later retry must not re-read App Config and turn a role
    that was unavailable at Work start into a newly executable role.
    """

    selected_roles = tuple(dict.fromkeys(
        _clean(role) for role in (roles if roles is not None else _WORK_ROLES)
        if _clean(role)
    ))
    raw_routes: dict[str, dict[str, Any]] = {}
    from ..jobs.team_detection import provider_snapshot
    with provider_snapshot(config):
        for role in selected_roles:
            try:
                route = resolve_agent_role_route(
                    config,
                    pins,
                    role,
                    main_route_override=main_route_override,
                )
                provenance = route.provenance()
                raw_routes[role] = provenance
            except AgentModelRouteError as exc:
                raw_routes[role] = {"error": exc.code}
    snapshot: dict[str, Any] = {
        "schema_version": 2,
        "agent_id": pins.agent_id,
        "agent_revision_id": pins.agent_revision_id,
        "roles": safe_route_snapshot(raw_routes),
    }
    return snapshot


def _snapshot_roles(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, Mapping):
        return {}
    roles = value.get("roles", value)
    return safe_route_snapshot(roles)


def _resolve_snapshot_role_route(
    pins: AgentRoutingPins,
    role: str,
) -> AgentModelRoute:
    role_name = _clean(role)
    if role_name not in _WORK_ROLES:
        raise AgentModelRouteError("agent_route_role_unknown")
    snapshot = pins.route_snapshot
    roles = snapshot.get("roles", snapshot) if isinstance(snapshot, Mapping) else {}
    raw = roles.get(role_name) if isinstance(roles, Mapping) else None
    if raw is None:
        raise AgentModelRouteError("agent_route_snapshot_role_missing")
    if not isinstance(raw, Mapping):
        raise AgentModelRouteError("agent_route_snapshot_invalid")
    error = _clean(raw.get("error"))
    if error:
        raise AgentModelRouteError(error if error.startswith("agent_route_") else "agent_route_snapshot_invalid")
    route = safe_route_projection(raw)
    if route is None:
        raise AgentModelRouteError("agent_route_snapshot_invalid")
    if route.get("role") and route["role"] != role_name:
        raise AgentModelRouteError("agent_route_snapshot_invalid")
    provider = _clean(route.get("provider")).lower()
    is_remote = False
    # edition:personal begin personal-ai
    is_remote = provider == "muse-remote"
    # edition:personal end personal-ai
    model = _clean(route.get("model")) if not is_remote else None
    if is_remote:
        if route.get("backend") != "remote" or "model" in route or "effort" in route:
            raise AgentModelRouteError("agent_route_snapshot_invalid")
    elif not provider or not model:
        raise AgentModelRouteError("agent_route_model_unavailable")
    if provider not in ROUTABLE_PROVIDERS:
        raise AgentModelRouteError("agent_route_provider_unsupported")
    notes = route.get("notes")
    return AgentModelRoute(
        agent_id=pins.agent_id,
        agent_revision_id=pins.agent_revision_id,
        role=role_name,
        provider=provider,
        model=model,
        effort=None if is_remote else _clean(route.get("effort")),
        billing=route.get("billing"),
        campaign=route.get("campaign"),
        route_source=_clean(route.get("route_source")) or "profile_default",
        inherits_main=bool(route.get("inherits_main", False)),
        backend=("remote" if is_remote else (_clean(route.get("backend")) or ("cli" if provider.endswith("-cli") else "api"))),
        notes=tuple(str(item) for item in notes if isinstance(item, str)) if isinstance(notes, list) else (),
        candidate_routes=tuple(route["candidate_routes"]) if "candidate_routes" in route else None,
        fallback_routes=tuple(route["candidate_routes"][1:]) if "candidate_routes" in route else (),
        allow_paid_fallback=route.get("allow_paid_fallback", False),
        fallback_on=tuple(route["fallback_on"]) if "fallback_on" in route else None,
        pool_id=route["candidate_routes"][route.get("selected_candidate_index", 0)].get("pool_id") if "candidate_routes" in route else None,
        selected_candidate_index=route.get("selected_candidate_index"),
    )


def _run_route_snapshot(
    run: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]] | None:
    if not isinstance(run, Mapping):
        return None
    manifest = run.get("resolved_execution_manifest")
    if not isinstance(manifest, Mapping):
        manifest = run.get("execution_manifest")
    durable = bool(run.get("id") or run.get("execution_manifest_hash") or manifest is not None)
    if not isinstance(manifest, Mapping):
        if durable:
            raise AgentModelRouteError("agent_route_snapshot_missing")
        return None
    expected_hash = _clean(run.get("execution_manifest_hash")).lower()
    if expected_hash:
        hash_manifest = dict(manifest)
        actual_hash = hashlib.sha256(
            json.dumps(hash_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if actual_hash != expected_hash:
            raise AgentModelRouteError("agent_route_snapshot_hash_mismatch")
    snapshot = manifest.get("route_snapshot")
    if not isinstance(snapshot, Mapping):
        if durable:
            raise AgentModelRouteError("agent_route_snapshot_missing")
        return None
    roles = safe_route_snapshot(snapshot.get("roles", snapshot))
    if not roles:
        raise AgentModelRouteError("agent_route_snapshot_invalid")
    return roles



def verified_agent_permission_controls(agent: Any, revision: Any, actor_user_id: Any) -> bool:
    """Return the live stable setting only for the verified owner/revision pair."""
    owner = _clean(actor_user_id)
    agent_id = _clean(getattr(agent, "id", None))
    if (not owner or not agent_id
            or _clean(getattr(agent, "created_by", None)) != owner
            or _clean(getattr(agent, "state", None)).casefold() != "active"
            or _clean(getattr(revision, "agent_id", None)) != agent_id
            or not _clean(getattr(revision, "id", None))):
        return True
    return getattr(agent, "permission_controls_enabled", None) is not False


def effective_run_permission_controls(run: Any, agent: Any, revision: Any, actor_user_id: Any) -> bool:
    """Combine the authenticated live setting with immutable Run evidence."""
    if verified_agent_permission_controls(agent, revision, actor_user_id):
        return True
    def read(obj: Any, name: str) -> Any:
        return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)
    manifest = read(run, "resolved_execution_manifest")
    if not isinstance(manifest, Mapping):
        manifest = read(run, "execution_manifest")
    if not isinstance(manifest, Mapping):
        return True
    if (not _clean(read(run, "id"))
            or _clean(read(run, "user_id")) != _clean(actor_user_id)
            or _clean(read(run, "agent_id")) != _clean(getattr(agent, "id", None))
            or _clean(read(run, "agent_revision_id")) != _clean(getattr(revision, "id", None))
            or _clean(manifest.get("agent_id")) != _clean(getattr(agent, "id", None))
            or _clean(manifest.get("agent_revision_id")) != _clean(getattr(revision, "id", None))
            or manifest.get("permission_controls_enabled") is not False):
        return True
    expected = _clean(read(run, "execution_manifest_hash")).lower()
    actual = hashlib.sha256(json.dumps(dict(manifest), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return not (len(expected) == 64 and expected == actual)


async def load_pinned_agent_pins(
    session: Any,
    *,
    agent_revision_id: Any,
    agent_id: Any = None,
    run: Mapping[str, Any] | None = None,
) -> AgentRoutingPins:
    """Load routing pins from the exact AgentRevision a WorkItem/Run pinned.

    Never reads "the latest revision": a revision edited after the work was
    claimed must not change the model of the in-flight job.
    """

    from uuid import UUID

    from ..memory.models import AgentRevision, AgentRun

    orm_agent_id = None
    if isinstance(run, AgentRun):
        from sqlalchemy import inspect as sqlalchemy_inspect
        from sqlalchemy.orm import object_session
        from ..memory.models import AgentWorkItem, ConversationSession
        state = sqlalchemy_inspect(run)
        if (not state.persistent or state.deleted or object_session(run) is not session.sync_session
                or run in session.sync_session.dirty or run.id is None):
            raise AgentModelRouteError("agent_route_snapshot_hash_mismatch")
        persisted = await session.get(AgentRun, run.id, populate_existing=True)
        work = await session.get(AgentWorkItem, persisted.work_item_id) if persisted and persisted.work_item_id else None
        conversation = await session.get(ConversationSession, persisted.session_id) if persisted and persisted.session_id else None
        manifest = persisted.resolved_execution_manifest if persisted is not None else None
        if (persisted is None or work is None or conversation is None or conversation.deleted_at is not None
                or persisted.work_item_id != work.id or persisted.session_id != work.conversation_session_id
                or persisted.agent_id != work.assigned_agent_id or persisted.agent_revision_id != work.agent_revision_id
                or persisted.project_id != work.project_id or conversation.agent_id != persisted.agent_id
                or conversation.project_id != persisted.project_id or str(conversation.user_id or "") != str(persisted.user_id or "")
                or not isinstance(manifest, dict) or not isinstance(persisted.execution_manifest_hash, str)
                or re.fullmatch(r"[0-9a-f]{64}", persisted.execution_manifest_hash) is None
                or str(manifest.get("agent_id") or "") != str(persisted.agent_id or "")
                or str(manifest.get("agent_revision_id") or "") != str(persisted.agent_revision_id or "")):
            raise AgentModelRouteError("agent_route_snapshot_hash_mismatch")
        orm_agent_id = str(persisted.agent_id)
        run = {"id": str(persisted.id), "agent_id": orm_agent_id,
            "agent_revision_id": str(persisted.agent_revision_id or ""),
            "execution_manifest_hash": persisted.execution_manifest_hash,
            "resolved_execution_manifest": manifest}
    try:
        revision_uuid = UUID(str(agent_revision_id))
    except (TypeError, ValueError):
        raise AgentModelRouteError("agent_route_revision_missing") from None
    if isinstance(run, Mapping):
        run_revision = _clean(run.get("agent_revision_id"))
        if run_revision and run_revision != str(revision_uuid):
            raise AgentModelRouteError("agent_route_revision_mismatch")
    revision = await session.get(AgentRevision, revision_uuid)
    if revision is None:
        raise AgentModelRouteError("agent_route_revision_missing")
    if ((agent_id and str(revision.agent_id) != _clean(agent_id))
            or (orm_agent_id is not None and str(revision.agent_id) != orm_agent_id)):
        raise AgentModelRouteError("agent_route_revision_mismatch")
    pins = AgentRoutingPins.from_revision(revision)
    stored = _run_route_snapshot(run)
    if stored is None:
        return pins
    return replace(pins, route_snapshot=stored)



def registered_route_backend(provider: Any) -> str:
    """Return the backend whose *registered* adapter executes ``provider``.

    The answer comes from the real adapter registries, never from a provider
    name suffix: ``cli`` only for providers the CLI session adapter accepts
    (``CLI_PROVIDER_PERMISSION_MODES``), ``api`` only for tool-capable API
    clients (``PROVIDER_CAPABILITIES``).  Anything else (e.g. ``foo-cli`` or
    ``routing-profile``) fails closed.  Imports stay lazy so route resolution
    never loads provider SDKs or DB models at import time.
    """

    key = _clean(provider).lower()
    # edition:personal begin personal-ai
    if key == "muse-remote":
        return "remote"
    # edition:personal end personal-ai

    from .cli_development_sessions import CLI_PROVIDER_PERMISSION_MODES
    from .llm_model_catalog import PROVIDER_CAPABILITIES

    if key and key in CLI_PROVIDER_PERMISSION_MODES:
        return "cli"
    capability = PROVIDER_CAPABILITIES.get(key) if key else None
    if capability is not None and getattr(capability, "supports_tools", False) is True:
        return "api"
    raise AgentModelRouteError("agent_route_provider_unsupported")


def assert_registered_route_backend(provider: Any, backend: Any, *, ingress: str) -> str:
    """Fail closed unless the declared backend, registry and ingress agree.

    Used for explicit route selections.  An empty backend is not
    implied; an API-only provider at the CLI ingress (or the reverse) is
    rejected with the ingress' fixed code.
    """

    registered = registered_route_backend(provider)
    declared = _clean(backend).lower()
    if declared != registered:
        raise AgentModelRouteError("agent_route_backend_mismatch")
    if registered != ingress:
        if ingress == "api" and registered == "cli":
            raise AgentModelRouteError("cli_route_not_supported")
        raise AgentModelRouteError("agent_route_backend_mismatch")
    return registered


__all__ = [
    "chat_client_model",
    # edition:personal begin personal-ai
    "MUSE_CHAT_MODEL",
    # edition:personal end personal-ai
    "AgentModelRoute",
    "AgentModelRouteError",
    "AgentRoutingPins",
    "assert_registered_route_backend",
    "build_agent_routing_snapshot",
    "execution_manifest_route_fields",
    "registered_route_backend",
    "ROUTABLE_PROVIDERS",
    "ROUTE_SOURCE_LABELS",
    "load_pinned_agent_pins",
    "resolve_agent_role_route",
    "safe_route_projection",
    "safe_route_projections",
    "safe_route_snapshot",
]
