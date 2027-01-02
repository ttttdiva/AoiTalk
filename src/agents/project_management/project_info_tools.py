"""Docs正本の案件情報関連ツール。"""

from __future__ import annotations

import json
import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path
from uuid import UUID
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import select

from ...tools.core import tool
from ...services.project_qa_candidate_service import (
    _normalized_question_hash,
    find_existing_project_qa_entry,
    is_project_qa_entry_closed,
)
from .common import (
    _clean_text,
    _json as _base_json,
    _management_documents_from_project,
    _nullable_text,
    _one_of,
    _parse_datetime,
    _parse_optional_uuid,
    _project_reference_match_score,
    _resolve_actor_and_project,
    _resolve_operator_user_id,
    _resolve_project,
    _run_async,
)

from ...services.task_management._shared import localize_record_times


def _json(data):
    return _base_json(localize_record_times(data))


logger = logging.getLogger(__name__)


def _reference_key(value):
    value = value.strip()
    try:
        return str(UUID(value))
    except ValueError:
        pass
    parts = urlsplit(value)
    if parts.scheme.casefold() in {"http", "https"} and parts.hostname:
        host = parts.hostname.casefold()
        try:
            port = parts.port
        except ValueError:
            return value
        if port and not ((parts.scheme.casefold(), port) in {("http", 80), ("https", 443)}):
            host += f":{port}"
        return urlunsplit((parts.scheme.casefold(), host, parts.path or "/", parts.query, parts.fragment))
    return value


async def _project_tree_revisions(session, root, *, lock=False):
    """Hash each subtree so edits to content below a heading change its revision."""
    from ...memory.models import KnowledgeNode
    stmt = select(KnowledgeNode).where(
        KnowledgeNode.project_id == root.project_id,
        KnowledgeNode.docs_library_id == root.docs_library_id,
        KnowledgeNode.archived_at.is_(None),
    ).order_by(KnowledgeNode.id).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    rows = list((await session.execute(stmt)).scalars().all())
    by_parent = {}
    for row in rows:
        by_parent.setdefault(row.parent_id, []).append(row)
    result = {}
    visiting = set()
    def visit(row):
        if row.id in visiting:
            raise ValueError("案件情報の構造が循環しています。")
        visiting.add(row.id)
        children = sorted((visit(child) for child in by_parent.get(row.id, [])))
        payload = [str(row.id), str(row.parent_id), row.title, row.description,
                   row.body_json, row.body_text, row.sort_order, children]
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                           default=str).encode("utf-8")).hexdigest()
        result[str(row.id)] = digest
        visiting.remove(row.id)
        return digest
    visit(root)
    return result, rows


class _ProjectInfoToolError(ValueError):
    def __init__(self, message: str, *, error_code: str = "") -> None:
        super().__init__(message)
        self.error_code = error_code


project_qa_statuses = {
    "unanswered",
    "answered",
    "stale",
    "cancelled",
    "archived",
}
project_qa_review_states = {"candidate", "accepted", "rejected"}


def _normalize_management_file_path(
    project_id: UUID,
    storage_root: Path,
    value: str,
) -> str:
    text = str(value or "").strip().replace("\\", "/")
    prefix = f"_projects/project_{project_id}/"
    if text.lower().startswith(prefix.lower()):
        text = text[len(prefix) :]
    text = text.lstrip("/")
    if not text or Path(text).is_absolute():
        raise ValueError("Management file path must be relative to the project workspace.")

    target = (storage_root / Path(text)).resolve()
    try:
        target.relative_to(storage_root.resolve())
    except ValueError as exc:
        raise ValueError("Management file path escapes the project workspace.") from exc
    if not target.is_file():
        raise FileNotFoundError(f"Management file was not found: {text}")
    return text


def _clip_project_info_text(value: object, max_chars: int) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 1)].rstrip() + "..."


def _bounded_project_info_limit(value: object, default: int) -> int:
    try:
        parsed = int(value or default)
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, 50))


def _json_array(value: str) -> list:
    if not str(value or "").strip():
        return []
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        raise ValueError("JSON value must be an array.")
    return parsed


def _apply_project_qa_content_update(
    entry,
    *,
    is_new_entry: bool,
    target_answer: str | None,
    answer_was_provided: bool,
    clear_answer: bool,
    status: str,
    review_state: str,
) -> None:
    """Apply explicit tool fields without implicitly reopening or erasing closed Q&A."""
    was_closed = not is_new_entry and is_project_qa_entry_closed(entry)
    if is_new_entry or answer_was_provided or clear_answer:
        entry.answer = target_answer
    if is_new_entry or status.strip() or (
        not was_closed and (answer_was_provided or clear_answer)
    ):
        entry.status = _one_of(
            status,
            project_qa_statuses,
            "answered" if target_answer else "unanswered",
        )
    if is_new_entry or review_state.strip() or not was_closed:
        entry.review_state = _one_of(
            review_state,
            project_qa_review_states,
            "accepted",
        )


