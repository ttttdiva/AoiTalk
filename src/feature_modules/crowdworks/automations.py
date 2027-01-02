"""定期の案件確認を、自動化の一覧に出す。"""
from __future__ import annotations

import inspect
from uuid import NAMESPACE_URL, uuid5

from ...services.automation_platform.schemas import AutomationView, ScheduleTrigger


async def system_automations(server, manager, owner) -> list:
    """The owner's scan binding, validated by the existing scan source."""
    source = getattr((getattr(server, "_schedules", None) or {}).get("crowdworks"), "scan_source", None)
    if source is None or manager is None:
        return []
    from ...services.marketplace.crowdworks_agent_scan import scan_interval_minutes

    session = manager.get_session()
    if inspect.isawaitable(session):
        session = await session
    try:
        binding = await source.selected_policy_binding(session, owner_user_id=owner)
        if binding is None:
            return []
        key = f"crowdworks:scan:{binding.policy.id}"
        return [AutomationView(
            id=uuid5(NAMESPACE_URL, "aoitalk:system:" + key),
            system_key=key,
            name="CrowdWorks 案件巡回",
            goal="設定済みの方針と接続で案件を巡回します。",
            enabled=True,
            trigger=ScheduleTrigger(kind="schedule", mode="interval", interval_minutes=scan_interval_minutes(binding.revision)),
            management_url="/operations?tab=connections",
        )]
    finally:
        await session.close()
