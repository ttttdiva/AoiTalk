"""Single source of automatic Job team composition and provider enablement."""
from __future__ import annotations

from typing import Any, Mapping

from src import special_routes
from .harness_routes import team_route_id as route_id
from src.llm.provider_extensions import PROVIDER_IDS as EXTENSION_PROVIDER_IDS

ALL_EXECUTORS = (
    "claude_code",
    # edition:personal begin personal-ai
    "claude_duet",
    # edition:personal end personal-ai
    "codex",
    "antigravity",
    # edition:personal begin personal-ai
    "gemini_web",
    "sakana_web",
    # edition:personal end personal-ai
    "sakana_code",
    "grok",
    # edition:personal begin personal-ai
    "grok_bot",
    "muse",
    "gpt_dots",
    # edition:personal end personal-ai
    "cue",
    "pickle",
    "openai",
    "gemini",
    "openrouter",
    "deepseek",
    "deepinfra",
    "kimi",
    "anthropic",
    "pool",
    "local_llm",
    # edition:personal begin free-team
    "hiapi",
    # edition:personal end free-team
    "opencode-go",
    "opencode_free",
    "mistral_vibe",
    "mistral",
    # edition:personal begin free-team
    *EXTENSION_PROVIDER_IDS,
    # edition:personal end free-team
)


def setting(config: Any, key: str, default: Any = None) -> Any:
    getter = getattr(config, "get", None)
    if callable(getter):
        value = getter(key, None)
        if value is not None:
            return value
    node = config
    for part in key.split("."):
        if not isinstance(node, Mapping):
            return default
        node = node.get(part)
        if node is None:
            return default
    return node


SPECIALTY_TEAMS = {team: {"label": special_routes.current().team_label} for team in special_routes.current().uses}
def _specialty_config(config: Any, team_id: str) -> Mapping[str, Any]:
    configured = setting(config, "agent_jobs.specialty_teams", {})
    selected = configured.get(team_id, {}) if isinstance(configured, Mapping) else {}
    return selected if isinstance(selected, Mapping) else {}


def specialty_routes(config: Any, team_id: str) -> list[dict[str, Any]]:
    """Routes of a specialty team, admitted like ordinary routes; unknown team -> []."""
    if team_id not in SPECIALTY_TEAMS:
        return []
    from .model_ledger import candidate_routes
    return [{key: value for key, value in route.items() if key != "ledger"}
            for route in candidate_routes(config, "work", "standard", specialty=team_id, campaign_budget_available=True)]


# A temporary master pause is independent of configured roles, model performance,
# and frozen Job routes. It never modifies external CLI accounts or processes.
PAUSED_HARNESSES_KEY = "aoidots.control_plane.paused_harnesses"


def paused_harnesses(config: Any) -> frozenset[str]:
    raw = setting(config, PAUSED_HARNESSES_KEY)
    if raw is None:
        policy = setting(config, "aoidots.control_plane", {})
        raw = policy.get("paused_harnesses", ()) if isinstance(policy, Mapping) else ()
    return frozenset(str(value) for value in raw) if isinstance(raw, (list, tuple, set, frozenset)) else frozenset()


def harness_paused(config: Any, executor: str, provider: str | None = None) -> bool:
    paused = paused_harnesses(config)
    return str(executor).casefold() in paused or route_id(executor, provider) in paused


def effective_enabled(config: Any, registry: Any = None) -> list[str] | None:
    if setting(config, "agent_jobs.provider_billing") is not None:
        return automatic_enabled(config, registry)
    return None


def automatic_enabled(config: Any, registry: Any = None) -> list[str]:
    """Detect candidates for automatic composition without restricting explicit routes."""
    from .team_detection import detect_providers
    paused = paused_harnesses(config)
    return [row["id"] for row in detect_providers(config, registry)
            if row["id"] not in paused and row.get("available") is True]


def is_enabled(config: Any, executor: str, provider: str | None = None) -> bool:
    return not harness_paused(config, executor, provider)


