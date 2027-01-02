"""Lazy Docs navigation. Each call authorizes the current user and one library.

This service never initializes a library, repairs a Project pointer, records
usage or commits. The transport supplies the existing node serializer.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hmac import compare_digest
from typing import Any
from uuid import UUID

from sqlalchemy import and_, literal, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from ...memory.models import (
    DocsLibrary,
    KnowledgeAttachment,
    KnowledgeNode,
    KnowledgeNodeShare,
    KnowledgeRevision,
    KnowledgeSupertag,
    User,
)
from ...security.field_crypto import FieldCryptoError
from ..docs_acl import docs_node_renderable_predicate, docs_readable_node_predicate
from ..docs_consistency import is_postgres
from ..docs_workspace import get_canonical_project_information_node
from ..managed_docs_policy import MANAGED_DOCS_MAX_ANCESTOR_DEPTH, policy_for_node
from .visibility import _UNSET, Access, ProjectSnapshot

Serializer = Callable[[KnowledgeNode], dict[str, Any]]
_PAGE_KEY = struct.Struct(">d16s")


class DocsBrowseError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _missing() -> DocsBrowseError:
    # An inaccessible parent, a revoked share and an unknown UUID look alike.
    return DocsBrowseError(404, "対象のノードが見つかりません。")


def _check_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise DocsBrowseError(400, "取得件数は1件から100件で指定してください。")


@dataclass(frozen=True)
class Branch:
    access: Access
    parent_id: UUID | None
    project_root: UUID | None

    def _checksum(self, key: bytes) -> bytes:
        # A public cursor is a seek position, never a grant. Binding it to the
        # whole branch prevents accidentally mixing pages across accounts.
        a = self.access
        fields = (a.actor, a.library, a.project, self.parent_id, self.project_root)
        scope = "/".join(str(value) if value is not None else "-" for value in fields)
        return hashlib.blake2s(scope.encode("ascii") + key, digest_size=16).digest()

    def encode(self, node: KnowledgeNode) -> str:
        key = _PAGE_KEY.pack(node.sort_order, node.id.bytes)
        return base64.urlsafe_b64encode(key + self._checksum(key)).decode("ascii")

    def decode(self, cursor: str) -> tuple[float, UUID]:
        try:
            if not isinstance(cursor, str) or not 0 < len(cursor) <= 128:
                raise ValueError
            raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
            key = raw[: _PAGE_KEY.size]
            if base64.urlsafe_b64encode(raw).decode(
                "ascii"
            ) != cursor or not compare_digest(
                self._checksum(key), raw[_PAGE_KEY.size :]
            ):
                raise ValueError
            order, identity = _PAGE_KEY.unpack(key)
            if not math.isfinite(order):
                raise ValueError
            return order, UUID(bytes=identity)
        except (UnicodeError, binascii.Error, ValueError, struct.error) as exc:
            raise DocsBrowseError(
                400, "ページの位置が無効です。一覧を再取得してください。"
            ) from exc


async def _branch(
    session: AsyncSession,
    actor: UUID,
    parent_id: UUID | None,
    project_id: UUID | None,
) -> Branch | None:
    owns_snapshot = is_postgres(session) and not session.in_transaction()
    if owns_snapshot:
        # Use one short snapshot for parent, child, grant and history queries.
        await session.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
    actor_row = (
        await session.execute(
            select(User.id, User.role).where(User.id == actor, User.is_active.is_(True))
        )
    ).one_or_none()
    if actor_row is None:
        raise DocsBrowseError(403, "アカウントを確認できません。")
    actor_role = actor_row[1]

    root_id = None
    query = select(
        DocsLibrary.id, DocsLibrary.owner_user_id, DocsLibrary.library_type
    ).where(DocsLibrary.library_type == "personal")
    if project_id is not None:
        project_root = await get_canonical_project_information_node(
            session, project_id=project_id, actor_user_id=actor
        )
        if project_root is None:
            raise _missing()
        root_id = project_root.id
        query = query.where(DocsLibrary.id == project_root.docs_library_id)
    elif parent_id is not None:
        query = query.join(
            KnowledgeNode, KnowledgeNode.docs_library_id == DocsLibrary.id
        ).where(KnowledgeNode.id == parent_id)
    else:
        query = query.where(DocsLibrary.owner_user_id == actor)
    library_row = (await session.execute(query)).one_or_none()
    if library_row is None:
        if parent_id is None and project_id is None:
            return None
        raise _missing()
    library_id, library_owner_id, library_type = library_row
    snapshot = (
        await ProjectSnapshot.resolve(session, actor, actor_role=actor_role)
        if owns_snapshot
        else None
    )
    access = Access(
        actor,
        library_id,
        library_owner_id,
        project_id,
        snapshot,
        owns_snapshot=owns_snapshot,
        library_type=library_type,
    )
    return Branch(access, parent_id, root_id)


async def _ancestors(
    session: AsyncSession, branch: Branch, node: KnowledgeNode
) -> tuple[list[dict[str, Any]], bool]:
    """Expose a contiguous readable path only. Hidden parents stay hidden."""
    if node.parent_id is None or node.id == branch.project_root:
        if branch.project_root is not None and node.id != branch.project_root:
            raise _missing()
        return [], False
    access = branch.access
    chain = (
        select(KnowledgeNode.id, KnowledgeNode.parent_id, literal(1).label("depth"))
        .where(
            KnowledgeNode.id == node.parent_id,
            KnowledgeNode.docs_library_id == access.library,
        )
        .cte(recursive=True)
    )
    parent = aliased(KnowledgeNode)
    chain = chain.union_all(
        select(parent.id, parent.parent_id, chain.c.depth + 1)
        .join_from(chain, parent, parent.id == chain.c.parent_id)
        .where(
            parent.docs_library_id == access.library,
            chain.c.depth < MANAGED_DOCS_MAX_ANCESTOR_DEPTH,
        )
    )
    ancestors = await session.execute(
        select(
            KnowledgeNode.id,
            KnowledgeNode.title,
            KnowledgeNode.system_key,
            KnowledgeNode.display_props,
            KnowledgeNode.parent_id,
            access.visible().label("visible"),
        )
        .join(chain, chain.c.id == KnowledgeNode.id)
        .order_by(chain.c.depth)
    )
    visible = []
    seen = {node.id}
    read_only = False
    hidden = False
    expected = node.parent_id
    for row in ancestors:
        if row.id in seen:
            raise DocsBrowseError(409, "ノードの階層を確認できません。")
        seen.add(row.id)
        if not row.visible:
            hidden = True
        if policy_for_node(row) is not None:
            read_only = True
        if not hidden:
            visible.append(
                {"id": str(row.id), "title": row.title, "system_key": row.system_key}
            )
        if row.id == branch.project_root:
            if hidden:
                raise _missing()
            expected = None
            break
        expected = row.parent_id
    if branch.project_root is not None and branch.project_root not in seen:
        raise _missing()
    visible.reverse()
    return visible, read_only or expected is not None


async def _point(
    session: AsyncSession, branch: Branch
) -> tuple[KnowledgeNode, bool, list[dict[str, Any]], bool, str | None, int | None]:
    access = branch.access
    can_py_write = access.can_compute_writable_in_python()
    if can_py_write and access.is_verified_owner:
        node = (
            await session.execute(
                select(KnowledgeNode)
                .options(defer(KnowledgeNode._body_text))
                .where(KnowledgeNode.id == branch.parent_id, access.visible())
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if node is None:
            raise _missing()
        writable = access.is_writable_row(node)
        ancestors, protected = await _ancestors(session, branch, node)
        return (
            node,
            writable,
            ancestors,
            protected or policy_for_node(node) is not None,
            None,
            None,
        )

    parent_share: str | None = None
    parent_depth: int | None = None
    if can_py_write and access.actor != access.owner and branch.parent_id is not None:
        parent_share, parent_depth = await access.resolve_share_chain(
            session, branch.parent_id
        )
        node = (
            await session.execute(
                select(KnowledgeNode)
                .options(defer(KnowledgeNode._body_text))
                .where(
                    KnowledgeNode.id == branch.parent_id,
                    access.visible(inherited_share=parent_share),
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if node is None:
            raise _missing()
        writable = access.is_writable_row(node, effective_share=parent_share)
        ancestors, protected = await _ancestors(session, branch, node)
        return (
            node,
            writable,
            ancestors,
            protected or policy_for_node(node) is not None,
            parent_share,
            parent_depth,
        )

    row = (
        await session.execute(
            select(KnowledgeNode, access.writable())
            .options(defer(KnowledgeNode._body_text))
            .where(KnowledgeNode.id == branch.parent_id, access.visible())
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise _missing()
    node, writable = row
    ancestors, protected = await _ancestors(session, branch, node)
    return (
        node,
        bool(writable),
        ancestors,
        protected or policy_for_node(node) is not None,
        None,
        None,
    )


def _visible_metadata(value: Any) -> Any:
    # The shared writer rejects legacy immutable payloads at every level.
    # A metadata-only edit must not silently discard an unconverted source.
    if isinstance(value, dict):
        return {
            key: _visible_metadata(item)
            for key, item in value.items()
            if key not in {"verbatim_content", "verbatim_blocks"}
        }
    if isinstance(value, list):
        return [_visible_metadata(child) for child in value]
    return value


def _node(
    result: dict[str, Any],
    access: Access,
    row: KnowledgeNode,
    writable: bool,
    protected: bool,
    visible_path: set[str],
) -> dict[str, Any]:
    # A shared subtree need not include its original parent, or the page
    # containing it. Neither identifier should be discoverable via metadata.
    for field in ("parent_id", "root_page_id"):
        if result.get(field) not in visible_path and result.get(field) != result["id"]:
            result[field] = None
    body = result.get("body_json") or {}
    clean = _visible_metadata(body)
    result["body_json"] = clean
    # The shared list serializer redacts undecryptable content to an empty
    # object for display. Never offer to overwrite that redacted projection.
    incomplete = clean != body or (not body and bool(row._body_json))
    # The historical search mirror is not a second copy of the visible body.
    result["body_text"] = ""
    permission = "read"
    if (
        writable
        and not protected
        and not incomplete
        and policy_for_node(row) is None
        and row.system_key != "project_information_root"
        and result.get("lifecycle", {}).get("state", "active") == "active"
    ):
        permission = (
            "owner"
            if row.project_id is None and access.actor == access.owner
            else "write"
        )
    result["permission"] = permission
    return result


def serialize_docs_attachment_fields(
    *,
    att_id: Any,
    node_id: Any,
    file_name: Any,
    mime_type: Any,
    size_bytes: Any,
    media_kind: Any,
    width: Any,
    height: Any,
    duration_ms: Any,
    sort_order: Any,
    raw_metadata: Any,
    created_at: Any,
    stringify_ids: bool = True,
) -> dict[str, Any]:
    """Shared attachment payload builder used by browse and attachment routes."""
    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
    return {
        "id": str(att_id) if stringify_ids else att_id,
        "node_id": str(node_id) if stringify_ids else node_id,
        "file_name": file_name,
        "mime_type": mime_type,
        "size_bytes": size_bytes,
        "media_kind": media_kind,
        "width": width,
        "height": height,
        "duration_ms": duration_ms,
        "sort_order": sort_order,
        "caption": metadata.get("caption"),
        "alt_text": metadata.get("alt_text"),
        "created_at": (
            created_at.isoformat() if stringify_ids and created_at is not None else created_at
        ),
    }


async def _attachments_for_authorized(
    session: AsyncSession, node_ids: list[UUID]
) -> dict[str, list[dict[str, Any]]]:
    """Fetch attachments for already-authorized nodes in one column-only query."""
    ordered_ids = list(dict.fromkeys(node_ids))
    result: dict[str, list[dict[str, Any]]] = {str(nid): [] for nid in ordered_ids}
    if not ordered_ids:
        return result
    rows = (
        await session.execute(
            select(
                KnowledgeAttachment.id,
                KnowledgeAttachment.node_id,
                KnowledgeAttachment.file_name,
                KnowledgeAttachment.mime_type,
                KnowledgeAttachment.size_bytes,
                KnowledgeAttachment.media_kind,
                KnowledgeAttachment.width,
                KnowledgeAttachment.height,
                KnowledgeAttachment.duration_ms,
                KnowledgeAttachment.sort_order,
                KnowledgeAttachment.attachment_metadata,
                KnowledgeAttachment.created_at,
            )
            .where(KnowledgeAttachment.node_id.in_(ordered_ids))
            .order_by(
                KnowledgeAttachment.node_id,
                KnowledgeAttachment.sort_order.asc().nulls_last(),
                KnowledgeAttachment.created_at.asc(),
                KnowledgeAttachment.id.asc(),
            )
        )
    ).all()
    for (
        att_id,
        node_id,
        file_name,
        mime_type,
        size_bytes,
        media_kind,
        width,
        height,
        duration_ms,
        sort_order,
        raw_meta,
        created_at,
    ) in rows:
        result[str(node_id)].append(
            serialize_docs_attachment_fields(
                att_id=att_id,
                node_id=node_id,
                file_name=file_name,
                mime_type=mime_type,
                size_bytes=size_bytes,
                media_kind=media_kind,
                width=width,
                height=height,
                duration_ms=duration_ms,
                sort_order=sort_order,
                raw_metadata=raw_meta,
                created_at=created_at,
                stringify_ids=True,
            )
        )
    return result


async def _visible_children(
    session: AsyncSession,
    access: Access,
    ids: list[UUID],
    *,
    child_shares: dict[UUID, str | None] | None = None,
) -> set[UUID]:
    if not ids:
        return set()
    child = aliased(KnowledgeNode)
    if child_shares is not None and access.actor != access.owner:
        # Non-recursive grandchild visibility using each page row's already
        # resolved share inheritance.
        shares = access.grandchild_share_grant(child, child_shares=child_shares)
        child_visible_cond = and_(
            child.archived_at.is_(None),
            docs_node_renderable_predicate(child),
            docs_readable_node_predicate(
                child,
                docs_library_id=access.library,
                user_id=access.actor,
                library_owner_id=access.owner,
                required="read",
                shared_nodes=shares,
                project_snapshot=access.snapshot,
            ),
            *([child.project_id == access.project] if access.project is not None else []),
        )
    else:
        child_visible_cond = access.visible(child)

    # One index-backed existence probe per page row. Do not count, decrypt or
    # materialize all descendants of a large folder to draw an expand arrow.
    # A scalar LIMIT keeps PostgreSQL from rewriting EXISTS to a hashed
    # subplan that checks every ACL in the library for just a few parents.
    probe = (
        select(child.id)
        .where(child.parent_id == KnowledgeNode.id, child_visible_cond)
        .order_by(child.sort_order)
        .correlate(KnowledgeNode)
        .limit(1)
        .scalar_subquery()
        .is_not(None)
    )
    found = await session.scalars(
        select(KnowledgeNode.id).where(
            KnowledgeNode.docs_library_id == access.library,
            KnowledgeNode.id.in_(ids),
            probe,
        )
    )
    return set(found)


async def browse(
    session: AsyncSession,
    *,
    user_id: UUID,
    serialize_node: Serializer,
    serialize_project: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    parent_id: UUID | None = None,
    project_id: UUID | None = None,
    limit: int = 50,
    cursor: str | None = None,
    include_attachments: bool = False,
) -> dict[str, Any]:
    _check_limit(limit)
    branch = await _branch(session, user_id, parent_id, project_id)
    result: dict[str, Any] = {
        "nodes": [],
        "parent": None,
        "ancestors": [],
        "next_cursor": None,
        "has_children_ids": [],
        "can_create_root": False,
        "supertags": [],
    }
    if include_attachments:
        result["attachments"] = {}
    if branch is None:
        if cursor is not None:
            raise _missing()
        # A Personal library is materialized by the first explicit creation.
        # A read must never trigger that write.
        result["can_create_root"] = True
        return result
    access = branch.access
    visible_path: set[str] = set()
    protected = False
    parent_share: str | None = None
    parent_depth: int | None = None
    authorized_parent_id: UUID | None = None
    if parent_id is not None:
        (
            parent,
            writable,
            ancestors,
            protected,
            parent_share,
            parent_depth,
        ) = await _point(session, branch)
        authorized_parent_id = parent.id
        visible_path.update(row["id"] for row in ancestors)
        if serialize_project is not None and (parent.system_key or "").startswith(
            "project_information:"
        ):
            # Resolve the reverse pointer, archive state and canonical title only
            # for the open parent. Resolving all rows would reintroduce N+1.
            parent_data = await serialize_project(
                session,
                parent,
                library=await session.get(DocsLibrary, access.library),
                user_id=user_id,
            )
        else:
            parent_data = serialize_node(parent)
        result["parent"] = _node(
            parent_data, access, parent, writable, protected, visible_path
        )
        result["ancestors"] = ancestors
        visible_path.add(str(parent.id))
    elif project_id is None:
        result["can_create_root"] = access.owner == user_id
        if cursor is None and result["can_create_root"]:
            tags = await session.execute(
                select(
                    KnowledgeSupertag.id,
                    KnowledgeSupertag.name,
                    KnowledgeSupertag.system_key,
                    KnowledgeSupertag.config_json,
                    KnowledgeSupertag.pinned_field_ids,
                )
                .where(KnowledgeSupertag.docs_library_id == access.library)
                .order_by(KnowledgeSupertag.name, KnowledgeSupertag.id)
            )
            result["supertags"] = [
                {
                    "id": str(row.id),
                    "name": row.name,
                    "system_key": row.system_key,
                    "config_json": row.config_json or {},
                    "pinned_field_ids": [
                        str(item) for item in (row.pinned_field_ids or [])
                    ],
                }
                for row in tags
            ]

    use_inherited_share = (
        access.can_compute_writable_in_python()
        and access.actor != access.owner
        and parent_id is not None
        and parent_depth is not None
        and parent_depth < MANAGED_DOCS_MAX_ANCESTOR_DEPTH
    )
    can_py_write = access.can_compute_writable_in_python() and (
        access.is_verified_owner or use_inherited_share
    )

    if can_py_write and access.is_verified_owner:
        query = (
            select(KnowledgeNode)
            .options(defer(KnowledgeNode._body_text))
            .where(access.visible())
        )
    elif can_py_write and use_inherited_share:
        own_share_sub = (
            select(KnowledgeNodeShare.permission)
            .where(
                KnowledgeNodeShare.node_id == KnowledgeNode.id,
                KnowledgeNodeShare.user_id == access.actor,
            )
            .correlate(KnowledgeNode)
            .limit(1)
            .scalar_subquery()
        )
        query = (
            select(KnowledgeNode, own_share_sub)
            .options(defer(KnowledgeNode._body_text))
            .where(access.visible(inherited_share=parent_share))
        )
    else:
        query = (
            select(KnowledgeNode, access.writable())
            .options(defer(KnowledgeNode._body_text))
            .where(access.visible())
        )

    if project_id is not None and parent_id is None:
        query = query.where(KnowledgeNode.id == branch.project_root)
    else:
        query = query.where(KnowledgeNode.parent_id == parent_id)
    if cursor is not None:
        key = branch.decode(cursor)
        query = query.where(tuple_(KnowledgeNode.sort_order, KnowledgeNode.id) > key)

    raw_rows = (
        await session.execute(
            query.order_by(KnowledgeNode.sort_order, KnowledgeNode.id)
            .limit(limit + 1)
            .execution_options(populate_existing=True)
        )
    ).all()
    if project_id is not None and parent_id is None and not raw_rows:
        raise _missing()

    child_shares: dict[UUID, str | None] | None = None
    page: list[tuple[KnowledgeNode, bool]] = []
    if can_py_write and access.is_verified_owner:
        sliced = raw_rows[:limit]
        page = [(row[0], access.is_writable_row(row[0])) for row in sliced]
    elif can_py_write and use_inherited_share:
        sliced = raw_rows[:limit]
        use_grandchild_shortcut = (
            parent_depth is not None
            and parent_depth < MANAGED_DOCS_MAX_ANCESTOR_DEPTH - 1
        )
        if use_grandchild_shortcut:
            child_shares = {}
        for node_row, own_perm in sliced:
            eff_share = str(own_perm) if own_perm is not None else parent_share
            if child_shares is not None:
                child_shares[node_row.id] = eff_share
            page.append(
                (node_row, access.is_writable_row(node_row, effective_share=eff_share))
            )
    else:
        sliced = raw_rows[:limit]
        page = [(node_row, bool(writable_flag)) for node_row, writable_flag in sliced]

    if len(raw_rows) > limit:
        result["next_cursor"] = branch.encode(page[-1][0])

    ids = [node.id for node, _ in page]
    if include_attachments:
        att_ids = ([authorized_parent_id] if authorized_parent_id else []) + ids
        result["attachments"] = await _attachments_for_authorized(session, att_ids)

    # Keep the bounded existence probe as the final SQL statement.
    expandable = await _visible_children(
        session, access, ids, child_shares=child_shares
    )
    result["has_children_ids"] = [
        str(identity) for identity in ids if identity in expandable
    ]
    result["nodes"] = [
        _node(serialize_node(node), access, node, writable, protected, visible_path)
        for node, writable in page
    ]
    return result


async def revisions(
    session: AsyncSession,
    *,
    user_id: UUID,
    node_id: UUID,
    project_id: UUID | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    _check_limit(limit)
    branch = await _branch(session, user_id, node_id, project_id)
    if branch is None:
        raise _missing()
    await _point(session, branch)
    query = select(KnowledgeRevision).where(KnowledgeRevision.node_id == node_id)
    if branch.access.owner != user_id:
        # There is no per-revision grant history. Do not give a new grantee
        # access to content that may have been removed before sharing.
        query = query.where(KnowledgeRevision.created_by == user_id)
    rows = await session.scalars(
        query.order_by(KnowledgeRevision.created_at.desc(), KnowledgeRevision.id.desc())
        .limit(limit)
        .execution_options(populate_existing=True)
    )
    records: list[dict[str, Any]] = []
    for row in rows:
        item = {
            "id": str(row.id),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "action": row.change_summary or "",
            "title": row.title,
        }
        try:
            body = row.body_json
        except FieldCryptoError as exc:
            raise DocsBrowseError(503, "履歴の本文を読み取れません。") from exc
        if (
            isinstance(body, dict)
            and body.get("format") == "doc_block"
            and body.get("block_type") in {"markdown", "code"}
            and isinstance(body.get("content"), str)
        ):
            item["content"] = body["content"]
        records.append(item)
    return {"revisions": records}