def _compact_project_information_payload(
    payload: dict,
    *,
    docs_node_chars: int,
    record_table_limit: int,
) -> dict:
    project = payload.get("project") if isinstance(payload.get("project"), dict) else {}
    node = payload.get("node") if isinstance(payload.get("node"), dict) else {}
    record_tables = (
        payload.get("record_tables")
        if isinstance(payload.get("record_tables"), list)
        else []
    )
    qa_entries = (
        payload.get("qa_entries")
        if isinstance(payload.get("qa_entries"), list)
        else []
    )
    return {
        "document": payload.get("document"),
        "project": {
            "id": project.get("id"),
            "name": project.get("name"),
            "slug": project.get("slug"),
            "description": _clip_project_info_text(project.get("description"), 240),
            "knowledge_node_id": project.get("knowledge_node_id"),
        },
        "counts": {
            "qa_entries": len(qa_entries),
            "record_tables": len(record_tables),
            "management_documents": len(payload.get("management_documents") or []),
        },
        "node": {
            "id": node.get("id"),
            "title": node.get("title"),
            "body_text": _clip_project_info_text(
                node.get("body_text"),
                docs_node_chars,
            ),
            "updated_at": node.get("updated_at"),
        },
        "qa_entries": [
            {
                "id": item.get("id"),
                "question": _clip_project_info_text(item.get("question"), 180),
                "answer": _clip_project_info_text(item.get("answer"), 220),
                "status": item.get("status"),
                "archived": item.get("archived", False),
                "review_state": item.get("review_state"),
                "asked_count": item.get("asked_count"),
            }
            for item in qa_entries[:8]
            if isinstance(item, dict)
        ],
        "record_tables": record_tables[:record_table_limit],
        "management_documents": payload.get("management_documents") or [],
        "output_note": (
            "案件情報の正本はDocs nodeです。"
            "必要な場合だけ detail_level='full' で全文を取得してください。"
        ),
    }


async def _project_information_document(session, node, user_id, project_id, *, full, node_chars):
    """Use the same authorized, paged document projection as docs_read."""
    from ...services.docs_graph_service import DocsGraphService
    from ...services.docs_read_projection import build_docs_read_projection

    depth = 32 if full else 3
    cursor = ""
    nodes = []
    by_id = {}
    total = 0
    truncated = False
    continuation = None
    coverage_reasons = set()
    while True:
        page = await build_docs_read_projection(
            DocsGraphService(session), node, user_id, turn_project_id=project_id,
            depth=depth, cursor=cursor, page_chars=32000,
        )
        coverage_reasons.update(page["coverage_reasons"])
        for segment in page["segments"]:
            node_id = segment["node_id"]
            kind = segment["kind"]
            if kind == "title" and node_id not in by_id:
                item = {"node_id": node_id, "title": "", "depth": segment["depth"],
                        "parent_id": segment.get("parent_id"), "body": ""}
                nodes.append(item)
                by_id[node_id] = item
            item = by_id.get(node_id)
            if item is None or kind not in {"title", "description", "content"}:
                continue
            text = segment["text"]
            key = "title" if kind == "title" else "body"
            if key == "body":
                available_node = max(0, (node_chars if full else 200) - len(item[key]))
                if len(text) > available_node:
                    truncated = True
                    if continuation is None:
                        continuation = {"target": node_id, "view": "document", "depth": 0,
                                        "kind": kind, "offset": segment["offset"] + available_node}
                text = text[:available_node]
            available = max(0, 60000 - total) if full else len(text)
            if len(text) > available:
                truncated = True
                if continuation is None:
                    continuation = {"target": node_id, "view": "document", "depth": 0,
                                    "kind": kind, "offset": segment["offset"] + available}
                text = text[:available]
            item[key] += text
            total += len(text)
            if full and total >= 60000:
                break
        if (full and total >= 60000) or not page["has_more"]:
            if page["has_more"] and not continuation:
                truncated = True
                continuation = {"target": str(node.id), "view": "document", "depth": depth,
                                "instruction": "Read pages with docs_read until the next unread segment."}
            break
        cursor = page["next_cursor"]
    if coverage_reasons:
        truncated = True
    revisions, _ = await _project_tree_revisions(session, node)
    for item in nodes:
        item["revision"] = revisions.get(item["node_id"])
    if not full and len(nodes) > 150:
        # A summary must show every top-level section before any deeper node: keep the shallowest 150 nodes
        # (document order within a depth) instead of the first 150 in reading order.
        ranked = sorted(range(len(nodes)), key=lambda index: (nodes[index]["depth"], index))[:150]
        keep = set(ranked)
        nodes = [item for index, item in enumerate(nodes) if index in keep]
        truncated = True
    if truncated and continuation is None:
        # The outline was cut by the projection's own limits: tell the reader how to go deeper instead of
        # leaving it to assume this is the whole document.
        continuation = {"target": str(node.id), "view": "document",
                        "instruction": "This is a partial outline. Call docs_read with the node_id of the section you need to read its full subtree."}
    return {"nodes": nodes, "truncated": truncated, "continuation": continuation,
            "coverage_reasons": sorted(coverage_reasons)}


