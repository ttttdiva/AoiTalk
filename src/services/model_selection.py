"""A read-only model inventory and one conditional Project Automation update.

The inventory owns no discovery or provider client. Only the existing settings
store can commit a change. In particular a choice never creates an endpoint,
a credential, a billing grant, or an implicit paid fallback.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import app_config_store as store
from ..features import Features
from ..persona_slot import current as persona
from ..jobs import model_ledger
from ..jobs.harness_routes import executor_id_for_provider
from ..jobs.team_composition import api_route_allowed
from ..llm.deployment_resolver import (
    DeploymentMismatchError,
    is_retired_model,
    preflight_deployment,
    resolve_llm_deployment,
)
from ..llm.manager import TARGET_CLIENT_PROVIDERS, TargetConfig
from ..llm.route_billing import main_billing_matches, provider_paid_permitted
from ..llm.sglang_url import enforce_enterprise_sglang_model, resolve_sglang_base_url
from . import llm_model_catalog as catalog
from . import project_automation_model as automation
from .agent_model_routing import ROUTABLE_PROVIDERS
from .local_endpoint import LocalEndpointRefused, local_endpoint
from .model_purpose import model_purposes, purposes_for_name
from .model_roles_service import billing_snapshot, route_billing_class
from .outbound_privacy_service import privacy_config
from .runtime_policy_utils import config_get, config_set
from .settings_route_billing import check_setting_changes

Billing = Literal["free", "paid", "subscription", "local"]
Mode = Literal["inherit", "dedicated"]
_KEY = automation.PROJECT_AUTOMATION_ROUTE_CONFIG_KEY
_LOCAL = {"openai_compatible_local", "ollama", "sglang"}
# These providers have no complimentary automation transport. A Free Team
# credential for a similar name does not authorize an ordinary direct send.
_METERED = {
    "deepinfra",
    "deepseek",
    "kimi",
    "anthropic",
    "gemini",
    # edition:personal begin free-team
    "hiapi",
    # edition:personal end free-team
    "vercel-credits",
}
_SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.+:-]*(?:/[a-zA-Z0-9][a-zA-Z0-9_.+:-]*)*")
_SECRET = re.compile(r"^(?:sk-|AIza|gh[pousr]_|github_pat_|xox[baprs]-|eyJ[A-Za-z0-9_-]{8,}\.)", re.I)
_SIGNING_KEY = secrets.token_bytes(32)
_PUBLISH_LOCK = threading.RLock()


class ModelSelectionOption(BaseModel):
    disabled_by: model_ledger.DisabledBy | None = None
    provider: str
    model: str
    label: str
    server: str | None = None
    server_label: str | None = None
    billing: Billing
    automation: bool
    route: bool
    character: bool
    clip: bool
    vision: bool


class InheritedModel(BaseModel):
    provider: str
    model: str
    billing: Billing


class ProjectAutomationSelection(InheritedModel):
    mode: Mode
    provider_locked: bool


class ModelSelectionView(BaseModel):
    revision: str
    project_automation: ProjectAutomationSelection
    inherited: InheritedModel | None
    options: list[ModelSelectionOption]


class ModelSelectionUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    mode: Mode
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    billing: Billing | None = None

    @model_validator(mode="after")
    def exact_shape(self) -> ModelSelectionUpdate:
        fields = self.model_fields_set - {"expected_revision", "mode"}
        if self.mode == "dedicated":
            if not self.provider or not self.model or not self.billing:
                raise ValueError("専用設定には提供元、モデル、料金区分が必要です。")
        elif fields:
            raise ValueError("継承時は専用設定を指定できません。")
        return self


class SelectionConflict(Exception):
    """The client's view or the stored state changed."""


class SelectionRejected(Exception):
    """The requested route is not an allowed choice."""


def _safe_model(value: Any) -> bool:
    return (isinstance(value, str) and len(value) <= 256 and _SLUG.fullmatch(value) is not None
            and not _SECRET.match(value) and not is_retired_model(value))


