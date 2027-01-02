"""Saved model selections for non-chat tasks."""

from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from ..llm.provider_extensions import PROVIDERS as _EXTENSION_PROVIDERS
from .agent_model_routing import ROUTABLE_PROVIDERS
from .pricing.providers import canonical_provider


class ModelRolesVersionConflict(RuntimeError):
    """The persisted model_roles version changed before the update."""


class ModelRolesPersistenceError(RuntimeError):
    """The model_roles update could not be persisted."""


_ROUTE_LIST_ROLES = ("summarize", "code", "review", "research", "title")


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, Mapping):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, Mapping) or part not in value:
                return default
            value = value[part]
        return value
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            value = getter(key, default)
        except TypeError:
            value = getter(key)
        return default if value is None else value
    return default


def _catalog_main_effort(config: Any, provider: str, model: str) -> str:
    """Return the configured Main effort when the selected model accepts it."""

    provider_id = str(provider or "").strip().lower()
    model_id = str(model or "").strip()
    if not provider_id or not model_id:
        return ""
    if provider_id == "openai_compatible_local":
        from ..llm.openai_compatible_local_profiles import managed_local_runtime_for_model
        from ..llm.provider_mode_adapters import resolve_strata_response_mode

        if managed_local_runtime_for_model(config, model_id) == "strata":
            return resolve_strata_response_mode(config)
    effort_keys = {
        "openai": "openai.reasoning_effort",
        "deepseek": "deepseek.reasoning_effort",
        "deepinfra": "deepinfra.reasoning_effort",
        "kimi": "kimi.reasoning_effort",
        "codex-cli": "codex_cli.reasoning_effort",
        "claude-cli": "claude_cli.reasoning_effort",
        "openai_compatible_local": "openai_compatible_local.llama_cpp.reasoning_effort",
    }
    effort = str(_config_get(config, effort_keys.get(provider_id, ""), "") or "").strip()
    if not effort and provider_id == "deepseek":
        effort = "high"
    if not effort and provider_id == "openai":
        model_leaf = model_id.lower().rsplit("/", 1)[-1]
        if model_leaf.startswith("gpt-5.6-luna"):
            effort = "max"
    if not effort and provider_id == "openai_compatible_local":
        try:
            from .llm_model_catalog import reasoning_effort_default_for_model

            effort = str(
                reasoning_effort_default_for_model(provider_id, model_id) or ""
            ).strip()
        except Exception:
            effort = ""
    if not effort:
        return ""
    try:
        from .llm_model_catalog import reasoning_effort_options_for_model

        options = {
            str(item).strip()
            for item in reasoning_effort_options_for_model(
                provider_id, model_id, config=config
            )
            if str(item).strip()
        }
    except Exception:
        options = set()
    if effort in options or (not options and provider_id == "openai"):
        return effort
    return ""


def _main_route(config: Any) -> dict[str, Any]:
    """Resolve the configured Main provider/model without Team state."""

    provider = str(_config_get(config, "llm_provider", "openai") or "openai").strip().lower()
    model = str(_config_get(config, "llm_model", "") or "").strip()
    if not model:
        provider_model_keys = {
            "openai": ("openai.model",),
            "gemini": ("gemini.model",),
            "openrouter": ("openrouter.model",),
            "deepseek": ("deepseek.model",),
            "deepinfra": ("deepinfra.model",),
            # edition:personal begin free-team
            "hiapi": ("hiapi.model",),
            # edition:personal end free-team
            "opencode-go": ("opencode-go.model",),
            "mistral": ("mistral.model",),
            # edition:personal begin free-team
            **{pid: (spec.model_config,) for pid, spec in _EXTENSION_PROVIDERS.items()},
            # edition:personal end free-team
            "mistral-vibe-cli": ("mistral_vibe.model",),
            "opencode-free-cli": ("opencode_free.model",),
            "kimi": ("kimi.model",),
            "ollama": ("ollama.model",),
            "sglang": ("sglang.model",),
            "openai_compatible_local": ("openai_compatible_local.model",),
            "codex-cli": ("codex_cli.model",),
            "claude-cli": ("claude_cli.model",),
            "antigravity-cli": ("antigravity_cli.model",),
            "grok-cli": ("grok_cli.model",),
        }
        for key in provider_model_keys.get(provider, ()):
            model = str(_config_get(config, key, "") or "").strip()
            if model:
                break
    from ..llm.deployment_resolver import canonical_model_for_provider, is_retired_model

    if is_retired_model(model) or not model:
        model = canonical_model_for_provider(config, provider)
    route: dict[str, Any] = {"provider": provider, "model": model}
    from ..llm.route_billing import main_billing_matches
    if main_billing_matches(config, provider, model):
        route["billing"] = "paid"
    effort = _catalog_main_effort(config, provider, model)
    if effort:
        route["effort"] = effort
        route["reasoning_effort"] = effort
    return route


