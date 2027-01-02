"""Apply the team's executor and spending choices at Chat route selection."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Mapping

if TYPE_CHECKING:
    from src.jobs.model_ledger import DisabledBy


def _chat_route_block(config: Any, route: Mapping[str, Any]) -> DisabledBy | Literal["paid_not_allowed"] | None:
    from src.jobs.executors.registry import executor_id_for_provider
    from src.jobs.model_ledger import route_disabled_by
    from src.jobs.team_composition import api_route_allowed, setting

    provider = str(route.get("provider") or "").strip().casefold()
    executor = "pool" if route.get("kind") == "pool" else executor_id_for_provider(provider)
    disabled_by = route_disabled_by(config, executor, provider, route.get("model"))
    if disabled_by:
        return disabled_by
    if executor != "api_llm":
        return None
    if setting(config, "agent_jobs.provider_billing") is None and route.get("billing") != "paid":
        return None
    policy = setting(config, "agent_jobs.provider_billing", {}) or {}
    if not isinstance(policy, Mapping) or not api_route_allowed(config, route, policy):
        return "paid_not_allowed"
    return None


def chat_route_permitted(config: Any, route: Mapping[str, Any]) -> bool:
    return _chat_route_block(config, route) is None


def chat_route_rejection(config: Any, route: Mapping[str, Any]) -> str | None:
    """Execution error codes carried in a saved session's routing snapshot."""
    reason = _chat_route_block(config, route)
    if reason == "provider":
        return "disabled"
    return "model_disabled" if reason == "model" else reason


def chat_route_rejection_message(config: Any, route: Mapping[str, Any]) -> str | None:
    reason = _chat_route_block(config, route)
    if not reason:
        return None
    from src.jobs.model_ledger import disabled_message
    from src.llm.generation_error import provider_label_for_id
    from .settings_route_billing import paid_refusal

    provider = str(route["provider"])
    label = provider_label_for_id(provider) or provider
    detail = paid_refusal(provider) if reason == "paid_not_allowed" else disabled_message(reason) + "。"
    return f"{label} · {route['model']} は、いまの設定では会話に使えません。{detail}"


def takes_tools(route: Mapping[str, Any]) -> bool:
    """Whether a chat on this route can use AoiTalk's tools. A CLI without its own session there cannot."""
    # edition:personal begin free-team
    from src.services.aoidots_external import LEADS
    from src.jobs.executors.registry import executor_id_for_provider

    provider = str(route.get("provider") or "").strip().casefold()
    if provider.endswith("-cli"):
        return executor_id_for_provider(provider) in LEADS
    # edition:personal end free-team
    return True


def automatic(candidates: list[Any], *, chosen: bool = False) -> list[Any]:
    """The candidates that may answer without being picked. What the owner picked stays first; the last ones stay."""
    first = candidates[:1] if chosen else []
    return [*first, *([item for item in candidates[len(first):] if takes_tools(item)]
                      or ([] if first else candidates))]
