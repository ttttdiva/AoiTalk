from __future__ import annotations

from typing import Any

from src.jobs.model_ledger import is_neon_high_pool_route
from src.llm.gemini_free_models import BY_POOL, quota_peers
from src.jobs.types import AttemptInput, ExecutorCapabilities, RouteEntry
from .api_llm import ApiLLMExecutor


class PoolExecutor(ApiLLMExecutor):
    id = "pool"

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities:
        # The pinned API route draws from a dedicated wallet; the generic
        # Free Team pool may still have other credentials after it is spent.
        quota_scope = "gemini-promo" if is_neon_high_pool_route(route) else str(route.pool or "coordinator")
        if spec := BY_POOL.get(route.pool):
            # A frozen fallback plan must also skip known siblings of a 429.
            quota_scope = "gemini-free:" + min(quota_peers(spec.id))
        return ExecutorCapabilities("native", False, False, True, True,
                                    quota_scope, "free", True, scoped_parallel_read=True,
                                    scoped_workspace_write=True)

    def _create_client(self, attempt: AttemptInput) -> Any:
        # edition:personal begin free-team
        from src.llm.free_team_client import FreeTeamRoutingClient
        # edition:personal end free-team
        from src.llm.manager import TargetConfig
        # edition:personal begin free-team
        from src.services.free_team_service import FREE_TEAM_POOL_KEY, FreeTeamUnavailableError
        # edition:personal end free-team
        pool_id = attempt.route.pool or "coordinator"
        if is_neon_high_pool_route(attempt.route):
            # Historical frozen route: fall back, never resurrect a retired wallet.
            raise FreeTeamUnavailableError("gemini_neon_high_route_unavailable")
        overrides = {
            "llm_provider": "routing-profile", "llm_model": "free-team",
            FREE_TEAM_POOL_KEY: pool_id,
            "runtime.lightweight_ephemeral_client": True,
            "free_team.propagate_errors": True,
            "runtime.free_team_job_allow_gemini_promo": False,
        }
        config = TargetConfig(self.context.config, overrides)
        return FreeTeamRoutingClient(config)
