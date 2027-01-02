"""PostgreSQL肥大対策: receipt/activityの痩身と保持期間housekeeping。

2026-12-23実測でDB 8,069MBのうち、task_api_operation_receipts 2,477MBと
task_activities 736MBは「タスクdescription全文の繰り返し保存」が本体だった。
書き込み時に痩せた形だけを保存し、保持期間を過ぎた既存分は定期的に剥離する。
shared_resource台帳はreleased後保持期間を過ぎた行を削除する。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

RETENTION_DAYS = 14
ACTIVITY_STRING_LIMIT = 1000
RECEIPT_STRING_LIMIT = 2000
# これより小さい行は剥離しても意味がないので定期処理の対象にしない。
RECEIPT_PRUNE_MIN_BYTES = 8192
ACTIVITY_PRUNE_MIN_BYTES = 2048

# receiptの再生応答に要らない重いキー。冪等性の本体は
# actor_id + operation_id + request_hash + task_id で、結果本文は補助情報。
_RECEIPT_DROP_KEYS = frozenset({
    "description", "metadata", "assignees", "tags", "recurrence_rule",
    "project_color", "activities", "comments", "subtasks", "attachments",
    "references", "occurrences", "time_entries",
})

def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"…[truncated {len(value) - limit} chars]"


def slim_receipt_result(result: Any) -> dict[str, Any]:
    """receiptに保存する結果を痩せさせる。

    スカラーとスカラーのリストだけ残し、辞書（metadata等）と
    description等の重いキーを落とす。長い文字列は上限で切る。
    """
    if not isinstance(result, dict):
        return {}
    slim: dict[str, Any] = {}
    for key, value in result.items():
        if key in _RECEIPT_DROP_KEYS:
            continue
        if isinstance(value, str):
            slim[key] = _truncate(value, RECEIPT_STRING_LIMIT)
        elif value is None or isinstance(value, (bool, int, float)):
            slim[key] = value
        elif isinstance(value, list):
            items = [
                _truncate(item, RECEIPT_STRING_LIMIT) if isinstance(item, str) else item
                for item in value
                if item is None or isinstance(item, (str, bool, int, float))
            ]
            slim[key] = items[:200]
        # dict等の入れ子は保存しない
    return slim


def cap_activity_payload(payload: Any) -> dict[str, Any]:
    """activity payload内の長い文字列を上限で切る（再帰）。"""
    if not isinstance(payload, dict):
        return {}

    def cap(value: Any) -> Any:
        if isinstance(value, str):
            return _truncate(value, ACTIVITY_STRING_LIMIT)
        if isinstance(value, dict):
            return {k: cap(v) for k, v in value.items()}
        if isinstance(value, list):
            return [cap(v) for v in value[:200]]
        return value

    return {key: cap(value) for key, value in payload.items()}


async def prune_expired(
    session: Any,
    *,
    now: datetime | None = None,
    receipt_batch: int = 2000,
    activity_batch: int = 5000,
    shared_batch: int = 5000,
) -> dict[str, int]:
    """保持期間を過ぎた肥大分を1バッチ剥離/削除する。"""
    from sqlalchemy import delete, func, select

    from src.memory.models import TaskActivity, TaskApiOperationReceipt
    from src.memory.models.shared_resources import ResourceEvent, ResourceRequest

    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
    removed = {"receipts": 0, "activities": 0, "shared_requests": 0, "shared_events": 0}

    receipts = (await session.execute(
        select(TaskApiOperationReceipt)
        .where(
            TaskApiOperationReceipt.created_at < cutoff,
            func.pg_column_size(TaskApiOperationReceipt._result_json) > RECEIPT_PRUNE_MIN_BYTES,
        )
        .order_by(TaskApiOperationReceipt.created_at)
        .limit(receipt_batch)
    )).scalars().all()
    for receipt in receipts:
        stored = dict(receipt.result_json or {})
        stored["result"] = slim_receipt_result(stored.get("result"))
        stored["_retention_slimmed"] = True
        receipt.result_json = stored
        removed["receipts"] += 1

    activities = (await session.execute(
        select(TaskActivity)
        .where(
            TaskActivity.created_at < cutoff,
            func.pg_column_size(TaskActivity.payload) > ACTIVITY_PRUNE_MIN_BYTES,
            # cap後も閾値を超える行（複数キー等）を再処理し続けない
            func.coalesce(TaskActivity.payload["_retention_capped"].as_string(), "") != "true",
        )
        .order_by(TaskActivity.created_at)
        .limit(activity_batch)
    )).scalars().all()
    for activity in activities:
        capped = cap_activity_payload(activity.payload)
        capped["_retention_capped"] = True
        activity.payload = capped
        removed["activities"] += 1

    expired_ids = (await session.execute(
        select(ResourceRequest.id)
        .where(
            ResourceRequest.state.in_(("released", "cancelled")),
            ResourceRequest.released_at.is_not(None),
            ResourceRequest.released_at < cutoff,
        )
        .order_by(ResourceRequest.released_at)
        .limit(shared_batch)
    )).scalars().all()
    if expired_ids:
        result = await session.execute(
            delete(ResourceEvent).where(ResourceEvent.request_id.in_(expired_ids))
        )
        removed["shared_events"] = int(result.rowcount or 0)
        result = await session.execute(
            delete(ResourceRequest).where(ResourceRequest.id.in_(expired_ids))
        )
        removed["shared_requests"] = int(result.rowcount or 0)

    await session.commit()
    return removed
