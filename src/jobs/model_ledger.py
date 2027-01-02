"""AoiDots route registration, admission, and settings preview.

Only the model catalog owns score and standard API prices. A route binds
that model to a transport, a billing contract and its allowance windows.
"""
from __future__ import annotations

from contextvars import ContextVar
import copy
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal, Mapping

from src import special_routes
# edition:personal begin free-team
from src.llm.provider_extensions import PROVIDER_IDS as FREE_CLOUD_EXECUTORS
# edition:personal end free-team
from src.llm.gemini_model_contract import GEMINI_HYDROGEN_MODEL, GEMINI_NEON_HIGH_EFFORT, GEMINI_NEON_MODEL
from src.llm.route_billing import COMPLIMENTARY_SOL_MODEL
from .types import RouteEntry
from . import model_selection
from .model_catalog import RETIRED_ROUTES, ROUTE_MODELS, model_catalog
from .model_catalog_data import DEFAULT_MODELS

MANAGEMENT_USES = ("desk", "design", "review")
#: The desk does not accept temporary preferences.
PRIORITY_EXEMPT_ROLES = frozenset(("desk",))
SPECIALIST_USES = ("ui_design", "writing", "vision")
#: Uses of the application's own internal runs (secretary: Task records, librarian: Docs and memory). A step takes
#: one only from its trusted ``system_contract`` (never from a planner), so ordinary work cannot be routed with them.
SYSTEM_USES = ("secretary", "librarian")
#: The uses a step is routed by its purpose instead of by its role.
PURPOSE_USES = (*SPECIALIST_USES, *SYSTEM_USES)
#: The internal application contract (``v2/system_jobs.CONTRACTS``) that owns each system use.
SYSTEM_CONTRACT_USES = {"task_recorder": "secretary", "librarian": "librarian"}
USES = (*MANAGEMENT_USES, "coding", "research", "vision", "ui_design", "writing", "worker", "light", *special_routes.current().uses, "aux", *SYSTEM_USES)
USE_LABELS = {"desk": "会話", "design": "計画", "review": "確認", "coding": "実装", "vision": "視覚（画像・3D）", "ui_design": "UI・UXデザイン", "writing": "日本語文章作成",
              "research": "調査", "worker": "作業", "light": "簡単な判断", **dict.fromkeys(special_routes.current().uses, special_routes.current().use_label), "aux": "補助",
              "secretary": "秘書（Task整理）", "librarian": "司書（Docs・記憶）"}
#: Who can use AoiTalk's tools in a conversation. The others answer there only when the owner picks them.
CONVERSATION_EXECUTORS = frozenset({"api_llm", "pool", "codex", "claude_code"})
SELECTION_ROLES = (*MANAGEMENT_USES, "coding", "research", "worker", *SYSTEM_USES)


def target_use(uses: tuple[str, ...], allocation_role: str | None, quality_use: str | None = None) -> str:
    if uses[0] in {*SYSTEM_USES, *special_routes.current().uses}:
        return uses[0]
    if quality_use in SELECTION_ROLES:
        return quality_use
    if allocation_role in MANAGEMENT_USES:
        return allocation_role
    return uses[0] if uses[0] in SELECTION_ROLES else "worker"


RENEWABLE_FREE = frozenset({"free_daily", "free_first", "free_fallback"})
ROLES = ("plan", "work_workspace", "work", "review", "return")
TIERS = ("light", "standard", "hard")
SETTING_KEY = "agent_jobs.disabled_models"
# edition:personal begin free-team
HIAPI_CAMPAIGN_ROUTE = {
    "kind": "llm",
    "provider": "hiapi",
    "model": "deepseek-v4.1-flash",
    "billing": "free",
    "campaign": "hiapi-bf2026",
}
# edition:personal end free-team
# Historical ID for ignoring the retired duplicate in saved settings and receipts.
GEMINI_NEON_LEDGER_ID = "gemini_neon_high"
GEMINI_DIRECT_LEDGER_ID = "gemini_direct_neon"
GEMINI_DIRECT_HYDROGEN_LEDGER_ID = "gemini_direct_hydrogen"
GEMINI_DIRECT_MODELS = {
    GEMINI_DIRECT_LEDGER_ID: GEMINI_NEON_MODEL,
    GEMINI_DIRECT_HYDROGEN_LEDGER_ID: GEMINI_HYDROGEN_MODEL,
}
GEMINI_NEON_POOL = "heavy"


@dataclass(frozen=True)
class LedgerEntry:
    id: str
    label: str
    executor: str
    route: Mapping[str, Any]
    cost_tier: str
    concurrency: int
    note: str = ""
    reset_period: str = "none"
    model_id: str = ""
    score: int | None = None
    input_usd_per_1m: float | None = None
    output_usd_per_1m: float | None = None
    pricing_url: str = ""
    price_checked_at: str = ""
    effort_unavailable: bool = False
    enabled: bool = True
    observed_model_id: str | None = None


def _row(id: str, label: str, executor: str, route: Mapping[str, Any], cost_tier: str,
         concurrency: int, note: str = "", reset_period: str = "none") -> LedgerEntry:
    # New aliases may name an existing canonical model. Never infer a score
    # from a similar name or use a different provider's billing flags.
    model_id = ROUTE_MODELS.get(id, route["model"])
    record = DEFAULT_MODELS.get(model_id, {})
    return LedgerEntry(id, label, executor, dict(route), cost_tier, concurrency, note, reset_period,
                       model_id, record.get("score"), record.get("input_usd_per_1m"), record.get("output_usd_per_1m"),
                       record.get("pricing_url", ""), record.get("price_checked_at", ""))


def _llm(provider: str, model: str, effort: str = "") -> dict[str, str]:
    return {"kind": "llm", "provider": provider, "model": model, **({"effort": effort} if effort else {})}


def is_neon_high_pool_route(route: RouteEntry) -> bool:
    return (
        route.executor == "pool"
        and route.provider == "routing-profile"
        and route.model == GEMINI_NEON_MODEL
        and route.effort == GEMINI_NEON_HIGH_EFFORT
        and route.pool == GEMINI_NEON_POOL
    )


def _opencode_go_rows() -> tuple[LedgerEntry, ...]:
    from src.llm.opencode_go import MODELS

    original_ids = {"glm-5.3": "opencode_go_glm", "deepseek-v4.1-flash": "opencode_go_deepseek"}
    return tuple(
        _row(original_ids.get(model, "opencode_go:" + model), "OpenCode Go · " + ("DeepSeek V4.1 Flash 1214" if model == "deepseek-v4.1-flash" else label),
             "opencode-go", _llm("opencode-go", model), "subscription",
             3, note="Goの公開モデル一覧で確認（2026-12-17）。契約・提供地域を確認後に利用可", reset_period="weekly")
        for model, label, *_ in MODELS if original_ids.get(model, "opencode_go:" + model) not in RETIRED_ROUTES
    )


