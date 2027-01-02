"""Publish one owner Inbox notification for direct automation runs."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select

from src.memory.models import User
from src.services.task_management.notifications import _insert_notification_if_missing


async def notify_terminal(session, definition, run) -> None:
    execution = (run.context or {}).get("_execution_mode") or definition.spec.get("execution_mode")
    if run.card_id or execution != "direct":
        return
    mode = definition.spec.get("notify", "failure")
    if run.state == "succeeded" and mode == "all":
        prefix = "自動実行が完了しました"
    elif run.state == "failed" and mode in {"failure", "all"}:
        prefix = "自動実行が失敗しました"
    else:
        return
    owner = await session.scalar(select(User.id).where(
        User.id == UUID(definition.owner_user_id), User.is_active.is_(True),
    ).with_for_update(read=True, key_share=True))
    if owner is None:
        return
    await _insert_notification_if_missing(
        session,
        dedupe_key=f"automation-terminal:{run.id}",
        project_id=None,
        task_id=None,
        occurrence_id=None,
        user_id=owner,
        channel="in_app",
        notification_type=f"automation_{run.state}",
        title=f"{prefix}：{definition.name}"[:255],
        message="実行履歴から結果を確認できます。",
        scheduled_for=run.finished_at or datetime.now(timezone.utc).replace(tzinfo=None),
        payload={"automation_id": str(definition.id)},
    )
