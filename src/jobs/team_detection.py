"""Non-invasive availability hints for Job team configuration."""
from __future__ import annotations

import os
import asyncio
import copy
import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from src.llm.basalt_profile import BASALT_MODEL_ID, BASALT_PACKS, DEFAULT_PACK
from .team_composition import ALL_EXECUTORS, paused_harnesses, setting
from src.llm import provider_extensions
from src import special_routes

LABELS = {
    "claude_code": "Claude Code",
    "codex": "Codex CLI",
    "antigravity": "Antigravity CLI",
    "grok": "Grok Build",
    # edition:personal begin personal-ai
    "grok_bot": "Grok Bot",
    "muse": "Muse",
    "gpt_dots": "GPT dots",
    # edition:personal end personal-ai
    "openai": "OpenAI API",
    "gemini": "Gemini API（従量課金）",
    "openrouter": "OpenRouter API",
    "deepseek": "DeepSeek API",
    "deepinfra": "DeepInfra API",
    "kimi": "Kimi API",
    "anthropic": "Claude API",
    "pool": "Gemini API（無料枠）",
    "local_llm": "ローカル LLM / Strata",
}
API_ENV = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY", "deepseek": "DEEPSEEK_API_KEY", "deepinfra": "DEEPINFRA_TOKEN", "kimi": "MOONSHOT_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
LABELS["sakana_code"] = "Sakana Code"
LABELS["cue"] = "Cue (Manus)"
LABELS["pickle"] = "Pickle"
# edition:personal begin personal-ai
LABELS.update({"gemini_web": "Gemini Web", "sakana_web": "Sakana Chat",
               "claude_duet": "Claude Duet"})
# edition:personal end personal-ai
# edition:personal begin free-team
LABELS["hiapi"] = "HiAPI"
API_ENV["hiapi"] = "HIAPI_API_KEY"
# edition:personal end free-team
LABELS["opencode-go"] = "OpenCode Go"
LABELS["opencode_free"] = "OpenCode Free CLI"
API_ENV["opencode-go"] = "OPENCODE_API_KEY"
LABELS["mistral_vibe"] = "Mistral Vibe CLI"
LABELS["mistral"] = "Mistral API (included)"
API_ENV["mistral"] = "MISTRAL_API_KEY"
LABELS.update({pid: spec.label for pid, spec in provider_extensions.PROVIDERS.items()})
# edition:personal begin free-team
_FREE_CLOUD_FINGERPRINT_KEYS = tuple(
    key for spec in provider_extensions.PROVIDERS.values()
    for key in (spec.key_config, spec.confirm_config, spec.account_config, spec.verified_config))
# edition:personal end free-team
# edition:personal begin free-team
_FREE_CLOUD_FINGERPRINT_ENV = tuple(
    name for spec in provider_extensions.PROVIDERS.values()
    for name in (*spec.key_env, spec.confirm_env, spec.account_env) if name)
# edition:personal end free-team

logger = logging.getLogger(__name__)

_EXTENSION_REASON_TEXT: dict[str, str] = {}
# edition:personal begin free-team
_EXTENSION_REASON_TEXT = {
    "disabled_by_owner": "無効",
    "key_not_configured": "キーなし",
    "account_id_not_configured": "アカウントID未設定",
    "free_plan_disabled": "無料プラン未確認",
    "free_plan_not_confirmed": "無料枠未確認",
    "connection_not_verified": "接続未確認",
}
# edition:personal end free-team

_grok_probe_lock = threading.Lock()
_grok_probe_cache: dict[str, tuple[float, tuple[bool, str, str]]] = {}