# edition:personal begin free-team
FREE_CLOUD_ROW_PREFIX = "free_cloud:"
# edition:personal end free-team


# edition:personal begin free-team
def free_cloud_ledger_id(provider: str, model: str) -> str:
    return f"{FREE_CLOUD_ROW_PREFIX}{provider}:{model}"
# edition:personal end free-team


def _opencode_free_rows() -> tuple[LedgerEntry, ...]:
    from src.llm.cli_backends.opencode_free import MODELS, SOURCE
    return tuple(_row("opencode_free:" + ident, label + " (OpenCode Free)", "opencode_free",
                      _llm("opencode-free-cli", ident), "free_first",
                      4, note="OpenCode 無料枠 " + SOURCE,
                      reset_period="none")
                 for ident, (label, _context, _output) in MODELS.items())


# edition:personal begin free-team
def _free_cloud_rows() -> tuple[LedgerEntry, ...]:
    from src.llm import provider_extensions

    return tuple(
        _row(free_cloud_ledger_id(spec.id, model.id), model.label, spec.id, _llm(spec.id, model.id),
             spec.cost_tier, spec.concurrency,
             note=provider_extensions.ledger_note(spec, model), reset_period=spec.reset_period)
        for spec in provider_extensions.PROVIDERS.values() for model in spec.models
        if free_cloud_ledger_id(spec.id, model.id) not in RETIRED_ROUTES)
# edition:personal end free-team


LOCAL_ROW_PREFIX = "local:"


def _managed_local_rows() -> tuple[LedgerEntry, ...]:
    from src.llm.basalt_profile import basalt_model_options
    from src.llm.openai_compatible_local_profiles import LLAMA_CPP_MODEL_PROFILES

    agents = [profile for profile in LLAMA_CPP_MODEL_PROFILES.values() if profile.get("agent_route")]
    return tuple(_row(LOCAL_ROW_PREFIX + model["id"], model["label"], "local_llm",
                      _llm("openai_compatible_local", model["id"]), "local_gpu", 1)
                 for model in [*basalt_model_options(), *agents]
                 if LOCAL_ROW_PREFIX + model["id"] not in RETIRED_ROUTES)


def _gemini_free_rows() -> tuple[LedgerEntry, ...]:
    from src.llm.gemini_free_models import MODELS
    return tuple(_row(spec.ledger_id, spec.label + "（Gemini API 無料枠）", "pool",
                      {"kind": "pool", "provider": "routing-profile", "model": spec.id, "pool_id": spec.pool_id},
                      "free_daily", 1 if spec.rpm == 5 else 2,
                      note="無料プロジェクト専用・暫定相対評価。RPM/RPDは利用者提示の参考上限。",
                      reset_period="daily") for spec in MODELS)


