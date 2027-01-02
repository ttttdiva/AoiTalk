"""In-process content-retention cleanup for chat history and archived Docs.

The tracked retention worker used to schedule this work over HTTP against the
legacy Next.js client (``/api/internal/content-retention``).  That client is no
longer the running Web application, so every scheduled call ended in a 404 and
the cleanup itself silently never ran.  The statements now live here, in the
runtime that owns the schedule, and keep the ordering and safety properties of
the retired route:

* the destructive work runs inside one transaction,
* candidate rows are re-checked and locked before anything is deleted,
* a Docs archive root is purged only when every reachable descendant is an
  archived node of the same Docs Library, shallower than the walk limit, and
  neither a Project pointer nor a system-managed node is reachable from it,
* every purge is recorded in the content-deletion ledger.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from sqlalchemy import bindparam, delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.runtime_paths import HOME_ROOT
from .content_deletion_service import (
    append_content_deletion_event,
    parse_deletion_retention_days,
)
from .managed_docs_policy import policy_for_node

logger = logging.getLogger(__name__)

DEFAULT_CONVERSATION_CLEANUP_BATCH_SIZE = 500
MAX_CONVERSATION_CLEANUP_BATCH_SIZE = 10_000
DOCS_ARCHIVE_MAX_DESCENDANT_DEPTH = 512
DOCS_ARCHIVE_MAX_STABILIZATION_PASSES = 4
DOCS_ARCHIVE_POINTER_LOCK_CHUNK_SIZE = 500
FOAM_CURATION_RUNS_RELATIVE_PATH = (
    "artifacts",
    "foam_curation",
    "phase3_source_v1",
    "semantic_overlay_runs",
)

EMPTY_CONVERSATION_RESULT = {
    "expired_session_count": 0,
    "deleted_session_count": 0,
}


def _naive_utc(value: datetime | None) -> datetime:
    """Return a naive UTC timestamp, matching the DateTime columns."""
    if value is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _effective_retention_days(value: Any = None) -> int:
    return parse_deletion_retention_days(value)


def _effective_batch_size(value: Any = None) -> int:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return DEFAULT_CONVERSATION_CLEANUP_BATCH_SIZE
    if size <= 0:
        return DEFAULT_CONVERSATION_CLEANUP_BATCH_SIZE
    return min(size, MAX_CONVERSATION_CLEANUP_BATCH_SIZE)


async def _table_available(session: AsyncSession, table_name: str) -> bool:
    """Return whether ``table_name`` resolves on the session's search path."""

    result = await session.execute(
        text("select to_regclass(:name)"), {"name": table_name}
    )
    return result.scalar() is not None


