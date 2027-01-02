"""Database-backed application configuration storage."""

from __future__ import annotations

import copy
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from . import special_routes
from .config_defaults import load_default_config
from .features import Features
from .llm.provider_extensions import PROVIDER_IDS as EXTENSION_PROVIDER_IDS
# edition:personal begin voice
from .tts.irodori_config import normalize_irodori_settings
# edition:personal end voice
# edition:personal begin voice
from .tts.drama3_config import normalize_drama3_settings
# edition:personal end voice
from .security.field_crypto import (
    decrypt_json_secret_leaves,
    encrypt_json_secret_leaves,
)
from .utils.logging_config import FILE_ONLY_LOG_EXTRA


logger = logging.getLogger(__name__)
GLOBAL_CONFIG_KEY = "global"
# Identity-only marker for a dotted key that must not exist during a CAS.
APP_CONFIG_MISSING = object()


class AppConfigSnapshotUnavailable(RuntimeError):
    """The read-only effective configuration snapshot could not be loaded.

    This sentinel intentionally carries no database, decryption, endpoint, or
    provider details.  Overview workers use it to fail closed instead of
    silently routing a request through stale startup configuration.
    """

    code = "config_unavailable"

    def __init__(self) -> None:
        super().__init__(self.code)


OBSOLETE_AGENT_TOGGLE_KEYS = {
    "skills",
    "utility",
    "media",
}

# Legacy memory settings for the removed SentenceTransformer embedding path.
# Semantic conversation search is owned by CrossSessionMemoryService/src.rag
# (EmbeddingGemma 2 + Qdrant), so these keys have no runtime consumer and must not be
# retained in the persisted application configuration.
OBSOLETE_MEMORY_CONFIG_KEYS = {
    "embedding_model",
    "preload_embedding_model",
}

_WRITING_MODEL_ROUTING_DEFAULT: Dict[str, Any] = {
    "inherit": True,
    "provider": "",
    "model": "",
    "base_url": "",
    "api_key": "",
    "reasoning_effort": "",
}