#: The rows of OpenCode's free models change while AoiTalk runs (``renew_opencode_free``).
DEFAULT_LEDGER: list[LedgerEntry] = [
    _row("claude_opus", "Claude Code Opus 5.6", "claude_code", _llm("claude-cli", "claude-opus-5-6", "medium"), "subscription",
         2, reset_period="weekly"),
    # Optional normal-priority effort variants; the original rows retain their
    # existing effort and temporary priority identity.
    _row("claude_opus_xhigh", "Claude Code Opus 5.6 (X-High)", "claude_code",
         _llm("claude-cli", "claude-opus-5-6", "xhigh"), "subscription",
         2, reset_period="weekly"),
    _row("claude_sonnet", "Claude Code Sonnet 5.6", "claude_code", _llm("claude-cli", "claude-sonnet-5-6", "high"), "subscription",
         2, reset_period="weekly"),
    _row("claude_sonnet_low", "Claude Code Sonnet 5.6（low）", "claude_code", _llm("claude-cli", "claude-sonnet-5-6", "low"), "subscription",
         2, reset_period="weekly", note="低強度の経路。暫定評価（effort low は CLI の選択肢で確認済み・実測は未実施）"),
    _row("codex_astra_63", "Codex GPT-6.3 Astra", "codex", _llm("codex-cli", "gpt-6.3-astra", "high"), "subscription",
         2,
         note="契約アカウントの利用可能な推論強度を個別に確認", reset_period="weekly"),
    _row("antigravity_neon", "Antigravity Neon", "antigravity", _llm("antigravity-cli", "gemini-4-neon-high"), "subscription",
         2, reset_period="weekly"),
    _row("antigravity_neon_low", "Antigravity Neon（low）", "antigravity", _llm("antigravity-cli", "gemini-4-neon-low"), "subscription",
         2, reset_period="weekly", note="低強度の経路。暫定評価（実測は未実施）"),
    # edition:personal begin personal-ai
    _row("gemini_web_neon", "Gemini Web · Neon (High)", "gemini_web", _llm("gemini-web", "gemini-4-neon-high", "high"), "subscription",
         3, reset_period="weekly",
         note="Gemini Web Chat / Home MCP Gateway"),
    # edition:personal end personal-ai
    _row("sakana_code_fugu_max", "Sakana Code · Fugu Max", "sakana_code",
         {**_llm("sakana-code", "fugu-max"), "billing": "free"}, "promo_credit",
         1, note="Sakana Code 付与枠のみ・AoiDots の作業ツール対応（暫定評価）"),
    # edition:personal begin personal-ai
    _row("sakana_fugu_max", "Sakana Chat · Fugu Max", "sakana_web", _llm("sakana-web", "fugu-max"), "free_first",
         1, note="無料 Web・接続確認後のみ（出力不備を考慮した暫定評価）"),
    _row("sakana_namazu", "Sakana Chat · Namazu", "sakana_web", _llm("sakana-web", "sakana-namazu"), "free_first",
         1, note="無料 Web・接続確認後のみ（成功実績が乏しいため暫定評価）"),
    # edition:personal end personal-ai
    _row(GEMINI_DIRECT_LEDGER_ID, "Gemini API · Neon High", "gemini",
         {**_llm("gemini", GEMINI_NEON_MODEL, GEMINI_NEON_HIGH_EFFORT), "billing": "paid"}, "prepaid",
         2,
         note="通常API。クレジット残高・為替・予約は実行条件にせず、提供元の応答で判定"),
    _row("antigravity_helium", "Antigravity Helium", "antigravity", _llm("antigravity-cli", "gemini-helium-high"), "subscription",
         2, reset_period="weekly"),
    _row("antigravity_hydrogen", "Antigravity Hydrogen", "antigravity", _llm("antigravity-cli", "gemini-4-hydrogen-high"), "subscription",
         2, reset_period="weekly"),
    # edition:personal begin personal-ai
    _row("gemini_web_helium", "Gemini Web · Helium (High)", "gemini_web",
         _llm("gemini-web", "gemini-helium-high", "high"), "subscription",
         3, reset_period="weekly", note="Gemini Web Chat / Home MCP Gateway"),
    # edition:personal end personal-ai
    _row(GEMINI_DIRECT_HYDROGEN_LEDGER_ID, "Gemini API · Hydrogen High", "gemini",
         {**_llm("gemini", GEMINI_HYDROGEN_MODEL, GEMINI_NEON_HIGH_EFFORT), "billing": "paid"}, "prepaid",
         2, note="従量課金許可時の通常経路"),
    _row("grok_build", "Grok Build Grok 4.7", "grok", _llm("grok-cli", "grok-4.7", "high"), "subscription",
         2, reset_period="weekly"),
    # edition:personal begin personal-ai
    _row("grok_bot", "Grok Bot", "grok_bot", _llm("grok-bot", "grok-bot"), "subscription",
         4, reset_period="weekly"),
    _row("muse", "Muse", "muse", _llm("muse-remote", "muse-chat"), "free_first",
         3, reset_period="weekly"),
    _row("claude_duet", "Claude Duet", "claude_duet", _llm("claude-duet", "claude-duet"), "subscription",
         1, reset_period="weekly",
         note="Duet weekly promotional credit and 24-hour allowance"),
    _row("gpt_dots", "GPT dots", "gpt_dots", _llm("gpt-dots", "gpt-dots"), "free_daily",
         2, reset_period="daily",
         note="ChatGPTのプランに含まれ、ChatGPTとCodexの共有枠は減らない。1日の上限はあるが数字は未公表。同時に多く頼むと返事が来ないので2件まで"),
    # edition:personal end personal-ai
    _row("cue", "Cue (Manus)", "cue", _llm("cue", "cue"), "free_first",
         1, note="実サービス受入4/4成功（短文・長文・PC操作・小規模修正）", reset_period="weekly"),
    _row("pickle", "Pickle", "pickle", _llm("pickle", "pickle"), "free_daily",
         1, note="Sheets経路は実Job受入試験済みの接続だけ利用可", reset_period="daily"),
    *_opencode_go_rows(),
    _row("kimi_k3", "Kimi API · Kimi K3", "kimi",
         {**_llm("kimi", "kimi-k3", "max"), "billing": "paid"}, "prepaid",
         1, note="通常API・公開ベンチマークによる暫定評価。利用許可はハーネス/課金設定で切替"),
    _row("mistral_vibe_deepseek", "Vibe · DeepSeek V4.1 Flash 1017", "mistral_vibe", _llm("mistral-vibe-cli", "deepseek-v4-1-flash-1017"), "subscription",
         2, note="Official Vibe monthly allowance"),
    _row("mistral_api_deepseek", "Mistral API · DeepSeek V4.1 Flash", "mistral", _llm("mistral", "deepseek-v4-1-flash-1017"), "subscription",
         2, note="Separate included API allowance"),
    # edition:personal begin free-team
    _row("hiapi_flash", "HiAPI DeepSeek V4.1 Flash", "hiapi", HIAPI_CAMPAIGN_ROUTE, "free_daily",
         2,
         note="キャンペーンの無料期間だけ", reset_period="daily"),
    # edition:personal end free-team
    # edition:personal begin free-team
    _row("hiapi_paid_v41", "HiAPI DeepSeek V4.1 Flash（通常API）", "hiapi",
         {
             **_llm("hiapi", "deepseek-v4.1-flash"),
             "billing": "paid",
         }, "prepaid",
         1, note="従量課金の許可が必要"),
    # edition:personal end free-team
    _row("deepseek_paid_flash", "DeepSeek V4.1 Flash（通常API）", "deepseek",
         {**_llm("deepseek", "deepseek-flash", "high"), "billing": "paid"}, "prepaid",
         1, note="従量課金の許可が必要"),
    _row("deepinfra_paid_v41", "DeepInfra DeepSeek V4.1 Flash（通常API）", "deepinfra",
         {**_llm("deepinfra", "deepseek-ai/DeepSeek-V4.1-Flash", "high"), "billing": "paid"}, "prepaid",
         1, note="従量課金の許可が必要"),
    _row("openai_sol", "OpenAI API GPT-6.1 Sol（無料枠）", "openai", {**_llm("openai", COMPLIMENTARY_SOL_MODEL, "high"), "billing": "free"}, "free_daily",
         3, reset_period="daily"),
    _row("openai_luna", "OpenAI API GPT-5.6 Luna（無料枠）", "openai", _llm("openai", "gpt-5.6-luna", "max"), "free_daily",
         3, reset_period="daily"),
    _row("openai_luna_credit", "OpenAI API GPT-5.6 Luna（月間クレジット）", "openai",
         {**_llm("openai", "gpt-5.6-luna", "max"), "billing": "paid"}, "prepaid",
         3,
         note="契約プランの月間APIクレジットが有効な間だけ"),
    _row("anthropic_sonnet_credit", "Claude API · Sonnet 5.6（月間クレジット）", "anthropic",
         {**_llm("anthropic", "claude-sonnet-5-6"), "billing": "paid"}, "prepaid",
         2,
         note="契約プランの月間APIクレジット。付与枠の利用条件を確認して選出"),
    _row("openrouter_free", "OpenRouter 無料", "openrouter", _llm("openrouter", "openrouter/free"), "free_daily",
         2, reset_period="daily"),
    *_managed_local_rows(),
    # edition:personal begin free-team
    *_free_cloud_rows(),
    # edition:personal end free-team
    *_gemini_free_rows(),
    *_opencode_free_rows(),
]
DEFAULT_BY_ID = {entry.id: entry for entry in DEFAULT_LEDGER}


def renew_opencode_free() -> None:
    """Take the free models that OpenCode offers now, in place, so that everyone who holds the ledger sees them."""
    DEFAULT_LEDGER[:] = [*(entry for entry in DEFAULT_LEDGER if entry.executor != "opencode_free"), *_opencode_free_rows()]
    now = {entry.id: entry for entry in DEFAULT_LEDGER}
    DEFAULT_BY_ID.update(now)
    for ident in DEFAULT_BY_ID.keys() - now.keys():
        del DEFAULT_BY_ID[ident]
    model_selection.scope_model_for_route.cache_clear()


