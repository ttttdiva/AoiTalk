"""Freeze provider routes and capability facts for a Job step."""
from __future__ import annotations

import asyncio
import logging
import math
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Iterable, Mapping

from src import special_routes
from src.llm.route_billing import RouteBillingScope, is_complimentary_sol_route
from src.services.agent_revision_v2 import revision_role_route_candidates, revision_role_fallback_policy
from .types import (DEFAULT_FALLBACK_CLASSES, FailureClass, RouteEntry, RoutePlan,
                    STEP_KIND_ROUTE_ROLE, StepKind)
from .harness_routes import executor_id_for_provider
from src.llm.provider_extensions import PROVIDER_IDS as EXTENSION_PROVIDER_IDS


logger = logging.getLogger(__name__)



@asynccontextmanager
async def _detached_read(session: Any):
    """Run a ledger scan on its own connection and close that transaction before returning.

    Two parallel steps that keep one deferred transaction open across the scan
    and then both write deadlock on SQLite (each holds a shared lock and neither
    can upgrade). The caller commits its own read first.
    """
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    engine = getattr(session, "bind", None)
    if isinstance(engine, AsyncEngine):
        async with AsyncSession(engine, expire_on_commit=False) as other:
            yield other
        return
    yield session


def auth_route_key(entry: RouteEntry) -> str:
    """Identify the sign-in shared by routes without grouping unrelated API providers."""
    if entry.executor == "api_llm":
        return f"api_llm:{str(entry.provider or '').strip().casefold()}"
    if entry.executor == "pool":
        from .model_ledger import is_neon_high_pool_route
        if is_neon_high_pool_route(entry):
            return "pool:gemini-promo"
        from src.llm.gemini_free_models import BY_POOL
        if entry.pool in BY_POOL:
            return "pool:gemini-free"
    return entry.executor