def _apply_session_main_route_override(route: dict[str, Any]) -> dict[str, Any]:
    from .session_llm_runtime_context import session_main_route_override

    override = session_main_route_override()
    if not override:
        return route
    result = dict(route)
    provider = str(override.get("provider") or "").strip().lower()
    model = str(override.get("model") or "").strip()
    effort = str(override.get("effort") or "").strip()
    pool_id = str(override.get("pool_id") or "").strip()
    if provider:
        result["provider"] = provider
    if provider or model:
        result.pop("billing", None)
        if provider in {"openai", "openrouter"} and override.get("billing") == "paid":
            result["billing"] = "paid"
    if model:
        result["model"] = model
    if effort:
        result["effort"] = effort
        result["reasoning_effort"] = effort
    elif provider and model:
        result.pop("effort", None)
        result.pop("reasoning_effort", None)
    if pool_id:
        result["pool_id"] = pool_id
    elif provider or model:
        result.pop("pool_id", None)
    return result


def _catalogize_main_route_effort(route: dict[str, Any], config: Any) -> dict[str, Any]:
    """Keep only an effort accepted by the resolved Main model catalog."""

    result = dict(route)
    provider = str(result.get("provider") or "").strip().lower()
    model = str(result.get("model") or "").strip()
    effort = str(result.get("effort") or result.get("reasoning_effort") or "").strip()
    if provider == "deepseek" and model and not effort:
        effort = "high"
    if provider == "openai_compatible_local" and model and not effort:
        effort = _catalog_main_effort(config, provider, model)
    if not provider or not model or not effort:
        result.pop("effort", None)
        result.pop("reasoning_effort", None)
        return result
    from .llm_model_catalog import reasoning_effort_options_for_model

    options = {
        str(item).strip()
        for item in reasoning_effort_options_for_model(provider, model, config=config)
        if str(item).strip()
    }
    if (options and effort not in options) or (not options and provider != "openai"):
        result.pop("effort", None)
        result.pop("reasoning_effort", None)
        return result
    result["effort"] = effort
    result["reasoning_effort"] = effort
    return result


def resolve_execution_main_route(config: Any) -> dict[str, Any]:
    """Resolve the live Main route from deployment and model_roles settings."""

    from ..llm.deployment_resolver import resolve_llm_deployment

    deployment = resolve_llm_deployment(config)
    if deployment is not None and deployment.fixed:
        route = {"provider": deployment.effective_provider, "model": deployment.effective_model}
        from ..llm.route_billing import main_billing_matches
        if main_billing_matches(config, deployment.effective_provider, deployment.effective_model):
            route["billing"] = "paid"
        return _catalogize_main_route_effort(
            route,
            config,
        )
    return _catalogize_main_route_effort(
        _apply_session_main_route_override(_main_route(config)), config
    )


_Modes = dict[tuple[str, str], set[str]]


@dataclass
class _BillingSnapshot:
    modes: _Modes | None = None


_billing_snapshot: ContextVar[_BillingSnapshot | None] = ContextVar("billing_snapshot", default=None)