def _empty_project_information_node() -> dict:
    """Return the read-compatible empty shape used before a Docs node exists."""
    return {
        "id": None,
        "docs_library_id": None,
        "parent_id": None,
        "root_page_id": None,
        "project_id": None,
        "title": "",
        "body_json": {},
        "body_text": "",
        "display_props": {},
        "query_json": None,
        "view_json": {},
        "day_date": None,
        "sort_order": None,
        "created_by": None,
        "updated_by": None,
        "created_at": None,
        "updated_at": None,
        "archived_at": None,
    }


def build_project_info_tools() -> list:
    """Docs正本の案件情報ツール群を生成して返す。"""

    @tool
    def get_project_context(project_id: str = "") -> str:
        """Get the currently selected Project context or a specific Project."""
        from ...memory.database import get_database_manager
        from ...services.project_context import (
            ProjectContextResolver,
            format_project_context_for_prompt,
            get_runtime_project_context,
        )
        from ...services.turn_context import get_turn_context

        turn_project_id = str(get_turn_context().project_id or "").strip()
        runtime_project_id = str(
            (get_runtime_project_context() or {}).get("id") or ""
        ).strip()
        if not project_id and not runtime_project_id and not turn_project_id:
            return "No active project context."

        async def _resolve_context():
            db_manager = get_database_manager()
            session = await db_manager.get_session()
            try:
                user_id = await _resolve_operator_user_id(session)
                project_ref = project_id or runtime_project_id or turn_project_id
                if not project_ref:
                    return None
                project = await _resolve_project(
                    session,
                    project_ref,
                    user_id=user_id,
                    permission="read",
                )
            finally:
                await session.close()

            resolver = ProjectContextResolver(db_manager=db_manager)
            return await resolver.get_project_context(
                str(project.id), user_id=str(user_id)
            )

        context = _run_async(_resolve_context())
        if not context:
            return f"Project not found: {project_id}"
        return format_project_context_for_prompt(context)

    @tool
    def list_projects(project: str = "") -> str:
        """List accessible project IDs, names, slugs and states. Filter by UUID, slug, name or alias.
        Use get_project_context or list_project_information for details.
        """

        from ...memory.database import get_database_manager
        from ...memory.models import Project, User
        from ...memory.project_repository import ProjectRepository, is_foreign_default_inbox_project

        async def _list():
            db = get_database_manager()
            session = await db.get_session()
            try:
                operator_user_id = await _resolve_operator_user_id(session)
                user = await session.get(User, operator_user_id)
                is_admin = user.role == "admin"
                project_filter = (project or "").strip()
                columns = (
                    Project.id, Project.name, Project.slug, Project.is_completed,
                    Project.space_id, Project.owner_id,
                )
                if project_filter:
                    # Only a filtered lookup needs aliases. Existing aliases may reside
                    # in either column and old metadata may have been written as a string.
                    columns += (Project.aliases, Project.project_metadata)
                query = (
                    select(*columns)
                    .where(Project.deleted_at.is_(None))
                    .order_by(Project.updated_at.desc(), Project.id)
                )
                if not is_admin:
                    visible = await ProjectRepository.get_accessible_project_ids(session, operator_user_id)
                    query = query.where(Project.id.in_(visible))
                projects = []
                for item in (await session.execute(query)).all():
                    if not is_admin and is_foreign_default_inbox_project(item, operator_user_id):
                        continue
                    summary = {
                        "id": str(item.id), "name": item.name, "slug": item.slug,
                        "is_completed": bool(item.is_completed),
                        "space_id": str(item.space_id) if item.space_id else None,
                    }
                    if project_filter and not _project_reference_match_score(
                        {
                            **summary, "aliases": item.aliases, "metadata": item.project_metadata,
                            "project_metadata": item.project_metadata,
                        },
                        project_filter,
                    ):
                        continue
                    projects.append(summary)
                return projects
            finally:
                await session.close()

        projects = _run_async(_list())
        from ...services.turn_task_visibility import note_projects_seen_in_turn
        note_projects_seen_in_turn(item["id"] for item in projects)
        return json.dumps(projects, ensure_ascii=False, separators=(",", ":"))

    @tool
    def list_project_information(
        project: str = "",
        project_id: str = "",
        include_archived: bool = False,
        detail_level: str = "summary",
        limit_record_tables: int = 8,
        docs_node_chars: int = 2000,
    ) -> str:
        """Read the canonical project information Docs source of truth before answering or editing project facts. Prefer detail_level='full' before a write. Summary returns a heading tree and excerpts; full returns document content with limits. Continue with docs_read using the indicated node and position. The response includes accepted Q&A, record tables, and references; review-only candidates are exposed only through the dedicated candidate queue. Use it as grounded evidence and do not invent missing facts."""
        from ...memory.database import get_database_manager
        from ...memory.models import KnowledgeNode, Project, ProjectQaEntry, RecordTable
        from ...services.project_information_docs import (
            serialize_project_information_node,
        )
        from ...services.docs_acl import can_read_node
        from ...services.docs_graph_service import get_project_docs_library

        async def _list():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                    permission="read",
                )
                if resolved_project_id is None:
                    raise ValueError("No project could be resolved.")
                project_obj = await session.get(Project, resolved_project_id)
                if project_obj is None:
                    raise ValueError("Project not found.")

                node = None
                knowledge_node_id = getattr(project_obj, "knowledge_node_id", None)
                if knowledge_node_id:
                    node = await session.get(KnowledgeNode, knowledge_node_id)
                    if node and (
                        node.project_id != resolved_project_id
                        or node.archived_at is not None
                    ):
                        node = None
                if node is None:
                    node_result = await session.execute(
                        select(KnowledgeNode)
                        .where(
                            KnowledgeNode.project_id == resolved_project_id,
                            KnowledgeNode.system_key
                            == f"project_information:{resolved_project_id}",
                            KnowledgeNode.archived_at.is_(None),
                        )
                        .order_by(KnowledgeNode.updated_at.desc())
                        .limit(1)
                    )
                    node = node_result.scalar_one_or_none()

                library = await get_project_docs_library(
                    session, project_id=resolved_project_id, actor_user_id=user_id,
                )
                if node and (not library or node.docs_library_id != library.id
                             or not await can_read_node(session, node, user_id)):
                    node = None
                is_full = str(detail_level or "summary").strip().casefold() in {
                    "full", "all", "detail", "detailed"
                }
                document = (await _project_information_document(
                    session, node, user_id, resolved_project_id, full=is_full,
                    node_chars=max(1, int(docs_node_chars or 2000)),
                )) if node else None

                record_tables_result = await session.execute(
                    select(RecordTable)
                    .where(
                        RecordTable.project_id == resolved_project_id,
                        RecordTable.deleted_at.is_(None),
                    )
                    .order_by(RecordTable.sort_order, RecordTable.created_at)
                )
                qa_stmt = select(ProjectQaEntry).where(
                    ProjectQaEntry.project_id == resolved_project_id,
                    ProjectQaEntry.review_state == "accepted",
                )
                if not include_archived:
                    qa_stmt = qa_stmt.where(ProjectQaEntry.status != "archived", ProjectQaEntry.deleted_at.is_(None))
                qa_entries_result = await session.execute(
                    qa_stmt.order_by(ProjectQaEntry.updated_at.desc())
                )
                payload = {
                    "document": document,
                    "project": project_obj.to_dict(),
                    "node": (
                        serialize_project_information_node(node)
                        if node
                        else _empty_project_information_node()
                    ),
                    "management_documents": _management_documents_from_project(project_obj),
                    "record_tables": [
                        {
                            "id": str(table.id),
                            "name": table.name,
                            "description": table.description,
                            "filer_name": f"{table.name}.dbtable",
                            "updated_at": (
                                table.updated_at.isoformat()
                                if table.updated_at
                                else None
                            ),
                        }
                        for table in record_tables_result.scalars().all()
                    ],
                    "qa_entries": [
                        {**entry.to_dict(), "archived": bool(entry.deleted_at or entry.status == "archived")}
                        for entry in qa_entries_result.scalars().all()
                    ],
                }
                if str(detail_level or "summary").strip().casefold() in {
                    "full",
                    "all",
                    "detail",
                    "detailed",
                }:
                    return payload
                return _compact_project_information_payload(
                    payload,
                    docs_node_chars=_bounded_project_info_limit(
                        docs_node_chars,
                        2000,
                    )
                    * 100,
                    record_table_limit=_bounded_project_info_limit(
                        limit_record_tables,
                        8,
                    ),
                )
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        try:
            payload = _run_async(_list())
            rendered = _json(payload)
            from ...services.turn_docs_visibility import note_docs_seen
            document = payload.get("document") or {}
            node = payload.get("node") or {}
            note_docs_seen([node.get("id"), *(item.get("node_id") for item in document.get("nodes", ()) if isinstance(item, dict))])
            return rendered
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    def _patch_project_information_doc_impl(
        project: str = "",
        project_id: str = "",
        title: str = "",
        body_text: str = "",
        append_text: str = "",
        section_heading: str = "",
        operation: str = "append",
        expected_revision: str = "",
        reference_target: str = "",
        change_summary: str = "",
        source_refs_json: str = "",
        update_reason: str = "案件情報Docs正本を更新",
    ) -> str:
        """案件情報のDocs正本を更新する。既定の operation は追記（append）。「足す・追記する・書き加える」の依頼は必ず operation='append' を使う（expected_revision は不要）。operation='replace' は利用者が節の内容を丸ごと入れ替えると明言したときだけ使い、list_project_information が返した節の revision を expected_revision に渡す。1 つの値（例: 納期の日付）を変えるときは、節の置き換えではなく docs_read で対象ノードを読んで docs_update_node で更新する。根拠がある場合は change_summary と source_refs_json (JSON array) を渡す。"""
        from ...memory.database import get_database_manager
        from ...memory.models import Project
        from ...services.project_information_docs import (
            serialize_project_information_node,
            update_project_information_doc,
        )

        async def _patch():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                    permission="write",
                )
                if resolved_project_id is None:
                    raise ValueError("No project could be resolved.")
                project_obj = await session.get(Project, resolved_project_id)
                if project_obj is None:
                    raise ValueError("Project not found.")
                if operation == "replace" and not body_text.strip() and not append_text.strip():
                    raise ValueError("入れ替え後の本文が空です。")
                if not body_text.strip() and not append_text.strip() and not title.strip() and operation != "delete":
                    raise ValueError("body_text, append_text, or title is required.")
                replacing = operation == "delete" or bool(body_text.strip() and (not section_heading.strip() or operation == "replace")) or (operation == "replace" and bool(append_text.strip()))
                root = None
                if replacing or reference_target:
                    if replacing and not expected_revision.strip():
                        raise ValueError("置き換えには expected_revision が必要です。")
                    from ...services.project_information_docs import ensure_project_information_doc
                    root = await ensure_project_information_doc(session, project=project_obj, user_id=user_id)
                from ...services.turn_context import get_turn_context
                from ...services.agent_authority_guard import _direct_human_turn
                if _direct_human_turn(get_turn_context()) and getattr(get_turn_context(), "agent_execution_binding", None):
                    from ...services.project_information_docs import ensure_project_information_doc
                    from ...services.tool_mutation_resource_guard import require_docs_target_in_turn
                    if root is None:
                        root = await ensure_project_information_doc(session, project=project_obj, user_id=user_id)
                    _, target_rows = await _project_tree_revisions(session, root, lock=True)
                    heading = section_heading.strip() or "概要"
                    target_section = next((row for row in target_rows if row.parent_id == root.id and row.title == heading), None)
                    require_docs_target_in_turn(
                        target_section.id if target_section is not None else root.id,
                        structural=operation == "delete",
                    )
                old_descendants = set()
                if replacing:
                    revisions, rows = await _project_tree_revisions(session, root, lock=True)
                    heading = section_heading.strip() or "概要"
                    section = next((row for row in rows if row.parent_id == root.id and row.title == heading), None)
                    if section is None or revisions.get(str(section.id)) != expected_revision:
                        raise _ProjectInfoToolError(
                            "読み取ったあとに内容が変わっています。読み直してからやり直してください。",
                            error_code="revision_conflict",
                        )
                    descendants = {section.id}
                    while True:
                        expanded = descendants | {row.id for row in rows if row.parent_id in descendants}
                        if expanded == descendants:
                            break
                        descendants = expanded
                    old_descendants = descendants - {section.id}
                    if operation == "delete":
                        from ...services.docs_graph_service import DocsGraphService
                        await DocsGraphService(session).archive_subtree(root=section, user_id=user_id)
                        await session.commit()
                        return {"success": True, "node": serialize_project_information_node(root)}
                if reference_target:
                    if root:
                        _, rows = await _project_tree_revisions(session, root, lock=True)
                        section = next((row for row in rows if row.parent_id == root.id and row.title == "概要"), None)
                        descendants = {section.id} if section else set()
                        while True:
                            expanded = descendants | {row.id for row in rows if row.parent_id in descendants}
                            if expanded == descendants:
                                break
                            descendants = expanded
                        target_key = _reference_key(reference_target)
                        for row in rows:
                            if row.id not in descendants:
                                continue
                            content = " ".join([row.title or "", row.description or "", str((row.body_json or {}).get("content") or "")])
                            candidates = re.findall(r"`([^`]+)`|\]\((https?://[^\s)]+)\)|\[\[([^\]|]+)", content)
                            if any(_reference_key(value) == target_key for group in candidates for value in group if value):
                                serialized = serialize_project_information_node(root)
                                await session.rollback()
                                return {"success": True, "already_present": True, "node": serialized}
                source_refs = _json_array(source_refs_json) if source_refs_json.strip() else []
                summary = _clean_text(
                    change_summary or update_reason,
                    "案件情報Docs正本を更新",
                )
                node = await update_project_information_doc(
                    session,
                    project=project_obj,
                    user_id=user_id,
                    title=title if title.strip() else None,
                    body_text=body_text if body_text.strip() else None,
                    append_text=append_text if append_text.strip() else None,
                    section_heading=section_heading if section_heading.strip() else None,
                    operation=_one_of(operation, {"append", "replace"}, "append"),
                    change_summary=summary,
                    source_refs=source_refs,
                )
                counts = {}
                if operation == "replace":
                    _, rows_after = await _project_tree_revisions(session, node)
                    descendants = {section.id}
                    while True:
                        expanded = descendants | {row.id for row in rows_after if row.parent_id in descendants}
                        if expanded == descendants:
                            break
                        descendants = expanded
                    new_descendants = descendants - {section.id}
                    counts = {"archived_count": len(old_descendants - new_descendants),
                              "added_count": len(new_descendants - old_descendants)}
                await session.commit()
                return {
                    "success": True,
                    **counts,
                    "node": serialize_project_information_node(node),
                    "index_pending": bool(getattr(node, "index_pending", False)),
                }
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        try:
            return _json(_run_async(_patch()))
        except _ProjectInfoToolError as exc:
            payload = {"success": False, "error": str(exc)}
            if exc.error_code:
                payload["error_code"] = exc.error_code
            return _json(payload)
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    @tool
    def patch_project_information_doc(
        project: str = "",
        project_id: str = "",
        title: str = "",
        body_text: str = "",
        append_text: str = "",
        section_heading: str = "",
        operation: str = "append",
        expected_revision: str = "",
        change_summary: str = "",
        source_refs_json: str = "",
        update_reason: str = "案件情報Docs正本を更新",
    ) -> str:
        """案件情報を更新する。Docsに残す依頼で検索・確認しても話題に合うノードがない場合、適切な節に append する。section_heading は更新対象の既存の節名。body_text は入れ替え後の本文であり、節名ではない。title は案件の題名に関する引数で、本文や対象節の指定には使わない。節の題名は replace では変わらず、変更は docs_update_node を使う。既定は追記（operation='append'）。追記は append_text に本文を渡す。operation='replace' は節の内容を丸ごと入れ替えると明言したときだけ使い、body_text に空でない本文を渡し、list_project_information が返した節の revision を expected_revision に渡す（delete も同様）。1 つの値は docs_read で読み docs_update_node で更新する。根拠があれば change_summary と source_refs_json を渡す。"""
        return _patch_project_information_doc_impl(
            project=project,
            project_id=project_id,
            title=title,
            body_text=body_text,
            append_text=append_text,
            section_heading=section_heading,
            operation=operation,
            expected_revision=expected_revision,
            change_summary=change_summary,
            source_refs_json=source_refs_json,
            update_reason=update_reason,
        )

    @tool
    def attach_project_information_reference(
        title: str,
        project: str = "",
        project_id: str = "",
        file_path: str = "",
        external_url: str = "",
        record_table_id: str = "",
        description: str = "",
    ) -> str:
        """Append a reference link to the canonical project information Docs node."""
        target = file_path.strip() or external_url.strip() or record_table_id.strip()
        if not title.strip() or not target:
            return _json({"success": False, "error": "title and a reference target are required."})
        append_text = "\n".join(
            [
                "## 参照追加",
                "",
                f"- **{title.strip()}**: `{target}`"
                + (f" - {description.strip()}" if description.strip() else ""),
                "",
            ]
        )
        return _patch_project_information_doc_impl(
            project=project,
            project_id=project_id,
            append_text=append_text,
            reference_target=target,
            update_reason="案件情報Docs正本へ参照を追加",
        )

    @tool
    def organize_project_information_from_folder(
        folder_path: str = "",
        project: str = "",
        project_id: str = "",
        apply: bool = False,
        use_llm: bool = True,
        max_files: int = 80,
    ) -> str:
        """Scan a project filer folder and organize it into Docs. If degraded is true, tell the user that only part of the material could be organized."""
        from ...config import Config
        from ...memory.database import get_database_manager
        from ...memory.models import Project
        from ...memory.project_repository import ProjectRepository
        from ...services.project_information_organizer import organize_project_folder
        from ...tools.file_explorer import get_root_dir as get_workspace_root

        async def _organize():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                    permission="write",
                )
                if resolved_project_id is None:
                    raise ValueError("No project could be resolved.")

                project_obj = await session.get(Project, resolved_project_id)
                if project_obj is None:
                    raise ValueError("Project not found.")

                storage_root = await ProjectRepository.get_storage_path(
                    resolved_project_id
                )
                storage_root_path = (get_workspace_root() / storage_root).resolve()
                storage_root_path.mkdir(parents=True, exist_ok=True)

                config = None
                if use_llm:
                    try:
                        config = Config()
                        config.set("use_tools", False)
                    except Exception:
                        config = None

                return await organize_project_folder(
                    session,
                    project_id=resolved_project_id,
                    project_name=project_obj.name,
                    user_id=user_id,
                    storage_root=storage_root_path,
                    folder_path=folder_path,
                    apply=apply,
                    use_llm=use_llm,
                    config=config,
                    max_files=max(1, min(200, int(max_files or 80))),
                )
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        try:
            return _json(_run_async(_organize()))
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    @tool
    def configure_project_management_files(
        project: str = "",
        project_id: str = "",
        wbs_file: str = "",
        issue_file: str = "",
        risk_file: str = "",
        request_files_json: str = "",
    ) -> str:
        """Set project WBS, issue, risk, and request files using paths relative to the project workspace."""
        from ...memory.database import get_database_manager
        from ...memory.models import Project
        from ...memory.project_repository import ProjectRepository
        from ...tools.file_explorer import get_root_dir as get_workspace_root

        async def _configure():
            db = get_database_manager()
            session = await db.get_session()
            try:
                _, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                    permission="write",
                )
                if resolved_project_id is None:
                    raise ValueError("No project could be resolved.")
                project_obj = await session.get(Project, resolved_project_id)
                if project_obj is None:
                    raise ValueError("Project not found.")

                storage_path = await ProjectRepository.get_storage_path(
                    resolved_project_id
                )
                storage_root = (get_workspace_root() / storage_path).resolve()
                storage_root.mkdir(parents=True, exist_ok=True)

                metadata = dict(project_obj.project_metadata or {})
                management = dict(metadata.get("management") or {})
                updates = {
                    "wbs_file": wbs_file,
                    "issue_file": issue_file,
                    "risk_file": risk_file,
                }
                for key, value in updates.items():
                    if str(value or "").strip():
                        management[key] = _normalize_management_file_path(
                            resolved_project_id,
                            storage_root,
                            value,
                        )

                if request_files_json.strip():
                    decoded = json.loads(request_files_json)
                    if not isinstance(decoded, list):
                        raise ValueError("request_files_json must be a JSON array.")
                    management["request_files"] = [
                        _normalize_management_file_path(
                            resolved_project_id,
                            storage_root,
                            str(value),
                        )
                        for value in decoded
                    ]

                metadata["management"] = management
                project_obj.project_metadata = metadata
                project_obj.updated_at = datetime.utcnow()
                await session.commit()
                return {
                    "success": True,
                    "project_id": str(resolved_project_id),
                    "project_name": project_obj.name,
                    "management": management,
                }
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        try:
            return _json(_run_async(_configure()))
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    @tool
    def upsert_project_qa_entry(
        question: str,
        answer: str = "",
        clear_answer: bool = False,
        project: str = "",
        project_id: str = "",
        qa_entry_id: str = "",
        status: str = "",
        review_state: str = "",
        confidence: float = 1.0,
        source_session_id: str = "",
        source_message_ids_json: str = "",
        source_agent_run_ids_json: str = "",
        source_tool_call_ids_json: str = "",
        answer_source_refs_json: str = "",
    ) -> str:
        """Create or update an accepted Q&A entry linked to the project information Docs node."""
        from ...memory.database import get_database_manager
        from ...memory.models import Project, ProjectQaEntry
        from ...services.project_information_docs import ensure_project_information_doc

        async def _upsert():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                    permission="write",
                )
                if resolved_project_id is None:
                    raise ValueError("No project could be resolved.")
                project_obj = await session.get(Project, resolved_project_id)
                if project_obj is None:
                    raise ValueError("Project not found.")
                node = await ensure_project_information_doc(
                    session,
                    project=project_obj,
                    user_id=user_id,
                )
                target_question = _clean_text(question)
                if not target_question:
                    raise ValueError("question is required.")
                target_answer = _nullable_text(answer)
                question_hash = _normalized_question_hash(target_question)

                matching_entry = await find_existing_project_qa_entry(
                    session,
                    project_id=resolved_project_id,
                    question=target_question,
                    question_hash=question_hash,
                )
                entry = None
                parsed_entry_id = _parse_optional_uuid(qa_entry_id)
                if parsed_entry_id is not None:
                    entry = await session.get(ProjectQaEntry, parsed_entry_id)
                    if entry and entry.project_id != resolved_project_id:
                        raise ValueError("qa_entry_id belongs to another project.")
                if entry is not None and matching_entry is not None and matching_entry.id != entry.id:
                    raise ValueError("The same project question already exists.")
                if entry is None:
                    entry = matching_entry
                is_new_entry = entry is None
                if entry is None:
                    entry = ProjectQaEntry(
                        project_id=resolved_project_id,
                        knowledge_node_id=node.id,
                        created_by=user_id,
                        asked_count=0,
                        origin="manual",
                        version=1,
                    )
                    session.add(entry)

                now = datetime.utcnow()
                entry.knowledge_node_id = node.id
                entry.question = target_question
                entry.normalized_question_hash = question_hash
                was_archived = bool(entry.deleted_at or entry.status == "archived")
                entry.deleted_at = None
                if was_archived:
                    entry.status = "answered" if entry.answer else "unanswered"
                _apply_project_qa_content_update(
                    entry,
                    is_new_entry=is_new_entry,
                    target_answer=target_answer,
                    answer_was_provided=bool(answer.strip()),
                    clear_answer=clear_answer,
                    status=status,
                    # This is an explicit tool mutation, never an inferred
                    # candidate.  Ignore a caller-supplied candidate state so
                    # the canonical Project Information record cannot be
                    # accidentally routed into the review queue.
                    review_state="accepted",
                )
                entry.confidence = max(0.0, min(1.0, float(confidence or 1.0)))
                entry.asked_count = max(1, int(entry.asked_count or 0) + 1)
                if source_session_id.strip():
                    entry.source_session_id = _parse_optional_uuid(source_session_id)
                if source_message_ids_json.strip():
                    entry.source_message_ids = _json_array(source_message_ids_json)
                if source_agent_run_ids_json.strip():
                    entry.source_agent_run_ids = _json_array(source_agent_run_ids_json)
                if source_tool_call_ids_json.strip():
                    entry.source_tool_call_ids = _json_array(source_tool_call_ids_json)
                if answer_source_refs_json.strip():
                    entry.answer_source_refs = _json_array(answer_source_refs_json)
                entry.updated_by = user_id
                entry.last_asked_at = now
                entry.updated_at = now
                # This tool is invoked only after the authorized actor has
                # explicitly requested the Q&A mutation.  Keep its
                # provenance distinct from inferred/background candidates so
                # cleanup cannot classify a durable manual fact as legacy
                # automation.  Existing rows get a fresh optimistic version
                # token before the transaction commits.
                if hasattr(entry, "origin"):
                    entry.origin = "manual"
                if hasattr(entry, "created_by_agent"):
                    entry.created_by_agent = False
                if not is_new_entry and hasattr(entry, "version"):
                    entry.version = max(1, int(entry.version or 1)) + 1
                await session.commit()
                return {"success": True, "qa_entry": entry.to_dict()}
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        try:
            return _json(_run_async(_upsert()))
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    @tool
    def archive_project_qa_entry(qa_entry_id: str) -> str:
        """Archive a project Q&A entry without hard-deleting it."""
        from ...memory.database import get_database_manager
        from ...memory.models import ProjectQaEntry

        async def _archive():
            db = get_database_manager()
            session = await db.get_session()
            try:
                entry = await session.get(ProjectQaEntry, UUID(qa_entry_id))
                if entry is None or entry.deleted_at is not None:
                    raise ValueError("Project Q&A entry not found.")
                await _resolve_actor_and_project(
                    session,
                    project_id=str(entry.project_id),
                    permission="write",
                )
                now = datetime.utcnow()
                entry.status = "archived"
                entry.deleted_at = now
                entry.updated_at = now
                await session.commit()
                return {"success": True, "qa_entry_id": str(entry.id)}
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        try:
            return _json(_run_async(_archive()))
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    @tool
    def list_project_tasks_changed_since(
        project: str = "",
        project_id: str = "",
        changed_after: str = "",
        limit: int = 50,
    ) -> str:
        """List project tasks changed after an explicit timestamp."""
        from ...memory.database import get_database_manager
        from ...memory.models import Task

        async def _list_changed():
            db = get_database_manager()
            session = await db.get_session()
            try:
                _, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                    permission="read",
                )
                if resolved_project_id is None:
                    raise ValueError("No project could be resolved.")
                checkpoint = _parse_datetime(changed_after)
                from sqlalchemy.orm import selectinload
                from ...services.task_management.effective_state import effective_states
                stmt = select(Task).options(selectinload(Task.recurrence_rule)).where(
                    Task.project_id == resolved_project_id,
                    Task.archived_at.is_(None),
                    Task.deleted_at.is_(None),
                )
                if checkpoint is not None:
                    stmt = stmt.where(Task.updated_at > checkpoint)
                stmt = stmt.order_by(Task.updated_at.asc()).limit(
                    max(1, min(int(limit or 50), 200))
                )
                result = await session.execute(stmt)
                tasks = list(result.scalars().all())
                states = await effective_states(session, tasks)
                next_checkpoint = checkpoint
                for task in tasks:
                    if task.updated_at and (
                        next_checkpoint is None or task.updated_at > next_checkpoint
                    ):
                        next_checkpoint = task.updated_at
                return {
                    "project_id": str(resolved_project_id),
                    "changed_after": (
                        checkpoint.isoformat() if checkpoint else None
                    ),
                    "recommended_next_checkpoint": (
                        next_checkpoint.isoformat() if next_checkpoint else None
                    ),
                    "tasks": [
                        {
                            "id": str(task.id),
                            "title": task.title,
                            "description": task.description,
                            "status": task.status,
                            "effective_status": states[task.id].status,
                            **({"recurrence": states[task.id].recurrence(task.recurrence_rule)} if states[task.id].is_recurring else {}),
                            "priority": task.priority,
                            "source": task.source,
                            "created_at": (
                                task.created_at.isoformat()
                                if task.created_at
                                else None
                            ),
                            "updated_at": (
                                task.updated_at.isoformat()
                                if task.updated_at
                                else None
                            ),
                            "completed_at": (
                                task.completed_at.isoformat()
                                if task.completed_at
                                else None
                            ),
                            "metadata": task.task_metadata or {},
                        }
                        for task in tasks
                    ],
                }
            finally:
                await session.close()

        try:
            return _json(_run_async(_list_changed()))
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    return [
        get_project_context,
        list_projects,
        list_project_information,
        patch_project_information_doc,
        attach_project_information_reference,
        organize_project_information_from_folder,
        configure_project_management_files,
        upsert_project_qa_entry,
        archive_project_qa_entry,
        list_project_tasks_changed_since,
    ]