def _read(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def _safe_options(value: Any) -> Any:
    from urllib.parse import urlsplit
    if isinstance(value, Mapping):
        output = {}
        for key, item in value.items():
            numeric_limit = str(key).casefold() in {"max_tokens", "max_output_tokens"} and isinstance(item, int) and not isinstance(item, bool)
            if not numeric_limit and any(part in str(key).casefold() for part in ("api_key", "password", "secret", "credential", "authorization", "token")):
                raise ValueError("route options may not contain credentials")
            output[str(key)] = _safe_options(item)
        return output
    if isinstance(value, (list, tuple)):
        return [_safe_options(item) for item in value]
    if isinstance(value, str) and "://" in value:
        url = urlsplit(value)
        if url.username or url.password or url.query:
            raise ValueError("route options may not contain credential URLs")
    return value


def _role_block(value: Any) -> tuple[list[Any], bool | None, Any]:
    if isinstance(value, (list, tuple)):
        return list(value), None, None
    if isinstance(value, Mapping):
        routes = value.get("routes", [])
        if not routes and (value.get("executor") or value.get("provider") or value.get("kind") == "pool"):
            routes = [value]
        return list(routes or []), value.get("allow_paid_fallback"), value.get("fallback_on")
    return [], None, None


def _config_value(config: Any, key: str, default: Any = None) -> Any:
    """Read both dotted settings and their nested mapping representation."""
    getter = getattr(config, "get", None)
    if callable(getter):
        value = getter(key, None)
        if value is not None:
            return value
    value = config
    for part in key.split("."):
        value = _read(value, part, None)
        if value is None:
            return default
    return value


def _executor_available(executor: Any, config: Any = None) -> bool:
    """Cheap local availability check reusing what the executor already exposes.

    CLI executors resolve their binary through the backend's own command
    builder; adapter-backed executors need a configured adapter. Anything else only needs to be
    registered. A failing probe does not hide the route: the attempt itself
    reports ``unavailable`` and the engine moves on.
    """
    if hasattr(executor, "adapter") and getattr(executor, "adapter") is None:
        return False
    # edition:personal begin personal-ai
    if getattr(executor, "id", None) == "claude_duet":
        from src.services.claude_duet_transport import ready
        return ready(config)
    # edition:personal end personal-ai
    if getattr(executor, "id", None) == "sakana_code":
        from src.services.sakana_code_budget import sakana_code_ready
        return sakana_code_ready(config)
    # edition:personal begin personal-ai
    if getattr(executor, "id", None) == "sakana_web":
        from src.services.sakana_web_transport import sakana_web_ready
        return sakana_web_ready(config)
    # edition:personal end personal-ai
    if getattr(executor, "id", None) == "opencode_free":
        from src.llm.cli_backends.opencode_free import available
        return available(config)
    if getattr(executor, "id", None) == "mistral_vibe":
        from src.llm.cli_backends.mistral_vibe import available
        return available(config)
    backend_class = getattr(executor, "backend_class", None)
    if backend_class is None:
        return True
    import shutil
    from pathlib import Path

    def there(binary: str | None) -> bool:
        return bool(binary and (shutil.which(binary) or Path(binary).is_file()))
    if there(_BINARIES.get(backend_class)):
        return True
    try:
        _BINARIES[backend_class] = str(backend_class(model=None).get_cli_command("")[0])
    except Exception:
        return True
    return there(_BINARIES[backend_class])


#: The program of each CLI. The routes are looked at every few seconds, so a backend is built only when it is gone.
_BINARIES: dict[Any, str] = {}


#: ``RouteEntry.options`` keys written by automatic routing.
ROUTE_STAGE_OPTION = "route_stage"   # "main" (chosen from the ledger) or "reserve" (the last stage)
LEDGER_OPTION = "ledger"             # the ledger facts of a main-stage route (id, cost_tier, score, use, ...)


def api_billing_route(entry: RouteEntry) -> dict[str, Any]:
    """Project a resolved API route into the request-local billing policy."""
    route = {"kind": "llm", "provider": entry.provider, "model": entry.model}
    options = entry.options
    if options.get("route_billing") is not None:
        route["billing"] = options["route_billing"]
    # edition:personal begin free-team
    if options.get("campaign") == "hiapi-bf2026":
        route["campaign"] = "hiapi-bf2026"
    # edition:personal end free-team
    ledger = options.get(LEDGER_OPTION)
    if ("paid" not in (route.get("billing"), options.get("billing")) and getattr(entry, "executor", None) == "api_llm"
            and options.get(ROUTE_STAGE_OPTION) in {"main", "reserve"}
            and isinstance(ledger, Mapping) and ledger.get("id") == "openai_sol"):
        route["billing_scope"] = RouteBillingScope.COMPLIMENTARY_SOL
        if is_complimentary_sol_route(route):
            route["billing"] = "free"
    return route


# Model-backed executors (used for grading metadata and local-only policy).
QUALITY_GATED_EXECUTORS = frozenset({
    "api_llm", "local_llm", "pool", "claude_code", "codex", "antigravity",
    "grok", "mistral_vibe", "opencode_free", "cue", "pickle", "sakana_code",
    # edition:personal begin personal-ai
    "grok_bot", "muse", "gpt_dots", "gemini_web", "sakana_web", "claude_duet",
    # edition:personal end personal-ai
})


def route_within_policy(entry: RouteEntry, config: Any, *, free_only_api: bool, local_only: bool) -> bool:
    from .model_ledger import disabled_for_new_dispatch, is_neon_high_pool_route

    if disabled_for_new_dispatch(config, entry):
        return False
    if local_only and entry.executor in QUALITY_GATED_EXECUTORS and entry.executor != "local_llm":
        return False
    if entry.options.get("gemini_credit_auto") is True or (
        entry.executor == "api_llm" and str(entry.provider).strip().lower() in {"gemini", "google", "google-genai", "google-gemini"}
    ):
        return False
    if entry.options.get("prepaid_auto") is True:
        from .prepaid_allowance import enabled_for
        if free_only_api or local_only or not enabled_for(config, str(entry.provider or ""), model=entry.model):
            return False
    if is_neon_high_pool_route(entry):
        return False
    if free_only_api and entry.executor == "api_llm":
        from .team_composition import api_route_allowed

        options = entry.options
        if "paid" in (options.get("billing"), options.get("route_billing")):
            return False
        candidate = {"provider": entry.provider, "model": entry.model, "billing": options.get("billing")}
        if options.get("campaign"):
            candidate["campaign"] = options["campaign"]
        try:
            return api_route_allowed(config, candidate, {})
        except ValueError:
            return False
    return True


def hard_grade(entry: RouteEntry, config: Any, role: str, *, registry: Any = None,
               purpose_vision: bool = False, purpose_use: str | None = None) -> RouteEntry:
    """Resolve a nomination without borrowing facts from another tariff or effort."""
    from . import model_ledger, model_selection
    from .team_composition import route_id

    if entry.executor not in QUALITY_GATED_EXECUTORS:
        return entry
    previous = entry.options.get(LEDGER_OPTION) or {}
    options = {k: v for k, v in entry.options.items() if k not in {LEDGER_OPTION, "quality_exempt", "quality_floor"}}
    options["difficulty_tier"] = "hard"
    specialty = options.get("specialty_team")
    uses = (specialty,) if specialty else model_ledger.step_uses(
        role, "hard", purpose_vision=purpose_vision, purpose_use=purpose_use)
    use = model_ledger.target_use(uses, previous.get("allocation_role"), previous.get("quality_use"))
    paid = options.get("billing") == "paid" or options.get("prepaid_auto") is True
    for row in model_ledger.ledger(config, specialty=specialty):
        if not row.enabled or row.effort_unavailable or (previous.get("id") and previous["id"] != row.id):
            continue
        if row.executor != route_id(entry.executor, entry.provider):
            continue
        raw = model_ledger.row_route(row, config, registry, specialty=specialty, effort=entry.effort)
        if not raw or (raw.get("provider"), raw.get("model")) != (entry.provider, entry.model):
            continue
        if (raw.get("billing") == "paid") != paid or entry.pool != (raw.get("pool_id") or raw.get("pool")):
            continue
        if entry.effort and raw.get("effort") != entry.effort:
            continue
        options[LEDGER_OPTION] = {
            "id": row.id, "executor": row.executor, "cost_tier": row.cost_tier, "score": row.score,
            "reset_period": row.reset_period, "concurrency": row.concurrency, "use": use,
            # A nominated route is the owner's pin, never an automatic pick of a held-back model.
            "model_id": row.model_id, **model_selection.metadata(config, row, raw, use, release=model_selection.NOMINATED),
        }
        break
    return replace(entry, options=options)


def resolve_route_plan(revision: Any, step_kind: StepKind | str, config: Any, registry: Any = None, difficulty: str | None = None, *, provider_rows: list[dict[str, Any]] | None = None, campaign_budget_available: bool = False, purpose_vision: bool = False, purpose_use: str | None = None, free_only_api: bool = False, local_only: bool = False, priorities: Mapping[tuple[str, str], str] | None = None, exclude_ledger_ids: set[str] | None = None, exclude_exhausted_main: bool = False, dedicated_routes: list[dict] | None = None, allocation_role: str | None = None, ledger_diagnostics: list[dict[str, Any]] | None = None, quality_use: str | None = None, workspace_required: bool | None = None, release: str | None = None) -> RoutePlan:
    """Resolve revision/global candidates and freeze executor capability facts."""
    from .team_detection import provider_snapshot
    with provider_snapshot(config, registry, rows=provider_rows):
        return _resolve_route_plan(revision, step_kind, config, registry, difficulty, campaign_budget_available=campaign_budget_available, purpose_vision=purpose_vision, purpose_use=purpose_use, free_only_api=free_only_api, local_only=local_only, priorities=priorities, exclude_ledger_ids=exclude_ledger_ids, exclude_exhausted_main=exclude_exhausted_main, dedicated_routes=dedicated_routes, allocation_role=allocation_role, ledger_diagnostics=ledger_diagnostics, quality_use=quality_use, workspace_required=workspace_required, release=release)


def automatic_routing_configured(config: Any) -> bool:
    """The team settings exist (every installation has them); bare test configs route only explicitly."""
    from .team_composition import setting
    return setting(config, "agent_jobs.provider_billing") is not None


MANAGEMENT_ROLES = frozenset({"desk", "design", "review"})


def step_route_role(step_kind: StepKind | str, revision: Any, allocation_role: str | None = None) -> str:
    """plan / work_workspace / work / review / return: the row of the automatic composition."""
    kind = StepKind(step_kind)
    if kind == StepKind.TEAM_REPLY:
        return "plan" if allocation_role in MANAGEMENT_ROLES else "work"
    if kind in {StepKind.WORK, StepKind.REVISE}:
        from .qa_plan import develops_in_workspace
        if develops_in_workspace(_read(revision, "tool_ids", ())):
            return "work_workspace"
        return "plan" if allocation_role in MANAGEMENT_ROLES else "work"
    return kind.value


def _resolve_route_plan(revision: Any, step_kind: StepKind | str, config: Any, registry: Any = None, difficulty: str | None = None, *, campaign_budget_available: bool = False, purpose_vision: bool = False, purpose_use: str | None = None, free_only_api: bool = False, local_only: bool = False, priorities: Mapping[tuple[str, str], str] | None = None, exclude_ledger_ids: set[str] | None = None, exclude_exhausted_main: bool = False, dedicated_routes: list[dict] | None = None, allocation_role: str | None = None, ledger_diagnostics: list[dict[str, Any]] | None = None, quality_use: str | None = None, workspace_required: bool | None = None, release: str | None = None, purpose_difficulty: str | None = None) -> RoutePlan:
    from .model_ledger import candidate_routes, is_neon_high_pool_route
    from .team_composition import api_route_allowed, effective_enabled, route_id, setting
    enabled = effective_enabled(config, registry)
    from .prepaid_allowance import effective_billing
    from src.aoidots.control_plane import settings as control_settings
    billing_policy = {} if free_only_api else effective_billing(config)
    overrides = _read(revision, "model_overrides", {}) or {}
    specialty = overrides.get("specialty_team") if isinstance(overrides, Mapping) else None
    if local_only and dedicated_routes is None:
        # Restrict admission before ranking, so a missing local route cannot expose a cloud fallback.
        if enabled is not None and "local_llm" not in enabled:
            return RoutePlan([], DEFAULT_FALLBACK_CLASSES, False)
        local_rows = candidate_routes(
            config, step_route_role(step_kind, revision, allocation_role), difficulty or "standard",
            enabled=["local_llm"], registry=registry, specialty=specialty, purpose_vision=purpose_vision, purpose_use=purpose_use,
            allocation_role=allocation_role, quality_use=quality_use, priorities=priorities,
            exclude_ledger_ids=exclude_ledger_ids, exclude_exhausted=exclude_exhausted_main,
            diagnostics=ledger_diagnostics, workspace_required=workspace_required, release=release,
        )
        local_entries = [
            RouteEntry(
                executor="local_llm", provider=raw.get("provider"), model=raw.get("model"), effort=raw.get("effort"),
                options={ROUTE_STAGE_OPTION: raw[LEDGER_OPTION]["stage"], "billing": "local",
                         "local_only": True, "free_guarded": True, LEDGER_OPTION: raw[LEDGER_OPTION],
                         **({"specialty_team": specialty} if specialty else {})},
            )
            for raw in local_rows if raw[LEDGER_OPTION]["executor"] == "local_llm"
            and (registry is None or "local_llm" in registry.ids())
        ]
        return RoutePlan(local_entries, DEFAULT_FALLBACK_CLASSES, False)
    role = STEP_KIND_ROUTE_ROLE[StepKind(step_kind)]
    if dedicated_routes is not None:
        specialty = special_routes.current().team
    roles = _read(config, "model_roles", {}) or {}
    if not isinstance(roles, Mapping):
        roles = {}
    roles = roles.get("roles", {})
    if not roles and callable(getattr(config, "get", None)):
        roles = config.get("model_roles.roles", {}) or {}
    main_routes: list[Any] = []
    tier_role = step_route_role(step_kind, revision, allocation_role)
    if allocation_role in MANAGEMENT_ROLES and difficulty is None:
        difficulty = "hard"
    selected = enabled
    explicit_first = False
    if dedicated_routes is not None:
        main_routes = [route for route in dedicated_routes if LEDGER_OPTION in route]
        routes = [route for route in dedicated_routes if LEDGER_OPTION not in route]
        allow_paid = any(route.get("billing") == "paid" for route in dedicated_routes)
        fallback = revision_role_fallback_policy(revision, {"plan": "chat", "work": "code"}.get(role, role))
    elif specialty:
        # A specialty team's members are the ledger rows fit for its use.
        main_routes = candidate_routes(config, "work", "standard", specialty=str(specialty), registry=registry, enabled=enabled,
                                       campaign_budget_available=True, priorities=priorities,
                                       exclude_ledger_ids=exclude_ledger_ids,
                                       exclude_exhausted=exclude_exhausted_main, diagnostics=ledger_diagnostics)
        routes = []
        allow_paid = False
        fallback = revision_role_fallback_policy(revision, {"plan": "chat", "work": "code"}.get(role, role))
    else:
        block = overrides.get(role) if isinstance(overrides, Mapping) else None
        if not _role_block(block)[0]:
            block = roles.get(role) if isinstance(roles, Mapping) else None
        if not _role_block(block)[0] and role in {"plan", "work"}:
            inherited_role = {"plan": "chat", "work": "code"}[role]
            block = overrides.get(inherited_role) if isinstance(overrides, Mapping) else None
            if not _role_block(block)[0]:
                block = roles.get(inherited_role) if isinstance(roles, Mapping) else None
        if not _role_block(block)[0] and role != "chat":
            block = overrides.get("chat") if isinstance(overrides, Mapping) else None
            if not _role_block(block)[0]:
                block = roles.get("chat") if isinstance(roles, Mapping) else None
        routes, allow_paid, fallback = _role_block(block)
        if not routes:
            # The existing resolver knows inherited chat and legacy global settings.
            resolved_role = {"plan": "chat", "work": "code"}.get(role, role)
            routes, allow_paid, _ = revision_role_route_candidates(config, revision, resolved_role)
            if fallback is None:
                fallback = revision_role_fallback_policy(revision, resolved_role)
        if selected is not None and control_settings(config).mode == "cloud":
            # A local model works where it was asked for (local_only, a specialty, a named route), as the preview says.
            selected = [ident for ident in selected if ident != "local_llm"]
        ledger_difficulty = purpose_difficulty or difficulty or "standard"
        explicit_first = (
            not automatic_routing_configured(config)
            or (isinstance(overrides, Mapping) and overrides.get("difficulty_routing") is False)
        )
        main_routes = candidate_routes(
            config, tier_role, ledger_difficulty, enabled=selected, billing=billing_policy, registry=registry,
            campaign_budget_available=campaign_budget_available, purpose_vision=purpose_vision, purpose_use=purpose_use,
            priorities=priorities, exclude_ledger_ids=exclude_ledger_ids,
            exclude_exhausted=exclude_exhausted_main, allocation_role=allocation_role,
            diagnostics=ledger_diagnostics, quality_use=quality_use, workspace_required=workspace_required,
            release=release,
        )
    entries = []
    seen = set()
    # A named free route forbids falling through to a paid API, even before credit.
    nonpaid_boundary_seen = False
    named = [(raw, None) for raw in routes]
    ranked = [(raw, "reserve" if explicit_first else raw[LEDGER_OPTION].get("stage", "main"))
              for raw in main_routes]
    if specialty:
        # The dedicated team's paid API is only an expressly permitted last resort.
        staged = ranked + named
    elif explicit_first:
        staged = named + ranked
    else:
        # Hand-authored revision routes retain their fallback slot. A legacy
        # model_roles entry must never revive a rejected ledger route.
        split = next((i for i, (_, stage) in enumerate(ranked) if stage == "reserve"), len(ranked))
        staged = ranked[:split] + named + ranked[split:]
    from . import model_selection
    policy = model_selection.settings(config)
    known_routes = {}
    from . import model_ledger

    uses = model_ledger.step_uses(tier_role, difficulty or "standard", purpose_vision=purpose_vision,
                                  purpose_use=purpose_use)
    use = model_ledger.target_use(uses, allocation_role, quality_use)
    if named and not specialty:
        for row in model_ledger.ledger(config):
            known_routes.setdefault((row.route.get("provider"), row.route.get("model")), []).append(row)

    for raw, stage in staged:
        if not isinstance(raw, Mapping):
            raise ValueError("route must be an object")
        meta = raw.get(LEDGER_OPTION)
        raw = {key: value for key, value in raw.items() if key != LEDGER_OPTION}
        provider = raw.get("provider")
        from .prepaid_allowance import enabled_for
        auto_prepaid = (
            stage is not None and not explicit_first and isinstance(meta, Mapping)
            and meta.get("cost_tier") == "prepaid" and raw.get("billing") == "paid"
            and not specialty and not free_only_api and not local_only
            and enabled_for(config, str(provider or ""), billing=billing_policy, model=raw.get("model"))
        )
        # Record intent before any availability, executor or capability filter.
        # Otherwise a rejected free route can expose a subsequent paid route.
        free_campaign = False
        # edition:personal begin free-team
        from .team_composition import hiapi_campaign_route
        free_campaign = provider == "hiapi" and hiapi_campaign_route(raw)
        # edition:personal end free-team
        executor = raw.get("executor") or ("pool" if raw.get("kind") == "pool" or raw.get("pool_id") else None) or executor_id_for_provider(str(provider or ""))
        # Even a removed/disabled named campaign records an explicit free
        # boundary before it is rejected by the ledger or an availability gate.
        nonpaid_boundary_seen = nonpaid_boundary_seen or free_campaign or executor == "pool"
        if stage is None and not specialty:
            from .model_catalog import is_retired_route
            if is_retired_route(executor, provider, raw.get("model"), raw.get("effort"), raw.get("billing")):
                continue
            matches = known_routes.get((provider, raw.get("model")), ())
            if matches:
                # Reuse the role's selected effort and billing identity in automatic
                # mode. A named revision is not a second admission path.
                if not explicit_first:
                    continue
                if not any(
                    row.enabled and not row.effort_unavailable and row.id not in (exclude_ledger_ids or ())
                    and not model_selection.route_role_banned(
                        raw.get("model"), use, policy, executor=row.executor, provider=provider,
                        source_model=row.model_id, difficulty=purpose_difficulty or difficulty)
                    and (row.route.get("billing") == "paid") == (raw.get("billing") == "paid")
                    and model_ledger.row_route(row, config, registry, effort=raw.get("effort")) is not None
                    for row in matches
                ):
                    continue
        if executor == "api_llm" and provider in {"gemini", "google", "google-genai", "google-gemini"}:
            continue
        if nonpaid_boundary_seen and not free_campaign and not auto_prepaid and executor == "api_llm":
            from src.services.model_roles_service import route_billing_class
            candidate_billing = route_billing_class(config, {**raw, "kind": "llm"})
            if provider == "openrouter" and raw.get("billing") != "paid":
                model = str(raw.get("model") or "").casefold()
                candidate_billing = "free" if model == "openrouter/free" or model.endswith(":free") else "paid"
            if candidate_billing == "paid":
                continue
        if not executor:
            raise ValueError("route has no executor")
        from .team_composition import harness_paused
        if harness_paused(config, str(executor), provider):
            continue
        if not specialty and isinstance(enabled, (list, tuple)) and route_id(str(executor), provider) not in enabled:
            continue
        options = _safe_options(raw.get("options") or {})
        for reserved in ("route_billing", "campaign", "billing", "paid_permitted", "free_guarded",
                         "balance_priority", "balance_reserved", "balance_quota_source", "balance_effective_score",
                         "quality_floor", "quality_exempt", "quality_score", "prepaid_auto", "gemini_credit_auto", ROUTE_STAGE_OPTION, LEDGER_OPTION):
            options.pop(reserved, None)
        entry = RouteEntry(executor=str(executor), provider=provider, model=raw.get("model"), effort=raw.get("effort"), pool=raw.get("pool") or raw.get("pool_id"), connection_ref=raw.get("connection_ref"), options=options)
        if is_neon_high_pool_route(entry):
            continue
        if (provider in {"opencode-go", "opencode-free-cli", "mistral"} or provider in EXTENSION_PROVIDER_IDS) and not api_route_allowed(config, raw, billing_policy):
            continue
        campaign_supported = False
        # edition:personal begin free-team
        if provider == "hiapi":
            campaign_supported = True
            free = free_campaign
            if not api_route_allowed(config, raw, billing_policy):
                continue
            entry = replace(entry, options={**entry.options, "billing": "free" if free else "paid", "route_billing": "free" if free else "paid", "paid_permitted": billing_policy.get("hiapi") == "paid", "free_guarded": free, **({
                "campaign": "hiapi-bf2026",
            } if free else {})})
        # edition:personal end free-team
        if not campaign_supported and "campaign" in raw:
            raise ValueError("campaign is not supported for this provider")
        if provider in {"openai", "openrouter"}:
            entry = replace(entry, options={**entry.options, "route_billing": "paid" if raw.get("billing") == "paid" else None, "billing": "paid" if raw.get("billing") == "paid" else "free"})
        if specialty:
            entry = replace(entry, options={**entry.options, "specialty_team": specialty})
        if stage:
            entry = replace(entry, options={**entry.options, ROUTE_STAGE_OPTION: stage,
                                            **({LEDGER_OPTION: dict(meta)} if isinstance(meta, Mapping) and stage in {"main", "reserve"} else {})})
        if stage and not specialty and difficulty:
            entry = replace(entry, options={**entry.options, "difficulty_tier": difficulty})
        if stage is None and difficulty == "hard" and entry.executor in QUALITY_GATED_EXECUTORS:
            entry = hard_grade(entry, config, tier_role, registry=registry, purpose_vision=purpose_vision,
                               purpose_use=purpose_use)
        if (model_ledger.disabled_for_new_dispatch(config, entry)
                or model_selection.dispatch_block_reason(
                entry.model, use, policy, executor=entry.executor, provider=entry.provider,
                source_model=raw.get("model"),
                difficulty=purpose_difficulty or difficulty, config=config, release=release)):
            continue
        if entry.key() in seen:
            continue
        seen.add(entry.key())
        if free_only_api:
            # Secretary / Librarian light jobs must never use paid APIs.
            if is_neon_high_pool_route(entry):
                continue
            if entry.executor == "api_llm" and entry.options.get("billing") == "paid":
                continue
            if provider in {
                "openai",
                "openrouter",
                # edition:personal begin free-team
                "hiapi",
                # edition:personal end free-team
                "gemini",
                "deepseek",
                "deepinfra",
                "kimi",
                "anthropic",
                # edition:personal begin free-team
                *EXTENSION_PROVIDER_IDS,
                # edition:personal end free-team
            }:
                if not api_route_allowed(config, raw, {}):
                    continue
        if registry is not None:
            try:
                caps = registry.get(entry.executor).capabilities(entry)
            except (KeyError, LookupError):
                continue
            entry = replace(entry, options={**entry.options, "quota_scope": caps.quota_scope, "billing": entry.options.get("billing", caps.billing)})
            if entry.executor == "api_llm":
                paid = billing_policy.get(str(provider), "free") == "paid"
                check_policy = raw.get("billing") == "paid" or (
                    not specialty and setting(config, "agent_jobs.provider_billing") is not None
                )
                if check_policy and not api_route_allowed(config, {"provider": provider, "model": entry.model, "billing": raw.get("billing"), **({"campaign": raw["campaign"]} if "campaign" in raw else {})}, billing_policy):
                    continue
                entry = replace(entry, options={**entry.options, "paid_permitted": paid,
                                                "free_guarded": entry.options.get("billing") == "free",
                                                "billing": entry.options.get("billing", caps.billing)})
        if auto_prepaid:
            entry = replace(entry, options={**entry.options, "prepaid_auto": True,
                            "billing": "paid", "route_billing": "paid", "paid_permitted": True,
                            "free_guarded": False})
        entries.append(entry)
    aliases = {"model_unavailable": "unavailable", "provider_unavailable": "unavailable", "connect_timeout": "timeout_pre_effect"}
    # Without a saved identity policy the default includes timeout_pre_effect;
    # timeout after side effects started (``timeout``) never falls back.
    classes = DEFAULT_FALLBACK_CLASSES
    if fallback is not None:
        normalized = set()
        for value in fallback:
            try:
                normalized.add(FailureClass(aliases.get(value, value)))
            except (ValueError, TypeError):
                logger.warning("Ignoring unknown route fallback class: %r", value)
        classes = frozenset(normalized)
    if dedicated_routes is not None:
        classes &= special_routes.current().fallback_on
    # Automatic paid fallback requires the owner's explicit paid policy,
    # not wallet observations; ordinary free-only chains stay protected.
    has_prepaid = any(e.options.get("prepaid_auto") is True for e in entries)
    return RoutePlan(entries, classes, False if free_only_api else bool(allow_paid or has_prepaid))


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [str(item) for item in value if str(item)] if isinstance(value, (list, tuple, set, frozenset)) else []


def required_workspace_checks(requirements: Mapping[str, Any]) -> set[str]:
    from .executors.external_agent_files import WORKSPACE_CHECK_TOOLS
    return set(_names(requirements.get("required_tools"))) & WORKSPACE_CHECK_TOOLS


def plan_to_json(plan: RoutePlan) -> dict[str, Any]:
    return {"entries": [asdict(entry) for entry in plan.entries], "fallback_on": [x.value for x in sorted(plan.fallback_on, key=lambda x: x.value)], "allow_paid_fallback": plan.allow_paid_fallback}


def plan_from_json(value: Mapping[str, Any]) -> RoutePlan:
    return RoutePlan([RouteEntry(**item) for item in value.get("entries", [])], frozenset(FailureClass(x) for x in value.get("fallback_on", [])), bool(value.get("allow_paid_fallback")))


#: Error text of an Attempt that failed in the browser bridge (src/jobs/executors/failure.py).
TOOL_SIDE_FAILURE_PREFIX = "ブラウザー連携を利用できません"
#: Failure classes counted toward model-level infrastructure holds (allow-list).
INFRA_HOLD_FAILURES = frozenset({"unavailable", "rate_limited", "timeout_pre_effect"})
#: Failure classes counted toward account-level holds (allow-list).
ACCOUNT_HOLD_FAILURES = frozenset({"quota_exhausted", "authentication"})
#: Safety markers for execution-condition failures that are never route faults.
NON_ROUTE_ERROR_MARKERS = (
    "工程未完了",
    "Unknown or unauthorized Agent for step",
    "resource_discovery_required",
)
#: Free-route admission codes meaning "this route is not ready yet": the usage
#: observation that admission needs is missing or stale (for example right
#: after a restart) and heals once a fresh observation arrives.  They are never
#: route faults: they neither start nor extend the escalating hold, and only
#: keep the route out of selection for ROUTE_NOT_READY_BACKOFF.
# Browser setup before submission also has an independent readiness check.
ROUTE_NOT_READY_ERROR_CODES = (
    "complimentary_usage_observation_unavailable",
    # edition:personal begin personal-ai
    "gemini_web_not_ready",
    # edition:personal end personal-ai
)
#: Fixed back-off after a not-ready failure.  It stays inside the 180 s
#: observation window and above the 60 s minimum age at which the next
#: reservation refreshes the observation again.
ROUTE_NOT_READY_BACKOFF = timedelta(seconds=120)
HOLD_LOOKBACK = timedelta(days=14)
INFRA_HOLD_LOOKBACK = timedelta(hours=24)
INFRA_HOLD_BASE = timedelta(minutes=10)
INFRA_HOLD_MAX = timedelta(hours=6)
#: What a run says whose model stayed too busy. That passes within minutes, so the rest does not grow to hours.
TOO_BUSY = "混み合っていて、待っても順番が来ませんでした。"
BUSY_HOLD_MAX = timedelta(minutes=20)
#: A refusal comes within this time. A run that still goes on after it shows that the model works again.
TRIAL_TIME = timedelta(minutes=5)
ACCOUNT_HOLD_BASE = timedelta(minutes=30)
ACCOUNT_HOLD_MAX = timedelta(hours=24)
#: Several cards that were turned away at once met one refusal, not one after another.
ONE_REFUSAL = timedelta(minutes=5)
RESET_HOLD_MAX = timedelta(days=14)
#: A model its provider does not serve is held from the first refusal. It does
#: not exceed INFRA_HOLD_LOOKBACK, after which the row leaves the history.
ROUTE_NOT_FOUND_HOLD = INFRA_HOLD_LOOKBACK
_HISTORY_TTL = 30.0
# Cache is per SQLAlchemy engine; it never mixes independent databases.
_history_cache: dict[Any, tuple[float, "RouteHistory"]] = {}


@dataclass(frozen=True)
class RouteHold:
    key: tuple
    until: datetime          # naive UTC
    reason: str              # failure_class
    failures: int            # 連続して数えた回数
    last_failure_at: datetime
    known_reset: bool = False
    # A short not-ready back-off: not a counted failure, never announced as a hold.
    transient: bool = False
    # A shared free budget could not admit the request. Some remaining budget
    # is no proof the next request fits, so observed quota does not end it.
    budget_window: bool = False
    # The provider does not serve the model: not even the all-held rescue uses it.
    gone: bool = False


@dataclass
class WorkSample:
    """Newest outcome per independent job, from the same persisted rows as the holds."""
    jobs: set[str] = field(default_factory=set)
    successes: int = 0
    errors: dict[str, int] = field(default_factory=dict)
    durations: list[float] = field(default_factory=list)

    def add(self, row: Any, error: str | None) -> None:
        job = str(row.job_id)
        if job in self.jobs or len(self.jobs) >= 100:
            return
        self.jobs.add(job)
        if error:
            self.errors[error] = self.errors.get(error, 0) + 1
        else:
            self.successes += 1
            if (start := getattr(row, 'started_at', None)) and row.ended_at > start:
                self.durations.append((row.ended_at - start).total_seconds())

    def summary(self) -> dict[str, Any]:
        from statistics import median

        return {"jobs": len(self.jobs), "successes": self.successes, "errors": dict(self.errors),
                "median_seconds": median(self.durations) if self.durations else None}


@dataclass
class RouteHistory:
    work: dict[tuple, WorkSample] = field(default_factory=dict)
    attempts_7d: dict[tuple[str, str | None], int] = field(default_factory=dict)
    holds: dict[tuple, RouteHold] = field(default_factory=dict)
    #: Failures in a row since the last success, by the same keys.
    failures: dict[tuple, int] = field(default_factory=dict)


#: When a tiny request beside the work got an answer from a route that had failed. What failed before counts no more.
_answered: dict[tuple, datetime] = {}


def note_answer(entry: RouteEntry, owner_user_id: Any) -> None:
    for key in _hold_keys(entry, owner_user_id):
        _answered[key] = datetime.utcnow()
    invalidate_route_history()


def invalidate_route_history() -> None:
    """Clear the in-process route history cache immediately."""
    _history_cache.clear()


ROUTE_HEALTH_RESET_KEY = "agent_jobs.route_health_reset_at"


def route_health_resets(config: Any) -> dict[str, Any]:
    """The recorded route-health resets (target -> UTC ISO), or an empty map."""
    value = _config_value(config, ROUTE_HEALTH_RESET_KEY, {}) if config is not None else {}
    return dict(value) if isinstance(value, Mapping) else {}


def _reset_threshold(resets: Mapping[str, Any], *targets: str) -> Any:
    """The latest reset time among ``targets`` (naive UTC), or None."""
    from datetime import timezone
    best = None
    for target in targets:
        raw = resets.get(str(target))
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        if best is None or parsed > best:
            best = parsed
    return best


def clear_route_health(config: Any, targets: Iterable[str] | None) -> dict[str, str]:
    """Clear the failure penalty of ``targets`` after their settings were fixed.

    Records ``route_health_reset_at`` for every target (the run history itself is
    never rewritten; ``_route_history`` simply stops counting runs that ended at
    or before the reset), drops the observed quota exhaustion and the probe's
    exhausted state, and invalidates the in-process caches.  Returns the new
    reset map so the caller can persist it.
    """
    from datetime import timezone
    from . import quota_probe, quota_status
    names = [str(target) for target in (targets or []) if str(target or "").strip()]
    # A reset older than the history that is read has no effect any more.
    oldest = (datetime.now(timezone.utc) - HOLD_LOOKBACK).isoformat()
    resets = {str(key): str(value) for key, value in route_health_resets(config).items() if str(value) >= oldest}
    now_iso = datetime.now(timezone.utc).isoformat()
    for name in names:
        resets[name] = now_iso
        try:
            quota_status.clear_observed_exhaustion(name)
        except Exception:
            logger.debug("quota exhaustion clear failed for %s", name, exc_info=True)
        try:
            quota_probe.clear_exhausted(name)
        except Exception:
            logger.debug("quota probe clear failed for %s", name, exc_info=True)
    _history_cache.clear()
    _observation_cache.clear()
    _score_reads.clear()
    if config is not None and names:
        setter = getattr(config, "set", None)
        if isinstance(config, dict):
            node = config.setdefault("agent_jobs", {})
            if isinstance(node, dict):
                node["route_health_reset_at"] = dict(resets)
        elif callable(setter):
            try:
                setter(ROUTE_HEALTH_RESET_KEY, dict(resets))
            except Exception:
                logger.debug("route health reset could not be mirrored to config", exc_info=True)
    return resets


_SCORE_TTL = 300.0
_observation_cache: dict[Any, tuple[float, dict[tuple[str, str], dict[str, int]]]] = {}
_score_reads: dict[tuple[asyncio.AbstractEventLoop, Any], asyncio.Task] = {}
# Quota, authentication, cancellation, permission and unrelated tools are
# admission/operational outcomes, not evidence of model or harness aptitude.
SCORE_HARNESS_FAILURES = frozenset({"unavailable", "timeout", "timeout_pre_effect"})


# Ranking follows the configured performance score. Run outcomes and
# leader/review verdicts are kept as observations for the screens only:
# an execution failure is a harness or provider problem handled by fallback
# and holds, and an implementation verdict depends on the leader that judged
# it, so neither is evidence that moves a model's score.


async def score_observations(session: Any) -> dict[tuple[str, str], dict[str, int]] | None:
    """Measured 30-day evidence, cached for five minutes; None means unavailable."""
    import time
    from sqlalchemy.ext.asyncio import AsyncEngine

    key = session.get_bind() if hasattr(session, "get_bind") else None
    cached = _observation_cache.get(key)
    if cached and time.monotonic() - cached[0] < _SCORE_TTL:
        return cached[1]
    # Only detached reads may outlive the caller's session. A cancelled Step
    # must not cancel a scan shared by other Jobs on this engine.
    engine = getattr(session, "bind", None)
    if key is None or not isinstance(engine, AsyncEngine):
        return await _read_score_observations(session)
    flight = (asyncio.get_running_loop(), key)

    async def load():
        try:
            result = await _read_score_observations(SimpleNamespace(bind=engine))
            if result is not None and _score_reads.get(flight) is asyncio.current_task():
                _observation_cache[key] = (time.monotonic(), result)
            return result
        finally:
            if _score_reads.get(flight) is asyncio.current_task():
                _score_reads.pop(flight)

    task = _score_reads.get(flight)
    if task is None:
        task = _score_reads[flight] = asyncio.create_task(load())
    return await asyncio.shield(task)


async def _read_score_observations(session: Any) -> dict[tuple[str, str], dict[str, int]] | None:
    try:
        from sqlalchemy import select, and_, case, or_
        from src.memory.models import AgentRun
        from .model_catalog_data import RETIRED_IDENTITIES
        from .model_ledger import DEFAULT_LEDGER
        since = datetime.utcnow() - timedelta(days=30)
        desk_by_model = {}
        for row in DEFAULT_LEDGER:
            key_pair = (row.route.get("provider"), row.route.get("model"))
            desk_by_model.setdefault(key_pair, []).append(row.id)
        # Historical desk receipts without IDs remain attributable to retired
        # routes. They are never added to the dispatch inventory.
        for ident, (_, _, provider, model) in RETIRED_IDENTITIES.items():
            desk_by_model.setdefault((provider, model), []).append(ident)
        async with _detached_read(session) as read:
            desk = AgentRun.run_type == "aoidots_inference"
            runs = (await read.execute(
                select(AgentRun.route_json["options"][LEDGER_OPTION].label("ledger"),
                       AgentRun.status, AgentRun.failure_class, AgentRun.executor_id,
                       AgentRun.error, AgentRun.run_type, AgentRun.provider,
                       case((desk, AgentRun.run_metadata["requested_model"].as_string())).label("requested_model"),
                       case((desk, AgentRun.run_metadata["provider_response_models"])).label("response_models"),
                       AgentRun.result["evidence"]["model_substituted"].as_boolean().label("model_substituted"))
                .where(AgentRun.ended_at >= since, or_(
                    and_(AgentRun.work_item_attempt.is_not(None), AgentRun.executor_id.is_not(None)),
                    and_(AgentRun.run_type == "aoidots_inference",
                         AgentRun.run_metadata["role"].as_string() == "desk")))
                .order_by(AgentRun.ended_at, AgentRun.created_at))).all()
        counts: dict[tuple[str, str], list[int]] = {}
        for run in runs:
            meta = run.ledger if isinstance(run.ledger, Mapping) else {}
            if not meta.get("id") or not meta.get("use"):
                # Historical desk telemetry lacked the ledger ID. Count it only
                # when the requested provider/model identifies a single row.
                if run.run_type != "aoidots_inference":
                    continue
                matches = desk_by_model.get((run.provider, run.requested_model), [])
                if len(matches) != 1:
                    continue
                meta = {"id": matches[0], "use": "desk"}
            ident = (str(meta["id"]), str(meta["use"]))
            bucket = counts.setdefault(ident, [0, 0, 0, 0])
            substituted = run.model_substituted is True
            if not substituted and run.run_type == "aoidots_inference":
                # Desk inference records the requested model and the observed ones in its metadata.
                from src.llm.provider_extensions import substituted_any
                substituted = substituted_any(run.provider, run.requested_model, run.response_models)
            if substituted:
                # The service answered with a different model than the row's: another model's output is
                # not evidence about this row, in either direction.
                bucket[3] += 1
                continue
            if run.status == "succeeded":
                bucket[0] += 1
            elif run.status == "failed" and run.failure_class == FailureClass.INVALID_OUTPUT.value:
                bucket[1] += 1
            elif (run.status == "failed" and run.failure_class in SCORE_HARNESS_FAILURES
                  # edition:personal begin personal-ai
                  and not (run.executor_id == "muse" and run.error == "thread_binding_unsafe")
                  # edition:personal end personal-ai
                  and not str(run.error or "").startswith(TOOL_SIDE_FAILURE_PREFIX)
                  and route_not_ready_code(run.failure_class, run.error) is None):
                bucket[2] += 1
            else:
                bucket[3] += 1
        result = {}
        for ident, (success, invalid, failures, excluded) in counts.items():
            result[ident] = {
                "successes": success, "invalid_outputs": invalid, "harness_failures": failures, "excluded": excluded,
                "samples": success + invalid, "harness_samples": success + invalid + failures,
                # Observations only; they never change the ranking score.
                "quality_delta": 0, "harness_delta": 0, "delta": 0,
            }
    except Exception:
        logger.debug("Score observations unavailable", exc_info=True)
        return None
    return result


def _to_naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _norm_owner(user_id: Any) -> str | None:
    if user_id is None:
        return None
    text = str(user_id)
    return text if text else None


def _model_hold_key(user_id: Any, executor_id: Any, provider: Any, model: Any, quota_scope: Any = None) -> tuple:
    """Keyed by the planned route (what selection sees), not by the model a pool resolved."""
    name = str(model or "")
    if executor_id == "pool" and quota_scope:
        # Separate pools can share the same planned model name.
        name = f"{name}@{quota_scope}"
    return ("model", _norm_owner(user_id), str(executor_id or ""), str(provider or ""), name)


def _planned_route_columns() -> tuple:
    from sqlalchemy import func
    from src.memory.models import AgentRun

    return (func.coalesce(AgentRun.route_json["options"]["provider"].as_string(),
                          AgentRun.route_json["provider"].as_string()).label("route_provider"),
            AgentRun.route_json["model"].as_string().label("route_model"))


def _account_hold_key(user_id: Any, executor_id: Any, quota_scope: Any, model: Any) -> tuple:
    from . import quota_status

    exec_str = str(executor_id or "")
    scope_str = str(quota_scope or "")
    # edition:personal begin free-team
    if (exec_str == "api_llm" and scope_str == "openrouter"
            and (model == "openrouter/free" or str(model).endswith(":free"))):
        scope_str = "free-team:openrouter-free-rpd,openrouter-free-rpm"
    # edition:personal end free-team
    ident = scope_str if exec_str == "api_llm" else exec_str
    family = quota_status._antigravity_family(str(model or "")) if exec_str == "antigravity" else None
    if quota_status.model_specific_limit(ident, model, "", {}):
        family = model
    return ("account", _norm_owner(user_id), exec_str, scope_str, family)


def allowance_key(executor: str, scope: str | None, model: str | None) -> tuple | None:
    """Same partition as provider holds, within a single owner's route plan."""
    return _account_hold_key(None, executor, scope, model) if scope else None


def route_allowance(entry: RouteEntry) -> tuple | None:
    return allowance_key(entry.executor, entry.options.get("quota_scope"), entry.model)


def _reset_for_run(resets: Mapping[str, Any], executor_id: str, provider: str, quota_scope: str | None) -> datetime | None:
    if not resets:
        return None
    from .team_composition import route_id

    scope = str(quota_scope or "")
    targets = [executor_id, scope, route_id(executor_id, scope or None)]
    if provider:
        targets.extend([provider, route_id(executor_id, provider)])
    # edition:personal begin free-team
    if scope.startswith("free-team:"):
        parts = [part.strip() for part in scope[len("free-team:"):].split(",") if part.strip()]
        targets.extend(parts)
        targets.extend(dict.fromkeys(part.split("-", 1)[0] for part in parts))
    # edition:personal end free-team
    return _reset_threshold(resets, *targets)


def _is_truthy_flag(value: Any) -> bool:
    if value is True:
        return True
    if value is False or value is None:
        return False
    if isinstance(value, (int, float)):
        return value == 1
    return str(value).strip().casefold() == "true"


def _is_truthy_blocked(value: Any) -> bool:
    if value is None or value is False:
        return False
    if value is True:
        return True
    text = str(value).strip().casefold()
    return bool(text) and text not in {"false", "0", "none", "null"}


def _parse_retry_after(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


def _row_result_fields(row: Any) -> tuple[bool, bool, str | None, float | None, str | None]:
    result = getattr(row, "result", None)
    if isinstance(result, Mapping):
        empty = _is_truthy_flag(result.get("provider_empty_response"))
        blocked = _is_truthy_blocked(result.get("provider_quota_blocked"))
        quota_reset_at = result.get("quota_reset_at")
        retry_after = _parse_retry_after(result.get("retry_after_seconds"))
        diagnostic = result.get("diagnostic")
        return (
            empty,
            blocked,
            str(quota_reset_at) if quota_reset_at is not None else None,
            retry_after,
            str(diagnostic) if diagnostic is not None else None,
        )
    empty = _is_truthy_flag(getattr(row, "provider_empty_response", None))
    blocked = _is_truthy_blocked(getattr(row, "provider_quota_blocked", None))
    quota_reset_at = getattr(row, "quota_reset_at", None)
    retry_after = _parse_retry_after(getattr(row, "retry_after_seconds", None))
    diagnostic = getattr(row, "diagnostic", None)
    return (
        empty,
        blocked,
        str(quota_reset_at) if quota_reset_at is not None else None,
        retry_after,
        str(diagnostic) if diagnostic is not None else None,
    )


def _resolve_reset_at(
    *,
    ended_at: datetime,
    failure_class: str,
    executor_id: str,
    provider: str,
    model: str,
    quota_scope: str | None,
    error: str,
    result_dict: dict[str, Any],
    statuses: Mapping[str, Any],
    now_utc: datetime,
    billing: str | None = None,
) -> datetime | None:
    from . import quota_status
    from .team_composition import route_id

    if failure_class not in {"quota_exhausted", "rate_limited"}:
        return None
    ns = SimpleNamespace(
        ended_at=ended_at,
        failure_class=failure_class,
        quota_scope=quota_scope,
        error=error,
        result=result_dict,
    )
    extracted = _to_naive_utc(quota_status._extract_run_reset_at(ns))
    if statuses and failure_class == "quota_exhausted":
        ident = route_id(executor_id, provider or None)
        current = quota_status.for_route(statuses, ident, model, billing=billing, now=now_utc)
        failed = _to_naive_utc(getattr(current, "recovery_failed_at", None))
        deadline = _to_naive_utc(getattr(current, "exhausted_until", None))
        if failed and failed > ended_at and deadline and deadline > failed:
            return max(deadline, extracted or deadline)
    if extracted is not None and extracted > ended_at:
        return extracted
    if statuses:
        ident = route_id(executor_id, provider or None)
        inferred_billing = billing
        if inferred_billing is None:
            scope_str = str(quota_scope or "")
            if "free" in scope_str.casefold():
                inferred_billing = "free"
        status = quota_status.for_route(statuses, ident, model or None, billing=inferred_billing, now=now_utc)
        if status is not None:
            exhausted_until = _to_naive_utc(getattr(status, "exhausted_until", None))
            if exhausted_until is not None and exhausted_until > ended_at:
                return min(exhausted_until, ended_at + RESET_HOLD_MAX)
            # A rolling reset for an available pool belongs to the next
            # window. It cannot extend an old failure into that window.
            if (failure_class == "quota_exhausted" and status.source == "measured"
                    and status.used_ratio is not None and status.used_ratio >= 1):
                resets_at = _to_naive_utc(getattr(status, "resets_at", None))
                if resets_at is not None and resets_at > ended_at:
                    return min(resets_at, ended_at + RESET_HOLD_MAX)
    return None


def route_not_ready_code(failure_class: Any, error: Any) -> str | None:
    """The not-ready admission code of a failed run, or None for any other failure."""
    if failure_class != "unavailable":
        return None
    text = str(error or "")
    return next((code for code in ROUTE_NOT_READY_ERROR_CODES if code in text), None)


def _collect_hold_stats(
    rows: Iterable[Any],
    *,
    now: datetime,
    resets: Mapping[str, Any] | None = None,
    statuses: Mapping[str, Any] | None = None,
    answered: Mapping[tuple, datetime] | None = None,
    work: dict[tuple, WorkSample] | None = None,
) -> tuple[dict[tuple, RouteHold], dict[tuple, int]]:
    now_naive = _to_naive_utc(now) or datetime.utcnow()
    now_utc = now_naive.replace(tzinfo=timezone.utc)
    from . import provider_plans
    changed = {key: datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None)
               for key in ("antigravity", "gemini_web") if (stamp := provider_plans.changed_at(key))}
    reset_map = resets or {}
    status_map = statuses or {}
    infra_cutoff = now_naive - INFRA_HOLD_LOOKBACK

    def over(key: tuple, at: datetime) -> bool:
        return key in closed_keys or at <= (answered or {}).get(key, datetime.min)

    closed_keys: set[tuple] = set()
    # model_stats[key] = [count, last_failure_at, latest_reason, max_retry_after_until, latest_is_budget, gone]
    model_stats: dict[tuple, list[Any]] = {}
    # account_stats[key] = [count, last_failure_at, latest_reason, known_reset_until, oldest_counted_failure_at]
    account_stats: dict[tuple, list[Any]] = {}
    # not_ready[model_key] = (latest not-ready failure, its code)
    not_ready: dict[tuple, tuple[datetime, str]] = {}

    free_deadline: RouteHold | None = None
    deadlines: dict[tuple, RouteHold] = {}
    repeated_faults: set[tuple] = set()
    if work is None:
        work = {}
    for row in rows:
        executor_id = getattr(row, "executor_id", None)
        ended_at = _to_naive_utc(getattr(row, "ended_at", None))
        if not executor_id or ended_at is None:
            continue
        user_id = getattr(row, "user_id", None)
        provider = str(getattr(row, "provider", None) or "")
        model = str(getattr(row, "model", None) or "")
        quota_scope = getattr(row, "quota_scope", None)
        status = getattr(row, "status", None)
        failure_class = getattr(row, "failure_class", None)
        error = str(getattr(row, "error", None) or "")
        result_fields = getattr(row, "result", None)
        card_stop = (result_fields.get("card_stop") if isinstance(result_fields, Mapping)
                     else getattr(row, "card_stop", None))
        job_id = getattr(row, "job_id", None)
        card_failure = card_stop in {"step_limit", "timeout", "timeout_pre_effect", "unavailable", "empty", "invalid_output", "permanent"}

        gone = (getattr(row, "route_model", None) or model) == model and _is_truthy_blocked(
            result_fields.get("route_not_found") if isinstance(result_fields, Mapping)
            else getattr(row, "route_not_found", None))
        if (gone or failure_class == "quota_exhausted") and executor_id in changed and ended_at < changed[executor_id]:
            continue
        threshold = _reset_for_run(reset_map, str(executor_id), provider, quota_scope)
        if threshold is not None and ended_at <= threshold:
            if failure_class not in ("rate_limited", "quota_exhausted"):
                continue
            # A settings refresh is not permission to retry before a provider deadline.
            _, _, explicit_reset, explicit_wait, _ = _row_result_fields(row)
            if not (explicit_reset or explicit_wait):
                continue

        model_key = _model_hold_key(user_id, executor_id, getattr(row, "route_provider", None) or provider,
                                    getattr(row, "route_model", None) or model, quota_scope)
        account_key = _account_hold_key(user_id, executor_id, quota_scope, model)

        evidence = result_fields.get("evidence") if isinstance(result_fields, Mapping) else None
        substituted = (evidence.get("model_substituted") if isinstance(evidence, Mapping)
                       else getattr(row, "model_substituted", False))
        sample = None
        if job_id and not substituted and not gone:
            sample = work.setdefault((model_key, quota_scope), WorkSample())

        if status == "succeeded":
            if substituted:
                continue
            if sample is not None:
                sample.add(row, None)
            closed_keys.add(model_key)
            closed_keys.add(account_key)
            continue
        if status == "interrupted":
            # AoiTalk restart interruptions and planned checkpoints do not count as route failures.
            if not card_failure:
                continue
        elif status != "failed":
            continue
        # edition:personal begin personal-ai
        if executor_id == "muse" and error == "thread_binding_unsafe":
            continue
        # edition:personal end personal-ai
        if error.startswith(TOOL_SIDE_FAILURE_PREFIX):
            continue
        if any(marker in error for marker in NON_ROUTE_ERROR_MARKERS):
            continue
        not_ready_code = route_not_ready_code(failure_class, error)
        if not_ready_code is not None and not gone:
            # Not a route failure: it neither counts nor breaks a run of real failures.
            if model_key not in closed_keys and model_key not in not_ready:
                not_ready[model_key] = (ended_at, not_ready_code)
            continue

        empty_response, quota_blocked, quota_reset_at, retry_after_seconds, diagnostic = _row_result_fields(row)
        if quota_blocked and executor_id != "codex" and not (retry_after_seconds or quota_reset_at):
            continue
        if failure_class in {"permanent", "tool_denied"} and not gone:
            continue  # A rejected request cannot be repaired by retrying a supposedly sick route.
        if sample is not None and failure_class in {"unavailable", "invalid_output", "timeout_pre_effect", "timeout"}:
            sample.add(row, failure_class)
            if sample.errors.get(failure_class, 0) >= 3 and sample.successes * 2 < len(sample.jobs):
                repeated_faults.add(model_key)
        if failure_class == "authentication" and executor_id == "api_llm":
            if not over(account_key, ended_at):
                deadlines.setdefault(account_key, RouteHold(account_key, datetime.max, "authentication", 1, ended_at, gone=True))
            continue

        is_empty_invalid = failure_class == "invalid_output" and empty_response
        is_infra_class = failure_class in INFRA_HOLD_FAILURES or is_empty_invalid or card_failure
        is_account_class = failure_class in ACCOUNT_HOLD_FAILURES or (
            failure_class == "rate_limited" and bool(quota_scope)
        )
        if not is_infra_class and not is_account_class:
            continue

        is_shared_budget = False
        # edition:personal begin free-team
        is_shared_budget = (
            str(quota_scope or "").startswith("free-team:openai-")
            and ("budget_insufficient" in error or "request_budget_insufficient" in error)
        )
        # edition:personal end free-team

        reset_at: datetime | None = None
        if not is_shared_budget and failure_class in {"quota_exhausted", "rate_limited"}:
            result_dict: dict[str, Any] = {}
            if quota_reset_at is not None:
                result_dict["quota_reset_at"] = quota_reset_at
            if diagnostic is not None:
                result_dict["diagnostic"] = diagnostic
            reset_at = _resolve_reset_at(
                ended_at=ended_at,
                failure_class=str(failure_class),
                executor_id=str(executor_id),
                provider=provider,
                model=model,
                quota_scope=quota_scope,
                error=error,
                result_dict=result_dict,
                statuses=status_map,
                now_utc=now_utc,
                billing=getattr(row, "billing", None),
            )

            if retry_after_seconds:
                try:
                    retry_at = ended_at + timedelta(seconds=retry_after_seconds)
                except OverflowError:
                    retry_at = datetime.max
                reset_at = max(reset_at or retry_at, retry_at)

        # Share only explicit provider limits. A concurrent success or a
        # shorter later limit cannot cancel an outstanding Retry-After.
        if (executor_id == "opencode_free" and quota_reset_at is not None
                and reset_at is not None and reset_at > now_naive
                and (free_deadline is None or reset_at > free_deadline.until)):
            free_deadline = RouteHold(key=("shared", "opencode:free"), until=reset_at,
                                      reason=str(failure_class), failures=1,
                                      last_failure_at=ended_at, known_reset=True)
        if reset_at is not None or (is_account_class and not is_shared_budget):
            if failure_class in {"quota_exhausted", "rate_limited"}:
                from . import quota_status
                from .team_composition import route_id
                details = getattr(row, "result", None) or {
                    "diagnostic": diagnostic, "quota_limit_scope": getattr(row, "quota_limit_scope", None)}
                if quota_status.model_specific_limit(route_id(str(executor_id), provider), model, error, details):
                    account_key = model_key
            if reset_at and reset_at > now_naive and (quota_reset_at or retry_after_seconds or failure_class == "rate_limited"):
                previous = deadlines.get(account_key)
                if not previous or previous.until < reset_at:
                    deadlines[account_key] = RouteHold(account_key, reset_at, str(failure_class), 1, ended_at, known_reset=True)
            if over(account_key, ended_at):
                continue
            stat = account_stats.get(account_key)
            if stat is None:
                account_stats[account_key] = [1, ended_at, str(failure_class), reset_at, ended_at]
            else:
                if stat[4] - ended_at >= ONE_REFUSAL:
                    stat[0], stat[4] = stat[0] + 1, ended_at
                if reset_at is not None and reset_at > stat[1]:
                    if stat[3] is None or reset_at > stat[3]:
                        stat[3] = reset_at
        else:
            if over(model_key, ended_at) or ended_at < infra_cutoff:
                continue
            retry_until = (
                ended_at + min(RESET_HOLD_MAX, timedelta(seconds=retry_after_seconds))
                if retry_after_seconds is not None
                else None
            )
            if gone:
                retry_until = max(retry_until or ended_at, ended_at + ROUTE_NOT_FOUND_HOLD)
            stat = model_stats.get(model_key)
            reason_label = str(failure_class or card_stop or "unavailable")
            if stat is None:
                jobs = {str(job_id)} if job_id is not None else set()
                model_stats[model_key] = [
                    1,
                    ended_at,
                    reason_label,
                    retry_until,
                    is_shared_budget,
                    gone,
                    str(error or "").startswith(TOO_BUSY),
                    jobs,
                ]
            else:
                if job_id is None or str(job_id) not in stat[7]:
                    stat[0] += 1
                    if job_id is not None:
                        stat[7].add(str(job_id))
                stat[5] = stat[5] or gone
                if retry_until is not None and (stat[3] is None or retry_until > stat[3]):
                    stat[3] = retry_until

    holds: dict[tuple, RouteHold] = {}
    if free_deadline is not None:
        holds[free_deadline.key] = free_deadline
    failure_counts: dict[tuple, int] = {}

    for key, (count, last_failure_at, reason, max_retry_until, budget, gone, too_busy, _jobs) in model_stats.items():
        failure_counts[key] = count
        if count < 2 and max_retry_until is None and not budget and reason not in {
                "quota_exhausted", "rate_limited"}:
            continue
        # 連続失敗が長く続いた経路でも timedelta があふれないよう、倍率は上限に届く範囲で止める。
        # 提供元がそのモデルの再試行時刻を示した失敗（NIM の DEGRADED 等）は 1 回目から遮断する。
        backoff = (min(INFRA_HOLD_MAX, INFRA_HOLD_BASE * (2 ** min(count - 2, 16)))
                   if count >= 2 else INFRA_HOLD_BASE)
        if count >= 3 and key in repeated_faults:
            backoff = min(INFRA_HOLD_MAX, backoff * 2)
        until = last_failure_at + (min(backoff, BUSY_HOLD_MAX) if too_busy else backoff)
        if max_retry_until is not None and max_retry_until > until:
            until = max_retry_until
        if budget:
            # The shared daily budget is replenished at 00:00 UTC.
            until = min(until, last_failure_at.replace(hour=0, minute=0, second=0, microsecond=0)
                        + timedelta(days=1))
        if until > now_naive:
            holds[key] = RouteHold(
                key=key,
                until=until,
                reason=reason,
                failures=count,
                last_failure_at=last_failure_at,
                known_reset=False,
                budget_window=budget,
                gone=gone,
            )

    for key, (count, last_failure_at, reason, known_reset_until, _counted) in account_stats.items():
        if known_reset_until is not None and known_reset_until > last_failure_at:
            until = known_reset_until
            known_reset = True  # The allowance is back then. Nothing about the route needs trying out first.
        else:
            failure_counts[key] = count
            # A provider that is only too busy is back sooner than an allowance.
            base, most = (INFRA_HOLD_BASE, INFRA_HOLD_MAX) if reason == "rate_limited" else (ACCOUNT_HOLD_BASE, ACCOUNT_HOLD_MAX)
            backoff = min(most, base * (2 ** min(count - 1, 16)))
            until = last_failure_at + backoff
            known_reset = False
        if until > now_naive:
            holds[key] = RouteHold(
                key=key,
                until=until,
                reason=reason,
                failures=count,
                last_failure_at=last_failure_at,
                known_reset=known_reset,
            )

    # Concurrent successes and synthetic recovery observations do not cancel provider deadlines.
    for key, deadline in deadlines.items():
        if key not in holds or holds[key].until < deadline.until:
            holds[key] = deadline

    # A real hold is never shortened, extended or replaced by a not-ready back-off.
    for key, (not_ready_at, code) in not_ready.items():
        until = not_ready_at + ROUTE_NOT_READY_BACKOFF
        if key in holds or until <= now_naive:
            continue
        holds[key] = RouteHold(
            key=key,
            until=until,
            reason=code,
            failures=0,
            last_failure_at=not_ready_at,
            transient=True,
        )

    return holds, failure_counts


def compute_route_holds(
    rows: Iterable[Any],
    *,
    now: datetime,
    resets: Mapping[str, Any] | None = None,
    statuses: Mapping[str, Any] | None = None,
) -> dict[tuple, RouteHold]:
    """rows は ended_at 降順。成功で区切り、数える失敗だけで連続回数と遮断期限を出す。期限切れは返さない。"""
    holds, _counts = _collect_hold_stats(rows, now=now, resets=resets, statuses=statuses)
    return holds


def _hold_keys(entry: RouteEntry, owner_user_id: Any) -> list[tuple]:
    provider, scope = entry.options.get("provider") or entry.provider, entry.options.get("quota_scope")
    return [_model_hold_key(owner_user_id, entry.executor, provider, entry.model, scope),
            _account_hold_key(owner_user_id, entry.executor, scope, entry.model)]


def hold_for(holds: Mapping[tuple, RouteHold], entry: RouteEntry, owner_user_id: Any, now: datetime,
             *, status: Any = None) -> RouteHold | None:
    """entry のモデル単位キーとアカウント単位キーのうち有効なもの。両方あれば until が遅い方。"""
    from . import quota_status

    if not holds or owner_user_id is None:
        return None
    now_naive = _to_naive_utc(now) or datetime.utcnow()
    keys = _hold_keys(entry, owner_user_id)
    if entry.executor == "opencode_free":
        keys.append(("shared", "opencode:free"))
    candidates = [
        hold for key in keys
        if (hold := holds.get(key)) is not None and hold.until > now_naive
        and not (hold.reason in {"quota_exhausted", "rate_limited"} and not hold.budget_window and not hold.known_reset
                 and quota_status.observed_recovery(status, hold.last_failure_at, now))
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: item.until)


def active_hold(holds: Mapping[tuple, RouteHold], entry: RouteEntry, owner_user_id: Any, now: datetime,
                status: Any) -> RouteHold | None:
    """The hold that still applies: a quota or rate-limit hold ends once recovery is observed."""
    return hold_for(holds, entry, owner_user_id, now, status=status)


async def _route_history(session: Any, config: Any = None) -> RouteHistory:
    import time
    from sqlalchemy import func, or_, select
    from src.memory.models import AgentRun
    from . import quota_status

    key = session.get_bind()
    cached = _history_cache.get(key)
    if cached and time.monotonic() - cached[0] < _HISTORY_TTL:
        return cached[1]
    now = datetime.utcnow()
    resets = route_health_resets(config)
    history = RouteHistory()
    # A failure of a tool the model called (the browser bridge) is not the model route's fault:
    # it must not inflate 7-day attempts or hold the route back for every other job.
    counted = or_(AgentRun.error.is_(None), ~AgentRun.error.like(f"{TOOL_SIDE_FAILURE_PREFIX}%"))
    async with _detached_read(session) as read:
        rows = (await read.execute(
            select(AgentRun.executor_id, AgentRun.quota_scope, func.count())
            .where(AgentRun.created_at >= now - timedelta(days=7), AgentRun.executor_id.is_not(None),
                   AgentRun.work_item_attempt.is_not(None), counted)
            .group_by(AgentRun.executor_id, AgentRun.quota_scope)
        )).all()
        hold_rows = (await read.execute(
            select(
                AgentRun.user_id,
                AgentRun.job_id,
                AgentRun.executor_id,
                AgentRun.provider,
                AgentRun.model,
                AgentRun.quota_scope,
                AgentRun.status,
                AgentRun.failure_class,
                AgentRun.error,
                AgentRun.ended_at,
                AgentRun.created_at,
                AgentRun.started_at,
                AgentRun.result["evidence"]["model_substituted"].as_boolean().label("model_substituted"),
                AgentRun.result["provider_empty_response"].as_boolean().label("provider_empty_response"),
                AgentRun.result["provider_quota_blocked"].as_string().label("provider_quota_blocked"),
                AgentRun.result["quota_reset_at"].as_string().label("quota_reset_at"),
                AgentRun.result["retry_after_seconds"].as_string().label("retry_after_seconds"),
                AgentRun.result["diagnostic"].as_string().label("diagnostic"),
                AgentRun.result["quota_limit_scope"].as_string().label("quota_limit_scope"),
                AgentRun.result["route_not_found"].as_string().label("route_not_found"),
                AgentRun.result["card_stop"].as_string().label("card_stop"),
                *_planned_route_columns(),
            )
            .where(
                or_(AgentRun.ended_at >= now - HOLD_LOOKBACK,
                    # A monthly reset may outlive the reliability window. Keep the explicit
                    # provider evidence; expired deadlines drop out of _collect_hold_stats.
                    AgentRun.failure_class.in_(("rate_limited", "quota_exhausted")) & or_(
                        AgentRun.result["quota_reset_at"].as_string() >= now.date().isoformat(),
                        func.length(AgentRun.result["retry_after_seconds"].as_string()) >= 7)),
                AgentRun.work_item_attempt.is_not(None),
                AgentRun.executor_id.is_not(None),
            )
            .order_by(AgentRun.ended_at.desc(), AgentRun.created_at.desc())
        )).all()
    for executor, scope, count in rows:
        history.attempts_7d[(executor, scope)] = int(count or 0)
    history.holds, history.failures = _collect_hold_stats(
        hold_rows, now=now, resets=resets, statuses=quota_status.cached(), answered=_answered, work=history.work)
    _history_cache[key] = (time.monotonic(), history)
    return history


# Short-lived process-local intent closes the gap between concurrent
# ranking and publication of AgentRun.route_json. This is scheduling advice,
# not an admission lock; provider/resource guards remain authoritative.
from threading import Lock as _RouteIntentLock
_route_intent_lock = _RouteIntentLock()
_route_intents: dict[str, tuple[str, str | None]] = {}
_route_intent_models: dict[str, str | None] = {}


def note_route_assignment(attempt_id: str, entry: RouteEntry) -> None:
    with _route_intent_lock:
        _route_intents[str(attempt_id)] = (entry.executor, entry.options.get("quota_scope"))
        _route_intent_models[str(attempt_id)] = entry.model


def clear_route_assignment(attempt_id: str | None) -> None:
    if attempt_id is not None:
        with _route_intent_lock:
            _route_intents.pop(str(attempt_id), None)
            _route_intent_models.pop(str(attempt_id), None)


async def _running_counts(session: Any, *, pending_attempt_id: str | None = None) -> dict[tuple[str, str | None], int]:
    """Attempts running right now, so parallel cards spread over the routes (never cached)."""
    from sqlalchemy import func, select
    from src.memory.models import AgentRun

    live = AgentRun.run_metadata["engine"].as_string() == "kanban"
    if pending_attempt_id is not None or _route_intents:
        # Deduplicate pending assignments already visible in the database.
        # Capture intents both before and after the detached query: an intent
        # may be published/cleared while the database snapshot is in flight.
        with _route_intent_lock:
            before = dict(_route_intents)
        async with _detached_read(session) as read:
            rows = (await read.execute(
                select(AgentRun.id, AgentRun.executor_id, AgentRun.quota_scope)
                .where(AgentRun.status == "running", AgentRun.executor_id.is_not(None),
                       AgentRun.work_item_attempt.is_not(None), live))).all()
        with _route_intent_lock:
            current = dict(_route_intents)
        assigned = {str(run_id): (executor, scope) for run_id, executor, scope in rows}
        assigned.update(before)
        assigned.update(current)
        assigned.pop(str(pending_attempt_id), None)
        counts: dict[tuple[str, str | None], int] = {}
        for key in assigned.values():
            counts[key] = counts.get(key, 0) + 1
        return counts
    async with _detached_read(session) as read:
        rows = (await read.execute(
            select(AgentRun.executor_id, AgentRun.quota_scope, func.count())
            .where(AgentRun.status == "running", AgentRun.executor_id.is_not(None), AgentRun.work_item_attempt.is_not(None), live)
            .group_by(AgentRun.executor_id, AgentRun.quota_scope))).all()
    return {(executor, scope): int(count or 0) for executor, scope, count in rows}


async def _running_models(session: Any, *, pending_attempt_id: str | None = None) -> dict[tuple[str, str | None, str | None], list[datetime]]:
    """Since when attempts run right now, by (executor, scope, model)."""
    from sqlalchemy import select
    from src.memory.models import AgentRun

    async with _detached_read(session) as read:
        rows = (await read.execute(
            select(AgentRun.id, AgentRun.executor_id, AgentRun.quota_scope, AgentRun.model, AgentRun.route_json, AgentRun.created_at)
            .where(AgentRun.status == "running", AgentRun.executor_id.is_not(None), AgentRun.work_item_attempt.is_not(None),
                   AgentRun.run_metadata["engine"].as_string() == "kanban"))).all()
    found = {str(run_id): ((executor, scope, (route or {}).get("model") or model), at) for run_id, executor, scope, model, route, at in rows}
    with _route_intent_lock:
        for run_id, key in _route_intents.items():
            found.setdefault(run_id, ((*key, _route_intent_models.get(run_id)), datetime.utcnow()))
    if pending_attempt_id is not None:
        found.pop(str(pending_attempt_id), None)
    since: dict[tuple[str, str | None, str | None], list[datetime]] = {}
    for key, at in found.values():
        since.setdefault(key, []).append(at)
    return since


async def balance_route_plan(plan: RoutePlan, session: Any, *, config: Any = None,
                             specialty_team: str | None = None, step_kind: str = "work",
                             route_role: str | None = None, purpose_use: str | None = None,
                             owner_user_id: str | None = None,
                             priorities: Mapping[tuple[str, str], str] | None = None,
                             pending_attempt_id: str | None = None,
                             allocation_role: str | None = None,
                             ranking_difficulty: str | None = None, allow_free_priority: bool = True,
                             diagnostics: bool = False, one_per_allowance: bool = True) -> tuple[RoutePlan, list[dict[str, Any]]]:
    """Re-rank admitted alternatives after health, quota and capability checks.

    Keep the alternatives in the plan. The live dispatcher elects representatives
    after excluding failed models and busy routes. A named pin stays in its slot.
    """
    from . import model_ledger, model_priority, model_selection, quota_status
    from .team_composition import route_id

    if not plan.entries:
        return plan, []

    history = await _route_history(session, config)
    statuses = quota_status.cached()
    now = datetime.now(timezone.utc)
    if priorities is None and owner_user_id:
        rules = await model_priority.load_active_rules_safe(session, owner_user_id, statuses=statuses, now=now)
        priorities = model_priority.active_priority_map(rules, statuses, now)
    # Publish the intent before the next await to close the window between
    # checking capacity and recording a claim for concurrent assignments.
    running = (await _running_counts(session, pending_attempt_id=pending_attempt_id)
               if pending_attempt_id is not None else await _running_counts(session))

    running_models = None
    entries = []
    slots = []
    routes = []
    skipped = []
    events = []
    details = {}
    from .fallback import automatic_paid_fallback_blocked
    for index, entry in enumerate(plan.entries):
        # A dropped free/held route must never expose an unapproved paid head.
        if not diagnostics and automatic_paid_fallback_blocked(plan, index):
            continue
        opts = entry.options
        identity = route_id(entry.executor, opts.get("provider") or entry.provider)
        scope = opts.get("quota_scope")
        mode = opts.get("billing")
        meter = quota_status.for_route(statuses, identity, entry.model, billing=mode, now=now)
        exhausted = quota_status.exhausted(statuses, identity, entry.model, billing=mode, scope=scope, now=now)
        hold = active_hold(history.holds, entry, owner_user_id, now, meter)
        source = meter.source if meter else "unknown"
        if exhausted:
            reset = (meter.exhausted_until or meter.resets_at) if meter else None
            skipped.append({"executor": entry.executor, "model": entry.model,
                            "reset_at": reset.isoformat() if reset else None})
            continue
        # LiveRoutes already checked holds and can explicitly rescue an expired
        # infrastructure backoff. Desk and frozen plans cannot override one.
        if hold and not diagnostics:
            events.append({"reason": "route_hold", "candidates": [
                {"executor": entry.executor, "quota_scope": scope, "held": True, "provider": entry.provider, "model": entry.model,
                 "until": hold.until.isoformat() if hold.until != datetime.max else None, "failure": hold.reason,
                 "spent": hold.reason == "quota_exhausted" or hold.budget_window}]})
            continue
        meta = dict(opts.get(LEDGER_OPTION) or {})
        ledger_id = str(meta.get("id") or "")
        configured = meta.get("concurrency") or model_ledger.concurrency_of(config, identity)
        limit = model_ledger.routing_concurrency(ledger_id, identity, int(configured))
        # Its rest is over. One run finds out whether it works again before the others follow.
        model_key, account_key = _hold_keys(entry, owner_user_id)
        if history.failures.get(account_key, 0) > 1:
            limit = 1
        # Only this model failed, so another model busy on the same account does not keep it waiting.
        trial = history.failures.get(model_key, 0) > 1
        cards = model_ledger.cards_at_once(entry.provider, entry.model)
        if (trial or cards) and not diagnostics:
            if running_models is None:
                running_models = await _running_models(session, pending_attempt_id=pending_attempt_id)
            since = running_models.get((entry.executor, scope, entry.model), [])
            tried_now = trial and any(at > now.replace(tzinfo=None) - TRIAL_TIME for at in since)
            if tried_now or cards and len(since) >= cards:
                if tried_now:
                    events.append({"reason": "route_trial", "candidates": [{"executor": entry.executor, "model": entry.model}]})
                continue
        active = running.get((entry.executor, scope), 0)
        if not diagnostics and not model_ledger.route_capacity_available(active, limit):
            continue
        options = {**opts, "balance_running": active, "balance_concurrency": limit,
                   "balance_quota_source": source, "balance_held": bool(hold),
                   "balance_trial": bool(trial or history.failures.get(account_key, 0) > 1)}
        if ledger_id and opts.get(ROUTE_STAGE_OPTION) in {"main", "reserve"}:
            ids = quota_status.allowance_ids(identity, entry.model, billing=mode, scope=scope)
            expiry = quota_status.surplus_reset(statuses, identity, entry.model, billing=mode, scope=scope, now=now)
            meta.update(executor=identity, allowance_ids=ids,
                        ahead_of_week=quota_status.ahead_of_week(statuses, identity, entry.model, billing=mode, scope=scope, now=now),
                        surplus_reset=expiry.isoformat() if expiry else None)
            use = meta.get("selection_role") or meta.get("use")
            if meta.get("billing_cost") in model_selection.FREE and mode != "paid":
                sample = history.work.get((model_key, scope))
                meta["work_sample"] = (sample or WorkSample()).summary()
            if priorities is not None:
                key = (ledger_id, use)
                meta["priority"] = priorities.get(key) if use != "desk" else None
                meta["priority_order"] = (getattr(priorities, "ranks", {}).get(key)
                                          if meta["priority"] == "prefer" else None)
            tier = ranking_difficulty if ranking_difficulty is not None else opts.get(
                "difficulty_tier", meta.get("quality_difficulty"))
            slots.append(len(entries))
            routes.append({"model": entry.model, "provider": entry.provider, "effort": entry.effort,
                           "billing": mode, "ledger": meta, "slot": len(entries), "tier": tier})
            options[LEDGER_OPTION] = meta
            details[len(entries)] = {
                "executor": entry.executor, "provider": entry.provider, "model": entry.model, "effort": entry.effort,
                **({"route_key": entry.key()} if diagnostics else {}),
                "ledger_id": ledger_id, "quota_scope": scope, "billing": mode, "quota_exhausted": False,
                "source": source, "used_ratio": meter.used_ratio if meter else None,
                "resets_at": meter.resets_at.isoformat() if meter and meter.resets_at else None,
                "held": bool(hold), "held_until": hold.until.isoformat() if hold else None,
                "running": active, "concurrency": limit,
                "attempts_7d": history.attempts_7d.get((entry.executor, scope), 0),
            }
        entries.append(replace(entry, options=options))

    if skipped:
        events.append({"_event_type": "route_skipped_quota_exhausted", "skipped": skipped, "route_cursor": 0})
    if routes:
        if one_per_allowance and not diagnostics:
            routes, pointless = model_selection.one_per_allowance(routes, model_selection.settings(config), priorities)
            if pointless:
                events.append({"reason": "same_allowance", "candidates": [
                    {"ledger_id": route["ledger"]["id"], "model": route["model"]} for route in pointless]})
        ordered = model_selection.order(routes, priorities=priorities, allow_free_priority=allow_free_priority)
        original = list(entries)
        candidates = []
        for target, route in zip(slots, ordered):
            index = route["slot"]
            entry = original[index]
            meta = route[LEDGER_OPTION]
            entries[target] = replace(entry, options={
                **entry.options, LEDGER_OPTION: meta, ROUTE_STAGE_OPTION: meta["stage"],
            })
            candidates.append({**meta, **details[index]})
        for unused in reversed(slots[len(ordered):]):
            del entries[unused]
        if candidates:
            events.append({"group": "ledger", "use": candidates[0].get("use"),
                           "allocation_role": allocation_role, "candidates": candidates})
    if pending_attempt_id is not None:
        ready = next((entry for entry in entries if model_ledger.route_capacity_available(
            entry.options["balance_running"], entry.options["balance_concurrency"])), None)
        if ready:
            note_route_assignment(pending_attempt_id, ready)
    return replace(plan, entries=entries), events
