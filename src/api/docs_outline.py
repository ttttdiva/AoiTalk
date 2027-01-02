"""Atomic edits of adjacent ordinary Docs outline rows.

All changes pass through the same graph/ACL/CAS writers as sync and REST.  In
particular a join archives its source, never hard-deletes a KnowledgeNode.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    DocsLibrary,
    KnowledgeAttachment,
    KnowledgeEdge,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodePlacement,
    KnowledgeNodeShare,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    Project,
    ProjectKnowledgeRef,
    Task,
    TaskReference,
)
from ..services.docs_acl import can_write_node
from ..services.docs_graph_service import (
    DocsGraphService,
    blank_paragraph_body_json,
    is_explicit_blank_paragraph,
)
from ..services.managed_docs_policy import assert_managed_docs_tree_mutation_allowed
from .docs_sync import (
    DocsOperationError,
    apply_docs_operation,
    ensure_docs_operation_is_fresh,
    serialize_docs_node_for_sync,
)


class PresentationRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: str = Field(min_length=1, max_length=64)
    pinned_sidebar: bool | None = Field(default=None, strict=True)
    show_checkbox: bool | None = Field(default=None, strict=True)
    checked: bool | None = Field(default=None, strict=True)
    aliases: list[str] | None = Field(default=None, max_length=20)


async def update_presentation(
    session: AsyncSession,
    graph: DocsGraphService,
    *,
    actor: UUID,
    library: DocsLibrary,
    node_id: UUID,
    body: PresentationRow,
) -> dict:
    patch = body.model_dump(exclude_unset=True, exclude={"expected_updated_at"})
    if not patch or any(value is None for value in patch.values()):
        raise DocsOperationError("表示設定を指定してください。")
    row = await session.scalar(
        select(KnowledgeNode)
        .where(
            KnowledgeNode.id == node_id,
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.archived_at.is_(None),
        )
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    )
    if not row or not await can_write_node(session, row, actor, library=library):
        raise DocsOperationError("この行を編集する権限がありません。", 403)
    if (
        row.system_key
        or row.app_id
        or (row.display_props or {}).get("system_managed")
        or await session.scalar(
            select(exists().where(Project.knowledge_node_id == node_id))
        )
    ):
        raise DocsOperationError("管理対象の行は通常の表示設定で変更できません。", 409)
    if "checked" in patch and await session.scalar(
        select(
            exists().where(Task.knowledge_node_id == node_id, Task.deleted_at.is_(None))
        )
    ):
        raise DocsOperationError(
            "連携済みタスクの状態はタスクから更新してください。", 409
        )
    await assert_managed_docs_tree_mutation_allowed(
        session, row, tool_name="docs_rest_presentation"
    )
    await ensure_docs_operation_is_fresh(
        session,
        docs_library_id=library.id,
        table="knowledge_nodes",
        action="update",
        entity_id=str(node_id),
        base_updated_at=body.expected_updated_at,
        require_base_version=True,
        user_id=actor,
    )
    if "aliases" in patch:
        names = [entry.strip() for entry in patch.pop("aliases")]
        if any(any(char in name for char in "\r\n\x00") for name in names):
            raise DocsOperationError("別名は1行ずつ指定してください。")
        row.aliases = list(dict.fromkeys(name for name in names if name))
    if patch:
        row.display_props = {**(row.display_props or {}), **patch}
    row.updated_by = actor
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    await graph.record_node_change(row, actor, "表示設定の変更", sync_references=False)
    await session.flush()
    result = await serialize_docs_node_for_sync(
        session, row, library=library, user_id=actor
    )
    return {"node": {**result, "permission": result["access"]}}


class DuplicateRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: str = Field(min_length=1, max_length=64)
    new_id: UUID


class SplitRow(DuplicateRow):
    left: str = Field(max_length=20000)
    right: str = Field(max_length=20000)
    before: bool = Field(default=False, strict=True)


class JoinRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: str = Field(min_length=1, max_length=64)
    previous_id: UUID
    previous_updated_at: str = Field(min_length=1, max_length=64)
    previous_title: str | None = Field(default=None, max_length=20000)
    title: str = Field(max_length=20000)


def conflict() -> DocsOperationError:
    return DocsOperationError(
        "行の内容または順序が変わりました。再読み込みしてください。", 409
    )


def content(title: str, original: KnowledgeNode | None = None) -> dict:
    if (
        len(title) > 20000
        or any(c in title for c in "\r\n\x00")
        or (title and not title.strip())
    ):
        raise DocsOperationError(
            "本文は空行または改行を含まない20,000文字以内の行にしてください。"
        )
    if title:
        if (original is None or title != original.title) and (
            re.match(r"^\s*(?:#{1,6}|[-*+])\s", title)
            or re.search(r"\[\[(?!(?:node|file):)[^\]]+\]\]", title)
        ):
            raise DocsOperationError(
                "見出し・箇条書きや参照は専用の形式で入力してください。"
            )
        return {"title": title}
    if original and (original.body_json or {}).get("block_type") not in (
        None,
        "paragraph",
    ):
        raise DocsOperationError("見出しは空にできません。")
    body = original.body_json if original is not None else None
    return {"title": "", "body_json": blank_paragraph_body_json(body)}


def editable_row(node: KnowledgeNode, *, duplicate: bool) -> None:
    body = node.body_json or {}
    if (
        node.node_type != "node"
        or node.system_key
        or node.app_id
        or node.day_date
        or node.archived_at
        or not node.parent_id
        or node.query_json
        or not isinstance(body, dict)
        or (
            not duplicate
            and body.get("block_type")
            not in (None, "paragraph", "heading_1", "heading_2", "heading_3")
        )
        or body.get("format") not in (None, "doc_block")
        or any(
            k in body for k in ("verbatim_blocks", "verbatim_content", "clip_ingest")
        )
        or (
            "content" in body
            and (not duplicate or body.get("block_type") not in ("markdown", "code"))
        )
        or (node.display_props or {}).get("system_managed")
        or (
            not node.title.strip()
            and not (
                node.is_explicit_blank
                and is_explicit_blank_paragraph(node.title, body, node.node_type)
            )
        )
    ):
        raise DocsOperationError("この種類の行は分割・結合できません。", 409)


async def ensure_detachable(session: AsyncSession, row: KnowledgeNode) -> None:
    """An archive would remove this row and *all* its descendants from view."""
    key = row.id
    if (
        row.description
        or row.aliases
        or row.display_props
        or row.view_json
        or (row.body_json or {}).get("block_type") not in (None, "paragraph")
        or set(row.body_json or {}) - {"format", "block_type", "blank"}
        or await session.scalar(
            select(
                or_(
                    exists().where(KnowledgeNode.parent_id == key),
                    exists().where(KnowledgeNodeShare.node_id == key),
                    exists().where(KnowledgeNodeSupertag.node_id == key),
                    exists().where(KnowledgeAttachment.node_id == key),
                    exists().where(
                        or_(
                            KnowledgeFieldValue.node_id == key,
                            KnowledgeFieldValue.target_node_id == key,
                        )
                    ),
                    exists().where(
                        or_(
                            KnowledgeNodePlacement.node_id == key,
                            KnowledgeNodePlacement.parent_node_id == key,
                        )
                    ),
                    exists().where(
                        or_(
                            KnowledgeEdge.target_node_id == key,
                            KnowledgeEdge.source_node_id == key,
                        )
                    ),
                    exists().where(ProjectKnowledgeRef.knowledge_node_id == key),
                    exists().where(TaskReference.target_id == str(key)),
                )
            )
        )
    ):
        raise DocsOperationError(
            "子・属性・参照・共有のある行を結合することはできません。", 409
        )


def position(a: float, b: float | None, direction: int) -> float | None:
    value = a + direction if b is None else a / 2 + b / 2
    if not math.isfinite(value) or direction * (value - a) <= 0:
        return None
    if b is not None and direction * (b - value) <= 0:
        return None
    return value


class Replacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    expected_updated_at: str = Field(min_length=1, max_length=64)
    title: str = Field(max_length=20000)


class ReplaceRows(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[Replacement] = Field(min_length=1, max_length=200)


async def replace_rows(
    session: AsyncSession,
    graph: DocsGraphService,
    *,
    actor: UUID,
    library: DocsLibrary,
    node_id: UUID,
    body: ReplaceRows,
) -> dict:
    """Replace and undo use the same compare-and-set batch, including blanks."""
    submitted = {row.id: row for row in body.rows}
    if len(submitted) != len(body.rows) or body.rows[0].id != node_id:
        raise DocsOperationError("同一行は1操作に1回だけ指定してください。")
    ids = tuple(submitted)
    original = await session.get(KnowledgeNode, node_id)
    if not original or original.docs_library_id != library.id:
        raise conflict()
    project_id = original.project_id
    if project_id:
        project = await session.scalar(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
        if not project or project.deleted_at or project.is_completed:
            raise conflict()
    active = (
        select(KnowledgeNode)
        .where(
            KnowledgeNode.id.in_(ids),
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.archived_at.is_(None),
            KnowledgeNode.project_id == project_id,
        )
        .order_by(KnowledgeNode.id)
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    )
    rows = (await session.scalars(active)).all()
    if len(rows) != len(ids):
        raise conflict()
    if await session.scalar(
        select(
            or_(
                exists().where(Project.knowledge_node_id.in_(ids)),
                exists().where(Task.knowledge_node_id.in_(ids)),
            )
        )
    ):
        raise DocsOperationError("案件やタスクの正本を一括置換できません。", 409)
    updates = {}
    for row in rows:
        if not await can_write_node(session, row, actor, library=library):
            raise DocsOperationError("一括編集できない行が含まれています。", 403)
        editable_row(row, duplicate=False)
        patch = submitted[row.id]
        updates[row.id] = content(patch.title, row)

    result = {}
    for row in rows:
        written = await apply_docs_operation(
            session,
            graph,
            user_id=actor,
            docs_library_id=library.id,
            table="knowledge_nodes",
            action="update",
            entity_id=str(row.id),
            payload=updates[row.id],
            base_updated_at=submitted[row.id].expected_updated_at,
            require_base_version=True,
            commit=False,
        )
        result[row.id] = {**written, "permission": written["access"]}
    return {"nodes": [result[key] for key in ids]}


async def edit_outline(
    session: AsyncSession,
    graph: DocsGraphService,
    *,
    library: DocsLibrary,
    actor: UUID,
    node_id: UUID,
    body: SplitRow | JoinRow | DuplicateRow,
) -> dict:
    src = await session.get(KnowledgeNode, node_id)
    if not src or src.docs_library_id != library.id or not src.parent_id:
        raise DocsOperationError("編集できる行が見つかりません。", 404)
    parent_id, project_id = src.parent_id, src.project_id
    if not await can_write_node(session, src, actor, library=library):
        raise DocsOperationError("この行を編集する権限がありません。", 403)
    # Serialize with the graph's project-before-node lock order. The shared
    # parent is the serialization point even when both children are blank.
    if project_id:
        project = await session.scalar(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not project or project.deleted_at or project.is_completed:
            raise conflict()
    parent = await session.scalar(
        select(KnowledgeNode)
        .where(KnowledgeNode.id == parent_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not parent
        or parent.archived_at
        or parent.docs_library_id != library.id
        or parent.project_id != project_id
        or not await can_write_node(session, parent, actor, library=library)
    ):
        raise DocsOperationError("親の編集権限を確認できません。", 403)
    ids = {node_id}
    if isinstance(body, JoinRow):
        ids.add(body.previous_id)
    affected = (
        select(KnowledgeNode)
        .where(
            KnowledgeNode.id.in_(ids),
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.parent_id == parent_id,
            KnowledgeNode.archived_at.is_(None),
        )
        .order_by(KnowledgeNode.id)
        .with_for_update(nowait=True)
        .execution_options(populate_existing=True)
    )
    rows = {item.id: item for item in (await session.scalars(affected)).all()}
    if set(rows) != ids or any(item.project_id != project_id for item in rows.values()):
        raise conflict()
    for item in rows.values():
        if not await can_write_node(session, item, actor, library=library):
            raise DocsOperationError("この行を編集する権限がありません。", 403)
        editable_row(item, duplicate=not isinstance(body, (SplitRow, JoinRow)))
    if await session.scalar(
        select(
            or_(
                exists().where(Project.knowledge_node_id.in_(ids)),
                exists().where(Task.knowledge_node_id.in_(ids)),
            )
        )
    ):
        raise DocsOperationError("案件やタスクの正本は分割・結合できません。", 409)
    # Match the browse cursor exactly: equal sort keys are ordered by UUID,
    # not creation time. Load only the adjacent key in the ordinary case.
    current = rows[node_id]
    before = isinstance(body, SplitRow) and body.before
    direction = -1 if isinstance(body, JoinRow) or before else 1
    sort = KnowledgeNode.sort_order
    identity = KnowledgeNode.id
    key = tuple_(sort, identity)
    anchor = (current.sort_order, current.id)
    neighbors = (
        select(
            identity,
            sort,
            KnowledgeNode.updated_at,
            KnowledgeNode.system_key,
            KnowledgeNode.project_id,
        )
        .where(
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.parent_id == parent_id,
            KnowledgeNode.archived_at.is_(None),
            key < anchor if direction < 0 else key > anchor,
        )
        .order_by(
            sort.desc() if direction < 0 else sort,
            identity.desc() if direction < 0 else identity,
        )
        .with_for_update(nowait=True)
    )
    adjacent = (await session.execute(neighbors.limit(1))).first()

    async def write(
        action: str, key: UUID, payload: dict, version: str | None = None
    ) -> dict:
        result = await apply_docs_operation(
            session,
            graph,
            user_id=actor,
            docs_library_id=library.id,
            table="knowledge_nodes",
            action=action,
            entity_id=str(key),
            payload=payload,
            base_updated_at=version,
            require_base_version=action != "create",
            commit=False,
        )
        return {**result, "permission": result["access"]}

    if isinstance(body, JoinRow):
        if adjacent is None or adjacent.id != body.previous_id:
            raise conflict()
        await ensure_detachable(session, rows[node_id])
        previous = rows[body.previous_id]
        text = previous.title if body.previous_title is None else body.previous_title
        updated = await write(
            "update",
            previous.id,
            content(text + body.title, previous),
            body.previous_updated_at,
        )
        await write("archive", node_id, {}, body.expected_updated_at)
        return {"node": updated, "archived_id": str(node_id)}

    if isinstance(body, SplitRow) and body.before and body.left:
        raise DocsOperationError("先頭には空行だけを挿入できます。")
    if await session.get(KnowledgeNode, body.new_id) is not None:
        raise conflict()
    order = position(
        current.sort_order, adjacent.sort_order if adjacent else None, direction
    )
    reordered = []
    if order is None:
        # Old imports can have duplicate sort keys. Redistribute only the
        # dense run up to the first usable gap, never rewrite the whole tree.
        neighbors_in_order = (await session.execute(neighbors)).all()
        run = []
        for item in neighbors_in_order:
            run.append(item)
            outer = (
                neighbors_in_order[len(run)].sort_order
                if len(run) < len(neighbors_in_order)
                else None
            )
            if outer == current.sort_order:
                continue
            gap = (
                (outer - current.sort_order) / (len(run) + 2)
                if outer is not None
                else direction
            )
            keys = [current.sort_order + gap * i for i in range(1, len(run) + 2)]
            bounds = [current.sort_order, *keys] + (
                [outer] if outer is not None else []
            )
            if all(
                math.isfinite(b) and direction * (b - a) > 0
                for a, b in zip(bounds, bounds[1:])
            ):
                order = keys[0]
                for sibling, value in zip(run, keys[1:], strict=True):
                    if (
                        not sibling.updated_at
                        or sibling.system_key
                        or sibling.project_id != project_id
                    ):
                        raise conflict()
                    reordered.append(
                        await write(
                            "update",
                            sibling.id,
                            {"sort_order": value},
                            sibling.updated_at.isoformat(),
                        )
                    )
                break
        if order is None:
            raise DocsOperationError("行間の並び順を確定できません。", 409)
    if not isinstance(body, SplitRow):
        await assert_managed_docs_tree_mutation_allowed(
            session, current, tool_name="docs_rest_duplicate"
        )
        await ensure_docs_operation_is_fresh(
            session,
            docs_library_id=library.id,
            table="knowledge_nodes",
            action="update",
            entity_id=str(current.id),
            base_updated_at=body.expected_updated_at,
            require_base_version=True,
            user_id=actor,
        )
        tags = (
            await session.scalars(
                select(KnowledgeSupertag)
                .join(
                    KnowledgeNodeSupertag,
                    KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id,
                )
                .where(KnowledgeNodeSupertag.node_id == current.id)
                .order_by(KnowledgeSupertag.id)
                .with_for_update(nowait=True)
            )
        ).all()
        # Task and system tags can create real records. Never replay those
        # operations or carry authority into a new ID.
        if any(tag.system_key or tag.docs_library_id != library.id for tag in tags):
            raise DocsOperationError("システム用タグのある行は複製できません。", 409)
        title = current.title + " copy" if current.title else ""
        metadata = dict(current.body_json or {})
        if metadata.get("block_type") in ("markdown", "code"):
            metadata["label"] = title
        await write(
            "create",
            body.new_id,
            {
                "id": str(body.new_id),
                "parent_id": str(parent_id),
                "node_type": current.node_type,
                "sort_order": order,
                "description": current.description,
                **content(title),
                "body_json": metadata,
            },
        )
        clone = await session.get(KnowledgeNode, body.new_id)
        # Placement state belongs to the old location and cannot be copied.
        clone.display_props = {
            key: value
            for key, value in (current.display_props or {}).items()
            if key not in {"placement_id", "placement_reference", "collapsed"}
        }
        clone.view_json = dict(current.view_json or {})
        await session.flush()
        for tag in tags:
            await apply_docs_operation(
                session,
                graph,
                user_id=actor,
                docs_library_id=library.id,
                table="knowledge_node_supertags",
                action="create",
                entity_id=str(clone.id),
                payload={"node_id": str(clone.id), "supertag_id": str(tag.id)},
                commit=False,
            )
        result = await serialize_docs_node_for_sync(
            session, clone, library=library, user_id=actor
        )
        return {
            "created": {**result, "permission": result["access"]},
            "reordered": reordered,
        }
    keep, new = (body.right, body.left) if body.before else (body.left, body.right)
    payload = {
        "id": str(body.new_id),
        "parent_id": str(parent_id),
        "node_type": "node",
        "sort_order": order,
        **content(new),
    }
    updated = await write(
        "update", node_id, content(keep, rows[node_id]), body.expected_updated_at
    )
    created = await write("create", body.new_id, payload)
    return {"node": updated, "created": created, "reordered": reordered}