# edition:personal begin personal-ai
def gpt_dots_readiness(config: Any) -> tuple[bool, str, str]:
    """Admit only a destination verified for token, scope and Slack API access."""
    token = os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").strip()
    target = str(setting(config, "gpt_dots.target", "") or "").strip()
    bot_id = str(setting(config, "gpt_dots.bot_id", "") or "").strip()
    if not token:
        return False, "not_configured", "Slack の API トークンが未設定です。"
    if not re.fullmatch(r"[DU][A-Z0-9]+", target) or not re.fullmatch(r"B[A-Z0-9]+", bot_id):
        return False, "not_configured", "Slack の相手先と対象 Bot の ID を設定してください。"
    from src.services.slack_dm_transport import readiness_cached, silent_since
    if not readiness_cached(target, bot_id):
        return False, "unavailable", "Slack の接続を確認できていません。設定の『接続を確かめる』で確認できます。"
    if silent := silent_since(target, bot_id):
        return False, "unavailable", (f"{time.strftime('%m/%d %H:%M', time.localtime(silent))}に終わった依頼に、GPT dots から一言も返事がありませんでした。"
                                      "短い確認を1時間おきに送り、返事があればまた仕事を頼みます。続く時は、ChatGPTのdotsの画面でSlackとつながっているか確かめてください。")
    return True, "detected", "Slack の API と送信先を確認済みです。"
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _refresh_gpt_dots(config: Any) -> None:
    """Verify the Slack destination in the detection thread; never in a request."""
    token = os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").strip()
    target = str(setting(config, "gpt_dots.target", "") or "").strip()
    bot_id = str(setting(config, "gpt_dots.bot_id", "") or "").strip()
    if not token or not re.fullmatch(r"[DU][A-Z0-9]+", target) or not re.fullmatch(r"B[A-Z0-9]+", bot_id):
        return
    from src.services.slack_dm_transport import SlackDMTransport, SlackError, readiness_cached, readiness_state, record_readiness
    state = readiness_state()
    if readiness_cached(target, bot_id) and time.time() - float(state.get("checked", 0)) < 21600:
        return
    try:
        checked = asyncio.run(SlackDMTransport(token).check(target))
        record_readiness(target, str(checked.get("team_id") or ""), str(checked.get("channel") or ""), True, bot_id)
    except SlackError as error:
        if error.code == "authentication":
            record_readiness(target, "", "", False, bot_id)
    except Exception:
        logger.debug("GPT dots readiness check failed", exc_info=True)
# edition:personal end personal-ai


# edition:personal begin personal-ai
def _desktop_unavailable_text(desktop: Any) -> str:
    if not desktop.autostart:
        exe = str(desktop.executable) if desktop.executable is not None else 'スタートメニューの「Grok Bot」'
        return f"Grok Bot のデスクトップアプリが停止中です（自動起動は設定で無効）。手で起動してください: {exe}"
    return "Grok Bot のデスクトップアプリが見つかりません。インストールするか、設定 grok_bot_chat.desktop_executable に場所を入れてください。"
# edition:personal end personal-ai


async def _grok_agent_status(settings: Any) -> bool | None:
    """Check that the selected agent has a status; is_running describes activity."""
    # edition:personal begin personal-ai
    from src.services.agent_link.grok_native import (GrokGatewayClient, HttpxTransport,
        WindowsDPAPIUnprotector, WindowsProfileReader)
    client = GrokGatewayClient(WindowsProfileReader(), WindowsDPAPIUnprotector(), HttpxTransport(), timeout_s=3.0)
    try:
        statuses = await client.list_agent_statuses([settings.target_identity])
        item = next((item for item in statuses if item.agent_id == settings.target_identity), None)
        return True if item is not None else None
    finally:
        await client.close()
    # edition:personal end personal-ai
    return None


# edition:personal begin personal-ai
def grok_bot_readiness(config: Any) -> tuple[bool, str, str]:
    """Check binding, desktop (including launchable stopped apps) and selected Bot; never send or launch."""
    from src.services.grok_bot_chat_service import resolve_grok_bot_chat_settings

    settings, _problem = resolve_grok_bot_chat_settings(config)
    if settings is None:
        return False, "not_configured", "Grok Bot の接続設定が必要です。"
    from src.services import grok_bot_desktop
    desktop = grok_bot_desktop.observe_grok_bot_desktop(config)
    if desktop.platform_supported and not desktop.running and not desktop.launchable:
        return False, "unavailable", _desktop_unavailable_text(desktop)
    if desktop.running and desktop.signed_in is False:
        return False, "sign_in_required", "Grok Bot のデスクトップアプリがサインインしていません。アプリでサインインしてください。"
    stopped = desktop.platform_supported and not desktop.running
    key = f"{settings.target_identity}:{'stopped' if stopped else 'running'}"
    with _grok_probe_lock:
        cached = _grok_probe_cache.get(key)
        if cached and time.monotonic() - cached[0] < 15:
            return cached[1]

    from src.services.agent_link.codes import AgentLinkFailure, LinkErrorCode

    result: list[bool | str | None] = []
    def probe() -> None:
        try:
            result.append(asyncio.run(_grok_agent_status(settings)))
        except AgentLinkFailure as exc:
            result.append("auth" if exc.code == LinkErrorCode.GROK_AUTH_EXPIRED else "error")
        except Exception:
            result.append("error")
    # Route resolution is also called from an event loop; use a bounded,
    # daemonised worker so asyncio.run never nests the application's loop.
    thread = threading.Thread(target=probe, daemon=True, name="grok-bot-status")
    thread.start()
    thread.join(4.0)
    status_observed = result[0] if result else "error"
    if status_observed is True:
        answer = ((True, "detected", "Grok Bot のデスクトップアプリは停止中です。送る前に自動で起動します。") if stopped else
                  (True, "detected", "Grok のデスクトップアプリは起動中で、対象の Bot に接続できます。"))
    elif status_observed == "auth":
        answer = ((True, "detected", "Grok Bot のデスクトップアプリは停止中です。送る前に自動で起動し、サインインを更新します。") if stopped else
                  (False, "sign_in_required", "Grok のデスクトップアプリへのサインインが必要です。"))
    elif status_observed is None:
        answer = (False, "unavailable", "対象の Bot が見つかりません。Grok のデスクトップアプリで Bot を確認してください。")
    else:
        answer = (False, "unavailable", "Grok のデスクトップアプリの対象 Bot の状態を確認できません。接続を確認してください。")
    with _grok_probe_lock:
        _grok_probe_cache[key] = (time.monotonic(), answer)
    return answer
