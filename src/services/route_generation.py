"""Agent の役割で決まった経路を指定して、1 回だけ文章を生成する。"""
from __future__ import annotations

from typing import Any, Callable

from .agent_model_routing import AgentModelRoute
from .ephemeral_llm import (
    EphemeralGenerationStopped,
    agent_work_generation_timeout,
    generate_ephemeral_text_with_llm_client,
)
from .session_llm_generation import cleanup_ephemeral_llm_client


async def generate_with_route(
    config: Any,
    prompt: str,
    *,
    system_prompt: str,
    route: AgentModelRoute,
    owner_user_id: str,
    project_id: Any,
    propagate_errors: bool = False,
    max_output_tokens: int | None = None,
    max_requests: int | None = None,
    track_request_count: bool = False,
    image: Any = None,
    report: Callable[[dict[str, Any]], None] = lambda value: None,
) -> str:
    """Generate with an explicit Agent route; never the global Base Model.

    ``report`` receives the route provenance and the generation outcome.
    """
    from ..llm.manager import create_llm_client_for_target
    from ..llm.route_billing import apply_route_billing

    report({**route.provenance(), "generation": {"status": "failed"}})
    provider_options: dict[str, Any] = {"lightweight_client": True}
    if max_output_tokens is not None:
        provider_options["max_output_tokens"] = max(1, int(max_output_tokens))
    if route.pool_id:
        provider_options["pool_id"] = route.pool_id
    if image is not None:
        provider_options.update(enable_tools=False, ephemeral_session_client=True)
    client = create_llm_client_for_target(
        apply_route_billing(config, {
            "provider": route.provider, "model": route.model, "billing": getattr(route, "billing", None),
            **({"campaign": route.campaign} if getattr(route, "campaign", None) is not None else {}),
        }),
        provider=route.provider,
        model=route.model,
        effort=route.effort or "",
        provider_options=provider_options,
    )
    # This client belongs to one call, so concurrent WorkItems never share
    # mutable attribution. The owner/project come from the authorized
    # workflow; the coordinator's task-local Run context stays intact.
    client.session_user_id = str(owner_user_id)
    client.current_project_id = str(project_id) if project_id is not None else None
    client.character_name = route.agent_id or ""
    client._capture_ephemeral_usage_for_caller = True
    client._captured_ephemeral_usage = None
    generation: dict[str, Any] = {"status": "failed"}
    try:
        value = await generate_ephemeral_text_with_llm_client(
            client,
            prompt,
            system_prompt=system_prompt,
            timeout_seconds=agent_work_generation_timeout(config),
            provenance=generation,
            max_requests=max_requests,
            track_request_count=track_request_count,
            raise_on_error=propagate_errors,
            image=image,
        )
        if generation.get("status") in {"timed_out", "cancelled"}:
            raise EphemeralGenerationStopped(generation["status"])
        return str(value or "")
    finally:
        usage = getattr(client, "_captured_ephemeral_usage", None)
        if isinstance(usage, dict):
            generation.update(usage)
        else:
            generation.update({
                "usage_present": False,
                "usage_input_units": None,
                "usage_output_units": None,
                "usage_total_units": None,
                "usage_total_source": None,
            })
        report({**route.provenance(), "generation": generation})
        await cleanup_ephemeral_llm_client(client)
