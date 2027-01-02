"""CrowdWorks の登録(個人版だけ)。"""
from __future__ import annotations

from .. import FeatureModule

#: CrowdWorks 担当の道具。実行は external_action_propose の権限で、``crowdworks`` の tool id は
#: 版が見られる範囲だけを絞る。
TOOL_NAMES = frozenset({
    "crowdworks_list_jobs",
    "crowdworks_candidates",
    "crowdworks_read_job",
    "crowdworks_profile",
    "crowdworks_record_assessment",
    "crowdworks_submit_proposal",
})


#: 案件(応募先)の道具の読み取りと変更。実装は ``engagement_tools``。
ENGAGEMENT_READ_TOOL_NAMES = frozenset({"operations_get_opportunity"})
ENGAGEMENT_MUTATION_TOOL_NAMES = frozenset({
    "operations_create_opportunity",
    "operations_record_evaluation",
    "operations_create_application_draft",
})


class CrowdWorksFeature(FeatureModule):
    tool_names = {
        "external_action_propose": TOOL_NAMES,
        "operations_read": ENGAGEMENT_READ_TOOL_NAMES,
        "operations_mutation": ENGAGEMENT_MUTATION_TOOL_NAMES,
        # 外部 LLM から呼ぶときに本人の確認を求める道具。
        "confirm_mutation": ENGAGEMENT_MUTATION_TOOL_NAMES,
    }

    def tool_definitions(self, group: str) -> tuple:
        if group != "operations":
            return ()
        from .engagement_tools import ENGAGEMENT_TOOL_DEFINITIONS

        return ENGAGEMENT_TOOL_DEFINITIONS

    def operations_kernels(self) -> tuple:
        from .operations_kernel import CrowdWorksKernel

        return (CrowdWorksKernel,)

    def register_api(self, server) -> None:
        from ...api.agent_action_registration import register_agent_action_routes
        from ...api.router_helpers import cookie_auth_dependency

        register_agent_action_routes(server, cookie_auth_dependency(server._enforce_cookie_auth))

    def register_operations_routes(self, router, **context) -> None:
        from .operations_api import register_operations_routes

        register_operations_routes(router, **context)

    def notification_suppressed(self, notification) -> bool:
        from .notifications import _is_suppressed_crowdworks_legacy_notification

        return _is_suppressed_crowdworks_legacy_notification(notification)

    def register_tools(self, registry) -> None:
        from .agent_tools import register_crowdworks_agent_tools

        register_crowdworks_agent_tools(registry)

    def revision_tool_groups(self) -> dict:
        return {"crowdworks": TOOL_NAMES}

    def external_action_subjects(self) -> dict:
        return {"crowdworks_submit_proposal": ("応募", "契約")}

    def request_gate(self, **context):
        from .request_policy import request_gate

        return request_gate(**context)

    def schedules(self, db_manager, *, config, runtime) -> dict:
        from ...services.marketplace.crowdworks_schedule import build_crowdworks_schedule

        return {"crowdworks": build_crowdworks_schedule(db_manager, config=config, runtime=runtime)}

    def card_runners(self) -> dict:
        from ...services.marketplace.crowdworks_fulfillment_card import SOURCE, run

        return {SOURCE: run}

    def off_roster_agent_slugs(self) -> frozenset[str]:
        # These agents belong to marketplace fulfilment.
        return frozenset({"crowdworks-web-developer", "crowdworks-app-developer"})

    def agent_capabilities(self) -> dict:
        return {"crowdworks": {
            "id": "crowdworks",
            "family": "crowdworks",
            "access": "write",
            "native": False,
            "description": "CrowdWorks の一覧・詳細の読取と、承認待ちの応募案の作成",
        }}

    def external_login_sites(self) -> tuple[str, ...]:
        return ("CrowdWorks",)

    def restrict_generation_route(self, config, route):
        from ...services.marketplace.crowdworks_automation import scan_route

        return scan_route(config, route)

    async def system_automations(self, server, manager, owner) -> list:
        from .automations import system_automations

        return await system_automations(server, manager, owner)

    def procedure_limits(self, procedure):
        if procedure != "crowdworks_scan":
            return None
        from ...services.marketplace.crowdworks_automation import SCAN_HARD_SECONDS, SCAN_LEASE_SECONDS

        return SCAN_HARD_SECONDS, SCAN_LEASE_SECONDS


FEATURE = CrowdWorksFeature()