# edition:personal end personal-ai


#: The local model of ordinary Job work: the only one the ledger registers.
LOCAL_ROUTE = {"provider": "openai_compatible_local", "model": BASALT_MODEL_ID}


def detected_local_route(config: Any, selected_route: Any = LOCAL_ROUTE) -> tuple[str, str] | None:
    """Probe local availability in the detection worker without a model request."""
    import socket
    from urllib.parse import urlsplit
    from src.llm.openai_compatible_local_profiles import strata_model_profile
    from src.services import strata_runtime

    def reachable(url: Any) -> bool:
        try:
            parsed = urlsplit(str(url or ""))
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return False
            with socket.create_connection((parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)), timeout=0.2):
                return True
        except (OSError, ValueError):
            return False

    host, port = setting(config, "sglang.host"), setting(config, "sglang.port")
    sglang_url = setting(config, "sglang_base_url") or (f"http://{host}:{port}" if host and port else None)
    endpoints = {
        "ollama": setting(config, "ollama.base_url"),
        "openai_compatible_local": setting(config, "openai_compatible_local.base_url"),
        "sglang": sglang_url,
    }

    def available(provider: str, model: str) -> bool:
        try:
            if provider == "openai_compatible_local" and strata_model_profile(model):
                if strata_runtime.strata_external(config):
                    return reachable(strata_runtime.strata_base_url(config, model=model))
                strata_runtime.strata_prepared_config(strata_runtime.strata_settings(config, model=model))
                return True
            if reachable(endpoints[provider]):
                return True
            if provider == "openai_compatible_local":
                from src.service_manager._local_llm_servers import resolve_llama_cpp_runtime

                # A managed runtime is intentionally stopped when idle.
                # Its canonical artifact/ownership preflight, not an open
                # listening socket, establishes whether it can be started.
                runtime = resolve_llama_cpp_runtime(config, model=model)
                return bool(runtime.get("managed") and runtime.get("auto_start")
                            and runtime.get("state") == "ready" and not runtime.get("error"))
            return False
        except Exception:
            logger.debug("Local model availability check failed", exc_info=True)
            return False

    if not isinstance(selected_route, dict):
        return None
    provider, model = selected_route.get("provider"), selected_route.get("model")
    if provider not in endpoints or not isinstance(model, str) or not model:
        return None
    return (provider, model) if available(provider, model) else None


def detected_local_model_routes(config: Any) -> list[tuple[str, str]]:
    """Enumerate prepared managed profiles without launching inference."""
    from src.llm.basalt_profile import basalt_model_options
    from src.llm.openai_compatible_local_profiles import freetoken_model_profiles, llama_cpp_model_profiles, strata_model_profiles
    from src.services.llm_model_catalog import _launchable_llama_cpp_models

    profiles = basalt_model_options() + llama_cpp_model_profiles() + strata_model_profiles() + freetoken_model_profiles()
    try:
        models = _launchable_llama_cpp_models(config, profiles)
    except Exception:
        logger.warning("Managed local inventory could not be enumerated", exc_info=True)
        return []
    return [("openai_compatible_local", str(item["id"])) for item in models if item.get("id")]


