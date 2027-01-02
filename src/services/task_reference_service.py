"""タスク参照の共通処理とAgent Run由来参照の解決。"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    AgentRun,
    ConversationParticipant,
    ConversationSession,
    TaskReference,
    TaskRelation,
)
from ..memory.project_repository import ProjectRepository


async def conversation_reference_visible(
    session: AsyncSession,
    conversation: ConversationSession | None,
    *,
    user_id: UUID,
    project_id: UUID | str | None,
) -> bool:
    """Return whether a conversation may be referenced from a Project task.

    Owner/participant membership alone is insufficient for a Work Intelligence
    reference.  Project-bound conversations must be in the task's current
    Project and the actor must retain a live Project ``read`` grant.  A
    projectless conversation is not referenceable from a project task.
    """

    if conversation is None or getattr(conversation, "deleted_at", None) is not None:
        return False
    try:
        actor_uuid = UUID(str(user_id))
        expected_project = UUID(str(project_id)) if project_id is not None else None
        conversation_project = (
            UUID(str(conversation.project_id))
            if getattr(conversation, "project_id", None) is not None
            else None
        )
    except (TypeError, ValueError, AttributeError):
        return False
    if expected_project is None or conversation_project is None:
        return False
    if expected_project != conversation_project:
        return False

    owner_match = str(getattr(conversation, "user_id", "")) == str(actor_uuid)
    participant_match = False
    if not owner_match:
        try:
            participant_match = (
                await session.scalar(
                    select(ConversationParticipant.id).where(
                        ConversationParticipant.session_id == conversation.id,
                        ConversationParticipant.participant_type == "user",
                        ConversationParticipant.participant_id == str(actor_uuid),
                        ConversationParticipant.status == "joined",
                    )
                )
                is not None
            )
        except Exception:
            return False
    if not owner_match and not participant_match:
        return False
    try:
        return bool(
            await ProjectRepository.has_permission(
                session,
                project_id=expected_project,
                user_id=actor_uuid,
                permission="read",
            )
        )
    except Exception:
        return False


async def resolve_agent_run_origin(
    session: AsyncSession,
    *,
    agent_run_id: str | UUID | None,
    user_id: UUID,
    project_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """現在Runから親を辿り、閲覧可能な発生元チャットを返す。"""
    try:
        current_id = UUID(str(agent_run_id)) if agent_run_id else None
    except (TypeError, ValueError):
        return None
    if current_id is None:
        return None

    visited: set[UUID] = set()
    run = await session.get(AgentRun, current_id)
    while run is not None and run.id not in visited:
        visited.add(run.id)
        if run.session_id is not None:
            access = await session.execute(
                select(ConversationSession).where(
                    ConversationSession.id == run.session_id,
                    ConversationSession.deleted_at.is_(None),
                )
            )
            conversation = access.scalar_one_or_none()
            if await conversation_reference_visible(
                session,
                conversation,
                user_id=user_id,
                project_id=project_id,
            ):
                return {
                    "session": conversation,
                    "source_run_id": run.id,
                    "trigger_message_id": run.trigger_message_id,
                }
        next_run_id = run.parent_run_id
        if next_run_id is None and run.root_run_id and run.root_run_id != run.id:
            next_run_id = run.root_run_id
        if next_run_id is None:
            break
        run = await session.get(AgentRun, next_run_id)
    return None


async def attach_workspace_file_reference(
    session: AsyncSession,
    *,
    task_id: UUID,
    project_id: UUID,
    user_id: UUID,
    path: str,
    display_name: str = "",
    metadata: dict[str, Any] | None = None,
) -> TaskReference | None:
    """タスクへ添付原本(workspace上のファイル)の参照を作る。"""
    raw_path = str(path or "").strip().replace("\\", "/")
    if not raw_path:
        return None
    if raw_path.startswith("/") or re.match(r"^[A-Za-z]:/", raw_path):
        raise ValueError("workspace file path must be project-relative")
    if ".." in PurePosixPath(raw_path).parts:
        raise ValueError("workspace file path must not traverse parent directories")

    project_prefix = f"_projects/project_{project_id}/"
    if raw_path.startswith("_projects/project_"):
        if not raw_path.startswith(project_prefix):
            raise ValueError("workspace file path belongs to a different project")
        target_path = raw_path[len(project_prefix) :]
    else:
        target_path = raw_path
    if not target_path:
        return None

    # Task reference APIと同じproject-relative path / dedupe形式へ揃える。
    dedupe_key = f"|{target_path[:1198]}|"
    existing = await session.execute(
        select(TaskReference).where(
            TaskReference.task_id == task_id,
            TaskReference.reference_type == "workspace_file",
            TaskReference.relation_type == "source",
            TaskReference.dedupe_key == dedupe_key,
        )
    )
    reference = existing.scalar_one_or_none()
    if reference is not None:
        return reference

    reference = TaskReference(
        task_id=task_id,
        project_id=project_id,
        reference_type="workspace_file",
        relation_type="source",
        target_path=target_path,
        display_name=(display_name or target_path.rsplit("/", 1)[-1])[:500],
        dedupe_key=dedupe_key,
        reference_metadata=metadata or {},
        created_by=user_id,
    )
    session.add(reference)
    await session.flush()
    return reference


async def attach_agent_run_source_reference(
    session: AsyncSession,
    *,
    task_id: UUID,
    project_id: UUID,
    user_id: UUID,
    agent_run_id: str | UUID | None,
) -> TaskReference | None:
    origin = await resolve_agent_run_origin(
        session,
        agent_run_id=agent_run_id,
        user_id=user_id,
        project_id=project_id,
    )
    if origin is None:
        return None

    conversation: ConversationSession = origin["session"]
    target_id = str(conversation.id)
    existing = await session.execute(
        select(TaskReference).where(
            TaskReference.task_id == task_id,
            TaskReference.reference_type == "conversation_session",
            TaskReference.relation_type == "source",
            TaskReference.dedupe_key == target_id,
        )
    )
    reference = existing.scalar_one_or_none()
    if reference is not None:
        return reference

    trigger_message_id = origin.get("trigger_message_id")
    reference = TaskReference(
        task_id=task_id,
        project_id=project_id,
        reference_type="conversation_session",
        relation_type="source",
        target_id=target_id,
        display_name=conversation.title or "無題の会話",
        dedupe_key=target_id,
        reference_metadata={
            "agent_run_id": str(origin["source_run_id"]),
            "trigger_message_id": str(trigger_message_id)
            if trigger_message_id
            else None,
            "title_snapshot": conversation.title or "無題の会話",
        },
        created_by=user_id,
    )
    session.add(reference)
    await session.flush()
    return reference


async def _workspace_file_exists(project_id: UUID, file_path: str) -> bool:
    from ..tools.file_explorer import get_root_dir, is_safe_workspace_path

    workspace = get_root_dir()
    root = workspace / await ProjectRepository.get_storage_path(project_id)
    path = PurePosixPath(file_path.replace("\\", "/").strip("/"))
    if ".." in path.parts:
        return False
    candidate = root.joinpath(*path.parts)
    try:
        return (
            is_safe_workspace_path(workspace, root)
            and is_safe_workspace_path(root, candidate)
            and candidate.is_file()
        )
    except (OSError, ValueError):
        return False


async def serialize_task_reference(
    session,
    reference: TaskReference,
    *,
    user_id: UUID,
    can_remove: bool,
    allowed_project_ids: set[UUID] | None = None,
    workspace_file_exists: Callable[[UUID, str], Awaitable[bool]] | None = None,
    redact_missing: bool = False,
) -> dict[str, Any]:
    from ..memory.models import ConversationMessage, DocsLibrary, KnowledgeNode
    from .docs_acl import can_read_node

    data = reference.to_dict()
    data.update(
        {
            "subtitle": None,
            "can_remove": can_remove,
            "exists": True,
            "open": {
                "id": reference.target_id,
                "path": reference.target_path,
                "url": reference.target_url,
            },
        }
    )
    def mark_missing(display_name: str | None = None) -> None:
        data.update(
            {
                "display_name": display_name or "参照先が見つかりません",
                "subtitle": "参照先が見つかりません",
                "exists": False,
            }
        )
        if redact_missing or allowed_project_ids is not None:
            # Explicit browse responses must not carry an identifier/path
            # for a reference that failed its in-scope ACL check.
            data.update(
                {
                    "target_id": None,
                    "target_path": None,
                    "target_url": None,
                    "metadata": {},
                    "open": {"id": None, "path": None, "url": None},
                    **({"display_name": "参照先が見つかりません"} if redact_missing else {}),
                }
            )
    if allowed_project_ids is not None and reference.project_id not in allowed_project_ids:
        mark_missing()
        return data
    if reference.reference_type in {"conversation_session", "conversation_message"}:
        conversation = None
        try:
            conversation_id = UUID(str(reference.target_id)) if reference.target_id else None
        except (TypeError, ValueError):
            conversation_id = None
        if conversation_id:
            result = await session.execute(
                select(ConversationSession).where(
                    ConversationSession.id == conversation_id,
                    ConversationSession.deleted_at.is_(None),
                )
            )
            candidate = result.scalar_one_or_none()
            if await conversation_reference_visible(
                session,
                candidate,
                user_id=user_id,
                project_id=reference.project_id,
            ):
                conversation = candidate
        if conversation is None:
            mark_missing(reference.display_name)
        else:
            metadata = reference.reference_metadata or {}
            message_id = metadata.get("message_id") or metadata.get("trigger_message_id")
            if reference.reference_type == "conversation_message" and message_id:
                try:
                    message_uuid = UUID(str(message_id))
                except (TypeError, ValueError):
                    message_uuid = None
                message = (
                    await session.get(ConversationMessage, message_uuid)
                    if message_uuid
                    else None
                )
                if (
                    message is None
                    or message.session_id != conversation.id
                    or message.deleted_at is not None
                ):
                    mark_missing(reference.display_name)
                else:
                    data["subtitle"] = "発生元メッセージ"
                    data["open"] = {
                        "id": conversation.id,
                        "path": f"/chat?s={conversation.id}&message={quote(str(message.id))}",
                        "url": None,
                    }
            else:
                data["subtitle"] = "チャットセッション"
            data["display_name"] = conversation.title or reference.display_name or "無題の会話"
    elif reference.reference_type == "docs_node":
        node = None
        try:
            node_id = UUID(str(reference.target_id)) if reference.target_id else None
        except (TypeError, ValueError):
            node_id = None
        if node_id:
            result = await session.execute(
                select(KnowledgeNode, DocsLibrary.owner_user_id)
                .join(DocsLibrary, KnowledgeNode.docs_library_id == DocsLibrary.id)
                .where(
                    KnowledgeNode.id == node_id,
                    KnowledgeNode.archived_at.is_(None),
                )
            )
            row = result.first()
            if row:
                candidate, owner_id = row
                if (
                    (allowed_project_ids is None
                     or getattr(candidate, "project_id", None) in allowed_project_ids)
                    and await can_read_node(session, candidate, user_id)
                ):
                    node = candidate
        if node is None:
            mark_missing(reference.display_name)
        else:
            data["display_name"] = node.title or reference.display_name or "Docsノード"
            data["subtitle"] = "Docs"
            data["open"] = {"id": node.id, "path": f"/docs/{node.id}", "url": None}
    elif reference.reference_type == "workspace_file":
        if not reference.target_path:
            mark_missing(reference.display_name)
        else:
            check_exists = workspace_file_exists or _workspace_file_exists
            exists = await check_exists(reference.project_id, reference.target_path)
            data["exists"] = exists
            if exists:
                data["subtitle"] = "library"
            else:
                mark_missing(reference.display_name)
    elif reference.reference_type == "url":
        data["subtitle"] = "URL"
        data["exists"] = bool(reference.target_url)
    return data

async def serialize_task_relation(
    session,
    relation: TaskRelation,
    *,
    current_task_id: UUID,
    user_id: UUID,
    can_remove: bool,
    service,
    allowed_project_ids: set[UUID] | None = None,
) -> dict:
    from sqlalchemy.orm import load_only

    from ..memory.models import Project, Task
    from .task_management._shared import TaskManagementError

    target_id = (
        relation.task_b_id
        if relation.task_a_id == current_task_id
        else relation.task_a_id
        if relation.task_b_id == current_task_id
        else None
    )
    data = {
        "id": f"task-relation:{relation.id}",
        "reference_type": "task",
        "relation_type": relation.relation_type,
        "display_name": "参照先が見つかりません",
        "subtitle": "参照先が見つかりません",
        "target_id": None,
        "target_path": None,
        "target_url": None,
        "metadata": {},
        "created_by": str(relation.created_by) if relation.created_by else None,
        "created_at": relation.created_at.isoformat() if relation.created_at else None,
        "can_remove": can_remove,
        "exists": False,
        "open": {
            "id": None,
            "path": None,
            "url": None,
        },
    }
    if target_id is None:
        return data
    result = await session.execute(
        select(Task, Project.name)
        .options(load_only(Task.id, Task.project_id, Task.title, Task.status))
        .join(Project, Task.project_id == Project.id)
        .where(Task.id == target_id, Task.deleted_at.is_(None))
    )
    row = result.first()
    if row is None:
        return data
    target_task, project_name = row
    if allowed_project_ids is not None and target_task.project_id not in allowed_project_ids:
        return data
    try:
        await service.require_project_permission(
            session,
            project_id=target_task.project_id,
            user_id=user_id,
            permission="read",
        )
    except TaskManagementError:
        return data
    data.update(
        {
            "display_name": target_task.title,
            "subtitle": f"{project_name} · {target_task.status}",
            "target_id": str(target_task.id),
            "exists": True,
            "open": {
                "id": str(target_task.id),
                "path": f"/tasks?detail={target_task.id}",
                "url": None,
            },
        }
    )
    return data
