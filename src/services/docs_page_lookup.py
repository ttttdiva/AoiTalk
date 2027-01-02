"""Title-only Docs page switcher. Never use the body search index here."""

from __future__ import annotations

import re
from uuid import UUID

from sqlalchemy import String, and_, case, cast, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    DocsLibrary,
    KnowledgeNode as Node,
    KnowledgeNodeShare,
    Project,
)
from .docs_browse.visibility import Access, ProjectSnapshot
from .docs_consistency import docs_id_predicate, is_postgres, require_active_actor


def _plain(value: str) -> str:
    value = re.sub(r"\[\[(?:user|node):[^|\]]+\|([^\]]+)\]\]", r"\1", value)
    value = re.sub(r"\[\[([^\]|]+)\]\]", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\((?:https?://|mailto:)[^)]+\)", r"\1", value)
    for pattern in (r"\*\*([^*]+)\*\*", r"==([^=]+)==", r"\x60([^\x60]+)\x60"):
        value = re.sub(pattern, r"\1", value)
    return " ".join(value.split())


def _aliases(session):
    # Legacy aliases are JSON, not JSONB, and may contain a non-array.
    if is_postgres(session):
        value = cast(Node.aliases, JSONB)
        array = case(
            (func.jsonb_typeof(value) == "array", value), else_=func.jsonb_build_array()
        )
        return (
            func.jsonb_array_elements_text(array).table_valued("value").render_derived()
        )
    return func.json_each(Node.aliases).table_valued("value")


def alias_matches(session, pattern):
    values = _aliases(session)
    return (
        select(literal(1))
        .select_from(values)
        .where(values.c.value.ilike(pattern))
        .correlate(Node)
        .exists()
    )


def _text_rank(value, q):
    normalized = func.lower(
        func.btrim(func.regexp_replace(value, "[[:space:]]+", " ", "g"))
    )
    return case(
        (normalized == q, 0),
        (func.strpos(normalized, q) == 1, 1),
        (func.strpos(normalized, q) > 0, 2),
        else_=4,
    )


def _match_rank(session, q):
    if not q:
        return literal(3)
    values = _aliases(session)
    alias = (
        select(func.min(_text_rank(values.c.value, q)))
        .select_from(values)
        .correlate(Node)
        .scalar_subquery()
    )
    ranks = [_text_rank(Node.title, q), func.coalesce(alias, 4)]
    prefix = q.replace("-", "")
    if re.fullmatch("[0-9a-f]{8,32}", prefix):
        compact = func.replace(cast(Node.id, String), "-", "")
        ranks.append(
            case((compact == prefix, -2), (compact.startswith(prefix), -1), else_=4)
        )
    return func.least(*ranks)


async def _visible(session, actor: UUID):
    if not session.in_transaction():
        await session.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
    await require_active_actor(session, actor)
    grants = await ProjectSnapshot.resolve(session, actor)
    owners = select(Project.owner_id).where(grants.permits(Project.id, "read"))
    shares = (
        select(Node.docs_library_id)
        .join(KnowledgeNodeShare, KnowledgeNodeShare.node_id == Node.id)
        .where(
            KnowledgeNodeShare.user_id == actor,
        )
    )
    libraries = (
        await session.execute(
            select(DocsLibrary.id, DocsLibrary.owner_user_id).where(
                DocsLibrary.library_type == "personal",
                or_(
                    DocsLibrary.owner_user_id == actor,
                    DocsLibrary.owner_user_id.in_(owners),
                    DocsLibrary.id.in_(shares),
                ),
            )
        )
    ).all()
    if not libraries:
        return None
    # A stale identity may be visible to the owner in repair tools. It must
    # never by itself grant access to a restricted Project in search.
    return and_(
        or_(Node.project_id.is_(None), grants.permits(Node.project_id, "read")),
        or_(
            *(
                Access(actor, lib, owner, None, grants).visible()
                for lib, owner in libraries
            )
        ),
    )


async def page_candidates(session: AsyncSession, actor: UUID, q: str, limit: int):
    q = " ".join(q.lower().split())
    limit = max(1, min(50, limit))
    visible = await _visible(session, actor)
    if visible is None:
        return []
    rank = _match_rank(session, q).label("score")
    fields = (
        Node.id,
        Node.parent_id,
        Node.docs_library_id,
        Node.title,
        Node.aliases,
        Node.node_type,
        Node.project_id,
        Node.system_key,
        Node.updated_at,
    )
    stmt = select(*fields, rank).where(
        visible,
        func.regexp_replace(Node.title, "[[:space:]]+", "", "g") != "",
    )
    if q:
        # Keep alias expansion out of the common path for rows that have
        # neither title nor aliases matching the query.
        compact = q.replace("-", "")
        candidate = [func.strpos(func.lower(Node.title), q) > 0]
        if " " in q:
            candidate.append(_text_rank(Node.title, q) < 4)
        if re.fullmatch("[0-9a-f]{8,32}", compact):
            candidate.append(
                func.replace(cast(Node.id, String), "-", "").startswith(compact)
            )
        candidate.append(
            and_(
                Node.aliases.is_not(None), cast(Node.aliases, String) != "[]", rank < 4
            )
        )
        stmt = stmt.where(or_(*candidate)).order_by(
            rank, func.length(Node.title), Node.title, Node.id
        )
    else:
        stmt = stmt.order_by(Node.updated_at.desc().nulls_last(), Node.id)
    rows = (await session.execute(stmt.limit(max(100, limit * 5)))).all()
    if not rows:
        return []
    by_id = {row.id: row for row in rows}
    frontier = {row.parent_id for row in rows if row.parent_id}
    for _ in range(8):
        if not frontier:
            break
        parents = (
            await session.execute(
                select(
                    Node.id,
                    Node.parent_id,
                    Node.docs_library_id,
                    Node.title,
                    Node.system_key,
                ).where(visible, docs_id_predicate(Node.id, frontier, session))
            )
        ).all()
        by_id.update({row.id: row for row in parents})
        frontier = {row.parent_id for row in parents if row.parent_id}
    has_children = set()
    if q:
        has_children = set(
            (
                await session.scalars(
                    select(Node.parent_id)
                    .distinct()
                    .where(
                        visible,
                        docs_id_predicate(
                            Node.parent_id, [row.id for row in rows], session
                        ),
                    )
                )
            ).all()
        )
    pages = []
    for row in rows:
        trail = []
        cursor = row
        seen = {row.id}
        email = (row.system_key or "").startswith("project_mail:")
        while cursor.parent_id and cursor.parent_id not in seen and len(seen) <= 8:
            cursor = by_id.get(cursor.parent_id)
            if not cursor or cursor.docs_library_id != row.docs_library_id:
                break
            seen.add(cursor.id)
            email = email or (cursor.system_key or "").startswith("project_mail:")
            trail.append(_plain(cursor.title))
        title = _plain(row.title)
        if not title or (email and title == "（空行）"):
            continue
        aliases = (
            [a.strip() for a in row.aliases if isinstance(a, str) and a.strip()]
            if isinstance(row.aliases, list)
            else []
        )
        best = None
        score = row.score
        if q:
            titles = [title.lower(), " ".join(row.title.lower().split())]
            hits = [
                (0 if v == q else 1 if v.startswith(q) else 2, i, name)
                for i, name in enumerate(aliases)
                if q in (v := " ".join(name.lower().split()))
            ]
            if not any(q in name for name in titles) and hits:
                best = min(hits)[2]
            if score >= 0:
                title_scores = [
                    0 if name == q else 1 if name.startswith(q) else 2
                    for name in titles
                    if q in name
                ]
                matches = title_scores + [hit[0] for hit in hits]
                if not matches:
                    continue
                score = min(matches)
        pages.append(
            dict(
                id=str(row.id),
                title=title,
                aliases=aliases,
                matched_alias=best,
                system_key=row.system_key,
                node_type=row.node_type or "node",
                project_id=str(row.project_id) if row.project_id else None,
                breadcrumb=[
                    part
                    for part in reversed(trail)
                    if part and not (email and part == "（空行）")
                ],
                score=score,
            )
        )
    if q:
        pages.sort(
            key=lambda page: (
                page["score"],
                not (
                    page["node_type"] in {"page", "search"}
                    or UUID(page["id"]) in has_children
                ),
                len(page["title"]),
                page["title"],
            )
        )
    return pages[:limit]
