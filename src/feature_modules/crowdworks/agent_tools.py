"""CrowdWorks 担当の道具の登録(個人版だけ)。"""
from __future__ import annotations

from ...llm import runtime_tool_registry
from ...tools.registry import ToolRegistry


def register_crowdworks_agent_tools(registry: ToolRegistry) -> bool:
    """Expose the dedicated CrowdWorks read/proposal tool surface."""

    try:
        from ...tools.crowdworks_agent import CROWDWORKS_AGENT_TOOL_DEFINITIONS
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "CrowdWorks Agent tools could not be loaded",
            exc_info=True,
        )
        return False

    read_names = {
        "crowdworks_candidates",
        "crowdworks_profile",
        # Writes only this scan run's internal assessment record.
        "crowdworks_record_assessment",
    }
    registered = False
    for tool_def in CROWDWORKS_AGENT_TOOL_DEFINITIONS:
        is_read = tool_def.name in read_names
        registered = (
            runtime_tool_registry._register_tool_definition(
                registry,
                tool_def,
                owner="crowdworks_agent",
                # Not a workspace mutation: these touch the CrowdWorks site and
                # Operations records, never a Project workspace lease.
                side_effect="none" if is_read else "external",
                risk="low" if is_read else "medium",
                requires_approval=False,
                supports_parallel=is_read,
            )
            or registered
        )
    return registered
