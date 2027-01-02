"""会話セッションのプロジェクトに設定されたプライバシー方針を読む。"""
from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

# 呼び出し側が project_metadata を読めなかったことを示す値。
PROJECT_PRIVACY_UNRESOLVED = object()


async def resolve_session_project_metadata(session: Any) -> tuple[dict[str, Any] | None, bool]:
    """Load project_metadata for session.project_id.

    Returns ``(metadata, True)`` when there is no project or the row was read.
    Returns ``(None, False)`` when the id is present but the policy cannot be read.
    """

    project_id = getattr(session, "project_id", None) if session is not None else None
    if project_id in (None, ""):
        return None, True
    try:
        project_uuid = project_id if isinstance(project_id, UUID) else UUID(str(project_id))
    except Exception:
        logger.debug("Project privacy lookup: project id is not a UUID", exc_info=True)
        return None, False
    try:
        from ..memory.database import get_db_session
        from ..memory.project_repository import ProjectRepository

        opened = await get_db_session()
        async with opened as db_session:
            project = await ProjectRepository.get_by_id(db_session, project_uuid)
    except Exception:
        logger.debug("Project privacy metadata lookup failed", exc_info=True)
        return None, False
    if project is None:
        return None, False
    metadata = getattr(project, "project_metadata", None)
    if metadata is None:
        return {}, True
    if not isinstance(metadata, Mapping):
        return None, False
    return dict(metadata), True