def specialty_local_state(config: Any, route: Any) -> tuple[bool, str]:
    """専用チームのローカルモデルの利用可否と説明を返す。起動はしない。"""
    if route is None:
        if detected_local_route(config) is not None:
            return True, "設定済みの接続先に接続できます。"
        return False, "ローカルのモデルの接続先に接続できません。"

    from src.llm.openai_compatible_local_profiles import freetoken_model_profile, llama_cpp_model_profile, strata_model_profile

    model = route.get("model", "") if isinstance(route, dict) else ""
    provider = route.get("provider") if isinstance(route, dict) else None
    profile = strata_model_profile(model) or llama_cpp_model_profile(model) or freetoken_model_profile(model)
    label = (profile or {}).get("label", model)
    if detected_local_route(config, route) is not None:
        return True, f"{label} に接続できます。"
    if (provider == "openai_compatible_local" and llama_cpp_model_profile(model) is not None
            and setting(config, "openai_compatible_local.llama_cpp.auto_start", True) is True
            and setting(config, "openai_compatible_local.llama_cpp.model_path")
            and model in (setting(config, "openai_compatible_local.model"),
                          setting(config, "openai_compatible_local.llama_cpp.model_alias"))):
        return True, f"{label} は停止中です。使うときに自動で起動します（起動に数分かかります）。"
    return False, f"{label} の接続先に接続できません。"


# edition:personal begin personal-ai
def _gemini_web_state(config: Any) -> tuple[bool | None, str, str]:
    """Read the model/mode receipts directly; browser refresh remains asynchronous."""
    from .gemini_web_owner import gemini_web_owner_bound
    from src.services.gemini_web_transport import gemini_web_any_ready, readiness_blocker, readiness_probe_pending
    task_ready = gemini_web_any_ready(config, workspace=True)
    chat_ready = gemini_web_any_ready(config)
    detail = "Gemini Web: Chat " + ("利用可能" if chat_ready else "未確認") + " / Task " + (
        "利用可能" if task_ready else "未確認")
    if chat_ready or task_ready:
        return True, "detected", detail
    if not gemini_web_owner_bound(config):
        return None, "not_configured", detail + "（専用プロファイルの利用者が未確認です）"
    blocker = readiness_blocker()
    if blocker == "authentication":
        return None, "unavailable", detail + "（Google へのログインが必要です）"
    if blocker == "rate_limited":
        return None, "unavailable", detail + "（Google の新規接続制限中です。再確認待ち）"
    return None, "unknown", detail + ("（再確認中）" if readiness_probe_pending() else "（再確認を予約済み）")
# edition:personal end personal-ai