def _setting(config: Any, key: str, default: Any = None) -> Any:
    from .team_composition import setting
    return setting(config, key, default)


def validate_disabled_models(value: Any) -> list[str]:
    # A free model that is gone for now keeps its switch.
    known = {row.model_id for row in DEFAULT_LEDGER} | DEFAULT_MODELS.keys()
    if not isinstance(value, list) or any(not isinstance(item, str) or item not in known for item in value):
        raise ValueError("モデルIDが不正です")
    return sorted(set(value))


def model_enabled(config: Any, model_id: str | None) -> bool:
    disabled = _setting(config, SETTING_KEY)
    return not isinstance(disabled, (list, tuple)) or model_id not in disabled


DisabledBy = Literal["provider", "model"]


def disabled_message(reason: DisabledBy) -> str:
    target = "プロバイダー" if reason == "provider" else "モデル"
    return f"AoiDots の設定でこの{target}が無効になっています"


#: The route whose conversation turn is already under way, for the requests of that turn alone.
#: Only the owner's own switch waits for the next turn there. A retired route is refused at once, and
#: allowances, prices, privacy and the selection policy are still checked for each request.
TURN_UNDER_WAY: ContextVar[tuple[str, str | None, str | None] | None] = ContextVar("turn_under_way", default=None)


def _wire_model(provider: str | None, model: str | None) -> str | None:
    # edition:personal begin free-team
    if provider == "routing-profile":
        from src.llm.gemini_free_models import BY_POOL

        if model in BY_POOL:
            return BY_POOL[model].id
    # edition:personal end free-team
    return model


def _retired(config: Any, executor: str, provider: str | None, model: str | None) -> bool:
    from .model_catalog import is_retired_route

    model = _wire_model(provider, model)
    if not is_retired_route(executor, provider, model):
        return False
    # A private specialty may still select a profile removed from the general ledger.
    from src.llm.basalt_profile import basalt_pack_key
    if provider != "openai_compatible_local" or basalt_pack_key(model) == "glimmer15-sandpies":
        return True
    local = _setting(config, f"agent_jobs.specialty_teams.{special_routes.current().team}.local_route")
    return not isinstance(local, Mapping) or (provider, model) != (local.get("provider"), local.get("model"))


def switched_off_by(config: Any, executor: str, provider: str | None, model: str | None) -> DisabledBy | None:
    """The part of ``route_disabled_by`` that the owner set. A retired or plan-disallowed route is out for another reason."""
    from . import provider_plans
    from .team_composition import harness_paused

    if _retired(config, executor, provider, model) or not provider_plans.plan_allows_model(executor, model):
        return None
    if harness_paused(config, executor, provider):
        return "provider"
    if not model_enabled(config, model_selection.scope_model_for_route(_wire_model(provider, model), executor, provider)):
        return "model"
    return None


def route_disabled_by(config: Any, executor: str, provider: str | None, model: str | None) -> DisabledBy | None:
    """Shared switch decision for a wire route. Provider takes precedence over model aliases."""
    from . import provider_plans
    from .team_composition import harness_paused

    if _retired(config, executor, provider, model):
        return "provider" if harness_paused(config, executor, provider) else "model"
    if not provider_plans.plan_allows_model(executor, model):
        return "provider" if harness_paused(config, executor, provider) else "model"
    if (executor, provider, model) == TURN_UNDER_WAY.get():
        return None
    return switched_off_by(config, executor, provider, model)


def route_enabled(config: Any, executor: str, provider: str | None, model: str | None) -> bool:
    return route_disabled_by(config, executor, provider, model) is None


def disabled_for_new_dispatch(config: Any, entry: RouteEntry) -> bool:
    return not route_enabled(config, entry.executor, entry.provider, entry.model)


def ledger(config: Any = None, *, specialty: str | None = None) -> list[LedgerEntry]:
    models = model_catalog(config)
    entries = list(DEFAULT_LEDGER)
    if specialty:
        selected = _local_route(config, None, specialty)
        if selected:
            ident = LOCAL_ROW_PREFIX + selected[1]
            if ident not in DEFAULT_BY_ID and local_model_enabled(config, *selected):
                entries.append(_row(ident, selected[1], "local_llm", _llm(*selected), "local_gpu", 1))
    from . import provider_plans

    rows = []
    for entry in entries:
        if not provider_plans.plan_allows_model(entry.executor, entry.route.get("model")):
            continue
        effective_tier = provider_plans.effective_cost_tier(entry.executor, entry.cost_tier)
        enabled = model_enabled(config, entry.model_id)
        unavailable = False
        if enabled and entry.id == "codex_astra_63":
            from src.services.llm_model_catalog import codex_astra_63_available
            unavailable = not codex_astra_63_available()
        terms = dict(models.get(entry.model_id, {}))
        # edition:personal begin personal-ai
        if entry.id == "claude_duet":
            from src.services import claude_duet_model, claude_duet_transport
            from src.services.claude_duet_browser_transport import _scope
            observed = claude_duet_model.read_browser_choice(claude_duet_transport.owner(config),
                _scope(config, claude_duet_transport.target(config)))
            selected = models.get(observed or claude_duet_model.SET_BY_OWNER, {})
            if type(selected.get("score")) is int:
                terms["score"] = selected["score"]
                label = str(selected.get("label") or claude_duet_model.SET_BY_OWNER).removeprefix("Claude ")
                entry = replace(entry, observed_model_id=observed, label="Claude Duet · " + label)
            else:
                entry = replace(entry, label="Claude Duet（選択モデル未確認）")
        # edition:personal end personal-ai
        rows.append(replace(entry, cost_tier=effective_tier, enabled=enabled, effort_unavailable=unavailable,
                            **{key: terms[key] for key in ("score", "input_usd_per_1m", "output_usd_per_1m",
                                                          "pricing_url", "price_checked_at") if key in terms}))
    return rows


# Real shared hardware, single-desktop and provider-contract limits. Browser
# executors share real tabs/accounts. Every other route is bounded by the Job
# limits alone; its ledger number is not a limit.
PHYSICAL_CAP_EXECUTORS = frozenset({
    "local_llm",
    # edition:personal begin personal-ai
    "gemini_web",
    "gpt_dots",
    "sakana_web",
    # edition:personal end personal-ai
})


def routing_concurrency(ledger_id: str, executor: str, configured: int) -> int | None:
    # edition:personal begin free-team
    if ledger_id == "hiapi_flash":
        return min(configured, 2)  # The provider campaign's own limit, even for a frozen route.
    # edition:personal end free-team
    # edition:personal begin personal-ai
    if executor == "gemini_web":
        return 3  # Frozen routes may still carry an older number. Google often refuses the page once more run.
    # edition:personal end personal-ai
    return configured if executor in PHYSICAL_CAP_EXECUTORS else None


