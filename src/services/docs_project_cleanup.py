"""Owner/admin lifecycle operations for retained Project information.

A missing navigation entry is never proof that a subtree can be archived.
Readers and writers use the same structural checks. Writers additionally
lock the Project, all referring Projects and then the rows in stable order.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    DocsLibrary,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    Project,
    Task,
    User,
)
from ..security.field_crypto import FieldCryptoError
from .content_deletion_service import append_event
from .docs_consistency import docs_id_predicate
from .docs_graph_service import DocsGraphService
from .managed_docs_policy import (
    assert_managed_docs_tree_mutation_allowed,
    policy_for_node,
)
from .project_information_docs import is_default_inbox_project


class CleanupError(ValueError):
    def __init__(self, reason: str, status: int = 409):
        super().__init__(reason)
        self.status = status


@dataclass
class ProjectIdentity:
    project: Project
    library: DocsLibrary | None
    hub: KnowledgeNode | None
    tag_id: UUID | None
    candidates: dict[UUID, KnowledgeNode]
    links: set[UUID]

    @property
    def duplicate_prefix(self):
        return f"project_information:duplicate:{self.project.id}:"

    @property
    def inactive(self):
        return bool(self.project.is_completed or self.project.deleted_at)

    def is_identity(self, row: KnowledgeNode) -> bool:
        if not self.library or row.docs_library_id != self.library.id:
            return False
        key = (row.system_key or "").strip()
        exact = key == f"project_information:{self.project.id}"
        # Duplicate keys are scoped to a specific UUID, including the colon.
        if not exact and not key.startswith(self.duplicate_prefix):
            return False
        if row.project_id != self.project.id and not (
            exact
            and row.id == self.project.knowledge_node_id
            and row.project_id is None
        ):
            return False
        if self.hub and self.tag_id:
            return (
                row.parent_id == row.root_page_id == self.hub.id
                and row.id in self.links
            )
        return True

    def eligible(self, row: KnowledgeNode | None) -> bool:
        if not row or not self.is_identity(row):
            return False
        return bool(
            self.inactive
            or (
                row.id != self.project.knowledge_node_id
                and (row.system_key or "").strip().startswith(self.duplicate_prefix)
            )
        )

    def canonical(self):
        target = self.candidates.get(self.project.knowledge_node_id)
        if (
            target
            and not target.archived_at
            and self.hub
            and self.tag_id
            and target.node_type == "node"
            and not target.is_explicit_blank
            and target.project_id == self.project.id
            and self.is_identity(target)
            and (target.system_key or "").strip()
            == f"project_information:{self.project.id}"
        ):
            return target
        return None


async def identity_for(
    session: AsyncSession, project_id: UUID, actor: UUID, *, lock: bool
) -> ProjectIdentity:
    # Do not take advisory locks on behalf of unrelated callers.
    async def authorize(write: bool):
        query = select(Project).where(Project.id == project_id)
        account = select(User).where(User.id == actor, User.is_active.is_(True))
        if write:
            query = query.with_for_update()
            account = account.with_for_update(read=True)
        project = await session.scalar(query.execution_options(populate_existing=True))
        user = await session.scalar(account.execution_options(populate_existing=True))
        if not project:
            raise CleanupError("プロジェクトが見つかりません。", 404)
        if not user or (user.id != project.owner_id and user.role != "admin"):
            raise CleanupError("プロジェクトの所有者または管理者が必要です。", 403)
        if is_default_inbox_project(project):
            raise CleanupError("Inboxはクリーンアップの対象外です。")
        return project

    project = await authorize(False)
    if lock:
        await session.execute(
            text("select pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"project-information:{project_id}"},
        )
        project = await authorize(True)

    async def read(stmt):
        if lock:
            stmt = stmt.with_for_update(read=True, nowait=True)
        return await session.scalar(stmt)

    library = await read(
        select(DocsLibrary)
        .where(
            DocsLibrary.library_type == "personal",
            DocsLibrary.owner_user_id == project.owner_id,
        )
        .order_by(DocsLibrary.created_at, DocsLibrary.id)
        .limit(1)
    )
    if library is None:
        return ProjectIdentity(project, None, None, None, {}, set())
    hub = await read(
        select(KnowledgeNode)
        .where(
            KnowledgeNode.docs_library_id == library.id,
            func.btrim(KnowledgeNode.system_key) == "project_information_root",
            KnowledgeNode.title.in_(["プロジェクト", "案件情報"]),
            KnowledgeNode.archived_at.is_(None),
            KnowledgeNode.parent_id.is_(None),
            KnowledgeNode.root_page_id == KnowledgeNode.id,
            KnowledgeNode.node_type == "node",
            KnowledgeNode.is_explicit_blank.is_(False),
        )
        .order_by(KnowledgeNode.id)
        .limit(1)
    )
    tag = await read(
        select(KnowledgeSupertag.id)
        .where(
            KnowledgeSupertag.docs_library_id == library.id,
            func.btrim(KnowledgeSupertag.system_key) == "project_info",
        )
        .order_by(KnowledgeSupertag.id)
        .limit(1)
    )
    exact = f"project_information:{project_id}"
    duplicate = f"project_information:duplicate:{project_id}:"
    query = (
        select(KnowledgeNode)
        .where(
            KnowledgeNode.docs_library_id == library.id,
            or_(
                KnowledgeNode.project_id == project_id,
                KnowledgeNode.id == project.knowledge_node_id,
            ),
            or_(
                func.btrim(KnowledgeNode.system_key) == exact,
                func.btrim(KnowledgeNode.system_key).startswith(
                    duplicate, autoescape=True
                ),
            ),
        )
        .order_by(KnowledgeNode.id)
    )
    candidates = {
        row.id: row
        for row in (await session.scalars(query)).all()
        if row.project_id == project_id or row.project_id is None
    }
    links = set()
    if tag and candidates:
        tag_query = select(KnowledgeNodeSupertag.node_id).where(
            docs_id_predicate(KnowledgeNodeSupertag.node_id, candidates, session),
            KnowledgeNodeSupertag.supertag_id == tag,
        )
        if lock:
            tag_query = tag_query.with_for_update(read=True, nowait=True)
        links = set((await session.scalars(tag_query)).all())
    return ProjectIdentity(project, library, hub, tag, candidates, links)


async def closure(session: AsyncSession, root: UUID) -> set[UUID]:
    # Include foreign-library children in the discovery pass so a malformed
    # hierarchy causes a refusal instead of a partial archive.
    rows = await session.execute(
        text("""
        WITH RECURSIVE tree AS (
            SELECT id, 0 depth, ARRAY[id] path, false cycle FROM knowledge_nodes WHERE id = :root
            UNION ALL
            SELECT n.id, t.depth + 1, t.path || n.id, n.id = ANY(t.path)
            FROM knowledge_nodes n JOIN tree t ON n.parent_id = t.id
            WHERE NOT t.cycle AND t.depth < 512
        ) SELECT id, depth, cycle FROM tree
    """),
        {"root": root},
    )
    ids = set()
    for key, depth, cycle in rows:
        if cycle or depth >= 512:
            raise CleanupError("階層の深さまたは循環を確認してください。")
        ids.add(key)
    return ids


async def verified_rows(
    session: AsyncSession, info: ProjectIdentity, root: UUID, *, lock: bool
) -> list[KnowledgeNode]:
    if not info.eligible(info.candidates.get(root)):
        raise CleanupError("現役の正本または別の案件は対象にできません。")
    ids = await closure(session, root)
    pointers = (
        select(Project.id)
        .where(docs_id_predicate(Project.knowledge_node_id, ids, session))
        .order_by(Project.id)
    )
    query = (
        select(KnowledgeNode)
        .where(docs_id_predicate(KnowledgeNode.id, ids, session))
        .order_by(KnowledgeNode.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        pointers = pointers.with_for_update(nowait=True)
        query = query.with_for_update(nowait=True)
    if any(pid != info.project.id for pid in (await session.scalars(pointers)).all()):
        raise CleanupError("別のプロジェクトが参照しているため変更できません。")
    rows = (await session.scalars(query)).all()
    if (
        len(rows) != len(ids)
        or not rows
        or (lock and await closure(session, root) != ids)
    ):
        raise CleanupError("確認中に階層が変更されました。")
    try:
        await assert_managed_docs_tree_mutation_allowed(
            session, info.candidates[root], tool_name="docs_project_information_cleanup"
        )
    except PermissionError as exc:
        raise CleanupError("別の管理対象の配下にあるため変更できません。") from exc
    for item in rows:
        if (
            item.docs_library_id != info.library.id
            or item.project_id not in (None, info.project.id)
            or (item.id != root and item.project_id != info.project.id)
            or item.app_id is not None
            or item.node_type == "app_readme"
            or policy_for_node(item) is not None
            or (item.display_props or {}).get("system_managed") is True
            or (item.id == root and not info.eligible(item))
            or (
                item.id != root
                and (
                    item.parent_id not in ids
                    or (
                        item.system_key
                        and not item.system_key.strip().startswith(
                            info.duplicate_prefix
                        )
                    )
                )
            )
        ):
            raise CleanupError("管理対象または別の案件を含むため変更できません。")
    if not info.inactive and info.project.knowledge_node_id in ids:
        raise CleanupError("現役の正本はクリーンアップできません。")
    if not lock and await session.scalar(
        select(Task.id)
        .where(
            docs_id_predicate(Task.knowledge_node_id, ids, session),
            Task.deleted_at.is_(None),
            Task.project_id != info.project.id,
        )
        .limit(1)
    ):
        raise CleanupError("別のプロジェクトのタスクが連携しています。")
    return list(rows)


async def inspect_cleanup(
    session: AsyncSession, project_id: UUID, actor: UUID, node_id: UUID | None
):
    info = await identity_for(session, project_id, actor, lock=False)
    node = info.canonical()
    if not info.library:
        status = "library_missing"
    elif not info.hub:
        status = "hub_invalid"
    elif node:
        status = "retained" if info.inactive else "active"
    elif info.project.knowledge_node_id or info.candidates:
        status = "pointer_invalid"
    else:
        status = "missing"
    allowed = False
    if node_id and info.eligible(info.candidates.get(node_id)):
        try:
            rows = await verified_rows(session, info, node_id, lock=False)
            allowed = any(not row.archived_at for row in rows)
        except CleanupError:
            pass
    return info, node, status, allowed


async def cleanup(
    session: AsyncSession,
    graph: DocsGraphService,
    project_id: UUID,
    actor: UUID,
    node_id: UUID | None,
    cascade: bool,
    expected_updated_at: datetime | None,
):
    info = await identity_for(session, project_id, actor, lock=True)
    project = info.project
    target = node_id or project.knowledge_node_id
    candidate = info.candidates.get(target)
    now = datetime.now(UTC).replace(tzinfo=None)
    if not info.eligible(candidate):
        if not info.inactive:
            raise CleanupError("現役の案件情報は削除できません。")
        # An invalid retained pointer can be unlinked. Never infer the target
        # from an arbitrary node when the proof of identity is absent.
        if expected_updated_at is not None:
            raise CleanupError("対象の案件情報が変更されました。")
        if target and target != project.knowledge_node_id:
            raise CleanupError("該当する案件情報がありません。", 404)
        if target:
            project.knowledge_node_id = None
            project.updated_at = now
        return {
            "ok": True,
            "cleaned": False,
            "pointer_cleared": bool(target),
            "node": None,
        }

    rows = await verified_rows(session, info, target, lock=True)
    if expected_updated_at is not None and candidate.updated_at != expected_updated_at:
        raise CleanupError("対象が変更されました。再読み込みしてください。")
    if not cascade and any(row.id != target and not row.archived_at for row in rows):
        raise CleanupError("子ノードがあります。対象範囲を確認してください。")
    keys = {row.id for row in rows}
    detach = (
        select(Task)
        .where(
            docs_id_predicate(Task.knowledge_node_id, keys, session),
            Task.deleted_at.is_(None),
        )
        .order_by(Task.id)
        .with_for_update(nowait=True)
    )
    bindings = (await session.scalars(detach)).all()
    if any(task.project_id != project.id for task in bindings):
        raise CleanupError("別のプロジェクトのタスクが連携しています。")
    pointer_cleared = project.knowledge_node_id in keys
    if pointer_cleared:
        project.knowledge_node_id = None
        project.updated_at = now
    batch = uuid4()
    changed = []
    for row in rows:
        if row.archived_at is not None:
            continue
        row.archived_at = row.updated_at = now
        row.updated_by = actor
        changed.append(str(row.id))
        await append_event(
            session,
            "docs_node",
            row.id,
            action="deleted",
            root_entity_id=target,
            batch_id=batch,
            project_id=project.id,
            actor_user_id=actor,
            display_name=row.title if row.id == target else None,
            event_at=now,
            source="web.projects.information.cleanup",
        )
        try:
            # Malformed ciphertext is preserved for recovery. A lifecycle
            # transition must not replace it with an empty plaintext mirror.
            _ = row.body_json, row.body_text
        except FieldCryptoError:
            continue
        await graph.record_node_change(
            row, actor, "stale案件情報Docsをクリーンアップ", sync_references=False
        )
    await session.flush()
    failure = None
    # Run the canonical task writer in savepoints. A permission revocation
    # must not undo a validated archive or imply that the unlink succeeded.
    for task in bindings:
        try:
            async with session.begin_nested():
                linked = info.candidates.get(
                    task.knowledge_node_id
                ) or await session.get(KnowledgeNode, task.knowledge_node_id)
                await graph._unlink_bound_task(node=linked, user_id=actor)
        except Exception:
            failure = "task_binding_unlink_failed"
    return {
        "ok": True,
        "cleaned": True,
        "pointer_cleared": pointer_cleared,
        "archived_node_ids": changed,
        "task_binding_error": failure,
        "node": candidate,
    }
