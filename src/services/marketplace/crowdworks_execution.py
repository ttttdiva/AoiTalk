"""Shared CrowdWorks generation and fulfillment execution."""

from __future__ import annotations

import time
from typing import Any, Callable

from ..agent_model_routing import AgentModelRoute, AgentRoutingPins, resolve_agent_role_route
from ..ephemeral_llm import EphemeralGenerationFailure
from ..operations_service import OperationsService
from ..route_generation import generate_with_route
from .crowdworks_application_qa import EVALUATION_BUDGET_FALLBACK_MODEL, _draft_provider_diagnostic


def _crowdworks_budget_fallback_route(
    primary_route: AgentModelRoute,
) -> AgentModelRoute | None:
    if (
        # A model replacement is not an explicit paid route for that model.
        getattr(primary_route, "billing", None) == "paid"
        or getattr(primary_route, "provider", None) != "openai"
        or str(getattr(primary_route, "model", None) or "").strip() not in {"gpt-5.6-sol", "gpt-6.1-sol"}
    ):
        return None
    return AgentModelRoute(
        **{
            **primary_route.__dict__,
            "model": EVALUATION_BUDGET_FALLBACK_MODEL,
            "notes": (*primary_route.notes, "crowdworks_budget_fallback_luna"),
        }
    )


WORKER_KIND_ROLES = {
    "writing": "writer",
    "research": "researcher",
    "data_entry": "data_worker",
    "code": "code_worker",
    "general": "general_worker",
}


class CrowdWorksExecutionService:
    def __init__(self, *, config: Any = None, operations: OperationsService | None = None):
        self.config = config
        self.operations = operations or OperationsService()
        self.last_model_generation: dict[str, Any] = {}
        self.last_unit_context: dict[str, str | None] = {"kind": "none", "opportunity_id": None}
        self.last_llm_unit_timeout_callback: Callable[[str], None] | None = None
        self.last_draft_provider_subcode: str | None = None
        self.last_draft_provider_diagnostic: dict[str, Any] | None = None
        self.last_draft_call_context: dict[str, Any] | None = None
        self.last_qa_route_model: str | None = None
        self.last_qa_route_fallback: str | None = None
        self.last_qa_failure_code_counts: dict[str, int] = {}
        self.last_qa_duration_ms = 0
        self.last_qa_attempt_count = 0
        self.last_qa_attempts_this_tick = 0
        self.last_qa_route_provenance: dict[str, Any] | None = None
        self.last_draft_circuit_open_reason_code: str | None = None
        self.last_generation_route: AgentModelRoute | None = None
        self.last_generation_route_fallback = "none"

    def _phase_route(
        self,
        pins: AgentRoutingPins,
        role: str,
    ) -> AgentModelRoute:
        """Use the exact revision's route, including explicit Main inheritance."""

        return resolve_agent_role_route(self.config, pins, role)

    async def _llm(
        self,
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
    ) -> str:
        """Generate with an explicit Agent route; never the global Base Model."""


        self.last_model_generation = {"generation": {"status": "failed"}}
        if not isinstance(route, AgentModelRoute):
            raise RuntimeError("crowdworks_model_route_missing")
        from .crowdworks_automation import scan_route

        route = scan_route(self.config, route)
        timeout_callback = self.last_llm_unit_timeout_callback
        unit_kind = self.last_unit_context.get("kind")
        if callable(timeout_callback) and unit_kind in {"evaluation", "draft"}:
            timeout_callback(unit_kind)

        def report(value):
            self.last_model_generation = value

        return await generate_with_route(
            self.config, prompt, system_prompt=system_prompt, route=route,
            owner_user_id=owner_user_id, project_id=project_id, propagate_errors=propagate_errors,
            max_output_tokens=max_output_tokens, max_requests=max_requests,
            track_request_count=track_request_count, report=report,
        )

    async def _llm_with_crowdworks_budget_fallback(
        self,
        prompt: str,
        *,
        system_prompt: str,
        route: AgentModelRoute,
        owner_user_id: str,
        project_id: Any,
        max_output_tokens: int | None = None,
    ) -> tuple[str, AgentModelRoute, str]:
        """Retry one pinned OpenAI sol call with luna only for Free Team budget denial."""
        started_at = time.perf_counter()
        self.last_generation_route = route
        self.last_generation_route_fallback = "none"
        self.last_draft_provider_diagnostic = None

        def remember_call_context(
            active_route: AgentModelRoute,
            route_fallback: str,
        ) -> None:
            self.last_draft_call_context = {
                "route": active_route,
                "route_fallback": route_fallback,
                "request_char_count": min(
                    max(0, len(prompt) + len(system_prompt)), 1_000_000
                ),
                "max_output_tokens": max_output_tokens,
                "duration_ms": max(
                    0, round((time.perf_counter() - started_at) * 1000)
                ),
            }

        try:
            try:
                value = await self._llm(
                    prompt,
                    system_prompt=system_prompt,
                    route=route,
                    owner_user_id=owner_user_id,
                    project_id=project_id,
                    propagate_errors=True,
                    max_output_tokens=max_output_tokens,
                )
                remember_call_context(route, "none")
                return value, route, "none"
            except EphemeralGenerationFailure as exc:
                if (
                    exc.category != "provider_unavailable"
                    or exc.code != "free_team_budget_insufficient"
                ):
                    raise
                fallback_route = _crowdworks_budget_fallback_route(route)
                if fallback_route is None:
                    raise
                self.last_generation_route = fallback_route
                self.last_generation_route_fallback = "luna"
                value = await self._llm(
                    prompt,
                    system_prompt=system_prompt,
                    route=fallback_route,
                    owner_user_id=owner_user_id,
                    project_id=project_id,
                    propagate_errors=True,
                    max_output_tokens=max_output_tokens,
                )
                remember_call_context(fallback_route, "luna")
                return value, fallback_route, "luna"
        except Exception as exc:
            active_route = self.last_generation_route or route
            active_fallback = self.last_generation_route_fallback
            remember_call_context(active_route, active_fallback)
            self.last_draft_provider_diagnostic = _draft_provider_diagnostic(
                exc,
                prompt=prompt,
                system_prompt=system_prompt,
                route=active_route,
                route_fallback=active_fallback,
                max_output_tokens=max_output_tokens,
                duration_ms=round((time.perf_counter() - started_at) * 1000),
            )
            raise
