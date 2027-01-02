"""Bind a Task to one canonical project note in the caller's transaction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...memory.models import (
    KnowledgeField, KnowledgeFieldValue, KnowledgeNode, KnowledgeSupertag, Project, Task,
)
from ..docs_graph_service import DocsGraphService, normalize_docs_title_identity
from ..docs_workspace import get_canonical_project_information_node
from ..project_information_docs import ensure_project_information_doc, is_default_inbox_project
from ._shared import TaskManagementError
from .relations import _project_for

_DEFAULT_LINES = ("日時", "出席者", "議題", "メモ")


async def _tag(session, root, project, actor, meeting):
    key = "meeting_note" if meeting else "task"
    tag = await session.scalar(
        select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == root.docs_library_id,
            KnowledgeSupertag.system_key == key,
        ).with_for_update()
    )
    if tag is not None:
        return tag
    if not meeting or project.owner_id != actor:
        raise TaskManagementError("所有者によるDocsの定義の初期化が必要です。", 409)
    tag = KnowledgeSupertag(
        docs_library_id=root.docs_library_id, system_key=key, definition_role="record_schema",
        name="議事メモ", base_type="meeting", icon="notebook", color="#0ea5e9",
        title_template="{project} {date} 議事メモ",
        template_json={"blocks": [{"text": line} for line in _DEFAULT_LINES]},
    )
    session.add(tag)
    await session.flush()
    return tag


def _template(tag, project):
    day = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    default = f"{project.name} {day} 議事メモ"
    pattern = (tag.title_template or "").strip() or default
    title = pattern.replace("{project}", project.name).replace("{project_name}", project.name).replace("{date}", day)
    blocks = tag.template_json.get("blocks") if isinstance(tag.template_json, dict) else None
    lines = [
        item["text"].strip() for item in (blocks if isinstance(blocks, list) else [])
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()
    ]
    return " ".join(title.split()) or default, lines or _DEFAULT_LINES


async def _meeting_parent(session, graph, root, project, actor):
    key = f"project_meeting_notes:{project.id}"
    await session.execute(
        text("select pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"{root.docs_library_id}:project-meetings:{project.id}"},
    )
    existing = await session.scalar(select(KnowledgeNode).where(
        KnowledgeNode.docs_library_id == root.docs_library_id,
        KnowledgeNode.system_key == key,
    ).with_for_update())
    if existing is not None:
        if existing.project_id != project.id:
            raise TaskManagementError("会議メモの保存先が一致しません。", 409)
        if existing.parent_id == root.id and existing.archived_at is None:
            return existing
    section, _ = await graph.ensure_system_node(
        docs_library_id=root.docs_library_id, parent=root, user_id=actor, project_id=project.id,
        system_key=key, title="会議メモ", body_json={"format": "doc_block", "block_type": "heading_2"},
    )
    return section


async def _meeting_fields(session, root, task, node, actor):
    fields = await session.scalars(select(KnowledgeField).where(
        KnowledgeField.docs_library_id == root.docs_library_id,
        KnowledgeField.system_key.in_(("meeting_project", "meeting_related_task")),
    ))
    for field in fields:
        project_field = field.system_key == "meeting_project"
        session.add(KnowledgeFieldValue(
            node_id=node.id, field_id=field.id, updated_by=actor,
            target_node_id=root.id if project_field else None,
            value_text=None if project_field else str(task.id),
        ))


async def _child(graph, node, actor, content, position, heading):
    body = {"format": "doc_block", "block_type": "heading_2" if heading else "paragraph"}
    title = content
    if ("\n" in content or "\r" in content or len(content) > 20_000
            or normalize_docs_title_identity(content) == normalize_docs_title_identity(node.title)):
        # Keep multiline text in an editable typed block, not in the title mirror.
        body.update(block_type="markdown", content=content.replace("\r\n", "\n").replace("\r", "\n"))
        title = "説明" if node.title != "説明" else "タスクの説明"
    await graph.create_node(
        docs_library_id=node.docs_library_id, parent=node, user_id=actor, project_id=node.project_id,
        title=title, body_json=body, sort_order=position,
    )


def _result(node, *, created):
    return {
        "created": created,
        "node": {
            "id": str(node.id), "title": node.title, "project_id": str(node.project_id),
            "parent_id": str(node.parent_id) if node.parent_id else None,
        },
    }


async def open_task_note(
    session: AsyncSession, service, actor: UUID, task_id: UUID, *, meeting: bool, expected: datetime | None,
) -> dict:
    project_id = await _project_for(session, task_id)
    await service._lock_project_acl_for_task_write(
        session, project_ids=[project_id], user_id=actor, require_read=True
    )
    project = await session.get(Project, project_id)
    if project is None:
        raise TaskManagementError("案件が見つかりません。", 404)
    if is_default_inbox_project(project) or project.is_completed:
        raise TaskManagementError("進行中の案件に移してから実行してください。", 409)
    task = await session.scalar(
        select(Task).where(Task.id == task_id, Task.project_id == project_id, Task.deleted_at.is_(None))
        .with_for_update().execution_options(populate_existing=True)
    )
    if task is None or task.archived_at is not None or task.source == "remote":
        raise TaskManagementError("タスクの状態または案件が変更されました。", 409)
    if not task.knowledge_node_id and expected is not None and task.updated_at != expected:
        raise TaskManagementError("タスクが更新されました。再読み込みしてください。", 409)
    try:
        root = await get_canonical_project_information_node(session, project_id=project_id)
        if root is None:
            root = await ensure_project_information_doc(session, project=project, user_id=actor)
        graph = DocsGraphService(session)
        if task.knowledge_node_id:
            # Never turn a Personal subtree into project-visible content.
            # Resolve the owner and bound node before touching any section.
            existing = await service._validate_knowledge_node_binding(
                session, task_project_id=project_id, knowledge_node_id=task.knowledge_node_id, user_id=actor
            )
            if existing.docs_library_id != root.docs_library_id or existing.project_id != project_id:
                raise TaskManagementError("既存のDocsノートが案件の保存先と一致しません。", 409)
            parent = await _meeting_parent(session, graph, root, project, actor) if meeting else root
            if existing.parent_id != parent.id or existing.root_page_id != (parent.root_page_id or parent.id):
                if expected is not None and task.updated_at != expected:
                    raise TaskManagementError("タスクが更新されました。再読み込みしてください。", 409)
                existing = await graph.move_node(node=existing, new_parent=parent, user_id=actor)
            return _result(existing, created=False)

        parent = await _meeting_parent(session, graph, root, project, actor) if meeting else root
        tag = await _tag(session, root, project, actor, meeting)
        if meeting:
            title, lines = _template(tag, project)
            body = {"format": "doc_block", "block_type": "heading_1"}
        else:
            title = task.title
            lines = [task.description] if task.description and task.description.strip() else []
            body = {"format": "task_note", "task_id": str(task.id)}
        node = await graph.create_node(
            docs_library_id=root.docs_library_id, user_id=actor, title=title, parent=parent,
            project_id=project_id, body_json=body,
            display_props={} if meeting else {"show_checkbox": True},
            description="" if meeting else task.description or "",
        )
        await service._validate_knowledge_node_binding(
            session, task_project_id=project_id, knowledge_node_id=node.id, user_id=actor
        )
        # Bind before attaching the task tag. Its ordinary creation hook would
        # otherwise synthesize a second Task for the same note.
        task.knowledge_node_id = node.id
        if not meeting:
            metadata = task.task_metadata if isinstance(task.task_metadata, dict) else {}
            task.task_metadata = {**metadata, "source": task.source, "knowledge_node_id": str(node.id)}
        await session.flush()
        await graph.add_tag(node=node, tag=tag, user_id=actor, task_project_id=project_id)
        for index, line in enumerate(lines, 1):
            await _child(graph, node, actor, line, index, meeting and index <= 2)
        if meeting:
            await _meeting_fields(session, root, task, node, actor)
        await session.flush()
        return _result(node, created=True)
    except PermissionError as exc:
        raise TaskManagementError("案件のDocsへの書き込み権限がありません。", 403) from exc
    except (ValueError, IntegrityError) as exc:
        raise TaskManagementError("案件のDocsの定義または保存先を確認してください。", 409) from exc
