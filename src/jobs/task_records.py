"""The progress record of a Task: what its card did, in the Task's own activity."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Mapping

PROGRESS_ACTIVITY = "job_progress"


def _uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def clip(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


_last_progress_at = datetime.min


def _progress_time() -> datetime:
    """Strictly increasing within the process: the record keeps the order of entries written in the same tick."""
    global _last_progress_at
    now = datetime.utcnow()
    _last_progress_at = now if now > _last_progress_at else _last_progress_at + timedelta(microseconds=1)
    return _last_progress_at


async def append_progress(session: Any, task_id: Any, *, kind: str, message: str, job_id: Any = None,
                          detail: Mapping[str, Any] | None = None, at: datetime | None = None) -> None:
    """Append one entry to a Task's progress record."""
    from src.memory.models import TaskActivity
    payload = {"kind": kind, "message": clip(message, 2000)}
    if job_id is not None:
        payload["job_id"] = str(job_id)
    if detail:
        payload["detail"] = dict(detail)
    session.add(TaskActivity(id=uuid.uuid4(), task_id=_uuid(task_id), user_id=None, activity_type=PROGRESS_ACTIVITY,
                             payload=payload, created_at=at or _progress_time()))
