"""Minimal fail-closed HiAPI text completion helper for auxiliary tasks (title / summary)."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime
import logging
from typing import Any

import httpx

from .hiapi_transport import HiAPITransport
# Caller could not load project_metadata (PROJECT_PRIVACY_UNRESOLVED): HiAPI aux must stay off.
from .project_privacy import PROJECT_PRIVACY_UNRESOLVED, resolve_session_project_metadata
from .route_billing import _get, apply_route_billing
from ..services import hiapi_campaign
from ..services.outbound_privacy_service import (
    ExternalProviderBlocked,
    LOCAL_PROVIDER_IDS,
    current_effective_privacy_mode,
    effective_privacy_mode,
    get_privacy_policy_context,
    provider_classification,
)
from ..services.turn_context import get_turn_context

logger = logging.getLogger(__name__)

_PRIVACY_RANK = {"direct": 0, "protected": 1, "local_only": 2}

HIAPI_AUX_LEDGER_ID = "hiapi_flash"
HIAPI_AUX_USE = "aux"
HIAPI_AUX_MODEL = "deepseek-v4.1-flash"
HIAPI_AUX_CAMPAIGN = "hiapi-bf2026"
HIAPI_AUX_DEFAULT_BASE_URL = "https://api.hiapi.ai/v1"

_LOCAL_LLM_PROVIDERS = frozenset(
    {"ollama", "sglang", "openai_compatible_local", "local_llm", "local"}
    | {item.replace("-", "_") for item in LOCAL_PROVIDER_IDS}
)
_LOCAL_CLIENT_CLASS_NAMES = frozenset(
    {"OllamaClient", "SGLangClient", "OpenAICompatibleLocalClient"}
)


def _normalize_provider(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def _is_local_provider(
    provider: Any,
    *,
    base_url: str | None = None,
    trusted_local_hosts: tuple[str, ...] = (),
) -> bool:
    normalized = _normalize_provider(provider)
    if not normalized:
        return False
    if normalized in _LOCAL_LLM_PROVIDERS:
        return True
    if base_url:
        return (
            provider_classification(
                str(provider),
                base_url=base_url,
                trusted_local_hosts=trusted_local_hosts,
            )
            == "local"
        )
    return False


def _is_unresolved_project_metadata(value: Any) -> bool:
    if value is PROJECT_PRIVACY_UNRESOLVED:
        return True
    return isinstance(value, Mapping) and value.get("_hiapi_aux_unresolved") is True


def _metadata_mode(value: Any) -> str | None:
    if not isinstance(value, Mapping):
        return None
    mode = str(value.get("privacy_mode") or "").strip().lower()
    if mode in _PRIVACY_RANK:
        return mode
    return None


def _config_legacy_blocks_aux(config: Any) -> bool:
    """Block unless legacy privacy_mode / privacy.mode / local_only are direct."""

    legacy_mode = str(
        _get(config, "privacy_mode", "") or _get(config, "privacy.mode", "") or ""
    ).strip().lower()
    if legacy_mode and legacy_mode != "direct":
        return True
    return _get(config, "local_only", False) is True


def _context_mapping_dict(value: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        return dict(value)
    except Exception:
        return {}


def _session_sources_block_aux(sources: list[Any]) -> bool:
    """True when any gathered session mapping forbids external HiAPI.

    Privacy mode is not collapsed to one mapping first. A local route can sit
    on a mapping that has no privacy_mode, beside another mapping that is direct.
    """

    from ..services.conversation_session_selection import (
        read_session_llm_settings,
        session_main_route_override_for_binding,
    )

    for item in sources:
        if not isinstance(item, Mapping):
            continue
        mode = _metadata_mode(item)
        if mode in {"protected", "local_only"}:
            return True
        if item.get("local_only") is True:
            return True
        settings = read_session_llm_settings(_context_mapping_dict(item))
        route = session_main_route_override_for_binding(settings)
        if not isinstance(route, dict):
            continue
        base_url = route.get("base_url")
        if _is_local_provider(
            route.get("provider"),
            base_url=base_url if isinstance(base_url, str) else None,
        ):
            return True
    return False


def _strictest_metadata(candidates: list[Any]) -> Any:
    """Keep the strictest privacy_mode among the mappings that are present."""

    mappings = [item for item in candidates if isinstance(item, Mapping)]
    if not mappings:
        return None
    best_mode = None
    best_rank = -1
    for item in mappings:
        mode = _metadata_mode(item)
        if mode is None:
            continue
        rank = _PRIVACY_RANK[mode]
        if rank > best_rank:
            best_rank = rank
            best_mode = mode
    if best_mode is None:
        return mappings[0]
    for item in mappings:
        if _metadata_mode(item) == best_mode:
            return item
    return {"privacy_mode": best_mode}


def _gateway_mode(gateway: Any) -> str | None:
    if gateway is None:
        return None
    mode = getattr(gateway, "mode", None)
    if mode is None:
        mode = getattr(getattr(gateway, "settings", None), "mode", None)
    if mode is None:
        return ""
    return str(mode).strip().lower()


def _client_gateway_blocks_aux(llm_client: Any) -> bool:
    """Block when a client gateway exists and its mode is not confirmed direct."""

    if llm_client is None:
        return False
    gateways = [getattr(llm_client, "_privacy_gateway", None)]
    runner = getattr(llm_client, "_turn_runner", None)
    if runner is not None:
        gateways.append(getattr(runner, "privacy_gateway", None))
    for gateway in gateways:
        if gateway is None:
            continue
        if _gateway_mode(gateway) != "direct":
            return True
    return False


def hiapi_aux_payload_within_gate(
    config: Any,
    *,
    system: str | None,
    user: str,
    max_tokens: int,
) -> bool:
    """Return False when the campaign gate's own estimate would reject the body."""

    if config is None or not isinstance(user, str) or type(max_tokens) is not int or max_tokens <= 0:
        return False
    messages: list[dict[str, str]] = []
    if system is not None and str(system).strip():
        messages.append({"role": "system", "content": str(system)})
    messages.append({"role": "user", "content": user})
    payload = {
        "model": HIAPI_AUX_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    try:
        request = httpx.Request(
            "POST",
            f"{HIAPI_AUX_DEFAULT_BASE_URL.rstrip('/')}/chat/completions",
            json=payload,
        )
        estimate = hiapi_campaign._estimate(request)
        settings = hiapi_campaign._settings(config)
    except Exception:
        return False
    daily = settings.daily_limit
    total = settings.total_limit
    if type(daily) is not int or type(total) is not int or daily <= 0 or total <= 0:
        return False
    return estimate <= daily and estimate <= total


def is_local_only_aux_context(
    config: Any,
    *,
    llm_client: Any = None,
    session: Any = None,
    session_context: Any = None,
    project_metadata: Any = None,
) -> bool:
    """Return True when privacy policy or active/configured local LLM forbids external HiAPI."""
    ctx = get_privacy_policy_context()
    session_sources: list[Any] = []
    if session_context is not None:
        session_sources.append(session_context)
    if session is not None:
        session_sources.append(getattr(session, "context", None))
    if llm_client is not None:
        session_sources.append(getattr(llm_client, "_privacy_session_context", None))
    session_sources.append(ctx.session_context)
    eff_session = _strictest_metadata(session_sources)

    project_sources: list[Any] = [project_metadata]
    if llm_client is not None:
        project_sources.append(getattr(llm_client, "_privacy_project_metadata", None))
    project_sources.append(ctx.project_metadata)
    if any(_is_unresolved_project_metadata(item) for item in project_sources):
        return True
    eff_project = _strictest_metadata(project_sources)

    try:
        if current_effective_privacy_mode(config) != "direct":
            return True
        if (
            effective_privacy_mode(
                config,
                session_context=eff_session if isinstance(eff_session, Mapping) else None,
                project_metadata=eff_project if isinstance(eff_project, Mapping) else None,
            )
            != "direct"
        ):
            return True
    except Exception:
        logger.debug("HiAPI aux privacy mode could not be resolved", exc_info=True)
        return True
    if _config_legacy_blocks_aux(config):
        return True
    if _client_gateway_blocks_aux(llm_client):
        return True

    client_provider = None
    if llm_client is not None:
        if getattr(llm_client, "_managed_local_runtime", None):
            return True
        if type(llm_client).__name__ in _LOCAL_CLIENT_CLASS_NAMES:
            return True
        client_provider = getattr(llm_client, "provider_label", None) or getattr(llm_client, "provider", None)
        client_base_url = getattr(llm_client, "base_url", None)
        if _is_local_provider(client_provider, base_url=client_base_url):
            return True

    if _session_sources_block_aux(session_sources):
        return True

    if not client_provider:
        configured_provider = _get(config, "llm_provider", "")
        if _is_local_provider(configured_provider):
            return True

    return False


def resolve_aux_owner_user_id(
    *,
    owner_user_id: str | None = None,
    session: Any = None,
    llm_client: Any = None,
) -> str | None:
    """Resolve the owner user id for model_priority lookup without trusting unauthenticated hints."""
    for candidate in (
        owner_user_id,
        getattr(session, "user_id", None),
        getattr(get_turn_context(), "user_id", None),
        getattr(llm_client, "session_user_id", None),
    ):
        text = str(candidate or "").strip()
        if text:
            return text
    return None


async def should_use_hiapi_aux(
    config: Any,
    *,
    owner_user_id: str | None = None,
    db_session: Any = None,
    llm_client: Any = None,
    session: Any = None,
    session_context: Any = None,
    project_metadata: Any = None,
    now: datetime | None = None,
) -> bool:
    """Return True iff owner has an active prefer rule for (hiapi_flash, aux) and the campaign is usable."""
    if config is None:
        return False
    resolved_project = project_metadata
    if _is_unresolved_project_metadata(project_metadata):
        return False
    project_id = getattr(session, "project_id", None) if session is not None else None
    # A mapping means the caller already resolved this session's project privacy.
    if project_id not in (None, "") and not isinstance(project_metadata, Mapping):
        try:
            loaded, ok = await resolve_session_project_metadata(session)
        except Exception:
            logger.debug("HiAPI aux project privacy lookup failed", exc_info=True)
            return False
        if not ok:
            return False
        resolved_project = _strictest_metadata(
            [item for item in (project_metadata, loaded) if item is not None]
        )
    if is_local_only_aux_context(
        config,
        llm_client=llm_client,
        session=session,
        session_context=session_context,
        project_metadata=resolved_project,
    ):
        return False

    current_time = now or hiapi_campaign.utcnow()
    if not hiapi_campaign.campaign_available(config, now=current_time):
        return False

    from ..jobs import model_ledger, model_priority, quota_status

    ledger_rows = {row.id: row for row in model_ledger.ledger(config)}
    hiapi_row = ledger_rows.get(HIAPI_AUX_LEDGER_ID)
    if hiapi_row is None or not model_ledger.route_enabled(
            config, hiapi_row.executor, hiapi_row.route["provider"], hiapi_row.model_id):
        return False

    owner = resolve_aux_owner_user_id(
        owner_user_id=owner_user_id,
        session=session,
        llm_client=llm_client,
    )
    if not owner:
        return False

    statuses = quota_status.cached()
    if db_session is not None:
        rules = await model_priority.load_active_rules_safe(
            db_session, owner, statuses=statuses, now=current_time
        )
    else:
        from ..memory.database import get_db_session

        try:
            async with await get_db_session() as opened_session:
                rules = await model_priority.load_active_rules_safe(
                    opened_session, owner, statuses=statuses, now=current_time
                )
        except Exception:
            logger.debug("Could not load model priorities for aux", exc_info=True)
            return False

    priority_map = model_priority.active_priority_map(rules, statuses, current_time)
    return priority_map.get((HIAPI_AUX_LEDGER_ID, HIAPI_AUX_USE)) == "prefer"


async def hiapi_text_complete(
    config: Any,
    *,
    system: str | None = None,
    user: str,
    max_tokens: int,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None = None,
    privacy_direct_confirmed: bool = False,
    session_context: Any = None,
    project_metadata: Any = None,
) -> str:
    """Execute one non-streaming tool-free completion through HiAPITransport -> guarded_request."""
    if config is None:
        raise ValueError("config is required for HiAPI completion")
    if type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError("max_tokens must be a positive integer")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("timeout must be positive")
    if not isinstance(user, str) or not user.strip():
        raise ValueError("user prompt must be non-empty")
    if privacy_direct_confirmed is not True or _is_unresolved_project_metadata(project_metadata):
        raise ExternalProviderBlocked(
            "HiAPI aux requires a confirmed direct privacy mode"
        )
    try:
        inherited = get_privacy_policy_context()
        session_sources: list[Any] = []
        if isinstance(session_context, Mapping):
            session_sources.append(session_context)
        if isinstance(inherited.session_context, Mapping):
            session_sources.append(inherited.session_context)
        project_sources: list[Any] = []
        if isinstance(project_metadata, Mapping):
            project_sources.append(project_metadata)
        if isinstance(inherited.project_metadata, Mapping):
            project_sources.append(inherited.project_metadata)
        if any(_is_unresolved_project_metadata(item) for item in project_sources):
            raise ExternalProviderBlocked(
                "HiAPI aux project privacy could not be confirmed"
            )
        mode = effective_privacy_mode(
            config,
            session_context=_strictest_metadata(session_sources) if session_sources else None,
            project_metadata=_strictest_metadata(project_sources) if project_sources else None,
        )
        current_mode = current_effective_privacy_mode(config)
    except ExternalProviderBlocked:
        raise
    except Exception as exc:
        raise ExternalProviderBlocked(
            "HiAPI aux privacy mode could not be confirmed"
        ) from exc
    if (
        mode != "direct"
        or current_mode != "direct"
        or _config_legacy_blocks_aux(config)
        or _session_sources_block_aux(session_sources)
    ):
        raise ExternalProviderBlocked(
            "external provider 'hiapi' is blocked because privacy mode is not direct"
        )

    billed_config = apply_route_billing(
        config,
        {
            "provider": "hiapi",
            "model": HIAPI_AUX_MODEL,
            "billing": "free",
            "campaign": HIAPI_AUX_CAMPAIGN,
        },
    )
    api_key = str(_get(billed_config, "hiapi_api_key", "") or "").strip()
    base_url = str(
        _get(billed_config, "hiapi_base_url", "")
        or _get(billed_config, "hiapi.base_url", "")
        or HIAPI_AUX_DEFAULT_BASE_URL
    ).strip()
    endpoint = f"{base_url.rstrip('/')}/chat/completions"

    messages: list[dict[str, str]] = []
    if system is not None and str(system).strip():
        messages.append({"role": "system", "content": str(system)})
    messages.append({"role": "user", "content": user})

    payload = {
        "model": HIAPI_AUX_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {api_key}"}

    hiapi_transport = HiAPITransport(billed_config, transport=transport)
    timeout_val = float(timeout)
    client_timeout = httpx.Timeout(timeout_val, connect=min(5.0, timeout_val))

    async with httpx.AsyncClient(
        transport=hiapi_transport,
        follow_redirects=False,
        timeout=client_timeout,
    ) as client:
        response = await asyncio.wait_for(
            client.post(endpoint, headers=headers, json=payload),
            timeout=timeout_val,
        )

    response.raise_for_status()
    data = response.json()
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ValueError("HiAPI returned an empty response")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("HiAPI returned an empty response")
    return content.strip()