@contextmanager
def billing_snapshot() -> Iterator[None]:
    """Share one lazy, read-only billing projection while building a single view."""
    if _billing_snapshot.get() is not None:
        yield
        return
    token = _billing_snapshot.set(_BillingSnapshot())
    try:
        yield
    finally:
        _billing_snapshot.reset(token)


def _read_billing_modes(pair: tuple[str, str] | None) -> _Modes:
    """Select only model identifiers and billing modes from the shared-quota catalog.

    The query deliberately selects no credential or candidate secrets. The
    DB tables are authoritative; missing/unavailable data is treated as an
    unknown route by the caller and therefore classified as paid.
    """

    # edition:personal begin free-team
    try:
        from sqlalchemy import select

        from ..memory.database import get_database_manager
        from ..memory.models.free_team import (
            FreeTeamCandidateModel,
            FreeTeamCredentialProfile,
        )

        db_manager = get_database_manager()
        if not db_manager.is_initialized():
            return {}
        statement = (
            select(
                FreeTeamCandidateModel.provider,
                FreeTeamCandidateModel.model,
                FreeTeamCredentialProfile.billing_mode,
            )
            .select_from(FreeTeamCandidateModel)
            .join(
                FreeTeamCredentialProfile,
                FreeTeamCandidateModel.credential_profile_id == FreeTeamCredentialProfile.id,
            )
        )
        if pair is not None:
            statement = statement.where(
                FreeTeamCandidateModel.provider == pair[0],
                FreeTeamCandidateModel.model == pair[1],
            )
        result: _Modes = {}
        with db_manager.get_sync_session() as session:
            for provider, model, value in session.execute(statement):
                mode = str(value or "").strip().lower()
                if mode:
                    result.setdefault((provider, model), set()).add(mode)
        return result
    except Exception:  # noqa: BLE001 - unknown billing must remain paid
        return {}
    # edition:personal end free-team
    return {}


def _database_candidate_billing_modes(provider: str, model: str) -> set[str]:
    pair = (provider, model)
    snapshot = _billing_snapshot.get()
    if snapshot is None:
        return _read_billing_modes(pair).get(pair, set())
    if snapshot.modes is None:
        snapshot.modes = _read_billing_modes(None)
    return snapshot.modes.get(pair, set())


