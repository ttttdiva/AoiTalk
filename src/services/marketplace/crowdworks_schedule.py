"""CrowdWorks の案件検索・契約確認・受注制作を、時期が来たら始める。

検索と契約確認は自動化の定期実行、受注の制作はカンバンのカード（``crowdworks_fulfillment_card``）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from .crowdworks_automation import MONITOR_PROCEDURE, PROCEDURE, enqueue_scan, execute_monitor, execute_scan
from .crowdworks_fulfillment_card import start

logger = logging.getLogger(__name__)


class CrowdWorksSchedule:
    interval_seconds = 30.0

    def __init__(self, session_factory: Any, runtime: Any, *, scan: Any, monitor: Any, fulfillment: Any):
        self.session_factory, self.runtime = session_factory, runtime
        self.scan_source, self.monitor_source, self.fulfillment_source = scan, monitor, fulfillment

        async def scan_now(active, ctx, spec, context):
            return await execute_scan(active, ctx, spec, context, source=scan)

        async def monitor_now(active, ctx, spec, context):
            return await execute_monitor(active, ctx, spec, context, source=scan)
        runtime.register_procedure(PROCEDURE, scan_now)
        runtime.register_procedure(MONITOR_PROCEDURE, monitor_now)

    async def tick(self) -> None:
        session = await self.session_factory()
        try:
            for name, step in (("contract monitor", self._monitor), ("fulfillment", self._fulfillment), ("scan", self._scan)):
                try:
                    await step(session)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await session.rollback()
                    logger.warning("CrowdWorks %s discovery failed", name, exc_info=True)
        finally:
            await session.close()

    async def _enqueue(self, session: Any, candidates: Any, *, monitor: bool) -> None:
        for candidate in candidates:
            try:
                await enqueue_scan(session, candidate, monitor=monitor)
                await session.commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                await session.rollback()
                logger.warning("CrowdWorks %s could not be queued", "contract monitor" if monitor else "scan", exc_info=True)

    async def _monitor(self, session: Any) -> None:
        await self._enqueue(session, await self.monitor_source.discover(session), monitor=True)

    async def _scan(self, session: Any) -> None:
        await self._enqueue(session, await self.scan_source.discover(session), monitor=False)

    async def _fulfillment(self, session: Any) -> None:
        board = self.runtime.board()
        if board is None:
            return
        cursor, visited = None, set()
        while True:
            candidates = await self.fulfillment_source.discover(session, **({"after": cursor} if cursor else {}))
            # Discovery binds a Project to an accepted application; a card refers to it.
            await session.commit()
            for candidate in candidates:
                if candidate.source_id in visited:
                    continue
                visited.add(candidate.source_id)
                try:
                    await start(board, session, candidate, policy_service=self.fulfillment_source.policy_service)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await session.rollback()
                    logger.warning("CrowdWorks fulfillment could not be put on the kanban", exc_info=True)
            last = candidates[-1] if candidates else None
            if len(candidates) < 200 or last.discovery_updated_at is None or not last.discovery_id:
                return
            following = (last.discovery_updated_at, UUID(last.discovery_id))
            if following == cursor:
                return
            cursor = following


def build_crowdworks_schedule(db_manager: Any, *, config: Any, runtime: Any) -> CrowdWorksSchedule:
    from ..agent_action_policy_service import AgentActionPolicyService
    from .crowdworks_agent_scan import CrowdWorksAgentScanJobSource
    from .crowdworks_contract_monitor_runtime import CrowdWorksContractMonitorJobSource
    from .crowdworks_fulfillment import CrowdWorksFulfillmentJobSource

    policies = AgentActionPolicyService(db_manager, config=config)
    scan = CrowdWorksAgentScanJobSource(policy_service=policies)
    return CrowdWorksSchedule(
        db_manager.get_session, runtime, scan=scan,
        monitor=CrowdWorksContractMonitorJobSource(policy_service=policies, agent_scan_source=scan),
        fulfillment=CrowdWorksFulfillmentJobSource(db_manager=db_manager, config=config, policy_service=policies))