async def cleanup_expired_deleted_conversations(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    retention_days: Any = None,
    batch_size: Any = None,
) -> dict[str, int]:
    """Permanently delete soft-deleted conversations past the retention window."""
    from ..memory.models.conversations import (
        ConversationArchive,
        ConversationHistory,
        ConversationMessage,
        ConversationParticipant,
        ConversationSession,
    )

    effective_days = _effective_retention_days(retention_days)
    effective_batch = _effective_batch_size(batch_size)
    moment = _naive_utc(now)
    cutoff = moment - timedelta(days=effective_days)

    candidates = (
        await session.execute(
            select(
                ConversationSession.id,
                ConversationSession.project_id,
                ConversationSession.title,
            )
            .where(
                ConversationSession.deleted_at.is_not(None),
                ConversationSession.deleted_at < cutoff,
            )
            .order_by(
                ConversationSession.deleted_at.asc(), ConversationSession.id.asc()
            )
            .limit(effective_batch)
        )
    ).all()
    if not candidates:
        return dict(EMPTY_CONVERSATION_RESULT)

    candidate_ids = [row.id for row in candidates]
    locked = (
        await session.execute(
            select(
                ConversationSession.id,
                ConversationSession.project_id,
                ConversationSession.title,
            )
            .where(
                ConversationSession.id.in_(candidate_ids),
                ConversationSession.deleted_at.is_not(None),
                ConversationSession.deleted_at < cutoff,
            )
            .order_by(ConversationSession.id.asc())
            .with_for_update()
        )
    ).all()
    if not locked:
        return dict(EMPTY_CONVERSATION_RESULT)

    locked_ids = [row.id for row in locked]
    locked_text_ids = [str(session_id) for session_id in locked_ids]
    batch_id = uuid.uuid4()
    for row in locked:
        await append_content_deletion_event(
            session,
            "conversation",
            row.id,
            action="purged",
            root_entity_id=row.id,
            batch_id=batch_id,
            project_id=row.project_id,
            display_name=row.title,
            source="services.content_retention_cleanup.conversations",
            event_at=moment,
            metadata={"retention_days": effective_days},
        )

    await session.execute(
        delete(ConversationHistory).where(
            ConversationHistory.session_id.in_(locked_ids)
        )
    )
    await session.execute(
        delete(ConversationArchive).where(
            ConversationArchive.original_session_id.in_(locked_text_ids)
        )
    )

    # These tables are owned by other clients and may not exist in every
    # deployment; the pointers are cleared only when the table is present.
    if await _table_available(session, "story_writing_sessions"):
        await session.execute(
            text(
                "update story_writing_sessions set conversation_session_id = null "
                "where conversation_session_id in :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": locked_ids},
        )
    if await _table_available(session, "image_studio_structured_commands"):
        await session.execute(
            text(
                "delete from image_studio_structured_commands "
                "where conversation_session_id in :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": locked_ids},
        )

    await session.execute(
        delete(ConversationMessage).where(ConversationMessage.session_id.in_(locked_ids))
    )
    await session.execute(
        delete(ConversationParticipant).where(
            ConversationParticipant.session_id.in_(locked_ids)
        )
    )
    deleted = await session.execute(
        delete(ConversationSession).where(ConversationSession.id.in_(locked_ids))
    )
    await session.flush()

    return {
        "expired_session_count": len(locked_ids),
        "deleted_session_count": int(getattr(deleted, "rowcount", 0) or 0),
    }


async def _select_purgeable_docs_archive_root_ids(
    session: AsyncSession, docs_library_id: uuid.UUID, cutoff: datetime
) -> list[uuid.UUID]:
    """Archived Docs roots whose whole subtree is old and unreferenced."""
    rows = (
        await session.execute(
            text(
                """
                with recursive
                candidate_roots as materialized (
                  select n.id, n.docs_library_id, n.archived_at
                  from knowledge_nodes n
                  where n.docs_library_id = :library_id
                    and n.archived_at < :cutoff
                ),
                walk as (
                  select root.id as root_id,
                         root.id as node_id,
                         root.docs_library_id,
                         root.archived_at,
                         array[root.id]::uuid[] as visited_path,
                         -1 as depth
                  from candidate_roots root
                  union all
                  select parent.root_id,
                         child.id,
                         child.docs_library_id,
                         child.archived_at,
                         parent.visited_path || array[child.id]::uuid[],
                         parent.depth + 1
                  from walk parent
                  join knowledge_nodes child on child.parent_id = parent.node_id
                  where parent.depth < :max_depth
                    and not child.id = any(parent.visited_path)
                ),
                blocked_roots as (
                  select distinct walk.root_id
                  from walk
                  left join projects project_pointer
                    on project_pointer.knowledge_node_id = walk.node_id
                  where project_pointer.id is not null
                    or (
                      walk.node_id <> walk.root_id
                      and (
                        walk.docs_library_id <> :library_id
                        or walk.archived_at is null
                        or walk.archived_at >= :cutoff
                        or walk.depth >= :max_depth
                      )
                    )
                )
                select candidate.id
                from candidate_roots candidate
                left join blocked_roots blocked on blocked.root_id = candidate.id
                where blocked.root_id is null
                order by candidate.id
                """
            ),
            {
                "library_id": docs_library_id,
                "cutoff": cutoff,
                "max_depth": DOCS_ARCHIVE_MAX_DESCENDANT_DEPTH,
            },
        )
    ).all()
    return [row[0] for row in rows if row[0] is not None]