def cards_at_once(provider: str | None, model: str | None) -> int | None:
    """How many cards one model serves at once, where its own limit of requests per minute says so."""
    # edition:personal begin free-team
    from src.llm.free_cloud_providers import PROVIDERS

    if spec := PROVIDERS.get(str(provider)):
        return next((item.cards for item in spec.models if item.id == model), None)
    # edition:personal end free-team
    return None


def route_capacity_available(running: int, limit: int | None) -> bool:
    return limit is None or running < limit


def concurrency_of(config: Any, ident: str) -> int:
    """Largest concurrency among the enabled rows of one executor (shared resource slots)."""
    values = [row.concurrency for row in ledger(config) if row.executor == ident]
    return max(values, default=1)


def priority_effort_options(row: LedgerEntry, config: Any = None) -> list[str]:
    """Effort values actually supported by this ledger route."""
    from src.services.llm_model_catalog import reasoning_effort_options_for_model

    provider, model = row.route.get("provider"), row.route.get("model")
    if row.id == "codex_astra_63":
        from src.services.llm_model_catalog import codex_astra_63_efforts
        return list(codex_astra_63_efforts())
    if row.route.get("kind") != "llm":
        return []
    if row.executor == "antigravity":
        return [model.rsplit("-", 1)[-1]]
    if row.id == "claude_opus":
        return ["medium", "high", "xhigh"]
    if row.executor in {
        # edition:personal begin personal-ai
        "gemini_web",
        # edition:personal end personal-ai
        "claude_code",
    }:
        return [row.route["effort"]]
    if row.id in GEMINI_DIRECT_MODELS:
        return [GEMINI_NEON_HIGH_EFFORT]
    if not provider or not model:
        return []
    options = reasoning_effort_options_for_model(provider, model, config)
    return list(dict.fromkeys(options))


def public_ledger(config: Any,
                  *, _resolved: list[LedgerEntry] | None = None) -> list[dict[str, Any]]:
    # edition:personal begin free-team
    from src.services import credit_allowance as ca
    # edition:personal end free-team
    from . import quota_status

    rows = []
    for row in _resolved if _resolved is not None else ledger(config):
        default = DEFAULT_BY_ID[row.id]
        route = dict(row.route)
        label = row.label
        _credit_managed_row = False
        # edition:personal begin free-team
        _credit_managed_row = (
            row.cost_tier == "prepaid"
            and route.get("billing") == "paid"
            and (
                row.executor == "openai"
                or (
                    row.executor in ca.SUPPORTED_PROVIDERS
                    and ca.stored_record(config, row.executor) is not None
                )
            )
        )
        # edition:personal end free-team
        funding_class = (
            "granted_credit"
            if _credit_managed_row
            else "free_daily"
            if row.executor == "openai" and row.cost_tier == "free_daily"
            else row.cost_tier
        )
        credit_status = None
        # edition:personal begin free-team
        if funding_class == "granted_credit":
            summary = ca.describe_from_config(config, row.executor)
            credit_status = {
                "open": summary["open"],
                "reason": summary["reason"],
                "reason_label": summary["reason_label"],
                "safety_offset_usd": summary["safety_offset_usd"],
                "effective_cap_usd": summary["effective_cap_usd"],
                "limit_usd": summary["limit_usd"],
            }
        # edition:personal end free-team
        rows.append({"id": row.id, "label": label, "executor": row.executor, "route": route,
                     "cost_tier": row.cost_tier, "funding_class": funding_class,
                     "credit_allowance_status": credit_status,
                     "reset_period": row.reset_period, "model_id": row.model_id, "score": row.score,
                     **({"observed_model_id": row.observed_model_id} if row.observed_model_id else {}),
                     "input_usd_per_1m": row.input_usd_per_1m, "output_usd_per_1m": row.output_usd_per_1m,
                     "pricing_url": row.pricing_url, "price_checked_at": row.price_checked_at,
                     "allowance_ids": list(quota_status.allowance_ids(row.executor, route.get("model"), billing=_billing_mode(row))),
                     "priority_effort_options": priority_effort_options(row, config),
                     "concurrency": row.concurrency,
                     # The number that admission really applies; null means no per-model limit.
                     "concurrency_limit": routing_concurrency(row.id, row.executor, row.concurrency),
                     "enabled": row.enabled, "note": row.note,
                     "disabled_by": route_disabled_by(config, row.executor, route.get("provider"), route.get("model")),
                     "defaults": {"cost_tier": default.cost_tier, "concurrency": default.concurrency}})
    return rows


def step_uses(role: str, difficulty: str, *, purpose_vision: bool = False, purpose_use: str | None = None) -> tuple[str, ...]:
    """Select responsibility independently of required media capabilities."""
    if purpose_use == "secretary":
        return ("secretary",)
    if purpose_use == "librarian":
        return ("librarian",)
    if role in SELECTION_ROLES:
        return (role,)
    if role == "plan":
        return ("desk",)
    if role == "work_workspace":
        return ("coding",)
    return ("worker",)


def route_uses_table() -> dict[str, dict[str, list[str]]]:
    return {role: {tier: [role] for tier in TIERS} for role in SELECTION_ROLES}


def _local_route(config: Any, registry: Any, specialty: str | None = None) -> tuple[str, str] | None:
    if specialty:
        teams = _setting(config, "agent_jobs.specialty_teams", {}) or {}
        team = teams.get(specialty) if isinstance(teams, Mapping) else None
        local = team.get("local_route") if isinstance(team, Mapping) else None
        if isinstance(local, Mapping) and local.get("provider") and local.get("model"):
            return str(local["provider"]), str(local["model"])
    from .team_detection import cached_local_route
    return cached_local_route(config, registry)


def local_model_enabled(config: Any, provider: str, model: str) -> bool:
    """Respect the model toggle even on control-plane or explicitly pinned routes."""
    return route_enabled(config, "local_llm", provider, model)


def local_harness_visible(config: Any) -> bool:
    from .team_composition import harness_paused
    return not harness_paused(config, "local_llm")


