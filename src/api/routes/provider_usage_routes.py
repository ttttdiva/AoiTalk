"""Authenticated usage-limit snapshots."""
import asyncio
from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request

from ..router_helpers import cookie_auth_dependency
from ...services.provider_usage_limits import ProviderUsageLimitsResponse, ProviderUsageService
# edition:personal begin personal-ai
from ...services.claude_duet_quota import DuetWebCreditObservation, record_web_observation
# edition:personal end personal-ai
from ...features import Features


def register_provider_usage_routes(app: Application, server) -> None:
    service = ProviderUsageService(server)
    server._provider_usage_service = service
    from ...jobs.quota_status import set_usage_service
    set_usage_service(service)
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    @app.get("/api/provider-usage/limits", response_model=ProviderUsageLimitsResponse)
    async def limits(_: None = Depends(require_auth)):
        return service.snapshot()

    @app.post("/api/provider-usage/limits/refresh", response_model=ProviderUsageLimitsResponse)
    async def refresh(provider: str | None = None, _: None = Depends(require_auth)):
        try:
            return await service.refresh(provider)
        except ValueError:
            raise HTTPException(status_code=404, detail="Unknown provider") from None

    # edition:personal begin personal-ai
    @app.put("/api/provider-usage/claude-duet/credit", response_model=ProviderUsageLimitsResponse)
    async def put_duet_credit(
        body: DuetWebCreditObservation, request: Request, _: None = Depends(require_auth)
    ):
        from ...services.claude_duet_transport import owner, owner_allowed, target

        if Features.is_enterprise():
            raise HTTPException(status_code=404, detail="Unknown provider")
        if getattr(server, "auth_enabled", True) is not False and not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        user = await server._get_user_info_from_request(request)
        actor = str(user["id"]) if isinstance(user, dict) and user.get("id") else ""
        if not owner_allowed(server.config, actor):
            raise HTTPException(status_code=403, detail="Duet owner mismatch")
        channel = target(server.config)
        if not channel:
            raise HTTPException(status_code=409, detail="Duet channel is not configured")
        if not await asyncio.to_thread(record_web_observation, owner(server.config), channel, body):
            raise HTTPException(status_code=409, detail="Duet observation could not be stored or has expired")
        return await service.refresh("claude_duet")
    # edition:personal end personal-ai