def _billing(config: Any, provider: str, model: str) -> Billing:
    if provider in _METERED:
        return "paid"
    if provider == "openrouter" and not (model == automation.OPENROUTER_FREE_AUTOMATION_MODEL
                                         or model.endswith(":free")):
        return "paid"
    if provider == "openai":
        complimentary = False
        # edition:personal begin free-team
        from .free_team_service import complimentary_model_group

        complimentary = bool(complimentary_model_group(model))
        # edition:personal end free-team
        if not complimentary:
            return "paid"
    # edition:personal begin free-team
    if provider == "routing-profile":
        return "free"
    # edition:personal end free-team
    return route_billing_class(config, {"kind": "llm", "provider": provider, "model": model})


def _locked(raw: dict) -> bool:
    return any(str(raw.get(key) or "").strip() for key in ("api_key", "base_url"))


def _current(config: Any, raw: dict, deployment: Any) -> ProjectAutomationSelection:
    mode = "dedicated" if raw.get("mode") == "dedicated" or raw.get("inherit") is False else "inherit"
    locked = _locked(raw) or bool(deployment and deployment.fixed)
    try:
        route = automation.resolve_project_automation_route(config)
        mode, provider, model = route.mode, route.provider, automation.effective_automation_model(route)
        preflight_deployment(config, provider=provider, model=model, base_url=route.base_url)
        if (not _safe_model(model) or model in (raw.get("api_key"), raw.get("base_url"))
                or enforce_enterprise_sglang_model(config, provider, model) != model):
            raise SelectionRejected()
        if provider in _LOCAL and not _trusted_endpoint(
            config, provider, model, privacy_config(config).trusted_local_hosts, route.base_url
        ):
            raise SelectionRejected()
        if provider in {"openai", "openrouter"}:
            # These clients enforce complimentary sends unless the *same*
            # inherited main model carries both the paid marker and permission.
            paid = (route.inherit and model == route.model and main_billing_matches(config, provider, model)
                    and provider_paid_permitted(config, provider))
            billing = "paid" if paid else "free"
        else:
            billing = _billing(config, provider, model)
        return ProjectAutomationSelection(
            mode=mode, provider=provider, model=model, provider_locked=locked, billing=billing,
        )
    except (automation.ProjectAutomationRouteError, DeploymentMismatchError, SelectionRejected, ValueError):
        # A malformed custom route must not turn into a fictitious free route.
        return ProjectAutomationSelection(mode=mode, provider="", model="", billing="paid", provider_locked=locked)


def _trusted_endpoint(config: Any, provider: str, model: str, hosts: tuple[str, ...],
                      override: str = "", discovered: str = "") -> bool:
    deployment = resolve_llm_deployment(config)
    if deployment and deployment.fixed and deployment.effective_provider == provider:
        # The target factory overlays the deployment endpoint last.
        url = deployment.effective_base_url
    elif override or config_get(config, "runtime.target_base_url"):
        url = override or config_get(config, "runtime.target_base_url")
    elif provider == "sglang":
        url = resolve_sglang_base_url(config)
    elif provider == "ollama":
        url = _ollama_source(config)
    else:
        url = catalog.openai_compatible_local_base_url(config, model=model)
    try:
        if provider == "ollama":
            from .ollama_model_service import normalize_ollama_base_url
            url = normalize_ollama_base_url(url)
        target = local_endpoint(url, provider, hosts)
        return not discovered or local_endpoint(discovered, provider, hosts) == target
    except LocalEndpointRefused:
        return False


# Keep only model IDs, the hashed authorization binding and the newest
# request ticket. A delete or a newer inventory invalidates in-flight reads.
@dataclass(repr=False)
class _Inventory:
    binding: bytes
    started: float
    models: tuple[str, ...] = ()


_OLLAMA: dict[tuple[int, bytes], _Inventory] = {}
_INVENTORY_LOCK = threading.Lock()


