"""タスク本体・参照・繰り返し・コメントのエンドポイント。"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from uuid import UUID

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ...uuid_http import parse_uuid_or_400
from ...http_cache import etag_json_response
from ....memory.models import (
    ConversationMessage,
    ConversationSession,
    KnowledgeNode,
    DocsLibrary,
    Project,
    Task,
    TaskComment,
    TaskRecurrenceRule,
    TaskReference,
    TaskRelation,
)
from ....services.task_management_service import (
    TaskManagementError,
    normalize_skip_mode,
    normalize_task_status,
)
from ....services.docs_acl import can_read_node
from ....services.task_reference_service import (
    conversation_reference_visible,
    serialize_task_relation as _serialize_task_relation,
)
from ....task_time import normalize_task_timezone
from ._shared import (
    CreateTaskPayload,
    TaskCommentPayload,
    TaskRecurrencePayload,
    TaskReferencePayload,
    TaskRouterContext,
    UpdateTaskPayload,
    _build_update_task_updates,
    _parse_browse_scope,
    _parse_datetime,
    _parse_wall_clock_datetime,
)
from .read_projection import get_task_section

logger = logging.getLogger(__name__)


def _normalize_conversation_message_id(value: object) -> str:
    """Return one stable dedupe representation without changing persisted metadata."""

    normalized = str(value or "").strip()
    if not normalized:
        return ""
    try:
        return str(UUID(normalized))
    except (TypeError, ValueError):
        return normalized


def _task_reference_dedupe_key(
    reference_type: str,
    *,
    target_id: str | None,
    target_path: str | None,
    target_url: str | None,
    metadata: dict | None,
) -> str:
    """Keep legacy keys except where message identity is part of the reference."""

    base_key = f"{target_id or ''}|{target_path or ''}|{target_url or ''}"
    if reference_type != "conversation_message":
        return base_key
    message_id = _normalize_conversation_message_id(
        metadata.get("message_id") if isinstance(metadata, dict) else None
    )
    return f"{base_key}|{message_id}"


def _legacy_message_reference_matches(
    reference: object,
    *,
    legacy_dedupe_key: str,
    canonical_message_id: str,
) -> bool:
    if not canonical_message_id or getattr(reference, "dedupe_key", None) != legacy_dedupe_key:
        return False
    metadata = getattr(reference, "reference_metadata", None)
    message_id = metadata.get("message_id") if isinstance(metadata, dict) else None
    return _normalize_conversation_message_id(message_id) == canonical_message_id


def register_task_routes(
    router: Operations, ctx: TaskRouterContext, *, require_task_list_auth=None,
) -> None:
    require_auth_dependency = ctx.require_auth_dependency
    get_db_manager = ctx.get_db_manager
    service = ctx.service
    _get_current_user = ctx.get_current_user
    _translate_service_error = ctx.translate_service_error
    _sync_google_calendar_warning_only = ctx.sync_google_calendar_warning_only
    _delete_google_calendar_warning_only = ctx.delete_google_calendar_warning_only
    _with_pending_agent_triage = ctx.with_pending_agent_triage
    _load_task_for_attachment = ctx.load_task_for_attachment
    _serialize_task_reference = ctx.serialize_task_reference
    _validate_project_relative_path = ctx.validate_project_relative_path
    _project_storage_root = ctx.project_storage_root
    _resolve_attachment_file = ctx.resolve_attachment_file

    @router.post("/tasks")
    async def create_task(
        payload: CreateTaskPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            task = await service.create_task(
                session,
                user_id=user_id,
                project_id=parse_uuid_or_400(payload.project_id, "project_id"),
                knowledge_node_id=parse_uuid_or_400(payload.knowledge_node_id, "knowledge_node_id"),
                title=payload.title,
                description=payload.description,
                status=payload.status,
                priority=payload.priority,
                start_at=_parse_wall_clock_datetime(payload.start_at, "start_at"),
                end_at=_parse_wall_clock_datetime(payload.end_at, "end_at"),
                all_day=payload.all_day,
                auto_close_on_due=payload.auto_close_on_due,
                reminder_offsets=payload.reminder_offsets,
                notifications_enabled=(
                    payload.notifications_enabled
                    if payload.notifications_enabled is not None
                    else None
                ),
                estimated_hours=payload.estimated_hours,
                parent_task_id=parse_uuid_or_400(
                    payload.parent_task_id, "parent_task_id"
                ),
                source=payload.source,
                assignee_ids=[
                    parse_uuid_or_400(value, "assignee_id") for value in payload.assignee_ids
                ],
                tag_ids=[parse_uuid_or_400(value, "tag_id") for value in payload.tag_ids],
                recurrence_rrule=payload.recurrence_rrule,
                recurrence_timezone=payload.recurrence_timezone,
                task_metadata=_with_pending_agent_triage(payload.task_metadata),
            )
            sync_result = await _sync_google_calendar_warning_only(
                session, user_id=user_id, task_id=str(task["id"])
            )
            if "metadata" in sync_result:
                task["metadata"] = sync_result["metadata"]
            task["google_calendar_sync"] = sync_result
            return task
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        except Exception as exc:
            await session.rollback()
            logger.exception("Unexpected task creation failure for user %s", user_id)
            raise HTTPException(status_code=500, detail="Task creation failed") from exc
        finally:
            await session.close()

    @router.get("/tasks")
    async def list_tasks(
        request: Request,
        _auth=Depends(require_task_list_auth or require_auth_dependency),
    ):
        if require_task_list_auth is not None and isinstance(_auth, UUID):
            user_id = _auth
        else:
            user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            browse_project_id, browse_space_id = _parse_browse_scope(request)
            browse_kwargs = (
                {
                    "browse_project_id": browse_project_id,
                    "browse_space_id": browse_space_id,
                }
                if browse_project_id is not None or browse_space_id is not None
                else {}
            )
            if request.query_params.get("projection") == "today":
                rows = await service.list_today_summary(
                    session,
                    user_id=user_id,
                    project_id=parse_uuid_or_400(
                        request.query_params.get("project_id"), "project_id"
                    ),
                    space_id=parse_uuid_or_400(
                        request.query_params.get("space_id"), "space_id"
                    ),
                    **browse_kwargs,
                )
                return etag_json_response(request, rows)
            if request.query_params.get("projection") == "compact":
                window = {
                    key: _parse_wall_clock_datetime(request.query_params[key], key)
                    for key in ("schedule_from", "schedule_to")
                    if request.query_params.get(key)
                }
                if len(window) == 2 and window["schedule_from"] > window["schedule_to"]:
                    raise HTTPException(400, "Invalid schedule range")
                filters = dict(
                    **window,
                    priority=request.query_params.get("priority"),
                    unfinished=request.query_params.get("unfinished") == "true",
                    hide_future=request.query_params.get("hide_future") == "true",
                    overdue=request.query_params.get("overdue") == "true",
                    user_id=user_id,
                    project_id=parse_uuid_or_400(
                        request.query_params.get("project_id"), "project_id"
                    ),
                    space_id=parse_uuid_or_400(
                        request.query_params.get("space_id"), "space_id"
                    ),
                    status=request.query_params.get("status"),
                    assignee_id=parse_uuid_or_400(
                        request.query_params.get("assignee_id"), "assignee_id"
                    ),
                    search=request.query_params.get("search"),
                    due_before=_parse_wall_clock_datetime(
                        request.query_params.get("due_before"), "due_before"
                    ),
                    updated_before=_parse_datetime(
                        request.query_params.get("updated_before"), "updated_before"
                    ),
                    **browse_kwargs,
                )
                if request.query_params.get("counts") == "true":
                    return JSONResponse(await service.count_tasks(
                        session, **filters,
                        rules=request.query_params.get("rules"),
                        day=request.query_params.get("day"),
                    ))
                try:
                    limit = int(request.query_params.get("limit", "50"))
                    offset = int(request.query_params.get("offset", "0"))
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400, detail="Invalid limit or offset"
                    ) from exc
                if not 1 <= limit <= 100 or offset < 0:
                    raise HTTPException(
                        status_code=400,
                        detail="limit must be 1-100 and offset non-negative",
                    )
                tasks, has_more = await service.list_tasks_compact(
                    session, **filters,
                    timing=request.query_params.get("timing") == "true",
                    filter_fields=request.query_params.get("filter_fields") == "true",
                    limit=limit,
                    offset=offset,
                )
                return JSONResponse(
                    content=tasks,
                    headers={"X-AoiTalk-Has-More": "true" if has_more else "false"},
                )
            tasks = await service.list_tasks(
                session,
                user_id=user_id,
                project_id=parse_uuid_or_400(
                    request.query_params.get("project_id"), "project_id"
                ),
                space_id=parse_uuid_or_400(
                    request.query_params.get("space_id"), "space_id"
                ),
                status=request.query_params.get("status"),
                assignee_id=parse_uuid_or_400(
                    request.query_params.get("assignee_id"), "assignee_id"
                ),
                search=request.query_params.get("search"),
                **browse_kwargs,
            )
            # 低帯域環境向け ETag/304。本文（タスク配列）から弱い ETag を算出し、
            # If-None-Match 一致なら 304。ユーザー可視範囲のデータのため private。
            return etag_json_response(request, tasks)
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.get("/tasks/{task_id}")
    async def get_task(
        task_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            if request.query_params.get("section") is not None:
                return await get_task_section(
                    session,
                    service=service,
                    user_id=user_id,
                    task_id=parse_uuid_or_400(task_id, "task_id"),
                    request=request,
                    serialize_reference=_serialize_task_reference,
                    serialize_relation=_serialize_task_relation,
                )
            browse_project_id, browse_space_id = _parse_browse_scope(request)
            browse_kwargs = (
                {
                    "browse_project_id": browse_project_id,
                    "browse_space_id": browse_space_id,
                }
                if browse_project_id is not None or browse_space_id is not None
                else {}
            )
            return await service.get_task(
                session,
                user_id=user_id,
                task_id=parse_uuid_or_400(task_id, "task_id"),
                **({"panel": True} if request.query_params.get("projection") == "panel" else {}),
                **browse_kwargs,
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.patch("/tasks/{task_id}")
    async def update_task(
        task_id: str,
        payload: UpdateTaskPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            updates = _build_update_task_updates(payload)
            task = await service.update_task(
                session,
                user_id=user_id,
                task_id=parse_uuid_or_400(task_id, "task_id"),
                updates=updates,
                close_incomplete_subtasks=(
                    payload.close_incomplete_subtasks is True
                ),
            )
            sync_result = await _sync_google_calendar_warning_only(
                session, user_id=user_id, task_id=str(task["id"])
            )
            if "metadata" in sync_result:
                task["metadata"] = sync_result["metadata"]
            task["google_calendar_sync"] = sync_result
            return task
        except TaskManagementError as exc:
            if exc.status_code == 409 and exc.detail is not None:
                raise HTTPException(status_code=409, detail=exc.detail)
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.post("/tasks/{task_id}/restore")
    async def restore_task(
        task_id: str,
        request: Request,
        deletion_batch_id: str | None = None,
        _auth=Depends(require_auth_dependency),
    ):
        """Restore the task's current deletion batch within its retention window.

        ``deletion_batch_id`` is optional for the common case where the client
        has just received the root tombstone.  If supplied in either the JSON
        body or query string it acts as an exact optimistic-concurrency guard.
        """

        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            body: dict = {}
            try:
                raw = await request.json()
                if isinstance(raw, dict):
                    body = raw
            except Exception:  # noqa: BLE001 - empty body is valid
                body = {}
            raw_batch_id = body.get("deletion_batch_id") or deletion_batch_id
            batch_id = (
                parse_uuid_or_400(raw_batch_id, "deletion_batch_id")
                if raw_batch_id
                else None
            )
            return await service.restore_task(
                session,
                user_id=user_id,
                task_id=parse_uuid_or_400(task_id, "task_id"),
                deletion_batch_id=batch_id,
            )
        except TaskManagementError as exc:
            if exc.detail is not None:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail)
            raise _translate_service_error(exc)
        except Exception as exc:
            await session.rollback()
            logger.exception("Task restore failed")
            raise HTTPException(
                status_code=500, detail="タスクの復元に失敗しました"
            ) from exc
        finally:
            await session.close()

    @router.delete("/tasks/{task_id}", status_code=204)
    async def delete_task(
        task_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            await _delete_google_calendar_warning_only(
                session, user_id=user_id, task_id=task_id
            )
            await service.delete_task(
                session,
                user_id=user_id,
                task_id=parse_uuid_or_400(task_id, "task_id"),
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        except Exception as exc:
            await session.rollback()
            logger.exception("Task deletion failed")
            raise HTTPException(
                status_code=500, detail="タスクの削除に失敗しました"
            ) from exc
        finally:
            await session.close()

    @router.get("/tasks/{task_id}/references")
    async def list_task_references(
        task_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            browse_project_id, browse_space_id = _parse_browse_scope(request)
            browse_project_ids = None
            if browse_project_id is not None or browse_space_id is not None:
                browse_project_ids = set(
                    await service.resolve_browse_project_ids(
                        session,
                        user_id=user_id,
                        browse_project_id=browse_project_id,
                        browse_space_id=browse_space_id,
                    )
                )
            task = await _load_task_for_attachment(
                session, user_id=user_id, task_id=task_id, permission="read"
            )
            if browse_project_ids is not None and task.project_id not in browse_project_ids:
                raise TaskManagementError("Task not found", status_code=404)
            write_access = True
            try:
                await service.require_project_permission(
                    session,
                    project_id=task.project_id,
                    user_id=user_id,
                    permission="write",
                )
            except TaskManagementError:
                write_access = False
            result = await session.execute(
                select(TaskReference)
                .where(TaskReference.task_id == task.id)
                .order_by(TaskReference.created_at.desc())
            )
            if browse_project_ids is not None:
                write_access = False
            references = [
                await _serialize_task_reference(
                    session,
                    reference,
                    user_id=user_id,
                    can_remove=write_access,
                    allowed_project_ids=browse_project_ids,
                )
                for reference in result.scalars().all()
            ]
            relation_result = await session.execute(
                select(TaskRelation)
                .where(
                    or_(
                        TaskRelation.task_a_id == task.id,
                        TaskRelation.task_b_id == task.id,
                    )
                )
                .order_by(TaskRelation.created_at.desc())
            )
            references.extend(
                [
                    await _serialize_task_relation(
                        session,
                        relation,
                        current_task_id=task.id,
                        user_id=user_id,
                        can_remove=write_access,
                        service=service,
                        allowed_project_ids=browse_project_ids,
                    )
                    for relation in relation_result.scalars().all()
                ]
            )
            return references
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.post("/tasks/{task_id}/references", status_code=201)
    async def create_task_reference(
        task_id: str,
        payload: TaskReferencePayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            browse_project_id, browse_space_id = _parse_browse_scope(request)
            if browse_project_id is not None or browse_space_id is not None:
                raise HTTPException(
                    status_code=400,
                    detail="Browse scope is read-only",
                )
            task = await _load_task_for_attachment(
                session, user_id=user_id, task_id=task_id, permission="write"
            )
            target_id = payload.target_id.strip() if payload.target_id else None
            target_path = payload.target_path.strip() if payload.target_path else None
            target_url = payload.target_url.strip() if payload.target_url else None
            if payload.reference_type in {"conversation_session", "conversation_message", "docs_node", "task"} and not target_id:
                raise HTTPException(status_code=400, detail="target_id is required")
            if payload.reference_type == "workspace_file":
                if not target_path:
                    raise HTTPException(status_code=400, detail="target_path is required")
                target_path = _validate_project_relative_path(target_path)
            if payload.reference_type == "url" and (
                not target_url or not re.match(r"^https?://", target_url, re.IGNORECASE)
            ):
                raise HTTPException(status_code=400, detail="http(s) URL is required")

            if payload.reference_type == "task":
                if payload.relation_type != "related":
                    raise HTTPException(
                        status_code=400,
                        detail="Task references only support related",
                    )
                target_task_id = parse_uuid_or_400(target_id or "", "target_id")
                if target_task_id == task.id:
                    raise HTTPException(
                        status_code=400,
                        detail="A task cannot reference itself",
                    )
                target_result = await session.execute(
                    select(Task).where(
                        Task.id == target_task_id,
                        Task.deleted_at.is_(None),
                    )
                )
                target_task = target_result.scalar_one_or_none()
                if target_task is None:
                    raise HTTPException(
                        status_code=404, detail="Reference target not found"
                    )
                await service.require_project_permission(
                    session,
                    project_id=target_task.project_id,
                    user_id=user_id,
                    permission="read",
                )
                task_a_id, task_b_id = sorted((task.id, target_task.id))
                insert_result = await session.execute(
                    pg_insert(TaskRelation)
                    .values(
                        task_a_id=task_a_id,
                        task_b_id=task_b_id,
                        relation_type="related",
                        created_by=user_id,
                    )
                    .on_conflict_do_nothing(
                        constraint="uq_task_relations_pair"
                    )
                    .returning(TaskRelation.id)
                )
                relation_id = insert_result.scalar_one_or_none()
                await session.commit()
                if relation_id is not None:
                    relation = await session.get(TaskRelation, relation_id)
                else:
                    relation_result = await session.execute(
                        select(TaskRelation).where(
                            TaskRelation.task_a_id == task_a_id,
                            TaskRelation.task_b_id == task_b_id,
                            TaskRelation.relation_type == "related",
                        )
                    )
                    relation = relation_result.scalar_one()
                return await _serialize_task_relation(
                    session,
                    relation,
                    current_task_id=task.id,
                    user_id=user_id,
                    can_remove=True,
                    service=service,
                )
            if payload.reference_type in {"conversation_session", "conversation_message"}:
                result = await session.execute(
                    select(ConversationSession).where(
                        ConversationSession.id == target_id,
                        ConversationSession.deleted_at.is_(None),
                    )
                )
                conversation = result.scalar_one_or_none()
                if not await conversation_reference_visible(
                    session,
                    conversation,
                    user_id=user_id,
                    project_id=task.project_id,
                ):
                    raise HTTPException(status_code=404, detail="Reference target not found")
                if payload.reference_type == "conversation_message":
                    message_id = (payload.metadata or {}).get("message_id")
                    if message_id:
                        try:
                            message = await session.get(ConversationMessage, UUID(str(message_id)))
                        except ValueError as exc:
                            raise HTTPException(status_code=400, detail="Invalid message_id") from exc
                        if (
                            message is None
                            or message.session_id != conversation.id
                            or message.deleted_at is not None
                        ):
                            raise HTTPException(status_code=404, detail="Reference target not found")
            elif payload.reference_type == "docs_node":
                try:
                    node_id = UUID(str(target_id))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail="Invalid target_id") from exc
                result = await session.execute(
                    select(KnowledgeNode, DocsLibrary.owner_user_id)
                    .join(DocsLibrary, KnowledgeNode.docs_library_id == DocsLibrary.id)
                    .where(
                        KnowledgeNode.id == node_id,
                        KnowledgeNode.archived_at.is_(None),
                    )
                )
                row = result.first()
                if row is None:
                    raise HTTPException(status_code=404, detail="Reference target not found")
                node, owner_id = row
                if not await can_read_node(session, node, user_id):
                    raise HTTPException(status_code=404, detail="Reference target not found")
            elif payload.reference_type == "workspace_file":
                _, root_path = await _project_storage_root(task.project_id)
                _resolve_attachment_file(root_path, target_path or "")

            dedupe_key = _task_reference_dedupe_key(
                payload.reference_type,
                target_id=target_id,
                target_path=target_path,
                target_url=target_url,
                metadata=payload.metadata,
            )
            result = await session.execute(
                select(TaskReference).where(
                    TaskReference.task_id == task.id,
                    TaskReference.reference_type == payload.reference_type,
                    TaskReference.relation_type == payload.relation_type,
                    TaskReference.dedupe_key == dedupe_key,
                )
            )
            existing = result.scalar_one_or_none()
            if existing is None and payload.reference_type == "conversation_message":
                canonical_message_id = _normalize_conversation_message_id(
                    (payload.metadata or {}).get("message_id")
                    if payload.metadata
                    else None
                )
                if canonical_message_id:
                    legacy_dedupe_key = f"{target_id or ''}|{target_path or ''}|{target_url or ''}"
                    legacy_result = await session.execute(
                        select(TaskReference).where(
                            TaskReference.task_id == task.id,
                            TaskReference.reference_type == payload.reference_type,
                            TaskReference.relation_type == payload.relation_type,
                            TaskReference.dedupe_key == legacy_dedupe_key,
                        )
                    )
                    legacy_reference = legacy_result.scalar_one_or_none()
                    if _legacy_message_reference_matches(
                        legacy_reference,
                        legacy_dedupe_key=legacy_dedupe_key,
                        canonical_message_id=canonical_message_id,
                    ):
                        existing = legacy_reference
            if existing:
                return await _serialize_task_reference(
                    session, existing, user_id=user_id, can_remove=True
                )
            reference = TaskReference(
                task_id=task.id,
                project_id=task.project_id,
                reference_type=payload.reference_type,
                relation_type=payload.relation_type,
                target_id=target_id,
                target_path=target_path,
                target_url=target_url,
                display_name=(
                    payload.display_name.strip()
                    if payload.display_name and payload.display_name.strip()
                    else target_url or target_path or target_id or "参照"
                ),
                dedupe_key=dedupe_key,
                reference_metadata=payload.metadata or {},
                created_by=user_id,
            )
            session.add(reference)
            await session.commit()
            await session.refresh(reference)
            return await _serialize_task_reference(
                session, reference, user_id=user_id, can_remove=True
            )
        except TaskManagementError as exc:
            await session.rollback()
            raise _translate_service_error(exc)
        except HTTPException:
            await session.rollback()
            raise
        except Exception as exc:
            await session.rollback()
            logger.exception("Task reference creation failed")
            raise HTTPException(status_code=500, detail="Task reference creation failed") from exc
        finally:
            await session.close()

    @router.delete("/tasks/{task_id}/references/{reference_id}", status_code=204)
    async def delete_task_reference(
        task_id: str,
        reference_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            task = await _load_task_for_attachment(
                session, user_id=user_id, task_id=task_id, permission="write"
            )
            if reference_id.startswith("knowledge-node:"):
                if str(task.knowledge_node_id) == reference_id.removeprefix("knowledge-node:"):
                    task.knowledge_node_id = None
                    await session.commit()
                return Response(status_code=204)
            if reference_id.startswith("task-relation:"):
                relation_uuid = parse_uuid_or_400(
                    reference_id.removeprefix("task-relation:"),
                    "reference_id",
                )
                result = await session.execute(
                    select(TaskRelation).where(
                        TaskRelation.id == relation_uuid,
                        or_(
                            TaskRelation.task_a_id == task.id,
                            TaskRelation.task_b_id == task.id,
                        ),
                    )
                )
                relation = result.scalar_one_or_none()
                if relation is None:
                    raise HTTPException(status_code=404, detail="Reference not found")
                await session.delete(relation)
                await session.commit()
                return Response(status_code=204)
            reference_uuid = parse_uuid_or_400(reference_id, "reference_id")
            result = await session.execute(
                select(TaskReference).where(
                    TaskReference.id == reference_uuid,
                    TaskReference.task_id == task.id,
                )
            )
            reference = result.scalar_one_or_none()
            if reference is None:
                raise HTTPException(status_code=404, detail="Reference not found")
            if reference.relation_type == "source" and request.query_params.get("confirm_source") != "true":
                raise HTTPException(status_code=409, detail="Source reference removal requires confirmation")
            await session.delete(reference)
            await session.commit()
            return Response(status_code=204)
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.get("/tasks/{task_id}/recurrence")
    async def get_task_recurrence(
        task_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            browse_project_id, browse_space_id = _parse_browse_scope(request)
            task = await service._load_task(session, parse_uuid_or_400(task_id, "task_id"))
            if browse_project_id is not None or browse_space_id is not None:
                scoped_project_ids = await service.resolve_browse_project_ids(
                    session,
                    user_id=user_id,
                    browse_project_id=browse_project_id,
                    browse_space_id=browse_space_id,
                )
                if task.project_id not in scoped_project_ids:
                    raise TaskManagementError("Task not found", status_code=404)
            await service.require_project_permission(
                session,
                project_id=task.project_id,
                user_id=user_id,
                permission="read",
            )
            return task.recurrence_rule.to_dict() if task.recurrence_rule else None
        except TaskManagementError as exc:
            raise _translate_service_error(exc) from exc
        finally:
            await session.close()

    @router.put("/tasks/{task_id}/recurrence")
    async def upsert_task_recurrence(
        task_id: str,
        payload: TaskRecurrencePayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        rrule = (payload.rrule or "").strip()
        if not rrule:
            raise HTTPException(status_code=400, detail="rrule は必須です")

        fields_set = payload.model_fields_set
        session = await get_db_manager().get_session()
        try:
            task = await service._load_task(session, parse_uuid_or_400(task_id, "task_id"))
            await service.require_project_permission(
                session,
                project_id=task.project_id,
                user_id=user_id,
                permission="write",
            )
            result = await session.execute(
                select(TaskRecurrenceRule).where(
                    TaskRecurrenceRule.task_id == task.id
                )
            )
            rule = result.scalar_one_or_none()
            if rule is None:
                rule = TaskRecurrenceRule(
                    task_id=task.id,
                    rrule=rrule,
                    timezone=normalize_task_timezone(payload.timezone),
                    horizon_days=(
                        payload.horizon_days
                        if payload.horizon_days is not None
                        else 90
                    ),
                    trigger_status=normalize_task_status(
                        payload.trigger_status or "closed"
                    ),
                    create_new=bool(payload.create_new),
                    recur_forever=(
                        True
                        if payload.recur_forever is None
                        else bool(payload.recur_forever)
                    ),
                    reset_status_to=normalize_task_status(
                        payload.reset_status_to or "open"
                    ),
                    end_count=payload.end_count,
                    end_date=_parse_wall_clock_datetime(
                        payload.end_date, "end_date"
                    ),
                    skip_weekend=bool(payload.skip_weekend),
                    skip_holiday=bool(payload.skip_holiday),
                    skip_mode=normalize_skip_mode(payload.skip_mode),
                )
                session.add(rule)
            else:
                rule.rrule = rrule
                if "timezone" in fields_set:
                    rule.timezone = normalize_task_timezone(payload.timezone)
                if "horizon_days" in fields_set:
                    rule.horizon_days = (
                        payload.horizon_days
                        if payload.horizon_days is not None
                        else 90
                    )
                if "trigger_status" in fields_set:
                    rule.trigger_status = normalize_task_status(
                        payload.trigger_status or "closed"
                    )
                if "create_new" in fields_set:
                    rule.create_new = bool(payload.create_new)
                if "recur_forever" in fields_set:
                    rule.recur_forever = (
                        True
                        if payload.recur_forever is None
                        else bool(payload.recur_forever)
                    )
                if "reset_status_to" in fields_set:
                    rule.reset_status_to = normalize_task_status(
                        payload.reset_status_to or "open"
                    )
                if "end_count" in fields_set:
                    rule.end_count = payload.end_count
                if "end_date" in fields_set:
                    rule.end_date = _parse_wall_clock_datetime(
                        payload.end_date, "end_date"
                    )
                if "skip_weekend" in fields_set:
                    rule.skip_weekend = bool(payload.skip_weekend)
                if "skip_holiday" in fields_set:
                    rule.skip_holiday = bool(payload.skip_holiday)
                if "skip_mode" in fields_set:
                    rule.skip_mode = normalize_skip_mode(payload.skip_mode)
                rule.updated_at = datetime.utcnow()

            await service._sync_repeat_tag(session, task=task, has_recurrence=True)
            await service._materialize_occurrences(
                session,
                task,
                recurrence_rrule=rule.rrule,
                recurrence_end=rule.end_date if rule.recur_forever is False else None,
                horizon_days=rule.horizon_days,
                skip_weekend=bool(rule.skip_weekend),
                skip_holiday=bool(rule.skip_holiday),
                skip_mode=rule.skip_mode,
            )
            await session.commit()
            await session.refresh(rule)
            return rule.to_dict()
        except TaskManagementError as exc:
            await session.rollback()
            raise _translate_service_error(exc) from exc
        except HTTPException:
            await session.rollback()
            raise
        except Exception as exc:
            await session.rollback()
            logger.exception("Task recurrence upsert failed")
            raise HTTPException(
                status_code=500, detail="繰り返し設定の保存に失敗しました"
            ) from exc
        finally:
            await session.close()

    @router.delete("/tasks/{task_id}/recurrence")
    async def delete_task_recurrence(
        task_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            task = await service._load_task(session, parse_uuid_or_400(task_id, "task_id"))
            await service.require_project_permission(
                session,
                project_id=task.project_id,
                user_id=user_id,
                permission="write",
            )
            if task.recurrence_rule is None:
                raise TaskManagementError(
                    "繰り返し設定が見つかりません", status_code=404
                )
            await session.delete(task.recurrence_rule)
            await service._sync_repeat_tag(session, task=task, has_recurrence=False)
            await service._materialize_occurrences(
                session,
                task,
                recurrence_rrule=None,
                horizon_days=90,
            )
            await session.commit()
            return {"success": True}
        except TaskManagementError as exc:
            await session.rollback()
            raise _translate_service_error(exc) from exc
        except HTTPException:
            await session.rollback()
            raise
        except Exception as exc:
            await session.rollback()
            logger.exception("Task recurrence deletion failed")
            raise HTTPException(
                status_code=500, detail="繰り返し設定の削除に失敗しました"
            ) from exc
        finally:
            await session.close()

    @router.post("/tasks/{task_id}/comments")
    async def add_comment(
        task_id: str,
        payload: TaskCommentPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await service.add_comment(
                session,
                user_id=user_id,
                task_id=parse_uuid_or_400(task_id, "task_id"),
                content=payload.content,
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()
