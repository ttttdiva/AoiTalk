"""Task management: タスク CRUD / タグ / コメント。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Sequence
from uuid import UUID, uuid4

import httpx
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from ..task_agent_assignees import normalize_task_agent_metadata, task_agent_metadata_update

from ...memory.models import (
    NotificationDelivery,
    Project,
    ProjectNotificationSetting,
    ProjectMember,
    Space,
    Tag,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskAttachment,
    TaskReference,
    TaskRelation,
    TaskComment,
    TaskDependency,
    TaskOccurrence,
    TaskRecurrenceRule,
    TaskRecurrenceScheduleSegment,
    TaskSchedulePlacement,
    TaskAppLink,
    TaskTag,
    TimeEntry,
    User,
    KnowledgeNode,
    KnowledgeNodeShare,
    DocsLibrary,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
)
from ...memory.models.tasks import task_audit_iso
from ...memory.project_repository import ProjectRepository
from ...task_time import (
    DEFAULT_TASK_TIMEZONE, normalize_task_timezone, timer_db_datetime, timer_now_db,
)
from ...exact_search_skip import exact_match_skip_reason, may_have_exact_match
from ..docs_acl import can_write_node
from ..managed_docs_policy import policy_for_node
from ..project_color_service import extract_project_color
from ..task_reference_service import attach_agent_run_source_reference
from ..task_project_invariants import (
    lock_task_project_ids,
    prepare_task_parent_update,
    prepare_task_project_move,
)
from .position import SiblingPosition, sibling_rank
from ._shared import (
    DEFAULT_MEMBER_PERMISSIONS,
    DEFAULT_USER_NOTIFICATION_MINUTES,
    DISALLOWED_PLACEHOLDER_TITLES,
    LEGACY_STATUS_MAP,
    VALID_PRIORITIES,
    VALID_TASK_STATUSES,
    ScheduledOccurrence,
    TaskManagementError,
    build_occurrence_schedule,
    build_time_report,
    normalize_priority,
    normalize_task_status,
    _ensure_reminder_offsets,
    _get_user_notification_minutes,
    _get_user_task_notifications_default_enabled,
    _is_date_only_occurrence,
    _is_midnight,
    _normalize_member_permissions,
    _normalize_task_title,
    _strip_google_calendar_metadata,
)
from .helpers import _task_deletion_retention_days

logger = logging.getLogger(__name__)


def _assert_generation_mutation_allowed() -> None:
    """Reject a late generation write immediately before its commit.

    The generation cancellation gate is intentionally resolved lazily here so
    the task service remains importable in lightweight/legacy environments
    that do not load the LLM runtime.  Production generation workers always
    expose the guard module and therefore fail closed when their copied gate
    has been blocked by an interrupt or cancellation.
    """

    try:
        from ...llm.generation_cancellation import (
            raise_if_generation_mutation_blocked,
        )
    except ImportError:
        return
    raise_if_generation_mutation_blocked()


def _calendar_window(statement, first: datetime | None, last: datetime | None):
    """Apply before paging. All-day end dates are inclusive, timed ends exclusive.

    A single timestamp (including a zero-duration event) is a point. It is
    still visible at midnight on the first day of the viewport.
    """
    if first is not None:
        statement = statement.where(or_(
            Task.end_at > first,
            and_(Task.end_at == first, or_(
                Task.all_day.is_(True), Task.start_at.is_(None), Task.start_at == Task.end_at,
            )),
            and_(Task.end_at.is_(None), Task.start_at >= first),
        ))
    if last is not None:
        statement = statement.where(func.coalesce(Task.start_at, Task.end_at) <= last)
    return statement


class TaskCrudMixin:
    """タスク CRUD / タグ / コメント。"""

    async def _assert_task_docs_guide_binding_allowed(
        self,
        session: AsyncSession,
        node: KnowledgeNode,
    ) -> None:
        """Reject only the repository-owned AoiTalk Guide subtree.

        Other managed Docs domains (notably ``project_inbox_item:*``) are
        legitimate task destinations for their owning workflows.  Walk the
        complete parent chain here instead of relying on the target's own
        metadata: legacy Guide descendants may have no stable key or display
        props after an older migration.  A missing or cross-library ancestor
        fails closed because we cannot prove that the target is ordinary.
        """

        current = node
        visited: set[Any] = set()
        docs_library_id = self._coerce_uuid(
            getattr(node, "docs_library_id", None)
            or getattr(node, "workspace_id", None)
        )
        depth = 0
        while current is not None:
            current_id = getattr(current, "id", None)
            if current_id in visited:
                raise TaskManagementError(
                    "Docs nodeの親階層が循環しています",
                    status_code=403,
                )
            visited.add(current_id)
            policy = policy_for_node(current)
            if policy is not None and policy.managed_domain == "aoitalk_guide":
                raise TaskManagementError(
                    "AoiTalk ガイドはタスク連携先にできません",
                    status_code=409,
                )
            parent_id = getattr(current, "parent_id", None)
            if parent_id is None:
                return
            if depth >= 512:
                raise TaskManagementError(
                    "Docs nodeの親階層を検証できません",
                    status_code=403,
                )
            depth += 1
            if isinstance(session, AsyncSession):
                current = await session.get(
                    KnowledgeNode,
                    parent_id,
                    populate_existing=True,
                )
            else:
                current = await session.get(KnowledgeNode, parent_id)
            if current is None:
                raise TaskManagementError(
                    "Docs nodeの親を検証できません",
                    status_code=403,
                )
            ancestor_library_id = self._coerce_uuid(
                getattr(current, "docs_library_id", None)
                or getattr(current, "workspace_id", None)
            )
            if (
                docs_library_id is None
                or ancestor_library_id is None
                or ancestor_library_id != docs_library_id
            ):
                raise TaskManagementError(
                    "Docs nodeの親が別Libraryにあります",
                    status_code=403,
                )

    @staticmethod
    def _coerce_uuid(value: Any) -> Optional[UUID]:
        if value is None:
            return None
        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except (TypeError, ValueError, AttributeError):
            return None

    async def _lock_project_acl_for_task_write(
        self,
        session: AsyncSession,
        *,
        project_ids: Iterable[UUID | str | None],
        user_id: UUID,
        require_read: bool = False,
        read_only_project_ids: Iterable[UUID] = (),
    ) -> None:
        """Recheck project ACLs while holding the rows a mutation consults.

        ``read_only_project_ids`` are locked with the others but only need
        ``read``: the mutation refers to them without changing their tasks.

        The public task APIs perform an early permission check for a useful
        response, but that check is not a transaction boundary.  Acquire the
        same project advisory locks used by task moves, then lock Project,
        User, and ProjectMember rows in deterministic order before asking the
        shared ProjectRepository authority for the current permissions.  A
        concurrent membership revoke therefore either wins before this point
        or waits until the task mutation commits.
        """

        if not isinstance(session, AsyncSession):
            return
        ordered_ids = sorted(
            {
                self._coerce_uuid(project_id)
                for project_id in project_ids
                if self._coerce_uuid(project_id) is not None
            },
            key=str,
        )
        if not ordered_ids:
            raise TaskManagementError("Project permission denied", status_code=403)

        await lock_task_project_ids(session, ordered_ids)

        reference_ids = set(read_only_project_ids)
        locked_projects: list[Project] = []
        for project_id in ordered_ids:
            project_result = await session.execute(
                select(Project)
                .where(Project.id == project_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            project = project_result.scalar_one_or_none()
            if project is None or project.deleted_at is not None:
                raise TaskManagementError("Project not found", status_code=404)
            locked_projects.append(project)

        user_result = await session.execute(
            select(User)
            .where(User.id == user_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if user_result.scalar_one_or_none() is None:
            raise TaskManagementError("Project permission denied", status_code=403)

        for project in locked_projects:
            await session.execute(
                select(ProjectMember)
                .where(
                    and_(
                        ProjectMember.project_id == project.id,
                        ProjectMember.user_id == user_id,
                    )
                )
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            read_only = project.id in reference_ids
            if not read_only and not await ProjectRepository.has_permission(
                session,
                project_id=project.id,
                user_id=user_id,
                permission="write",
            ):
                raise TaskManagementError("Project permission denied", status_code=403)
            if (require_read or read_only) and not await ProjectRepository.has_permission(
                session,
                project_id=project.id,
                user_id=user_id,
                permission="read",
            ):
                raise TaskManagementError("Project permission denied", status_code=403)

    async def _lock_docs_acl_for_binding(
        self,
        session: AsyncSession,
        node: KnowledgeNode,
        library: DocsLibrary,
        user_id: UUID,
    ) -> DocsLibrary:
        """Lock every ACL row consulted by a task↔Docs binding.

        ``can_write_node`` remains the shared decision authority, but its
        point reads must run after the mutable library/project/member/share
        rows are locked.  This gives a concurrent revoke a transaction
        linearization point instead of allowing a stale preflight decision to
        survive until the task flush.
        """
        # Generic Docs writes gather the full closure and lock node rows in
        # ``KnowledgeNode.id`` order before locking the library.  Binding a
        # task must use the same order: a target→parent walk can deadlock with
        # a concurrent generic move that already owns the parent and waits for
        # the target.  The unlocked walk is only a structural snapshot; every
        # row is re-read under lock and a changed parent fails closed.
        expected_parent_by_id: dict[UUID, UUID | None] = {
            node.id: self._coerce_uuid(getattr(node, "parent_id", None)),
        }
        ancestor_ids: list[UUID] = [node.id]
        seen: set[UUID] = {node.id}
        current = node
        for depth in range(512):
            parent_id = self._coerce_uuid(getattr(current, "parent_id", None))
            if parent_id is None:
                break
            if parent_id in seen:
                raise TaskManagementError(
                    "Docs nodeの親階層が循環しています",
                    status_code=403,
                )
            parent_result = await session.execute(
                select(KnowledgeNode)
                .where(KnowledgeNode.id == parent_id)
                .execution_options(populate_existing=True)
            )
            parent = parent_result.scalar_one_or_none()
            if (
                parent is None
                or self._coerce_uuid(getattr(parent, "docs_library_id", None))
                != self._coerce_uuid(getattr(library, "id", None))
            ):
                raise TaskManagementError(
                    "Docs nodeの親を検証できません",
                    status_code=403,
                )
            seen.add(parent_id)
            ancestor_ids.append(parent_id)
            expected_parent_by_id[parent_id] = self._coerce_uuid(
                getattr(parent, "parent_id", None)
            )
            current = parent
            if depth == 511 and getattr(current, "parent_id", None) is not None:
                raise TaskManagementError(
                    "Docs nodeの親階層を検証できません",
                    status_code=403,
                )

        ordered_ancestor_ids = sorted(set(ancestor_ids), key=str)
        locked_by_id: dict[UUID, KnowledgeNode] = {}
        for ancestor_id in ordered_ancestor_ids:
            locked_result = await session.execute(
                select(KnowledgeNode)
                .where(KnowledgeNode.id == ancestor_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            locked = locked_result.scalar_one_or_none()
            if (
                locked is None
                or self._coerce_uuid(getattr(locked, "docs_library_id", None))
                != self._coerce_uuid(getattr(library, "id", None))
                or self._coerce_uuid(getattr(locked, "parent_id", None))
                != expected_parent_by_id.get(ancestor_id)
            ):
                raise TaskManagementError(
                    "Docs nodeの親階層が同時に変更されたためタスク連携を中止しました",
                    status_code=409,
                )
            locked_by_id[ancestor_id] = locked

        locked_node = locked_by_id.get(node.id)
        if locked_node is None:
            raise TaskManagementError("Docs node not found", status_code=404)
        # Return the fresh target through the session identity map so callers
        # do not continue evaluating a stale preflight object after the
        # closure lock.
        node = locked_node

        # Match generic Docs writes: node closure first, then the mutable
        # library and its ACL rows.  This avoids the library↔node inversion
        # during a concurrent move.
        library_result = await session.execute(
            select(DocsLibrary)
            .where(DocsLibrary.id == library.id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        locked_library = library_result.scalar_one_or_none()
        if locked_library is None:
            raise TaskManagementError("Docs node not found", status_code=404)
        library = locked_library
        if node.project_id is not None:
            await session.execute(
                select(Project)
                .where(Project.id == node.project_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            await session.execute(
                select(ProjectMember)
                .where(
                    and_(
                        ProjectMember.project_id == node.project_id,
                        ProjectMember.user_id == user_id,
                    )
                )
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            await session.execute(
                select(User)
                .where(User.id == user_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            return library

        # Shares are also locked in lexical node-id order.  ACL evaluation
        # below still follows nearest→root so a nearer read share cannot be
        # bypassed by a broader write share.
        for ancestor_id in ordered_ancestor_ids:
            await session.execute(
                select(KnowledgeNodeShare)
                .where(
                    and_(
                        KnowledgeNodeShare.user_id == user_id,
                        KnowledgeNodeShare.node_id == ancestor_id,
                    )
                )
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        return library

    async def _validate_knowledge_node_binding(
        self,
        session: AsyncSession,
        *,
        knowledge_node_id: UUID,
        task_project_id: UUID,
        user_id: UUID,
    ) -> KnowledgeNode:
        """Validate a Docs node before attaching it to a task.

        A task writer must also be allowed to write the Docs node.  Project
        tasks may bind nodes in their canonical project library, or a
        personal node which the actor explicitly owns/has a write share for;
        a node from another project/library is never accepted.
        """

        node = await session.get(KnowledgeNode, knowledge_node_id)
        if node is None:
            raise TaskManagementError("Docs node not found", status_code=404)
        if getattr(node, "archived_at", None) is not None:
            raise TaskManagementError("Docs node not found", status_code=404)
        # Project pointer/repair writers lock Project rows before their target
        # node.  Lock the task Project and any reverse-pointer Projects first;
        # the Docs helper below then acquires the complete node closure in
        # lexical order.  Keeping pointer locks ahead of node locks matches
        # canonical repair and generic Docs moves without a cross-project
        # inversion.
        if isinstance(session, AsyncSession):
            project_lock_result = await session.execute(
                select(Project)
                .where(Project.id == task_project_id)
                .order_by(Project.id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            locked_projects = list(project_lock_result.scalars().all())
            node_result = await session.execute(
                select(KnowledgeNode)
                .where(KnowledgeNode.id == knowledge_node_id)
                .execution_options(populate_existing=True)
            )
            node = node_result.scalar_one_or_none()
            if node is None:
                raise TaskManagementError("Docs node not found", status_code=404)
            if getattr(node, "archived_at", None) is not None:
                raise TaskManagementError("Docs node not found", status_code=404)
            # Reject a foreign Project identity before consulting any Docs ACL
            # rows.  Task create/update already holds the task Project lock;
            # acquiring another Project after node locks would invert the
            # Project→node order used by canonical repair.
            node_project_id = self._coerce_uuid(getattr(node, "project_id", None))
            if node_project_id is not None and node_project_id != task_project_id:
                raise TaskManagementError("Docs node permission denied", status_code=403)
            # A Project may have assigned this node as its canonical pointer
            # while the initial preflight was running.  Lock reverse pointers
            # before the node closure; ``nowait`` converts a conflicting
            # canonical repair into a fail-closed 409 instead of waiting in a
            # Project↔node lock cycle.
            try:
                pointer_result = await session.execute(
                    select(Project)
                    .where(Project.knowledge_node_id == knowledge_node_id)
                    .order_by(Project.id)
                    .execution_options(populate_existing=True)
                    .with_for_update(nowait=True)
                )
                locked_projects.extend(pointer_result.scalars().all())
            except Exception as exc:
                raise TaskManagementError(
                    "Docs node identity is being repaired; retry the binding",
                    status_code=409,
                ) from exc
        # ``workspace_id`` is the legacy alias still used by dependency-free
        # service doubles and rolling-deploy callers.  Persisted ORM rows use
        # ``docs_library_id``; accepting the alias here preserves the existing
        # Task/Docs binding API without relaxing the ACL checks below.
        docs_library_id = self._coerce_uuid(
            getattr(node, "docs_library_id", None)
            or getattr(node, "workspace_id", None)
        )
        if docs_library_id is None:
            raise TaskManagementError("Docs node permission denied", status_code=403)
        library = await session.get(DocsLibrary, docs_library_id)
        if (
            library is None
            or self._coerce_uuid(getattr(library, "id", None)) != docs_library_id
        ):
            raise TaskManagementError("Docs node not found", status_code=404)

        if isinstance(session, AsyncSession):
            library = await self._lock_docs_acl_for_binding(
                session,
                node,
                library,
                user_id,
            )
            refreshed_node_result = await session.execute(
                select(KnowledgeNode)
                .where(KnowledgeNode.id == knowledge_node_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            node = refreshed_node_result.scalar_one_or_none()
            if node is None or getattr(node, "archived_at", None) is not None:
                raise TaskManagementError("Docs node not found", status_code=404)

        try:
            writable = await can_write_node(
                session,
                node,
                user_id,
                library=library,
            )
        except Exception:
            # ACL failures must fail closed.  In particular, a missing share
            # table during a rolling migration must not become a task binding
            # bypass or an unexpected 500.
            writable = False
        if not writable:
            raise TaskManagementError("Docs node permission denied", status_code=403)

        node_project_id = self._coerce_uuid(getattr(node, "project_id", None))
        # Project identity is carried by the canonical node, never by a Docs
        # Library discriminator.  A project-bound node must match the task's
        # project; an ordinary owner-controlled Personal node may remain
        # unbound and still be attached to a task (the task's project is the
        # authoritative task scope in that case).
        if node_project_id is not None and node_project_id != task_project_id:
            raise TaskManagementError("Docs node permission denied", status_code=403)

        # A task link is also a future Docs mutation target: title updates are
        # synchronized back to the bound node.  Perform the ACL and project
        # identity checks first so a caller who cannot read/write a private
        # Guide cannot learn its managed status.  For a real AsyncSession this
        # runs after the target row is locked/refreshed, closing the reparent
        # race between validation and task mutation; dependency-free service
        # doubles still get the same preflight check here.
        if isinstance(session, AsyncSession):
            system_key = str(getattr(node, "system_key", "") or "").strip()
            if (
                system_key == "project_information_root"
                or system_key.startswith("project_information:")
                or any(project.knowledge_node_id == knowledge_node_id for project in locked_projects)
            ):
                raise TaskManagementError(
                    "Project canonical Docs nodeはタスク連携先にできません",
                    status_code=409,
                )
        await self._assert_task_docs_guide_binding_allowed(session, node)
        return node

    async def _load_task_for_update(
        self,
        session: AsyncSession,
        task_id: UUID,
        *,
        include_deleted: bool = False,
    ) -> Task:
        statement = (
            select(Task)
            .options(
                selectinload(Task.project),
                selectinload(Task.assignees).selectinload(TaskAssignee.user),
                selectinload(Task.comments).selectinload(TaskComment.user),
                selectinload(Task.activities).selectinload(TaskActivity.user),
                selectinload(Task.recurrence_rule),
                selectinload(Task.recurrence_schedule_segments),
                selectinload(Task.occurrences),
                selectinload(Task.time_entries).selectinload(TimeEntry.user),
                selectinload(Task.task_tags).selectinload(TaskTag.tag),
            )
            .with_for_update()
        )
        statement = statement.where(Task.id == task_id)
        if not include_deleted:
            statement = statement.where(Task.deleted_at.is_(None))
        result = await session.execute(statement)
        task = result.scalar_one_or_none()
        if task is None:
            raise TaskManagementError("Task not found", status_code=404)
        return task

    async def create_task(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        title: str,
        description: Optional[str] = None,
        project_id: Optional[UUID] = None,
        knowledge_node_id: Optional[UUID] = None,
        status: str = "open",
        priority: Optional[str] = None,
        start_at: Optional[datetime] = None,
        end_at: Optional[datetime] = None,
        all_day: bool = False,
        auto_close_on_due: bool = False,
        reminder_offsets: Optional[Iterable[Any]] = None,
        notifications_enabled: Optional[bool] = None,
        estimated_hours: Optional[float] = None,
        parent_task_id: Optional[UUID] = None,
        assignee_ids: Optional[list[UUID]] = None,
        tag_ids: Optional[list[UUID]] = None,
        recurrence_rrule: Optional[str] = None,
        recurrence_timezone: str = DEFAULT_TASK_TIMEZONE,
        task_metadata: Optional[dict[str, Any]] = None,
        source: str = "local",
        legacy_local_task_id: Optional[UUID] = None,
        task_id: Optional[UUID] = None,
        agent_run_id: str | UUID | None = None,
        position: SiblingPosition | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        normalized_title = _normalize_task_title(title)
        normalized_status = normalize_task_status(status)
        normalized_priority = normalize_priority(priority)
        normalized_reminders = _ensure_reminder_offsets(reminder_offsets, default=[])
        target_project_id = await self._resolve_project_id(
            session,
            user_id=user_id,
            project_id=project_id,
            require_write=True,
        )
        # A task must be visible to its creator after a successful write.  Do
        # not infer or grant read access here: read/write remain independent
        # membership ACLs, and a write-only member must be rejected before any
        # task rows or related records are touched.
        await self.require_project_permission(
            session,
            project_id=target_project_id,
            user_id=user_id,
            permission="read",
        )
        await self._lock_project_acl_for_task_write(
            session,
            project_ids=(target_project_id,),
            user_id=user_id,
            require_read=True,
        )
        if tag_ids:
            await self._validate_project_tags(
                session, project_id=target_project_id, tag_ids=tag_ids
            )
        if knowledge_node_id is not None:
            await self._validate_knowledge_node_binding(
                session,
                knowledge_node_id=knowledge_node_id,
                task_project_id=target_project_id,
                user_id=user_id,
            )
        if notifications_enabled is None:
            result = await session.execute(select(User).where(User.id == user_id))
            user = result.scalar_one_or_none()
            notifications_enabled = _get_user_task_notifications_default_enabled(user)
        if parent_task_id is not None:
            # Parent creation and project moves share the same advisory lock
            # namespace. Lock the project first, then re-read the parent row so
            # a move cannot commit between validation and child insertion.
            await lock_task_project_ids(session, (target_project_id,))
            parent_result = await session.execute(
                select(Task)
                .where(Task.id == parent_task_id, Task.deleted_at.is_(None))
                .with_for_update()
            )
            parent = parent_result.scalar_one_or_none()
            if parent is None:
                raise TaskManagementError("Parent task not found", status_code=404)
            if parent.project_id != target_project_id:
                raise TaskManagementError(
                    "Subtask parent must belong to the same project", status_code=400
                )
        if position is not None:
            next_sort_order = await sibling_rank(
                session, position, project_id=target_project_id,
                parent_id=parent_task_id, moving_id=task_id,
            )
        else:
            # Ordinary creation still prepends across visible projects for
            # top-level rows, or inside the current parent's children.
            sort_projects = [target_project_id]
            if parent_task_id is None:
                sort_projects = await self._get_accessible_project_ids(session, user_id) or sort_projects
            min_sort_result = await session.execute(
                select(func.min(Task.sort_order)).where(
                    Task.project_id.in_(sort_projects),
                    Task.parent_task_id == parent_task_id,
                    Task.deleted_at.is_(None),
                )
            )
            next_sort_order = float(min_sort_result.scalar_one_or_none() or 0) - 1

        try:
            task_metadata = normalize_task_agent_metadata(task_metadata)
        except ValueError as exc:
            raise TaskManagementError(str(exc), status_code=400) from exc
        task = Task(
            id=task_id or uuid4(),
            project_id=target_project_id,
            legacy_local_task_id=legacy_local_task_id,
            knowledge_node_id=knowledge_node_id,
            title=normalized_title,
            description=description,
            status=normalized_status,
            priority=normalized_priority,
            start_at=start_at,
            end_at=end_at,
            all_day=all_day,
            auto_close_on_due=bool(auto_close_on_due),
            reminder_offsets=normalized_reminders,
            notifications_enabled=bool(notifications_enabled),
            estimated_hours=estimated_hours,
            parent_task_id=parent_task_id,
            source=source,
            created_by=user_id,
            completed_at=datetime.utcnow() if normalized_status == "closed" else None,
            task_metadata=_strip_google_calendar_metadata(task_metadata),
            sort_order=next_sort_order,
        )
        session.add(task)
        await session.flush()

        # Verification provenance is request-local and server-authenticated;
        # never infer it from task titles or caller metadata.  The ledger row
        # and JSON marker are written in this same transaction.
        from ..verification_provenance import register_current_entity

        tagged_metadata = await register_current_entity(
            session,
            entity_type="task",
            entity_id=task.id,
            metadata=task.task_metadata,
        )
        if tagged_metadata is not None:
            task.task_metadata = tagged_metadata

        # Agent RunのContextVarに依存せず、呼び出し元で捕捉したRun IDを使う。
        # 参照登録はタスク作成と同じトランザクションに含める。
        await attach_agent_run_source_reference(
            session,
            task_id=task.id,
            project_id=target_project_id,
            user_id=user_id,
            agent_run_id=agent_run_id,
        )

        recurrence = await self._upsert_recurrence(
            session,
            task=task,
            recurrence_rrule=recurrence_rrule,
            timezone=recurrence_timezone,
        )
        await self._replace_assignees(
            session,
            task=task,
            assignee_ids=list(assignee_ids or []),
            assigned_by=user_id,
            assign_requester_when_empty=True,
        )
        if tag_ids:
            await self._replace_tags(session, task=task, tag_ids=tag_ids)
        await self._sync_repeat_tag(
            session, task=task, has_recurrence=recurrence is not None
        )
        await self._materialize_occurrences(
            session,
            task,
            recurrence_rrule=recurrence.rrule if recurrence else None,
            recurrence_end=recurrence.end_date if recurrence and recurrence.recur_forever is False else None,
            horizon_days=recurrence.horizon_days if recurrence else 90,
            skip_weekend=bool(recurrence.skip_weekend) if recurrence else False,
            skip_holiday=bool(recurrence.skip_holiday) if recurrence else False,
            skip_mode=recurrence.skip_mode if recurrence else None,
        )
        task_created_activity = await self._record_activity(
            session,
            task_id=task.id,
            activity_type="task_created",
            user_id=user_id,
            payload={
                "project_id": str(target_project_id),
                "status": normalized_status,
            },
        )

        if normalized_status == "closed":
            from ..knowledge_capture_candidate_service import (
                enqueue_for_completed_task,
            )

            activity_id = getattr(task_created_activity, "id", None)
            if not isinstance(activity_id, UUID):
                activity_id = None
            enqueue_kwargs = {"trigger_user_id": user_id}
            if activity_id is not None:
                enqueue_kwargs["task_activity_id"] = activity_id
            await enqueue_for_completed_task(session, task, **enqueue_kwargs)

        if commit:
            _assert_generation_mutation_allowed()
            await session.commit()
        task = await self._load_task(session, task.id)
        payload = task.to_dict()
        if commit:
            await self._broadcast("task_created", payload)
        return payload

    async def list_today_summary(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        project_id: Optional[UUID] = None,
        space_id: Optional[UUID] = None,
        browse_project_id: Optional[UUID | str] = None,
        browse_space_id: Optional[UUID | str] = None,
    ) -> list[dict[str, Any]]:
        """Return only Home fields, without loading task bodies, tags or histories."""
        project_ids = await self.resolve_read_project_ids(
            session,
            user_id=user_id,
            project_id=project_id,
            space_id=space_id,
            browse_project_id=browse_project_id,
            browse_space_id=browse_space_id,
        )
        if not project_ids:
            return []
        running = (
            select(TimeEntry.id)
            .where(
                TimeEntry.task_id == Task.id,
                TimeEntry.user_id == user_id,
                TimeEntry.ended_at.is_(None),
                TimeEntry.deleted_at.is_(None),
            )
            .exists()
        )
        stmt = (
            select(
                Task.id, Task.title, Task.priority, Task.status,
                Task.project_id, Project.name.label("project_name"),
                Task.start_at, Task.end_at, Task.all_day,
                Task.task_metadata["agent_triage_status"].as_string().label("triage"),
                running.label("running"),
            )
            .join(Project, Project.id == Task.project_id)
            .where(
                Task.project_id.in_(project_ids),
                Task.parent_task_id.is_(None),
                Task.deleted_at.is_(None),
                Task.archived_at.is_(None),
                Task.status.not_in(("closed", "done", "cancelled", "completed")),
                Project.deleted_at.is_(None),
                Project.is_completed.is_(False),
            )
            .order_by(Task.id)
        )
        rows = (await session.execute(stmt)).mappings().all()
        return [
            {
                "id": str(row["id"]),
                "project_id": str(row["project_id"]),
                "project_name": row["project_name"],
                "title": row["title"],
                "priority": row["priority"],
                "status": "open" if row["status"] == "todo" else row["status"],
                "start_at": row["start_at"].isoformat() if row["start_at"] else None,
                "end_at": row["end_at"].isoformat() if row["end_at"] else None,
                "all_day": row["all_day"],
                "running": row["running"],
                "triage": row["triage"],
            }
            for row in rows
        ]

    async def list_tasks(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        project_id: Optional[UUID] = None,
        space_id: Optional[UUID] = None,
        browse_project_id: Optional[UUID | str] = None,
        browse_space_id: Optional[UUID | str] = None,
        status: Optional[str] = None,
        assignee_id: Optional[UUID] = None,
        search: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        participating_project_ids = await self.resolve_read_project_ids(
            session,
            user_id=user_id,
            project_id=project_id,
            space_id=space_id,
            browse_project_id=browse_project_id,
            browse_space_id=browse_space_id,
        )

        if not participating_project_ids:
            return []

        stmt = (
            select(Task)
            .options(
                selectinload(Task.project),
                selectinload(Task.assignees).selectinload(TaskAssignee.user),
                selectinload(Task.recurrence_rule),
                selectinload(Task.task_tags).selectinload(TaskTag.tag),
            )
            .where(
                Task.project_id.in_(participating_project_ids),
                Task.archived_at.is_(None),
                Task.deleted_at.is_(None),
            )
            .order_by(
                Task.sort_order.asc().nulls_last(),
                Task.project_id.asc(),
                Task.parent_task_id.asc().nulls_first(),
                Task.created_at.asc(),
                Task.id.asc(),
            )
        )

        if status:
            normalized_filter = normalize_task_status(status)
            if normalized_filter == "open":
                stmt = stmt.where(Task.status.in_(("open", "todo")))
            else:
                stmt = stmt.where(Task.status == normalized_filter)
        if search:
            like_term = f"%{search.strip()}%"
            stmt = stmt.where(
                or_(Task.title.ilike(like_term), Task.description.ilike(like_term))
            )
        if assignee_id:
            stmt = stmt.join(TaskAssignee).where(TaskAssignee.user_id == assignee_id)

        result = await session.execute(stmt)
        return [task.to_dict() for task in result.scalars().unique().all()]

    async def list_tasks_for_chat(
        self, session, *, user_id, project_id=None, status=None, search=None,
        include_closed=False, limit=100, offset=0,
    ):
        from .effective_state import effective_states
        from ..work_intelligence import _CLOSED_TASK_STATUSES

        project_ids = await self.resolve_read_project_ids(
            session, user_id=user_id, project_id=project_id
        )
        empty = {"tasks": [], "recurring_waiting": [], "recurring_waiting_more": 0, "omitted_closed": 0, "has_more": False}
        if not project_ids:
            return empty
        stmt = (select(Task).options(
            selectinload(Task.project),
            selectinload(Task.assignees).selectinload(TaskAssignee.user),
            selectinload(Task.recurrence_rule),
            selectinload(Task.task_tags).selectinload(TaskTag.tag),
        ).where(Task.project_id.in_(project_ids), Task.archived_at.is_(None),
                Task.deleted_at.is_(None)).order_by(
            Task.sort_order.asc().nulls_last(), Task.project_id.asc(),
            Task.parent_task_id.asc().nulls_first(), Task.created_at.asc(), Task.id.asc()))
        if search:
            term = f"%{search.strip()}%"
            stmt = stmt.where(or_(Task.title.ilike(term), Task.description.ilike(term)))
        result = await session.execute(stmt)
        tasks = list(result.scalars().unique().all())
        from .due_completion import _auto_close_now
        now = _auto_close_now()
        states = await effective_states(session, tasks, now=now)
        active, waiting = [], []
        omitted = 0
        if status and status != "waiting_next_occurrence":
            # Accept the same spellings the other task reads accept (「done」→「closed」 …).
            status = normalize_task_status(status)
        for task in tasks:
            state = states[task.id]
            if status and state.status != status:
                continue
            closed = state.status.lower() in _CLOSED_TASK_STATUSES
            if closed and not (include_closed or status == "closed"):
                omitted += int(state.status == "closed")
                continue
            row = task.to_dict()
            row = {key: row[key] for key in (
                "id", "title", "priority", "parent_task_id", "start_at", "end_at",
                "completed_at", "created_at")}
            row["status"] = state.status
            due = task.end_at or task.start_at
            row["overdue"] = (state.current_occurrence_start_at is not None if state.is_recurring
                              else bool(not closed and due and due < now))
            row["assignees"] = [a.user.display_name or a.user.username for a in task.assignees if a.user]
            row["tags"] = [tt.tag.name for tt in task.task_tags if tt.tag]
            row["description_excerpt"] = self._task_candidate_snippet(task.description, max_len=240)
            if state.is_recurring:
                row["recurrence"] = state.recurrence(task.recurrence_rule)
                # The series row keeps the dates of its first turn; the dates that matter are in `recurrence`.
                for key in ("start_at", "end_at", "completed_at"):
                    row.pop(key, None)
            if state.status == "waiting_next_occurrence" and state.is_recurring:
                waiting.append((state.next_occurrence_at, row))
            else:
                date = state.current_occurrence_start_at if state.is_recurring else (task.start_at or task.end_at)
                active.append((date, row))
        active.sort(key=lambda item: (item[0] is None, item[0] or datetime.max))
        waiting.sort(key=lambda item: (item[0] is None, item[0] or datetime.max))
        limit = max(1, min(200, limit))
        offset = max(0, offset)
        return {"tasks": [row for _, row in active[offset:offset + limit]],
                "recurring_waiting": [row for _, row in waiting[:50]],
                "recurring_waiting_more": max(0, len(waiting) - 50),
                "omitted_closed": omitted, "has_more": len(active) > offset + limit}

    async def _compact_query(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        project_id: Optional[UUID] = None,
        space_id: Optional[UUID] = None,
        browse_project_id: Optional[UUID | str] = None,
        browse_space_id: Optional[UUID | str] = None,
        status: Optional[str] = None,
        priority: Optional[str] = None,
        unfinished: bool = False,
        hide_future: bool = False,
        overdue: bool = False,
        assignee_id: Optional[UUID] = None,
        search: Optional[str] = None,
        due_before: Optional[datetime] = None,
        updated_before: Optional[datetime] = None,
        schedule_from: Optional[datetime] = None,
        schedule_to: Optional[datetime] = None,
    ):
        from .list_filters import filter_dates, match_text

        project_ids = await self.resolve_read_project_ids(
            session,
            user_id=user_id,
            project_id=project_id,
            space_id=space_id,
            browse_project_id=browse_project_id,
            browse_space_id=browse_space_id,
        )
        if not project_ids:
            return None

        stmt = (
            select(Task)
            .join(Project, Project.id == Task.project_id)
            .where(
                Task.project_id.in_(project_ids),
                Task.archived_at.is_(None),
                Task.deleted_at.is_(None),
            )
        )
        if status:
            normalized_filter = normalize_task_status(status)
            if normalized_filter == "open":
                stmt = stmt.where(Task.status.in_(("open", "todo")))
            else:
                stmt = stmt.where(Task.status == normalized_filter)
        if priority:
            stmt = stmt.where(Task.priority == normalize_priority(priority))
        if search and search.strip():
            stmt = match_text(stmt, search.strip())
        stmt = filter_dates(stmt, unfinished=unfinished, hide_future=hide_future, overdue=overdue)
        if assignee_id:
            stmt = stmt.where(
                Task.id.in_(
                    select(TaskAssignee.task_id).where(
                        TaskAssignee.user_id == assignee_id
                    )
                )
            )
        if due_before is not None:
            stmt = stmt.where(Task.end_at.is_not(None), Task.end_at < due_before)
        if updated_before is not None:
            stmt = stmt.where(Task.updated_at < updated_before)
        return _calendar_window(stmt, schedule_from, schedule_to)

    async def count_tasks(self, session: AsyncSession, *, rules=None, day=None, **filters):
        from .counts import aggregate_counts

        stmt = await self._compact_query(session, **filters)
        return await aggregate_counts(session, stmt, rules, day)

    async def list_tasks_compact(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        timing: bool = False,
        filter_fields: bool = False,
        limit: int = 50,
        offset: int = 0,
        **filters,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return a bounded Task summary projection and one-row lookahead."""
        from .list_filters import page_timing

        stmt = await self._compact_query(session, user_id=user_id, **filters)
        if stmt is None:
            return [], False
        stmt = (
            stmt.add_columns(Project.name, func.substr(Task.description, 1, 241))
            .options(
                load_only(
                    Task.id,
                    Task.project_id,
                    Task.title,
                    Task.status,
                    Task.priority,
                    Task.all_day,
                    Task.start_at,
                    Task.end_at,
                    Task.updated_at,
                    Task.parent_task_id,
                ),
                selectinload(Task.recurrence_rule),
            )
            .order_by(
                Task.sort_order.asc().nulls_last(),
                Task.project_id.asc(),
                Task.parent_task_id.asc().nulls_first(),
                Task.created_at.asc(),
                Task.id.asc(),
            )
        )
        result = await session.execute(stmt.limit(limit + 1).offset(offset))
        rows = list(result.unique().all())
        has_more = len(rows) > limit
        page = rows[:limit]
        tasks = [row[0] for row in page]
        project_names = {task.id: project_name for task, project_name, _ in page}
        descriptions = {task.id: snippet for task, _, snippet in page}
        task_ids = [task.id for task in tasks]

        assignees_by_task: dict[UUID, list[dict[str, Any]]] = {
            task_id: [] for task_id in task_ids
        }
        tags_by_task: dict[UUID, list[dict[str, Any]]] = {
            task_id: [] for task_id in task_ids
        }
        if task_ids:
            assignee_ranked = (
                select(
                    TaskAssignee.task_id.label("task_id"),
                    TaskAssignee.user_id.label("user_id"),
                    User.display_name.label("display_name"),
                    User.username.label("username"),
                    func.row_number()
                    .over(
                        partition_by=TaskAssignee.task_id,
                        order_by=(
                            TaskAssignee.is_primary.desc(),
                            TaskAssignee.assigned_at.asc(),
                            TaskAssignee.user_id.asc(),
                        ),
                    )
                    .label("row_number"),
                )
                .join(User, User.id == TaskAssignee.user_id)
                .where(TaskAssignee.task_id.in_(task_ids))
            ).subquery()
            assignees = select(assignee_ranked).order_by(assignee_ranked.c.task_id, assignee_ranked.c.row_number)
            if not filter_fields:
                assignees = assignees.where(assignee_ranked.c.row_number <= 10)
            assignee_rows = await session.execute(assignees)
            for row in assignee_rows.mappings().all():
                assignees_by_task[row["task_id"]].append(
                    {
                        "id": str(row["user_id"]),
                        **({"user_id": str(row["user_id"])} if filter_fields else {}),
                        "display_name": row["display_name"],
                        "username": row["username"],
                    }
                )

            tag_ranked = (
                select(
                    TaskTag.task_id.label("task_id"),
                    Tag.id.label("tag_id"),
                    Tag.name.label("name"),
                    Tag.color.label("color"),
                    func.row_number()
                    .over(
                        partition_by=TaskTag.task_id,
                        order_by=(Tag.name.asc(), Tag.id.asc()),
                    )
                    .label("row_number"),
                )
                .join(Tag, Tag.id == TaskTag.tag_id)
                .where(TaskTag.task_id.in_(task_ids))
            ).subquery()
            tags = select(tag_ranked).order_by(tag_ranked.c.task_id, tag_ranked.c.row_number)
            if not filter_fields:
                tags = tags.where(tag_ranked.c.row_number <= 10)
            tag_rows = await session.execute(tags)
            for row in tag_rows.mappings().all():
                tags_by_task[row["task_id"]].append(
                    {
                        "id": str(row["tag_id"]),
                        "name": row["name"],
                        "color": row["color"],
                    }
                )
        from .effective_state import effective_states
        states = await effective_states(session, tasks)
        totals, running = await page_timing(session, user_id, task_ids) if timing else ({}, {})
        summaries = []
        for task in tasks:
            summaries.append(
                {
                    "id": str(task.id),
                    "title": task.title,
                    "status": "open" if task.status == "todo" else task.status,
                    "effective_status": states[task.id].status,
                    **({"recurrence": states[task.id].recurrence(task.recurrence_rule)} if states[task.id].is_recurring else {}),
                    "priority": task.priority,
                    "project_id": str(task.project_id),
                    "project_name": project_names.get(task.id),
                    **(states[task.id].display_dates(task) if filter_fields else {}),
                    **({"tracked_seconds": totals.get(task.id, 0),
                        "active_time_entry": running.get(task.id)} if timing else {}),
                    "parent_task_id": (
                        str(task.parent_task_id) if task.parent_task_id else None
                    ),
                    "all_day": bool(task.all_day),
                    "start_at": task.start_at.isoformat() if task.start_at else None,
                    "end_at": task.end_at.isoformat() if task.end_at else None,
                    "updated_at": task_audit_iso(task.updated_at),
                    "assignees": assignees_by_task.get(task.id, []),
                    "tags": tags_by_task.get(task.id, []),
                    "description_excerpt": self._task_candidate_snippet(
                        descriptions.get(task.id), max_len=240
                    ),
                }
            )
        return summaries, has_more

    @staticmethod
    def _task_candidate_snippet(description: str | None, *, max_len: int = 120) -> str:
        text = " ".join((description or "").split())
        if len(text) <= max_len:
            return text
        return text[: max_len - 1].rstrip() + "…"

    async def search_task_candidates(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        project_id: Optional[UUID] = None,
        space_id: Optional[UUID] = None,
        status: Optional[str] = None,
        assignee_id: Optional[UUID] = None,
        search: Optional[str] = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Return lightweight task candidates for agent duplicate checks."""
        participating_project_ids = await self._get_participating_project_ids(
            session, user_id
        )
        if project_id is not None:
            await self.require_project_permission(
                session, project_id=project_id, user_id=user_id, permission="read"
            )
            participating_project_ids = (
                [project_id]
                if project_id in participating_project_ids
                else []
            )
        elif space_id is not None:
            participating_project_ids = await self._filter_project_ids_by_space(
                session,
                project_ids=participating_project_ids,
                space_id=space_id,
            )

        if not participating_project_ids:
            return []

        bounded_limit = max(1, min(int(limit or 25), 50))
        normalized_status = normalize_task_status(status) if status else None

        async def refresh_projects() -> list[UUID]:
            """Re-resolve the exact operational scope before point cleanup."""

            current = await self._get_participating_project_ids(session, user_id)
            if project_id is not None:
                await self.require_project_permission(
                    session, project_id=project_id, user_id=user_id, permission="read"
                )
                return [project_id] if project_id in current else []
            if space_id is not None:
                return await self._filter_project_ids_by_space(
                    session, project_ids=current, space_id=space_id
                )
            return current

        def candidate_statement(*, ids: Sequence[str] | None = None, lexical: bool):
            statement = (
                select(Task)
                .options(
                    load_only(
                        Task.id,
                        Task.title,
                        Task.status,
                        Task.project_id,
                        Task.parent_task_id,
                        Task.updated_at,
                        Task.description, Task.start_at, Task.end_at, Task.all_day,
                    ),
                    selectinload(Task.recurrence_rule),
                )
                .where(
                    Task.project_id.in_(participating_project_ids),
                    Task.archived_at.is_(None),
                    Task.deleted_at.is_(None),
                )
            )
            if ids is not None:
                statement = statement.where(Task.id.in_([UUID(value) for value in ids]))
            if normalized_status:
                if normalized_status == "open":
                    statement = statement.where(Task.status.in_(("open", "todo")))
                else:
                    statement = statement.where(Task.status == normalized_status)
            if lexical and search:
                like_term = f"%{search.strip()}%"
                predicates = [
                    Task.title.ilike(like_term),
                    Task.description.ilike(like_term),
                ]
                try:
                    exact_id = UUID(search.strip())
                except (TypeError, ValueError, AttributeError):
                    exact_id = None
                if exact_id is not None:
                    predicates.append(Task.id == exact_id)
                statement = statement.where(or_(*predicates))
            if assignee_id:
                statement = statement.join(TaskAssignee).where(
                    TaskAssignee.user_id == assignee_id
                )
            if lexical:
                statement = statement.order_by(
                    Task.updated_at.desc(),
                    Task.sort_order.asc().nulls_last(),
                    Task.id.asc(),
                ).limit(bounded_limit)
            return statement.execution_options(populate_existing=True)

        semantic_ids: list[str] = []
        semantic_hashes: dict[str, str] = {}
        semantic_enabled = False
        task_index_service = None
        prefetched_lexical: list[Any] | None = None
        prefetched_scope: set[UUID] | None = None
        exact_skip = False
        if search:
            from ...rag.task_index import (
                TaskIndexError,
                get_task_index_service,
                task_content_hash,
                task_semantic_search_enabled,
            )

            semantic_enabled = task_semantic_search_enabled()
            if semantic_enabled and may_have_exact_match(search):
                # 完全一致で十分なら意味検索の推論を省略する。判定は
                # 参加プロジェクト（ACL・スコープ）適用後の文字検索結果に対して行う。
                prefetch_result = await session.execute(
                    candidate_statement(lexical=True)
                )
                prefetched_lexical = list(
                    prefetch_result.scalars().unique().all()
                )
                prefetched_scope = set(participating_project_ids)
                if exact_match_skip_reason(search, prefetched_lexical):
                    refreshed_scope = await refresh_projects()
                    if not refreshed_scope:
                        return []
                    if set(refreshed_scope) == prefetched_scope:
                        exact_skip = True
                    # スコープが変わった場合は省略せず通常のハイブリッド検索へ進む。
            if semantic_enabled and not exact_skip:
                task_index_service = get_task_index_service()
                scope_attempts = 2
                for scope_attempt in range(scope_attempts):
                    current_scope = list(participating_project_ids)
                    try:
                        semantic_hits = await task_index_service.search_task_hits(
                            session,
                            current_scope,
                            search=search,
                            status=normalized_status,
                            assignee_id=assignee_id,
                            limit=bounded_limit,
                            refresh_project_ids=refresh_projects,
                        )
                        semantic_ids = [hit.task_id for hit in semantic_hits]
                        semantic_hashes = {
                            hit.task_id: hit.content_hash for hit in semantic_hits
                        }
                    except TaskIndexError as exc:
                        logger.warning(
                            "Task semantic search failed (%s); falling back to lexical search.",
                            exc.code,
                        )
                        semantic_ids = []
                        semantic_hashes = {}
                        refreshed_scope = await refresh_projects()
                        if not refreshed_scope:
                            return []
                        participating_project_ids = refreshed_scope
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Task semantic search failed (%s); falling back to lexical search.",
                            type(exc).__name__,
                        )
                        semantic_ids = []
                        semantic_hashes = {}
                        refreshed_scope = await refresh_projects()
                        if not refreshed_scope:
                            return []
                        participating_project_ids = refreshed_scope
                        break

                    refreshed_scope = await refresh_projects()
                    if not refreshed_scope:
                        return []
                    if set(refreshed_scope) == set(current_scope):
                        participating_project_ids = refreshed_scope
                        break
                    participating_project_ids = refreshed_scope
                    if scope_attempt + 1 >= scope_attempts:
                        raise TaskManagementError(
                            "Taskの権限範囲が検索中に変化しました",
                            status_code=503,
                            detail={"code": "task_scope_changed"},
                        )
            elif not semantic_enabled:
                refreshed_scope = await refresh_projects()
                if not refreshed_scope:
                    return []
                participating_project_ids = refreshed_scope

        if (
            prefetched_lexical is not None
            and prefetched_scope == set(participating_project_ids)
        ):
            # 前倒しした文字検索を再利用する。最終再取得で現在の
            # スコープ・本文に対して再検証されるため、古い候補は残らない。
            lexical_tasks = prefetched_lexical
        else:
            lexical_result = await session.execute(candidate_statement(lexical=True))
            lexical_tasks = list(lexical_result.scalars().unique().all())
        semantic_tasks: list[Any] = []
        if semantic_ids:
            semantic_result = await session.execute(
                candidate_statement(ids=semantic_ids, lexical=False)
            )
            by_id = {
                str(task.id): task for task in semantic_result.scalars().unique().all()
            }
            semantic_tasks = [
                task for task_id in semantic_ids if (task := by_id.get(task_id))
            ]

        def exact_task(task: Any) -> bool:
            query = str(search or "").strip().casefold()
            if not query:
                return False
            task_id = str(task.id)
            return query in {
                task_id.casefold(),
                task_id.replace("-", "").casefold(),
            } or str(task.title or "").strip().casefold() == query

        ordered_tasks: list[Any] = []
        seen: set[str] = set()
        lexical_ids = {str(task.id) for task in lexical_tasks}
        ordered_sources = (
            [*[task for task in lexical_tasks if exact_task(task)], *semantic_tasks, *lexical_tasks]
            if semantic_ids
            else lexical_tasks
        )
        for task in ordered_sources:
            task_id = str(task.id)
            if task_id not in seen:
                seen.add(task_id)
                ordered_tasks.append(task)

        def lexical_matches(task: Any) -> bool:
            query = str(search or "").strip().casefold()
            if not query:
                return True
            task_id = str(task.id)
            return (
                query in str(task.title or "").casefold()
                or query in str(task.description or "").casefold()
                or query in {task_id.casefold(), task_id.replace("-", "").casefold()}
            )

        # Rehydrate the complete union under the scope immediately before
        # serialization.  A revoke during semantic encoding must not allow a
        # lexical exact hit to leak through the old project list.
        final_scope = await refresh_projects()
        if not final_scope:
            return []
        if set(final_scope) != set(participating_project_ids):
            raise TaskManagementError(
                "Taskの権限範囲が検索中に変化しました",
                status_code=503,
                detail={"code": "task_scope_changed"},
            )
        participating_project_ids = final_scope
        ordered_ids = [str(task.id) for task in ordered_tasks]
        if ordered_ids:
            final_result = await session.execute(
                candidate_statement(ids=ordered_ids, lexical=False)
            )
            final_by_id = {
                str(task.id): task for task in final_result.scalars().unique().all()
            }
            fresh_tasks: list[Any] = []
            for task_id in ordered_ids:
                task = final_by_id.get(task_id)
                if task is None:
                    continue
                if task_id in semantic_hashes:
                    # The vector was ranked using the query-time body.  If the
                    # row changed before final hydration, keep it only when
                    # the current text still independently satisfies lexical
                    # matching; otherwise drop the stale semantic candidate.
                    current_hash = task_content_hash(task.title, task.description)
                    if current_hash != semantic_hashes[task_id]:
                        if task_id not in lexical_ids or not lexical_matches(task):
                            continue
                if task_id in lexical_ids and not lexical_matches(task):
                    continue
                fresh_tasks.append(task)
            # Apply the public limit after stale semantic/lexical candidates
            # have been removed, so an old vector cannot crowd out a valid
            # lexical sibling from the union.
            ordered_tasks = fresh_tasks[:bounded_limit]
        last_scope = await refresh_projects()
        if not last_scope:
            return []
        if set(last_scope) != set(participating_project_ids):
            raise TaskManagementError(
                "Taskの権限範囲が検索中に変化しました",
                status_code=503,
                detail={"code": "task_scope_changed"},
            )

        from .effective_state import effective_states
        states = await effective_states(session, ordered_tasks)
        return [
            {
                "id": str(task.id),
                "title": task.title,
                "status": states[task.id].status,
                **({"recurrence": states[task.id].recurrence(task.recurrence_rule)} if states[task.id].is_recurring else {}),
                "project_id": str(task.project_id),
                "parent_task_id": (
                    str(task.parent_task_id) if task.parent_task_id else None
                ),
                "updated_at": (
                    task.updated_at.isoformat() if task.updated_at else None
                ),
                "start_at": (
                    task.start_at.isoformat() if getattr(task, "start_at", None) else None
                ),
                "end_at": (
                    task.end_at.isoformat() if getattr(task, "end_at", None) else None
                ),
                "snippet": self._task_candidate_snippet(task.description),
            }
            for task in ordered_tasks
        ]

    async def delete_task(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        task_id: UUID,
        expected_updated_at: Optional[datetime] = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Soft-delete a task tree and return its canonical tombstone.

        The operation is deliberately idempotent: a repeated request returns
        the existing root tombstone instead of creating a second batch.  Only
        rows which are still live participate in a new batch; pre-existing
        tombstones on children/occurrences remain untouched and therefore
        cannot be accidentally restored later.
        """

        # Serialize concurrent deletes of the same root.  Without a row lock,
        # two transactions can each mint a different batch while only one
        # update wins, leaving one caller with a non-existent restore batch.
        result = await session.execute(
            select(Task).where(Task.id == task_id).with_for_update()
        )
        task = result.scalar_one_or_none()
        if task is None:
            raise TaskManagementError("Task not found", status_code=404)
        await self.require_project_permission(
            session, project_id=task.project_id, user_id=user_id, permission="write"
        )
        fresh_result = await session.execute(
            select(Task.updated_at, Task.deleted_at, Task.deletion_batch_id).where(
                Task.id == task_id
            )
        )
        fresh_updated_at, fresh_deleted_at, fresh_batch_id = fresh_result.one()

        # A fresh tombstone is the canonical idempotent delete result.  It
        # wins over a stale caller version, and is read as a scalar tuple so
        # an older identity-map Task cannot hide a concurrent delete.
        if fresh_deleted_at is not None:
            payload = {
                "id": str(task.id),
                "task_id": str(task.id),
                "task_ids": [str(task.id)],
                "deleted_at": fresh_deleted_at.isoformat(),
                "deletion_batch_id": (
                    str(fresh_batch_id)
                    if fresh_batch_id
                    else None
                ),
                "idempotent": True,
            }
            if commit:
                await self._broadcast("task_deleted", payload)
            return payload
        if (
            expected_updated_at is not None
            and fresh_updated_at != expected_updated_at
        ):
            raise TaskManagementError(
                "Task was updated by another request",
                status_code=409,
                detail={"code": "task_cas_stale"},
            )

        task_ids = await self._collect_task_tree_ids(
            session,
            task.id,
            lock_rows=True,
        )
        deleted_at = datetime.utcnow()
        deletion_batch_id = uuid4()

        # Assign the same timestamp and batch to the live task tree.  Updating
        # ORM instances (rather than deleting rows) keeps all comments,
        # activities, references, dependencies and notification history
        # available during the restore window.
        await session.execute(
            update(Task)
            .where(Task.id.in_(task_ids), Task.deleted_at.is_(None))
            .values(
                deleted_at=deleted_at,
                deletion_batch_id=deletion_batch_id,
                updated_at=deleted_at,
            )
        )
        await session.execute(
            update(TaskOccurrence)
            .where(
                TaskOccurrence.task_id.in_(task_ids),
                TaskOccurrence.deleted_at.is_(None),
            )
            .values(
                deleted_at=deleted_at,
                deletion_batch_id=deletion_batch_id,
                updated_at=deleted_at,
            )
        )
        await session.execute(
            update(TimeEntry)
            .where(
                TimeEntry.task_id.in_(task_ids),
                TimeEntry.deleted_at.is_(None),
            )
            .values(
                deleted_at=deleted_at,
                deletion_batch_id=deletion_batch_id,
                updated_at=deleted_at,
                ended_at=func.coalesce(TimeEntry.ended_at, timer_now_db()),
            )
        )

        # Record audit metadata without making it a prerequisite for the
        # tombstone transaction.  The helper is best-effort by design and is
        # safe while the content-deletion migration rolls out.
        await self._append_task_deletion_audit(
            session,
            task_ids=task_ids,
            deletion_batch_id=deletion_batch_id,
            deleted_at=deleted_at,
            action="delete",
            actor_user_id=user_id,
            root_task_id=task.id,
            project_id=task.project_id,
        )
        await self._record_activity(
            session,
            task_id=task.id,
            activity_type="task_deleted",
            user_id=user_id,
            payload={
                "deletion_batch_id": str(deletion_batch_id),
                "deleted_at": deleted_at.isoformat(),
                "task_ids": [str(value) for value in task_ids],
            },
        )
        if commit:
            _assert_generation_mutation_allowed()
            await session.commit()
        payload = {
            "id": str(task.id),
            "task_id": str(task.id),
            "task_ids": [str(value) for value in task_ids],
            "deleted_at": deleted_at.isoformat(),
            "deletion_batch_id": str(deletion_batch_id),
            "idempotent": False,
        }
        if commit:
            await self._broadcast("task_deleted", payload)
        return payload

    async def restore_task(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        task_id: UUID,
        deletion_batch_id: Optional[UUID] = None,
        now: Optional[datetime] = None,
        commit: bool = True,
        after_commit: list[Callable[[], Any]] | None = None,
    ) -> dict[str, Any]:
        """Restore one exact, unexpired task-deletion batch.

        The root's current batch is authoritative.  An optional caller
        supplied id is accepted as an optimistic-concurrency guard; it must
        match exactly.  Rows that were already tombstoned by another batch
        are intentionally excluded from the restore update.
        """

        result = await session.execute(
            select(Task).where(Task.id == task_id).with_for_update()
        )
        root = result.scalar_one_or_none()
        if root is None:
            raise TaskManagementError("Task not found", status_code=404)
        await self.require_project_permission(
            session, project_id=root.project_id, user_id=user_id, permission="write"
        )

        if root.deleted_at is None:
            if deletion_batch_id is not None:
                raise TaskManagementError(
                    "Deletion batch does not match task", status_code=409
                )
            # Do not call ``to_dict`` here: an idempotent restore may be
            # reached with a minimally-loaded ORM row and async lazy
            # relationships would otherwise raise MissingGreenlet.
            return {
                "id": str(root.id),
                "task_id": str(root.id),
                "restored": False,
                "idempotent": True,
                "deleted_at": None,
                "deletion_batch_id": None,
            }

        batch_id = getattr(root, "deletion_batch_id", None)
        if batch_id is None:
            raise TaskManagementError(
                "Task deletion has no restorable batch", status_code=409
            )
        if deletion_batch_id is not None and deletion_batch_id != batch_id:
            raise TaskManagementError(
                "Deletion batch does not match task", status_code=409
            )

        current_time = now or datetime.utcnow()
        expiry = root.deleted_at + timedelta(days=_task_deletion_retention_days())
        if current_time >= expiry:
            raise TaskManagementError(
                "Task deletion restore window has expired",
                status_code=410,
                detail={
                    "code": "task_restore_expired",
                    "deleted_at": root.deleted_at.isoformat(),
                    "expires_at": expiry.isoformat(),
                },
            )

        deleted_at = root.deleted_at
        task_result = await session.execute(
            select(Task.id).where(
                Task.deletion_batch_id == batch_id,
                Task.deleted_at == deleted_at,
            )
        )
        task_ids = list(task_result.scalars().all())
        if root.id not in task_ids:
            raise TaskManagementError(
                "Deletion batch does not match task", status_code=409
            )

        # Old versions tombstoned active entries without ending them. Restore
        # these as stopped at their recorded deletion instant, never as a new
        # active timer. The mutation clock is UTC; timer columns are local.
        unfinished_result = await session.execute(
            select(TimeEntry).where(
                TimeEntry.task_id.in_(task_ids),
                TimeEntry.deletion_batch_id == batch_id,
                TimeEntry.deleted_at == deleted_at,
                TimeEntry.ended_at.is_(None),
            ).with_for_update()
        )
        unfinished_entries = list(unfinished_result.scalars().all())
        stopped_at = timer_db_datetime(deleted_at.replace(tzinfo=timezone.utc))
        for entry in unfinished_entries:
            if stopped_at < entry.started_at:
                raise TaskManagementError(
                    "Deleted timer ends before its start; correct its timestamps before restoring",
                    status_code=409,
                    detail={"code": "time_entry_restore_invalid_interval"},
                )
        for entry in unfinished_entries:
            entry.ended_at = stopped_at
        await session.flush()

        restored_at = current_time
        await session.execute(
            update(Task)
            .where(
                Task.id.in_(task_ids),
                Task.deletion_batch_id == batch_id,
                Task.deleted_at == deleted_at,
            )
            .values(
                deleted_at=None,
                deletion_batch_id=None,
                updated_at=restored_at,
            )
        )
        await session.execute(
            update(TaskOccurrence)
            .where(
                TaskOccurrence.task_id.in_(task_ids),
                TaskOccurrence.deletion_batch_id == batch_id,
                TaskOccurrence.deleted_at == deleted_at,
            )
            .values(
                deleted_at=None,
                deletion_batch_id=None,
                updated_at=restored_at,
            )
        )
        await session.execute(
            update(TimeEntry)
            .where(
                TimeEntry.task_id.in_(task_ids),
                TimeEntry.deletion_batch_id == batch_id,
                TimeEntry.deleted_at == deleted_at,
            )
            .values(
                deleted_at=None,
                deletion_batch_id=None,
                updated_at=restored_at,
            )
        )
        await self._record_activity(
            session,
            task_id=root.id,
            activity_type="task_restored",
            user_id=user_id,
            payload={
                "deletion_batch_id": str(batch_id),
                "restored_at": restored_at.isoformat(),
                "task_ids": [str(value) for value in task_ids],
            },
        )
        await self._append_task_deletion_audit(
            session,
            task_ids=task_ids,
            deletion_batch_id=batch_id,
            deleted_at=deleted_at,
            action="restore",
            actor_user_id=user_id,
            root_task_id=root.id,
            project_id=root.project_id,
            event_at=restored_at,
        )
        if commit:
            _assert_generation_mutation_allowed()
            await session.commit()
        else:
            await session.flush()
        payload = {
            "id": str(root.id),
            "task_id": str(root.id),
            "task_ids": [str(value) for value in task_ids],
            "deletion_batch_id": str(batch_id),
            "restored_at": restored_at.isoformat(),
            "restored": True,
            "idempotent": False,
        }
        if after_commit is not None:
            after_commit.append(
                lambda payload=payload: self._broadcast("task_restored", payload)
            )
        else:
            await self._broadcast("task_restored", payload)
        return payload

    async def purge_deleted_task_ids(
        self,
        session: AsyncSession,
        *,
        task_ids: Iterable[UUID | str],
        expected_deletion_batch_id: UUID | str | None = None,
        expected_batch_ids: Mapping[UUID | str, UUID | str] | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Permanently remove an explicitly approved set of task tombstones.

        Unlike :meth:`purge_expired_task_deletions`, this method never scans
        for expired rows.  The caller must provide the exact task UUIDs that
        were selected by an evidence-backed cleanup manifest.  Every selected
        row is locked and checked again in the same transaction; a caller may
        supply one expected batch id for the complete set or a mapping keyed
        by task UUID.  A stale/live/mismatched row fails closed before any
        dependent rows are changed.  Missing rows are treated as an idempotent
        retry because a previous invocation may already have purged them.

        The deletion order intentionally mirrors the canonical retention
        helper.  All task-owned rows are removed explicitly before the task
        rows themselves, while the content-deletion ledger receives a
        ``purged`` event so sync clients can converge after the physical row
        disappears.
        """

        # ``task_ids`` is an iterable so callers can pass a manifest generator,
        # but strings must never be interpreted as an iterable of characters.
        if task_ids is None:  # type: ignore[comparison-overlap]
            raw_task_ids: list[Any] = []
        elif isinstance(task_ids, (str, bytes)):
            raw_task_ids = [task_ids]
        else:
            raw_task_ids = list(task_ids)

        def _normalize_uuid(value: Any, field_name: str) -> UUID:
            try:
                return value if isinstance(value, UUID) else UUID(str(value))
            except (TypeError, ValueError, AttributeError) as exc:
                raise TaskManagementError(
                    f"{field_name} must be a valid UUID", status_code=400
                ) from exc

        normalized_task_ids: list[UUID] = []
        seen_task_ids: set[UUID] = set()
        for raw_task_id in raw_task_ids:
            task_id = _normalize_uuid(raw_task_id, "task_ids")
            if task_id in seen_task_ids:
                continue
            seen_task_ids.add(task_id)
            normalized_task_ids.append(task_id)

        expected_batch: UUID | None = None
        if expected_deletion_batch_id is not None:
            expected_batch = _normalize_uuid(
                expected_deletion_batch_id, "expected_deletion_batch_id"
            )

        expected_by_task: dict[UUID, UUID] | None = None
        if expected_batch_ids is not None:
            if not isinstance(expected_batch_ids, Mapping):
                raise TaskManagementError(
                    "expected_batch_ids must be a mapping", status_code=400
                )
            if expected_batch is not None:
                raise TaskManagementError(
                    "Provide either expected_deletion_batch_id or expected_batch_ids",
                    status_code=400,
                )
            expected_by_task = {}
            for raw_task_id, raw_batch_id in expected_batch_ids.items():
                expected_by_task[_normalize_uuid(raw_task_id, "expected_batch_ids")] = (
                    _normalize_uuid(raw_batch_id, "expected_batch_ids")
                )

        empty_result = {
            "purged_batches": 0,
            "purged_tasks": 0,
            "task_ids": [],
            "missing_task_ids": [str(task_id) for task_id in normalized_task_ids],
            "skipped_task_ids": [],
            "idempotent": True,
        }
        if not normalized_task_ids:
            return empty_result

        # Lock exactly the rows named by the manifest.  Do not replace this
        # with a batch/retention query: a batch can contain legitimate rows
        # outside the approved one-time cleanup scope.
        result = await session.execute(
            select(Task)
            .where(Task.id.in_(normalized_task_ids))
            .with_for_update()
        )
        selected_rows = list(result.scalars().all())
        selected_by_id: dict[UUID, Task] = {}
        for row in selected_rows:
            row_id = _normalize_uuid(getattr(row, "id", None), "task.id")
            # A primary-key result cannot contain duplicates, but retaining the
            # first row makes lightweight test doubles and unusual adapters
            # deterministic without widening the deletion scope.
            selected_by_id.setdefault(row_id, row)

        missing_task_ids = [
            task_id for task_id in normalized_task_ids if task_id not in selected_by_id
        ]
        eligible_rows: list[Task] = []
        skipped_task_ids: list[UUID] = []
        for task_id in normalized_task_ids:
            row = selected_by_id.get(task_id)
            if row is None:
                continue

            deleted_at = getattr(row, "deleted_at", None)
            deletion_batch_id = getattr(row, "deletion_batch_id", None)
            if deleted_at is None or deletion_batch_id is None:
                raise TaskManagementError(
                    "Task is not a restorable deletion tombstone",
                    status_code=409,
                )
            actual_batch = _normalize_uuid(
                deletion_batch_id, "task.deletion_batch_id"
            )

            if expected_batch is not None and actual_batch != expected_batch:
                raise TaskManagementError(
                    "Deletion batch does not match task", status_code=409
                )
            if expected_by_task is not None:
                expected_for_task = expected_by_task.get(task_id)
                if expected_for_task is None or actual_batch != expected_for_task:
                    raise TaskManagementError(
                        "Deletion batch does not match task", status_code=409
                    )

            eligible_rows.append(row)

        # Parent/child deletion is the one self-referential edge that can
        # cascade outside the explicit manifest.  Refuse a partial tree rather
        # than allowing a database-level ON DELETE CASCADE to remove an
        # unapproved child.  ``with_for_update`` serializes an existing child
        # against concurrent task writers in the maintenance transaction.
        eligible_ids = [row.id for row in eligible_rows]
        if eligible_ids:
            child_result = await session.execute(
                select(Task.id, Task.parent_task_id)
                .where(Task.parent_task_id.in_(eligible_ids))
                .with_for_update()
            )
            child_rows = list(child_result.all())
            eligible_id_set = set(eligible_ids)
            for child_id, _parent_id in child_rows:
                child_uuid = _normalize_uuid(child_id, "task.id")
                if child_uuid not in eligible_id_set:
                    raise TaskManagementError(
                        "Task purge requires the complete deleted task tree",
                        status_code=409,
                    )

        if not eligible_rows:
            return {
                "purged_batches": 0,
                "purged_tasks": 0,
                "task_ids": [],
                "missing_task_ids": [str(task_id) for task_id in missing_task_ids],
                "skipped_task_ids": [str(task_id) for task_id in skipped_task_ids],
                "idempotent": True,
            }

        # Keep the audit event's timestamp stable across all selected batches.
        event_at = datetime.utcnow()
        rows_by_batch: dict[UUID, list[Task]] = {}
        for row in eligible_rows:
            batch_id = _normalize_uuid(row.deletion_batch_id, "task.deletion_batch_id")
            rows_by_batch.setdefault(batch_id, []).append(row)

        # The shared task-deletion ledger is the durable sync source once the
        # physical Task row is gone.  Preserve one event per task and retain
        # its project scope for mobile/general sync queries.
        for batch_id, batch_rows in rows_by_batch.items():
            batch_task_ids = [row.id for row in batch_rows]
            batch_deleted_at = min(
                (row.deleted_at for row in batch_rows if row.deleted_at is not None),
                default=event_at,
            )
            batch_project_ids = {
                getattr(row, "project_id", None)
                for row in batch_rows
                if getattr(row, "project_id", None) is not None
            }
            project_id = (
                next(iter(batch_project_ids), None)
                if len(batch_project_ids) == 1
                else None
            )
            batch_id_set = set(batch_task_ids)
            root_task_id = next(
                (
                    row.id
                    for row in batch_rows
                    if getattr(row, "parent_task_id", None) not in batch_id_set
                ),
                batch_task_ids[0],
            )
            await self._append_task_deletion_audit(
                session,
                task_ids=batch_task_ids,
                deletion_batch_id=batch_id,
                deleted_at=batch_deleted_at,
                action="purge",
                root_task_id=root_task_id,
                project_id=project_id,
                event_at=event_at,
            )

        await self._remove_task_supertags_for_deleted_tasks(session, eligible_ids)

        # Keep this order aligned with purge_expired_task_deletions.  In
        # particular NotificationDelivery and TimeEntry rows may reference a
        # TaskOccurrence, so both are removed before occurrences themselves.
        # Include occurrence-only deliveries as older rows may not have a
        # task_id populated.
        occurrence_ids = select(TaskOccurrence.id).where(
            TaskOccurrence.task_id.in_(eligible_ids)
        )
        await session.execute(
            delete(NotificationDelivery).where(
                or_(
                    NotificationDelivery.task_id.in_(eligible_ids),
                    NotificationDelivery.occurrence_id.in_(occurrence_ids),
                )
            )
        )
        await session.execute(
            delete(TimeEntry).where(
                or_(
                    TimeEntry.task_id.in_(eligible_ids),
                    TimeEntry.occurrence_id.in_(occurrence_ids),
                )
            )
        )
        await session.execute(
            delete(TaskOccurrence).where(TaskOccurrence.task_id.in_(eligible_ids))
        )
        await session.execute(
            delete(TaskDependency).where(
                or_(
                    TaskDependency.task_id.in_(eligible_ids),
                    TaskDependency.depends_on_task_id.in_(eligible_ids),
                )
            )
        )
        await session.execute(
            delete(TaskActivity).where(TaskActivity.task_id.in_(eligible_ids))
        )
        await session.execute(
            delete(TaskRecurrenceRule).where(TaskRecurrenceRule.task_id.in_(eligible_ids))
        )
        await session.execute(
            delete(TaskRecurrenceScheduleSegment).where(
                TaskRecurrenceScheduleSegment.task_id.in_(eligible_ids)
            )
        )
        await session.execute(
            delete(TaskSchedulePlacement).where(
                TaskSchedulePlacement.task_id.in_(eligible_ids)
            )
        )
        await session.execute(
            delete(TaskComment).where(TaskComment.task_id.in_(eligible_ids))
        )
        await session.execute(
            delete(TaskAttachment).where(TaskAttachment.task_id.in_(eligible_ids))
        )
        await session.execute(
            delete(TaskReference).where(TaskReference.task_id.in_(eligible_ids))
        )
        await session.execute(
            delete(TaskRelation).where(
                or_(
                    TaskRelation.task_a_id.in_(eligible_ids),
                    TaskRelation.task_b_id.in_(eligible_ids),
                )
            )
        )
        await session.execute(
            delete(TaskAppLink).where(TaskAppLink.task_id.in_(eligible_ids))
        )
        await session.execute(delete(TaskTag).where(TaskTag.task_id.in_(eligible_ids)))
        await session.execute(
            delete(TaskAssignee).where(TaskAssignee.task_id.in_(eligible_ids))
        )

        # Detach the self-reference before deleting rows.  The complete-tree
        # guard above ensures this cannot silently cascade into an unapproved
        # child task.
        await session.execute(
            update(Task)
            .where(Task.id.in_(eligible_ids))
            .values(parent_task_id=None)
        )
        await session.execute(delete(Task).where(Task.id.in_(eligible_ids)))

        if commit:
            _assert_generation_mutation_allowed()
            await session.commit()

        purged_task_ids = [str(task_id) for task_id in eligible_ids]
        return {
            "purged_batches": len(rows_by_batch),
            "purged_tasks": len(eligible_ids),
            "task_ids": purged_task_ids,
            "missing_task_ids": [str(task_id) for task_id in missing_task_ids],
            "skipped_task_ids": [str(task_id) for task_id in skipped_task_ids],
            "idempotent": False,
        }

    async def _remove_task_supertags_for_deleted_tasks(
        self,
        session: AsyncSession,
        task_ids: list[UUID],
    ) -> None:
        if not task_ids:
            return
        linked_node_ids = select(Task.knowledge_node_id).where(
            Task.id.in_(task_ids),
            Task.knowledge_node_id.is_not(None),
        )
        task_tag_ids = select(KnowledgeSupertag.id).where(
            KnowledgeSupertag.system_key == "task"
        )
        await session.execute(
            delete(KnowledgeNodeSupertag).where(
                KnowledgeNodeSupertag.node_id.in_(linked_node_ids),
                KnowledgeNodeSupertag.supertag_id.in_(task_tag_ids),
            )
        )

    async def reorder_tasks(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        project_id: UUID,
        task_ids: list[UUID],
    ) -> None:
        await self.require_project_permission(
            session, project_id=project_id, user_id=user_id, permission="write"
        )
        await self._lock_project_acl_for_task_write(
            session, project_ids=(project_id,), user_id=user_id
        )
        result = await session.execute(
            select(Task.id).where(
                Task.project_id == project_id,
                Task.parent_task_id.is_(None),
                Task.deleted_at.is_(None),
            ).order_by(Task.id).with_for_update()
        )
        top_level_ids = set(result.scalars().all())
        requested_ids = set(task_ids)
        if top_level_ids != requested_ids:
            raise TaskManagementError(
                "task_ids must include every top-level task in the project",
                status_code=409,
            )

        for index, task_id in enumerate(task_ids):
            await session.execute(
                update(Task)
                .where(
                    Task.id == task_id,
                    Task.project_id == project_id,
                    Task.parent_task_id.is_(None),
                )
                .values(sort_order=float(index))
            )
        _assert_generation_mutation_allowed()
        await session.commit()

    async def reorder_tasks_global(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        task_ids: list[UUID],
    ) -> None:
        """ALL 表示のトップレベルタスク並び替え（プロジェクト横断）。

        Web BFF の POST /api/tasks/reorder と同じ契約:
        - 重複は除去し、トップレベルかつ未削除のタスクのみ許可
        - 対象タスクが属する全プロジェクトに write 権限が必要
        """
        unique_ids: list[UUID] = []
        seen: set[UUID] = set()
        for task_id in task_ids:
            if task_id in seen:
                continue
            seen.add(task_id)
            unique_ids.append(task_id)
        if not unique_ids:
            return

        result = await session.execute(
            select(Task).where(
                Task.id.in_(unique_ids),
                Task.parent_task_id.is_(None),
                Task.deleted_at.is_(None),
            )
        )
        tasks_by_id = {task.id: task for task in result.scalars().all()}
        if len(tasks_by_id) != len(unique_ids):
            raise TaskManagementError(
                "task_ids contains a non top-level or missing task",
                status_code=400,
            )

        projects = {task.project_id for task in tasks_by_id.values()}
        for project_id in projects:
            await self.require_project_permission(
                session, project_id=project_id, user_id=user_id, permission="write"
            )
        await self._lock_project_acl_for_task_write(
            session, project_ids=projects, user_id=user_id
        )
        # Global reorder shares the project lock order with anchor insertion.
        # Validate again after waiting, as a task could have moved since the
        # initial lookup. Never update a project outside the locked ACL set.
        result = await session.execute(
            select(Task).where(
                Task.id.in_(unique_ids), Task.project_id.in_(projects),
                Task.parent_task_id.is_(None), Task.deleted_at.is_(None),
            ).order_by(Task.id).with_for_update().execution_options(populate_existing=True)
        )
        tasks_by_id = {task.id: task for task in result.scalars().all()}
        if len(tasks_by_id) != len(unique_ids):
            raise TaskManagementError("Task order changed", status_code=409)

        for index, task_id in enumerate(unique_ids):
            tasks_by_id[task_id].sort_order = float(index)
        _assert_generation_mutation_allowed()
        await session.commit()

    async def get_task(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        task_id: UUID,
        browse_project_id: Optional[UUID | str] = None,
        browse_space_id: Optional[UUID | str] = None,
        panel: bool = False,
    ) -> dict[str, Any]:
        task = await self._load_task(session, task_id, include_activities=not panel)
        scoped_project_ids: list[UUID] | None = None
        if browse_project_id is not None or browse_space_id is not None:
            # Resolve the explicit target before checking the task's project ACL
            # so an out-of-scope/inaccessible task is consistently indistinguishable
            # from a missing task (404), rather than leaking a 403.
            scoped_project_ids = await self.resolve_browse_project_ids(
                session,
                user_id=user_id,
                browse_project_id=browse_project_id,
                browse_space_id=browse_space_id,
            )
            if task.project_id not in scoped_project_ids:
                raise TaskManagementError("Task not found", status_code=404)
        await self.require_project_permission(
            session, project_id=task.project_id, user_id=user_id, permission="read"
        )

        result = task.to_dict()
        from .effective_state import effective_states
        state = (await effective_states(session, [task]))[task.id]
        result["effective_status"] = state.status
        if state.is_recurring:
            result["recurrence"] = state.recurrence(task.recurrence_rule)
        result["comments"] = [comment.to_dict() for comment in task.comments]
        if not panel:
            result["activities"] = [activity.to_dict() for activity in task.activities]
        result["occurrences"] = [
            occurrence.to_dict()
            for occurrence in sorted(task.occurrences, key=lambda item: item.start_at)
            if occurrence.deleted_at is None
        ]
        # Keep task detail entries on the same timer serializer as
        # list/active/start/stop responses (including explicit API offsets and
        # original_* metadata normalization).
        result["time_entries"] = [
            self._build_time_entry_payload(entry)
            for entry in task.time_entries
            if entry.deleted_at is None
        ]
        # The loaded time entries already carry the authorized Task, user and
        # occurrence. Derive the active timer from the same snapshot.
        result["active_time_entry"] = next((
            item for item in result["time_entries"]
            if item.get("ended_at") is None and str(item.get("user_id")) == str(user_id)
        ), None)
        result["subtasks"] = await self._subtask_payloads(session, task.id)
        return result

    async def _subtask_payloads(self, session: AsyncSession, parent_id: UUID) -> list[dict[str, Any]]:
        """Web の Task 詳細（Next.js）と同じ条件・並びで、削除されていない子の Task を返す。"""
        rows = (await session.execute(
            select(Task)
            .options(
                selectinload(Task.recurrence_rule),
                selectinload(Task.project),
                selectinload(Task.assignees),
                selectinload(Task.task_tags).selectinload(TaskTag.tag),
            )
            .where(Task.parent_task_id == parent_id, Task.deleted_at.is_(None))
            .order_by(Task.sort_order.asc().nulls_last(), Task.created_at.asc(), Task.id.asc())
        )).scalars().all()
        if not rows:
            return []
        from .effective_state import effective_states
        states = await effective_states(session, rows)
        payloads = []
        for child in rows:
            item = child.to_dict()
            item["effective_status"] = states[child.id].status
            item["assignees"] = []
            item["tags"] = []
            item["active_time_entry"] = None
            item["subtasks"] = []
            item["has_recurrence"] = child.recurrence_rule is not None
            payloads.append(item)
        return payloads

    async def update_task(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        task_id: UUID,
        updates: dict[str, Any],
        close_incomplete_subtasks: bool = False,
        position: SiblingPosition | None = None,
        expected_updated_at: Optional[datetime] = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        requested_status = updates.get("status")
        is_close_request = (
            requested_status is not None
            and normalize_task_status(str(requested_status)) == "closed"
        )
        # Never take the task row lock before the project advisory lock.  Move
        # callers (REST, sync, and the agent tool) all use
        # ``prepare_task_project_move`` which acquires the sorted project lock
        # namespace first, avoiding a move/dependency/schedule deadlock.
        task = await self._load_task(
            session, task_id, include_deleted=expected_updated_at is not None
        )
        # A few legacy callers provide a lightweight task double only through
        # ``_load_task_for_update`` for close requests. Keep that compatibility
        # path while real ORM tasks always carry ``project_id`` and therefore
        # still follow the advisory-lock-first move path below.
        if is_close_request and not hasattr(task, "project_id"):
            task = await self._load_task_for_update(session, task_id)
        await self.require_project_permission(
            session, project_id=task.project_id, user_id=user_id, permission="write"
        )

        target_project_id = task.project_id
        if "project_id" in updates and updates["project_id"] is not None:
            target_project_id = await self._resolve_project_id(
                session,
                user_id=user_id,
                project_id=updates["project_id"],
                require_write=True,
            )
        await self._lock_project_acl_for_task_write(
            session,
            project_ids=(task.project_id, target_project_id),
            user_id=user_id,
            require_read=(
                position is not None
                or updates.get("tag_ids") is not None
                or target_project_id != task.project_id
            ),
        )
        if isinstance(session, AsyncSession):
            # Every ORM write must lock the Task only after the project
            # advisory/ACL rows above.  Title-only updates used to rely on the
            # initial identity read and therefore flushed a Task row while a
            # concurrent TS/Python writer held the opposite Project/Task lock
            # order.  Taking the row lock unconditionally also serializes the
            # Docs-node binding path without orphaning a concurrently-created
            # node.
            locked_task = await self._load_task_for_update(
                session,
                task_id,
                include_deleted=expected_updated_at is not None,
            )
            if expected_updated_at is not None:
                fresh_result = await session.execute(
                    select(Task.updated_at, Task.deleted_at).where(Task.id == task_id)
                )
                fresh_updated_at, fresh_deleted_at = fresh_result.one()
                if fresh_deleted_at is not None or fresh_updated_at != expected_updated_at:
                    raise TaskManagementError(
                        "Task was updated by another request",
                        status_code=409,
                        detail={"code": "task_cas_stale"},
                    )
            if locked_task.project_id != task.project_id:
                raise TaskManagementError(
                    "TaskのProjectが同時変更されたため更新できません",
                    status_code=409,
                )
            requested_binding = self._coerce_uuid(updates.get("knowledge_node_id"))
            locked_binding = self._coerce_uuid(locked_task.knowledge_node_id)
            prior_binding = self._coerce_uuid(task.knowledge_node_id)
            if (
                locked_binding != prior_binding
                and locked_binding != requested_binding
            ):
                raise TaskManagementError(
                    "TaskのDocs node bindingが同時変更されたため更新できません",
                    status_code=409,
                )
            task = locked_task
            if "project_id" not in updates or updates.get("project_id") is None:
                target_project_id = task.project_id
        project_will_change = target_project_id != task.project_id
        requested_parent_id = (
            updates.get("parent_task_id")
            if "parent_task_id" in updates
            else (None if project_will_change else task.parent_task_id)
        )
        if position is not None:
            if task.archived_at is not None:
                raise TaskManagementError("アーカイブ済みのタスクは移動できません。", status_code=409)
            rank = await sibling_rank(
                session, position, project_id=target_project_id,
                parent_id=requested_parent_id, moving_id=task_id,
            )
            # Reordering alone must not rewrite recurrence, calendar or tags.
            if (
                not project_will_change and requested_parent_id == task.parent_task_id
                and set(updates) <= {"parent_task_id", "project_id"}
            ):
                task.sort_order = rank
                task.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
                if commit:
                    _assert_generation_mutation_allowed()
                    await session.commit()
                else:
                    await session.flush()
                task = await self._load_task(session, task_id, populate_existing=True)
                payload = {**task.to_dict(), "position_only": True}
                if commit:
                    await self._broadcast("task_updated", payload)
                return payload
        locked_parent: Task | None = None
        if not project_will_change and "parent_task_id" in updates:
            # Same-project reparenting must use the same advisory-lock-first
            # protocol as project moves.  The helper re-reads both rows after
            # locking and rejects a parent whose project changed meanwhile.
            task, locked_parent = await prepare_task_parent_update(
                session,
                task_id=task.id,
                expected_project_id=task.project_id,
                target_parent_task_id=requested_parent_id,
            )
        if is_close_request and not project_will_change:
            # Same-project closes retain the historical confirmation semantics,
            # but acquire the parent row lock before touching its children.
            task = await self._load_task_for_update(session, task_id)

        # A card may update its own Task. That is not a new request, so a due date does not start it again.
        from ..turn_context import get_turn_context

        own_card = None
        if job_id := get_turn_context().job_id:
            from ...memory.models import KanbanCard
            from ..kanban_attempts import launch_id
            try:
                own_card = await session.get(KanbanCard, UUID(str(job_id)))
            except ValueError:
                pass
        if own_card is not None and (own_card.task_id != task.id or own_card.options.get("launch") != launch_id(task)):
            own_card = None

        incomplete_children: list[Task] = []
        if is_close_request and not project_will_change:
            children_result = await session.execute(
                select(Task)
                .where(
                    Task.parent_task_id == task.id,
                    Task.deleted_at.is_(None),
                )
                .with_for_update()
            )
            direct_children = list(children_result.scalars().all())
            incomplete_children = [
                child
                for child in direct_children
                if normalize_task_status(child.status) != "closed"
            ]
            for project_id in {
                child.project_id for child in incomplete_children
            }:
                await self.require_project_permission(
                    session,
                    project_id=project_id,
                    user_id=user_id,
                    permission="write",
                )
            if incomplete_children and not close_incomplete_subtasks:
                subtasks = [
                    {
                        "id": str(child.id),
                        "title": child.title,
                        "status": normalize_task_status(child.status),
                    }
                    for child in incomplete_children
                ]
                raise TaskManagementError(
                    "未完了のサブタスクがあります",
                    status_code=409,
                    detail={
                        "code": "incomplete_subtasks_confirmation_required",
                        "detail": "未完了のサブタスクがあります",
                        "incomplete_subtasks": subtasks,
                    },
                )

        previous_task_status = normalize_task_status(task.status)
        parent_was_closed = previous_task_status == "closed"
        completion_time = datetime.utcnow()

        next_knowledge_node_id = (
            updates.get("knowledge_node_id")
            if "knowledge_node_id" in updates
            else task.knowledge_node_id
        )
        if (
            next_knowledge_node_id is not None
            and ("knowledge_node_id" in updates or "project_id" in updates)
        ):
            await self._validate_knowledge_node_binding(
                session,
                knowledge_node_id=next_knowledge_node_id,
                task_project_id=target_project_id,
                user_id=user_id,
            )
        if updates.get("tag_ids") is not None:
            await self._validate_project_tags(
                session, project_id=target_project_id, tag_ids=list(updates["tag_ids"])
            )
        elif project_will_change:
            existing_tag_ids = await session.execute(
                select(TaskTag.tag_id).where(TaskTag.task_id == task.id)
            )
            await self._validate_project_tags(
                session,
                project_id=target_project_id,
                tag_ids=list(existing_tag_ids.scalars().all()),
            )
        if project_will_change:
            task, target_parent = await prepare_task_project_move(
                session,
                task_id=task.id,
                expected_project_id=task.project_id,
                target_project_id=target_project_id,
                target_parent_task_id=requested_parent_id,
            )
            if task.knowledge_node_id is not None:
                # A Project move must never leave a Docs-bound task pointing
                # at the old Project's node.  The helper above re-reads the
                # locked Task after the advisory Project locks, so this also
                # rejects a binding that raced in after the initial
                # validation (including an explicit unbind payload).
                raise TaskManagementError(
                    "Docs連携済みタスクは先にDocs連携を解除してからProjectを変更してください",
                    status_code=409,
                )
            locked_parent = target_parent
            if requested_parent_id is not None:
                task.parent_task_id = target_parent.id if target_parent else None
            # Moving a task with no explicit parent clears its existing parent
            # in the same transaction (the invariant helper has already done
            # so while the task row is locked).
        if "project_id" in updates and updates["project_id"] is not None:
            task.project_id = target_project_id

        if "title" in updates and updates["title"] is not None:
            task.title = _normalize_task_title(str(updates["title"]))
        if "description" in updates:
            task.description = updates["description"]
        if "knowledge_node_id" in updates:
            task.knowledge_node_id = updates["knowledge_node_id"]
        if "status" in updates and updates["status"] is not None:
            task.status = normalize_task_status(updates["status"])
            if task.status == "closed":
                if not parent_was_closed or task.completed_at is None:
                    task.completed_at = completion_time
            else:
                task.completed_at = None
        if "priority" in updates and updates["priority"] is not None:
            task.priority = normalize_priority(updates["priority"])
        # The tool carries date-only intent into the locked transaction: compute
        # the shift from the current row, not a potentially stale pre-lock read.
        shift_to = updates.get("_date_only_shift_to")
        if shift_to is not None:
            # All-day end timestamps are exclusive, so the named deadline
            # is the preceding calendar day.
            end_anchor = updates.get("_date_only_shift_anchor") == "end"
            anchor = (task.end_at if end_anchor else task.start_at) or task.start_at or task.end_at
            if anchor is not None:
                anchor_date = anchor.date()
                if end_anchor and task.all_day and task.end_at is not None:
                    anchor_date -= timedelta(days=1)
                delta = shift_to.date() - anchor_date
                updates["start_at"] = task.start_at + delta if task.start_at is not None else None
                updates["end_at"] = task.end_at + delta if task.end_at is not None else None
                updates["all_day"] = task.all_day
        if "start_at" in updates:
            task.start_at = updates["start_at"]
        if "end_at" in updates:
            task.end_at = updates["end_at"]
        if "all_day" in updates and updates["all_day"] is not None:
            task.all_day = bool(updates["all_day"])
        if "auto_close_on_due" in updates and updates["auto_close_on_due"] is not None:
            task.auto_close_on_due = bool(updates["auto_close_on_due"])
        if (
            "notifications_enabled" in updates
            and updates["notifications_enabled"] is not None
        ):
            task.notifications_enabled = bool(updates["notifications_enabled"])
        if "reminder_offsets" in updates and updates["reminder_offsets"] is not None:
            task.reminder_offsets = _ensure_reminder_offsets(
                updates["reminder_offsets"],
                default=[],
            )
        if "estimated_hours" in updates:
            task.estimated_hours = updates["estimated_hours"]
        if "parent_task_id" in updates:
            next_parent_id = updates["parent_task_id"]
            if next_parent_id == task.id:
                raise TaskManagementError("Task cannot be its own parent", status_code=400)
            if next_parent_id is not None:
                parent = locked_parent
                if parent is None or parent.id != next_parent_id:
                    # Compatibility fallback for lightweight service doubles;
                    # real writes above always lock the requested parent.
                    parent = await self._load_task(session, next_parent_id)
                if parent.project_id != task.project_id:
                    raise TaskManagementError(
                        "Subtask parent must belong to the same project", status_code=400
                    )
            task.parent_task_id = next_parent_id
        if position is not None:
            task.sort_order = rank
        if "task_metadata" in updates and updates["task_metadata"] is not None:
            # The Task may already be in the identity map from the pre-lock
            # read. Query the column after taking its row lock so a concurrent
            # assignee patch cannot be overwritten by that stale instance.
            current_metadata = task.task_metadata
            if isinstance(session, AsyncSession):
                current_metadata = (await session.execute(
                    select(Task.task_metadata).where(Task.id == task_id)
                )).scalar_one()
            merged_metadata = dict(current_metadata or {})
            try:
                metadata_patch = task_agent_metadata_update(updates["task_metadata"])
            except ValueError as exc:
                raise TaskManagementError(str(exc), status_code=400) from exc
            merged_metadata.update(metadata_patch or {})
            task.task_metadata = merged_metadata
        if own_card is not None and not project_will_change:
            own_card.options = {**own_card.options, "launch": launch_id(task)}
        recurrence = await self._upsert_recurrence(
            session,
            task=task,
            recurrence_rrule=updates.get(
                "recurrence_rrule",
                task.recurrence_rule.rrule if task.recurrence_rule else None,
            ),
            timezone=updates.get(
                "recurrence_timezone",
                task.recurrence_rule.timezone
                if task.recurrence_rule
                else DEFAULT_TASK_TIMEZONE,
            ),
        )

        if "assignee_ids" in updates and updates["assignee_ids"] is not None:
            await self._replace_assignees(
                session,
                task=task,
                assignee_ids=list(updates["assignee_ids"]),
                assigned_by=user_id,
            )

        if "tag_ids" in updates and updates["tag_ids"] is not None:
            await self._replace_tags(
                session, task=task, tag_ids=list(updates["tag_ids"])
            )
        await self._sync_repeat_tag(
            session, task=task, has_recurrence=recurrence is not None
        )

        await self._materialize_occurrences(
            session,
            task,
            recurrence_rrule=recurrence.rrule if recurrence else None,
            recurrence_end=recurrence.end_date if recurrence and recurrence.recur_forever is False else None,
            horizon_days=recurrence.horizon_days if recurrence else 90,
            skip_weekend=bool(recurrence.skip_weekend) if recurrence else False,
            skip_holiday=bool(recurrence.skip_holiday) if recurrence else False,
            skip_mode=recurrence.skip_mode if recurrence else None,
        )
        completed_children: list[tuple[Task, Any]] = []
        for child in incomplete_children:
            previous_status = normalize_task_status(child.status)
            child.status = "closed"
            child.completed_at = completion_time
            child.updated_at = completion_time
            child_activity = await self._record_activity(
                session,
                task_id=child.id,
                activity_type="closed_by_parent",
                user_id=user_id,
                payload={
                    "parent_task_id": str(task.id),
                    "previous_status": previous_status,
                },
            )
            if previous_status not in {"closed", "cancelled"}:
                completed_children.append((child, child_activity))

        task_became_closed = (
            previous_task_status not in {"closed", "cancelled"}
            and normalize_task_status(task.status) == "closed"
        )
        is_idempotent_close_replay = (
            parent_was_closed
            and not incomplete_children
            and set(updates) == {"status"}
        )
        task_activity = None
        if not is_idempotent_close_replay:
            activity_payload = {
                key: str(value)
                for key, value in updates.items()
                if value is not None and key != "status"
            }
            if "status" in updates and updates.get("status") is not None:
                # A status marker is a completion/lifecycle event only when
                # the row actually changed status.  In particular, a
                # closed->closed metadata request must not look like a new
                # completion episode to recovery.
                if task_became_closed:
                    activity_payload["status"] = "closed"
                elif previous_task_status != normalize_task_status(task.status):
                    activity_payload["status"] = normalize_task_status(task.status)
            if incomplete_children:
                activity_payload["closed_incomplete_subtask_count"] = len(
                    incomplete_children
                )
            task_activity = await self._record_activity(
                session,
                task_id=task.id,
                activity_type="task_updated",
                user_id=user_id,
                payload=activity_payload,
            )

        # Knowledge Capture is a durable enqueue only.  Keep this local
        # import out of the task-management module graph and do not run any
        # LLM/research work in the Task transaction.
        if task_became_closed:
            from ..knowledge_capture_candidate_service import (
                enqueue_for_completed_task,
            )

            activity_id = getattr(task_activity, "id", None)
            if not isinstance(activity_id, UUID):
                activity_id = None
            enqueue_kwargs = {"trigger_user_id": user_id}
            if activity_id is not None:
                enqueue_kwargs["task_activity_id"] = activity_id
            await enqueue_for_completed_task(session, task, **enqueue_kwargs)
        if completed_children:
            from ..knowledge_capture_candidate_service import (
                enqueue_for_completed_task,
            )

            for child, child_activity in completed_children:
                activity_id = getattr(child_activity, "id", None)
                if not isinstance(activity_id, UUID):
                    activity_id = None
                enqueue_kwargs = {"trigger_user_id": user_id}
                if activity_id is not None:
                    enqueue_kwargs["task_activity_id"] = activity_id
                await enqueue_for_completed_task(session, child, **enqueue_kwargs)
        if "title" in updates and task.knowledge_node_id is not None:
            await self._sync_bound_docs_node_title(
                session,
                task=task,
                user_id=user_id,
            )
        # ``Task.updated_at`` is the lower-bound marker used by task sync.  A
        # relationship/child-row mutation does not invoke SQLAlchemy's
        # ``onupdate`` hook on the parent Task, so explicitly advance the
        # aggregate marker for every real update request.  Repeated close
        # requests remain idempotent and must not manufacture a new delta.
        if updates and not is_idempotent_close_replay:
            task.updated_at = datetime.utcnow()
        if commit:
            _assert_generation_mutation_allowed()
            await session.commit()
        else:
            # DatabaseManager sessions disable autoflush.  Flush the outer
            # transaction before the response refresh so commit=False callers
            # still receive pending relationship rows and the new sync marker.
            await session.flush()
        task = await self._load_task(session, task.id, populate_existing=True)
        payload = task.to_dict()
        if commit:
            await self._broadcast("task_updated", payload)
        return payload

    async def _sync_bound_docs_node_title(
        self,
        session: AsyncSession,
        *,
        task: Task,
        user_id: UUID,
    ) -> None:
        task_project_id = self._coerce_uuid(getattr(task, "project_id", None))
        if task_project_id is None:
            return
        try:
            node = await self._validate_knowledge_node_binding(
                session,
                knowledge_node_id=task.knowledge_node_id,
                task_project_id=task_project_id,
                user_id=user_id,
            )
        except TaskManagementError as exc:
            # A revoked personal share or deleted/archived target is an
            # expected stale binding; leave the Docs row untouched and keep
            # the task update usable.  Canonical identity conflicts are a
            # deterministic 409 and must remain visible to the caller.
            if exc.status_code in {403, 404}:
                return
            raise
        if node.title == task.title:
            return
        node.title = task.title
        node.updated_by = user_id
        node.updated_at = datetime.utcnow()

        # ``tasks.py`` is a submodule of ``services.task_management`` while
        # DocsGraphService lives in ``services``.  The previous single-dot
        # import resolved to the non-existent
        # ``src.services.task_management.docs_graph_service`` package path and
        # made otherwise valid task updates fail when title sync was needed.
        from ..docs_graph_service import DocsGraphService

        await DocsGraphService(session).record_node_change(
            node,
            user_id,
            "タスクタイトルをDocs nodeへ同期",
        )

    async def list_tags(
        self,
        session: AsyncSession,
        *,
        project_id: UUID,
        user_id: UUID,
        browse_project_id: Optional[UUID | str] = None,
        browse_space_id: Optional[UUID | str] = None,
    ) -> list[dict[str, Any]]:
        if browse_project_id is not None or browse_space_id is not None:
            scoped_project_ids = await self.resolve_browse_project_ids(
                session,
                user_id=user_id,
                browse_project_id=browse_project_id,
                browse_space_id=browse_space_id,
            )
            if project_id not in scoped_project_ids:
                raise TaskManagementError("Browse target not found", status_code=404)
        else:
            await self.require_project_permission(
                session, project_id=project_id, user_id=user_id, permission="read"
            )
        space_id = await self._get_project_space_id(session, project_id=project_id)
        if space_id is None:
            return []
        tag_query = select(Tag).where(Tag.space_id == space_id)
        if browse_project_id is not None or browse_space_id is not None:
            # Tags are Space-owned, but a browse detail must not turn the
            # project tag catalog into a sibling-project metadata oracle. Only
            # tags actually attached to live tasks in the requested Project are
            # returned for an explicit browse.
            tag_query = (
                tag_query.join(TaskTag, TaskTag.tag_id == Tag.id)
                .join(Task, Task.id == TaskTag.task_id)
                .where(Task.project_id == project_id, Task.deleted_at.is_(None))
                .distinct()
            )
        result = await session.execute(tag_query.order_by(Tag.name))
        tags = []
        for tag in result.scalars().all():
            payload = tag.to_dict()
            payload["project_id"] = str(project_id)
            tags.append(payload)
        return tags

    async def create_tag(
        self,
        session: AsyncSession,
        *,
        project_id: UUID,
        name: str,
        color: Optional[str],
        user_id: UUID,
    ) -> dict[str, Any]:
        await self.require_project_permission(
            session, project_id=project_id, user_id=user_id, permission="write"
        )
        name = name.strip()
        if not name:
            raise TaskManagementError("タグ名は必須です", status_code=400)
        space_id = await self._ensure_project_space_id(session, project_id=project_id)
        existing = await session.execute(
            select(Tag).where(Tag.space_id == space_id, Tag.name == name)
        )
        if existing.scalar_one_or_none() is not None:
            raise TaskManagementError("同名のタグが既に存在します", status_code=409)
        tag = Tag(space_id=space_id, name=name, color=color, created_by=user_id)
        session.add(tag)
        _assert_generation_mutation_allowed()
        await session.commit()
        await session.refresh(tag)
        payload = tag.to_dict()
        payload["project_id"] = str(project_id)
        return payload

    async def delete_tag(
        self,
        session: AsyncSession,
        *,
        tag_id: UUID,
        user_id: UUID,
    ) -> None:
        result = await session.execute(select(Tag).where(Tag.id == tag_id))
        tag = result.scalar_one_or_none()
        if tag is None:
            raise TaskManagementError("タグが見つかりません", status_code=404)
        await self._require_space_tag_permission(
            session, space_id=tag.space_id, user_id=user_id, permission="write"
        )
        await session.delete(tag)
        _assert_generation_mutation_allowed()
        await session.commit()

    async def add_comment(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        task_id: UUID,
        content: str,
    ) -> dict[str, Any]:
        task = await self._load_task(session, task_id)
        await self.require_project_permission(
            session, project_id=task.project_id, user_id=user_id, permission="write"
        )

        comment = TaskComment(task_id=task.id, user_id=user_id, content=content.strip())
        session.add(comment)
        await self._record_activity(
            session,
            task_id=task.id,
            activity_type="comment_added",
            user_id=user_id,
            payload={"content": content.strip()},
        )
        _assert_generation_mutation_allowed()
        await session.commit()
        await session.refresh(comment)
        await self._broadcast("task_comment_added", comment.to_dict())
        return comment.to_dict()