def _ollama_source(config: Any) -> str:
    from .ollama_model_service import DEFAULT_OLLAMA_BASE_URL, normalize_ollama_base_url

    raw = (config_get(config, "runtime.target_base_url") or os.getenv("OLLAMA_BASE_URL")
           or config_get(config, "ollama_base_url") or config_get(config, "ollama.base_url")
           or DEFAULT_OLLAMA_BASE_URL)
    return normalize_ollama_base_url(str(raw))


def _inventory_scope(config: Any, actor: str) -> tuple[tuple[int, bytes], bytes]:
    secret = (config_get(config, "runtime.target_api_key") or os.getenv("OLLAMA_API_KEY")
              or config_get(config, "ollama_api_key") or config_get(config, "ollama.api_key"))
    identity = hmac.digest(_SIGNING_KEY, actor.encode(), "sha256")
    context = [Features.profile_name(), _ollama_source(config), secret]
    return (id(config), identity), hmac.digest(_SIGNING_KEY, json.dumps(context).encode(), "sha256")


def begin_ollama_inventory(config: Any, actor: str | None, address: str) -> _Inventory | None:
    """Bind an existing authorized discovery to its original account and endpoint."""
    from .ollama_model_service import normalize_ollama_base_url

    if not actor:
        return None
    key, binding = _inventory_scope(config, actor)
    with _INVENTORY_LOCK:
        _OLLAMA.pop(key, None)
        if not address or normalize_ollama_base_url(address) != _ollama_source(config):
            return None
        if len(_OLLAMA) >= 32:
            _OLLAMA.pop(next(iter(_OLLAMA)))
        pending = _Inventory(binding, time.monotonic())
        _OLLAMA[key] = pending
        return pending


def remember_ollama_models(config: Any, actor: str, pending: _Inventory, models: list) -> None:
    key, binding = _inventory_scope(config, actor)
    ids = []
    for item in models:
        if not isinstance(item, dict) or _revoked(item):
            continue
        model = item.get("name") or item.get("model") or item.get("id")
        if _safe_model(model) and not model.casefold().endswith((":cloud", "-cloud")):
            ids.append(model)
    with _INVENTORY_LOCK:
        if _OLLAMA.get(key) is not pending:
            return
        if not ids or not hmac.compare_digest(binding, pending.binding):
            _OLLAMA.pop(key)
        else:
            pending.models = tuple(dict.fromkeys(ids))


def invalidate_ollama_models(config: Any) -> None:
    with _INVENTORY_LOCK:
        for key in list(_OLLAMA):
            if key[0] == id(config):
                _OLLAMA.pop(key)


def _installed_ollama(config: Any, actor: str) -> list[dict]:
    key, binding = _inventory_scope(config, actor)
    with _INVENTORY_LOCK:
        record = _OLLAMA.get(key)
        if not record:
            return []
        if not hmac.compare_digest(binding, record.binding) or not 0 <= time.monotonic() - record.started < 60:
            _OLLAMA.pop(key)
            return []
        return [{"id": model, "base_url": _ollama_source(config)} for model in record.models]


def _revoked(item: dict) -> bool:
    return bool(item.get("disabled") or item.get("deprecated") or item.get("available") is False
                or item.get("enabled") is False or item.get("unavailable"))


def _catalog_rows(config: Any, provider: str, cache: dict, deployment: Any, actor: str) -> list[dict]:
    # A negative observation outranks every suggestion or alias, including
    # rows normally discarded by the catalogue's first-id-wins deduplication.
    source = _source_rows(config, provider, cache, deployment, actor)
    original = catalog._cache_entry(cache, provider).get("models")
    evidence = [*source, *(original if isinstance(original, list) else [])]
    denied = set()
    no_tools = set()
    for item in evidence:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or item.get("model") or "").strip()
        if _revoked(item) or "chat" not in model_purposes(provider, {**item, "id": ident}):
            denied.add(ident)
        if item.get("supports_tools") is False:
            no_tools.add(ident)
    return [{**row, "supports_tools": False} if row["id"] in no_tools else row
            for row in catalog.dedupe_models(source) if row["id"] not in denied]


