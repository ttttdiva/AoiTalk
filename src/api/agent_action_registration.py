"""応募条件と CrowdWorks の案件の API を登録する。"""

from __future__ import annotations

from src.api.operations import Depends
from starlette.exceptions import HTTPException

from ..features import Features


def _agent_runtime_enabled():
    # Evaluate before any database dependency so a disabled deployment exposes
    # a consistent 404 even when agent storage is unavailable.
    if not Features.autonomous_agent_runtime():
        raise HTTPException(status_code=404, detail="agent_runtime_disabled")


def register_agent_action_routes(server, require_auth):
    from .agent_action_policy_routes import create_agent_action_policy_router
    from .crowdworks_marketplace_routes import create_crowdworks_marketplace_router

    deps = dict(get_db_manager=lambda: server._db_manager,
                get_user_from_request=server._get_user_info_from_request,
                require_auth_dependency=require_auth)
    for router in (create_agent_action_policy_router(**deps, config=server.config),
                   create_crowdworks_marketplace_router(**deps, config=server.config)):
        server.app.include_router(router, dependencies=[Depends(_agent_runtime_enabled)])