def row_route(row: LedgerEntry, config: Any, registry: Any = None, *, specialty: str | None = None,
              effort: str | None = None) -> dict[str, Any] | None:
    """The concrete route of a row, or None when it cannot run in this setup."""
    if not route_enabled(config, row.executor, row.route.get("provider"), row.route.get("model")):
        return None
    route = copy.deepcopy(dict(row.route))
    if row.id == "codex_astra_63":
        from src.services.llm_model_catalog import codex_astra_63_available, codex_astra_63_efforts
        if not effort and not codex_astra_63_available(route["effort"]):
            effort = next(iter(codex_astra_63_efforts()), None)
        if not codex_astra_63_available(effort or route["effort"]):
            return None
    if effort and effort != route.get("effort"):
        if effort not in priority_effort_options(row, config):
            return None
        if row.executor != "antigravity":
            route["effort"] = effort
    if row.executor == "local_llm":
        target = (route["provider"], route["model"])
        if target != _local_route(config, registry, specialty):
            from .team_detection import cached_local_model_routes
            if specialty or target not in cached_local_model_routes(config, registry):
                return None
    return route


def _candidate_block_reason(row: LedgerEntry, active: set[str] | None, billing: Mapping[str, str], config: Any,
               campaign_budget_available: bool, workspace: bool) -> str | None:
    from .team_composition import harness_paused
    from src.llm.gemini_free_models import BY_LEDGER
    if row.id in BY_LEDGER:
        from . import quota_status
        from datetime import timezone
        observed = quota_status.for_route(quota_status.cached(), "pool", row.route.get("model"), billing="free", now=datetime.now(timezone.utc))
        if observed is not None and observed.admissible is False:
            return "gemini_free_unavailable"
    if harness_paused(config, row.executor, row.route.get("provider")):
        return "harness_paused"
    if active is not None and row.executor not in active:
        # The local models are on, but only what asks for them gets one.
        return "local_cards_only" if row.executor == "local_llm" and local_harness_visible(config) else "harness_unavailable"
    # edition:personal begin personal-ai
    if row.executor == "claude_duet":
        from src.services.claude_duet_transport import ready
        if not ready(config):
            return "claude_duet_not_ready"
    # edition:personal end personal-ai
    if row.executor == "sakana_code":
        from src.services.sakana_code_budget import sakana_code_ready
        if not sakana_code_ready(config, row.route.get("model")):
            return "sakana_code_not_ready"
    # edition:personal begin personal-ai
    if row.executor == "sakana_web":
        from src.services.sakana_web_transport import sakana_web_ready
        if workspace or not sakana_web_ready(config, row.route.get("model")):
            return "sakana_workspace_or_not_ready"
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    if row.executor in {"cue", "pickle"}:
        from src.services.cue_transport import cue_ready
        from src.services.pickle_transport import pickle_ready
        if not (cue_ready(config) if row.executor == "cue" else pickle_ready(config)):
            return "harness_unavailable"
    # edition:personal end personal-ai
    if row.executor == "opencode_free":
        from src.llm.cli_backends.opencode_free import available
        if not available(config):
            return "harness_unavailable"
    if row.executor == "mistral_vibe":
        from src.llm.cli_backends.mistral_vibe import available
        if not available(config):
            return "harness_unavailable"
    if row.executor == "mistral":
        from src.llm.mistral_subscription import available
        if not available(config):
            return "harness_unavailable"
    if row.executor == "opencode-go":
        from src.llm.opencode_go import available
        if not available(config):
            return "harness_unavailable"
    # edition:personal begin free-team
    if row.executor in FREE_CLOUD_EXECUTORS:
        from src.llm import provider_extensions
        spec = provider_extensions.PROVIDERS[row.executor].model(row.route["model"])
        if workspace and (not spec or not spec.tools):
            return "tools_unsupported"
        reason = provider_extensions.unavailable_reason(config, row.executor)
        if reason is not None:
            return f"free_cloud_{reason}"
        if row.route["model"] not in provider_extensions.allowed_model_ids(row.executor):
            # This transport is free-only. A model outside the confirmed
            # tariff is excluded by billing policy, independent of role.
            return "api_billing_policy"
        from .team_composition import api_route_allowed
        if not api_route_allowed(config, row.route, billing):
            return "api_billing_policy"
    # edition:personal end free-team
    if row.id in GEMINI_DIRECT_MODELS:
        from .team_composition import api_route_allowed
        if not api_route_allowed(config, row.route, billing):
            return "metered_billing_disabled"
    elif row.route.get("billing") == "paid" and row.cost_tier == "prepaid":
        from .prepaid_allowance import AUTO_PROVIDERS, balance_left, enabled_for
        if not enabled_for(config, row.executor, billing=billing, model=row.route.get("model")):
            return ("balance_unknown" if row.executor in AUTO_PROVIDERS and billing.get(row.executor) == "paid"
                    and balance_left(row.executor) is None else "metered_billing_disabled")
    # edition:personal begin free-team
    elif row.executor == "hiapi":
        from src.services.hiapi_campaign import campaign_available
        # Paid-enabled HiAPI has a single ordinary provider request path.
        # Never require the historical campaign ledger to spend that account.
        if billing.get("hiapi") == "paid" or not (
                campaign_budget_available and config is not None and campaign_available(config)):
            return "campaign_unavailable"
    # edition:personal end free-team
    if row.executor in {"openai", "openrouter"}:
        from .team_composition import api_route_allowed
        return None if api_route_allowed(config, row.route, billing) else "api_billing_policy"
    return None


@dataclass(frozen=True)
class _RouteInputs:
    """A single evaluation's inventory. No global or timed cache."""
    rows: list[LedgerEntry]
    # Preview keeps one config, billing policy, executor set and workspace
    # policy. Worktree eligibility and campaign admission can differ by call.
    decisions: dict[tuple[str, bool, bool], str | None] = field(default_factory=dict, compare=False)


def _billing_mode(row: LedgerEntry):
    if row.route.get("billing") == "paid":
        return "paid"
    if row.cost_tier in RENEWABLE_FREE or row.cost_tier == "promo_credit":
        return "free"
    return row.route.get("billing")


def quota_exhausted(ident: str, statuses: Mapping[str, Any], now: datetime, model: str | None = None, *,
                    billing: str | None = None) -> bool:
    from . import quota_status
    return quota_status.exhausted(statuses, ident, model, billing=billing, now=now)