def _cli_installed(provider: str) -> bool:
    # Never spawn a CLI (even for --version) from the selector.
    if provider == "antigravity-cli":
        from ..llm.cli_backends.antigravity import AntigravityCLIBackend
        binary = AntigravityCLIBackend._agy_bin(None)
    else:
        name = provider.removesuffix("-cli")
        binary = os.environ.get(name.upper() + "_BIN", name)
    return bool(binary and shutil.which(binary))


# edition:personal begin free-team
def _has_registered_candidate(config: Any, intent: Any) -> bool:
    """A seeded pool template alone is not an installed Free Team.

    Read only admission metadata and a key-presence boolean, never a secret
    column value or a credential URL. Quota leases and live provider checks
    remain owned by the Free Team execution path.
    """
    from sqlalchemy import func, or_, select
    from sqlalchemy.exc import SQLAlchemyError
    from ..memory.models.free_team import FreeTeamCandidateModel as Candidate, FreeTeamCredentialProfile as Profile
    from . import free_team_service as team

    shared = (Profile.id == "openai-complimentary") & (Candidate.provider == "openai")
    ready = ("ready", "active")
    query = (
        select(Candidate.id, Candidate.provider, Candidate.model, Candidate.capabilities,
               Profile.id, Profile.authentication_type, func.length(Profile._api_key) > 0)
        .select_from(Candidate).join(Profile, Candidate.credential_profile_id == Profile.id)
        .where(
            Candidate.enabled.is_(True), Candidate.status.in_(ready), Profile.provider == Candidate.provider,
            or_(Candidate.cooldown_until.is_(None), Candidate.cooldown_until <= team._utcnow()),
            or_(shared, (Profile.enabled.is_(True) & Profile.allow_paid_overage.is_(False)
                         & Profile.status.in_(ready) & Profile.billing_mode.in_(team.ALLOWED_BILLING_MODES))),
        )
    )
    try:
        _, database, _ = store._db_deps()
        manager = database()
        if not manager.is_initialized():
            return False
        with manager.get_sync_session() as session:
            rows = session.execute(query).all()
    except SQLAlchemyError:
        return False
    for ident, provider, model, capabilities, profile, auth, key_present in rows:
        if ("text" not in (capabilities or ()) or not team._candidate_in_pool(ident, intent.candidate_ids)
                or not _safe_model(model)):
            continue
        route = "routing-profile" if profile == "gemini-free" else provider
        if not model_ledger.route_enabled(config, executor_id_for_provider(route), route, model):
            continue
        if auth == "cli":
            if provider not in team.CLI_PROVIDERS:
                continue
            if provider == "mistral-vibe-cli":
                if catalog._has_provider_key(config, provider):
                    return True
                continue
            if not _cli_installed(provider):
                continue
            if provider == "codex-cli" and model not in (catalog.codex_cli_account_model_ids() or ()):
                continue
            return True
        if profile == "openai-complimentary":
            if (catalog._has_provider_key(config, "openai") and team.complimentary_model_group(model)
                    and not team.complimentary_stop_reason(config)):
                return True
            continue
        if provider == "openrouter":
            if profile != "openrouter-free" or not (model == "openrouter/free" or model.endswith(":free")):
                continue
            if catalog._has_provider_key(config, provider):
                return True
            continue
        variable = team._credential_env_name(profile)
        if key_present or (variable and os.getenv(variable, "").strip()):
            return True
    return False


def _registered_free_team(config: Any, pool_id: str | None = None) -> bool:
    from .free_team_service import FREE_TEAM_POOL_KEY, main_route_intent
    from ..llm.gemini_free_models import LEGACY_POOLS

    intent = main_route_intent(TargetConfig(config, {
        "llm_provider": "routing-profile",
        "llm_model": "free-team",
        **({FREE_TEAM_POOL_KEY: pool_id} if pool_id else {}),
    }))
    return bool(intent.kind == "pool" and intent.candidate_ids and intent.pool_id not in LEGACY_POOLS
                and _has_registered_candidate(config, intent))