def _probe_providers(config: Any, registry: Any = None) -> list[dict[str, Any]]:
    """Perform I/O only in a background worker; never call from a request."""
    from .routing import _executor_available
    from .executors.context import ExecutorContext
    from .executors.registry import build_default_registry

    registry_missing = registry is None
    if registry_missing:
        registry = build_default_registry(ExecutorContext(config=config))
    output = []
    paused = paused_harnesses(config)
    for ident in ALL_EXECUTORS:
        api = ident in API_ENV or ident in provider_extensions.PROVIDERS
        detail = ""
        if ident in paused:
            output.append({"id": ident, "label": LABELS[ident], "available": False,
                           "status": "paused", "status_label": "無効", "detail": "", "api": api})
            continue
        if ident in provider_extensions.PROVIDERS:
            reason = provider_extensions.unavailable_reason(config, ident)
            present = reason is None
            status, detail = (("configured", "接続確認済み（無料枠向け）") if present else
                              ("not_configured", _EXTENSION_REASON_TEXT.get(reason, "未設定")))
        elif ident == "opencode_free":
            from src.llm.cli_backends.opencode_free import available
            present = available(config)
            status, detail = ("configured", "Official OpenCode CLI / free models") if present else ("not_configured", "Official OpenCode CLI unavailable")
        elif ident == "mistral_vibe":
            from src.llm.cli_backends.mistral_vibe import available
            present = available(config)
            status, detail = ("configured", "Vibe account enabled") if present else ("not_configured", "Vibe sign-in and PAYG OFF confirmation required")
        elif ident == "mistral":
            from src.llm.mistral_subscription import available
            present = available(config)
            status, detail = ("configured", "Included API enabled") if present else ("not_configured", "Mistral included API not enabled")
        elif ident == "opencode-go":
            from src.llm.opencode_go import available
            present = available(config)
            status, detail = ("configured", "Go subscription configured") if present else ("not_configured", "Go key required")
        elif ident in API_ENV:
            present = bool(setting(config, ident + "_api_key", "") or os.getenv(API_ENV[ident]) or (ident == "gemini" and os.getenv("GOOGLE_API_KEY")))
            status, detail = ("configured", "API キーを検出") if present else ("not_configured", "API キーが未設定")
        # edition:personal begin personal-ai
        elif ident == "gemini_web":
            present, status, detail = _gemini_web_state(config)
        # edition:personal end personal-ai
        # edition:personal begin personal-ai
        elif ident == "claude_duet":
            from src.services.claude_duet_transport import ready
            present = ready(config)
            status, detail = (("configured", "Claude Duet の専用チャネルと特典枠をEdgeで確認済み") if present else
                              ("unavailable", "Edgeの登録、Duetの専用チャネル、利用可能な特典枠を確認してください。"))
        # edition:personal end personal-ai
        elif ident == "sakana_code":
            from src.services.sakana_code_budget import sakana_code_ready
            present = sakana_code_ready(config)
            status, detail = (("configured", "Sakana Code の付与枠を確認済み") if present else
                              ("not_configured", "Sakana Code の接続と利用可能な付与枠の確認が必要です。"))
        # edition:personal begin personal-ai
        elif ident == "sakana_web":
            from src.services.sakana_web_transport import sakana_web_ready
            present = sakana_web_ready(config)
            status, detail = (("configured", "Sakana Chat の接続確認済み") if present else
                              ("not_configured", "専用プロファイルへのログインと接続確認が必要です。"))
        # edition:personal end personal-ai
        # edition:personal begin personal-ai
        elif ident == "cue":
            from src.services.cue_transport import cue_ready
            present = cue_ready(config)
            status, detail = ("configured", "Cue API configured") if present else ("not_configured", "Cue API key and task ID required")
        elif ident == "pickle":
            from src.services.pickle_transport import pickle_ready
            present = pickle_ready(config)
            status, detail = ("configured", "Private Pickle Sheets queue verified") if present else ("not_configured", "Private Sheets connection and acceptance test required")
        elif ident == "gpt_dots":
            present, status, detail = gpt_dots_readiness(config)
        # edition:personal end personal-ai
        # edition:personal begin personal-ai
        elif ident == "grok_bot":
            if "grok_bot" in registry.ids():
                present, status, detail = grok_bot_readiness(config)
            else:
                present, status, detail = False, "not_configured", "Grok Bot の実行手段がありません。"
        # edition:personal end personal-ai
        elif ident == "pool":
            present = False
            # edition:personal begin free-team
            from src.services.model_selection import _registered_free_team
            present = _registered_free_team(config, "gemini-free")
            # edition:personal end free-team
            status, detail = ("configured" if present else "not_configured"), ""
        elif ident == "local_llm":
            local_route = detected_local_route(config)
            from .model_ledger import local_harness_visible
            local_models = detected_local_model_routes(config) if local_harness_visible(config) else []
            present = local_route is not None or bool(local_models)
            status, detail = (("detected", f"{BASALT_PACKS.get(DEFAULT_PACK, {}).get('label', 'ローカルモデル')}に接続可能（モデル状態は未確認）") if local_route
                              else ("detected", "別の準備済みローカルモデルを利用できます") if present
                              else ("unavailable", "選んだモデルの接続先に接続できません"))
        # edition:personal begin personal-ai
        elif ident == "muse" and registry_missing:
            # The default registry without a session factory cannot construct
            # the real adapter; lack of one here says nothing about runtime.
            present, status, detail = None, "unknown", "実行環境の確認待ち"
        # edition:personal end personal-ai
        else:
            try:
                present = _executor_available(registry.get(ident), config)
            except (KeyError, LookupError):
                present = False
            status, detail = ("detected", "サインイン状態は未確認") if present else ("not_configured", "実行手段が見つかりません")
        if ident == "codex" and present:
            from src.services.llm_model_catalog import codex_astra_63_efforts
            efforts = codex_astra_63_efforts()
            if efforts:
                detail = "Astra の対応強度 " + " / ".join(efforts)
            else:
                # The executable can exist before this account has any confirmed models.
                status, detail = "unavailable", "Astra の対応強度を確認できません。"
                present = False
        row = {"id": ident, "label": LABELS[ident], "available": present, "status": status, "detail": detail, "api": api}
        if ident in provider_extensions.PROVIDERS and not present:
            row["status_label"] = detail
        if ident in provider_extensions.PROVIDERS and not present:
            row["status_label"] = detail
        elif ident in API_ENV and not present:
            row["status_label"] = "キーなし"
        elif status == "sign_in_required":
            row.update(status="unavailable", status_label="未ログイン")
        if ident == "local_llm":
            if local_route:
                row["_local_route"] = local_route
            row["_local_model_routes"] = local_models
            specialty = setting(config, "agent_jobs.specialty_teams", {}) or {}
            team = specialty.get(special_routes.current().team, {}) if isinstance(specialty, dict) else {}
            route = team.get("local_route") if isinstance(team, dict) else None
            available, specialty_detail = specialty_local_state(config, route)
            row["_specialty_local_available"] = available
            row["_specialty_local_detail"] = specialty_detail
        output.append(row)
    return output