def api_route_allowed(config: Any, route: Mapping[str, Any], billing: Mapping[str, str] | None) -> bool:
    provider = str(route.get("provider") or "").strip().casefold()
    if provider in {"gemini", "google", "google-genai", "google-gemini"}:
        return False  # Gemini generation requires a verified quota lease.
    if provider == "anthropic" or (provider == "openai" and route.get("billing") == "paid"):
        from .prepaid_allowance import credit_active
        return bool(route.get("model")) and credit_active(config, provider, model=route["model"])
    if provider == "mistral":
        from src.llm.mistral_subscription import MODEL_IDS, available
        return available(config) and route.get("model") in MODEL_IDS
    if provider == "opencode-free-cli":
        from src.llm.cli_backends.opencode_free import MODELS, available
        return route.get("billing") != "paid" and available(config) and route.get("model") in MODELS
    if provider == "opencode-go":
        from src.llm.opencode_go import MODEL_IDS, available
        return available(config) and route.get("model") in MODEL_IDS
    # edition:personal begin free-team
    if provider in EXTENSION_PROVIDER_IDS:
        # Free-only by construction: never widened by a "paid" billing permission.
        from src.llm import provider_extensions
        return (route.get("billing") != "paid" and provider_extensions.available(config, provider)
                and route.get("model") in provider_extensions.allowed_model_ids(provider))
    # edition:personal end free-team
    # edition:personal begin free-team
    if provider == "hiapi":
        campaign = hiapi_campaign_route(route)
        if campaign:
            from src.services.hiapi_campaign import campaign_available
            return campaign_available(config)
    # edition:personal end free-team
    if provider in {
        # edition:personal begin free-team
        "hiapi",
        # edition:personal end free-team
        "deepinfra",
        "deepseek",
        "kimi",
    }:
        from .prepaid_allowance import enabled_for
        return route.get("billing") != "free" and enabled_for(config, provider, billing=billing or {})
    if provider == "openrouter" and route.get("billing") == "paid":
        return False
    # OpenAI's existing complimentary accounting and quota preflight support
    # direct calls. Do not silently convert an ordinary paid configuration to
    # the data-sharing incentive: the owner must have enabled it separately.
    if provider == "openai":
        # edition:personal begin free-team
        from src.services.free_team_service import complimentary_model_group, free_team_selected

        if (setting(config, "openai.data_sharing_incentive_enabled", False) is True
                or free_team_selected(config)
                or setting(config, "openai.billing_mode") == "complimentary"):
            return True
        # ``openai`` の設定そのものが無い旧来の config は、無料枠の対象モデルに限り今までどおり通す
        # （送信の時点で無料枠の資格確認が掛かる。有料にはならない）。
        if setting(config, "openai") is None:
            model = str(route.get("model") or "").strip().casefold()
            return complimentary_model_group(model) is not None or model.startswith(("gpt-5.6", "gpt-6"))
        # edition:personal end free-team
        return False
    # Other paid APIs have no equivalent direct usage accounting.
    model = str(route.get("model") or "").strip().casefold()
    if provider == "openrouter":
        return model == "openrouter/free" or model.endswith(":free")
    return False


# edition:personal begin free-team
def hiapi_campaign_route(route: Mapping[str, Any]) -> bool:
    """Validate campaign markers before a route can be classified or normalized."""
    billing, campaign = route.get("billing"), route.get("campaign")
    if billing == "free" or "campaign" in route:
        if (route.get("provider") != "hiapi" or billing != "free"
                or campaign != "hiapi-bf2026" or route.get("model") != "deepseek-v4.1-flash"):
            raise ValueError("invalid hiapi campaign route")
        return True
    if billing not in (None, "", "paid"):
        raise ValueError("invalid hiapi billing")
    return False
# edition:personal end free-team


async def automatic_campaign_budget_available(config: Any, enabled: list[str] | None) -> bool:
    """Read the campaign ledger only for a statically eligible automatic candidate."""
    # edition:personal begin free-team
    if harness_paused(config, "hiapi") or (enabled is not None and "hiapi" not in enabled):
        return False
    # Paid-enabled HiAPI uses its ordinary API; no separate campaign
    # admission or quota reservation is needed for that route.
    if (setting(config, "agent_jobs.provider_billing", {}) or {}).get("hiapi") == "paid":
        return False
    from src.services.hiapi_campaign import campaign_available, campaign_status
    if not campaign_available(config):
        return False
    try:
        status = await campaign_status(config)
        return (status.get("active") is True
                and all(type(status.get(key)) is int for key in ("daily_used", "daily_limit", "total_used", "total_limit"))
                and 0 <= status["daily_used"] < status["daily_limit"]
                and 0 <= status["total_used"] < status["total_limit"])
    except Exception:
        return False
    # edition:personal end free-team
    return False
