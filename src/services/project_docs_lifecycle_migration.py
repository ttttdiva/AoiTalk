"""Archive Docs left behind by projects deleted before lifecycle archiving."""
from __future__ import annotations

import inspect
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import exists, or_, select

from src.memory.models import KnowledgeNode, Project
from .docs_graph_service import DocsGraphService

logger = logging.getLogger(__name__)


async def archive_deleted_project_docs(session_factory: Any, *, limit: int = 2000) -> dict[str, int]:
    session = session_factory()
    if inspect.isawaitable(session):
        session = await session
    projects = nodes_count = failed = remaining = 0
    try:
        rows = (await session.execute(
            select(Project.id, Project.deleted_at)
            .where(
                Project.deleted_at.is_not(None),
                exists(select(KnowledgeNode.id).where(
                    KnowledgeNode.project_id == Project.id,
                    KnowledgeNode.archived_at.is_(None),
                    or_(KnowledgeNode.system_key.is_(None),
                        KnowledgeNode.system_key != 'project_information_root'),
                )),
            )
            .order_by(Project.deleted_at.asc(), Project.id.asc())
        )).all()
        for index, (pid, deleted_at) in enumerate(rows):
            if nodes_count >= limit:
                remaining = len(rows) - index
                break
            try:
                archived = await DocsGraphService(session).archive_project_nodes(
                    project_id=pid, archived_at=deleted_at, changed_at=datetime.utcnow(),
                )
                await session.commit()
                projects += 1
                nodes_count += len(archived)
            except Exception as exc:
                await session.rollback()
                logger.warning('Deleted project docs archive skipped: project=%s error=%s', pid, type(exc).__name__)
                failed += 1
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
    if nodes_count > 0 or failed > 0:
        logger.info('Deleted project docs archived: projects=%d nodes=%d failed=%d remaining_projects=%d',
                    projects, nodes_count, failed, remaining)
    return {'projects': projects, 'nodes': nodes_count, 'failed': failed, 'remaining_projects': remaining}