# edition:personal end free-team


def _source_rows(config: Any, provider: str, cache: dict, deployment: Any, actor: str) -> list[dict]:
    """Never call build_model_catalog/provider_models: even a non-remote
    request there can schedule a new CLI scan. Use read-only sources only.
    """
    if provider in {"codex-cli", "grok-cli", "antigravity-cli", "claude-cli"} and not _cli_installed(provider):
        return []
    if provider == "routing-profile":
        # edition:personal begin free-team
        from ..llm.gemini_free_models import MODELS

        rows = [{"id": item.pool_id, "supports_tools": False} for item in MODELS
                if _registered_free_team(config, item.pool_id)]
        return ([{"id": "free-team"}] if _registered_free_team(config) else []) + rows
        # edition:personal end free-team
        return []
    if deployment and deployment.fixed:
        return [{"id": deployment.effective_model, "supports_tools": deployment.tool_capability}]
    if provider == "ollama":
        return _installed_ollama(config, actor)
    cached = catalog.cached_provider_models(provider, cache)
    if provider in _LOCAL:
        # Only registrations or previous positive discoveries, never a list
        # of downloads. A prepared managed model can start on first use.
        if provider == "openai_compatible_local":
            rows = catalog._cached_local_inventory(config, cached)
            rows.extend(catalog._launchable_llama_cpp_models(config, catalog._static_models(provider)))
            return rows
        return catalog._verified_cached_local_models(cached)
    if provider == "codex-cli":
        return catalog.codex_cli_account_models() or []
    if provider in {"grok-cli", "antigravity-cli"}:
        return catalog.cli_account_models.account_models(provider) or []
    if provider == "deepinfra" and isinstance(catalog._cache_entry(cache, provider).get("models"), list):
        return cached
    rows = cached + list(catalog.STATIC_MODEL_CATALOG.get(provider, ()))
    if provider == "openrouter":
        rows.append({"id": automation.OPENROUTER_FREE_AUTOMATION_MODEL})
    return rows


def _automation_allowed(config: Any, raw: dict, provider: str, model: str, billing: Billing,
                        item: dict, hosts: tuple[str, ...]) -> bool:
    if (billing == "paid" or item.get("supports_tools") is False or provider not in TARGET_CLIENT_PROVIDERS
            or provider in automation._PROJECT_OVERVIEW_UNVERIFIED_CLI_PROVIDERS):
        return False
    if _locked(raw) and (provider == "routing-profile" or str(raw.get("provider") or "").strip().lower() != provider):
        return False
    if provider in _LOCAL and not _trusted_endpoint(
        config, provider, model, hosts, raw.get("base_url"), item.get("base_url")
    ):
        return False
    try:
        route = automation.resolve_project_automation_route(TargetConfig(config, {
            _KEY: {**raw, "inherit": False, "mode": "dedicated", "provider": provider, "model": model},
        }))
        if route.reasoning_effort and provider != "openrouter":
            options = catalog.reasoning_effort_options_for_model(provider, model, config)
            if options and route.reasoning_effort not in options:
                return False
        preflight_deployment(config, provider=provider, model=model, base_url=route.base_url)
    except (automation.ProjectAutomationRouteError, DeploymentMismatchError, ValueError):
        return False
    return True