async def _lock_docs_deletion_closure_snapshot(
    session: AsyncSession,
    root_ids: Sequence[uuid.UUID],
    *,
    docs_library_id: uuid.UUID | None = None,
    cutoff: datetime | None = None,
) -> list[Any]:
    """Lock the whole subtree under ``root_ids`` in a stable order.

    Projects are locked before nodes (mirroring the write order used when Docs
    nodes are linked to a Project) so concurrent deletions cannot deadlock.
    """
    if not root_ids:
        return []

    root_csv = ",".join(str(root_id) for root_id in root_ids)
    params: dict[str, Any] = {
        "root_csv": root_csv,
        "max_depth": DOCS_ARCHIVE_MAX_DESCENDANT_DEPTH,
    }
    child_library_clause = ""
    root_library_clause = ""
    if docs_library_id is not None:
        params["library_id"] = docs_library_id
        child_library_clause = "and child.docs_library_id = :library_id"
        root_library_clause = "and root.docs_library_id = :library_id"

    # Phase 1: lock the Project rows that point at the subtree.
    await session.execute(
        text(
            f"""
            with recursive
            requested_roots as (
              select unnest(string_to_array(:root_csv, ',')::uuid[]) as root_id
            ),
            walk as (
              select root.id as node_id,
                     0 as depth,
                     array[root.id]::uuid[] as visited_path
              from knowledge_nodes root
              join requested_roots requested on requested.root_id = root.id
              where true {root_library_clause}
              union all
              select child.id,
                     parent.depth + 1,
                     parent.visited_path || array[child.id]::uuid[]
              from walk parent
              join knowledge_nodes child on child.parent_id = parent.node_id
              where parent.depth < :max_depth
                and not child.id = any(parent.visited_path)
                {child_library_clause}
            ),
            pointer_projects as (
              select p.id
              from projects p
              join walk on walk.node_id = p.knowledge_node_id
              union
              select p.id
              from projects p
              join knowledge_nodes node on node.project_id = p.id
              join walk on walk.node_id = node.id
            )
            select p.id
            from projects p
            join pointer_projects pointer on pointer.id = p.id
            order by p.id
            for update of p
            """
        ),
        params,
    )

    # Phase 2: lock the node closure and require it to stop changing.
    retained_expr = (
        "(n.archived_at is null or n.archived_at >= :cutoff)"
        if cutoff is not None
        else "false"
    )
    if cutoff is not None:
        params["cutoff"] = cutoff

    previous: set[uuid.UUID] | None = None
    for _ in range(DOCS_ARCHIVE_MAX_STABILIZATION_PASSES):
        rows = (
            await session.execute(
                text(
                    f"""
                    with recursive
                    requested_roots as (
                      select unnest(string_to_array(:root_csv, ',')::uuid[]) as root_id
                    ),
                    walk as (
                      select root.id as root_id,
                             root.id as node_id,
                             array[root.id]::uuid[] as visited_path,
                             -1 as depth
                      from knowledge_nodes root
                      join requested_roots requested on requested.root_id = root.id
                      where true {root_library_clause}
                      union all
                      select parent.root_id,
                             child.id,
                             parent.visited_path || array[child.id]::uuid[],
                             parent.depth + 1
                      from walk parent
                      join knowledge_nodes child on child.parent_id = parent.node_id
                      where parent.depth < :max_depth
                        and not child.id = any(parent.visited_path)
                        {child_library_clause}
                    )
                    select walk.root_id as root_id,
                           n.id as id,
                           n.docs_library_id as docs_library_id,
                           walk.depth as depth,
                           {retained_expr} as retained_or_active
                    from walk
                    join knowledge_nodes n on n.id = walk.node_id
                    order by walk.root_id, n.id
                    """
                ),
                params,
            )
        ).all()
        current = {row.id for row in rows}
        if not current:
            return []
        if previous is not None and previous == current:
            return list(rows)

        ordered = sorted(current, key=str)
        locked: set[uuid.UUID] = set()
        for start in range(0, len(ordered), DOCS_ARCHIVE_POINTER_LOCK_CHUNK_SIZE):
            chunk = ordered[start : start + DOCS_ARCHIVE_POINTER_LOCK_CHUNK_SIZE]
            locked_rows = (
                await session.execute(
                    select(_knowledge_node_id_column())
                    .where(_knowledge_node_id_column().in_(chunk))
                    .order_by(_knowledge_node_id_column().asc())
                    .with_for_update()
                )
            ).all()
            locked.update(row[0] for row in locked_rows)
        if locked != current:
            raise RuntimeError(
                "Docs deletion closure changed while acquiring node locks"
            )
        previous = current

    raise RuntimeError("Docs deletion closure did not stabilize under concurrent writes")


