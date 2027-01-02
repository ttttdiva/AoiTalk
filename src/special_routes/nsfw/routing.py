"""Resolve AoiDots' opt-in use of the existing NSFW team."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.jobs import model_ledger
from src.jobs.harness_routes import executor_id_for_provider
from src.jobs.team_composition import api_route_allowed, setting

TEAM = "nsfw"


def selected_routes(
    config: Any,
    *,
    privacy_mode: str,
    registry: Any = None,
    provider_rows: list[dict] | None = None,
    management_role: str | None = None,
    free_only_api: bool = False,
    local_only: bool = False,
    priorities: Mapping | None = None,
) -> list[dict]:
    """Intersect the configured specialty team with the current surface's restrictions."""
    from src.jobs.team_detection import detect_providers
    from src.llm.manager import TARGET_CLIENT_PROVIDERS
    from src.services.model_roles_service import route_billing_class

    from src.aoidots.control_plane import settings

    teams = setting(config, "agent_jobs.specialty_teams", {})
    team = teams.get(TEAM) if isinstance(teams, Mapping) else None
    if not isinstance(team, Mapping):
        return []

    rows = provider_rows if provider_rows is not None else detect_providers(config, registry)
    available = [row["id"] for row in rows
                 if row.get("_specialty_local_available" if row["id"] == "local_llm" else "available") is True]
    billing = setting(config, "agent_jobs.provider_billing", {}) or {}
    local_route = team.get("local_route")
    policy = settings(config)
    # The mode switch controls admission, not the global harness inventory.
    # Specialty mode must never use the ordinary local model or cross into the
    # opposite execution domain. A conflicting local-only privacy rule fails closed.
    local_mode = policy.mode == "local"
    local_only = local_only or privacy_mode == "local_only" or local_mode
    plain = management_role == "desk"

    candidates = model_ledger.candidate_routes(
        config, "work", "standard", specialty=TEAM, registry=registry,
        billing=billing, campaign_budget_available=True, priorities=priorities,
        exclude_exhausted=True, enabled=available,
    )
    routes = []
    for route in candidates:
        provider = route["provider"]
        executor = executor_id_for_provider(provider)
        if not model_ledger.route_enabled(config, executor, provider, route["model"]):
            continue
        if executor == "local_llm":
            if not local_mode:
                continue
            if (not isinstance(local_route, Mapping) or local_route.get("provider") != provider
                    or local_route.get("model") != route["model"]):
                continue
        elif local_only:
            continue
        elif privacy_mode == "protected" and executor != "api_llm":
            # These CLI/GUI adapters do not implement a protected outbound turn.
            continue

        if executor == "pool" or (plain and provider not in TARGET_CLIENT_PROVIDERS):
            continue
        billing_class = route_billing_class(config, route)
        # A stored fallback flag is not permission to meter autonomous work.
        if billing_class == "paid":
            continue
        if executor == "api_llm" and not api_route_allowed(config, route, billing):
            continue
        routes.append({**route, "billing": billing_class})

    return routes
