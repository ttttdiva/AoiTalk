"""CrowdWorks の巡回通知の保存と、古い通知の抑止。"""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...memory.models import ExternalConnection, NotificationDelivery, Project, User
from ...services.marketplace.crowdworks_scan_notifications import (
    CROWDWORKS_NOTIFICATION_DETAIL_CODES,
    CROWDWORKS_NOTIFICATION_UNIT_KINDS,
    CROWDWORKS_PRECONDITION_SKIP_CODES,
    CROWDWORKS_TECHNICAL_FAILURE_CODES,
    build_crowdworks_scan_alert_message,
)
from ...services.task_management import notifications as core

_DEDUPE_RE = re.compile(r"^[a-z0-9][a-z0-9:_-]{0,150}$")


def _is_suppressed_crowdworks_legacy_notification(notification: Any) -> bool:
    payload = core._notification_field(notification, "payload")
    if core._notification_field(notification, "notification_type") != "system_alert" or not isinstance(payload, Mapping):
        return False
    reason = payload.get("reason_code")
    return (
        payload.get("kind") == "crowdworks_scan_alert"
        and isinstance(reason, str)
        and reason in CROWDWORKS_TECHNICAL_FAILURE_CODES
    )


async def persist_crowdworks_scan_notification(
    session: AsyncSession,
    *,
    owner_user_id: UUID,
    connection_id: UUID,
    dedupe_key: str,
    reason_code: str,
    count: int,
    unit_kind: str | None = None,
    scheduled_for: datetime | None = None,
    detail_code: str | None = None,
) -> bool:
    """Persist one safe CrowdWorks scan alert in the owner's durable inbox.

    The referenced connection and active owner are revalidated immediately
    before persistence. The notification is anchored to the owner's oldest
    active project because ``notification_deliveries.project_id`` is required.
    Only fixed reason/detail/unit codes and a bounded count enter the visible
    message or payload; connection and caller dedupe values are used only for
    the database idempotency key.
    """

    try:
        owner_uuid = core._coerce_uuid(owner_user_id, "owner_user_id")
        connection_uuid = core._coerce_uuid(connection_id, "connection_id")
    except core.TaskManagementError:
        return False

    if (
        not isinstance(reason_code, str)
        or reason_code not in CROWDWORKS_PRECONDITION_SKIP_CODES
    ):
        return False
    if type(count) is not int or not 0 <= count <= 1_000_000:
        return False

    if not isinstance(dedupe_key, str):
        return False
    normalized_dedupe = dedupe_key.strip()
    if not _DEDUPE_RE.fullmatch(normalized_dedupe):
        return False
    durable_dedupe_key = f"crowdworks_scan:{connection_uuid}:{normalized_dedupe}"
    if len(durable_dedupe_key) > 255:
        return False

    safe_unit_kind = (
        unit_kind
        if isinstance(unit_kind, str)
        and unit_kind in CROWDWORKS_NOTIFICATION_UNIT_KINDS
        else None
    )
    safe_detail_code = (
        detail_code
        if isinstance(detail_code, str)
        and detail_code in CROWDWORKS_NOTIFICATION_DETAIL_CODES
        else None
    )
    timestamp = scheduled_for or datetime.utcnow()
    if not isinstance(timestamp, datetime):
        return False
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)

    try:
        connection_result = await session.execute(
            select(ExternalConnection.id).where(
                ExternalConnection.id == connection_uuid,
                ExternalConnection.owner_user_id == owner_uuid,
                ExternalConnection.provider_key == "crowdworks",
            )
        )
        if connection_result.scalar_one_or_none() is None:
            core.logger.warning(
                "CrowdWorks notification scope unavailable: "
                "code=crowdworks_notification_scope_unavailable"
            )
            return False

        owner_result = await session.execute(
            select(User.id).where(
                User.id == owner_uuid,
                User.is_active.is_(True),
            )
        )
        if owner_result.scalar_one_or_none() is None:
            core.logger.warning(
                "CrowdWorks notification scope unavailable: "
                "code=crowdworks_notification_scope_unavailable"
            )
            return False

        project_result = await session.execute(
            select(Project.id)
            .where(
                Project.owner_id == owner_uuid,
                Project.deleted_at.is_(None),
            )
            .order_by(Project.created_at.asc(), Project.id.asc())
            .limit(1)
        )
        project_uuid = project_result.scalar_one_or_none()
        if project_uuid is None:
            core.logger.warning(
                "CrowdWorks owner project unavailable: "
                "code=crowdworks_owner_project_unavailable"
            )
            return False

        title = "CrowdWorks巡回の確認が必要です"
        message = build_crowdworks_scan_alert_message(
            reason_code,
            count=count,
            unit_kind=safe_unit_kind,
            detail_code=safe_detail_code,
        )
        payload: dict[str, Any] = {
            "kind": "crowdworks_scan_alert",
            "reason_code": reason_code,
            "count": count,
        }
        if safe_unit_kind:
            payload["unit_kind"] = safe_unit_kind
        if safe_detail_code:
            payload["detail_code"] = safe_detail_code

        delivery = await core._insert_notification_if_missing(
            session,
            dedupe_key=durable_dedupe_key,
            project_id=project_uuid,
            task_id=None,
            occurrence_id=None,
            user_id=owner_uuid,
            channel="in_app",
            notification_type="system_alert",
            title=title,
            message=message,
            scheduled_for=timestamp,
            payload=payload,
        )
        if delivery is None:
            existing_result = await session.execute(
                select(NotificationDelivery).where(
                    NotificationDelivery.dedupe_key == durable_dedupe_key
                )
            )
            delivery = existing_result.scalar_one_or_none()
            existing_payload = (
                delivery.payload if delivery is not None else None
            )
            if (
                delivery is None
                or str(delivery.user_id) != str(owner_uuid)
                or delivery.channel != "in_app"
                or delivery.notification_type != "system_alert"
                or delivery.status == "cancelled"
                or delivery.task_id is not None
                or delivery.occurrence_id is not None
                or not isinstance(existing_payload, Mapping)
                or existing_payload.get("kind") != "crowdworks_scan_alert"
            ):
                return False

        await session.commit()
        return True
    except Exception:
        core.logger.error(
            "CrowdWorks notification persistence failed: "
            "code=crowdworks_notification_persistence_failed"
        )
        try:
            await session.rollback()
        except Exception:
            pass
        return False