def _normalize_route(
    raw: Any,
    *,
    config: Any,
    image_generation: bool = False,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("route must be an object")
    kind = raw.get("kind")
    # edition:personal begin free-team
    if kind == "pool":
        if image_generation:
            raise ValueError("image_generation.primary must be a Gemini LLM route")
        if set(raw) - {"kind", "pool_id"}:
            raise ValueError("pool route contains unsupported fields")
        pool_id = raw.get("pool_id")
        if not isinstance(pool_id, str) or not pool_id.strip():
            raise ValueError("pool_id must be a non-empty string")
        pool_id = pool_id.strip()
        from .free_team_defaults import free_team_profile
        if pool_id not in free_team_profile()["pools"]:
            raise ValueError(f"unknown free-team pool: {pool_id}")
        return {"kind": "pool", "pool_id": pool_id}
    # edition:personal end free-team

    if kind != "llm":
        raise ValueError("route kind must be llm or pool")
    if set(raw) - {"kind", "provider", "model", "effort", "billing", "campaign"}:
        raise ValueError("llm route contains unsupported fields")
    provider = raw.get("provider")
    model = raw.get("model")
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("provider must be a non-empty string")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty string")
    provider = provider.strip().lower()
    model = model.strip()
    if provider not in ROUTABLE_PROVIDERS:
        raise ValueError(f"unsupported provider: {provider}")
    # edition:personal begin personal-ai
    if provider == "muse-remote" and model != "muse-chat":
        raise ValueError("muse-remote routes require model muse-chat")
    # edition:personal end personal-ai
    # edition:personal begin free-team
    if provider == "routing-profile" and model != "free-team":
        raise ValueError("routing-profile routes require model free-team")
    # edition:personal end free-team
    if image_generation and provider != "gemini":
        raise ValueError("image_generation.primary provider must be gemini")
    effort = raw.get("effort")
    if effort is not None and not isinstance(effort, str):
        raise ValueError("effort must be a string or null")
    normalized_effort = effort.strip() if isinstance(effort, str) else ""
    billing = raw.get("billing")
    if "billing" in raw and provider not in {
        "openai",
        "openrouter",
        # edition:personal begin free-team
        "hiapi",
        # edition:personal end free-team
    }:
        raise ValueError("billing is only supported for openai and openrouter")
    if billing not in (None, "", "free", "paid"):
        raise ValueError("billing must be paid or empty")
    result = {
        "kind": "llm",
        "provider": provider,
        "model": model,
        "effort": normalized_effort or None,
    }
    if billing == "paid":
        result["billing"] = "paid"
    stray_campaign = "campaign" in raw
    # edition:personal begin free-team
    if provider == "hiapi":
        from src.jobs.team_composition import hiapi_campaign_route
        if hiapi_campaign_route({**raw, "provider": provider, "model": model}):
            result.update(billing="free", campaign="hiapi-bf2026")
        stray_campaign = False
    # edition:personal end free-team
    if stray_campaign:
        raise ValueError("campaign is not supported for this provider")
    return result


def normalize_model_roles(raw: Any, *, config: Any = None) -> dict[str, Any]:
    """Validate and return the canonical model_roles storage shape."""

    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValueError("model_roles must be an object")
    if set(raw) - {"version", "roles"}:
        raise ValueError("model_roles contains unsupported fields")
    version = raw.get("version", 0)
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError("model_roles.version must be a non-negative integer")
    roles_raw = raw.get("roles", {})
    if not isinstance(roles_raw, Mapping):
        raise ValueError("model_roles.roles must be an object")
    supported_roles = {"image_generation", *_ROUTE_LIST_ROLES}
    if set(roles_raw) - supported_roles:
        raise ValueError("unsupported model role")

    image_raw = roles_raw.get("image_generation", {})
    if not isinstance(image_raw, Mapping):
        raise ValueError("roles.image_generation must be an object")
    if set(image_raw) - {"primary"}:
        raise ValueError("roles.image_generation contains unsupported fields")
    primary_raw = image_raw.get("primary")
    primary = (
        _normalize_route(primary_raw, config=config, image_generation=True)
        if primary_raw is not None
        else None
    )

    normalized_roles: dict[str, Any] = {
        "image_generation": {"primary": primary},
    }
    for role_name in _ROUTE_LIST_ROLES:
        if role_name not in roles_raw:
            continue
        role_raw = roles_raw[role_name]
        if not isinstance(role_raw, Mapping):
            raise ValueError(f"roles.{role_name} must be an object")
        if set(role_raw) - {"routes"}:
            raise ValueError(f"roles.{role_name} contains unsupported fields")
        routes_raw = role_raw.get("routes", [])
        if not isinstance(routes_raw, list):
            raise ValueError(f"roles.{role_name}.routes must be an array")
        routes = [_normalize_route(route, config=config) for route in routes_raw]
        normalized_roles[role_name] = {"routes": routes}

    return {
        "version": version,
        "roles": normalized_roles,
    }


def route_billing_class(config: Any, route: Any) -> str:
    """Classify a route as free, subscription, paid, or local."""

    if not isinstance(route, Mapping):
        return "paid"
    kind = route.get("kind")
    if kind == "pool":
        return "free"
    if kind != "llm":
        return "paid"
    provider = str(route.get("provider") or "").strip().lower()
    model = str(route.get("model") or "").strip()
    # edition:personal begin free-team
    if provider == "routing-profile" and model == "free-team":
        # These calls acquire the same guarded leases as named pool routes.
        return "free"
    # edition:personal end free-team
    if provider == "opencode-free-cli":
        from src.llm.cli_backends.opencode_free import MODELS
        return "free" if model in MODELS else "paid"
    if provider in {
        "opencode-go",
        "mistral",
        "mistral-vibe-cli",
        # edition:personal begin personal-ai
        "gemini-web",
        "claude-duet",
        # edition:personal end personal-ai
    }:
        return "subscription"
    from src.llm.provider_extensions import is_extension_provider
    # edition:personal begin free-team
    if is_extension_provider(provider):
        # Free-only by construction (allow-listed models, own endpoint); never a paid class.
        return "free"
    # edition:personal end free-team
    # edition:personal begin free-team
    if provider == "hiapi":
        from src.jobs.team_composition import hiapi_campaign_route
        return "free" if hiapi_campaign_route(route) else "paid"
    # edition:personal end free-team
    if provider in {"openai", "openrouter"}:
        return "paid" if route.get("billing") == "paid" else "free"
    if canonical_provider(provider) == "gemini":
        # Only the pool lease carries the verified Google project and billing scope.
        return "paid"
    if provider in {"ollama", "sglang", "openai_compatible_local", "llama-cpp"}:
        return "local"
    if provider.endswith("-cli"):
        return "subscription"
    if provider in {"pickle", "cue"}:
        return "free"
    if provider in {
        # edition:personal begin personal-ai
        "grok-bot",
        "muse-remote",
        "muse-chat",
        "gpt-dots",
        # edition:personal end personal-ai
    }:
        return "subscription"
    if not provider or not model:
        return "paid"
    billing_modes = _database_candidate_billing_modes(provider, model)
    if billing_modes.intersection({"complimentary", "free_tier", "promo_credit"}):
        return "free"
    return "paid"


@billing_snapshot()
def model_roles_view(config: Any) -> dict[str, Any]:
    """Return normalized role settings and billing labels for every route."""

    normalized = normalize_model_roles(_config_get(config, "model_roles", {}), config=config)
    billing_classes: dict[str, str] = {}
    routes: list[dict[str, Any]] = []
    roles = normalized["roles"]
    primary = roles["image_generation"]["primary"]
    if primary is not None:
        routes.append(primary)
    for role_name in _ROUTE_LIST_ROLES:
        role = roles.get(role_name)
        if role is not None:
            routes.extend(role["routes"])
    for route in routes:
        if route["kind"] == "pool":
            key = f"pool/{route['pool_id']}"
        else:
            key = f"{route['provider']}/{route['model']}"
            if route.get("billing") == "paid":
                key += "#paid"
        billing_classes[key] = route_billing_class(config, route)
    return {
        "version": normalized["version"],
        "roles": normalized["roles"],
        "billing_classes": billing_classes,
    }


def _validate_new_routes(config: Any, current: dict, candidate: dict) -> set[str]:
    """Check only additions so unchanged choices can be retained or removed."""
    from ..jobs.harness_routes import executor_id_for_provider
    from ..jobs.model_ledger import disabled_message, route_disabled_by

    def selections(roles: dict, purpose: str) -> list:
        section = roles.get(purpose, {})
        if purpose == "image_generation":
            return [section["primary"]] if section.get("primary") else []
        return section.get("routes", [])

    # Changing effort on a retained model does not introduce a new paid route.
    def identity(row: dict) -> tuple:
        return tuple(sorted((k, v) for k, v in row.items() if k != "effort"))

    billing = _config_get(config, "agent_jobs.provider_billing", {})
    metered = set()
    for purpose in ("image_generation", *_ROUTE_LIST_ROLES):
        existing = Counter(identity(row) for row in selections(current, purpose))
        for item in selections(candidate, purpose):
            key = identity(item)
            if existing[key] > 0:
                existing[key] -= 1
                continue
            provider = item.get("provider", "routing-profile")
            model = item.get("model") or item.get("pool_id")
            if reason := route_disabled_by(config, executor_id_for_provider(provider), provider, model):
                raise ValueError(disabled_message(reason))
            if route_billing_class(config, item) == "paid":
                if not isinstance(billing, Mapping) or billing.get(provider) != "paid":
                    raise ValueError("従量課金の許可がない提供元は新しく追加できません。")
                metered.add(provider)
    return metered


@billing_snapshot()
def update_model_roles(
    store_or_config: Any,
    payload: Any,
    expected_version: int,
) -> dict[str, Any]:
    """CAS-update the model_roles section and return its API view.

    Plain dictionaries are useful for isolated callers and tests.  Config
    stores use the existing row-locked dotted patch helper so concurrent
    requests cannot overwrite a newer role table.
    """

    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
        raise ValueError("expected_version must be a non-negative integer")
    config_dict = (
        store_or_config
        if isinstance(store_or_config, dict)
        else getattr(store_or_config, "config", None)
    )
    if not isinstance(config_dict, dict):
        config_dict = store_or_config
    current = normalize_model_roles(
        _config_get(config_dict, "model_roles", {}),
        config=config_dict,
    )
    if current["version"] != expected_version:
        raise ModelRolesVersionConflict("model_roles_version_conflict")

    roles_raw = payload.get("roles") if isinstance(payload, Mapping) and set(payload) == {"roles"} else payload
    if isinstance(roles_raw, Mapping):
        # Omission must not silently reset an unrelated purpose. Its editor
        # explicitly saves an empty routes list to restore inheritance.
        retained = {key: current["roles"][key] for key in _ROUTE_LIST_ROLES if key in current["roles"]}
        roles_raw = {**retained, **roles_raw}
    candidate = normalize_model_roles(
        {"version": expected_version, "roles": roles_raw},
        config=config_dict,
    )
    from .agent_identity_service import validate_paid_routes
    validate_paid_routes(config_dict, candidate, current)
    metered = _validate_new_routes(config_dict, current["roles"], candidate["roles"])
    updated = {"version": expected_version + 1, "roles": candidate["roles"]}

    if isinstance(store_or_config, dict):
        # A plain mutable config has no backing store; its in-process value is
        # still updated only after the version check above.
        store_or_config["model_roles"] = copy.deepcopy(updated)
        return model_roles_view(store_or_config)

    saver = getattr(store_or_config, "save_to_file", None)
    if callable(saver) and not isinstance(getattr(store_or_config, "config", None), dict):
        # Small store adapters (including the route test adapter) own their
        # persistence boundary. The production Config object exposes its
        # backing ``config`` dict and follows the row-locked CAS path below.
        if not saver("model_roles", copy.deepcopy(updated)):
            raise ModelRolesPersistenceError("model_roles_persist_failed")
        return model_roles_view(store_or_config)

    from ..app_config_store import load_app_config_sync, update_app_config_keys_sync

    expected = {"model_roles.version": expected_version}
    expected.update({f"agent_jobs.provider_billing.{p}": "paid" for p in metered})
    persisted = update_app_config_keys_sync({"model_roles": updated}, expected_values=expected)
    if not persisted:
        latest = None
        try:
            latest = load_app_config_sync()
            latest_roles = normalize_model_roles(
                _config_get(latest, "model_roles", {}),
                config=latest,
            )
        except Exception:  # noqa: BLE001 - report generic persistence failure
            latest_roles = current
        if latest_roles["version"] != expected_version or (
            metered and latest is not None and any(
                _config_get(latest, f"agent_jobs.provider_billing.{p}") != "paid" for p in metered
            )
        ):
            raise ModelRolesVersionConflict("model_roles_version_conflict")
        raise ModelRolesPersistenceError("model_roles_persist_failed")

    setter = getattr(store_or_config, "set", None)
    if callable(setter):
        setter("model_roles", copy.deepcopy(updated))
    elif isinstance(config_dict, dict):
        config_dict["model_roles"] = copy.deepcopy(updated)
    return model_roles_view(config_dict)


__all__ = [
    "billing_snapshot",
    "ModelRolesPersistenceError",
    "ModelRolesVersionConflict",
    "model_roles_view",
    "normalize_model_roles",
    "route_billing_class",
    "update_model_roles",
]