def _choices(config: Any, raw: dict, deployment: Any, actor: str) -> list[ModelSelectionOption]:
    policy = privacy_config(config)
    hidden = set(catalog._global_hidden_provider_ids(config))
    cache = catalog.load_model_catalog_cache()
    billing_policy = config_get(config, "agent_jobs.provider_billing", {}) or {}
    if not isinstance(billing_policy, Mapping):
        raise SelectionRejected()
    options = {}
    visible = set()
    for provider in (*catalog.PROVIDER_ORDER, "routing-profile"):
        if provider in hidden or provider not in ROUTABLE_PROVIDERS or provider == "vercel-credits":
            continue
        if deployment and (not deployment.ready or not deployment.provider_available(provider)[0]):
            continue
        if (policy.mode == "local_only" or Features.is_enterprise() and not deployment) and provider not in _LOCAL:
            continue
        visible.add(provider)
        executor = executor_id_for_provider(provider)
        shared = catalog._has_provider_key(config, provider)
        dedicated = (str(raw.get("provider") or "").strip().lower() == provider and bool(raw.get("api_key"))
                     and provider in automation._PROVIDER_CREDENTIALS)
        if not shared and not dedicated:
            continue
        for item in _catalog_rows(config, provider, cache, deployment, actor):
            model = item.get("id")
            if not _safe_model(model) or (provider, model) in options:
                continue
            if (model in (raw.get("api_key"), raw.get("base_url"))
                    or "chat" not in purposes_for_name(model)
                    or provider == "ollama" and catalog._is_ollama_incompatible_model(model)):
                continue
            if provider == "sglang":
                try:
                    enforce_enterprise_sglang_model(config, provider, model)
                except ValueError:
                    continue
            billing = _billing(config, provider, model)
            if billing == "paid" and billing_policy.get(provider) != "paid":
                continue
            if (billing == "free" and provider != "routing-profile") or provider in {"mistral", "opencode-go"}:
                if not api_route_allowed(config, {"provider": provider, "model": model}, billing_policy):
                    continue
            # Persona-state analysis (summarize) accepts the same plain
            # text routes AoiDots uses: trusted local, allow-listed hosted
            # models (NVIDIA NIM etc.), OpenRouter free, OpenAI daily free.
            # Agent/CLI harnesses are excluded inside the eligibility check.
            character = (
                provider in _LOCAL and _trusted_endpoint(
                    config, provider, model, policy.trusted_local_hosts, discovered=item.get("base_url")
                )
            ) or (
                provider not in _LOCAL
                and persona().analysis_eligible(
                    config, {"kind": "llm", "provider": provider, "model": model, "effort": None}
                )
            )
            allowed = _automation_allowed(config, raw, provider, model, billing, item, policy.trusted_local_hosts)
            plain = {"kind": "llm", "provider": provider, "model": model, "effort": None}
            if provider == "routing-profile" and model != "free-team":
                plain = {"kind": "pool", "pool_id": model}
            role = (shared and (provider not in _LOCAL or character)
                    and route_billing_class(config, plain) == billing)
            if provider == "routing-profile" and not role:
                continue
            if not role and not allowed:
                continue
            # A cache label may include an endpoint or arbitrary upstream text.
            # Only the checked-in catalogue contributes display names.
            title = next((row.get("label") for row in catalog.STATIC_MODEL_CATALOG.get(provider, ())
                          if row.get("id") == model), None)
            if provider == "routing-profile":
                title = "Free Team"
                # edition:personal begin free-team
                from ..llm.gemini_free_models import BY_POOL

                title = BY_POOL[model].label if model in BY_POOL else title
                # edition:personal end free-team
            engine = {}
            if provider == "openai_compatible_local":
                projected = catalog._project_local_server(
                    config, {"id": model, "label": title or model},
                    fixed=bool(deployment and deployment.fixed),
                )
                title = projected["label"]
                engine = {key: projected[key] for key in ("server", "server_label")}
            options[provider, model] = ModelSelectionOption(
                **engine,
                disabled_by=model_ledger.route_disabled_by(config, executor, provider, model),
                provider=provider, model=model, label=title or model, billing=billing,
                automation=allowed, route=role, character=character and role,
                clip=role and provider in TARGET_CLIENT_PROVIDERS
                and provider not in automation._PROJECT_OVERVIEW_UNVERIFIED_CLI_PROVIDERS,
                vision=role and (provider in {"codex-cli", "antigravity-cli"}
                                 or catalog.model_supports_vision(provider, model) is True),
            )
    # A paused route can disappear from discovery (including the backing pool).
    # Keep only its saved identity for display, with no permission to add it.
    roles = config_get(config, "model_roles.roles", {})
    saved = [raw, *(config_get(config, f"model_routing.classes.{key}", {})
                    for key in ("vision", "clip_ingest", "clip_ingest_strong"))]
    if isinstance(roles, Mapping):
        for section in roles.values():
            if isinstance(section, Mapping):
                routes = section.get("routes")
                if isinstance(routes, list):
                    saved.extend(routes)
    for item in saved:
        if not isinstance(item, Mapping) or item.get("inherit"):
            continue
        provider = "routing-profile" if item.get("kind") == "pool" else item.get("provider")
        model = item.get("pool_id") if item.get("kind") == "pool" else item.get("model")
        if (not isinstance(provider, str) or provider not in visible
                or not _safe_model(model) or (provider, model) in options
                or model in (raw.get("api_key"), raw.get("base_url"))):
            continue
        reason = model_ledger.route_disabled_by(config, executor_id_for_provider(provider), provider, model)
        if reason:
            options[provider, model] = ModelSelectionOption(
                provider=provider, model=model, label=model, billing=_billing(config, provider, model),
                disabled_by=reason, automation=False, route=False, character=False, clip=False, vision=False,
            )
    return list(options.values())


