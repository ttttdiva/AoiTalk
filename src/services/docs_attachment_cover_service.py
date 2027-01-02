"""Resolve Docs card covers in bounded database queries."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased

from ..memory.models import KnowledgeAttachment, KnowledgeNode
from .docs_acl import _shared_nodes_cte, docs_readable_node_predicate


def _preferred_id(node: KnowledgeNode) -> UUID | None:
    props = node.display_props
    raw = props.get("cover_attachment_id") if isinstance(props, dict) else None
    try:
        return UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


async def resolve_attachment_covers(session, node_ids: list[UUID], user_id: UUID) -> dict[str, dict | None]:
    """Resolve readable nodes' covers using fixed-count, set-based queries.

    Explicit covers must be images on a readable node in the same library and
    within the requested node's subtree. Fallbacks use own then direct-child
    images, in the same order as the Web query endpoint.
    """
    if not node_ids:
        return {}
    targets = list((await session.execute(select(KnowledgeNode).where(
        KnowledgeNode.id.in_(node_ids), KnowledgeNode.archived_at.is_(None),
    ))).scalars().all())
    if not targets:
        return {}
    target_ids = [node.id for node in targets]
    preferred = [_preferred_id(node) for node in targets]
    preferred_ids = [item for item in preferred if item is not None]
    rows = list((await session.execute(
        select(KnowledgeAttachment, KnowledgeNode)
        .join(KnowledgeNode, KnowledgeNode.id == KnowledgeAttachment.node_id)
        .where(
            KnowledgeNode.archived_at.is_(None),
            KnowledgeAttachment.mime_type.like("image/%"),
            or_(KnowledgeNode.id.in_(target_ids), KnowledgeNode.parent_id.in_(target_ids),
                KnowledgeAttachment.id.in_(preferred_ids)),
        )
        .order_by(KnowledgeNode.sort_order.asc().nulls_last(),
                  KnowledgeAttachment.sort_order.asc().nulls_last(),
                  KnowledgeAttachment.created_at.asc(), KnowledgeAttachment.id.asc())
    )).all())
    involved = {node.id: node for node in targets}
    involved.update({node.id: node for _, node in rows})
    library_ids = {node.docs_library_id for node in involved.values()}
    acl = or_(*(and_(KnowledgeNode.docs_library_id == library_id,
                     docs_readable_node_predicate(
                         docs_library_id=library_id, user_id=user_id,
                         shared_nodes=_shared_nodes_cte(
                             docs_library_id=library_id, user_id=user_id,
                             name=f"cover_shared_{library_id.hex}")))
                for library_id in library_ids))
    readable = set((await session.execute(select(KnowledgeNode.id).where(
        KnowledgeNode.id.in_(list(involved)), KnowledgeNode.archived_at.is_(None), acl,
    ))).scalars().all())

    # One recursive relation retrieves each candidate's ancestor IDs, without
    # one query per selected cover. UNION terminates even on malformed cycles.
    origin_ids = list({node.id for _, node in rows if node.id in readable})
    ancestors: dict[UUID, set[UUID]] = {}
    if origin_ids:
        path = select(KnowledgeNode.id.label("origin_id"), KnowledgeNode.id.label("node_id"),
                      KnowledgeNode.parent_id.label("parent_id"),
                      KnowledgeNode.docs_library_id.label("library_id")).where(
                          KnowledgeNode.id.in_(origin_ids)).cte("cover_ancestors", recursive=True)
        parent = aliased(KnowledgeNode)
        path = path.union(select(path.c.origin_id, parent.id, parent.parent_id, parent.docs_library_id)
                          .join(parent, and_(parent.id == path.c.parent_id,
                                             parent.docs_library_id == path.c.library_id)))
        for origin_id, ancestor_id in (await session.execute(select(path.c.origin_id, path.c.node_id))).all():
            ancestors.setdefault(origin_id, set()).add(ancestor_id)

    result: dict[str, dict | None] = {}
    for target in targets:
        if target.id not in readable:
            continue
        eligible = [(attachment, node) for attachment, node in rows
                    if node.docs_library_id == target.docs_library_id and node.id in readable]
        preferred_id = _preferred_id(target)
        chosen = next((a for a, n in eligible if a.id == preferred_id and
                       target.id in ancestors.get(n.id, set())), None)
        if chosen is None:
            chosen = next((a for a, n in eligible if n.id == target.id), None)
        if chosen is None:
            chosen = next((a for a, n in eligible if n.parent_id == target.id), None)
        result[str(target.id)] = ({"attachment_id": str(chosen.id), "mime_type": chosen.mime_type}
                                  if chosen else None)
    return result
