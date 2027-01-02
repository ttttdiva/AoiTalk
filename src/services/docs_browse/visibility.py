"""Page-scoped ACL expressions for the canonical Docs policy.

The common SQL policy resolves Personal shares by walking down from all
share roots. For one open branch the inverse lookup is cheaper: only follow
the candidate's parent pointers, stopping at the library boundary. The
nearest grant, including a downgrade, wins as in docs_acl.can_read_node.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Text, and_, case, cast, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement

from ...memory.models import (
    KnowledgeNode,
    KnowledgeNodeShare,
    Project,
    ProjectMember,
    Space,
    User,
)
from ..docs_acl import (
    _sql_stripped,
    docs_node_renderable_predicate,
    docs_readable_node_predicate,
)
from ..docs_consistency import docs_id_predicate
from ..managed_docs_policy import MANAGED_DOCS_MAX_ANCESTOR_DEPTH
from ..project_docs_labels import PROJECT_HUB_TITLES
from ..project_permissions import normalize_project_member_permissions

_UNSET: Any = object()


def _decode_member_permissions(raw_text: str | None) -> dict[str, bool]:
    """Fail-closed decoder matching docs_acl._membership_permission_predicate."""
    if not raw_text:
        return {}
    try:
        parsed: Any = json.loads(raw_text)
    except Exception:
        return {}
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except Exception:
            return {}
    if not isinstance(parsed, dict):
        return {}
    try:
        return normalize_project_member_permissions(parsed)
    except Exception:
        return {}


def ancestor_path(node: Any, library_id: UUID):
    """Build an upward CTE, including the supplied row at depth zero."""
    chain = (
        select(
            node.id.label("node_id"),
            node.parent_id.label("parent_id"),
            literal(0).label("depth"),
        )
        .correlate(node)
        .cte(recursive=True, nesting=True)
    )
    parent = aliased(KnowledgeNode)
    return chain.union_all(
        select(parent.id, parent.parent_id, chain.c.depth + 1)
        .join_from(chain, parent, parent.id == chain.c.parent_id)
        .where(
            parent.docs_library_id == library_id,
            chain.c.depth < MANAGED_DOCS_MAX_ANCESTOR_DEPTH,
        )
    )


@dataclass(frozen=True)
class ProjectSnapshot:
    """Non-shareable grants for one authenticated PostgreSQL read transaction.

    Computing the existing JSON and Space policy once in Python from one narrow
    join keeps the heavy JSONB/regex SQL out of every parent, breadcrumb, read,
    write and existence expression while remaining strictly equivalent to
    ``docs_acl._project_permission_predicate`` and ``_space_read_predicate``.
    Only Project IDs cross this boundary. No Docs rows or user ACL data are
    cached between HTTP requests.
    """

    actor: UUID
    session: AsyncSession
    transaction: AsyncSessionTransaction
    readable: tuple[UUID, ...]
    writable: tuple[UUID, ...]
    hidden_spaces: tuple[UUID, ...]
    readable_set: frozenset[UUID] = frozenset()
    writable_set: frozenset[UUID] = frozenset()
    hidden_spaces_set: frozenset[UUID] = frozenset()

    @classmethod
    async def resolve(
        cls,
        session: AsyncSession,
        actor: UUID,
        *,
        actor_role: Any = _UNSET,
    ) -> ProjectSnapshot:
        transaction = session.get_transaction()
        if transaction is None:
            raise RuntimeError("Missing Docs read snapshot")
        if actor_role is _UNSET:
            role_row = (
                await session.execute(select(User.role).where(User.id == actor))
            ).one_or_none()
            actor_exists = role_row is not None
            role = role_row[0] if role_row is not None else None
        else:
            actor_exists = True
            role = actor_role

        # Fetch all projects (including soft-deleted ones) with their space and
        # the actor's membership in one plain column query (no ORM entities).
        rows = (
            await session.execute(
                select(
                    Project.id,
                    Project.owner_id,
                    Project.deleted_at,
                    Project.space_id,
                    Space.id,
                    Space.owner_id,
                    Space.slug,
                    cast(ProjectMember.permissions, Text),
                )
                .select_from(Project)
                .outerjoin(Space, Space.id == Project.space_id)
                .outerjoin(
                    ProjectMember,
                    and_(
                        ProjectMember.project_id == Project.id,
                        ProjectMember.user_id == actor,
                    ),
                )
            )
        ).all()

        # Preserve exact admin semantics from docs_acl:
        # - Project ACL uses lower(user.role) == "admin"
        # - Space read ACL uses exact user.role == "admin"
        is_project_admin = actor_exists and str(role or "").lower() == "admin"
        is_space_admin = actor_exists and str(role or "") == "admin"

        decoded: list[tuple[Any, ...]] = []
        member_spaces: set[UUID] = set()
        for (
            project_id,
            project_owner_id,
            deleted_at,
            space_id,
            found_space_id,
            space_owner_id,
            space_slug,
            raw_permissions,
        ) in rows:
            perms = _decode_member_permissions(raw_permissions)
            if (
                deleted_at is None
                and space_id is not None
                and (project_owner_id == actor or perms.get("read") is True)
            ):
                member_spaces.add(space_id)
            decoded.append(
                (
                    project_id,
                    project_owner_id,
                    deleted_at,
                    space_id,
                    found_space_id,
                    space_owner_id,
                    space_slug,
                    perms,
                )
            )

        readable: list[UUID] = []
        writable: list[UUID] = []
        hidden_spaces: list[UUID] = []
        for (
            project_id,
            project_owner_id,
            deleted_at,
            space_id,
            found_space_id,
            space_owner_id,
            space_slug,
            perms,
        ) in decoded:
            if space_id is None:
                space_readable = True
            elif found_space_id is None or not actor_exists:
                space_readable = False
            elif space_owner_id == actor:
                space_readable = True
            else:
                is_inbox = (space_slug or "") == f"inbox-{space_owner_id}"
                space_readable = (not is_inbox) and (
                    is_space_admin or space_id in member_spaces
                )

            if not space_readable:
                hidden_spaces.append(project_id)
                continue

            if deleted_at is None and actor_exists:
                owner_or_admin = project_owner_id == actor or is_project_admin
                if owner_or_admin or perms.get("read") is True:
                    readable.append(project_id)
                if owner_or_admin or perms.get("write") is True:
                    writable.append(project_id)

        readable_tuple = tuple(readable)
        writable_tuple = tuple(writable)
        hidden_tuple = tuple(hidden_spaces)
        return cls(
            actor,
            session,
            transaction,
            readable_tuple,
            writable_tuple,
            hidden_tuple,
            frozenset(readable_tuple),
            frozenset(writable_tuple),
            frozenset(hidden_tuple),
        )

    def valid_for(self, actor: UUID) -> bool:
        return (
            self.actor == actor
            and self.transaction.is_active
            and self.session.get_transaction() is self.transaction
        )

    def permits(self, column, permission: str):
        ids = self.writable if permission == "write" else self.readable
        return docs_id_predicate(column, ids, self.session)

    def permits_space(self, column):
        return or_(
            column.is_(None),
            ~docs_id_predicate(column, self.hidden_spaces, self.session),
        )


@dataclass(frozen=True)
class Access:
    actor: UUID
    library: UUID
    owner: UUID | None
    project: UUID | None
    snapshot: ProjectSnapshot | None = None
    owns_snapshot: bool = False
    library_type: str | None = None

    @property
    def is_verified_owner(self) -> bool:
        return (
            self.owns_snapshot
            and self.snapshot is not None
            and self.snapshot.valid_for(self.actor)
            and self.actor == self.owner
            and self.library_type == "personal"
        )

    def _nearest_grant(self, model: Any, *, write: bool):
        path = ancestor_path(model, self.library)
        nearest = (
            select(KnowledgeNodeShare.permission)
            .join_from(
                path, KnowledgeNodeShare, KnowledgeNodeShare.node_id == path.c.node_id
            )
            .where(KnowledgeNodeShare.user_id == self.actor)
            .order_by(path.c.depth)
            .limit(1)
            .scalar_subquery()
        )
        permissions = ("write",) if write else ("read", "write")
        return (
            select(
                model.id.label("node_id"),
                model.docs_library_id.label("docs_library_id"),
            )
            .correlate(model)
            .where(nearest.in_(permissions))
            .lateral()
        )

    def _direct_or_inherited_grant(
        self,
        model: Any,
        *,
        inherited_share: str | None,
        write: bool,
    ):
        """Non-recursive share check for direct children of an already-resolved parent."""
        own = (
            select(KnowledgeNodeShare.permission)
            .where(
                KnowledgeNodeShare.node_id == model.id,
                KnowledgeNodeShare.user_id == self.actor,
            )
            .correlate(model)
            .limit(1)
            .scalar_subquery()
        )
        effective = (
            func.coalesce(own, literal(inherited_share))
            if inherited_share is not None
            else own
        )
        permissions = ("write",) if write else ("read", "write")
        return (
            select(
                model.id.label("node_id"),
                model.docs_library_id.label("docs_library_id"),
            )
            .correlate(model)
            .where(effective.in_(permissions))
            .lateral()
        )

    def _owner_permitted(self, model: Any) -> ColumnElement[bool]:
        """Compact, mathematically equivalent read predicate for a verified personal owner."""
        assert self.snapshot is not None
        snap = self.snapshot
        system_key = _sql_stripped(model.system_key)
        identity_prefix = system_key.startswith("project_information:", autoescape=True)
        ordinary_key = or_(
            func.coalesce(system_key, "") == "",
            and_(
                system_key != "project_information_root",
                ~identity_prefix,
            ),
        )
        ordinary = and_(
            ordinary_key,
            or_(model.project_id.is_(None), snap.permits(model.project_id, "read")),
        )
        owner_identity = and_(
            identity_prefix,
            snap.permits_space(model.project_id),
        )
        hub = and_(
            system_key == "project_information_root",
            or_(
                and_(
                    model.project_id.is_not(None),
                    snap.permits_space(model.project_id),
                ),
                and_(
                    model.project_id.is_(None),
                    model.parent_id.is_(None),
                    or_(model.root_page_id.is_(None), model.root_page_id == model.id),
                    _sql_stripped(model.title).in_(PROJECT_HUB_TITLES),
                ),
            ),
        )
        return and_(
            model.docs_library_id == self.library,
            or_(ordinary, owner_identity, hub),
        )

    def _permitted(
        self,
        model: Any,
        *,
        write: bool,
        inherited_share: Any = _UNSET,
    ) -> ColumnElement[bool]:
        if not write and self.is_verified_owner:
            return self._owner_permitted(model)
        shares = None
        if self.actor != self.owner:
            if inherited_share is not _UNSET:
                shares = self._direct_or_inherited_grant(
                    model, inherited_share=inherited_share, write=write
                )
            else:
                shares = self._nearest_grant(model, write=write)
        return docs_readable_node_predicate(
            model,
            docs_library_id=self.library,
            user_id=self.actor,
            library_owner_id=self.owner,
            required="write" if write else "read",
            shared_nodes=shares,
            project_snapshot=self.snapshot,
        )

    def readable_predicate(
        self,
        model: Any = KnowledgeNode,
        *,
        shared_nodes: Any = None,
    ) -> ColumnElement[bool]:
        """Public read-ACL predicate for set-based queries (e.g. attachments)."""
        if self.is_verified_owner:
            return self._owner_permitted(model)
        return docs_readable_node_predicate(
            model,
            docs_library_id=self.library,
            user_id=self.actor,
            library_owner_id=self.owner,
            required="read",
            shared_nodes=shared_nodes,
            project_snapshot=self.snapshot,
        )

    def visible(
        self,
        model: Any = KnowledgeNode,
        *,
        inherited_share: Any = _UNSET,
    ) -> ColumnElement[bool]:
        conditions = [
            model.archived_at.is_(None),
            docs_node_renderable_predicate(model),
            self._permitted(model, write=False, inherited_share=inherited_share),
        ]
        if self.project is not None:
            conditions.append(model.project_id == self.project)
        return and_(*conditions)

    def writable(self, *, inherited_share: Any = _UNSET) -> ColumnElement[bool]:
        return self._permitted(
            KnowledgeNode, write=True, inherited_share=inherited_share
        )

    def can_compute_writable_in_python(self) -> bool:
        return (
            self.owns_snapshot
            and self.snapshot is not None
            and self.snapshot.valid_for(self.actor)
        )

    def is_writable_row(
        self,
        row: KnowledgeNode,
        *,
        effective_share: str | None = None,
    ) -> bool:
        """Compute write permission for an already-visible row without duplicating SQL."""
        assert self.snapshot is not None
        snap = self.snapshot
        key = str(row.system_key or "").strip()
        is_owner = self.is_verified_owner
        if key == "project_information_root":
            if not is_owner:
                return False
            if row.project_id is not None:
                return row.project_id not in snap.hidden_spaces_set
            return (
                row.parent_id is None
                and (row.root_page_id is None or row.root_page_id == row.id)
                and str(row.title or "").strip() in PROJECT_HUB_TITLES
            )
        if key.startswith("project_information:"):
            if is_owner:
                return (
                    row.project_id is None
                    or row.project_id not in snap.hidden_spaces_set
                )
            # Non-owner rows already passed canonical_identity in visible().
            return row.project_id is not None and row.project_id in snap.writable_set
        if row.project_id is not None:
            return row.project_id in snap.writable_set
        return is_owner or effective_share == "write"

    async def resolve_share_chain(
        self,
        session: AsyncSession,
        node_id: UUID,
    ) -> tuple[str | None, int]:
        """Return (nearest share permission, ancestor depth count) for ``node_id``.

        Includes archived ancestors and stops at ``MANAGED_DOCS_MAX_ANCESTOR_DEPTH``,
        matching ``ancestor_path`` and ``docs_acl.can_read_node``.
        """
        chain = (
            select(
                KnowledgeNode.id.label("node_id"),
                KnowledgeNode.parent_id.label("parent_id"),
                literal(0).label("depth"),
            )
            .where(
                KnowledgeNode.id == node_id,
                KnowledgeNode.docs_library_id == self.library,
            )
            .cte(recursive=True)
        )
        parent = aliased(KnowledgeNode)
        chain = chain.union_all(
            select(parent.id, parent.parent_id, chain.c.depth + 1)
            .join_from(chain, parent, parent.id == chain.c.parent_id)
            .where(
                parent.docs_library_id == self.library,
                chain.c.depth < MANAGED_DOCS_MAX_ANCESTOR_DEPTH,
            )
        )
        rows = (
            await session.execute(
                select(
                    chain.c.depth,
                    KnowledgeNodeShare.permission,
                )
                .select_from(chain)
                .outerjoin(
                    KnowledgeNodeShare,
                    and_(
                        KnowledgeNodeShare.node_id == chain.c.node_id,
                        KnowledgeNodeShare.user_id == self.actor,
                    ),
                )
                .order_by(chain.c.depth)
            )
        ).all()
        nearest: str | None = None
        max_depth = 0
        for depth, permission in rows:
            if depth > max_depth:
                max_depth = depth
            if nearest is None and permission is not None:
                nearest = str(permission)
        return nearest, max_depth

    def grandchild_share_grant(
        self,
        child_model: Any,
        *,
        child_shares: dict[UUID, str | None],
    ):
        """Non-recursive share check for grandchildren of already-resolved page rows."""
        own = (
            select(KnowledgeNodeShare.permission)
            .where(
                KnowledgeNodeShare.node_id == child_model.id,
                KnowledgeNodeShare.user_id == self.actor,
            )
            .correlate(child_model)
            .limit(1)
            .scalar_subquery()
        )
        inherited_cases = [
            (child_model.parent_id == parent_id, literal(perm))
            for parent_id, perm in child_shares.items()
            if perm is not None
        ]
        if inherited_cases:
            inherited = case(*inherited_cases, else_=literal(None))
            effective = func.coalesce(own, inherited)
        else:
            effective = own
        return (
            select(
                child_model.id.label("node_id"),
                child_model.docs_library_id.label("docs_library_id"),
            )
            .correlate(child_model)
            .where(effective.in_(("read", "write")))
            .lateral()
        )