def _inheritance(config: Any, raw: dict, deployment: Any, options: list[ModelSelectionOption]) -> InheritedModel | None:
    # Inherit only the live main transport. Never use the private endpoint or
    # API key as evidence that the shared route can be used.
    inherited = {"inherit": True, "mode": "inherit", "reasoning_effort": raw.get("reasoning_effort")}
    shared = TargetConfig(config, {_KEY: inherited})
    current = _current(shared, inherited, deployment)
    if (not current.provider or current.billing == "paid"
            or not catalog._has_provider_key(shared, current.provider)
            or main_billing_matches(shared, current.provider, current.model)):
        return None
    if not any(not option.disabled_by and option.automation and (current.provider not in _LOCAL or option.character)
               and option.provider == current.provider
               and option.model == current.model and option.billing == current.billing for option in options):
        return None
    return InheritedModel(provider=current.provider, model=current.model, billing=current.billing)


# Guard the *observed* decisions and the raw backing values. Defaults and
# environment overlays are not interchangeable with a missing persisted key.
_GUARDS = (
    _KEY, "llm_provider", "llm_model", "llm_billing", "agent_jobs.provider_billing",
    "agent_jobs.disabled_models", "aoidots.control_plane.paused_harnesses",
    *(path for paths, _ in automation._PROVIDER_BASE_URLS.values() for path in paths),
    *(path for paths, _ in automation._PROVIDER_CREDENTIALS.values() for path in paths),
    "gemini.base_url", "gemini_base_url",
    # edition:personal begin free-team
    "hiapi.base_url", "hiapi_base_url",
    # edition:personal end free-team
    "sglang.host", "sglang.port", "ollama.api_key", "sglang.api_key",
    "openai_compatible_local.llama_cpp.auto_start",
    "openai_compatible_local.model", "sglang.model", "ollama.model",
    "openai.billing_mode", "openai.data_sharing_incentive_enabled", "deployment", "enterprise_deployment",
    "llm_provider_visibility.hidden_provider_ids", "external_model_privacy.mode",
    "external_model_privacy.trusted_local_hosts",
)


def _observed(config: Any) -> dict:
    values = {}
    for key in _GUARDS:
        value = config_get(config, key, store.APP_CONFIG_MISSING)
        if value is not store.APP_CONFIG_MISSING:
            values[key] = copy.deepcopy(value)
    return values


