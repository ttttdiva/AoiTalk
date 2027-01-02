"""Discover CrowdWorks contracts that need monitoring."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from ...memory.models.operations import EngagementOpportunity, ExternalAction
from .crowdworks_agent_scan import CrowdWorksAgentScanJobSource
from .crowdworks_contract_monitor import FAILURE_PAUSE, contract_monitor_paused


MONITOR_INTERVAL_MINUTES = 2


def _connection_paused(connection: Any, now: datetime) -> bool:
    metadata = connection.metadata_json or {}
    state = metadata.get("crowdworks_scan_state") if isinstance(metadata, dict) else None
    failures = state.get("unit_failures") if isinstance(state, dict) else None
    monitor = failures.get("contract_monitor") if isinstance(failures, dict) else None
    return (isinstance(monitor, dict) and monitor.get("stopped") is True
            and str(monitor.get("last_failed_at") or "") > (now - FAILURE_PAUSE).isoformat())


@dataclass(frozen=True)
class ContractMonitorCandidate:
    source_id: str
    source_revision: str
    project_id: str | None
    assigned_agent_id: str
    metadata: dict[str, Any]


class CrowdWorksContractMonitorJobSource:
    """Discover monitor Jobs for active policy bindings."""

    def __init__(self, *, policy_service: Any, agent_scan_source: CrowdWorksAgentScanJobSource):
        self.policies = policy_service
        self.binding_source = agent_scan_source

    async def _has_target(self, session: Any, connection_id: Any, now: datetime) -> bool:
        submitted = select(ExternalAction.id).where(
            ExternalAction.opportunity_id == EngagementOpportunity.id,
            ExternalAction.action_type == "engagement.submit_application",
            ExternalAction.status == "succeeded",
        ).exists()
        target = await session.scalar(
            select(EngagementOpportunity.id).where(
                EngagementOpportunity.connection_id == connection_id,
                EngagementOpportunity.status.in_(("open", "escrow_pending")),
                submitted,
                ~contract_monitor_paused(now),
            ).limit(1)
        )
        return target is not None

    async def discover(self, session: Any, *, now: datetime | None = None) -> list[ContractMonitorCandidate]:
        now = now or datetime.now(timezone.utc)
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        scan_candidates = await self.binding_source.discover(session, now=utc_now)
        results: list[ContractMonitorCandidate] = []
        for scan in scan_candidates:
            binding = await self.binding_source.selected_policy_binding(
                session, policy_id=scan.metadata["policy_id"],
            )
            if binding is None or _connection_paused(binding.connection, utc_now):
                continue
            if not await self._has_target(session, binding.connection.id, utc_now):
                continue
            bucket = int(utc_now.timestamp()) // (MONITOR_INTERVAL_MINUTES * 60)
            pin = f"{binding.revision.content_hash}:{binding.agent_revision.id}:{bucket}"
            connection_id = str(binding.connection.id)
            project_id = str(binding.connection.project_id) if binding.connection.project_id else None
            results.append(ContractMonitorCandidate(
                source_id=connection_id,
                source_revision="scan:" + hashlib.sha256(pin.encode("utf-8")).hexdigest(),
                project_id=project_id,
                assigned_agent_id=str(binding.policy.agent_id),
                metadata={"policy_id": str(binding.policy.id),
                          "policy_revision_id": str(binding.revision.id),
                          "policy_content_hash": str(binding.revision.content_hash),
                          "agent_revision_id": str(binding.agent_revision.id),
                          "interval_minutes": MONITOR_INTERVAL_MINUTES,
                          "connection_id": connection_id,
                          "owner_user_id": str(binding.connection.owner_user_id),
                          "project_id": project_id},
            ))
        return results
