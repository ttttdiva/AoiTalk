"""Job-local, explicit role preferences (never changes global model settings)."""
from __future__ import annotations

import re
import unicodedata
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any, Mapping

from . import model_selection
from .types import RoutePlan, STEP_KIND_ROUTE_ROLE, StepKind


def subscription_order(budget: Mapping[str, Any] | None, *, worker: bool = False) -> tuple[str, ...]:
    """An optional preferred order of subscription executors for this Job tree.

    It orders candidates only. Every other route the global settings admit stays available.
    """
    for key in ("work_free_first", "free_only_api"):
        if budget and key in budget and type(budget[key]) is not bool:
            raise ValueError(f"{key} は真偽値で指定してください。")
    if not budget or "subscription_order" not in budget:
        return ()
    policy = budget["subscription_order"]
    if (not isinstance(policy, dict) or "default" not in policy
            or set(policy) - {"default", "work", "excluded_free_providers"}
            or any(not isinstance(ids, list) or not ids
                   or any(not isinstance(i, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", i)
                          or i in {"api_llm", "pool"} for i in ids)
                   or len(ids) != len(set(ids)) for key, ids in policy.items() if key != "excluded_free_providers")):
        raise ValueError("subscription_order は default と任意の work に契約内の実行手段を順に指定してください。")
    if "excluded_free_providers" in policy:
        from .team_composition import ALL_EXECUTORS

        excluded = policy["excluded_free_providers"]
        if (not isinstance(excluded, list) or any(i not in ALL_EXECUTORS for i in excluded)
                or len(excluded) != len(set(excluded))):
            raise ValueError("excluded_free_providers には無料経路から除外する提供元IDを指定してください。")
    return tuple(policy.get("work", policy["default"]) if worker else policy["default"])


# Desk resolvers may be wrapped by a caller-supplied callback. Bind only the
# awaited resolution, never the shared Desk instance or a conversation ID.
desk_order: ContextVar[tuple[str, ...]] = ContextVar("job_desk_order", default=())


def subscription_desk_routes(routes, order, *, policy=None, config=None):
    """The Job's listed subscriptions first, then every other admitted desk route in its rank."""
    from .harness_routes import executor_id_for_provider

    def matches(route, executor):
        return (executor_id_for_provider(route.get("provider")) == executor
                and route.get("executor", executor) == executor
                and not model_selection.dispatch_block_reason(route.get("model"), "desk", policy,
                                                              executor=executor, provider=route.get("provider"), config=config)
                and route.get("billing") == "subscription"
                and route.get("route_billing") != "paid"
                and route.get("paid_permitted") is not True and not route.get("pool"))

    projected = tuple(routes)
    preferred = [index for executor in order for index, route in enumerate(projected) if matches(route, executor)]
    # The preference never admits a metered route.
    rest = [index for index, route in enumerate(projected) if index not in preferred
            and "paid" not in (route.get("billing"), route.get("route_billing"))
            and route.get("paid_permitted") is not True]
    return tuple(projected[index] for index in (*preferred, *rest))


def _key(value: Any) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", str(value or "")).casefold() if char.isalnum())


def explicit_plan(preference: Mapping[str, str], revision: Any, step_kind: str, config: Any,
                  registry: Any, *, provider_rows: Any = None, free_only_api: bool = False,
                  local_only: bool = False, delegated: bool = False, quality_use: str | None = None,
                  purpose_difficulty: str | None = None, release: str | None = None) -> RoutePlan:
    """Resolve only matching enabled ledger routes through normal policy/availability checks."""
    from . import routing
    # Application-owned specialist routes retain their dedicated contract.
    if not delegated and (getattr(revision, "model_overrides", None) or {}).get("specialty_team"):
        return RoutePlan([])
    from .model_ledger import ledger, row_route
    from .team_detection import provider_snapshot

    model = _key(preference.get("model"))
    harness = _key(preference.get("harness"))
    agent = _key(preference.get("agent"))
    if any(preference.get(key) and not _key(preference[key]) for key in ("model", "harness", "agent")):
        return RoutePlan([])
    rows = []
    version_alias = bool(re.fullmatch(r"gpt[- ]?\d+(?:\.\d+)+", str(preference.get("model") or "").strip(), re.I))
    for row in ledger(config):
        if not row.enabled or row.effort_unavailable:
            continue
        # Avoid probing the local model for unrelated named candidates.
        if row.executor == "local_llm" and (model or harness or agent) and not (
                "local" in {model, harness, agent} or "localllm" in {harness, agent}):
            continue
        raw = row_route(row, config, registry, effort=(preference.get("effort") or "").casefold() or None)
        if not raw:
            continue
        model_key = _key(raw.get("model"))
        alias_match = False
        if version_alias:
            version = re.search(r"\d+(?:\.\d+)+", str(preference["model"])).group()
            alias_match = bool(re.match(r"^gpt[- ]?" + re.escape(version) + r"(?:[-_ ]|$)",
                                        str(raw.get("model") or ""), re.I))
        bare_alias = False
        # edition:personal begin personal-ai
        bare_alias = model == "muse" and row.id == "muse"
        # edition:personal end personal-ai
        if model and not (model_key == model or _key(row.model_id) == model or bare_alias or alias_match):
            continue
        identities = {_key(row.executor), _key(raw.get("provider")), _key(row.id)}
        if harness and harness not in identities:
            continue
        if agent and agent not in identities:
            continue
        rows.append(raw)
    if not rows or (version_alias and len({_key(raw.get("model")) for raw in rows}) != 1):
        return RoutePlan([])
    role = STEP_KIND_ROUTE_ROLE[StepKind(step_kind)]
    synthetic = SimpleNamespace(model_overrides={role: {"routes": rows}, "difficulty_routing": False},
                                tool_ids=getattr(revision, "tool_ids", ()))
    with provider_snapshot(config, registry, rows=provider_rows):
        plan = routing._resolve_route_plan(synthetic, step_kind, config, registry, None,
                                          free_only_api=free_only_api, local_only=local_only,
                                          quality_use=quality_use, purpose_difficulty=purpose_difficulty,
                                          release=release)
    # Reserves and local-only replacement must never silently change an explicit choice.
    keys = {(str(raw.get("provider") or ""), str(raw.get("model") or ""))
            for raw in rows}
    entries = []
    for entry in plan.entries:
        if entry.options.get("route_stage") == "reserve" or (str(entry.provider or ""), str(entry.model or "")) not in keys:
            continue
        if registry is not None:
            try:
                if not routing._executor_available(registry.get(entry.executor), config):
                    continue
            except (KeyError, LookupError):
                continue
        entries.append(entry)
    return RoutePlan(entries, frozenset(), False)