def _migrate_external_model_privacy(value: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure the independent external model privacy policy has a mode."""
    migrated = copy.deepcopy(value)
    privacy = migrated.get("external_model_privacy")
    if not isinstance(privacy, dict):
        privacy = {}
        migrated["external_model_privacy"] = privacy
    if "mode" not in privacy:
        try:
            privacy["mode"] = "protected" if Features.is_enterprise() else "direct"
        except Exception:  # noqa: BLE001
            privacy["mode"] = "direct"
    return migrated


def _migrate_writing_model_routing(value: Dict[str, Any]) -> Dict[str, Any]:
    """既存 DB 設定へ執筆クラスだけを一度補完する。

    既存の ``writing`` がある場合は、空値を含めてユーザー設定を変更しない。
    API キーの実値を新設することもない。
    """

    migrated = copy.deepcopy(value)
    routing = migrated.get("model_routing")
    if not isinstance(routing, dict):
        routing = {}
        migrated["model_routing"] = routing
    classes = routing.get("classes")
    if not isinstance(classes, dict):
        classes = {}
        routing["classes"] = classes
    if "writing" not in classes:
        classes["writing"] = copy.deepcopy(_WRITING_MODEL_ROUTING_DEFAULT)
    return migrated


def _migrate_clip_ingest_strong(value: Dict[str, Any]) -> Dict[str, Any]:
    migrated = copy.deepcopy(value)
    routing = migrated.setdefault("model_routing", {})
    if not isinstance(routing, dict):
        routing = migrated["model_routing"] = {}
    classes = routing.setdefault("classes", {})
    if not isinstance(classes, dict):
        classes = routing["classes"] = {}
    classes.setdefault("clip_ingest_strong", {"inherit": True})
    return migrated


def _load_legacy_yaml(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Failed to read legacy config YAML %s: %s", path, exc)
        return None


def _fill_missing_defaults(value: Any, defaults: Any, *, _path: tuple[str, ...] = ()) -> Any:
    """Return value with missing keys filled from defaults, preserving user values."""
    if not isinstance(value, dict) or not isinstance(defaults, dict):
        return copy.deepcopy(value)

    merged = copy.deepcopy(value)
    for key, default_value in defaults.items():
        if key not in merged:
            merged[key] = copy.deepcopy(default_value)
        elif _path == ("agent_jobs",) and key in {"model_catalog", "model_selection"}:
            # Explicitly saved maps are atomic user preferences.
            continue
        elif isinstance(merged[key], dict) and isinstance(default_value, dict):
            merged[key] = _fill_missing_defaults(merged[key], default_value, _path=(*_path, str(key)))
    return merged


#: 廃止したGPT-6.2 Sol / GPT-6.2 Astraの台帳行。
RETIRED_LEDGER_IDS = frozenset((
    "codex_sol", "codex_sol_low", "openai_sol_credit", "codex_astra", "codex_astra_low",
    "codex_astra_medium", "codex_astra_xhigh", "codex_astra_max", "codex_astra_ultra",
))


def _retired_model(model: Any) -> bool:
    from .llm.deployment_resolver import is_withdrawn
    return is_withdrawn(model)


def _retired(route: Any) -> bool:
    return isinstance(route, dict) and _retired_model(route.get("model"))


def prune_active_routes(config: dict[str, Any]) -> None:
    """Clean the copied live settings, leaving history and pricing untouched."""
    if _retired_model(config.get("llm_model")):
        config.pop("llm_model")
        config.pop("llm_provider", None)
        config.pop("llm_billing", None)
    elif _retired(config.get("llm_billing")):
        config.pop("llm_billing")

    def prune(node: Any) -> None:
        if isinstance(node, list):
            node[:] = [item for item in node if not _retired(item)]
            for item in node:
                prune(item)
        elif isinstance(node, dict):
            if _retired(node):
                node.pop("model")
            if _retired_model(node.get("llm_model")):
                node.pop("llm_model")
            updated = without_retired_routes(node)
            if updated is not node:
                node.clear()
                node.update(updated)
            for name, item in node.items():
                if name not in {"model_lifecycle", "history"}:
                    prune(item)

    for key in ("model_roles", "agent_jobs", "writing", "openai", "codex_cli", "keyword_detection"):
        prune(config.get(key))


def without_retired_routes(overrides: Any) -> Any:
    """Return overrides without retired routes, or the same object when none are named."""
    if not isinstance(overrides, dict):
        return overrides
    changed = False
    result = {}
    for name, block in overrides.items():
        routes = block.get("routes") if isinstance(block, dict) else None
        if not isinstance(routes, list) or not any(_retired(route) for route in routes):
            result[name] = block
            continue
        kept = [route for route in routes if not _retired(route)]
        if not kept:
            # Nothing usable is left: drop the block and fall back to the defaults.
            changed = True
            continue
        updated = {**block, "routes": kept}
        count = block.get("primary_count")
        if type(count) is int:
            removed = sum(1 for route in routes[:count] if _retired(route))
            updated["primary_count"] = max(1, min(len(kept), count - removed))
        result[name] = updated
        changed = True
    return result if changed else overrides


def _prune_retired_models(cleaned: Dict[str, Any]) -> None:
    prune_active_routes(cleaned)
    dots = cleaned.get("aoidots")
    control = dots.get("control_plane") if isinstance(dots, dict) else None
    if isinstance(control, dict) and isinstance(control.get("paused_harnesses"), list):
        control["paused_harnesses"] = [key for key in control["paused_harnesses"] if key != "dola"]
    jobs = cleaned.get("agent_jobs")
    if not isinstance(jobs, dict):
        return
    _migrate_dots_selection(jobs)


def _migrate_dots_selection(jobs: dict[str, Any]) -> None:
    """Strip obsolete route preferences even on import of an already-versioned snapshot.

    Retired route overrides and executor lists never imply a model-wide ban.
    """
    from .jobs.model_catalog import RETIRED_ROUTES, ROUTE_MODELS, DEFAULT_MODELS
    from .jobs.model_selection import validate

    for name in ("score_auto_adjust", "quality_thresholds", "role_affinity", "model_scores"):
        jobs.pop(name, None)
    if "model_ledger" in jobs or "enabled_executors" in jobs:
        jobs.pop("model_ledger", None)
        jobs.pop("enabled_executors", None)
        jobs.setdefault("disabled_models", [])

    # Some retired route IDs name models which are still active on another
    # provider. Remove a model-level reference only if no registration remains.
    retired_models = {ROUTE_MODELS[key] for key in RETIRED_ROUTES} - DEFAULT_MODELS.keys()

    def retired(ident: Any) -> bool:
        return isinstance(ident, str) and (
            ident in RETIRED_LEDGER_IDS or ident in RETIRED_ROUTES or _retired_model(ident)
            or ident in retired_models or ident in {"gemini-4-carbon-high", "gemini-4-carbon-medium", "gemini-4-carbon-low"}
        )

    if isinstance(jobs.get("disabled_models"), list):
        jobs["disabled_models"] = [key for key in jobs["disabled_models"] if not retired(key)]
    catalog = jobs.get("model_catalog")
    if isinstance(catalog, dict):
        for ident in list(catalog):
            if retired(ident):
                catalog.pop(ident)

    selection = jobs.get("model_selection")
    if not isinstance(selection, dict):
        return
    if selection.get("version") != 2:
        # The old lists used route IDs and encoded a different policy for every
        # role. Adopt the approved orders once, retaining later owner edits.
        if "version" not in selection or selection.get("version") == 1:
            jobs["model_selection"] = validate({})
        return
    for key in ("mode", "costs", "auto_learn", "premium_models", "role_affinity"):
        selection.pop(key, None)

    # Extend v2 snapshots in place. Do not rebuild the other roles from today's
    # defaults: owner orders, minimum scores, efforts and exceptions are durable.
    defaults = validate({})
    order = selection.setdefault("role_order", {})
    if isinstance(order, dict):
        order.setdefault("research", defaults["role_order"]["research"])
        for role, groups in order.items():
            if isinstance(groups, list):
                kept = [[ident for ident in group if not retired(ident)]
                        if isinstance(group, list) else group for group in groups]
                order[role] = [group for group in kept if group != []]
    roles = selection.setdefault("roles", {})
    if isinstance(roles, dict):
        roles.setdefault("research", defaults["roles"]["research"])
        for role in roles.values():
            if not isinstance(role, dict):
                continue
            for key in ("reserve", "banned"):
                if isinstance(role.get(key), list):
                    role[key] = [ident for ident in role[key] if not retired(ident)]
            efforts = role.get("efforts")
            if isinstance(efforts, dict):
                role["efforts"] = {k: v for k, v in efforts.items() if not retired(k)}


def _prune_obsolete_app_config(value: Dict[str, Any]) -> Dict[str, Any]:
    """Drop stale config branches that no longer have a runtime owner."""
    cleaned = copy.deepcopy(value)
    _prune_retired_models(cleaned)
    # edition:personal begin personal-ai
    cleaned.pop("muse_chat", None)
    # edition:personal end personal-ai
    cleaned.pop("model_sharing", None)
    # 廃止したOpenCode IP Rotator providerの設定。Main選択が残る場合は
    # 既定値へ戻し、他providerの設定には触れない。
    cleaned.pop("opencode_ip_rotator", None)
    if str(cleaned.get("llm_provider") or "").strip() == "opencode-ip-rotator":
        cleaned.pop("llm_provider", None)
        cleaned.pop("llm_model", None)

    # edition:personal begin personal-ai
    chatgpt_web = cleaned.get("chatgpt_web")
    if isinstance(chatgpt_web, dict):
        # Web版ChatGPTは表示ありでのみ操作し、旧headless設定は廃止する。
        chatgpt_web.pop("headless", None)
    # edition:personal end personal-ai

    agents = cleaned.get("agents")
    if isinstance(agents, dict):
        for agent_key in OBSOLETE_AGENT_TOGGLE_KEYS:
            agents.pop(agent_key, None)

    memory = cleaned.get("memory")
    if isinstance(memory, dict):
        for memory_key in OBSOLETE_MEMORY_CONFIG_KEYS:
            memory.pop(memory_key, None)

    # edition:personal begin voice
    tts_settings = cleaned.get("tts_settings")
    if isinstance(tts_settings, dict):
        for engine_key in ("irodori_tts", "miotts"):
            engine_settings = tts_settings.get(engine_key)
            if isinstance(engine_settings, dict):
                engine_settings.pop("cache_dir", None)
        irodori_settings = tts_settings.get("irodori_tts")
        if isinstance(irodori_settings, dict):
            normalize_irodori_settings(irodori_settings)
        drama3_settings = tts_settings.get("drama3_tts")
        if isinstance(drama3_settings, dict):
            normalize_drama3_settings(drama3_settings)
    # edition:personal end voice

    tts = cleaned.get("tts")
    if isinstance(tts, dict):
        yomi_settings = tts.get("yomi_linter")
        if isinstance(yomi_settings, dict):
            yomi_settings.pop("cache_dir", None)

    openrouter = cleaned.get("openrouter")
    model_provider_options = (
        openrouter.get("model_provider_options")
        if isinstance(openrouter, dict)
        else None
    )
    if isinstance(model_provider_options, dict):
        # 廃止したDecart固定プロファイル。DecartはOpenRouterで対象モデルを
        # 提供しなくなり、固定が残ると全要求が404になる。経路指定だけを外し、
        # zdr / data_collection などのプライバシー指定は保持する。
        for model_slug in list(model_provider_options):
            options = model_provider_options[model_slug]
            if not isinstance(options, dict) or options.get("only") != ["decart"]:
                continue
            for field in ("only", "order", "allow_fallbacks", "require_parameters"):
                options.pop(field, None)
            if not options:
                model_provider_options.pop(model_slug)

    return cleaned


# AoiDots 設定の画面に無い設定は持たない。ここの項目は値をコードの定数にしたか、
# 機能ごと廃止したもの。画面に出す設定を足すときだけ保存先を増やす。
_HIDDEN_BRANCHES = (
    "agent_harness", "legacy_snapshots", "decision_layer", "routing_profiles", "shared_resources",
    "client_development",
    # edition:personal begin voice
    "live_voice",
    # edition:personal end voice
    "local_agent_tasks", "cloud_delegation", "model_delegation",
    "harness_execution", "dots_dialogue", "knowledge_notes",
)
_HIDDEN_KEYS: dict[str, tuple[str, ...]] = {
    "agent_jobs": (
        "approval_policy", "prepaid_balances", "local_route", "chat_disabled_routes", "response_timeouts",
        "quota_windows", "hold_gemini_until_free_auth_repaired", "execution_audit", "decision_prune",
        "stall_minutes", "fastsh_path", "auto_fallback_executors",
    ),
    "anthropic": ("setup_applied",),
    "mistral_vibe": ("setup_applied",),
    "mistral": ("setup_applied",),
    "opencode_free": ("setup_applied",),
    "agents": ("model", "provider", "import", "writing", "scenario"),
    "aoidots": ("single_pass_intent",),
    # edition:personal begin crowdworks
    "crowdworks": (
        "evaluation_fallback", "agent_scan_shadow_enabled", "agent_scan_policy_id", "estimate_sanity",
    ),
    # edition:personal end crowdworks
    # edition:personal begin free-team
    "free_cloud": ("model_response_timeouts", "setup_applied"),
    # edition:personal end free-team
    # edition:personal begin personal-ai
    "gpt_dots": ("timeout_seconds", "prompt_prefix"),
    # edition:personal end personal-ai
}


def _prune_hidden_settings(config: Dict[str, Any]) -> None:
    """Remove settings without a control on the screen; safe to repeat."""
    for name in _HIDDEN_BRANCHES:
        config.pop(name, None)
    for name, keys in _HIDDEN_KEYS.items():
        branch = config.get(name)
        if isinstance(branch, dict):
            for key in keys:
                branch.pop(key, None)
            # edition:personal begin crowdworks
            if not branch and name == "crowdworks":
                config.pop(name)
            # edition:personal end crowdworks
    # edition:personal begin free-team
    # Whether a provider is used is said in one place: aoidots.control_plane.paused_harnesses.
    from .llm.free_cloud_providers import PROVIDER_IDS
    for name in PROVIDER_IDS:
        if isinstance(config.get(name), dict):
            config[name].pop("enabled", None)
            if not config[name]:
                config.pop(name)
    # edition:personal end free-team
    jobs = config.get("agent_jobs")
    if not isinstance(jobs, dict):
        return

    from .jobs.model_selection import without_retired as selection_without_retired
    from .jobs.prepaid_allowance import billing_of

    for key in ("self_pay_disabled", "self_pay_exceptions", "workspace_work"):
        jobs.pop(key, None)
    plane = config.get("aoidots", {}).get("control_plane") if isinstance(config.get("aoidots"), dict) else None
    paused = plane.get("paused_harnesses") if isinstance(plane, dict) else None
    jobs["provider_billing"] = billing_of(paused if isinstance(paused, list) else ())

    if isinstance(jobs.get("model_selection"), dict):
        jobs["model_selection"] = selection_without_retired(jobs["model_selection"])
    teams = jobs.get("specialty_teams")
    if isinstance(teams, dict):
        for team in teams.values():
            if isinstance(team, dict):
                team.pop("paid_fallback", None)
    # カンバンの「同時に進める数」（``aoidots.kanban.max_concurrent``）ひとつにまとめた。
    for key in ("task_dispatch", "agents", "v2_orchestrator"):
        jobs.pop(key, None)
    allowance = jobs.get("credit_allowance")
    if isinstance(allowance, dict):
        for record in allowance.values():
            if isinstance(record, dict):
                record.pop("migration_note", None)


def _migrate_shared_integrations(value: Dict[str, Any]) -> Dict[str, Any]:
    """Move legacy per-feature availability toggles to the Shared Integration.

    A keyword detector preference is deliberately not used as the integration
    availability source.  Existing users' explicit legacy toggles are copied
    once; a fresh seed gets the disabled default from ``config_defaults``.
    """
    # edition:personal begin media
    migrated = copy.deepcopy(value)
    integrations = migrated.get("integrations")
    if not isinstance(integrations, dict):
        integrations = {}
        migrated["integrations"] = integrations
    spotify_integration = integrations.get("spotify")
    if not isinstance(spotify_integration, dict):
        spotify_integration = {}
        integrations["spotify"] = spotify_integration
    if "enabled" not in spotify_integration:
        legacy_enabled: Any = None
        legacy_spotify = migrated.get("spotify")
        if isinstance(legacy_spotify, dict) and "enabled" in legacy_spotify:
            legacy_enabled = legacy_spotify.get("enabled")
        agents = migrated.get("agents")
        if legacy_enabled is None and isinstance(agents, dict):
            legacy_agent_spotify = agents.get("spotify")
            if isinstance(legacy_agent_spotify, dict) and "enabled" in legacy_agent_spotify:
                legacy_enabled = legacy_agent_spotify.get("enabled")
        # Absence is the new safe default; an explicit legacy value is copied
        # once, then the obsolete toggle is removed so the App Config has one
        # canonical integration source.  Keyword detection remains separate.
        spotify_integration["enabled"] = bool(legacy_enabled) if legacy_enabled is not None else False
    legacy_spotify = migrated.get("spotify")
    if isinstance(legacy_spotify, dict):
        legacy_spotify.pop("enabled", None)
        if not legacy_spotify:
            migrated.pop("spotify", None)
    agents = migrated.get("agents")
    if isinstance(agents, dict):
        legacy_agent_spotify = agents.get("spotify")
        if isinstance(legacy_agent_spotify, dict):
            legacy_agent_spotify.pop("enabled", None)
            if not legacy_agent_spotify:
                agents.pop("spotify", None)
    return migrated
    # edition:personal end media
    return copy.deepcopy(value)


# 旧 config_defaults が自動充填していた既定値。ユーザーが触っていない証拠なので、
# これと完全一致する場合だけ新しい既定値へ載せ替える。1文字でも違えばユーザー設定
# とみなして保持する。
_LEGACY_AUTOFILLED_DEFAULTS: tuple[tuple[tuple[str, ...], Any], ...] = (
    (("os_operations", "protected_paths"), ["C:\\", "D:\\", "E:\\", "F:\\", "G:\\"]),
    (("agentic_completion", "max_rounds"), 2),
    (("keyword_detection", "llm_model"), "gpt-5-mini"),
    # ``realtime_character_tts`` was temporarily removed from the shipped
    # seed.  Treat the resulting native-only list as an untouched generated
    # value, while preserving an explicit user choice marked by the atomic
    # settings API below.
    # edition:personal begin voice
    (("voice_sessions", "allowed_modes"), ["realtime_native"]),
    # edition:personal end voice
    # OpenRouter tool use shipped default-off.  A stored ``false`` without the
    # explicit-user marker is that generated value and follows the new default.
    (("openrouter", "enable_tools"), False),
    # Browser operation ran through a PC Bridge by default.  It now runs on this
    # server (local); a stored "bridge" was only the generated default, since the
    # settings API never exposed browser.backend.
    (("browser", "backend"), "bridge"),
)

# The retired compact OpenAI model identifier must not survive in the persisted
# application configuration.  Keep the legacy token assembled here rather than
# sprinkling it through the runtime; this helper is migration-only and never
# chooses the legacy model for a request.
_LEGACY_COMPACT_MODEL = "gpt-4o-" + "mini"

# Provider-specific model keys are the existing config authority.  Migration
# reads the current seed through these paths rather than inventing a second
# catalog or silently forcing every provider onto the OpenAI model.
_PROVIDER_MODEL_CONFIG_PATHS: dict[str, tuple[str, ...]] = {
    "openai": ("openai", "model"),
    "openrouter": ("openrouter", "model"),
    "gemini": ("gemini", "model"),
    "deepseek": ("deepseek", "model"),
    "deepinfra": ("deepinfra", "model"),
    # edition:personal begin free-team
    "hiapi": ("hiapi", "model"),
    # edition:personal end free-team
    "opencode-go": ("opencode-go", "model"),
    # edition:personal begin free-team
    **{pid: (pid, "model") for pid in EXTENSION_PROVIDER_IDS},
    # edition:personal end free-team
    "kimi": ("kimi", "model"),
    "ollama": ("ollama", "model"),
    "sglang": ("sglang", "model"),
    "openai_compatible_local": ("openai_compatible_local", "model"),
    "codex-cli": ("codex_cli", "model"),
    "claude-cli": ("claude_cli", "model"),
    "grok-cli": ("grok_cli", "model"),
    "antigravity-cli": ("antigravity_cli", "model"),
}


def _dotted_config_value(value: Any, path: tuple[str, ...]) -> Any:
    current = value
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _normalise_provider_id(provider: Any) -> str:
    return str(provider or "").strip().lower().replace("_", "-")


def _canonical_model_for_provider(provider: Any, seed: Dict[str, Any]) -> str:
    """Resolve a migration replacement from the provider's existing seed."""

    if not isinstance(seed, dict):
        seed = {}
    provider_id = _normalise_provider_id(provider)
    # ``openai_compatible_local`` normalises to a dashed spelling above, while
    # the seed uses the underscored config key.
    if provider_id == "openai-compatible-local":
        provider_id = "openai_compatible_local"
    path = _PROVIDER_MODEL_CONFIG_PATHS.get(provider_id)
    candidate = _dotted_config_value(seed, path) if path else None
    if candidate is None or not str(candidate).strip():
        if provider_id == "openai":
            candidate = seed.get("llm_model")
    candidate_text = str(candidate or "").strip()
    if _is_legacy_compact_model(candidate_text):
        # A caller may pass an old external seed as ``seed_override``.  Never
        # use that old value as the migration replacement.
        return ""
    return candidate_text


def _is_legacy_compact_model(value: Any) -> bool:
    text = str(value or "").strip()
    model_id = text.rsplit("/", 1)[-1].lower()
    if model_id == _LEGACY_COMPACT_MODEL:
        return True
    # Also retire dated/realtime snapshots such as ``...-2024-07-18``.  The
    # runtime resolver rejects the whole retired family, so persisted config
    # must not reintroduce one through a voice or specialist route.
    return model_id.startswith(_LEGACY_COMPACT_MODEL + "-")


def _migrate_legacy_compact_models(
    value: Dict[str, Any], seed: Dict[str, Any]
) -> Dict[str, Any]:
    """Replace retired compact-model values in persisted config.

    This walks only model-bearing keys, preserving arbitrary strings elsewhere.
    The provider on each route wins; otherwise the surrounding provider branch,
    then the top-level provider, determines the replacement.  Unknown provider
    values fail closed to an empty model instead of falling through to OpenAI.
    """

    migrated = copy.deepcopy(value)
    seed = seed if isinstance(seed, dict) else {}
    root_provider = migrated.get("llm_provider") or seed.get("llm_provider")
    model_keys = {
        "model",
        "llm_model",
        "openai_model",
        "openrouter_model",
        "gemini_model",
        "deepseek_model",
        "deepinfra_model",
        "kimi_model",
        "ollama_model",
        "sglang_model",
        "openai_compatible_local_model",
        "codex_model",
        "claude_model",
        "grok_model",
        "antigravity_cli_model",
    }
    provider_key_aliases = {
        "openai_model": "openai",
        "openrouter_model": "openrouter",
        "gemini_model": "gemini",
        "deepseek_model": "deepseek",
        "deepinfra_model": "deepinfra",
        "kimi_model": "kimi",
        "ollama_model": "ollama",
        "sglang_model": "sglang",
        "openai_compatible_local_model": "openai_compatible_local",
        "codex_model": "codex-cli",
        "claude_model": "claude-cli",
        "grok_model": "grok-cli",
        "antigravity_cli_model": "antigravity-cli",
    }

    def visit(node: Any, inherited_provider: Any, branch_name: str = "") -> None:
        if isinstance(node, list):
            for item in node:
                visit(item, inherited_provider, branch_name)
            return
        if not isinstance(node, dict):
            return

        local_provider = node.get("provider") or inherited_provider
        branch_provider = (
            branch_name
            if branch_name in _PROVIDER_MODEL_CONFIG_PATHS
            else local_provider
        )
        for key, child in list(node.items()):
            provider_for_key = provider_key_aliases.get(key, branch_provider)
            if key in model_keys and _is_legacy_compact_model(child):
                replacement = _canonical_model_for_provider(provider_for_key, seed)
                # A top-level model with no provider is an invalid route.  Use
                # the canonical OpenAI seed only when the provider is actually
                # OpenAI; all other unresolved routes remain fail-closed.
                node[key] = replacement
                logger.warning(
                    "Migrated retired compact model at %s to %s",
                    key,
                    replacement or "<empty/fail-closed>",
                )
                continue
            child_branch = key if key in _PROVIDER_MODEL_CONFIG_PATHS else branch_name
            visit(child, provider_for_key, child_branch)

    visit(migrated, root_provider)
    return migrated

# edition:personal begin voice
VOICE_SESSION_ALLOWED_MODES_SOURCE_KEY = "allowed_modes_source"
# edition:personal end voice
# edition:personal begin voice
VOICE_SESSION_ALLOWED_MODES_USER_PROVENANCE = "user"
# edition:personal end voice
OPENROUTER_ENABLE_TOOLS_KEY = "openrouter.enable_tools"
OPENROUTER_ENABLE_TOOLS_SOURCE_KEY = "enable_tools_source"
OPENROUTER_ENABLE_TOOLS_SOURCE_PATH = "openrouter.enable_tools_source"
OPENROUTER_ENABLE_TOOLS_USER_PROVENANCE = "user"

# ``review_max_rounds`` was accidentally shipped as 120 in older config
# seeds.  Keep a small schema marker in the JSON config so the one-time repair
# is idempotent and an explicitly customized value can be distinguished from a
# value that has already passed through the repair.
APP_CONFIG_SCHEMA_VERSION = 27
LOCAL_INPUT_WINDOW_SCHEMA_VERSION = 27
LOCAL_PROGRESS_SCHEMA_VERSION = 26
EXPLICIT_CHAT_MODEL_SCHEMA_VERSION = 25
ROUTE_SWITCHES_SCHEMA_VERSION = 24
CREDIT_ALLOWANCE_SCHEMA_VERSION = 19
BASALT_PRIMARY_SCHEMA_VERSION = 18
QWEN4_BASALT_SCHEMA_VERSION = 17
#: Unbound v1.1 weights were removed; its selections and folder move to v1.3.
QWEN4_UNBOUND_V13_SCHEMA_VERSION = 16
QWEN4_UNBOUND_SCHEMA_VERSION = 14
HY4_LOCAL_ROUTE_SCHEMA_VERSION = 13
RETIRED_LOCAL_MODELS = frozenset({
    "deepseek-v4.1-flash-1017-local-iq2_xs", "hemmingway-1",
    # edition:personal begin personal
    "qwen3.8-flash-next-uncensored",
    # edition:personal end personal
    # edition:personal begin nsfw
    "dark-scarlett-27b-v2.0", "dark-scarlett-26b-a4b-v1.0",
    # edition:personal end nsfw
    "lfm2.5-24b-a2b-q6_k", "bonsai-2.5-27b-ternary", "qwen2.5:0.5b",
})
OPENAI_SOL_SCHEMA_VERSION = 11
OPENAI_SOL_ACTIVE_ROUTES_SCHEMA_VERSION = 12
#: The model ledger replaced the fixed route table, its manual cells and the specialty share.
MODEL_LEDGER_SCHEMA_VERSION = 8
GROK_CLI_MODEL_SCHEMA_VERSION = 7
LEGACY_GROK_BUILD_MODEL = "grok-build"
GROK_CLI_DEFAULT_MODEL = "grok-4.7"
LEGACY_REVIEW_MAX_ROUNDS_DEFAULT = 120
REVIEW_MAX_ROUNDS_SCHEMA_VERSION = 2
LEGACY_AGENTIC_COMPLETION_DEFAULTS: Dict[str, Any] = {
    "max_rounds": 12,
    "max_tool_rounds": 24,
    "managed_workspace_max_rounds": 2,
    "work_max_rounds": 120,
    "assisted_work_max_rounds": 120,
    "autonomous_work_max_rounds": 120,
    "review_max_rounds": LEGACY_REVIEW_MAX_ROUNDS_DEFAULT,
    "project_progress_max_rounds": 120,
}
REVIEW_MAX_ROUNDS_PROVENANCE_KEY = "review_max_rounds_source"
REVIEW_MAX_ROUNDS_USER_PROVENANCE = "user"
REVIEW_MAX_ROUNDS_CUSTOM_PROVENANCE = frozenset(
    {"user", "custom", "explicit", "operator"}
)


def _config_schema_version(value: Any) -> int:
    """Return a positive app-config schema version, or zero when absent."""

    if not isinstance(value, dict):
        return 0
    try:
        parsed = int(value.get("app_config_schema_version", 0))
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _migrate_legacy_autofilled_defaults(
    value: Dict[str, Any], seed: Dict[str, Any]
) -> Dict[str, Any]:
    """Replace untouched legacy auto-fill values with the current defaults."""
    migrated = _migrate_legacy_compact_models(value, seed)

    for path, legacy_value in _LEGACY_AUTOFILLED_DEFAULTS:
        stored_parent: Any = migrated
        seed_parent: Any = seed
        for key in path[:-1]:
            if not isinstance(stored_parent, dict) or not isinstance(seed_parent, dict):
                stored_parent = None
                break
            stored_parent = stored_parent.get(key)
            seed_parent = seed_parent.get(key)
        leaf = path[-1]
        if not isinstance(stored_parent, dict) or not isinstance(seed_parent, dict):
            continue
        if leaf not in stored_parent or leaf not in seed_parent:
            continue
        if stored_parent[leaf] != legacy_value:
            continue
        if seed_parent[leaf] == legacy_value:
            continue
        # edition:personal begin voice
        if path == ("voice_sessions", "allowed_modes"):
            source = str(
                stored_parent.get(VOICE_SESSION_ALLOWED_MODES_SOURCE_KEY) or ""
            ).strip().lower()
            if source == VOICE_SESSION_ALLOWED_MODES_USER_PROVENANCE or bool(
                stored_parent.get("allowed_modes_customized")
            ):
                continue
        # edition:personal end voice
        if path == ("openrouter", "enable_tools"):
            source = str(
                stored_parent.get(OPENROUTER_ENABLE_TOOLS_SOURCE_KEY) or ""
            ).strip().lower()
            if source == OPENROUTER_ENABLE_TOOLS_USER_PROVENANCE:
                continue
        stored_parent[leaf] = copy.deepcopy(seed_parent[leaf])
        logger.info(
            "Migrated untouched legacy default %s to the current value",
            ".".join(path),
        )

    # Older databases can contain the accidental review default of 120.  The
    # unversioned form is migrated only when the whole known legacy
    # ``agentic_completion`` seed shape is still present.  This avoids treating
    # an arbitrary user payload as a generated default.  A caller that has
    # intentionally chosen 120 can preserve it in an unversioned payload with
    # ``review_max_rounds_source=user``; the update path writes this provenance
    # marker for future changes.  Once marked, the migration is idempotent.
    stored_schema_version = _config_schema_version(value)
    if stored_schema_version < REVIEW_MAX_ROUNDS_SCHEMA_VERSION:
        stored_agentic = migrated.get("agentic_completion")
        seed_agentic = seed.get("agentic_completion")
        if isinstance(stored_agentic, dict) and isinstance(seed_agentic, dict):
            stored_review = stored_agentic.get("review_max_rounds")
            seed_review = seed_agentic.get("review_max_rounds")
            provenance = str(
                stored_agentic.get(REVIEW_MAX_ROUNDS_PROVENANCE_KEY) or ""
            ).strip().lower()
            explicit_custom = provenance in REVIEW_MAX_ROUNDS_CUSTOM_PROVENANCE or bool(
                stored_agentic.get("review_max_rounds_customized")
            )
            legacy_shape_matches = all(
                stored_agentic.get(key) == expected
                for key, expected in LEGACY_AGENTIC_COMPLETION_DEFAULTS.items()
            )
            if (
                stored_review == LEGACY_REVIEW_MAX_ROUNDS_DEFAULT
                and seed_review != LEGACY_REVIEW_MAX_ROUNDS_DEFAULT
                and not explicit_custom
                and legacy_shape_matches
            ):
                stored_agentic["review_max_rounds"] = copy.deepcopy(seed_review)
                logger.info(
                    "Migrated untouched legacy default agentic_completion.review_max_rounds "
                    "from %s to %s",
                    LEGACY_REVIEW_MAX_ROUNDS_DEFAULT,
                    seed_review,
                )

            # Keep the marker alongside an existing agentic config so this
            # migration is idempotent even when callers invoke the helper
            # directly instead of going through ``_fill_missing_defaults``.
            if "review_max_rounds" in stored_agentic:
                migrated["app_config_schema_version"] = max(
                    REVIEW_MAX_ROUNDS_SCHEMA_VERSION,
                    _config_schema_version(value),
                )

    return migrated


def _migrate_route_billing(value: Dict[str, Any]) -> None:
    """Mark only routes that could use paid billing under the old settings."""
    jobs = value.get("agent_jobs")
    permissions = jobs.get("provider_billing") if isinstance(jobs, dict) else None
    if not isinstance(permissions, dict):
        return

    openai_paid = False
    if permissions.get("openai") == "paid":
        openai_paid = True
        # edition:personal begin free-team
        from .services.free_team_service import FreeTeamUnavailableError, openai_billing_mode

        try:
            openai_paid = openai_billing_mode(value) == "paid"
        except FreeTeamUnavailableError:
            # Invalid legacy settings do not authorize a charge.
            openai_paid = False
        # edition:personal end free-team

    def was_paid(provider: Any, model: Any) -> bool:
        provider = str(provider or "").strip().lower()
        model = str(model or "").strip().lower()
        if provider == "openai":
            return openai_paid
        return False

    def mark_routes(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                mark_routes(item)
        elif isinstance(node, dict):
            if node.get("kind") == "llm" or (
                "kind" not in node and "pool_id" not in node
                and "provider" in node and "model" in node
            ):
                if "billing" not in node and was_paid(node.get("provider"), node.get("model")):
                    node["billing"] = "paid"
            else:
                for item in node.values():
                    mark_routes(item)

    roles = value.get("model_roles")
    if isinstance(roles, dict):
        mark_routes(roles.get("roles"))
    if "llm_billing" not in value and str(value.get("llm_model") or "").strip() and was_paid(value.get("llm_provider"), value.get("llm_model")):
        value["llm_billing"] = {"provider": str(value["llm_provider"]).strip().lower(), "model": str(value["llm_model"]).strip()}


def _migrate_model_ledger(value: Dict[str, Any]) -> None:
    """工程の固定の表から、モデルの台帳へ移す（一度だけ）。

    * 工程×難易度の手動の上書き（``difficulty_routes``）と自動の予備の CLI 一覧
      （``auto_fallback_executors``）は台帳からの生成に置き換わったので消す。
    * 廃止した専用チームの構成員の指定は、登録した特別経路が消す（``migrate_specialty_config``）。
    * 経路の ``balance_group`` は廃止したので、用途別の経路から消す。
    """
    jobs = value.get("agent_jobs")
    if not isinstance(jobs, dict):
        return
    jobs.pop("difficulty_routes", None)
    jobs.pop("auto_fallback_executors", None)
    special_routes.current().migrate_specialty_config(jobs)

    def drop_groups(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                drop_groups(item)
        elif isinstance(node, dict):
            node.pop("balance_group", None)
            for item in node.values():
                drop_groups(item)

    drop_groups(value.get("model_roles"))


def _migrate_grok_cli_model(value: Dict[str, Any]) -> None:
    """Grok Build CLI のモデルが前の既定値のままのときだけ ``grok-4.7`` へ進める。

    利用者が自分で選んだモデルは上書きしない。
    """
    grok_cli = value.get("grok_cli")
    if isinstance(grok_cli, dict) and grok_cli.get("model") == LEGACY_GROK_BUILD_MODEL:
        grok_cli["model"] = GROK_CLI_DEFAULT_MODEL


def _migrate_openai_sol_active_routes(value: Dict[str, Any]) -> None:
    from .llm.codex_models import CODEX_DEFAULT_MODEL
    from .llm.sol_model_upgrade import CURRENT_SOL_MODEL, OLD_SOL_MODEL, upgrade_sol_routes

    marker = value.get("llm_billing")
    paid_main = (isinstance(marker, dict) and marker.get("provider") == value.get("llm_provider")
                 and marker.get("model") == OLD_SOL_MODEL)
    # Do not rewrite archived configuration snapshots, usage or pricing records.
    for key in ("model_roles", "agent_jobs", "writing", "openai", "codex_cli"):
        if key in value:
            value[key] = upgrade_sol_routes(value[key])
    if (value.get("llm_provider") in {"openai", "codex-cli"}
            and value.get("llm_model") == OLD_SOL_MODEL
            and not paid_main):
        value["llm_provider"] = "openai"
        value["llm_model"] = CURRENT_SOL_MODEL
    for key in ("openai", "codex_cli"):
        settings = value.get(key)
        if (isinstance(settings, dict) and settings.get("model") == OLD_SOL_MODEL
                and settings.get("billing_mode") != "paid"
                and not (paid_main and value.get("llm_provider") == {"openai": "openai", "codex_cli": "codex-cli"}[key])):
            settings["model"] = CODEX_DEFAULT_MODEL if key == "codex_cli" else CURRENT_SOL_MODEL


def _detach_chat_settings(config: dict[str, Any], seed: dict[str, Any] | None) -> None:
    """Freeze the two former chat aliases before removing the obsolete role."""
    from .llm.deployment_resolver import canonical_model_for_provider, resolve_llm_deployment

    table = config.get("model_roles")
    if isinstance(table, dict) and isinstance(roles := table.get("roles"), dict) and "chat" in roles:
        del roles["chat"]
        table["version"] = int(table.get("version") or 0) + 1

    classes = config["model_routing"]["classes"]
    deployment = resolve_llm_deployment(config)
    if deployment and deployment.fixed:
        provider, model = deployment.effective_provider, deployment.effective_model
    else:
        provider = str(config.get("llm_provider") or (seed or {}).get("llm_provider") or "openai").strip().lower()
        model = canonical_model_for_provider(config, provider)
        if not config.get("llm_provider") and not config.get("llm_model") and seed:
            model = canonical_model_for_provider(seed, provider)

    for name in ("vision", "clip_ingest"):
        previous = classes.get(name)
        if isinstance(previous, dict) and not previous.get("inherit") and (
            previous.get("provider") or previous.get("model")
        ):
            continue
        # A dormant override can point to a different provider. Use the
        # provider's own credentials, as the inherited route did.
        classes[name] = {
            "inherit": False, "provider": provider, "model": model,
            "base_url": "", "api_key": "", "reasoning_effort": "",
        }


def _migrate_app_config_value(
    value: Dict[str, Any], *, seed: Dict[str, Any] | None = None, fresh: bool = False
) -> Dict[str, Any]:
    """Apply app-config migrations in their ownership order.

    """

    migrated = _migrate_external_model_privacy(value)
    migrated = _prune_obsolete_app_config(migrated)
    migrated = _migrate_shared_integrations(migrated)
    migrated = _migrate_writing_model_routing(migrated)
    migrated = _migrate_clip_ingest_strong(migrated)
    if seed is not None:
        migrated = _migrate_legacy_autofilled_defaults(migrated, seed)
    jobs = migrated.get("agent_jobs")
    if isinstance(jobs, dict):
        jobs.pop("team_mode", None)
    if _config_schema_version(value) < 5:
        _migrate_route_billing(migrated)
    if _config_schema_version(value) < GROK_CLI_MODEL_SCHEMA_VERSION:
        _migrate_grok_cli_model(migrated)
    if _config_schema_version(value) < MODEL_LEDGER_SCHEMA_VERSION:
        _migrate_model_ledger(migrated)
    if _config_schema_version(value) < OPENAI_SOL_ACTIVE_ROUTES_SCHEMA_VERSION:
        _migrate_openai_sol_active_routes(migrated)
    if _config_schema_version(value) < QWEN4_UNBOUND_SCHEMA_VERSION:
        _migrate_retired_local_models(
            migrated, include_legacy=_config_schema_version(value) < HY4_LOCAL_ROUTE_SCHEMA_VERSION,
        )
    if _config_schema_version(value) < QWEN4_UNBOUND_V13_SCHEMA_VERSION:
        _migrate_retired_local_models(migrated, include_legacy=False)
        _migrate_qwen4_unbound_release(migrated)
    if _config_schema_version(value) < BASALT_PRIMARY_SCHEMA_VERSION:
        _migrate_qwen4_basalt(migrated)
    if _config_schema_version(value) < CREDIT_ALLOWANCE_SCHEMA_VERSION:
        _migrate_credit_allowance(migrated)
    if not fresh and _config_schema_version(value) < ROUTE_SWITCHES_SCHEMA_VERSION:
        dots = migrated.setdefault("aoidots", {})
        plane = dots.setdefault("control_plane", {}) if isinstance(dots, dict) else None
        if isinstance(plane, dict) and isinstance(paused := plane.get("paused_harnesses", []), list):
            from .jobs.prepaid_allowance import AUTO_PROVIDERS
            jobs = migrated.get("agent_jobs")
            paid = jobs.get("provider_billing") if isinstance(jobs, dict) else None
            paid = paid if isinstance(paid, dict) else {}
            # A prepaid API without the old permission to spend stays off. The two with money in them are on.
            unpaid = [key for key in sorted(AUTO_PROVIDERS) if paid.get(key) != "paid"]
            plane["paused_harnesses"] = list(dict.fromkeys(
                key for key in [*paused, "gemini", "deepseek", *unpaid] if isinstance(key, str) and key not in {"hiapi", "deepinfra"}))
    if _config_schema_version(value) < EXPLICIT_CHAT_MODEL_SCHEMA_VERSION:
        _detach_chat_settings(migrated, seed)
    # Older installations persist the entire generated seed. A lone 24
    # cannot distinguish an operator limit from the old default. Only the
    # complete, uncustomized pair of sections qualifies, once, on upgrade.
    if (not fresh and _config_schema_version(value) < LOCAL_PROGRESS_SCHEMA_VERSION
            and value.get("runtime") == {"agent_run_max_total_tokens": 200000, "agent_run_max_tool_calls": 24}
            and value.get("agentic_completion") == {**LEGACY_AGENTIC_COMPLETION_DEFAULTS, "review_max_rounds": 2}):
        migrated["runtime"]["agent_run_max_tool_calls"] = None
        migrated["agentic_completion"]["max_tool_rounds"] = None
    # Schema 26 left the generated token ceiling materialized. Match only
    # its complete seed (including the result of the upgrade just above).
    # Any source marker, custom section or later numeric setting stays hard.
    if (not fresh and _config_schema_version(value) < LOCAL_INPUT_WINDOW_SCHEMA_VERSION
            and migrated.get("runtime") == {"agent_run_max_total_tokens": 200000, "agent_run_max_tool_calls": None}
            and migrated.get("agentic_completion") == {
                **LEGACY_AGENTIC_COMPLETION_DEFAULTS, "review_max_rounds": 2, "max_tool_rounds": None,
            }):
        migrated["runtime"]["agent_run_max_total_tokens"] = None
    # Last: the versioned steps above still read some of these keys.
    _prune_hidden_settings(migrated)
    migrated["app_config_schema_version"] = max(APP_CONFIG_SCHEMA_VERSION, _config_schema_version(migrated))
    return migrated


def _migrate_credit_allowance(config: Dict[str, Any]) -> None:
    """旧 prepaid_balances / 旧固定 cap・正の安全マージンを符号付き safety_offset_usd へ安全に移行する。

    - 既存の本人下書き（safety_offset_usd=-1.2, enabled=false, プラン・更新予定等）を保持する。
    - 固定 cap_usd や正の safety_margin_usd は除去し、legacy_history へ退避する。
    - 旧 grant_usd=26 等の prepaid_balances 記録は履歴扱いとし、次期付与額や有効化の根拠にしない。
    """
    # edition:personal begin free-team
    from .services import credit_allowance as ca

    jobs = config.get("agent_jobs")
    if not isinstance(jobs, dict):
        return
    all_records = jobs.get("credit_allowance")
    all_records = copy.deepcopy(all_records) if isinstance(all_records, dict) else {}
    legacy_prepaid = jobs.get("prepaid_balances")
    legacy_openai = legacy_prepaid.get("openai") if isinstance(legacy_prepaid, dict) else None

    changed = False
    providers = set(all_records.keys())
    if legacy_openai is not None:
        providers.add("openai")

    for provider in sorted(providers):
        migrated_rec, rec_changed = ca.migrate_legacy_record(
            all_records.get(provider),
            legacy_prepaid=legacy_openai if provider == "openai" else None,
        )
        if migrated_rec is not None and (rec_changed or provider not in all_records):
            all_records[provider] = migrated_rec
            changed = True

    if changed or all_records:
        jobs["credit_allowance"] = all_records
    # edition:personal end free-team


def _migrate_qwen4_basalt(config: Dict[str, Any]) -> None:
    """Move deleted local model selections to Basalt, preserving cloud routes/history."""
    from .llm.basalt_profile import BASALT_MODEL_ID

    if not BASALT_MODEL_ID:
        return  # 固定配布のモデルを持たない構成では、保存済みの選択を書き換えない。

    # Frozen copy for this one-time schema<18 migration only. Current
    # visibility is installation-proof based; do not reuse this list elsewhere.
    retired = frozenset({
        "qwen4-35b-a3b", "qwen4-35b-a3b-balanced",
        "qwen4-35b-a3b-ud-q4_k_xl", "qwen4-35b-a3b-ud-q4-k-xl-strata",
        # edition:personal begin personal
        "qwen4-35b-a3b-balanced-abliterated", "qwen4-35b-a3b-abliterated-ud-q4_k_xl",
        "qwen4-35b-a3b-abliterated-ud-q4-k-xl-strata",
        # edition:personal end personal
        "qwen4-35b-a3b-unbound-v1.3", "qwen4-35b-a3b-unbound-v1.1",
        "hy4-flash-sq-96", "qwen4-35b-a3b-gsq-rco-q3_k",
        "qwen3.8-flash-next", "qwen3.8-flash-next-q2_0",
        "qwen3.8-flash-next-iq2_xs", "qwen3.8-flash-next-iq3_xxs",
        "qwen3.8-flash-next-iq3_s",
        # edition:personal begin personal
        "qwen3.8-flash-next-uncensored",
        # edition:personal end personal
        "deepseek-v4.1-flash-1017-local-iq2_xs",
        "deepseek-v4.1-flash-1214-ud-iq1m-basalt", "bonsai-2-27b-ternary",
        "lfm2.5-24b-a2b-q6_k",
    }) | RETIRED_LOCAL_MODELS
    def rewrite(value: Any) -> Any:
        if isinstance(value, str):
            if value.casefold() in retired:
                return BASALT_MODEL_ID
            if value.casefold().startswith("local:") and value.casefold()[6:] in retired:
                return "local:" + BASALT_MODEL_ID
        return value

    if config.get("llm_provider") in {"openai_compatible_local", "ollama"} and rewrite(config.get("llm_model")) != config.get("llm_model"):
        config["llm_provider"] = "openai_compatible_local"
        config["llm_model"] = BASALT_MODEL_ID
    local = config.get("openai_compatible_local")
    if isinstance(local, dict):
        strata = local.get("strata")
        old_sections = ("qwen4", "qwen4_ud", "qwen4_unbound", "hy4")
        # edition:personal begin personal
        old_sections += ("qwen4_abliterated",)
        # edition:personal end personal
        if rewrite(local.get("model")) != local.get("model") or (isinstance(strata, dict) and any(key in strata for key in old_sections)):
            local["model"] = BASALT_MODEL_ID
        if isinstance(strata, dict):
            for key in old_sections:
                strata.pop(key, None)
    jobs = config.get("agent_jobs")
    if isinstance(jobs, dict):
        routes = []
        teams = jobs.get("specialty_teams")
        if isinstance(teams, dict):
            routes.extend(t.get("local_route") for t in teams.values() if isinstance(t, dict))
        for route in routes:
            if isinstance(route, dict) and rewrite(route.get("model")) != route.get("model"):
                route.update(provider="openai_compatible_local", model=BASALT_MODEL_ID)
        selection = jobs.get("model_selection")
        order = selection.get("role_order") if isinstance(selection, dict) else None
        if isinstance(order, dict):
            for role, groups in order.items():
                if isinstance(groups, list):
                    seen = set()
                    updated = []
                    for group in groups:
                        if not isinstance(group, list):
                            updated.append(group)
                            continue
                        items = []
                        for item in group:
                            item = rewrite(item)
                            if isinstance(item, str):
                                if item in seen:
                                    continue
                                seen.add(item)
                            items.append(item)
                        if items:
                            updated.append(items)
                    order[role] = updated
    control = config.get("aoidots")
    control = control.get("control_plane") if isinstance(control, dict) else None
    if isinstance(control, dict) and rewrite(control.get("model_id")) != control.get("model_id"):
        control["model_id"] = BASALT_MODEL_ID


def _migrate_qwen4_unbound_release(config: Dict[str, Any]) -> None:
    """Move references of removed Unbound releases to the current release.

    Selections are handled by ``_migrate_retired_local_models``.  This keeps
    the owner's explicit choices that are keyed by the profile ID (selection
    order, specialty routes) and the explicit folder of
    the release, so that nothing keeps pointing at the deleted weights.
    Archived job state and the lifecycle history are not rewritten.
    """
    from .llm.openai_compatible_local_profiles import (
        MIGRATION_QWEN4_UNBOUND_MODEL_IDS, STRATA_QWEN4_UNBOUND_MODEL_ID,
    )

    new_id = STRATA_QWEN4_UNBOUND_MODEL_ID
    old_ids = {item.casefold() for item in MIGRATION_QWEN4_UNBOUND_MODEL_IDS}
    old_rows = {f"local:{item}" for item in old_ids}
    new_row = f"local:{new_id}"
    jobs = config.get("agent_jobs")
    if isinstance(jobs, dict):
        selection = jobs.get("model_selection")
        order = selection.get("role_order") if isinstance(selection, dict) else None
        if isinstance(order, dict):
            for role, groups in order.items():
                if not isinstance(groups, list):
                    continue
                seen: set[str] = set()
                rewritten = []
                for group in groups:
                    if not isinstance(group, list):
                        rewritten.append(group)
                        continue
                    items = []
                    for ident in group:
                        if isinstance(ident, str):
                            if ident.casefold() in old_rows:
                                ident = new_row
                            if ident in seen:
                                continue
                            seen.add(ident)
                        items.append(ident)
                    if items:
                        rewritten.append(items)
                order[role] = rewritten
        teams = jobs.get("specialty_teams")
        if isinstance(teams, dict):
            for team in teams.values():
                route = team.get("local_route") if isinstance(team, dict) else None
                if isinstance(route, dict) and str(route.get("model") or "").strip().casefold() in old_ids:
                    route["model"] = new_id
    local = config.get("openai_compatible_local")
    strata = local.get("strata") if isinstance(local, dict) else None
    unbound = strata.get("qwen4_unbound") if isinstance(strata, dict) else None
    if isinstance(unbound, dict):
        path = unbound.get("data_dir")
        if isinstance(path, str) and path.strip():
            trimmed = path.strip().rstrip("\\/")
            # Separators are replaced one-for-one, so the offsets stay valid.
            cut = trimmed.replace("\\", "/").rfind("/")
            if trimmed[cut + 1:].casefold() in old_ids:
                unbound["data_dir"] = trimmed[: cut + 1] + new_id


def _migrate_retired_local_models(config: Dict[str, Any], *, include_legacy: bool) -> None:
    from .llm.openai_compatible_local_profiles import (
        MIGRATION_QWEN4_MODEL_IDS, STRATA_HY4_MODEL_ID, STRATA_QWEN4_UNBOUND_MODEL_ID,
    )

    retired_ids = RETIRED_LOCAL_MODELS | MIGRATION_QWEN4_MODEL_IDS if include_legacy else MIGRATION_QWEN4_MODEL_IDS

    def replacement(model: Any) -> str:
        if str(model).strip().casefold() in MIGRATION_QWEN4_MODEL_IDS:
            return STRATA_QWEN4_UNBOUND_MODEL_ID
        return STRATA_HY4_MODEL_ID

    def retired(model: Any) -> bool:
        return isinstance(model, str) and model.strip().casefold() in retired_ids

    dots = config.get("aoidots")
    control = dots.get("control_plane") if isinstance(dots, dict) else None
    if isinstance(control, dict) and retired(control.get("model_id")):
        control["model_id"] = replacement(control.get("model_id"))

    # Retire active selections; leave cloud selections and archived job state intact.
    if config.get("llm_provider") in ("openai_compatible_local", "ollama") and retired(config.get("llm_model")):
        config["llm_provider"] = "openai_compatible_local"
        config["llm_model"] = replacement(config.get("llm_model"))
    ollama = config.get("ollama")
    if isinstance(ollama, dict) and retired(ollama.get("model")):
        ollama.pop("model")
    local = config.get("openai_compatible_local")
    if not isinstance(local, dict):
        return
    if retired(local.get("model")):
        if str(local.get("model")).strip().casefold() in MIGRATION_QWEN4_MODEL_IDS:
            local["model"] = replacement(local.get("model"))
        else:
            local.pop("model")
    strata = local.get("strata")
    if isinstance(strata, dict):
        if include_legacy:
            strata.pop("deepseek_model_dir", None)
            strata.pop("deepseek_source_root", None)
        # edition:personal begin personal
        strata.pop("qwen4_abliterated", None)
        # edition:personal end personal
        strata.pop("qwen4", None)
        ud = strata.get("qwen4_ud")
        if isinstance(ud, dict):
            for key, retired_dir in (
                ("gguf_dir", "qwen4-35b-a3b-unsloth"),
                ("data_dir", "qwen4-35b-a3b-ud-q4-k-xl-strata"),
            ):
                path = ud.get(key)
                if isinstance(path, str) and path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].casefold() == retired_dir:
                    ud.pop(key)
            if ud.get("port") == 8096:
                ud.pop("port")
    llama = local.get("llama_cpp")
    if not isinstance(llama, dict):
        return
    if retired(llama.get("model_alias")):
        llama.pop("model_alias")
        llama.pop("model_path", None)
    stored_profiles = llama.get("profile_runtime")
    if isinstance(stored_profiles, dict):
        for model_id in retired_ids:
            stored_profiles.pop(model_id, None)
            stored_profiles.pop(f"encoded_{model_id.encode().hex()}", None)


def _db_deps():
    from sqlalchemy.exc import SQLAlchemyError

    from .memory.database import get_database_manager
    from .memory.models import AppConfigSetting

    return SQLAlchemyError, get_database_manager, AppConfigSetting


def _ensure_table() -> None:
    _, get_database_manager, AppConfigSetting = _db_deps()
    db_manager = get_database_manager()
    if not db_manager.is_initialized():
        raise RuntimeError(
            "Database migrations must complete before accessing app_config_settings"
        )


def load_app_config_sync(
    legacy_config_path: Optional[Path] = None,
    *,
    seed_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Load the global app config from DB, seeding it on first use."""

    canonical_seed = load_default_config()
    seed = (
        copy.deepcopy(seed_override)
        if seed_override is not None
        else (
            _load_legacy_yaml(legacy_config_path)
            if legacy_config_path is not None
            else None
        )
    ) or copy.deepcopy(canonical_seed)
    seed = _migrate_app_config_value(seed, fresh=seed == canonical_seed)
    # Legacy YAML/seed overrides can carry the retired compact model too.  Do
    # this before a first-use DB insert so a fresh row is never seeded with it.
    seed = _migrate_legacy_compact_models(seed, canonical_seed)

    try:
        SQLAlchemyError, get_database_manager, AppConfigSetting = _db_deps()
        _ensure_table()
        db_manager = get_database_manager()
        with db_manager.get_sync_session() as session:
            row = session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
            if row is None:
                row = AppConfigSetting(
                    key=GLOBAL_CONFIG_KEY,
                    value=encrypt_json_secret_leaves(
                        copy.deepcopy(seed),
                        aad_prefix="app_config_settings.value",
                    ),
                )
                session.add(row)
                session.commit()
                logger.info("Seeded app configuration into database")
                return copy.deepcopy(seed)
            stored_value = row.value if isinstance(row.value, dict) else {}
            encrypted_value = encrypt_json_secret_leaves(
                stored_value,
                aad_prefix="app_config_settings.value",
            )
            if encrypted_value != stored_value:
                row.value = copy.deepcopy(encrypted_value)
                stored_value = encrypted_value

            stored_decrypted = decrypt_json_secret_leaves(
                stored_value,
                aad_prefix="app_config_settings.value",
            )
            value = _migrate_app_config_value(stored_decrypted, seed=seed)
            merged = _fill_missing_defaults(value, seed)
            if merged != stored_decrypted:
                row.value = encrypt_json_secret_leaves(
                    copy.deepcopy(merged),
                    aad_prefix="app_config_settings.value",
                )
                session.commit()
            return copy.deepcopy(merged)
    except Exception as exc:
        # Personal installs intentionally fall back to the seed config when
        # the optional settings database is unavailable. Retain the exact
        # exception in the application log without turning this expected
        # fallback into an operator-facing error flood; the caller emits a
        # concise actionable warning/error when the database is required.
        logger.error(
            "Failed to load app configuration from DB: %s",
            exc,
            extra=FILE_ONLY_LOG_EXTRA,
        )
        require_database = os.getenv("AOITALK_REQUIRE_DATABASE", "").lower() in {
            "1", "true", "yes", "on"
        } or Features.is_enterprise()
        if require_database:
            raise RuntimeError(
                "Enterprise app configuration could not be loaded from PostgreSQL"
            ) from exc
        return copy.deepcopy(seed)


def load_app_config_snapshot_sync(
    *,
    bootstrap_config: Any | None = None,
    legacy_config_path: Optional[Path] = None,
    seed_override: Optional[Dict[str, Any]] = None,
    existing_database: Any | None = None,
) -> Dict[str, Any]:
    """Read the effective global config without migration/default writeback.

    Long-lived workers must observe DB-backed settings changed after process
    startup, but a job-time read must not seed rows, migrate encrypted values,
    or persist defaults. The optional bootstrap config supplies deployment
    environment overrides and the seed used only when a healthy DB has no
    global row; persisted DB values remain authoritative for keys that are
    present. Database, schema, decryption, and environment-merge failures
    raise :class:`AppConfigSnapshotUnavailable` so callers cannot silently
    route through stale startup configuration.
    """

    bootstrap_value = getattr(bootstrap_config, "config", bootstrap_config)
    fallback = (
        copy.deepcopy(bootstrap_value)
        if isinstance(bootstrap_value, dict)
        else load_default_config()
    )
    canonical_seed = load_default_config()
    seed = (
        copy.deepcopy(seed_override)
        if seed_override is not None
        else (
            _load_legacy_yaml(legacy_config_path)
            if legacy_config_path is not None
            else fallback
        )
    ) or copy.deepcopy(canonical_seed)
    seed = _migrate_app_config_value(seed, fresh=seed == canonical_seed)
    seed = _migrate_legacy_compact_models(seed, canonical_seed)

    try:
        _, get_database_manager, AppConfigSetting = _db_deps()
        if existing_database is None:
            _ensure_table()
            existing_database = get_database_manager()
        db_manager = existing_database
        with db_manager.get_sync_session() as session:
            row = session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
            if row is None:
                result = copy.deepcopy(seed)
            else:
                stored_value = row.value if isinstance(row.value, dict) else {}
                decrypted = decrypt_json_secret_leaves(
                    stored_value,
                    aad_prefix="app_config_settings.value",
                )
                value = _migrate_app_config_value(decrypted)
                result = _fill_missing_defaults(value, seed)

        # Match Config's deployment-environment credential/path precedence
        # without constructing Config (which would recursively read/write DB).
        try:
            from .config import Config

            env_merger = Config.__new__(Config)
            env_merger._merge_env_variables(result)
        except Exception as exc:
            logger.warning(
                "App config snapshot environment merge unavailable: exception_type=%s",
                type(exc).__name__,
            )
            raise AppConfigSnapshotUnavailable() from exc
        return copy.deepcopy(result)
    except Exception as exc:
        logger.warning(
            "Failed to read app configuration snapshot: exception_type=%s",
            type(exc).__name__,
        )
        if isinstance(exc, AppConfigSnapshotUnavailable):
            raise
        raise AppConfigSnapshotUnavailable() from exc


def save_app_config_sync(config: Dict[str, Any]) -> bool:
    """Replace the global app config JSON in DB."""

    try:
        # A full-config save is an explicit operator action.  Record that
        # provenance for the one value whose old generated seed is being
        # migrated, so an intentional native-only choice is not widened on a
        # subsequent load.
        # edition:personal begin voice
        voice_sessions = config.get("voice_sessions")
        if isinstance(voice_sessions, dict):
            modes = voice_sessions.get("allowed_modes")
            if (
                modes == ["realtime_native"]
                and VOICE_SESSION_ALLOWED_MODES_SOURCE_KEY not in voice_sessions
            ):
                voice_sessions = copy.deepcopy(voice_sessions)
                voice_sessions[VOICE_SESSION_ALLOWED_MODES_SOURCE_KEY] = (
                    VOICE_SESSION_ALLOWED_MODES_USER_PROVENANCE
                )
                config = dict(config)
                config["voice_sessions"] = voice_sessions
        # edition:personal end voice
        openrouter = config.get("openrouter")
        if (
            isinstance(openrouter, dict)
            and openrouter.get("enable_tools") is False
            and OPENROUTER_ENABLE_TOOLS_SOURCE_KEY not in openrouter
        ):
            openrouter = copy.deepcopy(openrouter)
            openrouter[OPENROUTER_ENABLE_TOOLS_SOURCE_KEY] = (
                OPENROUTER_ENABLE_TOOLS_USER_PROVENANCE
            )
            config = dict(config)
            config["openrouter"] = openrouter
        config = _migrate_app_config_value(config)
        config = _migrate_legacy_compact_models(config, load_default_config())
        SQLAlchemyError, get_database_manager, AppConfigSetting = _db_deps()
        _ensure_table()
        db_manager = get_database_manager()
        with db_manager.get_sync_session() as session:
            row = session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
            if row is None:
                row = AppConfigSetting(
                    key=GLOBAL_CONFIG_KEY,
                    value=encrypt_json_secret_leaves(
                        copy.deepcopy(config),
                        aad_prefix="app_config_settings.value",
                    ),
                )
                session.add(row)
            else:
                row.value = encrypt_json_secret_leaves(
                    copy.deepcopy(config),
                    aad_prefix="app_config_settings.value",
                )
            session.commit()
        return True
    except Exception as exc:
        logger.error("Failed to save app configuration to DB: %s", exc)
        return False


def load_stored_app_config_sync() -> Dict[str, Any]:
    """Read the stored logical configuration for a subsequent CAS update.

    Unlike the runtime snapshot, this does not merge defaults or environment
    overrides, so its values match the row compared by update_app_config_keys_sync.
    """
    _, get_database_manager, AppConfigSetting = _db_deps()
    _ensure_table()
    with get_database_manager().get_sync_session() as session:
        row = session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
        if row is None or not isinstance(row.value, dict):
            return {}
        value = decrypt_json_secret_leaves(
            copy.deepcopy(row.value), aad_prefix="app_config_settings.value"
        )
        return value if isinstance(value, dict) else {}


def update_app_config_key_sync(key: str, value: Any) -> bool:
    """Update one dotted config key in the stored DB JSON."""

    return update_app_config_keys_sync({key: value})


def update_app_config_keys_sync(
    changes: dict[str, Any],
    *,
    expected_values: Optional[dict[str, Any]] = None,
    raise_on_error: bool = False,
) -> bool:
    """Atomically patch dotted config keys in the current global DB row.

    The global row is read with a row lock and only the requested dotted keys
    are changed, so an unrelated update committed before the lock is acquired
    is not overwritten by an older full-config snapshot.  When
    ``expected_values`` is supplied, every dotted key must still equal its
    expected value under the same lock or no change is committed.
    APP_CONFIG_MISSING requires the key to be absent; None still requires
    a present JSON null. With ``raise_on_error``, persistence exceptions are
    reported separately from a definite comparison failure; the caller must
    treat them as an uncertain commit outcome.
    """

    if not isinstance(changes, dict):
        logger.error("App configuration changes must be a dictionary")
        return False
    if expected_values is not None and not isinstance(expected_values, dict):
        logger.error("Expected app configuration values must be a dictionary")
        return False
    if not changes:
        return True

    def parse_dotted_values(
        values: dict[str, Any], *, label: str
    ) -> Optional[list[tuple[str, list[str], Any]]]:
        parsed: list[tuple[str, list[str], Any]] = []
        for key, value in values.items():
            if not isinstance(key, str):
                logger.error("%s app configuration key must be a string: %r", label, key)
                return None
            parts = key.split(".")
            if not key or any(not part for part in parts):
                logger.error("Invalid %s dotted app configuration key: %r", label, key)
                return None
            parsed.append((key, parts, value))
        return parsed

    parsed_changes = parse_dotted_values(changes, label="changed")
    parsed_expected = parse_dotted_values(expected_values or {}, label="expected")
    if parsed_changes is None or parsed_expected is None:
        return False

    try:
        from sqlalchemy import select

        _, get_database_manager, AppConfigSetting = _db_deps()
        _ensure_table()
        db_manager = get_database_manager()
        with db_manager.get_sync_session() as session:
            try:
                statement = (
                    select(AppConfigSetting)
                    .where(AppConfigSetting.key == GLOBAL_CONFIG_KEY)
                    .with_for_update()
                )
                row = session.execute(statement).scalar_one_or_none()
                if row is None:
                    config = _migrate_app_config_value(load_default_config(), fresh=True)
                else:
                    stored_value = row.value if isinstance(row.value, dict) else {}
                    config = decrypt_json_secret_leaves(
                        copy.deepcopy(stored_value),
                        aad_prefix="app_config_settings.value",
                    )
                    if not isinstance(config, dict):
                        config = {}

                missing = object()
                for _key, parts, expected in parsed_expected:
                    current_value: Any = config
                    for part in parts:
                        if not isinstance(current_value, dict) or part not in current_value:
                            current_value = missing
                            break
                        current_value = current_value[part]
                    if (current_value is not missing if expected is APP_CONFIG_MISSING
                            else current_value is missing or current_value != expected):
                        session.rollback()
                        return False

                before_patch = copy.deepcopy(config)
                for key, parts, value in parsed_changes:
                    current: Dict[str, Any] = config
                    for part in parts[:-1]:
                        next_value = current.get(part)
                        if not isinstance(next_value, dict):
                            next_value = {}
                            current[part] = next_value
                        current = next_value
                    current[parts[-1]] = copy.deepcopy(value)
                    if key in {"runtime.agent_run_max_total_tokens", "runtime.agent_run_max_tool_calls",
                               "agentic_completion.max_tool_rounds"}:
                        # A settings patch can precede the first migration.
                        source = parts[-1] + "_source"
                        if value is None:
                            current.pop(source, None)
                        else:
                            current[source] = "user"
                    if key == OPENROUTER_ENABLE_TOOLS_KEY:
                        # Same transaction as the value: never half-applied.
                        current[OPENROUTER_ENABLE_TOOLS_SOURCE_KEY] = (
                            OPENROUTER_ENABLE_TOOLS_USER_PROVENANCE
                        )
                    # edition:personal begin voice
                    if key == "voice_sessions.allowed_modes":
                        current[VOICE_SESSION_ALLOWED_MODES_SOURCE_KEY] = (
                            VOICE_SESSION_ALLOWED_MODES_USER_PROVENANCE
                        )
                    # edition:personal end voice
                    if key == "agentic_completion.review_max_rounds":
                        # Preserve the single-key API's explicit-user marker.
                        current[REVIEW_MAX_ROUNDS_PROVENANCE_KEY] = (
                            REVIEW_MAX_ROUNDS_USER_PROVENANCE
                        )
                        config["app_config_schema_version"] = max(3, _config_schema_version(config))

                # A changed credential must never inherit an enabled free header.
                # edition:personal begin free-team
                if "hiapi_api_key" in changes and before_patch.get("hiapi_api_key", "") != config.get("hiapi_api_key", ""):
                    config.setdefault("hiapi", {}).setdefault("campaign", {})["enabled"] = False
                # edition:personal end free-team

                # edition:personal begin free-team
                from .services.openai_confirmation_service import invalidate_config_patch
                invalidate_config_patch(before_patch, config)
                # edition:personal end free-team

                # A patch is an explicit operator action, but the retired
                # compact model is no longer accepted even when supplied by a
                # stale client.  Normalize after applying the whole patch so a
                # simultaneous provider+model update resolves consistently.
                # Preserve the narrow patch semantics for an existing row:
                # archive the retired branches and prune obsolete keys, but do
                # not backfill every current seed default into an unrelated
                # operator patch.
                config = _prune_obsolete_app_config(config)
                _prune_hidden_settings(config)
                config = _migrate_legacy_compact_models(config, load_default_config())
                encrypted = encrypt_json_secret_leaves(
                    copy.deepcopy(config),
                    aad_prefix="app_config_settings.value",
                )
                if row is None:
                    row = AppConfigSetting(key=GLOBAL_CONFIG_KEY, value=encrypted)
                    session.add(row)
                else:
                    row.value = encrypted
                session.commit()
            except Exception:
                session.rollback()
                raise
        return True
    except Exception as exc:
        logger.error(
            "Failed to patch app configuration in DB: exception_type=%s",
            type(exc).__name__,
        )
        if raise_on_error:
            raise RuntimeError("App configuration update outcome is uncertain") from None
        return False
