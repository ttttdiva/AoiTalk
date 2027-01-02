"""契約確認ができなかったことの通知と、続けて失敗した回数の記録。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID


async def notify_precondition(session: Any, connection_id: UUID, code: str, detail: str | None, count: int = 0) -> None:
    from ...memory.models.operations import ExternalConnection
    from .crowdworks_scan_notifications import CrowdWorksScanNotifications, ScanNotificationResult

    connection = await session.get(ExternalConnection, connection_id, populate_existing=True)
    if connection is None:
        return
    service = CrowdWorksScanNotifications()
    if not await service._begin_scan_notification_attempt(session, connection=connection, reason_code=code):
        return
    sent = await service._persist_scan_notification(session, connection=connection, reason_code=code,
        count=count, unit_kind="contract_monitor", detail_code=detail)
    await service._record_scan_notification_outcome(session, connection=connection,
        result=ScanNotificationResult(), reason_code=code, sent=sent, update_last_scan=False)


async def record_failure(session: Any, connection_id: UUID, target_id: str | None, error: Exception) -> None:
    from ...memory.models.operations import ExternalConnection, EngagementOpportunity
    from .crowdworks_diagnostics import _safe_scan_exception_diagnostics

    await session.rollback()
    connection = await session.get(ExternalConnection, connection_id, populate_existing=True)
    if connection is None:
        return
    try:
        target = await session.get(EngagementOpportunity, UUID(str(target_id)), populate_existing=True) if target_id else None
    except ValueError:
        target = None
    if target is not None and target.connection_id != connection_id:
        target = None
    metadata = dict(connection.metadata_json or {})
    state = dict(metadata.get("crowdworks_scan_state") or {})
    target_metadata = dict(target.metadata_json or {}) if target is not None else None
    failures = dict((target_metadata.get("crowdworks_unit_failures") if target is not None else state.get("unit_failures")) or {})
    previous = failures.get("contract_monitor")
    previous = previous if isinstance(previous, dict) else {}
    old_count = previous.get("count") if type(previous.get("count")) is int else 0
    old_total = previous.get("total_failure_count") if type(previous.get("total_failure_count")) is int else old_count
    resume_count = previous.get("resume_count") if type(previous.get("resume_count")) is int else 0
    count = min(3, max(0, old_count) + 1)
    diagnostic = _safe_scan_exception_diagnostics(error)
    entry = {"count": count, "stopped": count >= 3, "last_failed_at": datetime.now(timezone.utc).isoformat(),
             "exception_class": diagnostic["exception_class"], "exception_source": diagnostic["exception_source"],
             "sqlstate": diagnostic["sqlstate"], "total_failure_count": min(1000000, max(0, old_total) + 1),
             "resume_count": min(3, max(0, resume_count))}
    if isinstance(previous.get("last_resumed_at"), str):
        entry["last_resumed_at"] = previous["last_resumed_at"]
    if isinstance(error, TimeoutError):
        entry.update(failure_code="unit_timeout", subcode="unit_timeout")
    failures["contract_monitor"] = entry
    if target is not None:
        target_metadata["crowdworks_unit_failures"] = failures
        target.metadata_json = target_metadata
    else:
        state["unit_failures"] = failures
    state["last_unit_failure"] = {"kind": "contract_monitor", "code": "crowdworks_unit_failure_limit_reached" if count >= 3 else "unit_timeout" if isinstance(error, TimeoutError) else "crowdworks_unit_failed", "at": entry["last_failed_at"], **entry}
    metadata["crowdworks_scan_state"] = state
    connection.metadata_json = metadata
    await session.commit()
    if count >= 3:
        await notify_precondition(session, connection_id, "crowdworks_unit_failure_limit_reached", None, count)
