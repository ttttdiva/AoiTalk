"""Private Daily captures: save as outline line nodes, then add bounded existing relations only.

The decision step scores existing candidates without receiving write access. All
canonical mutations use the Docs writer/lease boundary. The encrypted journal
records exactly the relations owned by this run, including their row versions.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, or_, select

from ..llm.text_records import bounded_lines
from ..memory.models import (
    DocsDailyCapture,
    DocsLibrary,
    KnowledgeEdge,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
)
from ..memory.models.docs_agent import DocsReadLease
from .docs_acl import can_read_node
from .docs_consistency import DocsConflict, issue_edit_lease, lock_docs_writes, require_active_actor, revision
from .docs_graph_service import (
    DocsGraphService,
    docs_searchable_body_text,
    is_explicit_blank_paragraph,
    normalize_docs_title_identity,
)
from .docs_mutation_service import DocsMutationService

MAX_OUTLINE_LINE_CHARS = 20_000
_RESERVED_SYSTEM_TAG_NAMES = {"task", "day", "タスク", "倉庫"}


class DailyCaptureConflict(ValueError):
    pass


@dataclass(frozen=True)
class ParsedDailyOutlineLine:
    depth: int
    title: str
    is_blank: bool
    body_json: dict[str, Any]


def _paragraph_body_json(*, blank: bool = False) -> dict[str, Any]:
    if blank:
        return {"format": "doc_block", "block_type": "paragraph", "blank": True}
    return {"format": "doc_block", "block_type": "paragraph"}


def _split_leading_indent(line: str) -> tuple[int, str]:
    width = 0
    idx = 0
    while idx < len(line):
        ch = line[idx]
        if ch == " ":
            width += 1
        elif ch == "\t":
            width += 4
        elif ch == "\u3000":
            width += 2
        else:
            break
        idx += 1
    return width, line[idx:]


def parse_daily_capture_outline(content: str) -> list[ParsedDailyOutlineLine]:
    """Parse raw Daily capture text into outline lines preserving hierarchy and verbatim text."""
    normalized = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")

    start = 0
    end = len(raw_lines)
    while start < end and not raw_lines[start].strip():
        start += 1
    while end > start and not raw_lines[end - 1].strip():
        end -= 1
    trimmed = raw_lines[start:end]
    if not trimmed:
        return []

    indent_stack: list[int] = []
    staged: list[tuple[bool, int | None, str]] = []
    for raw in trimmed:
        if not raw.strip():
            staged.append((True, None, ""))
            continue
        width, text = _split_leading_indent(raw)
        if not indent_stack:
            indent_stack = [width]
            depth = 0
        elif width > indent_stack[-1]:
            indent_stack.append(width)
            depth = len(indent_stack) - 1
        else:
            while len(indent_stack) > 1 and width < indent_stack[-1]:
                indent_stack.pop()
            if width > indent_stack[-1]:
                indent_stack.append(width)
                depth = len(indent_stack) - 1
            else:
                if len(indent_stack) == 1 and width < indent_stack[0]:
                    indent_stack[0] = width
                depth = len(indent_stack) - 1
        staged.append((False, depth, text))

    # Assign middle blank lines the depth of the following non-blank line so
    # tree order and round-trip reconstruction stay aligned.
    next_non_blank_depths = [0] * len(staged)
    upcoming_depth = 0
    for idx in range(len(staged) - 1, -1, -1):
        is_blank, depth, _ = staged[idx]
        if not is_blank and depth is not None:
            upcoming_depth = depth
        next_non_blank_depths[idx] = upcoming_depth

    result: list[ParsedDailyOutlineLine] = []
    last_non_blank_depth = 0
    for idx, (is_blank, depth, text) in enumerate(staged):
        if is_blank:
            blank_depth = min(next_non_blank_depths[idx], last_non_blank_depth + 1)
            result.append(
                ParsedDailyOutlineLine(
                    depth=blank_depth,
                    title="",
                    is_blank=True,
                    body_json=_paragraph_body_json(blank=True),
                )
            )
            continue

        assert depth is not None
        last_non_blank_depth = depth
        if len(text) <= MAX_OUTLINE_LINE_CHARS:
            result.append(
                ParsedDailyOutlineLine(
                    depth=depth,
                    title=text,
                    is_blank=False,
                    body_json=_paragraph_body_json(blank=False),
                )
            )
        else:
            for pos in range(0, len(text), MAX_OUTLINE_LINE_CHARS):
                chunk = text[pos : pos + MAX_OUTLINE_LINE_CHARS]
                if chunk.strip():
                    result.append(
                        ParsedDailyOutlineLine(
                            depth=depth,
                            title=chunk,
                            is_blank=False,
                            body_json=_paragraph_body_json(blank=False),
                        )
                    )
                else:
                    result.append(
                        ParsedDailyOutlineLine(
                            depth=depth,
                            title="",
                            is_blank=True,
                            body_json=_paragraph_body_json(blank=True),
                        )
                    )
    return result


def _is_markdown_block(node: KnowledgeNode) -> bool:
    body_json = getattr(node, "body_json", None)
    return (
        isinstance(body_json, dict)
        and body_json.get("format") == "doc_block"
        and body_json.get("block_type") == "markdown"
    )


def _is_typed_content_block(node: KnowledgeNode) -> bool:
    body_json = getattr(node, "body_json", None)
    return (
        isinstance(body_json, dict)
        and body_json.get("format") == "doc_block"
        and body_json.get("block_type") in {"markdown", "code"}
        and isinstance(body_json.get("content"), str)
    )


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _node_version_tuple(node: KnowledgeNode) -> list[Any]:
    return [
        str(node.id),
        node.title,
        node.body_json,
        str(node.parent_id),
        str(node.project_id),
        node.sort_order,
        node.updated_at,
        node.archived_at,
    ]


def source_version(nodes: KnowledgeNode | Sequence[KnowledgeNode]) -> str:
    if isinstance(nodes, KnowledgeNode):
        items = [nodes]
    else:
        items = list(nodes)
    return _hash([_node_version_tuple(node) for node in items])


def relation_version(row) -> str:
    if isinstance(row, KnowledgeNodeSupertag):
        return _hash([str(row.node_id), str(row.supertag_id), str(row.created_by), row.created_at, row.updated_at])
    return _hash([str(row.id), str(row.source_node_id), str(row.target_node_id), row.relation_type, row.confidence, str(row.created_by), row.created_at])


def _render_capture_content(nodes: Sequence[KnowledgeNode], day_node_id: UUID | None) -> str:
    if not nodes:
        return ""
    if len(nodes) == 1 and _is_typed_content_block(nodes[0]):
        return docs_searchable_body_text(nodes[0].body_text, nodes[0].body_json)
    by_id = {node.id: node for node in nodes}

    def _relative_depth(node: KnowledgeNode) -> int:
        depth = 0
        cur = node
        seen = {cur.id}
        while cur.parent_id is not None and cur.parent_id != day_node_id and depth < 32:
            parent = by_id.get(cur.parent_id)
            if parent is None or parent.id in seen:
                break
            seen.add(parent.id)
            depth += 1
            cur = parent
        return depth

    rendered: list[str] = []
    for node in nodes:
        if is_explicit_blank_paragraph(node.title, node.body_json, node.node_type) or not (node.title or ""):
            rendered.append("")
        else:
            rendered.append(("  " * _relative_depth(node)) + node.title)
    return "\n".join(rendered)


class DailyCaptureService:
    def __init__(self, session):
        self.session = session
        self.docs = DocsGraphService(session)
        self.mutations = DocsMutationService(session)

    async def library(self, actor_id: UUID, library_id: UUID | None = None, *, create=False):
        await require_active_actor(self.session, actor_id)
        stmt = select(DocsLibrary).where(DocsLibrary.owner_user_id == actor_id, DocsLibrary.library_type == "personal")
        if library_id:
            stmt = stmt.where(DocsLibrary.id == library_id)
        library = (await self.session.execute(stmt)).scalar_one_or_none()
        if library is None and library_id:
            raise PermissionError("本人のPersonal Libraryだけに保存できます")
        return await self.docs.ensure_library(actor_id) if library is None and create else library

    async def _capture_nodes(self, job: DocsDailyCapture, *, populate_existing: bool = False) -> list[KnowledgeNode]:
        history = job.history or {}
        raw_ids = history.get("node_ids")
        ordered_ids: list[UUID] = []
        if isinstance(raw_ids, list):
            for value in raw_ids:
                try:
                    parsed = UUID(str(value))
                except (TypeError, ValueError):
                    continue
                if parsed not in ordered_ids:
                    ordered_ids.append(parsed)
        if not ordered_ids and job.node_id is not None:
            ordered_ids = [job.node_id]
        if not ordered_ids:
            return []
        stmt = select(KnowledgeNode).where(
            KnowledgeNode.id.in_(ordered_ids),
            KnowledgeNode.docs_library_id == job.docs_library_id,
            KnowledgeNode.archived_at.is_(None),
        )
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        rows = list((await self.session.execute(stmt)).scalars().all())
        by_id = {row.id: row for row in rows}
        return [by_id[node_id] for node_id in ordered_ids if node_id in by_id]

    @staticmethod
    def _primary_node(job: DocsDailyCapture, nodes: Sequence[KnowledgeNode]) -> KnowledgeNode:
        history = job.history or {}
        raw_root_ids = history.get("root_node_ids")
        if isinstance(raw_root_ids, list):
            by_id = {str(node.id): node for node in nodes}
            for root_id in raw_root_ids:
                candidate = by_id.get(str(root_id))
                if candidate is not None:
                    return candidate
        for node in nodes:
            if node.parent_id == job.day_node_id:
                return node
        return nodes[0]

    async def _authorized_nodes(
        self,
        job: DocsDailyCapture | None,
        actor_id: UUID,
        *,
        write: bool = False,
        populate_existing: bool = False,
    ) -> tuple[KnowledgeNode, list[KnowledgeNode]]:
        if job is None or job.actor_user_id != actor_id:
            raise PermissionError("メモが見つかりません")
        library = await self.library(actor_id, job.docs_library_id)
        if library is None:
            raise PermissionError("メモへのアクセス権がありません")
        nodes = await self._capture_nodes(job, populate_existing=populate_existing)
        required = "write" if write else "read"
        accessible: list[KnowledgeNode] = []
        for node in nodes:
            if node.docs_library_id == library.id and await can_read_node(
                self.session, node, actor_id, required=required, library=library
            ):
                accessible.append(node)
        if not accessible:
            raise PermissionError("メモへのアクセス権がありません")
        return self._primary_node(job, accessible), accessible

    async def authorized(self, job, actor_id, *, write=False):
        primary, _ = await self._authorized_nodes(job, actor_id, write=write)
        return primary

    async def _create_outline_nodes(
        self,
        *,
        docs_library_id: UUID,
        user_id: UUID,
        day_node: KnowledgeNode,
        lines: Sequence[ParsedDailyOutlineLine],
        initial_root_node: KnowledgeNode | None = None,
        after_sort_order: float | None = None,
        next_sibling_sort_order: float | None = None,
    ) -> tuple[list[KnowledgeNode], list[KnowledgeNode]]:
        """Create outline paragraph nodes under ``day_node`` with safe parent-title fallback."""
        nodes_by_depth: dict[int, KnowledgeNode] = {}
        created_nodes: list[KnowledgeNode] = []
        created_root_nodes: list[KnowledgeNode] = []

        if initial_root_node is not None:
            nodes_by_depth[0] = initial_root_node
            lines_to_create = list(lines[1:])
        else:
            lines_to_create = list(lines)

        expected_root_count = sum(1 for item in lines_to_create if item.depth == 0)
        planned_root_orders: list[float] = []
        if after_sort_order is not None:
            if next_sibling_sort_order is not None and expected_root_count > 0:
                step = (next_sibling_sort_order - after_sort_order) / (expected_root_count + 1)
                planned_root_orders = [after_sort_order + step * (i + 1) for i in range(expected_root_count)]
            else:
                planned_root_orders = [float(after_sort_order) + (i + 1) for i in range(expected_root_count)]
        planned_idx = 0
        last_root_order = after_sort_order

        def _next_root_order() -> float | None:
            nonlocal planned_idx, last_root_order
            if after_sort_order is None:
                return None
            if planned_idx < len(planned_root_orders):
                order = planned_root_orders[planned_idx]
                planned_idx += 1
                last_root_order = order
                return order
            if next_sibling_sort_order is not None and last_root_order is not None:
                order = (last_root_order + next_sibling_sort_order) / 2.0
            else:
                order = float(last_root_order or 0.0) + 1.0
            last_root_order = order
            return order

        for line in lines_to_create:
            if line.depth <= 0:
                parent = day_node
                effective_depth = 0
            else:
                parent = day_node
                effective_depth = 0
                for candidate_depth in range(line.depth - 1, -1, -1):
                    if candidate_depth in nodes_by_depth:
                        parent = nodes_by_depth[candidate_depth]
                        effective_depth = candidate_depth + 1
                        break

            create_title = "" if line.is_blank else line.title
            if not line.is_blank:
                title_identity = normalize_docs_title_identity(create_title)
                while effective_depth > 0 and normalize_docs_title_identity(parent.title) == title_identity:
                    effective_depth -= 1
                    parent = day_node if effective_depth == 0 else nodes_by_depth.get(effective_depth - 1, day_node)
                if effective_depth == 0 and normalize_docs_title_identity(day_node.title) == title_identity:
                    create_title = f"{create_title}\u200b"

            sort_order = _next_root_order() if parent.id == day_node.id else None
            node = await self.docs.create_node(
                docs_library_id=docs_library_id,
                user_id=user_id,
                parent=parent,
                title=create_title,
                body_json=dict(line.body_json),
                sort_order=sort_order,
            )
            created_nodes.append(node)
            if parent.id == day_node.id:
                created_root_nodes.append(node)
            if not line.is_blank:
                nodes_by_depth[effective_depth] = node
                for stale_depth in [d for d in nodes_by_depth if d > effective_depth]:
                    del nodes_by_depth[stale_depth]

        return created_nodes, created_root_nodes

    async def capture(self, *, actor_id: UUID, content: str, day: date, key: UUID, library_id: UUID | None = None):
        if not content.strip():
            raise ValueError("メモを入力してください")
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        parsed_lines = parse_daily_capture_outline(content)
        if not parsed_lines:
            raise ValueError("メモを入力してください")
        library = await self.library(actor_id, library_id, create=True)
        # Shared with ordinary Today creators, and serializes duplicate request
        # keys before the unique constraint (the constraint remains authoritative).
        await self.session.execute(select(DocsLibrary.id).where(DocsLibrary.id == library.id).with_for_update(key_share=True))
        request_hash = _hash([str(library.id), day.isoformat(), content])
        existing = (await self.session.execute(select(DocsDailyCapture).where(
            DocsDailyCapture.actor_user_id == actor_id, DocsDailyCapture.idempotency_key == str(key),
        ))).scalar_one_or_none()
        if existing:
            await self.authorized(existing, actor_id)
            if existing.request_hash != request_hash:
                raise DailyCaptureConflict("同じ保存キーで別のメモは保存できません")
            return existing
        day_node, _, _ = await self.docs.ensure_daily_page(docs_library_id=library.id, user_id=actor_id, day=day)
        created_nodes, root_nodes = await self._create_outline_nodes(
            docs_library_id=library.id,
            user_id=actor_id,
            day_node=day_node,
            lines=parsed_lines,
        )
        primary = root_nodes[0] if root_nodes else created_nodes[0]
        job = DocsDailyCapture(
            id=uuid4(),
            actor_user_id=actor_id,
            docs_library_id=library.id,
            node_id=primary.id,
            day_node_id=day_node.id,
            day=day,
            idempotency_key=str(key),
            request_hash=request_hash,
            source_version=source_version(created_nodes),
            status="queued",
            attempt_count=0,
            history={
                "changes": [],
                "attempts": [],
                "node_ids": [str(node.id) for node in created_nodes],
                "root_node_ids": [str(node.id) for node in root_nodes],
            },
        )
        self.session.add(job)
        await self.session.flush()
        return job

    async def snapshot(self, job, actor_id):
        primary, nodes = await self._authorized_nodes(job, actor_id)
        history = job.history or {}
        changes = []
        for change in history.get("changes", []):
            if change["kind"] == "link":
                target = await self.session.get(KnowledgeNode, UUID(change["target_id"]))
                if target is None or target.docs_library_id != job.docs_library_id or not await can_read_node(self.session, target, actor_id):
                    continue
                label = target.title
            else:
                target = await self.session.get(KnowledgeSupertag, UUID(change["target_id"]))
                if target is None or target.docs_library_id != job.docs_library_id:
                    continue
                label = target.name
            changes.append({"kind": change["kind"], "target_id": change["target_id"], "label": label, "removed": bool(change.get("removed"))})
        return {
            "id": str(job.id),
            "node_id": str(primary.id),
            "node_ids": [str(node.id) for node in nodes],
            "day_node_id": str(job.day_node_id),
            "docs_library_id": str(job.docs_library_id),
            "day": job.day.isoformat(),
            "content": _render_capture_content(nodes, job.day_node_id),
            "status": job.status,
            "attempt_count": job.attempt_count,
            "error_message": history.get("error_message"),
            "changes": changes,
            "undo_skipped_count": history.get("undo_skipped_count", 0),
            "created_at": job.created_at,
            "updated_at": job.updated_at,
        }

    async def retry(self, job, actor_id):
        primary, nodes = await self._authorized_nodes(job, actor_id, write=True)
        if job.status != "failed":
            raise DailyCaptureConflict("失敗した整理だけを再試行できます")
        job.node_id = primary.id
        job.source_version = source_version(nodes)
        job.status = "queued"
        job.lease_token = None
        job.lease_expires_at = None
        job.updated_at = datetime.utcnow()
        job.history = {**(job.history or {}), "error_message": None}
        return job

    async def prepare(self, job):
        primary, nodes = await self._authorized_nodes(job, job.actor_user_id, write=True)
        if source_version(nodes) != job.source_version:
            raise DailyCaptureConflict("保存後に原文が変更されました。現在の原文で再試行してください")
        before = await revision(self.session, job.docs_library_id)
        lease = await issue_edit_lease(
            self.session,
            root=primary,
            actor_id=job.actor_user_id,
            before_revision=before,
            projection={"coverage_complete": True, "node_ids": [str(primary.id)]},
            binding=f"daily:{job.id}",
        )
        tags = list((await self.session.execute(select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == job.docs_library_id,
            KnowledgeSupertag.system_key.is_(None),
        ).order_by(KnowledgeSupertag.name).limit(300))).scalars().all())
        # System tags can create Tasks or domain records. Only ordinary topic
        # tags participate, and they are checked again after the final locks.
        tags = [tag for tag in tags if tag.name.casefold() not in _RESERVED_SYSTEM_TAG_NAMES]
        content = _render_capture_content(nodes, job.day_node_id)
        excluded_ids = {node.id for node in nodes}
        terms = list(dict.fromkeys(re.findall(r"[A-Za-z0-9_]{3,32}|[一-龯ァ-ヶー]{2,12}", content)))[:8]
        candidates = {}
        for term in terms:
            for candidate in await self.docs.search(docs_library_id=job.docs_library_id, query=term, user_id=job.actor_user_id, limit=8):
                if candidate.id not in excluded_ids and candidate.node_type not in {"system", "day"}:
                    candidates[str(candidate.id)] = candidate
        for candidate in await self.docs.search(docs_library_id=job.docs_library_id, user_id=job.actor_user_id, limit=50):
            if candidate.id not in excluded_ids and candidate.node_type not in {"system", "day"}:
                candidates.setdefault(str(candidate.id), candidate)
        # The decision step accepts up to 32 questions in one request. Prefer
        # literal topic matches, then notes already ranked by the search above.
        folded = content.casefold()
        tags.sort(key=lambda t: t.name.casefold() not in folded)
        tag_count = max(16, 32 - len(candidates))
        options = [("tag_ids", str(tag.id), tag.name) for tag in tags[:tag_count]]
        for key, node in candidates.items():
            if len(options) >= 32:
                break
            body = docs_searchable_body_text(node.body_text, node.body_json)
            label = bounded_lines([node.title or "", *body.splitlines()], 100)
            if label.strip():
                options.append(("link_ids", key, label))
        if await revision(self.session, job.docs_library_id) != before:
            raise DocsConflict("Docs or permissions changed while preparing Daily candidates")
        return {
            "memo": bounded_lines(content.splitlines(), 3000),
            "options": options,
            "lease_id": lease.id,
        }

    async def _validate_tags_and_links(self, job: DocsDailyCapture, tags: Sequence[UUID], links: Sequence[UUID]) -> None:
        for tag_id in tags:
            tag = (await self.session.execute(
                select(KnowledgeSupertag).where(KnowledgeSupertag.id == tag_id).execution_options(populate_existing=True)
            )).scalar_one_or_none()
            if (
                tag is None
                or tag.docs_library_id != job.docs_library_id
                or tag.system_key
                or tag.name.casefold() in _RESERVED_SYSTEM_TAG_NAMES
            ):
                raise DailyCaptureConflict("タグの定義が変更されました")
        for target_id in links:
            target = (await self.session.execute(
                select(KnowledgeNode).where(KnowledgeNode.id == target_id).execution_options(populate_existing=True)
            )).scalar_one_or_none()
            if (
                target is None
                or target.docs_library_id != job.docs_library_id
                or target.archived_at is not None
                or not await can_read_node(self.session, target, job.actor_user_id)
            ):
                raise PermissionError("関連ノートの権限が変更されました")

    async def _fence(
        self,
        job: DocsDailyCapture,
        lease_id: UUID,
        tags: Sequence[UUID],
        links: Sequence[UUID],
        *,
        undo: bool = False,
        target_node: KnowledgeNode | None = None,
    ) -> tuple[KnowledgeNode, list[dict[str, str]], UUID]:
        await lock_docs_writes(self.session)
        await require_active_actor(self.session, job.actor_user_id)
        primary, nodes = await self._authorized_nodes(job, job.actor_user_id, write=True, populate_existing=True)
        node = target_node if target_node is not None else primary

        # Reject domain tags before even dry-planning their possible Task
        # side effects; repeat after locks to close a concurrent schema edit.
        await self._validate_tags_and_links(job, tags, links)

        lease = await self.session.get(DocsReadLease, lease_id)
        if (
            lease is None
            or lease.actor_id != job.actor_user_id
            or lease.root_id != node.id
            or lease.library_id != node.docs_library_id
            or lease.scope_binding != f"daily:{job.id}"
            or lease.expires_at <= datetime.utcnow()
        ):
            raise DocsConflict("Docs edit lease expired or does not match this scope; read again")

        current_rev, current_policy = await revision(self.session, node.docs_library_id)
        if current_policy != lease.policy_revision:
            raise DocsConflict("Docs or permissions changed before mutation; read again")
        if not undo and source_version(nodes) != job.source_version:
            raise DailyCaptureConflict("原文が変更されました。現在の原文で再試行してください")

        effective_lease_id = lease_id
        if not undo and current_rev != lease.revision:
            # Another page in the library changed while the model ran, while
            # policy_revision, source_version, and tag/link authority stayed intact.
            fresh_lease = await issue_edit_lease(
                self.session,
                root=node,
                actor_id=job.actor_user_id,
                before_revision=(current_rev, current_policy),
                projection={"coverage_complete": True, "node_ids": [str(node.id)]},
                binding=f"daily:{job.id}",
            )
            effective_lease_id = fresh_lease.id

        ops = [{"op": "remove_tag" if undo else "add_tag", "node_id": str(node.id), "tag_id": str(t)} for t in tags]
        plan = await self.mutations._prelock_affected_rows(
            actor_id=job.actor_user_id,
            root=node,
            operations=ops,
            allowed={node.id},
            read_reference_ids=set(links),
        )
        node, _ = await self.mutations._recheck_after_prelock(
            actor_id=job.actor_user_id,
            root_id=node.id,
            write_token=effective_lease_id,
            binding=f"daily:{job.id}",
            root=node,
            allowed={node.id},
            plan=plan,
        )
        await self._validate_tags_and_links(job, tags, links)
        if not undo:
            _, latest_nodes = await self._authorized_nodes(job, job.actor_user_id, write=True, populate_existing=True)
            if source_version(latest_nodes) != job.source_version:
                raise DailyCaptureConflict("原文が変更されました。現在の原文で再試行してください")
        return node, ops, effective_lease_id

    async def apply_plan(self, job, prepared, plan):
        tags = [UUID(v) for v in plan["tag_ids"]]
        links = [UUID(v) for v in plan["link_ids"]]
        node, operations, effective_lease_id = await self._fence(job, prepared["lease_id"], tags, links)
        existing_tags = set((await self.session.execute(
            select(KnowledgeNodeSupertag.supertag_id).where(KnowledgeNodeSupertag.node_id == node.id)
        )).scalars())
        new_operations = [op for op in operations if UUID(op["tag_id"]) not in existing_tags]
        if new_operations:
            await self.mutations.apply(
                actor_id=job.actor_user_id,
                root_id=node.id,
                write_token=effective_lease_id,
                operation_id=uuid5(job.id, f"organize:{job.attempt_count}"),
                binding=f"daily:{job.id}",
                changeset={"intent": "upsert_record", "operations": new_operations},
                before_commit=lambda: None,
            )
        changes = []
        for tag_id in tags:
            if tag_id not in existing_tags:
                row = await self.session.get(KnowledgeNodeSupertag, {"node_id": node.id, "supertag_id": tag_id})
                changes.append({
                    "kind": "tag",
                    "node_id": str(node.id),
                    "target_id": str(tag_id),
                    "version": relation_version(row),
                    "removed": False,
                })
        for target_id in links:
            existing = await self.session.scalar(select(KnowledgeEdge.id).where(
                KnowledgeEdge.source_node_id == node.id,
                KnowledgeEdge.target_node_id == target_id,
                KnowledgeEdge.relation_type == "related_to",
            ).limit(1))
            if existing:
                continue
            edge = KnowledgeEdge(
                id=uuid4(),
                source_node_id=node.id,
                target_node_id=target_id,
                relation_type="related_to",
                confidence=1.0,
                created_by=job.actor_user_id,
            )
            self.session.add(edge)
            await self.session.flush()
            changes.append({
                "kind": "link",
                "node_id": str(node.id),
                "target_id": str(target_id),
                "edge_id": str(edge.id),
                "version": relation_version(edge),
                "removed": False,
            })
        now = datetime.utcnow()
        history = job.history or {}
        attempts = list(history.get("attempts", []))
        attempts.append({"attempt": job.attempt_count, "status": "succeeded", "finished_at": now.isoformat(), "changes": changes})
        job.history = {**history, "changes": changes, "attempts": attempts, "error_message": None}
        job.status = "succeeded"
        job.updated_at = now
        job.lease_token = None
        job.lease_expires_at = None
        await self.session.flush()

    async def undo(self, job, actor_id):
        primary, nodes = await self._authorized_nodes(job, actor_id, write=True)
        if job.status == "undone":
            return job
        if job.status != "succeeded":
            raise DailyCaptureConflict("完了した整理だけを元に戻せます")
        history = job.history or {}
        changes = [dict(c) for c in history.get("changes", [])]
        live_by_id = {node.id: node for node in nodes}

        # Resolve current objects first. Missing/replaced/edited relations are
        # retained rather than expanding undo to newly user-owned data.
        selected: list[tuple[dict[str, Any], Any, KnowledgeNode]] = []
        for change in changes:
            raw_owner_id = change.get("node_id")
            owner_id = UUID(raw_owner_id) if raw_owner_id else primary.id
            owner_node = live_by_id.get(owner_id)
            if owner_node is None:
                continue
            if change["kind"] == "tag":
                row = await self.session.get(KnowledgeNodeSupertag, {"node_id": owner_node.id, "supertag_id": UUID(change["target_id"])})
            else:
                row = await self.session.get(KnowledgeEdge, UUID(change["edge_id"]))
            if row is not None and relation_version(row) == change["version"]:
                if change["kind"] == "tag":
                    target = await self.session.get(KnowledgeSupertag, UUID(change["target_id"]))
                    if (
                        target is None
                        or target.docs_library_id != job.docs_library_id
                        or target.system_key
                        or target.name.casefold() in _RESERVED_SYSTEM_TAG_NAMES
                    ):
                        continue
                else:
                    target = await self.session.get(KnowledgeNode, UUID(change["target_id"]))
                    if (
                        target is None
                        or target.docs_library_id != job.docs_library_id
                        or target.archived_at is not None
                        or not await can_read_node(self.session, target, actor_id)
                    ):
                        continue
                selected.append((change, row, owner_node))

        selected_by_node: dict[UUID, list[tuple[dict[str, Any], Any, KnowledgeNode]]] = {}
        for item in selected:
            selected_by_node.setdefault(item[2].id, []).append(item)

        removed_count = 0
        for owner_id, group in selected_by_node.items():
            owner_node = group[0][2]
            before = await revision(self.session, job.docs_library_id)
            lease = await issue_edit_lease(
                self.session,
                root=owner_node,
                actor_id=actor_id,
                before_revision=before,
                projection={"coverage_complete": True, "node_ids": [str(owner_node.id)]},
                binding=f"daily:{job.id}",
            )
            tags = [UUID(c["target_id"]) for c, _, _ in group if c["kind"] == "tag"]
            links = [UUID(c["target_id"]) for c, _, _ in group if c["kind"] == "link"]
            _, operations, _ = await self._fence(job, lease.id, tags, links, undo=True, target_node=owner_node)
            removable_tags = set()
            for change, row, _ in group:
                model = type(row)
                predicate = (
                    (KnowledgeNodeSupertag.node_id == owner_node.id)
                    & (KnowledgeNodeSupertag.supertag_id == UUID(change["target_id"]))
                    if change["kind"] == "tag"
                    else KnowledgeEdge.id == UUID(change["edge_id"])
                )
                current = (await self.session.execute(
                    select(model).where(predicate).execution_options(populate_existing=True)
                )).scalar_one_or_none()
                if current is None or relation_version(current) != change["version"]:
                    continue
                if change["kind"] == "tag":
                    removable_tags.add(change["target_id"])
                else:
                    await self.session.delete(current)
                change["removed"] = True
                removed_count += 1
            operations = [op for op in operations if op["tag_id"] in removable_tags]
            if operations:
                await self.session.flush()
                fresh = await issue_edit_lease(
                    self.session,
                    root=owner_node,
                    actor_id=actor_id,
                    before_revision=await revision(self.session, job.docs_library_id),
                    projection={"coverage_complete": True, "node_ids": [str(owner_node.id)]},
                    binding=f"daily:{job.id}",
                )
                await self.mutations.apply(
                    actor_id=actor_id,
                    root_id=owner_node.id,
                    write_token=fresh.id,
                    operation_id=uuid5(job.id, f"undo:{owner_node.id}"),
                    binding=f"daily:{job.id}",
                    changeset={"intent": "upsert_record", "operations": operations},
                    before_commit=lambda: None,
                )

        job.history = {
            **history,
            "changes": changes,
            "undo_skipped_count": len(changes) - removed_count,
            "undone_at": datetime.utcnow().isoformat(),
        }
        job.status = "undone"
        job.updated_at = datetime.utcnow()
        await self.session.flush()
        return job

    async def migrate_markdown_notes(
        self,
        *,
        dry_run: bool = True,
        library_id: UUID | None = None,
        day: date | None = None,
    ) -> dict[str, Any]:
        """Convert legacy Daily markdown blocks into outline paragraph line nodes.

        Line 0 is converted in-place to preserve node_id, tags, bidirectional edges,
        attachments, fields, and existing children. Subsequent lines are created as
        descendants or siblings immediately after line 0. Idempotent.
        """
        capture_stmt = select(DocsDailyCapture)
        if library_id is not None:
            capture_stmt = capture_stmt.where(DocsDailyCapture.docs_library_id == library_id)
        if day is not None:
            capture_stmt = capture_stmt.where(DocsDailyCapture.day == day)
        captures = list((await self.session.execute(capture_stmt)).scalars().all())
        captures_by_node_id: dict[UUID, list[DocsDailyCapture]] = {}
        for cap in captures:
            captures_by_node_id.setdefault(cap.node_id, []).append(cap)

        candidate_nodes: dict[UUID, tuple[KnowledgeNode, KnowledgeNode | None]] = {}

        if captures_by_node_id:
            cap_nodes = list((await self.session.execute(
                select(KnowledgeNode).where(
                    KnowledgeNode.id.in_(list(captures_by_node_id.keys())),
                    KnowledgeNode.archived_at.is_(None),
                )
            )).scalars().all())
            for node in cap_nodes:
                if not _is_markdown_block(node):
                    continue
                parent = await self.session.get(KnowledgeNode, node.parent_id) if node.parent_id else None
                candidate_nodes[node.id] = (node, parent)

        day_stmt = select(KnowledgeNode).where(
            KnowledgeNode.node_type == "day",
            KnowledgeNode.archived_at.is_(None),
        )
        if library_id is not None:
            day_stmt = day_stmt.where(KnowledgeNode.docs_library_id == library_id)
        if day is not None:
            day_stmt = day_stmt.where(KnowledgeNode.day_date == day)
        day_nodes = list((await self.session.execute(day_stmt)).scalars().all())
        day_by_id = {d.id: d for d in day_nodes}

        if day_by_id:
            children = list((await self.session.execute(
                select(KnowledgeNode).where(
                    KnowledgeNode.parent_id.in_(list(day_by_id.keys())),
                    KnowledgeNode.archived_at.is_(None),
                )
            )).scalars().all())
            for child in children:
                if not _is_markdown_block(child):
                    continue
                candidate_nodes.setdefault(child.id, (child, day_by_id.get(child.parent_id)))

        def _sort_key(pair: tuple[KnowledgeNode, KnowledgeNode | None]):
            node, parent = pair
            cap_list = captures_by_node_id.get(node.id) or []
            day_val = (
                parent.day_date
                if parent is not None and parent.day_date is not None
                else (cap_list[0].day if cap_list else date.min)
            )
            return (day_val, float(node.sort_order or 0.0), node.created_at or datetime.min, str(node.id))

        ordered_targets = sorted(candidate_nodes.values(), key=_sort_key)

        items: list[dict[str, Any]] = []
        migrated_count = 0
        skipped_count = 0
        created_line_node_count = 0

        for node, parent in ordered_targets:
            linked_captures = captures_by_node_id.get(node.id, [])
            if not linked_captures:
                extra_caps = list((await self.session.execute(
                    select(DocsDailyCapture).where(DocsDailyCapture.node_id == node.id)
                )).scalars().all())
                linked_captures = extra_caps

            raw_content = (
                node.body_json.get("content", "")
                if isinstance(node.body_json, dict) and isinstance(node.body_json.get("content"), str)
                else docs_searchable_body_text(node.body_text, node.body_json)
            )
            parsed_lines = parse_daily_capture_outline(raw_content)

            tag_count = int(await self.session.scalar(
                select(func.count()).select_from(KnowledgeNodeSupertag).where(KnowledgeNodeSupertag.node_id == node.id)
            ) or 0)
            link_count = int(await self.session.scalar(
                select(func.count()).select_from(KnowledgeEdge).where(
                    or_(KnowledgeEdge.source_node_id == node.id, KnowledgeEdge.target_node_id == node.id)
                )
            ) or 0)

            day_val = (
                parent.day_date.isoformat()
                if parent is not None and parent.day_date is not None
                else (linked_captures[0].day.isoformat() if linked_captures else None)
            )
            original_title = node.title

            if not parsed_lines:
                skipped_count += 1
                items.append({
                    "node_id": str(node.id),
                    "day_node_id": str(parent.id) if parent is not None else None,
                    "day": day_val,
                    "docs_library_id": str(node.docs_library_id),
                    "capture_ids": [str(c.id) for c in linked_captures],
                    "original_title": original_title,
                    "original_content": raw_content,
                    "lines": [],
                    "result_node_ids": [str(node.id)],
                    "preserved_tag_count": tag_count,
                    "preserved_link_count": link_count,
                    "status": "skipped",
                    "skip_reason": "empty_content",
                })
                continue

            line_summaries = [
                {"depth": line.depth, "title": line.title, "is_blank": line.is_blank}
                for line in parsed_lines
            ]

            if dry_run:
                migrated_count += 1
                created_line_node_count += max(0, len(parsed_lines) - 1)
                items.append({
                    "node_id": str(node.id),
                    "day_node_id": str(parent.id) if parent is not None else None,
                    "day": day_val,
                    "docs_library_id": str(node.docs_library_id),
                    "capture_ids": [str(c.id) for c in linked_captures],
                    "original_title": original_title,
                    "original_content": raw_content,
                    "lines": line_summaries,
                    "result_node_ids": [str(node.id)] + [f"<new:{i}>" for i in range(1, len(parsed_lines))],
                    "preserved_tag_count": tag_count,
                    "preserved_link_count": link_count,
                    "status": "would_migrate",
                })
                continue

            actor_id = (
                linked_captures[0].actor_user_id
                if linked_captures
                else (node.updated_by or node.created_by)
            )
            if actor_id is None:
                lib = await self.session.get(DocsLibrary, node.docs_library_id)
                actor_id = lib.owner_user_id if lib is not None else None

            first = parsed_lines[0]
            first_title = "" if first.is_blank else first.title
            if (
                not first.is_blank
                and parent is not None
                and normalize_docs_title_identity(parent.title) == normalize_docs_title_identity(first_title)
            ):
                first_title = f"{first_title}\u200b"

            # Convert line 0 in-place so node_id, tags, bidirectional edges, attachments,
            # fields, and existing children are 100% preserved.
            node.title = first_title
            node.body_text = "" if first.is_blank else first_title
            node.body_json = dict(first.body_json)
            node.is_explicit_blank = first.is_blank
            node.updated_at = datetime.utcnow()
            if actor_id is not None:
                node.updated_by = actor_id
            await self.session.flush()
            await self.docs.record_node_change(node, actor_id, "Dailyメモをアウトライン行へ変換")

            created_nodes: list[KnowledgeNode] = []
            created_root_nodes: list[KnowledgeNode] = []
            if len(parsed_lines) > 1 and parent is not None:
                next_sibling_order = await self.session.scalar(
                    select(func.min(KnowledgeNode.sort_order)).where(
                        KnowledgeNode.docs_library_id == node.docs_library_id,
                        KnowledgeNode.parent_id == parent.id,
                        KnowledgeNode.archived_at.is_(None),
                        KnowledgeNode.id != node.id,
                        KnowledgeNode.sort_order > node.sort_order,
                    )
                )
                created_nodes, created_root_nodes = await self._create_outline_nodes(
                    docs_library_id=node.docs_library_id,
                    user_id=actor_id,
                    day_node=parent,
                    lines=parsed_lines,
                    initial_root_node=node,
                    after_sort_order=float(node.sort_order or 0.0),
                    next_sibling_sort_order=float(next_sibling_order) if next_sibling_order is not None else None,
                )

            all_nodes = [node, *created_nodes]
            root_nodes = [node, *created_root_nodes]
            new_source_ver = source_version(all_nodes)
            now = datetime.utcnow()
            for cap in linked_captures:
                cap.history = {
                    **(cap.history or {}),
                    "node_ids": [str(n.id) for n in all_nodes],
                    "root_node_ids": [str(n.id) for n in root_nodes],
                }
                cap.source_version = new_source_ver
                cap.updated_at = now
            await self.session.flush()

            migrated_count += 1
            created_line_node_count += len(created_nodes)
            items.append({
                "node_id": str(node.id),
                "day_node_id": str(parent.id) if parent is not None else None,
                "day": day_val,
                "docs_library_id": str(node.docs_library_id),
                "capture_ids": [str(c.id) for c in linked_captures],
                "original_title": original_title,
                "original_content": raw_content,
                "lines": line_summaries,
                "result_node_ids": [str(n.id) for n in all_nodes],
                "preserved_tag_count": tag_count,
                "preserved_link_count": link_count,
                "status": "migrated",
            })

        after_markdown_count = len(ordered_targets) - migrated_count
        return {
            "dry_run": dry_run,
            "before_markdown_count": len(ordered_targets),
            "migrated_count": migrated_count,
            "skipped_count": skipped_count,
            "after_markdown_count": after_markdown_count,
            "created_line_node_count": created_line_node_count,
            "items": items,
        }
