"""Bounded, authorized Task read projections for agents and HTTP clients."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import String, cast, func, literal, or_, select, union_all
from sqlalchemy.orm import load_only, selectinload

from ...memory.models import (
    Project,
    Tag,
    Task,
    TaskAssignee,
    TaskActivity,
    TaskComment,
    TaskOccurrence,
    TaskReference,
    TaskRelation,
    TaskTag,
    TimeEntry,
    User,
)
from ...memory.models.tasks import task_audit_iso
from ..task_reference_service import serialize_task_reference, serialize_task_relation
from ._shared import TaskManagementError


DETAIL_SECTIONS = frozenset({
    "task", "description", "metadata", "comments", "references",
    "activities", "occurrences", "time_entries", "subtasks",
})
ITEM_TEXT_SECTIONS = frozenset({"comments", "activities", "references", "time_entries"})
SEARCHABLE_SECTIONS = frozenset({"comments", "activities", "time_entries", "subtasks"})


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _task_excerpt(value: str | None, maximum: int) -> str:
    normalized = " ".join((value or "").split())
    if len(normalized) <= maximum:
        return normalized
    return normalized[: max(0, maximum - 1)].rstrip() + "…"


def _text_page(
    *,
    section: str,
    task_id: UUID,
    text_value: str,
    offset: int,
    max_chars: int,
    requested_fingerprint: str | None,
) -> dict[str, Any]:
    fingerprint = hashlib.sha256(text_value.encode("utf-8")).hexdigest()
    if offset > 0 and not requested_fingerprint:
        raise TaskManagementError(
            "Send the returned fingerprint to continue", status_code=400, safe_code="fingerprint_required",
            detail={"code": "fingerprint_required", "detail": "Send the returned fingerprint to continue"},
        )
    if requested_fingerprint and requested_fingerprint != fingerprint:
        raise TaskManagementError(
            "Task text changed between pages", status_code=409, safe_code="task_read_stale",
            detail={"code": "task_read_stale", "detail": "Task text changed between pages"},
        )
    end = min(len(text_value), offset + max_chars)
    return {
        "section": section,
        "task_id": str(task_id),
        "content": text_value[offset:end],
        "offset": offset,
        "next_offset": end if end < len(text_value) else None,
        "has_more": end < len(text_value),
        "total_chars": len(text_value),
        "fingerprint": fingerprint,
    }


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _item_excerpt(item: dict[str, Any], key: str, content: str, max_chars: int) -> None:
    if len(content) > max_chars:
        item[key] = content[:max_chars]
        item[f"{key}_truncated"] = True


async def _item_text(
    session: Any,
    *,
    user_id: UUID,
    task_id: UUID,
    section: str,
    item_id: UUID,
    allowed_project_ids: set[UUID],
) -> str:
    if section == "comments":
        row = await session.scalar(
            select(TaskComment).where(TaskComment.id == item_id, TaskComment.task_id == task_id)
        )
        if row is not None:
            return row.content or ""
    elif section == "activities":
        row = await session.scalar(
            select(TaskActivity).where(TaskActivity.id == item_id, TaskActivity.task_id == task_id)
        )
        if row is not None:
            return _json_text(row.payload or {})
    elif section == "time_entries":
        row = await session.scalar(
            select(TimeEntry).where(
                TimeEntry.id == item_id, TimeEntry.task_id == task_id, TimeEntry.deleted_at.is_(None),
            )
        )
        if row is not None:
            return _json_text({"note": row.note, "metadata": row.entry_metadata or {}})
    elif section == "references":
        row = await session.scalar(
            select(TaskReference).where(TaskReference.id == item_id, TaskReference.task_id == task_id)
        )
        if row is not None:
            reference = await serialize_task_reference(
                session, row, user_id=user_id, can_remove=False,
                allowed_project_ids=allowed_project_ids, redact_missing=True,
            )
            return _json_text(reference.get("metadata") or {})
    raise TaskManagementError("Task section item not found", status_code=404)


async def read_task_section(
    session: Any,
    *,
    service: Any,
    user_id: UUID,
    task_id: UUID,
    section: str = "task",
    limit: int = 50,
    offset: int = 0,
    max_chars: int = 4000,
    fingerprint: str | None = None,
    browse_project_id: UUID | None = None,
    browse_space_id: UUID | None = None,
    serialize_reference: Callable[..., Any] | None = None,
    serialize_relation: Callable[..., Any] | None = None,
    agent_view: bool = False,
    item_id: UUID | None = None,
    search: str = "",
) -> dict[str, Any]:
    """Return one authorized section without loading the full Task detail."""
    if section not in DETAIL_SECTIONS:
        raise TaskManagementError("Invalid section", safe_code="invalid_section")
    if item_id is not None and section not in ITEM_TEXT_SECTIONS:
        raise TaskManagementError("This section has no item text pages", safe_code="invalid_section")
    if search and (section not in SEARCHABLE_SECTIONS or item_id is not None):
        raise TaskManagementError("This request does not support search", safe_code="invalid_search")
    if not 1 <= limit <= 100 or offset < 0 or not 1 <= max_chars <= 20000:
        raise TaskManagementError("Invalid page bounds", safe_code="invalid_page_bounds")

    result = await session.execute(
        select(Task.project_id).where(Task.id == task_id, Task.deleted_at.is_(None))
    )
    project_id = result.scalar_one_or_none()
    if project_id is None:
        raise TaskManagementError("Task not found", status_code=404)
    browse_project_ids: set[UUID] | None = None
    if browse_project_id is not None or browse_space_id is not None:
        browse_project_ids = set(
            await service.resolve_browse_project_ids(
                session,
                user_id=user_id,
                browse_project_id=browse_project_id,
                browse_space_id=browse_space_id,
            )
        )
        if project_id not in browse_project_ids:
            raise TaskManagementError("Task not found", status_code=404)
    await service.require_project_permission(
        session,
        project_id=project_id,
        user_id=user_id,
        permission="read",
    )

    def page(items: list[dict[str, Any]], has_more: bool) -> dict[str, Any]:
        result = {"section": section, "items": items, "offset": offset, "has_more": has_more}
        if agent_view:
            result.update(
                task_id=str(task_id),
                project_id=str(project_id),
                next_offset=offset + limit if has_more else None,
            )
        return result

    allowed_reference_projects = {project_id} if agent_view else browse_project_ids
    if item_id is not None:
        value = await _item_text(
            session, user_id=user_id, task_id=task_id, section=section,
            item_id=item_id, allowed_project_ids={project_id},
        )
        return {
            **_text_page(
                section=section, task_id=task_id, text_value=value, offset=offset,
                max_chars=max_chars, requested_fingerprint=fingerprint,
            ),
            "item_id": str(item_id),
            "project_id": str(project_id),
        }

    if section == "task":
        task_row = await session.execute(
            select(Task, Project.name, func.substr(Task.description, 1, 241))
            .options(
                load_only(
                    Task.id,
                    Task.project_id,
                    Task.knowledge_node_id,
                    Task.title,
                    Task.status,
                    Task.priority,
                    Task.start_at,
                    Task.end_at,
                    Task.all_day,
                    Task.auto_close_on_due,
                    Task.reminder_offsets,
                    Task.notifications_enabled,
                    Task.source,
                    Task.created_by,
                    Task.completed_at,
                    Task.archived_at,
                    Task.created_at,
                    Task.updated_at,
                    Task.deleted_at,
                    Task.deletion_batch_id,
                    Task.estimated_hours,
                    Task.sort_order,
                    Task.parent_task_id,
                ),
                selectinload(Task.recurrence_rule),
            )
            .join(Project, Project.id == Task.project_id)
            .where(Task.id == task_id, Task.deleted_at.is_(None))
        )
        row = task_row.one_or_none()
        if row is None:
            raise TaskManagementError("Task not found", status_code=404)
        task, project_name, description_excerpt = row
        from .effective_state import effective_states
        state = (await effective_states(session, [task]))[task.id]
        assignee_rows = (
            await session.execute(
                select(TaskAssignee, User.username, User.display_name)
                .join(User, User.id == TaskAssignee.user_id)
                .where(TaskAssignee.task_id == task_id)
                .order_by(
                    TaskAssignee.is_primary.desc(),
                    TaskAssignee.assigned_at.asc(),
                    TaskAssignee.user_id.asc(),
                )
                .limit(10)
            )
        ).all()
        tag_rows = (
            await session.execute(
                select(TaskTag.tag_id, Tag.name, Tag.color)
                .join(Tag, Tag.id == TaskTag.tag_id)
                .where(TaskTag.task_id == task_id)
                .order_by(Tag.name.asc(), Tag.id.asc())
                .limit(10)
            )
        ).all()
        return {
            "section": "task",
            "task": {
                "id": str(task.id),
                "title": task.title,
                "status": "open" if task.status == "todo" else task.status,
                "effective_status": "open" if state.status == "todo" else state.status,
                **({"recurrence": state.recurrence(task.recurrence_rule)} if state.is_recurring else {}),
                "priority": task.priority,
                "project_id": str(task.project_id),
                "knowledge_node_id": (
                    str(task.knowledge_node_id) if task.knowledge_node_id else None
                ),
                "project_name": project_name,
                "parent_task_id": str(task.parent_task_id) if task.parent_task_id else None,
                "start_at": _iso(task.start_at),
                "end_at": _iso(task.end_at),
                "all_day": bool(task.all_day),
                "auto_close_on_due": bool(task.auto_close_on_due),
                "reminder_offsets": list(task.reminder_offsets or []),
                "notifications_enabled": bool(task.notifications_enabled),
                "source": task.source,
                "created_by": str(task.created_by) if task.created_by else None,
                "completed_at": _iso(task.completed_at),
                "archived_at": _iso(task.archived_at),
                "created_at": task_audit_iso(task.created_at),
                "updated_at": task_audit_iso(task.updated_at),
                "deletion_batch_id": (
                    str(task.deletion_batch_id) if task.deletion_batch_id else None
                ),
                "estimated_hours": task.estimated_hours,
                "sort_order": task.sort_order,
                "recurrence_rule": (
                    task.recurrence_rule.to_dict() if task.recurrence_rule else None
                ),
                "assignees": [
                    {
                        "id": str(assignee.user_id),
                        "display_name": display_name,
                        "username": username,
                    }
                    for assignee, username, display_name in assignee_rows
                ],
                "tags": [
                    {
                        "id": str(tag_id),
                        "name": name,
                        "color": color,
                    }
                    for tag_id, name, color in tag_rows
                ],
                "description_excerpt": _task_excerpt(description_excerpt, 240),
            },
        }

    if section in {"description", "metadata"}:
        column = Task.description if section == "description" else Task.task_metadata
        selected = select(column).where(Task.id == task_id, Task.deleted_at.is_(None))
        row = (await session.execute(selected)).one_or_none()
        if row is None:
            raise TaskManagementError("Task not found", status_code=404)
        if section == "description":
            text_value = str(row.description or "")
        else:
            text_value = _json_text(row.task_metadata or {})
        result = _text_page(
            section=section,
            task_id=task_id,
            text_value=text_value,
            offset=offset,
            max_chars=max_chars,
            requested_fingerprint=fingerprint,
        )

        if agent_view:
            result["project_id"] = str(project_id)
        return result

    if section == "subtasks":
        terms = [
            Task.parent_task_id == task_id, Task.project_id == project_id, Task.deleted_at.is_(None),
        ]
        if search:
            terms.append(Task.title.icontains(search, autoescape=True))
        rows = (await session.execute(
            select(Task.id, Task.title, Task.status, Task.priority, Task.updated_at).where(*terms)
            .order_by(Task.sort_order.asc().nulls_last(), Task.created_at.asc(), Task.id.asc())
            .limit(limit + 1).offset(offset)
        )).all()
        return page([
            {
                "id": str(row.id), "title": row.title,
                "status": "open" if row.status == "todo" else row.status,
                "priority": row.priority, "updated_at": task_audit_iso(row.updated_at),
                "project_id": str(project_id), "parent_task_id": str(task_id),
            }
            for row in rows[:limit]
        ], len(rows) > limit)

    write_access = section == "references" and browse_project_ids is None
    if write_access:
        try:
            await service.require_project_permission(
                session,
                project_id=project_id,
                user_id=user_id,
                permission="write",
            )
        except TaskManagementError:
            write_access = False

    if section == "comments":
        terms = [TaskComment.task_id == task_id]
        if search:
            terms.append(TaskComment.content.icontains(search, autoescape=True))
        rows = (
            await session.execute(
                select(TaskComment, User.username, User.display_name)
                .outerjoin(User, TaskComment.user_id == User.id)
                .where(*terms)
                .order_by(TaskComment.created_at.desc(), TaskComment.id.desc())
                .limit(limit + 1)
                .offset(offset)
            )
        ).all()
        has_more = len(rows) > limit
        comments = []
        for comment, username, display_name in rows[:limit]:
            content = comment.content or ""
            truncated = len(content) > max_chars
            comments.append(
                {
                    "id": str(comment.id),
                    "task_id": str(comment.task_id),
                    "user_id": str(comment.user_id),
                    "content": content[:max_chars],
                    "content_truncated": truncated,
                    "content_fingerprint": (
                        hashlib.sha256(content.encode("utf-8")).hexdigest()
                        if truncated
                        else None
                    ),
                    "created_at": _iso(comment.created_at),
                    "updated_at": _iso(comment.updated_at),
                    "username": username,
                    "display_name": display_name,
                }
            )
        return page(comments, has_more)

    if section == "activities":
        terms = [TaskActivity.task_id == task_id]
        if search:
            terms.append(or_(
                TaskActivity.activity_type.icontains(search, autoescape=True),
                cast(TaskActivity.payload, String).icontains(search, autoescape=True),
            ))
        rows = (
            await session.execute(
                select(TaskActivity, User.username, User.display_name)
                .outerjoin(User, TaskActivity.user_id == User.id)
                .where(*terms)
                .order_by(TaskActivity.created_at.desc(), TaskActivity.id.desc())
                .limit(limit + 1)
                .offset(offset)
            )
        ).all()
        has_more = len(rows) > limit
        items = []
        for activity, username, display_name in rows[:limit]:
            payload_text = _json_text(activity.payload or {})
            truncated = len(payload_text) > max_chars
            items.append(
                {
                    "id": str(activity.id),
                    "task_id": str(activity.task_id),
                    "user_id": str(activity.user_id) if activity.user_id else None,
                    "activity_type": activity.activity_type,
                    "payload_excerpt": payload_text[:max_chars],
                    "payload_truncated": truncated,
                    "payload_fingerprint": (
                        hashlib.sha256(payload_text.encode("utf-8")).hexdigest()
                        if truncated
                        else None
                    ),
                    "created_at": _iso(activity.created_at),
                    "username": username,
                    "display_name": display_name,
                }
            )
        return page(items, has_more)

    if section == "occurrences":
        rows = (
            await session.execute(
                select(TaskOccurrence)
                .where(TaskOccurrence.task_id == task_id, TaskOccurrence.deleted_at.is_(None))
                .order_by(TaskOccurrence.start_at.asc(), TaskOccurrence.id.asc())
                .limit(limit + 1)
                .offset(offset)
            )
        ).scalars().all()
        has_more = len(rows) > limit
        items = [
            {
                "id": str(item.id),
                "task_id": str(item.task_id),
                "start_at": _iso(item.start_at),
                "end_at": _iso(item.end_at),
                "original_start_at": _iso(item.canonical_start_at()),
                "status": "open" if item.status == "todo" else item.status,
                "all_day": bool(item.all_day),
                "reminder_offsets": list(item.reminder_offsets or []),
                "source_kind": item.source_kind,
                "is_generated": bool(item.is_generated),
                "updated_at": _iso(item.updated_at),
            }
            for item in rows[:limit]
        ]
        return page(items, has_more)

    if section == "time_entries":
        terms = [TimeEntry.task_id == task_id, TimeEntry.deleted_at.is_(None)]
        if search:
            terms.append(or_(
                TimeEntry.note.icontains(search, autoescape=True),
                cast(TimeEntry.entry_metadata, String).icontains(search, autoescape=True),
            ))
        rows = (
            await session.execute(
                select(TimeEntry)
                .options(
                    selectinload(TimeEntry.task)
                    .load_only(Task.title, Task.project_id)
                    .selectinload(Task.project)
                    .selectinload(Project.space),
                    selectinload(TimeEntry.user),
                    selectinload(TimeEntry.occurrence),
                )
                .where(*terms)
                .order_by(TimeEntry.started_at.desc(), TimeEntry.id.desc())
                .limit(limit + 1)
                .offset(offset)
            )
        ).scalars().all()
        has_more = len(rows) > limit
        items = [service._build_time_entry_payload(item) for item in rows[:limit]]
        for item in items:
            if isinstance(item.get("note"), str):
                _item_excerpt(item, "note", item["note"], max_chars)
            if agent_view:
                _item_excerpt(item, "metadata", _json_text(item["metadata"]), max_chars)
        return page(items, has_more)

    if serialize_reference is None:
        serialize_reference = serialize_task_reference
    if serialize_relation is None:
        serialize_relation = serialize_task_relation

    # References consist of both explicit reference rows and task relations.
    # Fetch only enough rows from each ordered source to form the requested
    # merged page, then run the existing ACL-aware serializers on that page.
    reference_keys = select(
        TaskReference.created_at.label("created_at"),
        literal("reference").label("kind"),
        TaskReference.id.label("row_id"),
    ).where(TaskReference.task_id == task_id)
    relation_keys = select(
        TaskRelation.created_at.label("created_at"),
        literal("relation").label("kind"),
        TaskRelation.id.label("row_id"),
    ).where(or_(TaskRelation.task_a_id == task_id, TaskRelation.task_b_id == task_id))
    merged_keys = union_all(reference_keys, relation_keys).subquery()
    page_keys = (
        await session.execute(
            select(merged_keys.c.created_at, merged_keys.c.kind, merged_keys.c.row_id)
            .order_by(
                merged_keys.c.created_at.desc(),
                merged_keys.c.row_id.desc(),
                merged_keys.c.kind.desc(),
            )
            .offset(offset)
            .limit(limit + 1)
        )
    ).all()
    has_more = len(page_keys) > limit
    page_keys = page_keys[:limit]
    reference_ids = [row_id for _, kind, row_id in page_keys if kind == "reference"]
    relation_ids = [row_id for _, kind, row_id in page_keys if kind == "relation"]
    reference_rows = (
        (
            await session.execute(
                select(TaskReference).where(TaskReference.id.in_(reference_ids))
            )
        ).scalars().all()
        if reference_ids
        else []
    )
    relation_rows = (
        (
            await session.execute(
                select(TaskRelation).where(TaskRelation.id.in_(relation_ids))
            )
        ).scalars().all()
        if relation_ids
        else []
    )
    references_by_id = {row.id: row for row in reference_rows}
    relations_by_id = {row.id: row for row in relation_rows}
    items = []
    for _created_at, kind, row_id in page_keys:
        if kind == "reference":
            row = references_by_id[row_id]
            serialized = await serialize_reference(
                session,
                row,
                user_id=user_id,
                can_remove=write_access,
                allowed_project_ids=allowed_reference_projects,
                **({"redact_missing": True} if agent_view else {}),
            )
            metadata_text = _json_text(serialized.get("metadata") or {})
            if len(metadata_text) > max_chars:
                serialized["metadata"] = metadata_text[:max_chars]
                serialized["metadata_truncated"] = True
                serialized["metadata_fingerprint"] = hashlib.sha256(
                    metadata_text.encode("utf-8")
                ).hexdigest()
            items.append(serialized)
        else:
            row = relations_by_id[row_id]
            items.append(
                await serialize_relation(
                    session,
                    row,
                    current_task_id=task_id,
                    user_id=user_id,
                    can_remove=write_access,
                    service=service,
                    allowed_project_ids=allowed_reference_projects,
                )
            )
    return page(items, has_more)