def _knowledge_node_id_column():
    from ..memory.models.knowledge import KnowledgeNode

    return KnowledgeNode.id


async def _lock_project_pointer_node_ids(
    session: AsyncSession, node_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    from ..memory.models.projects import Project

    if not node_ids:
        return set()
    rows = (
        await session.execute(
            select(Project.knowledge_node_id)
            .where(Project.knowledge_node_id.in_(list(node_ids)))
            .order_by(Project.knowledge_node_id.asc())
            .with_for_update()
        )
    ).all()
    return {row[0] for row in rows if row[0] is not None}


async def purge_expired_docs_archive(
    session: AsyncSession,
    docs_library_id: Any,
    *,
    now: datetime | None = None,
    retention_days: Any = None,
) -> int:
    """Permanently delete one Docs Library's expired archive roots."""
    from ..memory.models.knowledge import KnowledgeNode

    library_id = uuid.UUID(str(docs_library_id))
    effective_days = _effective_retention_days(retention_days)
    moment = _naive_utc(now)
    cutoff = moment - timedelta(days=effective_days)

    candidate_ids = await _select_purgeable_docs_archive_root_ids(
        session, library_id, cutoff
    )
    if not candidate_ids:
        return 0

    # The closure walk stays library-agnostic on purpose: a descendant that
    # belongs to another Docs Library has to be reachable here so that it can
    # block the purge below.
    closure = await _lock_docs_deletion_closure_snapshot(
        session, candidate_ids, cutoff=cutoff
    )
    if not closure:
        return 0

    recheck = (
        await session.execute(
            select(KnowledgeNode.id)
            .where(
                KnowledgeNode.id.in_(candidate_ids),
                KnowledgeNode.archived_at < cutoff,
            )
            .order_by(KnowledgeNode.id.asc())
            .with_for_update()
        )
    ).all()
    locked_candidate_ids = [row[0] for row in recheck if row[0] is not None]
    if not locked_candidate_ids:
        return 0

    locked_candidate_set = set(locked_candidate_ids)
    closure = [row for row in closure if row.root_id in locked_candidate_set]
    closure_ids = [row.id for row in closure]
    if not closure_ids:
        return 0

    node_rows = (
        await session.execute(
            select(
                KnowledgeNode.id,
                KnowledgeNode.docs_library_id,
                KnowledgeNode.parent_id,
                KnowledgeNode.system_key,
                KnowledgeNode.display_props,
            )
            .where(KnowledgeNode.id.in_(closure_ids))
            .order_by(KnowledgeNode.id.asc())
            .with_for_update()
        )
    ).all()
    nodes = {row.id: row for row in node_rows}
    pointer_ids = await _lock_project_pointer_node_ids(session, closure_ids)

    present_roots: set[uuid.UUID] = set()
    blocked_roots: set[uuid.UUID] = set()
    for row in closure:
        if row.id == row.root_id:
            present_roots.add(row.root_id)
        if row.id in pointer_ids:
            blocked_roots.add(row.root_id)
        if row.docs_library_id != library_id:
            blocked_roots.add(row.root_id)
        if row.retained_or_active:
            blocked_roots.add(row.root_id)
        if row.depth >= DOCS_ARCHIVE_MAX_DESCENDANT_DEPTH:
            blocked_roots.add(row.root_id)
        node = nodes.get(row.id)
        if node is not None and policy_for_node(node) is not None:
            blocked_roots.add(row.root_id)

    purged_ids = [
        node_id
        for node_id in locked_candidate_ids
        if node_id in present_roots and node_id not in blocked_roots
    ]
    if not purged_ids:
        return 0

    purged_root_set = set(purged_ids)
    purged_closure_ids = sorted(
        {row.id for row in closure if row.root_id in purged_root_set}, key=str
    )
    await session.execute(
        text(
            """
            with purged_nodes as materialized (
              select id from knowledge_nodes where id in :node_ids
            ),
            purged_revisions as materialized (
              select id from knowledge_revisions
              where node_id in (select id from purged_nodes)
            )
            update knowledge_capture_candidates
            set published_node_id = case
                  when published_node_id in (select id from purged_nodes)
                  then null else published_node_id end,
                target_node_id = case
                  when target_node_id in (select id from purged_nodes)
                  then null else target_node_id end,
                target_revision_id = case
                  when target_revision_id in (select id from purged_revisions)
                  then null else target_revision_id end,
                published_revision_id = case
                  when published_revision_id in (select id from purged_revisions)
                  then null else published_revision_id end
            where published_node_id in (select id from purged_nodes)
               or target_node_id in (select id from purged_nodes)
               or target_revision_id in (select id from purged_revisions)
               or published_revision_id in (select id from purged_revisions)
            """
        ).bindparams(bindparam("node_ids", expanding=True)),
        {"node_ids": purged_closure_ids},
    )

    batch_id = uuid.uuid4()
    for node_id in purged_ids:
        await append_content_deletion_event(
            session,
            "docs_node",
            node_id,
            action="purged",
            root_entity_id=node_id,
            batch_id=batch_id,
            source="services.content_retention_cleanup.docs_archive",
            event_at=moment,
            metadata={"retention_days": effective_days},
        )

    await session.execute(
        delete(KnowledgeNode).where(KnowledgeNode.id.in_(purged_ids))
    )
    await session.flush()
    return len(purged_ids)


def cleanup_foam_curation_artifacts(
    cutoff: datetime, *, repository_root: Path | str | None = None
) -> int:
    """Drop regenerable Foam curation run directories older than ``cutoff``."""
    root = (
        Path(repository_root)
        if repository_root is not None
        else HOME_ROOT
    )
    runs_root = root.joinpath(*FOAM_CURATION_RUNS_RELATIVE_PATH)
    if not runs_root.is_dir():
        return 0

    cutoff_epoch = cutoff.replace(tzinfo=timezone.utc).timestamp()
    removed = 0
    for entry in sorted(runs_root.iterdir(), key=lambda item: item.name):
        if not entry.is_dir():
            continue
        try:
            modified = entry.stat().st_mtime
        except FileNotFoundError:
            continue
        if modified < cutoff_epoch:
            shutil.rmtree(entry)
            removed += 1
    return removed


async def run_content_retention_cleanup(
    *,
    now: datetime | None = None,
    retention_days: Any = None,
    batch_size: Any = None,
    docs_libraries: Iterable[Any] | None = None,
    cleanup_artifacts: bool = True,
    repository_root: Path | str | None = None,
) -> dict[str, Any]:
    """Run the retention sweep in-process and return counts only."""
    from ..memory.database import get_database_manager
    from ..memory.models.knowledge import DocsLibrary

    effective_days = _effective_retention_days(retention_days)
    moment = _naive_utc(now)
    cutoff = moment - timedelta(days=effective_days)

    result: dict[str, Any] = {
        "conversations": dict(EMPTY_CONVERSATION_RESULT),
        "docs_purged": 0,
        "docs_libraries": 0,
    }

    manager = get_database_manager()
    session = await manager.get_session()
    try:
        result["conversations"] = await cleanup_expired_deleted_conversations(
            session,
            now=moment,
            retention_days=effective_days,
            batch_size=batch_size,
        )

        if docs_libraries is None:
            library_ids = [
                row[0]
                for row in (
                    await session.execute(
                        select(DocsLibrary.id).order_by(DocsLibrary.id.asc())
                    )
                ).all()
            ]
        else:
            library_ids = [uuid.UUID(str(item)) for item in docs_libraries]

        for library_id in library_ids:
            result["docs_purged"] += await purge_expired_docs_archive(
                session, library_id, now=moment, retention_days=effective_days
            )
        result["docs_libraries"] = len(library_ids)
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()

    if cleanup_artifacts:
        try:
            result["artifacts_removed"] = cleanup_foam_curation_artifacts(
                cutoff, repository_root=repository_root
            )
        except OSError:
            logger.warning(
                "Foam curation artifact retention failed", exc_info=True
            )
            result["artifacts_removed"] = 0

    return result
