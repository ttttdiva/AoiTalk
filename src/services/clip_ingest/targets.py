"""Resolve configured and explicit ClipIngest containers (read-only)."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select

from ...memory.models import DocsLibrary, KnowledgeNode, User
from ..clip_ingest_policy import is_film_docs_node, is_inbox_docs_node, is_inbox_target_entry
from ..docs_acl import can_write_node
from ..managed_docs_policy import assert_managed_docs_tree_mutation_allowed
from .models import ClipIngestError, ClipIngestNeedsReviewError, ClipTarget


def clean_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


async def assert_personal_library_boundary(session: Any, node: KnowledgeNode, user_id: UUID) -> None:
    """A personal library is owner-private except for project-canonical nodes."""

    library = await session.get(DocsLibrary, node.docs_library_id)
    if library is None:
        return
    if library.id != node.docs_library_id:
        raise ClipIngestError("指定された保存先のDocs workspaceが不正です")
    is_personal = str(getattr(library, "library_type", "personal") or "personal") == "personal"
    if is_personal and library.owner_user_id != user_id and getattr(node, "project_id", None) is None:
        raise ClipIngestError("他ユーザーのDocs workspaceは保存先に指定できません")


async def assert_clip_writable(session: Any, node: KnowledgeNode, user_id: UUID, *, source_refs: list | None = None) -> None:
    """Managed-Docs, Film and write-ACL checks shared by prepare and apply."""

    try:
        await assert_managed_docs_tree_mutation_allowed(
            session, node, tool_name="clip_ingest", source_refs=list(source_refs or [])
        )
    except PermissionError as exc:
        raise ClipIngestError("システム管理Docsはクリップ取り込み先にできません") from exc
    if await is_film_docs_node(session, node):
        raise ClipIngestError("Film配下はクリップ取り込み先にできません")
    if await is_inbox_docs_node(session, node):
        raise ClipIngestError("Inbox・クリップ受付箱はクリップ取り込み先にできません")
    try:
        writable = await can_write_node(session, node, user_id)
    except Exception as exc:  # noqa: BLE001 - ACL failures fail closed
        raise ClipIngestError("指定された保存先のDocsノードへアクセスできません") from exc
    if not writable:
        raise ClipIngestError("指定された保存先のDocsノードへ書き込む権限がありません")


async def resolve_explicit_target(session: Any, *, user_id: UUID, target_node_id: UUID) -> ClipTarget:
    node = await session.get(KnowledgeNode, target_node_id)
    if node is None or node.archived_at is not None:
        raise ClipIngestError("指定された保存先のDocsノードが存在しないか、アーカイブ済みです")
    await assert_personal_library_boundary(session, node, user_id)
    await assert_clip_writable(session, node, user_id)
    label = clean_text(node.title, 200) or "Untitled"
    return ClipTarget(
        node_id=node.id,
        docs_library_id=node.docs_library_id,
        label=label,
        breadcrumb=[label],
        explicit=True,
    )


async def load_targets(session: Any, user_id: UUID, *, writable_only: bool = False) -> list[ClipTarget]:
    """Enabled ``user_settings.clip_ingest.targets``; Film targets are skipped."""

    user = await session.get(User, user_id)
    if user is None:
        raise ClipIngestError("実行ユーザーを確認できません")
    raw_clip = (user.user_settings or {}).get("clip_ingest")
    raw_targets = raw_clip.get("targets") if isinstance(raw_clip, dict) else None
    enabled = [
        item for item in raw_targets or [] if isinstance(item, dict) and item.get("enabled") is True
    ]
    if not enabled:
        raise ClipIngestNeedsReviewError(
            "クリップ取り込み先が1件も登録されていません",
            review_reason="no_clip_targets",
        )
    own_library_id = (
        await session.execute(select(DocsLibrary.id).where(DocsLibrary.owner_user_id == user_id))
    ).scalars().first()
    targets: list[ClipTarget] = []
    seen: set[UUID] = set()
    for raw in enabled:
        if is_inbox_target_entry(raw):
            continue
        node_id: UUID | None = None
        try:
            node_id = UUID(str(raw.get("node_id") or ""))
        except ValueError:
            pass
        node = await session.get(KnowledgeNode, node_id) if node_id is not None else None
        system_key = clean_text(raw.get("node_system_key"), 500)
        # Never rebind a retired UUID to another library's matching key.
        if node_id is None and system_key:
            node = (
                await session.execute(
                    select(KnowledgeNode).where(
                        KnowledgeNode.docs_library_id == own_library_id,
                        KnowledgeNode.system_key == system_key,
                        KnowledgeNode.archived_at.is_(None),
                    )
                )
            ).scalars().first()
            if node is None:
                continue
            node_id = node.id
        if node_id is None:
            if writable_only:
                continue
            raise ClipIngestError("登録済み取り込み先のDocsノードIDが不正です")
        if node is None or node.archived_at is not None:
            # Retired / archived roots (such as a retired general warehouse)
            # are skipped so ClipIngest continues safely with remaining targets.
            continue
        if writable_only:
            from ..docs_acl import library_can_read

            try:
                await assert_personal_library_boundary(session, node, user_id)
                await assert_clip_writable(session, node, user_id)
            except ClipIngestError:
                continue
            library = await session.get(DocsLibrary, node.docs_library_id)
            if library is None or not await library_can_read(session, library, user_id):
                continue
        elif node.docs_library_id != own_library_id:
            try:
                writable = await can_write_node(session, node, user_id)
            except Exception:  # noqa: BLE001
                writable = False
            if not writable:
                raise ClipIngestError(
                    f"登録済み取り込み先が削除済み、アーカイブ済み、またはアクセス不能です: {node_id}"
                )
        try:
            await assert_managed_docs_tree_mutation_allowed(session, node, tool_name="clip_ingest")
        except PermissionError as exc:
            raise ClipIngestError("システム管理Docsはクリップ取り込み先にできません") from exc
        if await is_film_docs_node(session, node) or await is_inbox_docs_node(session, node) or node.id in seen:
            continue
        # edition:personal begin personal
        # Personal document archive intake must be explicitly selected, never
        # handed to the general LLM/Jev automatic destination router.
        from .private_documents import archive_scope
        if await archive_scope(session, user_id=user_id, target_node_id=node.id):
            continue
        # edition:personal end personal
        seen.add(node.id)
        targets.append(
            ClipTarget(
                node_id=node.id,
                docs_library_id=node.docs_library_id,
                label=clean_text(raw.get("label") or node.title, 200) or "Untitled",
                breadcrumb=[
                    clean_text(value, 200) for value in raw.get("breadcrumb", []) or [] if str(value).strip()
                ],
                routing_hint=clean_text(raw.get("routing_hint"), 1000),
                fallback=False,
            )
        )
    if not targets:
        raise ClipIngestNeedsReviewError(
            "クリップ取り込み先が1件も登録されていません",
            review_reason="no_clip_targets",
        )
    return targets
