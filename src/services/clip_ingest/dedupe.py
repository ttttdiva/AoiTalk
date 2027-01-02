"""Deterministic exact-duplicate lookup scoped to permitted target subtrees (spec 4.2-2)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable
from uuid import UUID

from sqlalchemy import and_, or_, select

from ...memory.models.knowledge import DocsClipIngestKey, KnowledgeNode, KnowledgeSearchIndex

_LEGACY_SOURCE_HEADINGS = ("出典",)
_LEGACY_SOURCE_PREFIXES = ("元リンク",)


def target_subtree(library_id: Any, target_ids: Iterable[Any], *, name: str = "clip_v5_targets"):
    """Recursive CTE ``(id, target_id)`` of the non-archived subtrees."""

    ids = list(target_ids)
    base = (
        select(KnowledgeNode.id.label("id"), KnowledgeNode.id.label("target_id"))
        .where(
            KnowledgeNode.docs_library_id == library_id,
            KnowledgeNode.id.in_(ids),
            KnowledgeNode.archived_at.is_(None),
        )
        .cte(name, recursive=True)
    )
    return base.union(
        select(KnowledgeNode.id, base.c.target_id)
        .join(base, KnowledgeNode.parent_id == base.c.id)
        .where(KnowledgeNode.docs_library_id == library_id, KnowledgeNode.archived_at.is_(None))
    )


@dataclass(frozen=True)
class DuplicateMatch:
    topic_id: UUID
    target_id: UUID
    docs_library_id: UUID


def is_legacy_source_heading(title: Any) -> bool:
    text = str(title or "").strip()
    return text in _LEGACY_SOURCE_HEADINGS or text.startswith(_LEGACY_SOURCE_PREFIXES)


async def _legacy_topics(session: Any, library_id: Any, urls: list[str]) -> set[UUID]:
    """Old clips: a URL row's parent topic (or grandparent under 出典)."""

    if not urls:
        return set()
    rows = (
        await session.execute(
            select(KnowledgeNode.parent_id)
            .join(KnowledgeSearchIndex, KnowledgeSearchIndex.node_id == KnowledgeNode.id)
            .where(
                KnowledgeNode.docs_library_id == library_id,
                KnowledgeNode.archived_at.is_(None),
                KnowledgeSearchIndex.docs_library_id == library_id,
                KnowledgeSearchIndex.title_text.in_(urls),
            )
        )
    ).scalars().all()
    parent_ids = {item for item in rows if item is not None}
    if not parent_ids:
        return set()
    parents = (
        await session.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.id.in_(parent_ids), KnowledgeNode.archived_at.is_(None)
            )
        )
    ).scalars().all()
    topics: set[UUID] = set()
    for parent in parents:
        if is_legacy_source_heading(parent.title):
            if parent.parent_id is not None:
                topics.add(parent.parent_id)
        else:
            topics.add(parent.id)
    return topics


async def find_duplicate(
    session: Any,
    *,
    targets: Iterable[Any],
    keys: Iterable[tuple[str, str]],
    urls: Iterable[str] = (),
) -> DuplicateMatch | None:
    """Most recently updated topic matching a key under one of ``targets``."""

    keys = [(kind, value) for kind, value in keys if kind in {"url", "sha256", "prompt", "text"}]
    urls = list(dict.fromkeys(str(url) for url in urls if url))
    if not keys and not urls:
        return None
    by_library: dict[Any, list[Any]] = {}
    for target in targets:
        by_library.setdefault(target.docs_library_id, []).append(target.node_id)
    best: tuple[Any, DuplicateMatch] | None = None
    for library_id, target_ids in by_library.items():
        candidate_ids: set[UUID] = set()
        if keys:
            candidate_ids.update(
                (
                    await session.execute(
                        select(DocsClipIngestKey.topic_node_id).where(
                            DocsClipIngestKey.docs_library_id == library_id,
                            or_(
                                *(
                                    and_(
                                        DocsClipIngestKey.key_type == kind,
                                        DocsClipIngestKey.key_hash == value,
                                    )
                                    for kind, value in keys
                                )
                            ),
                        )
                    )
                ).scalars().all()
            )
        candidate_ids.update(await _legacy_topics(session, library_id, urls))
        if not candidate_ids:
            continue
        subtree = target_subtree(library_id, target_ids)
        rows = (
            await session.execute(
                select(KnowledgeNode.id, KnowledgeNode.updated_at, subtree.c.target_id)
                .join(subtree, subtree.c.id == KnowledgeNode.id)
                .where(
                    KnowledgeNode.docs_library_id == library_id,
                    KnowledgeNode.archived_at.is_(None),
                    KnowledgeNode.id.in_(sorted(candidate_ids, key=str)),
                    # A configured container itself is never a clip topic.
                    KnowledgeNode.id.notin_(target_ids),
                )
            )
        ).all()
        for node_id, updated_at, target_id in rows:
            rank = (updated_at.timestamp() if updated_at else 0.0, str(node_id))
            if best is None or rank > best[0]:
                best = (rank, DuplicateMatch(node_id, target_id, library_id))
    return best[1] if best else None