def _view(config: Any, actor: str, stored: dict, live: dict,
          options: list[ModelSelectionOption] | None = None) -> ModelSelectionView:
    raw = live.get(_KEY, {})
    if not isinstance(raw, dict):
        raise SelectionConflict()
    deployment = resolve_llm_deployment(config)
    with billing_snapshot():
        if options is None:
            options = _choices(config, raw, deployment, actor)
        selected = _current(config, raw, deployment)
        inherited = _inheritance(config, raw, deployment, options)
    view = ModelSelectionView(revision="", project_automation=selected, inherited=inherited, options=options)
    # A keyed, process-local revision also notices a changed key/URL without
    # publishing a hash suitable for offline guessing. Restart -> reread.
    material = json.dumps([actor, Features.profile_name(), stored, live, view.model_dump()],
                          sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    view.revision = hmac.new(_SIGNING_KEY, material, hashlib.sha256).hexdigest()
    return view


@dataclass(frozen=True, repr=False)
class SelectionSnapshot:
    # Kept on the server only until the second identity check. The original
    # values are private, never part of a response or exception.
    stored: dict
    live: dict
    profile: str
    view: ModelSelectionView


def inspect_selection(config: Any, actor: str) -> SelectionSnapshot:
    with _PUBLISH_LOCK:
        stored = _observed(store.load_stored_app_config_sync())
        live = _observed(config)
        profile = Features.profile_name()
        view = _view(config, actor, stored, live)
        if live != _observed(config) or profile != Features.profile_name():
            raise SelectionConflict()
        return SelectionSnapshot(stored, live, profile, view)


def save_selection(config: Any, actor: str, snapshot: SelectionSnapshot,
                   update: ModelSelectionUpdate) -> ModelSelectionView:
    """Commit both mode representations together. Keep all other route fields
    in their respective owners (stored JSON and the effective runtime).
    """
    with _PUBLISH_LOCK:
        stored, live, view = snapshot.stored, snapshot.live, snapshot.view
        if (not hmac.compare_digest(view.revision, update.expected_revision)
                or live != _observed(config) or snapshot.profile != Features.profile_name()):
            raise SelectionConflict()
        raw, previous = live.get(_KEY, {}), stored.get(_KEY, {})
        if not isinstance(previous, dict) or any(raw.get(k) != v for k, v in previous.items()):
            raise SelectionConflict()
        fields = {"inherit": update.mode == "inherit", "mode": update.mode}
        if update.mode == "dedicated":
            target = next((item for item in view.options if item.provider == update.provider
                           and item.model == update.model and item.billing == update.billing), None)
            if target and target.disabled_by:
                raise SelectionRejected(model_ledger.disabled_message(target.disabled_by))
            if not target or not target.automation:
                raise SelectionRejected()
            fields.update(provider=update.provider, model=update.model)
        else:
            target = view.inherited
            if target is None:
                raise SelectionRejected()
        changes = {f"{_KEY}.{field}": value for field, value in fields.items()}
        if check_setting_changes(config, changes):
            raise SelectionRejected()
        revised = {**raw, **fields}
        after = {**stored, _KEY: {**previous, **fields}}
        # Changing mode/model never changes the allowed provider, credential
        # binding, effort or billing policy. Reuse this request's inventory.
        response = _view(TargetConfig(config, {_KEY: revised}), actor, after, {**live, _KEY: revised}, view.options)
        actual = response.project_automation
        if ((actual.provider, actual.model, actual.billing) != (target.provider, target.model, target.billing)
                or actual.mode != update.mode):
            raise SelectionRejected()
        expected = {key: stored.get(key, store.APP_CONFIG_MISSING) for key in _GUARDS}
        result = store.update_app_config_keys_sync(changes, expected_values=expected, raise_on_error=True)
        if result is False:
            raise SelectionConflict()
        if result is not True:
            raise RuntimeError("uncertain settings commit")
        confirmed = _observed(store.load_stored_app_config_sync())
        # An unrelated post-commit edit must not strand the old route in
        # memory. Publish only our verified target, and only if its private
        # runtime overlay has not been edited since the authorization check.
        if confirmed.get(_KEY) != after[_KEY] or config_get(config, _KEY, {}) != raw:
            raise SelectionConflict()
        config_set(config, _KEY, revised)
        if config_get(config, _KEY) != revised:
            raise RuntimeError("settings publication not confirmed")
        if confirmed != after or _observed(config) != {**live, _KEY: revised}:
            raise SelectionConflict()
        return response