_PROVIDER_TTL = 60.0
_provider_lock = threading.Lock()
_provider_cache: OrderedDict[int, dict[str, Any]] = OrderedDict()
_quota_refresh_context: dict[int, tuple[Any, Any, asyncio.AbstractEventLoop]] = {}
_resolution_snapshot: ContextVar[tuple[Any, list[dict[str, Any]]] | None] = ContextVar("agent_provider_snapshot", default=None)


def _provider_fingerprint(config: Any) -> str:
    # Only an irreversible digest is retained; credentials never enter the
    # cache result, logs or API response. Accessing Config here is memory-only.
    # edition:personal begin personal-ai
    from src.services.pickle_transport import pickle_connection_stamp
    # edition:personal end personal-ai
    personal_keys: tuple[str, ...] = ()
    # edition:personal begin personal-ai
    personal_keys = ("claude_duet", "gemini_web", "sakana_web", "grok_bot_chat", "gpt_dots", "remote_targets.muse")
    # edition:personal end personal-ai
    keys = (*personal_keys, "sakana_code", "cue", "pickle", "manus_api_key", "ollama", "sglang",
            "openai_compatible_local", "sglang_base_url", "agent_jobs.specialty_teams", "agent_jobs.disabled_models",
            "aoidots.control_plane.paused_harnesses", *[f"{key}_api_key" for key in API_ENV],
            # edition:personal begin free-team
            *_FREE_CLOUD_FINGERPRINT_KEYS,
            # edition:personal end free-team
            )
    values = [setting(config, key) for key in keys]
    # edition:personal begin personal-ai
    values.append(pickle_connection_stamp())
    # edition:personal end personal-ai
    values.extend(os.environ.get(key, "") for key in (
        *API_ENV.values(),
        "GOOGLE_API_KEY", "GEMINI_FREE_API_KEY",
        # edition:personal begin personal-ai
        "GPT_DOTS_SLACK_USER_TOKEN",
        # edition:personal end personal-ai
        "MANUS_API_KEY",
        "CUE_TASK_ID",
        "PICKLE_GOOGLE_CLIENT_ID",
        "PATH",
        # edition:personal begin free-team
        *_FREE_CLOUD_FINGERPRINT_ENV,
        # edition:personal end free-team
    ))
    return hashlib.sha256(json.dumps(values, default=str, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _unknown_providers() -> list[dict[str, Any]]:
    return [{"id": ident, "label": LABELS[ident], "available": None,
             "status": "unknown", "detail": "確認中", "api": ident in API_ENV or ident in provider_extensions.PROVIDERS}
            for ident in ALL_EXECUTORS]


def _refresh_providers(key: int, config: Any, registry: Any, fingerprint: str, expected: dict[str, Any]) -> None:
    # edition:personal begin personal-ai
    try:
        if "gpt_dots" not in paused_harnesses(config):
            _refresh_gpt_dots(config)
    except Exception:
        logger.debug("GPT dots readiness refresh failed", exc_info=True)
    # edition:personal end personal-ai
    try:
        rows = _probe_providers(config, registry)
    except Exception:
        # An unavailable probe is not permission to reuse results from an
        # earlier account/configuration, and is retried on the next TTL.
        rows = _unknown_providers()
    with _provider_lock:
        context = _quota_refresh_context.get(key)
    if context is not None and context[0] is config and not context[2].is_closed():
        from .quota_status import refresh
        try:
            future = asyncio.run_coroutine_threadsafe(add_usage(rows, context[1]), context[2])
            future.result(timeout=30)
            future = asyncio.run_coroutine_threadsafe(refresh(config, context[1]), context[2])
            # Keep provider_refresh_pending true until both snapshots are ready.
            future.result(timeout=30)
        except Exception:
            # Shutdown or a failed observation must not block provider detection.
            pass
    with _provider_lock:
        record = _provider_cache.get(key)
        if record is expected and record["config"] is config and record["fingerprint"] == fingerprint:
            record.update(rows=rows, checked=time.monotonic(), refreshing=False)


# edition:personal begin personal-ai
def _apply_muse_sign_in_state(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from datetime import datetime
    from src.services.muse_sign_in_service import state
    value = state()
    status = value.get("status")
    for row in rows:
        if row.get("id") != "muse" or row.get("status") == "paused":
            continue
        if status == "sign_in_required":
            row.update(available=False, status="unavailable", status_label="未ログイン", detail="サインインが切れています。『Muse にサインイン』を押してください。")
        elif status == "signing_in":
            row.update(available=False, status="unavailable", status_label="ログイン中", detail="サインインの完了を待っています。")
        elif status == "ok":
            try:
                checked = datetime.fromisoformat(value["checked_at"].replace("Z", "+00:00")).astimezone()
                detail = f"サインイン済み（{checked:%m/%d %H:%M} に確認）"
            except (KeyError, ValueError, TypeError, AttributeError):
                detail = "サインイン済み"
            row.update(available=True, status="detected", detail=detail)
    return rows
# edition:personal end personal-ai


def detect_providers(config: Any, registry: Any = None, *, force: bool = False) -> list[dict[str, Any]]:
    """Return the latest snapshot immediately and schedule a bounded refresh.

    On first use or after a setting/credential change, ``available=None`` and
    ``status=unknown`` explicitly distinguish a cold cache from unavailability.
    Never synchronously initialise CLI backends, inspect processes or sockets.
    """
    current = _resolution_snapshot.get()
    if not force and current is not None and current[0] is config:
        snapshot = copy.deepcopy(current[1])
        # edition:personal begin personal-ai
        snapshot = _apply_muse_sign_in_state(snapshot)
        # edition:personal end personal-ai
        return snapshot
    key, fingerprint, now = id(config), _provider_fingerprint(config), time.monotonic()
    with _provider_lock:
        record = _provider_cache.get(key)
        if (record is None or record["config"] is not config or record["fingerprint"] != fingerprint
                or (registry is not None and record["registry"] is None)):
            record = {"config": config, "fingerprint": fingerprint, "rows": _unknown_providers(),
                      "checked": 0.0, "refreshing": False, "registry": registry}
            _provider_cache[key] = record
        _provider_cache.move_to_end(key)
        while len(_provider_cache) > 32:
            _provider_cache.popitem(last=False)
        if not record["refreshing"] and (force or not record["checked"] or now - record["checked"] >= _PROVIDER_TTL):
            record["refreshing"] = True
            worker = threading.Thread(target=_refresh_providers, args=(key, config, record["registry"], fingerprint, record),
                                      name="agent-provider-detection", daemon=True)
            record["worker"] = worker
            worker.start()
        rows = copy.deepcopy(record["rows"])
    # The browser's four readiness receipts have their own freshness policy.
    # Do not let the slow, general provider/usage refresh hide a recovered
    # Gemini connection (or advertise a receipt that was just invalidated).
    # edition:personal begin personal-ai
    for row in rows:
        if row["id"] == "gemini_web" and "gemini_web" not in paused_harnesses(config):
            present, status, detail = _gemini_web_state(config)
            row.update(available=present, status=status, detail=detail)
            from src.services.gemini_web_transport import readiness_blocker
            if status == "unavailable" and readiness_blocker() == "authentication":
                row["status_label"] = "未ログイン"
    # edition:personal end personal-ai
    # edition:personal begin personal-ai
    rows = _apply_muse_sign_in_state(rows)
    # edition:personal end personal-ai
    return rows


@contextmanager
def provider_snapshot(config: Any, registry: Any = None, *, rows: list[dict[str, Any]] | None = None):
    """Use one immutable detector view throughout a single route resolution."""
    current = _resolution_snapshot.get()
    if current is not None and current[0] is config:
        yield
        return
    rows = rows if rows is not None else detect_providers(config, registry)
    token = _resolution_snapshot.set((config, rows))
    try:
        yield
    finally:
        _resolution_snapshot.reset(token)


def register_quota_refresh(config: Any, manager: Any, loop: asyncio.AbstractEventLoop) -> None:
    """Bind quota refresh to the server loop; the detector worker schedules it."""
    with _provider_lock:
        _quota_refresh_context[id(config)] = (config, manager, loop)


def stop_provider_detection(config: Any) -> None:
    """Discard the snapshot and boundedly join this server's worker at shutdown."""
    with _provider_lock:
        _quota_refresh_context.pop(id(config), None)
        record = _provider_cache.pop(id(config), None)
        worker = record.get("worker") if record and record.get("config") is config else None
    if worker is not None and worker is not threading.current_thread():
        worker.join(timeout=5)


def pending_route_observations(config: Any, registry: Any, rows: list[dict[str, Any]], *, local_only: bool) -> list[str]:
    """Return only unresolved observations for providers this installation could assign."""
    from .harness_routes import executor_id_for_provider

    configured = set(ALL_EXECUTORS) - paused_harnesses(config)
    if local_only:
        configured &= {"local_llm"}
    registered = set(registry.ids())
    return [row["id"] for row in rows
            if row.get("available") is None and row.get("status", "unknown") == "unknown" and row["id"] in configured
            and (row["id"] in registered or (row.get("api") and executor_id_for_provider(row["id"]) in registered))]


def provider_refresh_pending(config: Any) -> bool:
    with _provider_lock:
        record = _provider_cache.get(id(config))
        return bool(record and record.get("config") is config and record.get("refreshing"))


def cached_local_route(config: Any, registry: Any = None) -> tuple[str, str] | None:
    """Read the last probed local model without connecting from the caller."""
    row = next((row for row in detect_providers(config, registry) if row["id"] == "local_llm"), {})
    value = row.get("_local_route")
    return tuple(value) if isinstance(value, (list, tuple)) and len(value) == 2 else None


def cached_local_model_routes(config: Any, registry: Any = None) -> set[tuple[str, str]]:
    row = next((row for row in detect_providers(config, registry) if row["id"] == "local_llm"), {})
    return {tuple(value) for value in row.get("_local_model_routes", ())
            if isinstance(value, (list, tuple)) and len(value) == 2}


async def add_usage(providers: list[dict[str, Any]], manager: Any, *, session: Any = None, exclude_run_id: Any = None) -> None:
    """Attach seven-day Job Attempt counts; unknown history stays explicitly unknown."""
    from datetime import datetime, timedelta
    from sqlalchemy import select
    from src.memory.models.agent_runs import AgentRun
    from .team_composition import route_id

    if manager is None and session is None:
        return
    query = (select(AgentRun.executor_id, AgentRun.route_json, AgentRun.status,
                    AgentRun.failure_class, AgentRun.started_at, AgentRun.error)
             .where(AgentRun.job_id.is_not(None), AgentRun.started_at >= datetime.utcnow() - timedelta(days=7))
             .order_by(AgentRun.started_at.desc()))
    latest_query = None
    # edition:personal begin personal-ai
    latest_query = (select(AgentRun.executor_id, AgentRun.route_json, AgentRun.status,
                           AgentRun.failure_class, AgentRun.started_at, AgentRun.error)
                    .where(AgentRun.job_id.is_not(None), AgentRun.executor_id == "muse")
                    .order_by(AgentRun.started_at.desc()).limit(1))
    # edition:personal end personal-ai
    if exclude_run_id is not None:
        query = query.where(AgentRun.id != exclude_run_id)
        if latest_query is not None:
            latest_query = latest_query.where(AgentRun.id != exclude_run_id)
    try:
        if session is not None:
            rows = (await session.execute(query)).all()
            latest_rows = (await session.execute(latest_query)).all() if latest_query is not None else []
        else:
            async with await manager.get_session() as owned_session:
                rows = (await owned_session.execute(query)).all()
                latest_rows = (await owned_session.execute(latest_query)).all() if latest_query is not None else []
    except Exception:
        return
    by_id = {item["id"]: item for item in providers}
    for item in providers:
        item.update(success_7d=0, failure_7d=0, last_failure=None)
    # edition:personal begin personal-ai
    from src.services.muse_sign_in_service import state, mark_sign_in_required
    sign_in_status = state().get("status")
    for executor, route, status, failure, started, error in latest_rows:
        if route_id(str(executor or ""), (route or {}).get("provider") if isinstance(route, dict) else None) != "muse":
            continue
        if sign_in_status == "unknown" and status == "failed" and (error == "remote_authentication_failed" or failure == "authentication"):
            mark_sign_in_required()
            sign_in_status = "sign_in_required"
        break
    # edition:personal end personal-ai
    for executor, route, status, failure, started, error in rows:
        ident = route_id(str(executor or ""), (route or {}).get("provider") if isinstance(route, dict) else None)
        item = by_id.get(ident)
        if item is None:
            continue
        if status == "succeeded":
            item["success_7d"] += 1
        elif status == "failed":
            item["failure_7d"] += 1
            if item["last_failure"] is None:
                item["last_failure"] = {"class": failure, "at": started.isoformat() if started else None}
    # edition:personal begin personal-ai
    _apply_muse_sign_in_state(providers)
    # edition:personal end personal-ai