def route_status_label(row: LedgerEntry, snapshot, history, owner, now: datetime, registry: Any = None) -> str | None:
    """Read the same owner-specific holds and live meters used by dispatch."""
    from . import routing, quota_status
    from .harness_routes import executor_id_for_provider
    from src.services.aoidots_speed import resting

    provider, model = row.route["provider"], row.route["model"]
    billing = _billing_mode(row)
    meter = quota_status.for_route(snapshot, row.executor, model, billing=billing, now=now)
    if meter and meter.access_issue:
        return "未ログイン"
    if meter and meter.detail == "gemini_free_rate_limited":
        return "クールタイム"
    if history and owner:
        executor = executor_id_for_provider(provider)
        scope = row.route.get("pool_id") or (provider if executor == "api_llm" else executor)
        if executor not in {"api_llm", "pool"} and registry is not None:
            try:
                scope = registry.get(executor).capabilities(RouteEntry(executor, provider, model)).quota_scope or scope
            except LookupError:
                pass
        entry = RouteEntry(executor, provider, model, options={"quota_scope": scope})
        hold = routing.active_hold(history.holds, entry, owner, now, meter)
        if hold:
            if hold.budget_window or hold.reason == "quota_exhausted":
                return "枠切れ"
            if hold.reason == "authentication":
                return "未ログイン"
            if hold.reason in {"unavailable", "timeout", "timeout_pre_effect", "invalid_output"}:
                return "サーバーエラー"
            return "クールタイム"
    if resting(provider, model) or (meter and meter.recovery_pending):
        if back := quota_status.back_at(snapshot, row.executor, model, billing=billing, now=now):
            return quota_status.format_rest_until(back)
        return "クールタイム"
    if quota_exhausted(row.executor, snapshot, now, model, billing=billing):
        if back := quota_status.back_at(snapshot, row.executor, model, billing=billing, now=now):
            return quota_status.format_rest_until(back)
        return "枠切れ"
    return None


def candidate_routes(config: Any, role: str, difficulty: str, *, enabled: list[str] | None = None,
                     billing: Mapping[str, str] | None = None,
                     registry: Any = None, campaign_budget_available: bool = False, purpose_vision: bool = False,
                     purpose_use: str | None = None, specialty: str | None = None,
                     priorities: Mapping[tuple[str, str], str] | None = None,
                     exclude_ledger_ids: set[str] | None = None,
                     exclude_exhausted: bool = False, allocation_role: str | None = None,
                     diagnostics: list[dict[str, Any]] | None = None,
                     quality_use: str | None = None, workspace_required: bool | None = None,
                     release: str | None = None,
                     _inputs: _RouteInputs | None = None) -> list[dict[str, Any]]:
    """Produce every executable route, including reserves and same-allowance alternatives.

    ``release`` (``model_selection.NOMINATED``): the owner named the route, so a reservation does not keep it back.
    Every other admission check still applies.
    """
    from datetime import timezone
    from . import quota_status
    from .prepaid_allowance import is_plan_credit
    from .team_composition import harness_paused

    inputs = _inputs or _RouteInputs(ledger(config, specialty=specialty))
    uses = (specialty,) if specialty else step_uses(role, difficulty, purpose_vision=purpose_vision, purpose_use=purpose_use)
    use = target_use(uses, allocation_role, quality_use)
    active = set(enabled) if enabled is not None else None
    billing = billing or {}
    priority_map = {} if use in PRIORITY_EXEMPT_ROLES else (priorities or {})
    statuses = quota_status.cached()
    now = datetime.now(timezone.utc)
    workspace = role == "work_workspace" if workspace_required is None else workspace_required
    policy = model_selection.settings(config)
    output = []
    for index, row in enumerate(inputs.rows):
        key = (row.id, use)
        direction = priority_map.get(key)
        rank = getattr(priority_map, "ranks", {}).get(key) if direction == "prefer" else None
        override = getattr(priority_map, "efforts", {}).get(key) if direction == "prefer" else None
        selection = model_selection.metadata(config, row, row.route, use, policy=policy, release=release, difficulty=difficulty)
        if specialty:
            selection.update(selection_role=use, owner_rank=None, explicit=False, minimum=80,
                             effort=None, banned=bool(model_selection.dispatch_block_reason(
                                 row.route.get("model"),
                                 use, policy, executor=row.executor, provider=row.route.get("provider"), difficulty=difficulty, config=config)),
                             reserve=False)
        effort = override or selection["effort"]
        if effort and row.executor == "anthropic" and not priority_effort_options(row, config) and not override:
            # Claude Code's CLI effort is not a capability of the independent API.
            effort = None
        mode = _billing_mode(row)
        model = row.route["model"]
        quota = quota_status.for_route(statuses, row.executor, model, billing=mode, now=now)
        rejection = None
        if not row.enabled:
            rejection = "model_disabled"
        elif row.effort_unavailable:
            rejection = "effort_unavailable"
        elif harness_paused(config, row.executor, row.route.get("provider")):
            rejection = "harness_paused"  # A stop is what the owner needs to hear, whatever else would hold it back.
        elif selection["banned"]:
            rejection = selection.get("scope_block", "role_banned")
        elif exclude_ledger_ids and row.id in exclude_ledger_ids:
            rejection = "excluded_ledger_id"
        elif (purpose_vision or purpose_use == "vision") and not _supports_image(row):
            rejection = "image_unsupported"
        elif (effort and not override and row.executor == "claude_code"
              and effort not in priority_effort_options(row, config)):
            rejection = "effort_unavailable"
        elif quota and getattr(quota, "access_issue", None):
            rejection = "provider_authentication_required"
        elif quota_exhausted(row.executor, statuses, now, model, billing=mode):
            rejection = "quota_exhausted"
        if rejection is None:
            admission = row.id, workspace, campaign_budget_available
            if admission not in inputs.decisions:
                inputs.decisions[admission] = _candidate_block_reason(
                    row, active, billing, config, campaign_budget_available, workspace,
                )
            rejection = inputs.decisions[admission]
        route = row_route(row, config, registry, specialty=specialty, effort=effort) if rejection is None else None
        if route is None and rejection is None:
            rejection = "effort_unavailable" if effort else "route_unconfigured"
        if diagnostics is None and route is None:
            continue
        billing_cost = row.cost_tier
        if mode == "paid":
            billing_cost = "granted_credit" if is_plan_credit(row.executor) else "metered"
        minimum = selection["minimum"]
        surplus = quota_status.surplus_reset(statuses, row.executor, model, billing=mode, now=now)
        meta = {
            **selection, "id": row.id, "executor": row.executor, "index": index,
            "cost_tier": row.cost_tier, "billing_cost": billing_cost, "reset_period": row.reset_period,
            "allowance_ids": list(quota_status.allowance_ids(row.executor, model, billing=mode)),
            "surplus_reset": surplus.isoformat() if surplus else None,
            "ahead_of_week": quota_status.ahead_of_week(statuses, row.executor, model, billing=mode, now=now),
            "score": row.score, "concurrency": row.concurrency, "input_usd_per_1m": row.input_usd_per_1m,
            "output_usd_per_1m": row.output_usd_per_1m, "quality_target": minimum,
            "quality_difficulty": difficulty, "quality_use": use,
            "use": use, "allocation_role": allocation_role, "priority_use": use,
            "priority": direction, "priority_order": rank, "priority_effort_override": override,
        }
        if diagnostics is not None:
            diagnostics.append({
                **{k: v for k, v in (route or row.route).items() if k in {"kind", "campaign", "pool_id", "billing"}},
                **meta, "ledger_id": row.id, "provider": row.route.get("provider"), "model": model,
                "effort": (route or row.route).get("effort") or (
                    model.rsplit("-", 1)[-1] if row.executor == "antigravity" else effort),
                "below_quality_target": row.score is None or row.score < minimum,
                "source": getattr(quota, "source", "unknown"), "used_ratio": getattr(quota, "used_ratio", None),
                "resets_at": quota.resets_at.isoformat() if getattr(quota, "resets_at", None) else None,
                "exclusion": rejection,
                "back_at": back.isoformat() if rejection == "quota_exhausted" and (
                    back := quota_status.back_at(statuses, row.executor, model, billing=mode, now=now)) else None,
            })
        if route is not None:
            route["ledger"] = meta
            output.append(route)
    ordered = model_selection.order(output, tier=difficulty, priorities=priority_map)
    # An effort override can resolve to an enabled dedicated variant. Attempt
    # the wire call once, preserving the temporary rule's identity.
    seen = set()
    result = []
    for route in ordered:
        if route["ledger"]["executor"] == "claude_code":
            key = (route["model"], route.get("effort"))
            if key in seen:
                if diagnostics is not None:
                    for item in diagnostics:
                        if item["ledger_id"] == route["ledger"]["id"]:
                            item["exclusion"] = "duplicate_effort"
                continue
            seen.add(key)
        result.append(route)
    return result


