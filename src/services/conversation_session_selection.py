"""Conversation session model-route selection helpers."""

from __future__ import annotations

import copy
import logging
from typing import Any

from ..llm.deployment_resolver import resolve_llm_deployment
from .model_roles_service import resolve_execution_main_route

logger = logging.getLogger(__name__)


class SessionRouteStampError(Exception):
    """Raised when a client-provided new-session route cannot be persisted."""


_CONTEXT_KEY = "chat_llm_settings"


def _normalize_main_route_fragment(raw: Any) -> dict[str, str]:
    raw = raw if isinstance(raw, dict) else {}
    result = {
        "provider": str(raw.get("provider") or "").strip().lower(),
        "model": str(raw.get("model") or "").strip(),
        "effort": str(raw.get("effort") or raw.get("reasoning_effort") or "").strip(),
    }
    # A saved local selection is kept verbatim. If its weights are not
    # installed it simply does not appear in chat; settings shows the
    # not-installed state instead of silently rewriting it to another model.
    if raw.get("billing") == "paid":
        result["billing"] = "paid"
    return result


async def stamp_new_session_main_route(
    repo: Any,
    session: Any,
    user_id: str,
    client_main_route: Any = None,
    *,
    config: Any = None,
) -> Any:
    """Persist only a route explicitly selected by the client."""
    if client_main_route is None:
        return session
    route_to_stamp = _normalize_main_route_fragment(client_main_route)
    try:
        validate_session_llm_settings({"main_route": route_to_stamp}, context={}, config=config)
    except ValueError as exc:
        raise SessionRouteStampError(str(exc)) from exc

    try:
        stamped_context = merge_session_llm_settings(
            getattr(session, "context", None),
            {"main_route": route_to_stamp},
        )
        stamped = await repo.update_session(
            str(session.id),
            touch_activity=False,
            context=stamped_context,
        )
        if not stamped:
            raise SessionRouteStampError(
                "Failed to persist displayed LLM route on new session"
            )
        session.context = stamped_context
        return session
    except SessionRouteStampError:
        raise
    except Exception as exc:
        raise SessionRouteStampError(
            "Failed to persist displayed LLM route on new session"
        ) from exc


def session_main_route_override_for_binding(
    settings: dict[str, Any],
) -> dict[str, str] | None:
    main_route = settings.get("main_route")
    if _has_explicit_session_route(main_route):
        return _normalize_main_route_fragment(main_route)
    return None


def default_session_llm_settings() -> dict[str, Any]:
    return {
        "main_route": _normalize_main_route_fragment({}),
    }


def _existing_context(context: Any) -> dict[str, Any]:
    return copy.deepcopy(context) if isinstance(context, dict) else {}


def _has_explicit_session_route(main_route: Any) -> bool:
    route = _normalize_main_route_fragment(main_route if isinstance(main_route, dict) else {})
    return bool(route["provider"] and route["model"] and route["provider"] != "routing-profile")


def normalize_session_llm_settings(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    route = _normalize_main_route_fragment(raw.get("main_route"))
    # A legacy pool is not an explicit model. Never dispatch it or return it
    # as the current selection, even if the conversation predates the picker.
    if route["provider"] == "routing-profile":
        return default_session_llm_settings()
    return {"main_route": route}


def read_session_llm_settings(context: Any) -> dict[str, Any]:
    root = _existing_context(context)
    stored = root.get(_CONTEXT_KEY)
    if not isinstance(stored, dict):
        return default_session_llm_settings()
    return normalize_session_llm_settings(stored)


def merge_session_llm_settings(context: Any, patch: Any) -> dict[str, Any]:
    root = _existing_context(context)
    current = read_session_llm_settings(root)
    patch = patch if isinstance(patch, dict) else {}
    merged = copy.deepcopy(current)
    if "main_route" in patch:
        current_route = merged.get("main_route") if isinstance(merged.get("main_route"), dict) else {}
        route_patch = patch.get("main_route") if isinstance(patch.get("main_route"), dict) else {}
        # A different route must explicitly opt into paid billing.
        if "billing" not in route_patch and any(
            key in route_patch and route_patch[key] != current_route.get(key)
            for key in ("provider", "model")
        ):
            current_route = {k: v for k, v in current_route.items() if k != "billing"}
        merged["main_route"] = _normalize_main_route_fragment(
            {**current_route, **route_patch},
        )
    root[_CONTEXT_KEY] = normalize_session_llm_settings(merged)
    return root


def validate_session_llm_settings(
    patch: dict[str, Any],
    *,
    context: Any,
    config: Any,
) -> tuple[dict[str, Any], list[str]]:
    patch = patch if isinstance(patch, dict) else {}
    if set(patch) != {"main_route"} or not isinstance(patch.get("main_route"), dict) or not patch["main_route"]:
        raise ValueError("チャットで使うモデルを選んでください。")
    raw_route = patch["main_route"]
    if raw_route.get("billing") is not None:
        if raw_route.get("billing") not in (None, "", "free", "paid"):
            raise ValueError("billing は paid または未設定で指定してください")
        previous = read_session_llm_settings(context).get("main_route") or {}
        provider = str(raw_route.get("provider", previous.get("provider")) or "").strip().lower()
        if provider not in {"openai", "openrouter"}:
            raise ValueError("billing は OpenAI または OpenRouter の経路にのみ指定できます")
    candidate_context = merge_session_llm_settings(context, patch)
    settings = read_session_llm_settings(candidate_context)
    warnings: list[str] = []
    main_route = (
        settings.get("main_route") if isinstance(settings.get("main_route"), dict) else {}
    )
    provider = str(main_route.get("provider") or "").strip().lower()
    model = str(main_route.get("model") or "").strip()
    if not _has_explicit_session_route(main_route):
        raise ValueError("チャットで使うモデルを選んでください。")
    deployment = resolve_llm_deployment(config)
    if deployment is not None and deployment.fixed and (
        provider != deployment.effective_provider or model != deployment.effective_model
    ):
        raise ValueError("この環境では使用するモデルが固定されています。")
    if main_route.get("billing") == "paid":
        if provider not in {"openai", "openrouter"}:
            raise ValueError("billing は OpenAI または OpenRouter の経路にのみ指定できます")
        from .agent_identity_service import validate_paid_routes
        validate_paid_routes(config, {"kind": "llm", **main_route}, read_session_llm_settings(context).get("main_route"))
    stored_route = read_session_llm_settings(context).get("main_route") or {}
    # Re-saving the route the session already has (an effort change) is not a
    # new choice; only a change of provider / model / billing is checked.
    route_changed = any(
        str(stored_route.get(key) or "").strip().lower() != str(main_route.get(key) or "").strip().lower()
        for key in ("provider", "model", "billing")
    )
    if config is not None and route_changed:
        from .team_chat_policy import chat_route_rejection_message

        reason = chat_route_rejection_message(config, {
            "kind": "llm", "provider": provider, "model": model,
            **({"billing": "paid"} if main_route.get("billing") == "paid" else {}),
        })
        if reason:
            raise ValueError(reason)
    if provider == "openai_compatible_local":
        from .llm_model_catalog import reasoning_effort_default_for_model
        from src.llm.openai_compatible_local_profiles import (
            llama_cpp_reasoning_effort_metadata,
        )

        effort = str(main_route.get("effort") or "").strip().lower()
        # A model switch that does not name an effort must not carry the
        # previous model's effort into a model that cannot accept it
        # (for example LFM ``always`` -> Qwen).  Only that inherited value
        # falls back to the new model's default; an explicitly requested
        # invalid effort is still rejected below.
        route_patch = patch.get("main_route") if isinstance(patch.get("main_route"), dict) else {}
        previous_route = read_session_llm_settings(context).get("main_route") or {}
        effort_inherited = bool(effort) and not (
            "effort" in route_patch or "reasoning_effort" in route_patch
        ) and (
            str(previous_route.get("provider") or "").strip().lower() != provider
            or str(previous_route.get("model") or "").strip() != model
        )
        effort_metadata = llama_cpp_reasoning_effort_metadata(model)
        if effort_metadata:
            if effort_inherited and effort not in effort_metadata["options"]:
                effort = ""
                settings["main_route"]["effort"] = ""
            if not effort:
                # Session route defaults are materialized in the session
                # projection only; global config remains untouched.
                effort = str(
                    reasoning_effort_default_for_model(provider, model) or ""
                ).strip()
                if effort:
                    settings["main_route"]["effort"] = effort
                    settings["main_route"]["reasoning_effort"] = effort
            elif effort not in effort_metadata["options"]:
                warnings.append(
                    f"Invalid reasoning effort for {provider}/{model}: {effort}"
                )
        else:
            from src.llm.openai_compatible_local_profiles import (
                managed_local_runtime_for_model,
            )
            from src.llm.provider_mode_adapters import FAST_THINKING_MODE_OPTIONS

            if managed_local_runtime_for_model(config, model) == "strata":
                if effort_inherited and effort not in FAST_THINKING_MODE_OPTIONS:
                    effort = ""
                    settings["main_route"]["effort"] = ""
                if effort and effort not in FAST_THINKING_MODE_OPTIONS:
                    warnings.append(
                        f"Invalid reasoning effort for {provider}/{model}: {effort}"
                    )
                elif effort:
                    settings["main_route"]["effort"] = effort
                    settings["main_route"]["reasoning_effort"] = effort
        # Persist the session route, but surface a canonical managed
        # runtime diagnostic immediately.  The turn builder repeats this
        # preflight against its request-scoped target config and refuses
        # to start generation when the warning is not actionable yet.
        try:
            from src.service_manager import resolve_llama_cpp_runtime

            resolved = resolve_llama_cpp_runtime(config, model=model)
            runtime_error = str(resolved.get("error") or "").strip()
            if runtime_error:
                warnings.append(runtime_error)
        except Exception as exc:
            logger.debug("Session llama.cpp runtime preflight skipped: %s", exc)
    return settings, warnings


def resolve_session_effective_main_route(
    config: Any, settings: dict[str, Any],
) -> dict[str, Any] | None:
    from .session_llm_runtime_context import (
        bind_session_main_route_override,
        reset_session_main_route_override,
    )

    override = session_main_route_override_for_binding(settings)
    if override is None:
        deployment = resolve_llm_deployment(config)
        if deployment is None or not deployment.fixed:
            return None
    token = bind_session_main_route_override(override)
    try:
        return resolve_execution_main_route(config)
    finally:
        reset_session_main_route_override(token)


def session_llm_settings_envelope(context: Any, config: Any) -> dict[str, Any]:
    settings = read_session_llm_settings(context)
    route = resolve_session_effective_main_route(config, settings)
    return {
        "settings": settings,
        "effective_main": None if route is None else {
            "provider": route["provider"],
            "model": route["model"],
            "effort": route.get("effort") or route.get("reasoning_effort"),
            **({"billing": "paid"} if route.get("billing") == "paid" else {}),
        },
    }


__all__ = [
    "SessionRouteStampError",
    "default_session_llm_settings",
    "merge_session_llm_settings",
    "read_session_llm_settings",
    "resolve_session_effective_main_route",
    "session_llm_settings_envelope",
    "session_main_route_override_for_binding",
    "stamp_new_session_main_route",
    "validate_session_llm_settings",
]