def _supports_image(row: LedgerEntry) -> bool:
    from .executors.api_llm import route_supports_images
    from .harness_routes import executor_id_for_provider

    # CLI adapters can use the staged file directly. Gemini Web uploads it
    # as an attachment. Other transports need the actual image payload path.
    if row.executor in {
        "codex",
        "claude_code",
        "antigravity",
        # edition:personal begin personal-ai
        "gemini_web",
        # edition:personal end personal-ai
    }:
        return True
    provider = row.route["provider"]
    executor = "pool" if row.executor == "pool" else executor_id_for_provider(provider)
    return route_supports_images(RouteEntry(executor, provider, row.route["model"]))


_PREVIEW_FIELDS = frozenset({
    "kind", "provider", "model", "model_id", "ledger_id", "executor", "billing", "campaign", "pool_id",
    "effort", "route_stage", "exclusion", "alternative", "selection_reason", "quality_target", "quality_use",
    "below_quality_target", "score", "billing_cost", "allowance_ids", "used_ratio", "resets_at",
    "surplus_reset", "priority_order", "priority_effort_override", "owner_rank", "duet_observed_model",
})


def preview_routes(config: Any, enabled: list[str] | None, billing: Mapping[str, str] | None, *, registry: Any = None,
                   campaign_budget_available: bool = False, providers: list[dict[str, Any]] | None = None,
                   priorities: Mapping[tuple[str, str], str] | None = None,
                   running: Mapping[tuple[str, str | None, str], int] | None = None,
                   history=None, gpu_free: bool = False) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Preview sorted candidates first. Unranked rows carry a distinct exclusion reason."""
    from .harness_routes import executor_id_for_provider
    from src.aoidots.control_plane import settings as control_settings

    provider_rows = {row.get("id"): row for row in providers or []}
    if control_settings(config).mode == "cloud" and enabled is not None:
        enabled = [ident for ident in enabled if ident != "local_llm"]
    inputs = _RouteInputs(ledger(config))
    running = running or {}

    def unavailable(route, use):
        meta = route["ledger"]
        ident = meta["executor"]
        executor = "pool" if route.get("pool_id") else executor_id_for_provider(str(route.get("provider") or ""))
        if use == "desk" and executor not in CONVERSATION_EXECUTORS:
            return "conversation_tools_unavailable"
        if provider_rows.get(ident, {}).get("available") is False:
            return "harness_unavailable"
        if not running or registry is None:
            return None
        if executor not in registry.ids():
            return None
        entry = RouteEntry(executor, route.get("provider"), route.get("model"), route.get("effort"),
                           pool=route.get("pool_id"), options={"billing": route.get("billing")})
        scope = (executor, registry.get(executor).capabilities(entry).quota_scope)
        limit = routing_concurrency(meta["id"], ident, meta["concurrency"])
        return None if route_capacity_available(running.get(scope, 0), limit) else "concurrency_limit"

    table = {}
    for use in SELECTION_ROLES:
        role = ("work_workspace" if use == "coding" else "review" if use == "review"
                else "plan" if use in MANAGEMENT_USES else "work")
        table[use] = {}
        for tier in TIERS:
            diagnostics = []
            routes = candidate_routes(
                config, role, tier, enabled=enabled, billing=billing,
                registry=registry, campaign_budget_available=campaign_budget_available, priorities=priorities,
                allocation_role=use if use in MANAGEMENT_USES else "worker", quality_use=use,
                purpose_use=use if use in SYSTEM_USES else None, diagnostics=diagnostics,
                _inputs=inputs,
            )
            eligible = []
            by_id = {item["ledger_id"]: item for item in diagnostics}
            for route in routes:
                # GPT dots can lead alone when no other planner is available.
                meta = route["ledger"]
                score = meta["score"] or 0
                reason = ("below_minimum" if score < meta["minimum"] else "role_reserved") if (
                    use == "design" and meta["stage"] == "reserve" and meta["executor"] != "gpt_dots"
                ) else unavailable(route, use)
                if reason:
                    by_id[route["ledger"]["id"]]["exclusion"] = reason
                else:
                    eligible.append(route)
            if len(eligible) != len(routes):
                eligible = model_selection.order(eligible, tier=tier, priorities=priorities)
            if use == "design" or tier == "hard":
                eligible.sort(key=lambda r: r["ledger"]["stage"] == "reserve" and r["ledger"]["executor"] == "gpt_dots")
            output = []
            for route in eligible:
                meta = route["ledger"]
                item = by_id[meta["id"]]
                item.update(route_stage=meta["stage"], alternative=meta["alternative"],
                            selection_reason=meta["selection_reason"])
                output.append(item)
            output.extend(item for item in diagnostics if item["exclusion"])
            # Keep route definitions and the editable
            # catalog in their own sections instead of repeating internal data.
            table[use][tier] = [{key: value for key, value in item.items() if key in _PREVIEW_FIELDS}
                                for item in output]
    return table
