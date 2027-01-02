"""Docs 同期・書き込みの単一実装。

`sync_routes.py`（/api/sync/pull・push）と `docs_routes.py`（/api/docs/*）の両方から
import される。書き込みはすべて ``apply_docs_operation`` を通り、派生更新は
``DocsGraphService`` に集約される（不変条件 ``engineering/docs_editing_invariants.md``）。
"""

from __future__ import annotations

from ..services.project_docs_labels import PROJECT_HUB_TITLE, PROJECT_HUB_TITLES

import base64
import binascii
import hashlib
import json
import logging
import math
import re
from time import perf_counter
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import String, and_, case, cast, false, func, literal, or_, select, text, union
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ..memory.models import (
    KnowledgeEdge,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodePlacement,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    KnowledgeSupertagField,
    DocsLibrary,
    Project,
    ProjectMember,
)
from ..memory.project_repository import ProjectRepository
from ..services.docs_graph_service import (
    TASK_FIELD_TO_TASK_UPDATE,
    DocsGraphService,
    FilmWarehouseTagError,
    is_explicit_blank_paragraph,
)
from ..services.docs_workspace import DOCS_LIBRARY_NAME
from ..services.task_management_service import TaskManagementError
from ..services.docs_acl import (
    batch_sync_node_access,
    docs_readable_node_predicate,
    docs_node_renderable_predicate,
    can_read_node,
    can_write_node,
    library_can_read,
    library_can_write,
)
from ..services.project_information_docs import is_default_inbox_project
from ..services.docs_library_compat import (
    read_docs_library_id,
    with_legacy_docs_library_aliases,
)
from ..utils.uuid_utils import parse_uuid

logger = logging.getLogger(__name__)

# pull 上限（sync_routes.SYNC_PULL_LIMITS からも参照）。
DOCS_PULL_LIMITS = {
    "knowledge_nodes": 1000,
    "knowledge_supertags": 5000,
    "knowledge_node_supertags": 10000,
    "knowledge_supertag_fields": 5000,
    "knowledge_fields": 5000,
    "knowledge_field_values": 10000,
    "knowledge_node_placements": 5000,
    "knowledge_edges": 5000,
}

DOCS_SYNC_TABLES = tuple(DOCS_PULL_LIMITS.keys())

# Web `normalizeDocsNodeType` と一致させる（page/block/object → node）。
_VALID_NODE_TYPES = {"node", "search", "day", "system"}

# ``body_json`` is a metadata envelope.  A user-visible multiline block is a
# first-class editable node whose payload uses this small, explicit shape.
# The old verbatim keys are intentionally rejected at every write boundary;
# existing rows are still serialized unchanged so the migration can read them.
_EDITABLE_DOC_BLOCK_TYPES = frozenset({"markdown", "code"})
_LEGACY_IMMUTABLE_BODY_KEYS = frozenset({"verbatim_blocks", "verbatim_content"})


# ---------------------------------------------------------------------------
# 共通ユーティリティ
# ---------------------------------------------------------------------------


def _iso(value: Optional[datetime | date]) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _docs_digest(items: list[str]) -> str:
    """権威セットのダイジェスト。項目文字列を sorted → "\\n".join → sha256 hex。

    空集合は空文字列（= sha256("")）を返す。モバイルが同じ規則で自分の SQLite
    キャッシュからダイジェストを計算し、pull 要求に添えて送ることで、サーバは
    「一致＝定常状態」を検出して権威セット全量の返却を省ける。
    """
    joined = "\n".join(sorted(items))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _docs_digest_joined(joined: Optional[str]) -> str:
    """Hash SQL-ordered digest material with the existing v2 wire algorithm."""

    return hashlib.sha256((joined or "").encode("utf-8")).hexdigest()


def _pg_docs_digest_material(signature: Any) -> Any:
    """Build the same sorted/newline-joined material as ``_docs_digest``.

    UTF-8 byte ordering under PostgreSQL's C collation matches Python's
    lexicographic ordering for the valid UTF-8 strings used by Docs digests.
    Keeping the final SHA-256 in Python preserves the existing digest contract.
    """

    return func.string_agg(
        signature,
        aggregate_order_by(literal("\n"), signature.collate("C")),
    )


def _pg_docs_datetime_iso(value: Any) -> Any:
    """Match ``datetime.isoformat()`` without materializing timestamp rows."""

    formatted = func.to_char(value, 'YYYY-MM-DD"T"HH24:MI:SS.US')
    return func.coalesce(
        func.regexp_replace(formatted, r"\.0+$", ""),
        literal("none"),
    )


def _pg_docs_float_repr(value: Any) -> Any:
    """Match Python ``repr(float)`` for PostgreSQL float columns."""

    raw = cast(value, String)
    special = case(
        (value.is_(None), literal("None")),
        (raw == "NaN", literal("nan")),
        (raw == "Infinity", literal("inf")),
        (raw == "-Infinity", literal("-inf")),
        else_=raw,
    )
    return case(
        (
            and_(raw.not_in(("NaN", "Infinity", "-Infinity")),
                 ~raw.like("%.%"), ~func.lower(raw).like("%e%")),
            raw + literal(".0"),
        ),
        else_=special,
    )


def _effective_force_full(
    force_full: bool,
    client_digest: Optional[str],
    current_digest: str,
    *,
    user_id: UUID | None,
) -> bool:
    """Force a complete visible-set fetch when the client's digest changed.

    A Docs ACL grant/revoke can change the visible rows without touching their
    ``updated_at`` values.  Applying a ``since`` predicate after such a digest
    mismatch would omit newly visible historical rows, leaving the client with
    a saved digest that it never reconciled.  This safety bypass is only
    enabled for authenticated/ACL-aware pulls; direct legacy callers without
    ``user_id`` retain their historical since-only behavior.  A missing digest
    is the legacy incremental path; an explicitly mismatched digest must
    rebuild an authenticated scope.
    """

    return force_full or (
        user_id is not None
        and client_digest is not None
        and client_digest != current_digest
    )


DOCS_NODE_DELTA_OVERLAP = timedelta(minutes=5)


def _docs_delta_since(since: datetime) -> datetime:
    """Return a replay-safe lower bound for a Docs node delta.

    Mobile persists a wall-clock watermark after a successful pull.  A small
    overlap covers clock precision/transaction ordering differences between
    the client and PostgreSQL.  Upserts are idempotent, so replaying this
    bounded window is safe and prevents a commit which landed just after the
    previous request from being skipped.
    """

    return since - DOCS_NODE_DELTA_OVERLAP


def _session_dialect_name(session: AsyncSession) -> str | None:
    """Return the bound dialect without making a connection or leaking config."""

    try:
        return str(session.get_bind().dialect.name).lower()
    except Exception:  # noqa: BLE001 - lightweight test doubles are unbound
        return None


async def _read_docs_digest(
    session: AsyncSession,
    statement: Any,
    signature_for,
    encode,
) -> tuple[str, int, list[Any] | None]:
    """Read a table digest without returning every row to Python on PostgreSQL."""

    if _session_dialect_name(session) == "postgresql":
        source = statement.subquery()
        signature = signature_for(source.c)
        row = (
            await session.execute(
                select(
                    func.count().label("row_count"),
                    _pg_docs_digest_material(signature).label("digest_material"),
                ).select_from(source)
            )
        ).one()
        return (
            _docs_digest_joined(row.digest_material),
            int(row.row_count or 0),
            None,
        )
    rows = (await session.execute(statement)).all()
    return _docs_digest([encode(row) for row in rows]), len(rows), rows


def _aggregate_digest_value(value: Any) -> str:
    """Normalize a PostgreSQL aggregate value into the opaque digest input."""

    if value is None:
        return "none"
    return str(value)


def _knowledge_nodes_aggregate_statement(
    docs_library_id: UUID,
    project_access: Any,
    root_rank: Any,
    *,
    group_by_project: bool = False,
):
    """Build the one-row PostgreSQL fingerprint query for visible Docs nodes.

    ``hashtextextended`` is PostgreSQL's native text hash and keeps the large
    node set in the database.  Two independently seeded sums plus count and
    min/max bounds make ordinary additions, updates, moves and deletes alter
    the opaque token without transferring 150k ORM rows to Python.  The
    aggregate is a change detector, not an authorization primitive: the
    authoritative ACL revision is still checked by ``sync_routes``.
    """

    content_text = func.concat_ws(
        ":",
        KnowledgeNode.id,
        KnowledgeNode.updated_at,
        KnowledgeNode.is_explicit_blank,
    )
    shape_text = func.concat_ws(
        ":",
        KnowledgeNode.id,
        KnowledgeNode.parent_id,
        KnowledgeNode.root_page_id,
        KnowledgeNode.project_id,
        KnowledgeNode.created_by,
        KnowledgeNode.archived_at,
        root_rank,
    )
    aggregate_columns = (
        func.count(KnowledgeNode.id).label("node_count"),
        # PostgreSQL has no min/max aggregate for UUID; cast to its canonical
        # textual representation so additions/deletions still shift bounds.
        func.min(cast(KnowledgeNode.id, String)).label("min_id"),
        func.max(cast(KnowledgeNode.id, String)).label("max_id"),
        func.min(KnowledgeNode.updated_at).label("min_updated_at"),
        func.max(KnowledgeNode.updated_at).label("max_updated_at"),
        func.sum(func.hashtextextended(content_text, 0)).label("content_hash_a"),
        func.sum(func.hashtextextended(content_text, 1)).label("content_hash_b"),
        func.sum(func.hashtextextended(shape_text, 0)).label("shape_hash_a"),
        func.sum(func.hashtextextended(shape_text, 1)).label("shape_hash_b"),
    )
    if group_by_project:
        return select(
            KnowledgeNode.project_id.label("scope_project_id"),
            *aggregate_columns,
        ).where(
            KnowledgeNode.docs_library_id == docs_library_id,
            project_access,
        ).group_by(KnowledgeNode.project_id)
    return select(*aggregate_columns).where(
        KnowledgeNode.docs_library_id == docs_library_id,
        project_access,
    )


def _knowledge_nodes_aggregate_digests(row: Any) -> tuple[str, str, int]:
    """Convert the aggregate row into stable content/shape tokens."""

    values = {
        key: getattr(row, key, None)
        for key in (
            "node_count",
            "min_id",
            "max_id",
            "min_updated_at",
            "max_updated_at",
            "content_hash_a",
            "content_hash_b",
            "shape_hash_a",
            "shape_hash_b",
        )
    }
    # SQLAlchemy Row supports attribute access.  Keep tuple-style support for
    # narrow in-process doubles used by protocol tests.
    if values["node_count"] is None and isinstance(row, (tuple, list)):
        keys = list(values)
        values = dict(zip(keys, row, strict=False))
    count = int(values["node_count"] or 0)
    content = _docs_digest(
        [
            "knowledge_nodes:aggregate:v1",
            *(_aggregate_digest_value(values[key]) for key in (
                "node_count",
                "min_id",
                "max_id",
                "min_updated_at",
                "max_updated_at",
                "content_hash_a",
                "content_hash_b",
            )),
        ]
    )
    shape = _docs_digest(
        [
            "knowledge_nodes:shape-aggregate:v1",
            *(_aggregate_digest_value(values[key]) for key in (
                "node_count",
                "min_id",
                "max_id",
                "shape_hash_a",
                "shape_hash_b",
            )),
        ]
    )
    return content, shape, count


async def pull_docs_project_scope_digests(
    session: AsyncSession,
    *,
    docs_library_id: UUID,
    project_ids: list[UUID],
    user_id: UUID,
    library_owner_id: UUID | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, dict[str, str]]:
    """Calculate all project-scope Docs table digests in a fixed query set.

    This is used only by an opted-in root pull.  Project rows are grouped by
    their canonical project discriminator so a user with many projects does
    not repeat each table digest query once per scope.  The material encoding
    below mirrors ``pull_docs_table`` so the returned tokens can be compared
    directly with each v2 scope's saved authoritative digests.
    """
    scope_ids = sorted(set(project_ids), key=str)
    if not scope_ids:
        return {}
    project_access = docs_readable_node_predicate(
        KnowledgeNode,
        docs_library_id=docs_library_id,
        user_id=user_id,
        library_owner_id=library_owner_id,
    )
    project_access = and_(
        project_access,
        KnowledgeNode.project_id.in_(scope_ids),
        docs_node_renderable_predicate(KnowledgeNode),
    )
    visible_node_ids = select(KnowledgeNode.id).where(
        KnowledgeNode.docs_library_id == docs_library_id,
        project_access,
    )
    visible_tag_ids = select(KnowledgeNodeSupertag.supertag_id).where(
        KnowledgeNodeSupertag.node_id.in_(visible_node_ids)
    )
    visible_field_ids = select(KnowledgeFieldValue.field_id).where(
        KnowledgeFieldValue.node_id.in_(visible_node_ids)
    )
    materials: dict[str, dict[str, list[str]]] = {
        str(project_id): {} for project_id in scope_ids
    }
    aggregated_digests: dict[str, dict[str, str]] = {}

    async def digest_project_rows(table: str, statement: Any, signature_for) -> bool:
        if _session_dialect_name(session) != "postgresql":
            return False
        started_at = perf_counter()
        source = statement.subquery()
        signature = signature_for(source.c)
        result = await session.execute(
            select(
                source.c.scope_project_id.label("scope_project_id"),
                func.count().label("row_count"),
                _pg_docs_digest_material(signature).label("digest_material"),
            )
            .select_from(source)
            .group_by(source.c.scope_project_id)
        )
        rows = result.all()
        row_count = 0
        for row in rows:
            project_key = str(row.scope_project_id)
            aggregated_digests.setdefault(project_key, {})[table] = (
                _docs_digest_joined(row.digest_material)
            )
            row_count += int(row.row_count or 0)
        if diagnostics is not None:
            diagnostics.setdefault("tables", {})[table] = {
                "elapsed_ms": round((perf_counter() - started_at) * 1000, 1),
                "rows": row_count,
                "scopes": len(rows),
                "sql_aggregated": True,
            }
        return True

    def add_rows(table: str, rows: list[Any], encode) -> None:
        for row in rows:
            project_key = str(row[0])
            bucket = materials.get(project_key)
            if bucket is not None:
                bucket.setdefault(table, []).append(encode(row[1:]))

    mobile_node_type = or_(
        KnowledgeNode.node_type.is_(None),
        KnowledgeNode.node_type.notin_(("search", "day", "system")),
    )
    visible_root = and_(
        KnowledgeNode.parent_id.is_(None),
        KnowledgeNode.archived_at.is_(None),
        mobile_node_type,
    )
    root_rank = case(
        (visible_root, 0),
        (KnowledgeNode.parent_id.is_(None), 1),
        else_=2,
    )
    node_digest_started_at = perf_counter()
    node_rows = (
        await session.execute(
            _knowledge_nodes_aggregate_statement(
                docs_library_id,
                project_access,
                root_rank,
                group_by_project=True,
            )
        )
    ).all()
    node_digests: dict[str, str] = {}
    for row in node_rows:
        project_key = str(row.scope_project_id)
        node_digests[project_key] = _knowledge_nodes_aggregate_digests(row)[0]
    if diagnostics is not None:
        diagnostics.setdefault("tables", {})["knowledge_nodes"] = {
            "elapsed_ms": round((perf_counter() - node_digest_started_at) * 1000, 1),
            "rows": sum(int(row.node_count or 0) for row in node_rows),
            "scopes": len(node_rows),
            "sql_aggregated": True,
        }
    empty_node_digest = _knowledge_nodes_aggregate_digests(SimpleNamespace(
        node_count=0,
        min_id=None,
        max_id=None,
        min_updated_at=None,
        max_updated_at=None,
        content_hash_a=None,
        content_hash_b=None,
        shape_hash_a=None,
        shape_hash_b=None,
    ))[0]
    for project_key, bucket in materials.items():
        bucket["knowledge_nodes"] = [node_digests.get(project_key, empty_node_digest)]

    tag_node = aliased(KnowledgeNode)
    tag_stmt = (
        select(
            tag_node.project_id.label("scope_project_id"),
            KnowledgeSupertag.id.label("supertag_id"),
            KnowledgeSupertag.updated_at.label("updated_at"),
        )
        .select_from(KnowledgeSupertag)
        .join(
            KnowledgeNodeSupertag,
            KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id,
        )
        .join(tag_node, tag_node.id == KnowledgeNodeSupertag.node_id)
        .where(
            KnowledgeSupertag.docs_library_id == docs_library_id,
            tag_node.id.in_(visible_node_ids),
        )
        .distinct()
    )
    if not await digest_project_rows(
        "knowledge_supertags",
        tag_stmt,
        lambda c: cast(c.supertag_id, String) + literal(":")
        + _pg_docs_datetime_iso(c.updated_at),
    ):
        tag_rows = (await session.execute(tag_stmt)).all()
        add_rows(
            "knowledge_supertags",
            tag_rows,
            lambda row: f"{row[0]}:{_digest_dt(row[1])}",
        )

    tag_field_node = aliased(KnowledgeNode)
    field_value_node = aliased(KnowledgeNode)
    field_from_tags = (
        select(
            tag_field_node.project_id.label("scope_project_id"),
            KnowledgeField.id.label("field_id"),
            KnowledgeField.updated_at.label("updated_at"),
        )
        .select_from(KnowledgeField)
        .join(
            KnowledgeNodeSupertag,
            KnowledgeNodeSupertag.supertag_id == KnowledgeField.supertag_id,
        )
        .join(tag_field_node, tag_field_node.id == KnowledgeNodeSupertag.node_id)
        .where(
            KnowledgeField.docs_library_id == docs_library_id,
            tag_field_node.id.in_(visible_node_ids),
            KnowledgeField.supertag_id.in_(visible_tag_ids),
        )
    )
    field_from_values = (
        select(
            field_value_node.project_id.label("scope_project_id"),
            KnowledgeField.id.label("field_id"),
            KnowledgeField.updated_at.label("updated_at"),
        )
        .select_from(KnowledgeField)
        .join(
            KnowledgeFieldValue,
            KnowledgeFieldValue.field_id == KnowledgeField.id,
        )
        .join(field_value_node, field_value_node.id == KnowledgeFieldValue.node_id)
        .where(
            KnowledgeField.docs_library_id == docs_library_id,
            field_value_node.id.in_(visible_node_ids),
            KnowledgeField.id.in_(visible_field_ids),
        )
    )
    fields_stmt = union(field_from_tags, field_from_values)
    if not await digest_project_rows(
        "knowledge_fields",
        fields_stmt,
        lambda c: cast(c.field_id, String) + literal(":")
        + _pg_docs_datetime_iso(c.updated_at),
    ):
        field_rows = (await session.execute(fields_stmt)).all()
        add_rows(
            "knowledge_fields",
            field_rows,
            lambda row: f"{row[0]}:{_digest_dt(row[1])}",
        )

    value_node = aliased(KnowledgeNode)
    value_target_node = aliased(KnowledgeNode)
    values_stmt = (
            select(
                value_node.project_id.label("scope_project_id"),
                KnowledgeFieldValue.node_id.label("node_id"),
                KnowledgeFieldValue.field_id.label("field_id"),
                KnowledgeFieldValue.updated_at.label("updated_at"),
            )
            .select_from(KnowledgeFieldValue)
            .join(value_node, value_node.id == KnowledgeFieldValue.node_id)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .outerjoin(value_target_node, value_target_node.id == KnowledgeFieldValue.target_node_id)
            .where(
                value_node.id.in_(visible_node_ids),
                KnowledgeField.docs_library_id == docs_library_id,
                or_(
                    KnowledgeFieldValue.target_node_id.is_(None),
                    and_(
                        value_target_node.id.in_(visible_node_ids),
                        value_target_node.project_id == value_node.project_id,
                    ),
                ),
            )
        )
    if not await digest_project_rows(
        "knowledge_field_values",
        values_stmt,
        lambda c: cast(c.node_id, String) + literal(":")
        + cast(c.field_id, String) + literal(":")
        + _pg_docs_datetime_iso(c.updated_at),
    ):
        value_rows = (await session.execute(values_stmt)).all()
        add_rows(
            "knowledge_field_values",
            value_rows,
            lambda row: f"{row[0]}:{row[1]}:{_digest_dt(row[2])}",
        )

    relation_node = aliased(KnowledgeNode)
    node_supertag_stmt = (
        select(
            relation_node.project_id.label("scope_project_id"),
            KnowledgeNodeSupertag.node_id.label("node_id"),
            KnowledgeNodeSupertag.supertag_id.label("supertag_id"),
            KnowledgeNodeSupertag.updated_at.label("updated_at"),
        )
        .select_from(KnowledgeNodeSupertag)
        .join(relation_node, relation_node.id == KnowledgeNodeSupertag.node_id)
        .join(
            KnowledgeSupertag,
            KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
        )
        .where(
            relation_node.id.in_(visible_node_ids),
            KnowledgeSupertag.docs_library_id == docs_library_id,
            KnowledgeNodeSupertag.supertag_id.in_(visible_tag_ids),
        )
        .distinct()
    )
    if not await digest_project_rows(
        "knowledge_node_supertags",
        node_supertag_stmt,
        lambda c: cast(c.node_id, String) + literal(":")
        + cast(c.supertag_id, String) + literal(":")
        + _pg_docs_datetime_iso(c.updated_at),
    ):
        node_supertag_rows = (await session.execute(node_supertag_stmt)).all()
        add_rows(
            "knowledge_node_supertags",
            node_supertag_rows,
            lambda row: f"{row[0]}:{row[1]}:{_digest_dt(row[2])}",
        )

    supertag_field_node = aliased(KnowledgeNode)
    supertag_field_stmt = (
        select(
            supertag_field_node.project_id.label("scope_project_id"),
            KnowledgeSupertagField.supertag_id.label("supertag_id"),
            KnowledgeSupertagField.field_id.label("field_id"),
            KnowledgeSupertagField.sort_order.label("sort_order"),
            KnowledgeSupertagField.required.label("required"),
            KnowledgeSupertagField.show_in_template.label("show_in_template"),
            KnowledgeSupertagField.optional.label("optional"),
        )
        .select_from(KnowledgeSupertagField)
        .join(
            KnowledgeSupertag,
            KnowledgeSupertag.id == KnowledgeSupertagField.supertag_id,
        )
        .join(KnowledgeField, KnowledgeField.id == KnowledgeSupertagField.field_id)
        .join(
            KnowledgeNodeSupertag,
            KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id,
        )
        .join(supertag_field_node, supertag_field_node.id == KnowledgeNodeSupertag.node_id)
        .where(
            KnowledgeSupertag.docs_library_id == docs_library_id,
            KnowledgeField.docs_library_id == docs_library_id,
            supertag_field_node.id.in_(visible_node_ids),
            KnowledgeSupertagField.supertag_id.in_(visible_tag_ids),
        )
        .distinct()
    )
    if not await digest_project_rows(
        "knowledge_supertag_fields",
        supertag_field_stmt,
        lambda c: cast(c.supertag_id, String) + literal(":")
        + cast(c.field_id, String) + literal(":")
        + _pg_docs_float_repr(c.sort_order) + literal(":")
        + case((c.required.is_(True), literal("1")), else_=literal("0"))
        + literal(":")
        + case((c.show_in_template.is_(True), literal("1")), else_=literal("0"))
        + literal(":")
        + case((c.optional.is_(True), literal("1")), else_=literal("0")),
    ):
        supertag_field_rows = (await session.execute(supertag_field_stmt)).all()
        add_rows(
            "knowledge_supertag_fields",
            supertag_field_rows,
            lambda row: (
                f"{row[0]}:{row[1]}:{row[2]!r}:{int(row[3])}:"
                f"{int(row[4])}:{int(row[5])}"
            ),
        )

    placement_node = aliased(KnowledgeNode)
    placement_parent = aliased(KnowledgeNode)
    placement_stmt = (
        select(
            placement_node.project_id.label("scope_project_id"),
            KnowledgeNodePlacement.id.label("placement_id"),
            KnowledgeNodePlacement.node_id.label("node_id"),
            KnowledgeNodePlacement.parent_node_id.label("parent_node_id"),
            KnowledgeNodePlacement.sort_order.label("sort_order"),
            KnowledgeNodePlacement.collapsed.label("collapsed"),
        )
        .select_from(KnowledgeNodePlacement)
        .join(placement_node, placement_node.id == KnowledgeNodePlacement.node_id)
        .join(placement_parent, placement_parent.id == KnowledgeNodePlacement.parent_node_id)
        .where(
            placement_node.id.in_(visible_node_ids),
            placement_parent.id.in_(visible_node_ids),
            placement_node.project_id == placement_parent.project_id,
        )
    )
    if not await digest_project_rows(
        "knowledge_node_placements",
        placement_stmt,
        lambda c: cast(c.placement_id, String) + literal(":")
        + cast(c.node_id, String) + literal(":")
        + literal("UUID('") + cast(c.parent_node_id, String) + literal("'):")
        + cast(func.trunc(c.sort_order), String),
    ):
        placement_rows = (await session.execute(placement_stmt)).all()
        add_rows(
            "knowledge_node_placements",
            placement_rows,
            lambda row: f"{row[0]}:{row[1]}:{row[2]}:{row[3]!r}:{int(row[4])}",
        )

    edge_source = aliased(KnowledgeNode)
    edge_target = aliased(KnowledgeNode)
    edge_stmt = (
        select(
            edge_source.project_id.label("scope_project_id"),
            KnowledgeEdge.id.label("edge_id"),
            KnowledgeEdge.source_node_id.label("source_node_id"),
            KnowledgeEdge.target_node_id.label("target_node_id"),
            KnowledgeEdge.relation_type.label("relation_type"),
            KnowledgeEdge.confidence.label("confidence"),
        )
        .select_from(KnowledgeEdge)
        .join(edge_source, edge_source.id == KnowledgeEdge.source_node_id)
        .join(edge_target, edge_target.id == KnowledgeEdge.target_node_id)
        .where(
            edge_source.id.in_(visible_node_ids),
            edge_target.id.in_(visible_node_ids),
            edge_source.project_id == edge_target.project_id,
        )
    )
    if not await digest_project_rows(
        "knowledge_edges",
        edge_stmt,
        lambda c: cast(c.edge_id, String) + literal(":")
        + cast(c.source_node_id, String) + literal(":")
        + cast(c.target_node_id, String) + literal(":")
        + func.coalesce(c.relation_type, literal("None")) + literal(":")
        + _pg_docs_float_repr(c.confidence),
    ):
        edge_rows = (await session.execute(edge_stmt)).all()
        add_rows(
            "knowledge_edges",
            edge_rows,
            lambda row: f"{row[0]}:{row[1]}:{row[2]}:{row[3]}:{row[4]!r}",
        )

    return {
        project_id: {
            table: node_digests.get(project_id, empty_node_digest)
            if table == "knowledge_nodes"
            else aggregated_digests[project_id][table]
            if table in aggregated_digests.get(project_id, {})
            else _docs_digest(values.get(table, []))
            for table in DOCS_PULL_LIMITS
        }
        for project_id, values in materials.items()
    }


def _docs_fast_digest_token(
    table: str,
    row_count: int,
    min_key: str | None,
    max_key: str | None,
    hash_a: Any,
    hash_b: Any,
) -> str:
    """Stable O(1)-size receipt for the row set described by one table query."""

    return _docs_digest(
        [
            f"docs-row-set:v1:{table}",
            str(row_count),
            min_key or "none",
            max_key or "none",
            _aggregate_digest_value(hash_a if hash_a is not None else 0),
            _aggregate_digest_value(hash_b if hash_b is not None else 0),
        ]
    )


async def pull_docs_scope_fast_digests(
    session: AsyncSession,
    *,
    user_id: UUID,
    scope_groups: list[tuple[UUID, UUID | None, list[UUID], bool]],
) -> dict[tuple[str, str | None], dict[str, dict[str, Any]]]:
    """Return compact row-set receipts for root/project Docs scopes in one SQL.

    A group is ``(library_id, library_owner_id, project_ids, include_personal)``.
    All visible node slices are materialized once and the eight table receipts
    are unioned into one PostgreSQL statement. The existing exact SHA digests
    remain the fallback used by clients which do not opt into these receipts.
    """

    from sqlalchemy import union_all

    scope_results: dict[tuple[str, str | None], dict[str, dict[str, Any]]] = {}
    visible_node_selects = []
    for group_index, (library_id, library_owner_id, project_ids, include_personal) in enumerate(scope_groups):
        scope_node = aliased(KnowledgeNode, name=f"docs_fast_scope_node_{group_index}")
        normalized_ids = sorted(set(project_ids), key=str)
        selected_projects: list[Any] = []
        if include_personal:
            selected_projects.append(scope_node.project_id.is_(None))
        if normalized_ids:
            selected_projects.append(scope_node.project_id.in_(normalized_ids))
        if not selected_projects:
            continue
        project_scope = (
            selected_projects[0]
            if len(selected_projects) == 1
            else or_(*selected_projects)
        )
        visible_access = and_(
            docs_readable_node_predicate(
                scope_node,
                docs_library_id=library_id,
                user_id=user_id,
                library_owner_id=library_owner_id,
            ),
            project_scope,
            docs_node_renderable_predicate(scope_node),
        )
        visible_node_selects.append(
            select(
                literal(
                    library_id,
                    type_=KnowledgeNode.docs_library_id.type,
                ).label("scope_library_id"),
                scope_node.project_id.label("scope_project_id"),
                scope_node.id.label("node_id"),
            ).where(
                scope_node.docs_library_id == library_id,
                visible_access,
            )
        )
        if include_personal:
            scope_results[(str(library_id), None)] = {}
        for project_id in normalized_ids:
            scope_results[(str(library_id), str(project_id))] = {}
    if not visible_node_selects:
        return scope_results

    empty_digest = {
        table: {
            "digest": _docs_fast_digest_token(table, 0, None, None, 0, 0),
            "count": 0,
        }
        for table in DOCS_PULL_LIMITS
    }
    for scope in scope_results.values():
        scope.update({table: dict(value) for table, value in empty_digest.items()})

    visible_nodes = union_all(*visible_node_selects).cte("docs_fast_visible_nodes")
    visible_tags = (
        select(
            visible_nodes.c.scope_library_id,
            visible_nodes.c.scope_project_id,
            KnowledgeNodeSupertag.supertag_id.label("supertag_id"),
        )
        .select_from(visible_nodes)
        .join(
            KnowledgeNodeSupertag,
            KnowledgeNodeSupertag.node_id == visible_nodes.c.node_id,
        )
        .join(
            KnowledgeSupertag,
            and_(
                KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
                KnowledgeSupertag.docs_library_id == visible_nodes.c.scope_library_id,
            ),
        )
        .distinct()
        .cte("docs_fast_visible_tags")
    )
    fields_from_tags = (
        select(
            visible_tags.c.scope_library_id,
            visible_tags.c.scope_project_id,
            KnowledgeField.id.label("field_id"),
        )
        .select_from(visible_tags)
        .join(KnowledgeField, KnowledgeField.supertag_id == visible_tags.c.supertag_id)
        .where(KnowledgeField.docs_library_id == visible_tags.c.scope_library_id)
    )
    fields_from_values = (
        select(
            visible_nodes.c.scope_library_id,
            visible_nodes.c.scope_project_id,
            KnowledgeFieldValue.field_id.label("field_id"),
        )
        .select_from(visible_nodes)
        .join(KnowledgeFieldValue, KnowledgeFieldValue.node_id == visible_nodes.c.node_id)
        .join(
            KnowledgeField,
            and_(
                KnowledgeField.id == KnowledgeFieldValue.field_id,
                KnowledgeField.docs_library_id == visible_nodes.c.scope_library_id,
            ),
        )
    )
    visible_fields = union(fields_from_tags, fields_from_values).cte(
        "docs_fast_visible_fields"
    )

    node_rows = (
        select(
            visible_nodes.c.scope_library_id,
            visible_nodes.c.scope_project_id,
            KnowledgeNode.id.label("entity_id"),
            KnowledgeNode.updated_at.label("updated_at"),
            KnowledgeNode.is_explicit_blank.label("is_explicit_blank"),
            KnowledgeNode.parent_id.label("parent_id"),
            KnowledgeNode.root_page_id.label("root_page_id"),
            KnowledgeNode.project_id.label("project_id"),
            KnowledgeNode.created_by.label("created_by"),
            KnowledgeNode.archived_at.label("archived_at"),
            case(
                (
                    and_(
                        KnowledgeNode.parent_id.is_(None),
                        KnowledgeNode.archived_at.is_(None),
                        or_(
                            KnowledgeNode.node_type.is_(None),
                            KnowledgeNode.node_type.notin_(("search", "day", "system")),
                        ),
                    ),
                    0,
                ),
                (KnowledgeNode.parent_id.is_(None), 1),
                else_=2,
            ).label("pull_rank"),
        )
        .select_from(visible_nodes)
        .join(
            KnowledgeNode,
            and_(
                KnowledgeNode.id == visible_nodes.c.node_id,
                KnowledgeNode.docs_library_id == visible_nodes.c.scope_library_id,
            ),
        )
    )
    tag_rows = (
        select(
            visible_tags.c.scope_library_id,
            visible_tags.c.scope_project_id,
            KnowledgeSupertag.id.label("entity_id"),
            KnowledgeSupertag.updated_at.label("updated_at"),
        )
        .select_from(visible_tags)
        .join(KnowledgeSupertag, KnowledgeSupertag.id == visible_tags.c.supertag_id)
    )
    field_rows = (
        select(
            visible_fields.c.scope_library_id,
            visible_fields.c.scope_project_id,
            KnowledgeField.id.label("entity_id"),
            KnowledgeField.updated_at.label("updated_at"),
        )
        .select_from(visible_fields)
        .join(KnowledgeField, KnowledgeField.id == visible_fields.c.field_id)
    )
    value_source_node = visible_nodes.alias("docs_fast_value_source")
    value_target_node = visible_nodes.alias("docs_fast_value_target")
    field_value_rows = (
        select(
            value_source_node.c.scope_library_id,
            value_source_node.c.scope_project_id,
            KnowledgeFieldValue.node_id.label("node_id"),
            KnowledgeFieldValue.field_id.label("field_id"),
            KnowledgeFieldValue.updated_at.label("updated_at"),
        )
        .select_from(value_source_node)
        .join(KnowledgeFieldValue, KnowledgeFieldValue.node_id == value_source_node.c.node_id)
        .join(
            KnowledgeField,
            and_(
                KnowledgeField.id == KnowledgeFieldValue.field_id,
                KnowledgeField.docs_library_id == value_source_node.c.scope_library_id,
            ),
        )
        .outerjoin(
            value_target_node,
            and_(
                KnowledgeFieldValue.target_node_id
                == value_target_node.c.node_id,
                value_source_node.c.scope_library_id
                == value_target_node.c.scope_library_id,
                value_source_node.c.scope_project_id.is_not_distinct_from(
                    value_target_node.c.scope_project_id
                ),
            ),
        )
        .where(
            KnowledgeFieldValue.target_node_id.is_(None)
            | value_target_node.c.node_id.is_not(None)
        )
    )
    node_supertag_rows = (
        select(
            visible_nodes.c.scope_library_id,
            visible_nodes.c.scope_project_id,
            KnowledgeNodeSupertag.node_id.label("node_id"),
            KnowledgeNodeSupertag.supertag_id.label("supertag_id"),
            KnowledgeNodeSupertag.updated_at.label("updated_at"),
        )
        .select_from(visible_nodes)
        .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == visible_nodes.c.node_id)
        .join(
            KnowledgeSupertag,
            and_(
                KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
                KnowledgeSupertag.docs_library_id == visible_nodes.c.scope_library_id,
            ),
        )
    )
    supertag_field_rows = (
        select(
            visible_tags.c.scope_library_id,
            visible_tags.c.scope_project_id,
            KnowledgeSupertagField.supertag_id.label("supertag_id"),
            KnowledgeSupertagField.field_id.label("field_id"),
            KnowledgeSupertagField.sort_order.label("sort_order"),
            KnowledgeSupertagField.required.label("required"),
            KnowledgeSupertagField.show_in_template.label("show_in_template"),
            KnowledgeSupertagField.optional.label("optional"),
        )
        .select_from(visible_tags)
        .join(
            KnowledgeSupertagField,
            KnowledgeSupertagField.supertag_id == visible_tags.c.supertag_id,
        )
        .join(KnowledgeField, KnowledgeField.id == KnowledgeSupertagField.field_id)
        .where(KnowledgeField.docs_library_id == visible_tags.c.scope_library_id)
        .distinct()
    )
    placement_node = visible_nodes.alias("docs_fast_placement_node")
    placement_parent = visible_nodes.alias("docs_fast_placement_parent")
    placement_rows = (
        select(
            placement_node.c.scope_library_id,
            placement_node.c.scope_project_id,
            KnowledgeNodePlacement.id.label("placement_id"),
            KnowledgeNodePlacement.node_id.label("node_id"),
            KnowledgeNodePlacement.parent_node_id.label("parent_node_id"),
            KnowledgeNodePlacement.sort_order.label("sort_order"),
            KnowledgeNodePlacement.collapsed.label("collapsed"),
        )
        .select_from(KnowledgeNodePlacement)
        .join(
            placement_node,
            KnowledgeNodePlacement.node_id == placement_node.c.node_id,
        )
        .join(
            placement_parent,
            and_(
                KnowledgeNodePlacement.parent_node_id == placement_parent.c.node_id,
                placement_node.c.scope_library_id == placement_parent.c.scope_library_id,
                placement_node.c.scope_project_id.is_not_distinct_from(
                    placement_parent.c.scope_project_id
                ),
            ),
        )
    )
    edge_source = visible_nodes.alias("docs_fast_edge_source")
    edge_target = visible_nodes.alias("docs_fast_edge_target")
    edge_rows = (
        select(
            edge_source.c.scope_library_id,
            edge_source.c.scope_project_id,
            KnowledgeEdge.id.label("edge_id"),
            KnowledgeEdge.source_node_id.label("source_node_id"),
            KnowledgeEdge.target_node_id.label("target_node_id"),
            KnowledgeEdge.relation_type.label("relation_type"),
            KnowledgeEdge.confidence.label("confidence"),
        )
        .select_from(KnowledgeEdge)
        .join(edge_source, KnowledgeEdge.source_node_id == edge_source.c.node_id)
        .join(
            edge_target,
            and_(
                KnowledgeEdge.target_node_id == edge_target.c.node_id,
                edge_source.c.scope_library_id == edge_target.c.scope_library_id,
                edge_source.c.scope_project_id.is_not_distinct_from(
                    edge_target.c.scope_project_id
                ),
            ),
        )
    )

    def aggregate_rows(table: str, source_rows: Any, key_fields: tuple[str, ...], digest_fields: tuple[str, ...]):
        source = source_rows.subquery()
        key = cast(
            func.jsonb_build_array(*(source.c[field] for field in key_fields)),
            String,
        )
        fingerprint = cast(
            func.jsonb_build_array(*(source.c[field] for field in digest_fields)),
            String,
        )
        return select(
            source.c.scope_library_id.label("scope_library_id"),
            source.c.scope_project_id.label("scope_project_id"),
            literal(table).label("table_name"),
            func.count().label("row_count"),
            func.min(key).label("min_key"),
            func.max(key).label("max_key"),
            func.sum(func.hashtextextended(fingerprint, 0)).label("hash_a"),
            func.sum(func.hashtextextended(fingerprint, 1)).label("hash_b"),
        ).select_from(source).group_by(
            source.c.scope_library_id, source.c.scope_project_id
        )

    aggregate_statements = [
        aggregate_rows(
            "knowledge_nodes",
            node_rows,
            ("entity_id",),
            ("entity_id", "updated_at", "is_explicit_blank", "parent_id", "root_page_id", "project_id", "created_by", "archived_at", "pull_rank"),
        ),
        aggregate_rows("knowledge_supertags", tag_rows, ("entity_id",), ("entity_id", "updated_at")),
        aggregate_rows("knowledge_node_supertags", node_supertag_rows, ("node_id", "supertag_id"), ("node_id", "supertag_id", "updated_at")),
        aggregate_rows("knowledge_supertag_fields", supertag_field_rows, ("supertag_id", "field_id"), ("supertag_id", "field_id", "sort_order", "required", "show_in_template", "optional")),
        aggregate_rows("knowledge_fields", field_rows, ("entity_id",), ("entity_id", "updated_at")),
        aggregate_rows("knowledge_field_values", field_value_rows, ("node_id", "field_id"), ("node_id", "field_id", "updated_at")),
        aggregate_rows("knowledge_node_placements", placement_rows, ("placement_id",), ("placement_id", "node_id", "parent_node_id", "sort_order", "collapsed")),
        aggregate_rows("knowledge_edges", edge_rows, ("edge_id",), ("edge_id", "source_node_id", "target_node_id", "relation_type", "confidence")),
    ]
    all_aggregates = union_all(*aggregate_statements).subquery("docs_fast_scope_aggregates")
    aggregate_rows_result = (
        await session.execute(select(all_aggregates))
    ).all()
    for row in aggregate_rows_result:
        scope_key = (str(row.scope_library_id), str(row.scope_project_id) if row.scope_project_id else None)
        scope_tables = scope_results.get(scope_key)
        if scope_tables is None:
            continue
        table_name = str(row.table_name)
        scope_tables[table_name] = {
            "digest": _docs_fast_digest_token(
                table_name,
                int(row.row_count or 0),
                row.min_key,
                row.max_key,
                row.hash_a,
                row.hash_b,
            ),
            "count": int(row.row_count or 0),
        }
    return scope_results


def docs_scope_digest(
    docs_library_id: UUID,
    accessible_project_ids: list[UUID],
    scope_project_id: UUID | None = None,
) -> str:
    """Docs可視範囲のfingerprint。ページ間の権限変更検出にも使う。"""
    entries = [f"library:{docs_library_id}"]
    entries.extend(f"project:{project_id}" for project_id in accessible_project_ids)
    if scope_project_id is not None:
        entries.append(f"scope-project:{scope_project_id}")
    return _docs_digest(entries)


def docs_scope_revision(
    docs_library_id: UUID,
    accessible_project_ids: list[UUID],
    scopes: Optional[list[dict[str, Any]]] = None,
    acl_entries: Optional[list[tuple[Any, Any]]] = None,
    scope_project_id: UUID | None = None,
) -> str:
    """Return the canonical ACL revision for a Docs sync scope.

    ``docs_scope_digest`` is kept byte-for-byte compatible with the v2 mobile
    contract (library + project ids).  The additive revision also fingerprints
    the authoritative ``docs_scopes`` projection.  Consequently a project ACL
    change or a personal subtree share/revocation changes the revision even
    when the library/project ids remain unchanged.  ``acl_entries`` carries
    canonical node-share rows when available.  The projection is already
    produced by :func:`sync_routes._docs_sync_scopes`; callers that do not have
    it (legacy direct ``pull_docs_table`` users) safely fall back to the v2
    digest.
    """

    base = docs_scope_digest(
        docs_library_id,
        accessible_project_ids,
        scope_project_id=scope_project_id,
    )
    if not scopes and not acl_entries:
        return base
    entries = [f"base:{base}"]
    for scope in scopes or []:
        # Only fields which are part of the public authoritative ACL contract
        # participate.  Keep the encoding canonical so dict order cannot alter
        # a revision between requests.
        entries.append(
            "scope:"
            + json.dumps(
                {
                    "docs_library_id": scope.get("docs_library_id")
                    or scope.get("workspace_id"),
                    "project_id": scope.get("project_id"),
                    "source": scope.get("source"),
                    "access": scope.get("access"),
                    "read_only": bool(scope.get("read_only")),
                },
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    for node_id, permission in acl_entries or []:
        entries.append(f"acl:{node_id}:{str(permission or '').lower()}")
    return _docs_digest(entries)


def _digest_dt(value: Optional[datetime]) -> str:
    """ダイジェスト用の updated_at 文字列。None は "none"。"""
    return value.isoformat() if value is not None else "none"


def _normalize_node_type(value: Any) -> str:
    text = str(value or "node")
    return text if text in _VALID_NODE_TYPES else "node"


def normalize_docs_body_json(value: Any) -> dict[str, Any]:
    """Validate the user-visible ``body_json`` wire contract.

    ``body_json`` may continue to carry non-content metadata (email,
    bookmark, provenance, and so on).  Typed markdown/code blocks are the
    only metadata envelope that carries visible multiline text and therefore
    require a string ``content`` and ``label``.  Legacy immutable content is
    rejected recursively so a caller cannot smuggle a read-only payload under
    a provenance object.  Reads deliberately do not call this helper: old
    rows remain readable until the explicit migration materializes them.
    """

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("body_json must be an object")

    def reject_legacy_keys(item: Any) -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                if str(key) in _LEGACY_IMMUTABLE_BODY_KEYS:
                    raise ValueError(
                        f"body_json.{key} is no longer accepted; use an editable markdown/code block"
                    )
                reject_legacy_keys(child)
        elif isinstance(item, list):
            for child in item:
                reject_legacy_keys(child)

    reject_legacy_keys(value)
    body = dict(value)
    block_type = body.get("block_type")
    if isinstance(block_type, str) and block_type in _EDITABLE_DOC_BLOCK_TYPES:
        if body.get("format") != "doc_block":
            raise ValueError("editable markdown/code blocks require format=doc_block")
        if not isinstance(body.get("content"), str):
            raise ValueError("editable markdown/code blocks require string content")
        if not isinstance(body.get("label"), str):
            raise ValueError("editable markdown/code blocks require string label")
        if not body["content"].strip():
            # Empty typed block = residue; outline rows suppress the title
            # for typed blocks, so persist an ordinary paragraph instead and
            # the title row renders again.  Keep other metadata.
            body = {k: v for k, v in body.items() if k not in ("content", "label")}
            body["format"] = "doc_block"
            body["block_type"] = "paragraph"
    return body


def _node_pull_rank(row: KnowledgeNode) -> int:
    """Mobile一覧対象root→その他root→子孫の順序rank。"""
    if row.parent_id is not None:
        return 2
    if row.archived_at is None and _normalize_node_type(row.node_type) == "node":
        return 0
    return 1


def _parse_date(value: Any) -> Optional[date]:
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _encode_pull_cursor(
    *parts: Any,
    scope_digest: str,
    snapshot_digest: str,
    snapshot_token: Optional[str] = None,
    scope_revision: Optional[str] = None,
    node_page: Optional[dict[str, Any]] = None,
) -> str:
    """Encode a stable keyset position as an opaque, self-validating cursor.

    The payload remains ``v=2`` for existing clients.  New clients receive
    the additive snapshot token/revision bindings; legacy cursors simply omit
    those keys and continue to validate against the original digest fields.
    """

    cursor_payload: dict[str, Any] = {
        "v": 2,
        "position": [
            _iso(part) if isinstance(part, (date, datetime)) else str(part)
            for part in parts
        ],
        "scope_digest": scope_digest,
        "snapshot_digest": snapshot_digest,
    }
    if snapshot_token:
        cursor_payload["snapshot_token"] = snapshot_token
    if scope_revision:
        cursor_payload["scope_revision"] = scope_revision
    if node_page is not None:
        cursor_payload["node_page"] = node_page
    payload = json.dumps(
        cursor_payload,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_pull_cursor(
    cursor: Optional[str],
    expected_parts: int,
    *,
    scope_digest: str,
    snapshot_digest: str,
    snapshot_token: Optional[str] = None,
    scope_revision: Optional[str] = None,
    node_page_shape: Optional[str] = None,
) -> Optional[list[str]]:
    if not cursor:
        return None
    try:
        padding = "=" * (-len(cursor) % 4)
        decoded = base64.urlsafe_b64decode((cursor + padding).encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, TypeError, json.JSONDecodeError, binascii.Error) as exc:
        raise ValueError("Invalid Docs sync cursor") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("v") != 2
        or payload.get("scope_digest") != scope_digest
        or payload.get("snapshot_digest") != snapshot_digest
        or not isinstance(payload.get("position"), list)
        or len(payload["position"]) != expected_parts
        or not all(isinstance(part, str) for part in payload["position"])
    ):
        raise ValueError("Docs sync snapshot changed; restart pull")
    # New cursors bind to the opaque run snapshot and ACL revision.  A missing
    # key is accepted only for a legacy v2 cursor so old mobile builds remain
    # compatible; once a client opts into the additive metadata, mismatches
    # are explicit errors instead of silently mixing pages.
    if snapshot_token is not None and payload.get("snapshot_token") not in {
        None,
        snapshot_token,
    }:
        raise ValueError("Docs sync snapshot changed; restart pull")
    if scope_revision is not None and payload.get("scope_revision") not in {
        None,
        scope_revision,
    }:
        raise ValueError("Docs sync scope changed; restart pull")
    if node_page_shape is not None:
        node_page = payload.get("node_page")
        if (
            not isinstance(node_page, dict)
            or node_page.get("order") != "rank-id"
            or node_page.get("shape") != node_page_shape
        ):
            raise ValueError("Docs sync snapshot changed; restart pull")
    return payload["position"]


def pull_cursor_envelope(cursor: Optional[str]) -> Optional[dict[str, Any]]:
    """Decode a cursor envelope for route-level metadata validation.

    This is intentionally a non-authorizing convenience for the route: full
    cursor validation still happens in :func:`_decode_pull_cursor`.  It lets a
    client that predates ``docs_snapshot_token`` continue a cursor issued by a
    newer server without replacing the stable token on every request.
    """

    if not cursor:
        return None
    try:
        padding = "=" * (-len(cursor) % 4)
        decoded = base64.urlsafe_b64decode((cursor + padding).encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, TypeError, json.JSONDecodeError, binascii.Error):
        return None
    return payload if isinstance(payload, dict) else None


def pull_cursor_snapshot_token(cursor: Optional[str]) -> Optional[str]:
    """Peek the additive snapshot token from a v2 cursor, if present."""

    payload = pull_cursor_envelope(cursor)
    token = payload.get("snapshot_token") if payload is not None else None
    return token if isinstance(token, str) and token else None


def _split_page(rows: list[Any], limit: int, cursor_factory) -> tuple[list[Any], Optional[str]]:
    page = rows[:limit]
    next_cursor = cursor_factory(page[-1]) if len(rows) > limit and page else None
    return page, next_cursor


def _annotate_docs_page(
    result: dict[str, Any],
    *,
    snapshot_revision: str,
    snapshot_token: Optional[str],
    scope_revision: str,
) -> dict[str, Any]:
    """Attach additive v2 page metadata without changing legacy keys."""

    result["docs_snapshot_revision"] = snapshot_revision
    result["docs_scope_revision"] = scope_revision
    if snapshot_token:
        result["docs_snapshot_token"] = snapshot_token
    return result


# ---------------------------------------------------------------------------
# シリアライザ（Web knowledge-docs-utils.ts の serialize* と同一キー・同一意味）
# ---------------------------------------------------------------------------


def serialize_docs_node(row: KnowledgeNode) -> dict[str, Any]:
    node_type = _normalize_node_type(row.node_type)
    query_json = row.query_json if isinstance(row.query_json, dict) else None
    try:
        body_json = row.body_json if isinstance(row.body_json, dict) else {}
    except Exception:
        # Lifecycle/ACL projections must never return ciphertext or fail the
        # whole page because a stale identity row has an invalid encrypted
        # payload.  Redact only the unreadable body and keep the node ID and
        # lifecycle metadata available for cleanup.
        body_json = {}
    try:
        from sqlalchemy import inspect as sa_inspect

        if "_body_text" in sa_inspect(row).unloaded:
            body_text = ""
        else:
            body_text = row.body_text or ""
    except Exception:
        body_text = ""
    payload = {
        "id": str(row.id),
        "docs_library_id": str(row.docs_library_id) if row.docs_library_id else None,
        "parent_id": str(row.parent_id) if row.parent_id else None,
        "root_page_id": str(row.root_page_id) if row.root_page_id else None,
        "project_id": str(row.project_id) if row.project_id else None,
        "system_key": row.system_key,
        "is_explicit_blank": bool(getattr(row, "is_explicit_blank", False)),
        "title": row.title,
        "aliases": row.aliases if isinstance(row.aliases, list) else [],
        "description": row.description or "",
        # ORM の暗号化プロパティが属性アクセス時に自動復号する（平文を返す）。
        "body_json": body_json,
        "body_text": body_text,
        "node_type": node_type,
        "display_props": row.display_props if isinstance(row.display_props, dict) else {},
        "query_json": query_json if node_type == "search" else None,
        "view_json": row.view_json if isinstance(row.view_json, dict) else {},
        "day_date": _iso(row.day_date),
        "sort_order": float(row.sort_order or 0),
        "created_by": str(row.created_by) if row.created_by else None,
        "updated_by": str(row.updated_by) if row.updated_by else None,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "archived_at": _iso(row.archived_at),
    }
    # Emit an explicit fail-closed lifecycle state for every identity-bearing
    # system key, including malformed rows whose project_id/pointer cannot be
    # resolved.  The async sync serializer below upgrades this projection to
    # active/retained only after validating the reverse pointer.
    system_key = str(row.system_key or "").strip()
    if system_key == "project_information_root":
        hub_valid = bool(
            row.archived_at is None
            and row.parent_id is None
            and (row.root_page_id is None or row.root_page_id == row.id)
            and str(row.title or "").strip() in PROJECT_HUB_TITLES
        )
        payload["lifecycle"] = {
            "kind": "project_information_root",
            "state": "protected" if hub_valid else "unresolved",
            "canonical": True,
            "active": hub_valid,
            "resolved": hub_valid,
            "pointer_valid": False,
        }
    elif system_key.startswith("project_information:"):
        payload["lifecycle"] = {
            "kind": "project_information",
            "state": "unresolved",
            "canonical": False,
            "active": False,
            "resolved": False,
            "pointer_valid": False,
        }
    return with_legacy_docs_library_aliases(payload, row.docs_library_id)


async def serialize_docs_node_for_sync(
    session: AsyncSession,
    row: KnowledgeNode,
    *,
    library: DocsLibrary,
    user_id: UUID,
    access_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach source/access metadata consumed by mobile's local ACL guard."""

    payload = serialize_docs_node(row)
    # Project metadata is the authority for a canonical information-root
    # title.  Include an additive lifecycle projection in sync responses so a
    # mobile cache never renders a stale/blank identity from a denormalized
    # node row alone.  Missing/invalid pointers are explicitly marked stale;
    # they are never silently adopted as the active canonical node.
    system_key = str(row.system_key or "").strip()
    canonical_key = f"project_information:{row.project_id}" if row.project_id else None
    if canonical_key and system_key == canonical_key:
        project = await session.get(Project, row.project_id)
        if project is not None:
            canonical_title = str(project.name or "").strip() or PROJECT_HUB_TITLE
            retained = bool(project.deleted_at is not None or project.is_completed)
            pointer_matches = project.knowledge_node_id == row.id
            library_is_owner_personal = (
                str(getattr(library, "library_type", "personal") or "personal").lower()
                == "personal"
                and library.owner_user_id == project.owner_id
            )
            hub = (
                await session.get(KnowledgeNode, row.parent_id)
                if row.parent_id is not None
                else None
            )
            hub_valid = bool(
                hub is not None
                and hub.docs_library_id == row.docs_library_id
                and str(hub.system_key or "").strip() == "project_information_root"
                and str(hub.title or "").strip() in PROJECT_HUB_TITLES
                and hub.parent_id is None
                and (hub.root_page_id is None or hub.root_page_id == hub.id)
                and hub.archived_at is None
                and getattr(hub, "node_type", None) in (None, "node")
                and getattr(hub, "is_explicit_blank", False) is not True
            )
            tag_valid = False
            try:
                tag_result = await session.execute(
                    select(KnowledgeNodeSupertag.node_id)
                    .join(
                        KnowledgeSupertag,
                        KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
                    )
                    .where(
                        KnowledgeNodeSupertag.node_id == row.id,
                        KnowledgeSupertag.docs_library_id == row.docs_library_id,
                        KnowledgeSupertag.system_key == "project_info",
                    )
                    .limit(1)
                )
                tag_valid = tag_result.scalar_one_or_none() is not None
            except Exception:
                # A metadata lookup failure must not upgrade an identity row
                # to active; the next pull can retry the strict projection.
                tag_valid = False
            structure_valid = bool(
                library_is_owner_personal
                and row.archived_at is None
                and getattr(row, "is_explicit_blank", False) is not True
                and getattr(row, "node_type", None) in (None, "node")
                and row.parent_id is not None
                and row.root_page_id == row.parent_id
                and hub_valid
                and tag_valid
            )
            pointer_valid = bool(pointer_matches and structure_valid)
            lifecycle_state = (
                "retained"
                if retained
                else "active"
                if pointer_valid
                else "stale"
            )
            payload["canonical_title"] = canonical_title
            payload["lifecycle"] = {
                "kind": "project_information",
                "state": lifecycle_state,
                "canonical": bool(pointer_valid and not retained),
                "retained": retained,
                "active": bool(pointer_valid and not retained),
                "resolved": pointer_valid,
                "pointer_valid": pointer_valid,
                "canonical_title": canonical_title,
            }
            if pointer_valid:
                payload["title"] = canonical_title
                payload["body_text"] = canonical_title
    if access_metadata is not None:
        payload.update(
            {
                "source": access_metadata["source"],
                "access": access_metadata["access"],
                "read_only": bool(access_metadata["read_only"]),
            }
        )
        return payload
    if row.project_id is not None:
        source = "project"
        access = "write" if await can_write_node(
            session, row, user_id, library=library
        ) else "read"
    elif library.owner_user_id == user_id:
        source = "personal"
        access = "owner"
    else:
        source = "shared"
        access = "write" if await can_write_node(
            session, row, user_id, library=library
        ) else "read"
    payload.update(
        {
            "source": source,
            "access": access,
            "read_only": access == "read",
        }
    )
    return payload


def serialize_docs_supertag(row: KnowledgeSupertag) -> dict[str, Any]:
    payload = {
        "id": str(row.id),
        "docs_library_id": str(row.docs_library_id) if row.docs_library_id else None,
        "parent_supertag_id": str(row.parent_supertag_id) if row.parent_supertag_id else None,
        "system_key": row.system_key,
        "name": row.name,
        "definition_role": row.definition_role or "label",
        "base_type": row.base_type or "note",
        "description": row.description,
        "icon": row.icon,
        "color": row.color,
        "template_json": row.template_json if isinstance(row.template_json, dict) else {},
        "pinned_field_ids": row.pinned_field_ids if isinstance(row.pinned_field_ids, list) else [],
        "config_json": row.config_json if isinstance(row.config_json, dict) else {},
        "title_template": row.title_template,
        "ai_instructions": row.ai_instructions,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }
    return with_legacy_docs_library_aliases(payload, row.docs_library_id)


def serialize_docs_field(row: KnowledgeField) -> dict[str, Any]:
    payload = {
        "id": str(row.id),
        "docs_library_id": str(row.docs_library_id) if row.docs_library_id else None,
        "supertag_id": str(row.supertag_id) if row.supertag_id else None,
        "system_key": row.system_key,
        "name": row.name,
        "field_type": row.field_type or "text",
        "required": bool(row.required),
        "options_json": row.options_json if isinstance(row.options_json, dict) else {},
        "default_value_json": row.default_value_json,
        "sort_order": float(row.sort_order or 0),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }
    return with_legacy_docs_library_aliases(payload, row.docs_library_id)


def serialize_docs_supertag_field(row: KnowledgeSupertagField) -> dict[str, Any]:
    return {
        "supertag_id": str(row.supertag_id),
        "field_id": str(row.field_id),
        "sort_order": float(row.sort_order or 0),
        "required": bool(row.required),
        "show_in_template": bool(row.show_in_template),
        "optional": bool(row.optional),
        "created_at": _iso(row.created_at),
    }


def serialize_docs_node_supertag(row: KnowledgeNodeSupertag) -> dict[str, Any]:
    return {
        "node_id": str(row.node_id),
        "supertag_id": str(row.supertag_id),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "created_by": str(row.created_by) if row.created_by else None,
    }


def serialize_docs_field_value(row: KnowledgeFieldValue) -> dict[str, Any]:
    return {
        "node_id": str(row.node_id),
        "field_id": str(row.field_id),
        "value_json": row.value_json,
        "value_text": row.value_text,
        "value_number": row.value_number,
        "value_datetime": _iso(row.value_datetime),
        "target_node_id": str(row.target_node_id) if row.target_node_id else None,
        "updated_at": _iso(row.updated_at),
        "updated_by": str(row.updated_by) if row.updated_by else None,
    }


def serialize_docs_placement(row: KnowledgeNodePlacement) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "node_id": str(row.node_id),
        "parent_node_id": str(row.parent_node_id),
        "sort_order": float(row.sort_order or 0),
        "collapsed": bool(row.collapsed),
        "created_by": str(row.created_by) if row.created_by else None,
        "created_at": _iso(row.created_at),
    }


def serialize_docs_edge(row: KnowledgeEdge) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "source_node_id": str(row.source_node_id),
        "target_node_id": str(row.target_node_id),
        "relation_type": row.relation_type or "related_to",
        "confidence": float(row.confidence) if row.confidence is not None else 1.0,
        "created_by": str(row.created_by) if row.created_by else None,
        "created_at": _iso(row.created_at),
    }


# ---------------------------------------------------------------------------
# pull クエリ（library 単位・updated_at 差分 / 関連表はダイジェスト照合）
# ---------------------------------------------------------------------------


async def pull_docs_table(
    table: str,
    session: AsyncSession,
    *,
    docs_library_id: UUID | None = None,
    workspace_id: UUID | None = None,
    accessible_project_ids: list[UUID] | None = None,
    scope_project_id: UUID | None = None,
    since: Optional[datetime] = None,
    client_digest: Optional[str] = None,
    cursor: Optional[str] = None,
    paginate: bool = False,
    force_full: bool = False,
    include_authoritative_ids: bool = True,
    user_id: UUID | None = None,
    snapshot_token: Optional[str] = None,
    scope_revision: Optional[str] = None,
) -> dict[str, Any]:
    """Docs 8 テーブルの pull。sync_routes._pull_table から委譲される。

    Docs 8 テーブルは、毎回権威セット全量を返す代わりに
    サーバ計算のダイジェスト（``authoritative_digest``）を常に返す。モバイルが
    前回の全ページ適用後に保存した ``client_digest`` を送り、サーバの現在値と
    一致すれば「定常状態」とみなして権威セット（および行フェッチ）を省略する。
    不一致・未指定なら差分または全量 + authoritative_ids で reconcile
    する。knowledge_nodes は、ACL revision が検証済みの paginated pull で
    有効な ``since`` がある場合だけ、ダイジェスト不一致を更新差分として返す。
    revision/digest/since が欠ける旧クライアントは全量へ倒す。ダイジェストは
    membership と可変列を織り込むため、行の追加・更新・削除で変化する（可視範囲が
    変われば digest も変わる）。"""
    if docs_library_id is None:
        docs_library_id = workspace_id
    if docs_library_id is None:
        raise ValueError("docs_library_id is required")
    accessible_project_ids = accessible_project_ids or []
    limit = DOCS_PULL_LIMITS.get(table, 5000)
    workspace_row = await session.get(DocsLibrary, docs_library_id)
    if user_id is not None:
        # Compose the canonical SQL-native ACL predicate directly into each
        # table query.  ``visible_node_ids`` below remains a SELECT subquery,
        # never a Python list, so a 150k-node Personal Library cannot create a
        # giant IN predicate or bind-parameter payload.
        project_access = docs_readable_node_predicate(
            KnowledgeNode,
            docs_library_id=docs_library_id,
            user_id=user_id,
            library_owner_id=getattr(workspace_row, "owner_user_id", None),
        )
        if not accessible_project_ids:
            # The root scope is the actor's Personal/uncategorized Docs view.
            # Project nodes in the same Personal library are advertised as
            # separate composite scopes and must not be duplicated here.
            project_access = and_(project_access, KnowledgeNode.project_id.is_(None))
    else:
        project_access = (
            or_(
                KnowledgeNode.project_id.is_(None),
                KnowledgeNode.project_id.in_(accessible_project_ids),
            )
            if accessible_project_ids
            else KnowledgeNode.project_id.is_(None)
        )
    if scope_project_id is not None:
        # A project-scoped pull is a strict slice of a shared Personal library.
        # Keep the canonical ACL predicate, then add the identity discriminator
        # so sibling Projects cannot leak through the same library row.
        project_access = and_(
            project_access,
            KnowledgeNode.project_id == scope_project_id,
        )
    # Do not let malformed markerless empty rows consume pull pages or become
    # client-visible ghost paragraphs.  Intentional blanks pass through the
    # SQL discriminator; system-keyed rows remain visible for lifecycle repair.
    project_access = and_(project_access, docs_node_renderable_predicate(KnowledgeNode))
    visible_node_ids = select(KnowledgeNode.id).where(
        KnowledgeNode.docs_library_id == docs_library_id,
        project_access,
    )
    # Workspace metadata is private unless the actor can see at least one
    # node carrying/referencing it.  Project members with library-wide ACL
    # naturally see all rows; personal node shares only see relevant metadata.
    visible_tag_ids = select(KnowledgeNodeSupertag.supertag_id).where(
        KnowledgeNodeSupertag.node_id.in_(visible_node_ids)
    )
    visible_field_ids = select(KnowledgeFieldValue.field_id).where(
        KnowledgeFieldValue.node_id.in_(visible_node_ids)
    )
    tag_access = (
        KnowledgeSupertag.id.in_(visible_tag_ids) if user_id is not None else True
    )
    field_access = (
        or_(
            KnowledgeField.supertag_id.in_(visible_tag_ids),
            KnowledgeField.id.in_(visible_field_ids),
        )
        if user_id is not None
        else True
    )
    supertag_field_access = (
        KnowledgeSupertagField.supertag_id.in_(visible_tag_ids)
        if user_id is not None
        else True
    )
    node_supertag_access = (
        and_(
            KnowledgeSupertag.docs_library_id == docs_library_id,
            KnowledgeNodeSupertag.supertag_id.in_(visible_tag_ids),
        )
        if user_id is not None
        else True
    )
    scope_fingerprint = docs_scope_digest(
        docs_library_id,
        accessible_project_ids,
        scope_project_id=scope_project_id,
    )
    # ``scope_revision`` is the canonical ACL fingerprint calculated by the
    # route from the authoritative docs_scopes set.  Direct legacy callers do
    # not provide it and retain the v2 digest-only cursor contract.
    effective_scope_revision = scope_revision or scope_fingerprint

    if table == "knowledge_nodes":
        # Content timestamps must not move a row across a page boundary while
        # a user edits it.  Structural/ACL changes still invalidate the run.
        mobile_node_type = or_(
            KnowledgeNode.node_type.is_(None),
            KnowledgeNode.node_type.notin_(("search", "day", "system")),
        )
        visible_root = and_(
            KnowledgeNode.parent_id.is_(None),
            KnowledgeNode.archived_at.is_(None),
            mobile_node_type,
        )
        root_rank = case(
            (visible_root, 0),
            (KnowledgeNode.parent_id.is_(None), 1),
            else_=2,
        )
        digest_rows: list[Any] | None = None
        if _session_dialect_name(session) == "postgresql":
            # Keep the 150k-node fingerprint inside PostgreSQL.  Only the
            # aggregate row crosses the async boundary; ORM rows are fetched
            # later only for the requested delta page.
            aggregate_row = (
                await session.execute(
                    _knowledge_nodes_aggregate_statement(
                        docs_library_id,
                        project_access,
                        root_rank,
                    )
                )
            ).one()
            digest, shape_digest, authoritative_count = (
                _knowledge_nodes_aggregate_digests(aggregate_row)
            )
        else:
            # Keep the small unbound/SQLite test doubles and legacy tooling
            # working.  Production DatabaseManager is PostgreSQL and uses the
            # aggregate branch above.
            digest_rows = (
                await session.execute(
                    select(
                        KnowledgeNode.id,
                        KnowledgeNode.updated_at,
                        KnowledgeNode.is_explicit_blank,
                        KnowledgeNode.parent_id,
                        KnowledgeNode.root_page_id,
                        KnowledgeNode.project_id,
                        KnowledgeNode.created_by,
                        KnowledgeNode.archived_at,
                        root_rank.label("pull_rank"),
                    ).where(
                        KnowledgeNode.docs_library_id == docs_library_id,
                        project_access,
                    )
                )
            ).all()
            digest = _docs_digest(
                [
                    f"{id_}:{_digest_dt(updated_at)}:{int(bool(is_explicit_blank))}"
                    for id_, updated_at, is_explicit_blank, *_ in digest_rows
                ]
            )
            shape_digest = _docs_digest(
                [
                    f"{row.id}:{row.parent_id}:{row.root_page_id}:{row.project_id}:"
                    f"{row.created_by}:{int(row.archived_at is not None)}:{row.pull_rank}"
                    for row in digest_rows
                ]
            )
            authoritative_count = len(digest_rows)
        envelope = pull_cursor_envelope(cursor) if paginate else None
        stable_order = paginate and (
            not cursor or bool(envelope and "node_page" in envelope)
        )
        snapshot_digest = digest
        digest_matched = not force_full and client_digest is not None and client_digest == digest
        # A digest mismatch is a safe delta only for the additive paginated
        # protocol: the route has already verified that the client's Docs ACL
        # revision matches the current revision, and a valid ``since`` is the
        # replay watermark.  Missing revision/digest/since remains full so
        # legacy clients cannot skip historical or newly visible rows.
        # A client clock ahead of the entire overlap cannot be a safe
        # watermark. Without the full path a stale client would persist a new
        # digest after receiving zero changes and never recover the edit.
        future_watermark = False
        if since is not None and not digest_matched:
            now = datetime.now(timezone.utc)
            if since.tzinfo is None:
                now = now.replace(tzinfo=None)
            future_watermark = since > now + DOCS_NODE_DELTA_OVERLAP
        effective_force_full = force_full or (
            user_id is not None
            and (
                not paginate
                or client_digest is None
                or since is None
                or scope_revision is None
                or future_watermark
            )
        )
        if stable_order and cursor:
            # The initial digest match also controls deletion reconciliation.
            # A resumed client resends the saved run digest, not necessarily
            # the digest it supplied when the run began.
            node_page = envelope.get("node_page")
            snapshot_digest = envelope.get("snapshot_digest")
            if (
                not isinstance(node_page, dict)
                or not isinstance(node_page.get("force_full"), bool)
                or not isinstance(node_page.get("digest_matched"), bool)
                or not isinstance(snapshot_digest, str)
                or len(snapshot_digest) != 64
                or any(char not in "0123456789abcdef" for char in snapshot_digest)
                or node_page.get("since") is not None
                and not isinstance(node_page.get("since"), str)
            ):
                raise ValueError("Invalid Docs sync cursor")
            effective_force_full = node_page["force_full"]
            digest_matched = node_page["digest_matched"]
            try:
                since = (
                    datetime.fromisoformat(node_page["since"])
                    if node_page.get("since")
                    else None
                )
            except ValueError as exc:
                raise ValueError("Invalid Docs sync cursor") from exc
        node_page = (
            {
                "order": "rank-id",
                "shape": shape_digest,
                "force_full": effective_force_full,
                "digest_matched": digest_matched,
                "since": _iso(since),
            }
            if stable_order
            else None
        )
        stmt = select(KnowledgeNode).where(
            KnowledgeNode.docs_library_id == docs_library_id,
            project_access,
        )
        # 大規模workspaceの再同期中でもページ一覧を先に復元できるよう、
        # mobile一覧対象root→その他root→子孫の順に送る。cursorにも同じrankを
        # 含めて全ページを重複・欠落なく走査する。
        if since and not effective_force_full:
            delta_since = _docs_delta_since(since)
            stmt = stmt.where(
                or_(
                    KnowledgeNode.updated_at > delta_since,
                    KnowledgeNode.archived_at > delta_since,
                )
            )
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                2 if stable_order else 3,
                scope_digest=scope_fingerprint,
                snapshot_digest=snapshot_digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
                node_page_shape=shape_digest if stable_order else None,
            )
            if cursor_parts:
                cursor_root_rank = int(cursor_parts[0])
                cursor_id = UUID(cursor_parts[-1])
                position_after = KnowledgeNode.id > cursor_id
                if not stable_order:
                    cursor_updated_at = datetime.fromisoformat(cursor_parts[1])
                    position_after = or_(
                        KnowledgeNode.updated_at > cursor_updated_at,
                        and_(
                            KnowledgeNode.updated_at == cursor_updated_at,
                            KnowledgeNode.id > cursor_id,
                        ),
                    )
                stmt = stmt.where(
                    or_(
                        root_rank > cursor_root_rank,
                        and_(
                            root_rank == cursor_root_rank,
                            position_after,
                        ),
                    )
                )
            order = (
                [root_rank.asc(), KnowledgeNode.id.asc()]
                if stable_order
                else [
                    root_rank.asc(),
                    KnowledgeNode.updated_at.asc(),
                    KnowledgeNode.id.asc(),
                ]
            )
            stmt = stmt.order_by(*order).limit(limit + 1)
        else:
            stmt = stmt.order_by(KnowledgeNode.updated_at.desc()).limit(limit)
        # A matching digest certifies the client's visible set.  On the first
        # page there is therefore no content to replay, and skipping the ORM
        # row fetch avoids rebuilding up to ``limit`` encrypted rows.  A
        # continuation cursor still has to walk its captured snapshot.
        rows = [] if digest_matched and not cursor else list(
            (await session.execute(stmt)).scalars().all()
        )
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    *(
                        [_node_pull_rank(row), row.id]
                        if stable_order
                        else [_node_pull_rank(row), row.updated_at, row.id]
                    ),
                    scope_digest=scope_fingerprint,
                    snapshot_digest=snapshot_digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                    node_page=node_page,
                ),
            )
        sync_workspace = workspace_row or await session.get(
            DocsLibrary, docs_library_id
        )
        serialized_nodes = [serialize_docs_node(row) for row in rows]
        if user_id is not None and sync_workspace is not None:
            access_by_node = await batch_sync_node_access(
                session,
                rows,
                library=sync_workspace,
                user_id=user_id,
            )
            serialized_nodes = [
                await serialize_docs_node_for_sync(
                    session,
                    row,
                    library=sync_workspace,
                    user_id=user_id,
                    access_metadata=access_by_node.get(row.id),
                )
                for row in rows
            ]
        result: dict[str, Any] = {
            # アーカイブは archived_at 付き通常行として changes で返す（tombstone にしない）。
            "changes": serialized_nodes,
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": authoritative_count,
        }
        if digest_matched:
            # 権威状態一致。初回ページは changes も空にし、継続 cursor の
            # snapshot walk だけは上の分岐で維持する。権威 ID 集合の全量も省く。
            if next_cursor is None:
                result["authoritative_digest"] = snapshot_digest
            return _annotate_docs_page(
                result,
                snapshot_revision=snapshot_digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        # 不一致・未指定: ハード削除を reconcile できるよう権威 ID 集合を全量返す。
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [str(row.id) for row in digest_rows]
                else:
                    authoritative_id_rows = await session.execute(
                        select(KnowledgeNode.id)
                        .where(
                            KnowledgeNode.docs_library_id == docs_library_id,
                            project_access,
                        )
                        .order_by(KnowledgeNode.id.asc())
                    )
                    result["authoritative_ids"] = [
                        str(id_) for id_ in authoritative_id_rows.scalars().all()
                    ]
            result["authoritative_scope_id"] = str(docs_library_id)
            result["authoritative_digest"] = snapshot_digest
        return _annotate_docs_page(
            result,
            snapshot_revision=snapshot_digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    if table == "knowledge_supertags":
        digest_statement = select(
            KnowledgeSupertag.id.label("supertag_id"),
            KnowledgeSupertag.updated_at.label("updated_at"),
        ).where(
            KnowledgeSupertag.docs_library_id == docs_library_id,
            tag_access,
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.supertag_id, String) + literal(":")
            + _pg_docs_datetime_iso(c.updated_at),
            lambda row: f"{row[0]}:{_digest_dt(row[1])}",
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        stmt = select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == docs_library_id,
            tag_access,
        )
        if since and not effective_force_full:
            stmt = stmt.where(KnowledgeSupertag.updated_at > since)
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                2,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                cursor_updated_at = datetime.fromisoformat(cursor_parts[0])
                cursor_id = UUID(cursor_parts[1])
                stmt = stmt.where(
                    or_(
                        KnowledgeSupertag.updated_at > cursor_updated_at,
                        and_(
                            KnowledgeSupertag.updated_at == cursor_updated_at,
                            KnowledgeSupertag.id > cursor_id,
                        ),
                    )
                )
            stmt = stmt.order_by(
                KnowledgeSupertag.updated_at.asc(), KnowledgeSupertag.id.asc()
            ).limit(limit + 1)
        else:
            stmt = stmt.order_by(KnowledgeSupertag.updated_at.desc()).limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.updated_at,
                    row.id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_supertag(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [str(row[0]) for row in digest_rows]
                else:
                    result["authoritative_ids"] = [
                        str(id_)
                        for id_ in (
                            await session.execute(
                                select(KnowledgeSupertag.id).where(
                                    KnowledgeSupertag.docs_library_id == docs_library_id,
                                    tag_access,
                                )
                            )
                        ).scalars().all()
                    ]
            result["authoritative_scope_id"] = str(docs_library_id)
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    if table == "knowledge_fields":
        digest_statement = select(
            KnowledgeField.id.label("field_id"),
            KnowledgeField.updated_at.label("updated_at"),
        ).where(
            KnowledgeField.docs_library_id == docs_library_id,
            field_access,
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.field_id, String) + literal(":")
            + _pg_docs_datetime_iso(c.updated_at),
            lambda row: f"{row[0]}:{_digest_dt(row[1])}",
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        stmt = select(KnowledgeField).where(
            KnowledgeField.docs_library_id == docs_library_id,
            field_access,
        )
        if since and not effective_force_full:
            stmt = stmt.where(KnowledgeField.updated_at > since)
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                2,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                cursor_updated_at = datetime.fromisoformat(cursor_parts[0])
                cursor_id = UUID(cursor_parts[1])
                stmt = stmt.where(
                    or_(
                        KnowledgeField.updated_at > cursor_updated_at,
                        and_(
                            KnowledgeField.updated_at == cursor_updated_at,
                            KnowledgeField.id > cursor_id,
                        ),
                    )
                )
            stmt = stmt.order_by(
                KnowledgeField.updated_at.asc(), KnowledgeField.id.asc()
            ).limit(limit + 1)
        else:
            stmt = stmt.order_by(KnowledgeField.updated_at.desc()).limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.updated_at,
                    row.id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_field(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [str(row[0]) for row in digest_rows]
                else:
                    result["authoritative_ids"] = [
                        str(id_)
                        for id_ in (
                            await session.execute(
                                select(KnowledgeField.id).where(
                                    KnowledgeField.docs_library_id == docs_library_id,
                                    field_access,
                                )
                            )
                        ).scalars().all()
                    ]
            result["authoritative_scope_id"] = str(docs_library_id)
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    if table == "knowledge_field_values":
        # value クリア（行削除）が Web/他クライアントで起きても伝播するよう、削除を
        # 織り込んだダイジェストで照合する。ダイジェストは (node_id, field_id,
        # updated_at) から計算するので、値の更新（updated_at 変化）も削除も検知できる。
        digest_statement = (
            select(
                KnowledgeFieldValue.node_id.label("node_id"),
                KnowledgeFieldValue.field_id.label("field_id"),
                KnowledgeFieldValue.updated_at.label("updated_at"),
            )
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeFieldValue.node_id)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .where(
                KnowledgeFieldValue.node_id.in_(visible_node_ids),
                KnowledgeField.docs_library_id == docs_library_id,
                (
                    KnowledgeFieldValue.target_node_id.is_(None)
                    | KnowledgeFieldValue.target_node_id.in_(visible_node_ids)
                )
                if user_id is not None
                else True,
            )
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.node_id, String) + literal(":")
            + cast(c.field_id, String) + literal(":")
            + _pg_docs_datetime_iso(c.updated_at),
            lambda row: f"{row[0]}:{row[1]}:{_digest_dt(row[2])}",
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            # 一致＝定常状態。行フェッチも authoritative_ids も省く。
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        # 不一致・未指定: since 差分の changes + 権威 ID 集合全量で reconcile する。
        stmt = (
            select(KnowledgeFieldValue)
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeFieldValue.node_id)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .where(
                KnowledgeFieldValue.node_id.in_(visible_node_ids),
                KnowledgeField.docs_library_id == docs_library_id,
                (
                    KnowledgeFieldValue.target_node_id.is_(None)
                    | KnowledgeFieldValue.target_node_id.in_(visible_node_ids)
                )
                if user_id is not None
                else True,
            )
        )
        if since and not effective_force_full:
            stmt = stmt.where(KnowledgeFieldValue.updated_at > since)
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                3,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                cursor_updated_at = datetime.fromisoformat(cursor_parts[0])
                cursor_node_id = UUID(cursor_parts[1])
                cursor_field_id = UUID(cursor_parts[2])
                stmt = stmt.where(
                    or_(
                        KnowledgeFieldValue.updated_at > cursor_updated_at,
                        and_(
                            KnowledgeFieldValue.updated_at == cursor_updated_at,
                            or_(
                                KnowledgeFieldValue.node_id > cursor_node_id,
                                and_(
                                    KnowledgeFieldValue.node_id == cursor_node_id,
                                    KnowledgeFieldValue.field_id > cursor_field_id,
                                ),
                            ),
                        ),
                    )
                )
            stmt = stmt.order_by(
                KnowledgeFieldValue.updated_at.asc(),
                KnowledgeFieldValue.node_id.asc(),
                KnowledgeFieldValue.field_id.asc(),
            ).limit(limit + 1)
        else:
            stmt = stmt.limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.updated_at,
                    row.node_id,
                    row.field_id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_field_value(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [
                        f"{row[0]}:{row[1]}" for row in digest_rows
                    ]
                else:
                    value_id_rows = await session.execute(
                        select(
                            KnowledgeFieldValue.node_id,
                            KnowledgeFieldValue.field_id,
                        )
                        .join(KnowledgeNode, KnowledgeNode.id == KnowledgeFieldValue.node_id)
                        .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
                        .where(
                            KnowledgeFieldValue.node_id.in_(visible_node_ids),
                            KnowledgeField.docs_library_id == docs_library_id,
                            (
                                KnowledgeFieldValue.target_node_id.is_(None)
                                | KnowledgeFieldValue.target_node_id.in_(visible_node_ids)
                            )
                            if user_id is not None
                            else True,
                        )
                    )
                    result["authoritative_ids"] = [
                        f"{node_id}:{field_id}"
                        for node_id, field_id in value_id_rows.all()
                    ]
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    # 関連表も削除を伝播できるよう、権威セットのダイジェストで照合する。
    if table == "knowledge_node_supertags":
        digest_statement = (
            select(
                KnowledgeNodeSupertag.node_id.label("node_id"),
                KnowledgeNodeSupertag.supertag_id.label("supertag_id"),
                KnowledgeNodeSupertag.updated_at.label("updated_at"),
            )
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeNodeSupertag.node_id)
            .join(
                KnowledgeSupertag,
                KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
            )
            .where(
                KnowledgeNodeSupertag.node_id.in_(visible_node_ids),
                node_supertag_access,
            )
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.node_id, String) + literal(":")
            + cast(c.supertag_id, String) + literal(":")
            + _pg_docs_datetime_iso(c.updated_at),
            lambda row: f"{row[0]}:{row[1]}:{_digest_dt(row[2])}",
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        stmt = (
            select(KnowledgeNodeSupertag)
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeNodeSupertag.node_id)
            .join(
                KnowledgeSupertag,
                KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
            )
            .where(
                KnowledgeNodeSupertag.node_id.in_(visible_node_ids),
                node_supertag_access,
            )
        )
        if since and not effective_force_full:
            stmt = stmt.where(KnowledgeNodeSupertag.updated_at > since)
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                3,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                cursor_updated_at = datetime.fromisoformat(cursor_parts[0])
                cursor_node_id = UUID(cursor_parts[1])
                cursor_supertag_id = UUID(cursor_parts[2])
                stmt = stmt.where(
                    or_(
                        KnowledgeNodeSupertag.updated_at > cursor_updated_at,
                        and_(
                            KnowledgeNodeSupertag.updated_at == cursor_updated_at,
                            or_(
                                KnowledgeNodeSupertag.node_id > cursor_node_id,
                                and_(
                                    KnowledgeNodeSupertag.node_id == cursor_node_id,
                                    KnowledgeNodeSupertag.supertag_id > cursor_supertag_id,
                                ),
                            ),
                        ),
                    )
                )
            stmt = stmt.order_by(
                KnowledgeNodeSupertag.updated_at.asc(),
                KnowledgeNodeSupertag.node_id.asc(),
                KnowledgeNodeSupertag.supertag_id.asc(),
            ).limit(limit + 1)
        else:
            stmt = stmt.limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.updated_at,
                    row.node_id,
                    row.supertag_id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_node_supertag(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [
                        f"{row[0]}:{row[1]}" for row in digest_rows
                    ]
                else:
                    relation_ids = await session.execute(
                        select(
                            KnowledgeNodeSupertag.node_id,
                            KnowledgeNodeSupertag.supertag_id,
                        )
                        .join(KnowledgeNode, KnowledgeNode.id == KnowledgeNodeSupertag.node_id)
                        .join(
                            KnowledgeSupertag,
                            KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
                        )
                        .where(
                            KnowledgeNodeSupertag.node_id.in_(visible_node_ids),
                            node_supertag_access,
                        )
                    )
                    result["authoritative_ids"] = [
                        f"{node_id}:{supertag_id}"
                        for node_id, supertag_id in relation_ids.all()
                    ]
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    if table == "knowledge_supertag_fields":
        # updated_at が無いため、可変列（sort_order/required/show_in_template/optional）
        # をダイジェストへ織り込む。列変更・削除いずれも digest が変化する。
        digest_statement = (
            select(
                KnowledgeSupertagField.supertag_id.label("supertag_id"),
                KnowledgeSupertagField.field_id.label("field_id"),
                KnowledgeSupertagField.sort_order.label("sort_order"),
                KnowledgeSupertagField.required.label("required"),
                KnowledgeSupertagField.show_in_template.label("show_in_template"),
                KnowledgeSupertagField.optional.label("optional"),
            )
            .join(
                KnowledgeSupertag,
                KnowledgeSupertag.id == KnowledgeSupertagField.supertag_id,
            )
            .join(
                KnowledgeField,
                KnowledgeField.id == KnowledgeSupertagField.field_id,
            )
            .where(
                KnowledgeSupertag.docs_library_id == docs_library_id,
                KnowledgeField.docs_library_id == docs_library_id,
                supertag_field_access,
            )
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.supertag_id, String) + literal(":")
            + cast(c.field_id, String) + literal(":")
            + _pg_docs_float_repr(c.sort_order) + literal(":")
            + case((c.required.is_(True), literal("1")), else_=literal("0"))
            + literal(":")
            + case((c.show_in_template.is_(True), literal("1")), else_=literal("0"))
            + literal(":")
            + case((c.optional.is_(True), literal("1")), else_=literal("0")),
            lambda row: (
                f"{row[0]}:{row[1]}:{row[2]!r}:{int(row[3])}:"
                f"{int(row[4])}:{int(row[5])}"
            ),
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        stmt = (
            select(KnowledgeSupertagField)
            .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeSupertagField.supertag_id)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeSupertagField.field_id)
            .where(
                KnowledgeSupertag.docs_library_id == docs_library_id,
                KnowledgeField.docs_library_id == docs_library_id,
                supertag_field_access,
            )
        )
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                2,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                cursor_supertag_id = UUID(cursor_parts[0])
                cursor_field_id = UUID(cursor_parts[1])
                stmt = stmt.where(
                    or_(
                        KnowledgeSupertagField.supertag_id > cursor_supertag_id,
                        and_(
                            KnowledgeSupertagField.supertag_id == cursor_supertag_id,
                            KnowledgeSupertagField.field_id > cursor_field_id,
                        ),
                    )
                )
            stmt = stmt.order_by(
                KnowledgeSupertagField.supertag_id.asc(),
                KnowledgeSupertagField.field_id.asc(),
            ).limit(limit + 1)
        else:
            stmt = stmt.limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.supertag_id,
                    row.field_id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_supertag_field(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [
                        f"{row[0]}:{row[1]}" for row in digest_rows
                    ]
                else:
                    relation_ids = await session.execute(
                        select(
                            KnowledgeSupertagField.supertag_id,
                            KnowledgeSupertagField.field_id,
                        )
                        .join(
                            KnowledgeSupertag,
                            KnowledgeSupertag.id == KnowledgeSupertagField.supertag_id,
                        )
                        .join(
                            KnowledgeField,
                            KnowledgeField.id == KnowledgeSupertagField.field_id,
                        )
                        .where(
                            KnowledgeSupertag.docs_library_id == docs_library_id,
                            KnowledgeField.docs_library_id == docs_library_id,
                            supertag_field_access,
                        )
                    )
                    result["authoritative_ids"] = [
                        f"{supertag_id}:{field_id}"
                        for supertag_id, field_id in relation_ids.all()
                    ]
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    if table == "knowledge_node_placements":
        # updated_at が無いため、可変列（sort_order/collapsed）をダイジェストへ織り込む。
        digest_statement = select(
            KnowledgeNodePlacement.id.label("placement_id"),
            KnowledgeNodePlacement.node_id.label("node_id"),
            KnowledgeNodePlacement.parent_node_id.label("parent_node_id"),
            KnowledgeNodePlacement.sort_order.label("sort_order"),
            KnowledgeNodePlacement.collapsed.label("collapsed"),
        ).where(
            KnowledgeNodePlacement.node_id.in_(visible_node_ids),
            KnowledgeNodePlacement.parent_node_id.in_(visible_node_ids),
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.placement_id, String) + literal(":")
            + cast(c.node_id, String) + literal(":")
            + cast(c.parent_node_id, String) + literal(":")
            + _pg_docs_float_repr(c.sort_order) + literal(":")
            + case((c.collapsed.is_(True), literal("1")), else_=literal("0")),
            lambda row: f"{row[0]}:{row[1]}:{row[2]}:{row[3]!r}:{int(row[4])}",
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        stmt = (
            select(KnowledgeNodePlacement)
            .where(
                KnowledgeNodePlacement.node_id.in_(visible_node_ids),
                KnowledgeNodePlacement.parent_node_id.in_(visible_node_ids),
            )
        )
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                1,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                stmt = stmt.where(KnowledgeNodePlacement.id > UUID(cursor_parts[0]))
            stmt = stmt.order_by(KnowledgeNodePlacement.id.asc()).limit(limit + 1)
        else:
            stmt = stmt.limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_placement(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [str(row[0]) for row in digest_rows]
                else:
                    result["authoritative_ids"] = [
                        str(id_)
                        for id_ in (
                            await session.execute(
                                select(KnowledgeNodePlacement.id).where(
                                    KnowledgeNodePlacement.node_id.in_(visible_node_ids),
                                    KnowledgeNodePlacement.parent_node_id.in_(visible_node_ids),
                                )
                            )
                        ).scalars().all()
                    ]
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    if table == "knowledge_edges":
        # updated_at が無いため、可変列（relation_type/confidence）をダイジェストへ織り込む。
        digest_statement = select(
            KnowledgeEdge.id.label("edge_id"),
            KnowledgeEdge.source_node_id.label("source_node_id"),
            KnowledgeEdge.target_node_id.label("target_node_id"),
            KnowledgeEdge.relation_type.label("relation_type"),
            KnowledgeEdge.confidence.label("confidence"),
        ).where(
            KnowledgeEdge.source_node_id.in_(visible_node_ids),
            KnowledgeEdge.target_node_id.in_(visible_node_ids),
        )
        digest, digest_count, digest_rows = await _read_docs_digest(
            session,
            digest_statement,
            lambda c: cast(c.edge_id, String) + literal(":")
            + cast(c.source_node_id, String) + literal(":")
            + cast(c.target_node_id, String) + literal(":")
            + func.coalesce(c.relation_type, literal("None")) + literal(":")
            + _pg_docs_float_repr(c.confidence),
            lambda row: f"{row[0]}:{row[1]}:{row[2]}:{row[3]}:{row[4]!r}",
        )
        effective_force_full = _effective_force_full(
            force_full,
            client_digest,
            digest,
            user_id=user_id,
        )
        if not effective_force_full and client_digest is not None and client_digest == digest:
            return _annotate_docs_page(
                {
                    "changes": [],
                    "tombstones": [],
                    "cursor": None,
                    "authoritative_count": digest_count,
                    "authoritative_digest": digest,
                    },
                snapshot_revision=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
        stmt = (
            select(KnowledgeEdge)
            .where(
                KnowledgeEdge.source_node_id.in_(visible_node_ids),
                KnowledgeEdge.target_node_id.in_(visible_node_ids),
            )
        )
        if paginate:
            cursor_parts = _decode_pull_cursor(
                cursor,
                1,
                scope_digest=scope_fingerprint,
                snapshot_digest=digest,
                snapshot_token=snapshot_token,
                scope_revision=effective_scope_revision,
            )
            if cursor_parts:
                stmt = stmt.where(KnowledgeEdge.id > UUID(cursor_parts[0]))
            stmt = stmt.order_by(KnowledgeEdge.id.asc()).limit(limit + 1)
        else:
            stmt = stmt.limit(limit)
        rows = list((await session.execute(stmt)).scalars().all())
        next_cursor = None
        if paginate:
            rows, next_cursor = _split_page(
                rows,
                limit,
                lambda row: _encode_pull_cursor(
                    row.id,
                    scope_digest=scope_fingerprint,
                    snapshot_digest=digest,
                    snapshot_token=snapshot_token,
                    scope_revision=effective_scope_revision,
                ),
            )
        result = {
            "changes": [serialize_docs_edge(row) for row in rows],
            "tombstones": [],
            "cursor": next_cursor,
            "authoritative_count": digest_count,
        }
        if next_cursor is None:
            if include_authoritative_ids:
                if digest_rows is not None:
                    result["authoritative_ids"] = [str(row[0]) for row in digest_rows]
                else:
                    result["authoritative_ids"] = [
                        str(id_)
                        for id_ in (
                            await session.execute(
                                select(KnowledgeEdge.id).where(
                                    KnowledgeEdge.source_node_id.in_(visible_node_ids),
                                    KnowledgeEdge.target_node_id.in_(visible_node_ids),
                                )
                            )
                        ).scalars().all()
                    ]
            result["authoritative_digest"] = digest
        return _annotate_docs_page(
            result,
            snapshot_revision=digest,
            snapshot_token=snapshot_token,
            scope_revision=effective_scope_revision,
        )

    return _annotate_docs_page(
        {"changes": [], "tombstones": [], "cursor": None},
        snapshot_revision=scope_fingerprint,
        snapshot_token=snapshot_token,
        scope_revision=effective_scope_revision,
    )


# ---------------------------------------------------------------------------
# push ディスパッチャ（REST の書き込みも push もここを通す）
# ---------------------------------------------------------------------------


class DocsOperationError(Exception):
    """Docs 書き込みの入力不正・not found を表す（status_code 付き）。"""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        *,
        reason_code: str | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.reason_code = reason_code


_SOURCE_REF_MAX_ITEMS = 64
_SOURCE_REF_MAX_KEYS = 24
_SOURCE_REF_MAX_STRING = 4096
_SOURCE_REF_MAX_BYTES = 64 * 1024
_SOURCE_REF_SECRET_KEY_RE = re.compile(
    r"(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|authorization|"
    r"cookie|set-cookie|private[_-]?key|client[_-]?secret|signature|credential)",
    re.IGNORECASE,
)
_SOURCE_REF_PATH_KEY_RE = re.compile(
    r"(?:^|_)(?:path|file|filename|file_name|location|absolute_path|local_path)$",
    re.IGNORECASE,
)
_SOURCE_REF_ABSOLUTE_PATH_RE = re.compile(
    r"^(?:[A-Za-z]:[\\/]|[\\]{2}|/|~(?:[\\/]|$))"
)
_SOURCE_REF_URL_SCHEMES = {"http", "https", "memory"}
_SOURCE_REF_QUERY_SECRET_RE = re.compile(
    r"(?:token|secret|password|passwd|key|auth|signature|sig|cookie|credential)",
    re.IGNORECASE,
)


def _normalize_source_refs(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Validate optional sync provenance before it reaches a revision.

    ``DocsGraphService`` persists source refs in ``KnowledgeRevision``.  Sync
    clients are untrusted, so this boundary enforces a bounded, JSON-safe
    shape and rejects credentials or host paths rather than silently storing
    them.  Existing relative ``workspace_file`` references remain valid.
    """

    if "source_refs" not in payload:
        return None
    raw_refs = payload.get("source_refs")
    if raw_refs is None:
        return None
    if not isinstance(raw_refs, list):
        raise DocsOperationError("source_refsは配列で指定してください", status_code=400)
    if len(raw_refs) > _SOURCE_REF_MAX_ITEMS:
        raise DocsOperationError("source_refsの件数が上限を超えています", status_code=400)

    def clean(value: Any, *, key: str = "", depth: int = 0) -> Any:
        if depth > 3:
            raise DocsOperationError("source_refsの入れ子が深すぎます", status_code=400)
        if isinstance(value, str):
            if len(value) > _SOURCE_REF_MAX_STRING:
                raise DocsOperationError("source_refsの文字列が長すぎます", status_code=400)
            if any(ord(ch) < 0x20 and ch not in "\t\n\r" for ch in value):
                raise DocsOperationError("source_refsに制御文字を指定できません", status_code=400)
            if _SOURCE_REF_PATH_KEY_RE.search(key):
                path_text = value.strip()
                if _SOURCE_REF_ABSOLUTE_PATH_RE.match(path_text):
                    raise DocsOperationError("source_refsに絶対パスを指定できません", status_code=400)
                if any(part == ".." for part in re.split(r"[\\/]", path_text)):
                    raise DocsOperationError("source_refsのpath traversalは許可されません", status_code=400)
            if key.lower() == "sha256" and (
                len(value) != 64 or not re.fullmatch(r"[0-9a-fA-F]{64}", value)
            ):
                raise DocsOperationError("source_refsのsha256が不正です", status_code=400)
            is_url_key = key.lower() in {"url", "source_url", "href"}
            if is_url_key or "://" in value:
                parts = urlsplit(value)
                if parts.scheme:
                    if parts.scheme.lower() not in _SOURCE_REF_URL_SCHEMES:
                        raise DocsOperationError("source_refsのURL schemeが不正です", status_code=400)
                    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
                        raise DocsOperationError("source_refsにURL認証情報を指定できません", status_code=400)
                    for query_key, _query_value in parse_qsl(parts.query, keep_blank_values=True):
                        if _SOURCE_REF_QUERY_SECRET_RE.search(query_key):
                            raise DocsOperationError("source_refsのURL queryに秘密情報を指定できません", status_code=400)
                    scheme = parts.scheme.lower()
                    if scheme in {"http", "https"}:
                        query = urlencode(
                            sorted(
                                (query_key, query_value)
                                for query_key, query_value in parse_qsl(
                                    parts.query, keep_blank_values=True
                                )
                                if not query_key.lower().startswith("utm_")
                                and query_key.lower() not in {"fbclid", "gclid"}
                            )
                        )
                        path = parts.path.rstrip("/") or "/"
                        netloc = parts.netloc.lower()
                    else:
                        query = parts.query
                        path = parts.path
                        netloc = parts.netloc
                    # Fragments are not sent to the server and may contain
                    # OAuth/access tokens.  Persist only canonical provenance
                    # without a fragment, including harmless section anchors.
                    value = urlunsplit(
                        (scheme, netloc, path, query, "")
                    )
                elif is_url_key and value.strip():
                    raise DocsOperationError("source_refsのURL形式が不正です", status_code=400)
            return value
        if isinstance(value, float) and not math.isfinite(value):
            raise DocsOperationError("source_refsの数値が不正です", status_code=400)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, list):
            if len(value) > _SOURCE_REF_MAX_ITEMS:
                raise DocsOperationError("source_refs配列の要素数が上限を超えています", status_code=400)
            return [clean(item, key=key, depth=depth + 1) for item in value]
        if isinstance(value, dict):
            if len(value) > _SOURCE_REF_MAX_KEYS:
                raise DocsOperationError("source_refsの項目数が上限を超えています", status_code=400)
            result: dict[str, Any] = {}
            for raw_key, raw_value in value.items():
                if not isinstance(raw_key, str) or not raw_key.strip():
                    raise DocsOperationError("source_refsのkeyが不正です", status_code=400)
                key_text = raw_key.strip()
                if _SOURCE_REF_SECRET_KEY_RE.search(key_text):
                    raise DocsOperationError("source_refsに秘密情報を指定できません", status_code=400)
                result[key_text] = clean(raw_value, key=key_text, depth=depth + 1)
            return result
        raise DocsOperationError("source_refsにJSON以外の値を指定できません", status_code=400)

    normalized: list[dict[str, Any]] = []
    for raw in raw_refs:
        if not isinstance(raw, dict):
            raise DocsOperationError("source_refsの各要素はobjectで指定してください", status_code=400)
        normalized_value = clean(raw)
        assert isinstance(normalized_value, dict)
        if not normalized_value:
            raise DocsOperationError("空のsource_refsは指定できません", status_code=400)
        normalized.append(normalized_value)
    try:
        encoded = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise DocsOperationError("source_refsのJSON形式が不正です", status_code=400) from exc
    try:
        encoded_size = len(encoded.encode("utf-8"))
    except UnicodeError as exc:
        raise DocsOperationError("source_refsのUnicode形式が不正です", status_code=400) from exc
    if encoded_size > _SOURCE_REF_MAX_BYTES:
        raise DocsOperationError("source_refsのサイズが上限を超えています", status_code=400)
    return normalized


async def _ensure_docs_project_allowed(
    service: DocsGraphService,
    project_id: UUID | None,
    user_id: UUID,
    *,
    docs_library_id: UUID | None = None,
) -> None:
    if project_id is None:
        return
    project = await service.session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise DocsOperationError("Projectが見つかりません", status_code=404)
    try:
        # Unified personal-library project nodes use Project ACL directly; no
        # personal owner/share or explicit membership-row side gate is
        # required here. ``has_permission`` below handles owner/admin and
        # member roles consistently.
        allowed = await ProjectRepository.has_permission(
            service.session,
            project_id=project_id,
            user_id=user_id,
            permission="write",
        )
    except Exception:
        allowed = False
    if not allowed:
        raise DocsOperationError(
            "Projectへの書き込み権限がありません",
            status_code=403,
        )
    if is_default_inbox_project(project):
        raise DocsOperationError(
            "InboxはDocsの案件保存先にできません。実案件を指定してください。",
            status_code=409,
            reason_code="docs_business_conflict",
        )


def _parse_base_updated_at(value: Optional[str]) -> Optional[datetime]:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise DocsOperationError("Invalid base_updated_at", status_code=400) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _split_entity_id(entity_id: str) -> tuple[Optional[UUID], Optional[UUID]]:
    parts = str(entity_id or "").split(":", 1)
    return parse_uuid(parts[0]), parse_uuid(parts[1]) if len(parts) == 2 else None


async def resolve_docs_conflict_library(
    session: AsyncSession,
    *,
    user_id: UUID,
    entity_id: str,
    payload: dict[str, Any],
    read_only: bool = False,
) -> DocsLibrary | None:
    """Resolve the library used by the legacy Docs conflict projection.

    v2 conflict projection is payload-driven: project_id wins, then node_id,
    then the first composite-key component, and finally the actor's Personal
    library. Keep that precedence shared with v3. Its response read uses the
    SELECT-only path so resolving a conflict cannot initialize a library.
    """
    service = DocsGraphService(session)

    async def personal_library() -> DocsLibrary | None:
        if not read_only:
            return await service.ensure_library(user_id)
        result = await session.execute(
            select(DocsLibrary)
            .where(DocsLibrary.owner_user_id == user_id)
            .order_by(
                (DocsLibrary.name == DOCS_LIBRARY_NAME).desc(),
                DocsLibrary.created_at,
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    conflict_project = payload.get("project_id")
    if conflict_project:
        try:
            project_id = UUID(str(conflict_project))
            if read_only:
                # ensure_project_information_library requires write permission
                # and may seed/repair rows. Mirror its authorization using a
                # SELECT-only permission check before reading the canonical
                # project library.
                allowed = await ProjectRepository.has_permission(
                    session,
                    project_id=project_id,
                    user_id=user_id,
                    permission="write",
                )
                if not allowed:
                    return await personal_library()
                library = await service.get_project_information_library(project_id, user_id)
                return library if library is not None else await personal_library()
            return await service.ensure_project_information_library(project_id, user_id)
        except Exception:
            return await personal_library()

    conflict_ref = payload.get("node_id") or str(entity_id).split(":", 1)[0]
    try:
        conflict_node = await session.get(KnowledgeNode, UUID(str(conflict_ref)))
    except (TypeError, ValueError):
        conflict_node = None
    if conflict_node is not None:
        return await session.get(DocsLibrary, conflict_node.docs_library_id)
    return await personal_library()


async def docs_composite_response_readable(
    session: AsyncSession,
    *,
    user_id: UUID,
    table: str,
    entity_id: str,
    docs_library_id: UUID,
) -> bool:
    """Check the existing Docs ACL for a composite response and its target.

    A hidden composite must not turn the parent's mutation clock into a
    tombstone version. The parent, tag/field definition, and any linked target
    node must all be readable in the selected library.
    """
    if table not in {"knowledge_node_supertags", "knowledge_field_values"}:
        return False
    node_id, target_id = _split_entity_id(entity_id)
    if node_id is None or target_id is None:
        return False
    node = await session.get(KnowledgeNode, node_id)
    if (
        node is None
        or node.docs_library_id != docs_library_id
        or not await can_read_node(session, node, user_id, include_archived=True)
    ):
        return False
    if table == "knowledge_node_supertags":
        tag = await session.get(KnowledgeSupertag, target_id)
        return tag is not None and tag.docs_library_id == docs_library_id

    field = await session.get(KnowledgeField, target_id)
    if field is None or field.docs_library_id != docs_library_id:
        return False
    row = await session.get(KnowledgeFieldValue, {"node_id": node_id, "field_id": target_id})
    return row is None or row.target_node_id is None or await can_read_node(
        session, row.target_node_id, user_id, include_archived=True
    )


async def load_current_docs_entity(
    session: AsyncSession,
    *,
    docs_library_id: UUID,
    table: str,
    entity_id: str,
    for_update: bool = False,
    user_id: UUID | None = None,
) -> Optional[dict[str, Any]]:
    """競合応答用に、サーバーの現在値と版を返す。"""
    if table == "knowledge_nodes":
        row = (
            await session.get(
                KnowledgeNode,
                parse_uuid(entity_id),
                with_for_update=for_update,
                # ACL preflight may have loaded an older ORM snapshot before
                # a concurrent update. Compare the version that won the lock.
                populate_existing=for_update,
            )
            if parse_uuid(entity_id)
            else None
        )
        if row is not None and row.docs_library_id == docs_library_id and (
            user_id is None
            or await can_read_node(
                session,
                row,
                user_id,
                include_archived=True,
            )
        ):
            return serialize_docs_node(row)
        return {"id": entity_id, "deleted": True, "updated_at": None}
    if table == "knowledge_supertags":
        row = (
            await session.get(
                KnowledgeSupertag,
                parse_uuid(entity_id),
                with_for_update=for_update,
            )
            if parse_uuid(entity_id)
            else None
        )
        if row is not None and row.docs_library_id == docs_library_id:
            if user_id is not None:
                library = await session.get(DocsLibrary, docs_library_id)
                if library is None:
                    return {"id": entity_id, "deleted": True, "updated_at": None}
                if not await library_can_read(session, library, user_id):
                    linked = await session.scalar(
                        select(KnowledgeNodeSupertag.node_id)
                        .join(
                            KnowledgeNode,
                            KnowledgeNode.id == KnowledgeNodeSupertag.node_id,
                        )
                        .where(
                            KnowledgeNodeSupertag.supertag_id == row.id,
                            docs_readable_node_predicate(
                                KnowledgeNode,
                                docs_library_id=docs_library_id,
                                user_id=user_id,
                                library_owner_id=getattr(library, "owner_user_id", None),
                            ),
                        )
                        .limit(1)
                    )
                    if linked is None:
                        return {"id": entity_id, "deleted": True, "updated_at": None}
            return serialize_docs_supertag(row)
        return {"id": entity_id, "deleted": True, "updated_at": None}
    first, second = _split_entity_id(entity_id)
    if first is None or second is None:
        return None
    if table == "knowledge_node_supertags":
        node = await session.get(KnowledgeNode, first, with_for_update=for_update)
        tag = await session.get(KnowledgeSupertag, second)
        row = await session.get(
            KnowledgeNodeSupertag,
            {"node_id": first, "supertag_id": second},
            with_for_update=for_update,
        )
        if (
            node is not None
            and node.docs_library_id == docs_library_id
            and tag is not None
            and tag.docs_library_id == docs_library_id
            and row is not None
            and (user_id is None or await can_read_node(session, node, user_id, include_archived=True))
        ):
            return serialize_docs_node_supertag(row)
        return {
            "node_id": str(first),
            "supertag_id": str(second),
            "deleted": True,
            # 関連行自体に版がない時の削除版。同期書き込みは親ノードを
            # touch するため、古い端末の再作成を拒否できる。
            "updated_at": _iso(node.updated_at) if node is not None else None,
        }
    if table == "knowledge_field_values":
        # A missing value cannot itself be locked. Serialize first writes on
        # its parent, then read the winning row in a separate statement. ACL
        # checks may have loaded both objects before the lock was available.
        node = await session.get(
            KnowledgeNode, first, with_for_update=for_update, populate_existing=for_update,
        )
        field = await session.get(KnowledgeField, second)
        row = await session.get(
            KnowledgeFieldValue,
            {"node_id": first, "field_id": second},
            with_for_update=for_update,
            populate_existing=for_update,
        )
        if (
            node is not None
            and node.docs_library_id == docs_library_id
            and field is not None
            and field.docs_library_id == docs_library_id
            and row is not None
            and (user_id is None or await can_read_node(session, node, user_id, include_archived=True))
            and (
                user_id is None
                or row.target_node_id is None
                or await can_read_node(
                    session,
                    row.target_node_id,
                    user_id,
                    include_archived=True,
                )
            )
        ):
            return serialize_docs_field_value(row)
        return {
            "node_id": str(first),
            "field_id": str(second),
            "deleted": True,
            "updated_at": _iso(node.updated_at) if node is not None else None,
        }
    return None


async def ensure_docs_operation_is_fresh(
    session: AsyncSession,
    *,
    docs_library_id: UUID,
    table: str,
    action: str,
    entity_id: str,
    base_updated_at: Optional[str],
    require_base_version: bool = False,
    user_id: UUID | None = None,
    expected_field_exists: bool | None = None,
) -> None:
    """端末時計ではなく、サーバー行のupdated_atを基準に楽観ロックする。"""
    base = _parse_base_updated_at(base_updated_at)
    if expected_field_exists is not None:
        if table != "knowledge_field_values" or expected_field_exists != (base is not None):
            raise DocsOperationError("Invalid field precondition", status_code=400)
        require_base_version = True
    if base is None and not require_base_version:
        return
    entity = await load_current_docs_entity(
        session,
        docs_library_id=docs_library_id,
        table=table,
        entity_id=entity_id,
        for_update=require_base_version or base is not None,
        user_id=user_id,
    )
    if expected_field_exists is not None:
        # A REST editor compares the field itself, never the parent/tombstone
        # clock used by sync. An unreadable reference is not an empty field.
        exists = bool(entity and not entity.get("deleted"))
        if (
            not entity
            or exists != expected_field_exists
            or (exists and not entity.get("updated_at"))
            or (
                not exists and user_id is not None
                and not await docs_composite_response_readable(
                    session, user_id=user_id, table=table, entity_id=entity_id,
                    docs_library_id=docs_library_id,
                )
            )
        ):
            raise DocsOperationError(
                "属性が変更されています。最新の内容を確認してください。",
                status_code=409, reason_code="docs_cas_stale",
            )
    if not entity:
        return
    deleted = entity.get("deleted") is True
    if base is None:
        if deleted and action in ("create", "update"):
            return
        if deleted and action == "delete":
            return
        if deleted:
            raise DocsOperationError(
                "Docs entity was deleted on the server",
                status_code=409,
            )
        if not require_base_version:
            return
        raise DocsOperationError(
            "Docs base_updated_at is required for an existing entity",
            status_code=409,
            reason_code="docs_base_missing",
        )
    current = _parse_base_updated_at(entity.get("updated_at"))
    if deleted and action == "delete":
        return
    if current is None and deleted:
        raise DocsOperationError(
            "Docs entity was deleted on the server",
            status_code=409,
        )
    if current != base and (
        current is not None or (table == "knowledge_nodes" and require_base_version)
    ):
        raise DocsOperationError(
            "Docs entity was updated on the server",
            status_code=409,
            reason_code="docs_cas_stale",
        )


async def _get_node(service: DocsGraphService, docs_library_id: UUID, ref: str) -> KnowledgeNode:
    try:
        return await service.resolve_node(
            docs_library_id=docs_library_id, ref=str(ref), allow_archived=True
        )
    except ValueError as exc:
        raise DocsOperationError(str(exc), status_code=404) from exc


async def _active_project_pointer(
    session: AsyncSession,
    node_id: UUID,
    *,
    for_update: bool = True,
) -> Project | None:
    """Return the live Project reverse-pointer for a Docs node.

    ``projects.knowledge_node_id`` is denormalized identity metadata.  Generic
    Docs mutations lock and inspect it immediately before dispatch so an
    owner cannot archive/move/delete the canonical root through the offline
    sync path while a Project API operation is concurrently repairing it.
    """

    stmt = (
        select(Project)
        .where(
            Project.knowledge_node_id == node_id,
        )
        .limit(1)
    )
    if for_update:
        stmt = stmt.with_for_update()
    stmt = stmt.limit(2)
    result = await session.execute(stmt)
    pointer_rows = result.scalars().all()
    if len(pointer_rows) > 1:
        raise DocsOperationError(
            "複数のProjectが同じDocs nodeを参照しているため操作を中止しました",
            status_code=409,
            reason_code="docs_business_conflict",
        )
    return pointer_rows[0] if pointer_rows else None


async def _load_canonical_project_node(
    service: DocsGraphService,
    project_id: UUID,
) -> KnowledgeNode:
    """Load the already-initialized canonical Project Information node.

    This is a read-only validator used by generic parent/move checks.  Create
    callers must use ``ensure_project_information_doc`` first; generic update
    and reparent paths must never repair a stale pointer as a side effect.
    """

    from ..services.docs_workspace import get_project_docs_library

    project = await service.session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise DocsOperationError("Projectが見つかりません", status_code=404)
    library = await get_project_docs_library(
        service.session,
        project_id=project_id,
        actor_user_id=None,
    )
    pointer_id = project.knowledge_node_id
    node = await service.session.get(KnowledgeNode, pointer_id) if pointer_id else None
    if (
        library is None
        or node is None
        or node.docs_library_id != library.id
        or str(getattr(library, "library_type", "personal") or "personal").lower()
        != "personal"
        or library.owner_user_id != project.owner_id
        or node.project_id != project_id
        or node.archived_at is not None
        or node.system_key != f"project_information:{project_id}"
        or node.parent_id is None
        or node.root_page_id != node.parent_id
    ):
        raise DocsOperationError(
            "Project Docsのcanonical rootが未初期化または不正です",
            status_code=409,
            reason_code="docs_business_conflict",
        )
    return node


async def _ensure_canonical_project_parent(
    service: DocsGraphService,
    *,
    project_id: UUID,
    user_id: UUID,
    docs_library_id: UUID,
) -> KnowledgeNode:
    """Ensure the dedicated Project Information parent for generic create."""

    await _ensure_docs_project_allowed(
        service,
        project_id,
        user_id,
        docs_library_id=docs_library_id,
    )
    from ..services.project_information_docs import ensure_project_information_doc

    project = await service.session.get(Project, project_id)
    if project is None:
        raise DocsOperationError("Projectが見つかりません", status_code=404)
    try:
        node = await ensure_project_information_doc(
            service.session,
            project=project,
            user_id=user_id,
        )
    except PermissionError as exc:
        raise DocsOperationError(str(exc), status_code=403) from exc
    except ValueError as exc:
        raise DocsOperationError(
            str(exc),
            status_code=409,
            reason_code="docs_business_conflict",
        ) from exc
    if node.docs_library_id != docs_library_id:
        raise DocsOperationError(
            "Project Docsは案件所有者のPersonal Docs Libraryに限られます",
            status_code=400,
        )
    return await _load_canonical_project_node(service, project_id)


async def _validate_project_parent(
    service: DocsGraphService,
    *,
    parent: KnowledgeNode,
    project_id: UUID,
    docs_library_id: UUID,
    canonical_root: KnowledgeNode | None = None,
) -> KnowledgeNode:
    """Require a parent to be inside the project's canonical subtree."""

    canonical_root = canonical_root or await _load_canonical_project_node(
        service,
        project_id,
    )
    if (
        parent.docs_library_id != docs_library_id
        or parent.project_id != project_id
        or parent.archived_at is not None
        or (
            parent.id != canonical_root.id
            and parent.root_page_id != canonical_root.root_page_id
        )
    ):
        raise DocsOperationError(
            "指定された親nodeはProject Docsの正規サブツリーではありません",
            status_code=400,
        )
    return canonical_root


def _is_unscoped_navigation_parent(parent: KnowledgeNode) -> bool:
    """Return whether a null-project create would target a navigation shell.

    Personal ``案件情報`` and legacy ``Home`` roots are metadata shells, not
    ordinary user document containers.  A null ``project_id`` must not be
    used to smuggle arbitrary Docs below either shell; Project creates are
    routed to their canonical project root instead.
    """

    system_key = str(getattr(parent, "system_key", "") or "").strip().casefold()
    if system_key in {"project_information_root", "home"}:
        return True
    # Historical Home/hub rows may predate system_key.  Limit title matching
    # to a top-level root so an ordinary child document named "Home" remains
    # a valid Personal container.
    if getattr(parent, "parent_id", None) is None:
        title = str(getattr(parent, "title", "") or "").strip().casefold()
        if title in {"home", "案件情報", "案件情報ハブ", "project information"}:
            return True
    return False


async def _touch_docs_child_version(
    service: DocsGraphService,
    node: KnowledgeNode,
    user_id: UUID,
) -> None:
    """関連行の削除後にも比較できる、親ノード由来のサーバー版を発行する。"""
    node.updated_by = user_id
    node.updated_at = datetime.utcnow()
    await service.session.flush()


async def _update_app_readme_from_docs(
    service: DocsGraphService,
    *,
    node: KnowledgeNode,
    user_id: UUID,
    payload: dict[str, Any],
    readme_lock_held: bool,
) -> dict[str, Any]:
    """Write the canonical README when an app_readme Docs node is edited.

    呼出元（``apply_docs_operation``）が ``app_operation_lock`` を保持している
    ことが前提。この関数自身は lock を取得しない。
    """
    from ..memory.models import App
    from ..services.app_git_service import AppGitError, AppGitService
    from ..services.app_service import AppAccessError, AppService
    from ..services.app_storage import get_workspaces_root, resolve_app_file, sha256_file

    if not readme_lock_held:
        raise RuntimeError("app_readme update requires caller-held app_operation_lock")

    # ロック path を決める root と、実際に触る README の root がずれると
    # 排他が静かに壊れる（別ロックで同じファイルを触る最悪形）。この操作で
    # 使う実効 root をここで 1 度だけ確定し、以降のすべての App 呼び出しへ
    # 同じ値を渡す。``service.workspace_root`` が未設定なら既定 root を解決する。
    workspace_root = get_workspaces_root(getattr(service, "workspace_root", None))

    body_json = payload.get("body_json")
    markdown = body_json.get("markdown") if isinstance(body_json, dict) else None
    if not isinstance(markdown, str):
        raise DocsOperationError(
            "app_readme の編集には body_json.markdown が必要です",
            status_code=400,
        )
    app = await service.session.scalar(select(App).where(App.id == node.app_id).limit(1))
    if app is None:
        raise DocsOperationError("App READMEの正本が見つかりません", status_code=404)
    try:
        await AppService(workspace_root=workspace_root).require_permission(
            service.session,
            app,
            user_id=user_id,
            required="developer",
        )
    except AppAccessError as exc:
        raise DocsOperationError(str(exc), status_code=403) from exc
    readme_path = resolve_app_file(app.id, "README.md", workspace_root=workspace_root)
    # 冪等判定: README.md が既に要求内容と同一なら（DB commit 失敗後の再送など）、
    # 書込みと checkpoint を行わず Node だけを README に揃える。
    requested_hash = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    if readme_path.exists() and sha256_file(readme_path) == requested_hash:
        await AppService(workspace_root=workspace_root).sync_readme_to_node(
            service.session, app, user_id
        )
        return serialize_docs_node(node)
    current_hash = sha256_file(readme_path) if readme_path.exists() else None
    props = node.display_props if isinstance(node.display_props, dict) else {}
    expected_hash = props.get("app_readme_sha256")
    if not expected_hash:
        previous = node.body_json if isinstance(node.body_json, dict) else {}
        previous_markdown = previous.get("markdown")
        if isinstance(previous_markdown, str):
            expected_hash = hashlib.sha256(previous_markdown.encode("utf-8")).hexdigest()
    if expected_hash and current_hash != expected_hash:
        raise DocsOperationError(
            "README.mdがDocsの編集開始後に変更されています。先に競合を解決してください",
            status_code=409,
            reason_code="docs_business_conflict",
        )
    # README.md が正本、Docs Node は同期ビュー。
    # Node同期 / checkpoint のどちらかが失敗したら、書き込み前の README を
    # 復元してから例外を投げる。ファイルだけ新しく Git と Docs が旧い、
    # という中途半端な状態を残さないための補償処理。
    previous_bytes = readme_path.read_bytes() if readme_path.exists() else None
    readme_path.parent.mkdir(parents=True, exist_ok=True)
    readme_path.write_text(markdown, encoding="utf-8", newline="\n")
    try:
        await AppService(workspace_root=workspace_root).sync_readme_to_node(
            service.session, app, user_id
        )
        try:
            AppGitService(workspace_root=workspace_root).checkpoint(
                app.id, "DocsからApp READMEを更新", actor=str(user_id)
            )
        except AppGitError as exc:
            raise DocsOperationError(
                f"App READMEのGit checkpointに失敗しました: {exc}", status_code=503
            ) from exc
    except BaseException:
        _restore_app_readme(readme_path, previous_bytes)
        raise
    return serialize_docs_node(node)


def _restore_app_readme(readme_path: Path, previous_bytes: bytes | None) -> None:
    """README.md を書き込み前の状態へ戻す。復元自体の失敗はログに残すだけにする。"""
    try:
        if previous_bytes is None:
            readme_path.unlink(missing_ok=True)
        else:
            readme_path.write_bytes(previous_bytes)
    except OSError:
        logger.exception("App READMEの復元に失敗しました: %s", readme_path)


async def apply_docs_operation(
    session: AsyncSession,
    service: DocsGraphService,
    *,
    user_id: UUID,
    docs_library_id: UUID | None = None,
    workspace_id: UUID | None = None,
    table: str,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
    base_updated_at: Optional[str] = None,
    require_base_version: bool = False,
    expected_field_exists: bool | None = None,
    commit: bool = True,
    held_app_lock: UUID | None = None,
    outcome: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Docs 書き込みの単一入口。派生更新は DocsGraphService に委譲し、commit まで行う。

    戻り値はシリアライズ済み entity。REST/push で共有する（ロジック二重化ゼロ）。
    ``commit=False`` では commit せず flush だけを行う。App README 更新では
    ``app_operation_lock`` を commit（または flush）完了まで保持する。
    """
    payload = payload or {}
    if docs_library_id is None:
        docs_library_id = workspace_id
    if docs_library_id is None:
        raise ValueError("docs_library_id is required")

    readme_app_id: UUID | None = None
    if (
        table == "knowledge_nodes"
        and action in ("update", "delete")
        and "body_json" in payload
    ):
        readme_node_id = parse_uuid(entity_id)
        if readme_node_id is not None:
            readme_row = (
                await session.execute(
                    select(KnowledgeNode.node_type, KnowledgeNode.app_id).where(
                        KnowledgeNode.id == readme_node_id
                    )
                )
            ).first()
            if (
                readme_row is not None
                and readme_row.node_type == "app_readme"
                and readme_row.app_id is not None
            ):
                readme_app_id = readme_row.app_id

    operation_kwargs = dict(
        user_id=user_id,
        docs_library_id=docs_library_id,
        table=table,
        action=action,
        entity_id=entity_id,
        payload=payload,
        base_updated_at=base_updated_at,
        require_base_version=require_base_version,
        expected_field_exists=expected_field_exists,
        commit=commit,
        outcome=outcome,
    )
    if readme_app_id is None:
        return await _apply_docs_operation_locked(
            session, service, readme_lock_held=False, **operation_kwargs
        )
    if held_app_lock == readme_app_id:
        return await _apply_docs_operation_locked(
            session, service, readme_lock_held=True, **operation_kwargs
        )
    if not commit:
        raise RuntimeError("app_readme update requires caller-held app_operation_lock")
    from ..services.app_operation_lock import app_operation_lock
    from ..services.app_storage import get_workspaces_root

    effective_root = get_workspaces_root(getattr(service, "workspace_root", None))
    async with app_operation_lock(readme_app_id, workspace_root=effective_root):
        return await _apply_docs_operation_locked(
            session, service, readme_lock_held=True, **operation_kwargs
        )


async def _apply_docs_operation_locked(
    session: AsyncSession,
    service: DocsGraphService,
    *,
    user_id: UUID,
    docs_library_id: UUID,
    table: str,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
    base_updated_at: Optional[str],
    require_base_version: bool,
    expected_field_exists: bool | None,
    commit: bool,
    readme_lock_held: bool,
    outcome: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``apply_docs_operation`` の本体（ACL 確認・鮮度確認・適用・serialize・commit）。"""
    # Authorization is checked immediately before dispatch, in the same
    # transaction as the mutation. Individual graph methods repeat the check
    # after locking/refreshing the target row to close revoke-vs-write races.
    await _assert_docs_operation_acl(
        session,
        docs_library_id=docs_library_id,
        table=table,
        action=action,
        entity_id=entity_id,
        payload=payload,
        user_id=user_id,
    )

    # For linked Task properties the Task row owns both value and version.
    # Let its writer lock Project then Task in the normal order. A missing
    # knowledge_field_values row is never permission to overwrite that Task.
    task_field = None
    task_version = None
    if table == "knowledge_field_values" and expected_field_exists is not None:
        _, field_id = _split_entity_id(entity_id)
        field = await session.get(KnowledgeField, field_id) if field_id else None
        if field is not None and field.docs_library_id == docs_library_id and field.system_key in TASK_FIELD_TO_TASK_UPDATE:
            task_field = field
            task_version = _parse_base_updated_at(base_updated_at)
            if not expected_field_exists or task_version is None:
                raise DocsOperationError(
                    "Taskの属性を再取得してください。", status_code=409, reason_code="docs_cas_stale",
                )
    if table == "knowledge_nodes" and action == "update" and "query_json" in payload:
        require_base_version = True
    if task_field is None:
        await ensure_docs_operation_is_fresh(
            session,
            docs_library_id=docs_library_id,
            table=table,
            action=action,
            entity_id=entity_id,
            base_updated_at=base_updated_at,
            require_base_version=require_base_version,
            user_id=user_id,
            expected_field_exists=expected_field_exists,
        )

    if table == "knowledge_nodes":
        result = await _apply_node_operation(
            service, docs_library_id=docs_library_id, user_id=user_id,
            action=action, entity_id=entity_id, payload=payload,
            readme_lock_held=readme_lock_held,
            outcome=outcome,
        )
    elif table == "knowledge_node_supertags":
        result = await _apply_node_supertag_operation(
            service, docs_library_id=docs_library_id, user_id=user_id,
            action=action, entity_id=entity_id, payload=payload,
        )
    elif table == "knowledge_field_values":
        result = await _apply_field_value_operation(
            service, session, docs_library_id=docs_library_id, user_id=user_id,
            action=action, entity_id=entity_id, payload=payload,
            task_field=task_field, task_version=task_version,
        )
    elif table == "knowledge_supertags":
        result = await _apply_supertag_operation(
            service, docs_library_id=docs_library_id, user_id=user_id,
            action=action, entity_id=entity_id, payload=payload,
        )
    else:
        raise DocsOperationError(f"Unsupported docs table: {table}", status_code=400)

    if not readme_lock_held:
        return await _finish_docs_operation(
            session,
            result,
            table=table,
            entity_id=entity_id,
            user_id=user_id,
            commit=commit,
        )
    # README.md / Git には既に編集が入っている。以降の失敗をドメインの拒否
    # （DocsOperationError）として記録しないよう RuntimeError に変換する。
    try:
        return await _finish_docs_operation(
            session,
            result,
            table=table,
            entity_id=entity_id,
            user_id=user_id,
            commit=commit,
        )
    except DocsOperationError as exc:
        raise RuntimeError("docs post-readme step failed") from exc


async def _finish_docs_operation(
    session: AsyncSession,
    result: dict[str, Any],
    *,
    table: str,
    entity_id: str,
    user_id: UUID,
    commit: bool,
) -> dict[str, Any]:
    # Push responses use the same ACL metadata as pull responses.  Without
    # this enrichment a successful offline mutation would overwrite the
    # mobile row's source/access/read_only fields with the legacy serializer's
    # nulls, allowing edits to continue after a share is revoked.
    if table == "knowledge_nodes":
        node_id = parse_uuid(result.get("id") if isinstance(result, dict) else None)
        if node_id is None:
            node_id = parse_uuid(entity_id)
        if node_id is not None:
            node_row = await session.get(KnowledgeNode, node_id)
            node_workspace = (
                await session.get(DocsLibrary, node_row.docs_library_id)
                if node_row is not None
                else None
            )
            if node_row is not None and node_workspace is not None:
                result = await serialize_docs_node_for_sync(
                    session,
                    node_row,
                    library=node_workspace,
                    user_id=user_id,
                )

    if commit:
        await session.commit()
    else:
        await session.flush()
    return result


async def _assert_docs_operation_acl(
    session: AsyncSession,
    *,
    docs_library_id: UUID,
    table: str,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
    user_id: UUID,
) -> None:
    """Fail closed before a Docs mutation can touch any derived row."""

    library = await session.get(DocsLibrary, docs_library_id)
    if library is None:
        raise DocsOperationError("Docs library not found", status_code=404)

    if table == "knowledge_nodes" and action == "create":
        requested_project_id = parse_uuid(payload.get("project_id"))
        if (
            "project_id" in payload
            and payload.get("project_id") not in (None, "")
            and requested_project_id is None
        ):
            raise DocsOperationError("Invalid project_id", status_code=400)
        parent_id = parse_uuid(payload.get("parent_id"))
        if parent_id is not None:
            parent = await session.get(KnowledgeNode, parent_id)
            if parent is None or parent.docs_library_id != docs_library_id:
                raise DocsOperationError("親nodeが見つかりません", status_code=404)
            if not await can_write_node(session, parent, user_id, library=library):
                raise DocsOperationError("Docs nodeへの書き込み権限がありません", status_code=403)
            if requested_project_id is None and _is_unscoped_navigation_parent(parent):
                raise DocsOperationError(
                    "Project未指定のDocs nodeはPersonalのプロジェクトルート/Home配下に作成できません",
                    status_code=400,
                )
        elif requested_project_id is not None:
            # An explicit Project create without a parent is routed through the
            # dedicated Project Information ensure path by
            # ``_ensure_canonical_project_parent``.  Do not require owner-only
            # Personal-library write access at this generic ACL gate.
            project = await session.get(Project, requested_project_id)
            if project is None or project.deleted_at is not None:
                raise DocsOperationError("Projectが見つかりません", status_code=404)
            try:
                allowed = await ProjectRepository.has_permission(
                    session,
                    project_id=requested_project_id,
                    user_id=user_id,
                    permission="write",
                )
            except Exception:
                allowed = False
            if not allowed:
                raise DocsOperationError("Projectへの書き込み権限がありません", status_code=403)
            if is_default_inbox_project(project):
                raise DocsOperationError(
                    "InboxはDocsの案件保存先にできません。実案件を指定してください。",
                    status_code=409,
                    reason_code="docs_business_conflict",
                )
        elif not await library_can_write(session, library, user_id):
            raise DocsOperationError("Docs workspaceへの書き込み権限がありません", status_code=403)
        return

    node_id: UUID | None = None
    if table == "knowledge_nodes":
        node_id = parse_uuid(entity_id)
    elif table in {"knowledge_node_supertags", "knowledge_field_values"}:
        node_id = parse_uuid(payload.get("node_id")) or _split_entity_id(entity_id)[0]
    if node_id is not None:
        node = await session.get(KnowledgeNode, node_id)
        if node is None or node.docs_library_id != docs_library_id:
            raise DocsOperationError("Docs node not found", status_code=404)
        if not await can_write_node(
            session,
            node,
            user_id,
            library=library,
            include_archived=True,
        ):
            raise DocsOperationError("Docs nodeへの書き込み権限がありません", status_code=403)
        return

    # Supertag definitions are library-scoped metadata. Keep them behind
    # the library/project write ACL even when no node is supplied.
    if table == "knowledge_supertags" and action == "create":
        if not await library_can_write(session, library, user_id):
            raise DocsOperationError("Docs workspaceへの書き込み権限がありません", status_code=403)
        return

    raise DocsOperationError("Docs entity not found", status_code=404)


def _validated_search_query(node: KnowledgeNode, value: Any) -> dict[str, Any]:
    """Preserve opaque conditions while editing the supported predicates on a user search."""
    if node.node_type != "search" or node.system_key or node.archived_at is not None:
        raise DocsOperationError("このページの検索条件は変更できません。", status_code=409)
    old = node.query_json or {}
    if not isinstance(value, dict) or not isinstance(old, dict):
        raise DocsOperationError("検索条件を確認してください。", status_code=400)
    clauses = value.get("and")
    if (
        not isinstance(clauses, list) or len(clauses) > 100
        or len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 65536
        or {k:v for k,v in value.items() if k != "and"} != {k:v for k,v in old.items() if k != "and"}
    ):
        raise DocsOperationError("検索条件の形式または長さを確認してください。", status_code=400)

    def protected(parts: list[Any]) -> list[Any]:
        # Preserve unknown clauses verbatim. For an editable clause with extra
        # metadata, only the predicate itself may change, in its original slot.
        keep = []
        for index, part in enumerate(parts):
            keys: set[str] = set()
            if isinstance(part, dict) and len({"tag", "text", "field_id"} & part.keys()) == 1:
                if isinstance(part.get("text"), str):
                    keys = {"text"}
                elif isinstance(part.get("tag"), str):
                    keys = {"tag"}
                elif isinstance(part.get("field_id"), str) and parse_uuid(part["field_id"]):
                    if part.get("op") in ("is_set", "not_set") and "value" not in part:
                        keys = {"field_id", "op"}
                    elif part.get("op") in ("contains", "=", "!=", ">", "<", ">=", "<=") and isinstance(
                        part.get("value"), (str, int, float, bool)
                    ):
                        keys = {"field_id", "op", "value"}
            if not keys:
                keep.append(("opaque", part))
            elif extra := {k: v for k, v in part.items() if k not in keys}:
                keep.append((index, sorted(keys - {"value"}), extra))
        return keep

    original = old.get("and", [])
    if not isinstance(original, list) or protected(clauses) != protected(original):
        raise DocsOperationError("未対応の検索条件は変更できません。", status_code=400)
    return value


async def _apply_node_operation(
    service: DocsGraphService,
    *,
    docs_library_id: UUID,
    user_id: UUID,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
    readme_lock_held: bool = False,
    outcome: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Provenance is optional, but when supplied it is persisted on the
    # resulting KnowledgeRevision.  Validate once at the mutation boundary so
    # recursive archive→update operations use the same sanitized shape.
    source_refs = _normalize_source_refs(payload)

    async def assert_generic_allowed(node: KnowledgeNode, tool_name: str) -> None:
        from ..services.managed_docs_policy import assert_managed_docs_tree_mutation_allowed

        try:
            await assert_managed_docs_tree_mutation_allowed(
                service.session, node, tool_name=tool_name
            )
        except PermissionError as exc:
            raise DocsOperationError(str(exc), status_code=403) from exc

    if action == "create":
        node_id = parse_uuid(payload.get("id")) or parse_uuid(entity_id)
        title = str(payload.get("title") or "")
        node_type = str(payload.get("node_type") or "node")
        # Validate the full blank discriminator before resolving parents or
        # project roots.  Only an ordinary ``node`` with the canonical
        # paragraph marker may carry an empty title.
        try:
            body_json = normalize_docs_body_json(payload.get("body_json"))
        except ValueError as exc:
            raise DocsOperationError(str(exc), status_code=400) from exc
        explicit_blank = is_explicit_blank_paragraph(title, body_json, node_type)
        if not title.strip() and not explicit_blank:
            raise DocsOperationError("空行はDocs nodeとして保存できません", status_code=400)
        parent = None
        parent_ref = payload.get("parent_id")
        requested_project_id = parse_uuid(payload.get("project_id"))
        if requested_project_id is not None:
            requested_project = await service.session.get(Project, requested_project_id)
            if requested_project is not None and bool(getattr(requested_project, "is_completed", False)):
                raise DocsOperationError(
                    "完了済みProjectのDocsには新しいnodeを作成できません",
                    status_code=409,
                    reason_code="docs_business_conflict",
                )
        if (
            "project_id" in payload
            and payload.get("project_id") not in (None, "")
            and requested_project_id is None
        ):
            raise DocsOperationError("Invalid project_id", status_code=400)
        canonical_project_root: KnowledgeNode | None = None
        if parent_ref:
            parent = await _get_node(service, docs_library_id, parent_ref)
            if parent.archived_at is not None:
                raise DocsOperationError(
                    "アーカイブ済みnodeの下には作成できません",
                    status_code=409,
                    reason_code="docs_business_conflict",
                )
            await assert_generic_allowed(parent, "docs_rest_create")
        if requested_project_id is not None:
            # Explicit Project creates always resolve the canonical Project
            # Information parent first.  This mirrors the Next route's
            # dedicated ensure path and prevents a caller from attaching
            # Project B content to a Personal/Home hub or Project A subtree.
            canonical_project_root = await _ensure_canonical_project_parent(
                service,
                project_id=requested_project_id,
                user_id=user_id,
                docs_library_id=docs_library_id,
            )
            if parent is None:
                parent = canonical_project_root
            elif parent.project_id != requested_project_id:
                raise DocsOperationError(
                    "親nodeと異なるProjectには関連付けられません",
                    status_code=400,
                )
            await _validate_project_parent(
                service,
                parent=parent,
                project_id=requested_project_id,
                docs_library_id=docs_library_id,
                canonical_root=canonical_project_root,
            )
            effective_project_id = requested_project_id
        elif parent is not None and parent.project_id is not None:
            # Omitting project_id is allowed only when inheriting an existing
            # canonical Project subtree parent, never when selecting an
            # arbitrary same-library Project-looking node.
            await _ensure_docs_project_allowed(
                service,
                parent.project_id,
                user_id,
                docs_library_id=docs_library_id,
            )
            await _validate_project_parent(
                service,
                parent=parent,
                project_id=parent.project_id,
                docs_library_id=docs_library_id,
            )
            effective_project_id = parent.project_id
        elif parent is not None and _is_unscoped_navigation_parent(parent):
            raise DocsOperationError(
                "Project未指定のDocs nodeはPersonalのプロジェクトルート/Home配下に作成できません",
                status_code=400,
            )
        else:
            effective_project_id = None
        await _ensure_docs_project_allowed(
            service,
            effective_project_id,
            user_id,
            docs_library_id=docs_library_id,
        )
        try:
            node = await service.create_node(
                docs_library_id=docs_library_id,
                user_id=user_id,
                title=title,
                parent=parent,
                project_id=effective_project_id,
                body_json=body_json,
                node_type=node_type,
                sort_order=payload.get("sort_order"),
                node_id=node_id,
                day_date=_parse_date(payload.get("day_date")),
                source_refs=source_refs,
            )
        except ValueError as exc:
            raise DocsOperationError(str(exc), status_code=400) from exc
        description = payload.get("description")
        if description is not None:
            node.description = str(description)[:200000]
            await service.session.flush()
        return serialize_docs_node(node)

    if action == "delete":
        node = await _get_node(service, docs_library_id, entity_id)
        identity_system_key = str(getattr(node, "system_key", "") or "").strip()
        if (
            identity_system_key == "project_information_root"
            or identity_system_key.startswith("project_information:")
            or await _active_project_pointer(service.session, node.id)
        ):
            raise DocsOperationError(
                "案件情報の正本/stale nodeは通常のDocs操作でアーカイブ/削除できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        await assert_generic_allowed(node, "docs_rest_archive")
        serialized = serialize_docs_node(node)
        deleted_ids = await service.delete_subtree_permanently(root=node, user_id=user_id)
        return {**serialized, "deleted": True, "deleted_ids": [str(nid) for nid in deleted_ids]}

    if action == "archive":
        node = await _get_node(service, docs_library_id, entity_id)
        identity_system_key = str(getattr(node, "system_key", "") or "").strip()
        if (
            identity_system_key == "project_information_root"
            or identity_system_key.startswith("project_information:")
            or await _active_project_pointer(service.session, node.id)
        ):
            raise DocsOperationError(
                "案件情報の正本/stale nodeは通常のDocs操作でアーカイブ/削除できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        await assert_generic_allowed(node, "docs_rest_archive")
        # オフラインで update → archive が統合された場合も、更新内容を先に
        # 同じサーバー版へ適用してからアーカイブする。
        if payload:
            await _apply_node_operation(
                service,
                docs_library_id=docs_library_id,
                user_id=user_id,
                action="update",
                entity_id=entity_id,
                payload=payload,
                readme_lock_held=readme_lock_held,
                outcome=outcome,
            )
            if readme_lock_held:
                # README.md / Git / Node は既に更新済み。archive 部分の拒否は
                # savepoint だけを戻し、README 更新の DB 効果は残す。
                try:
                    async with service.session.begin_nested():
                        node = await _get_node(service, docs_library_id, entity_id)
                        await service.archive_subtree(root=node, user_id=user_id)
                except (DocsOperationError, PermissionError, ValueError) as exc:
                    if isinstance(exc, DocsOperationError):
                        status = exc.status_code
                    elif isinstance(exc, PermissionError):
                        status = 403
                    else:
                        status = 409
                    if outcome is None:
                        raise RuntimeError("docs archive failed after readme update") from exc
                    outcome["archive_rejected_status"] = status
                    node = await _get_node(service, docs_library_id, entity_id)
                    return serialize_docs_node(node)
                return serialize_docs_node(node)
            node = await _get_node(service, docs_library_id, entity_id)
        # node だけ archive すると、outline から消えたのに検索へ残る孤児ができる。
        await service.archive_subtree(root=node, user_id=user_id)
        return serialize_docs_node(node)

    if action == "move":
        node = await _get_node(service, docs_library_id, entity_id)
        if await _active_project_pointer(service.session, node.id):
            raise DocsOperationError(
                "アクティブProjectのcanonical情報rootは通常のDocs操作で移動できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        await assert_generic_allowed(node, "docs_rest_move")
        new_parent_ref = payload.get("new_parent_id") or payload.get("parent_id")
        if not new_parent_ref:
            raise DocsOperationError("new_parent_id is required", status_code=400)
        new_parent = await _get_node(service, docs_library_id, new_parent_ref)
        if new_parent.archived_at is not None:
            raise DocsOperationError(
                "アーカイブ済みnodeの下には移動できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        if str(getattr(new_parent, "system_key", "") or "").strip() == "project_information_root":
            raise DocsOperationError(
                "プロジェクトルート直下への通常のDocs moveはできません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        await assert_generic_allowed(new_parent, "docs_rest_move")
        identity_system_key = str(getattr(node, "system_key", "") or "").strip()
        if identity_system_key == "project_information_root" or identity_system_key.startswith(
            "project_information:"
        ):
            raise DocsOperationError(
                "プロジェクトルートは通常のDocs moveでは移動できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        # Moving an ordinary ancestor rewrites root_page_id for its complete
        # subtree.  Fence that operation when any descendant is a persisted
        # Project pointer; otherwise a malformed ancestor could invalidate a
        # canonical child without touching the child directly.
        pointer_result = await service.session.execute(
            text(
                """
                with recursive descendants as (
                    select id
                    from knowledge_nodes
                    where id = :node_id and docs_library_id = :library_id
                    union all
                    select child.id
                    from knowledge_nodes child
                    join descendants parent on child.parent_id = parent.id
                    where child.docs_library_id = :library_id
                )
                select p.id
                from projects p
                join descendants d on d.id = p.knowledge_node_id
                limit 1
                """
            ),
            {"node_id": node.id, "library_id": docs_library_id},
        )
        if pointer_result.first() is not None:
            raise DocsOperationError(
                "Projectが参照するDocs nodeを含むため通常のDocs moveでは移動できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        identity_result = await service.session.execute(
            text(
                """
                with recursive descendants as (
                    select id, system_key
                    from knowledge_nodes
                    where id = :node_id and docs_library_id = :library_id
                    union all
                    select child.id, child.system_key
                    from knowledge_nodes child
                    join descendants parent on child.parent_id = parent.id
                    where child.docs_library_id = :library_id
                )
                select id
                from descendants
                where id <> :node_id
                  and (
                    btrim(system_key) = 'project_information_root'
                    or btrim(system_key) like 'project_information:%'
                  )
                limit 1
                """
            ),
            {"node_id": node.id, "library_id": docs_library_id},
        )
        if identity_result.first() is not None:
            raise DocsOperationError(
                "Project canonical/stale identityを含むDocs subtreeは通常のmoveで変更できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        node_project_id = parse_uuid(node.project_id)
        parent_project_id = parse_uuid(new_parent.project_id)
        await _ensure_docs_project_allowed(
            service,
            parent_project_id or node_project_id,
            user_id,
            docs_library_id=docs_library_id,
        )
        if parent_project_id != node_project_id:
            raise DocsOperationError(
                "親nodeと異なるProjectには移動できません",
                status_code=400,
            )
        if node_project_id is not None:
            await _validate_project_parent(
                service,
                parent=new_parent,
                project_id=node_project_id,
                docs_library_id=docs_library_id,
            )
        try:
            await service.move_node(
                node=node,
                new_parent=new_parent,
                user_id=user_id,
                leave_reference=bool(payload.get("leave_reference")),
            )
        except ValueError as exc:
            raise DocsOperationError(str(exc), status_code=400) from exc
        if payload.get("sort_order") is not None:
            node.sort_order = float(payload["sort_order"])
            await service.session.flush()
        return serialize_docs_node(node)

    if action == "update":
        body_json_provided = "body_json" in payload and payload.get("body_json") is not None
        try:
            normalized_body_json = (
                normalize_docs_body_json(payload.get("body_json"))
                if body_json_provided
                else None
            )
        except ValueError as exc:
            raise DocsOperationError(str(exc), status_code=400) from exc
        node = await _get_node(service, docs_library_id, entity_id)
        active_project_pointer = await _active_project_pointer(service.session, node.id)
        await assert_generic_allowed(node, "docs_rest_update")
        identity_system_key = str(getattr(node, "system_key", "") or "").strip()
        if (
            identity_system_key == "project_information_root"
            or identity_system_key.startswith("project_information:")
        ) and active_project_pointer is None:
            raise DocsOperationError(
                "stale案件情報の正本nodeは専用クリーンアップ/修復経路でのみ変更できます",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        if active_project_pointer is not None and (
            active_project_pointer.deleted_at is not None
            or bool(getattr(active_project_pointer, "is_completed", False))
        ):
            raise DocsOperationError(
                "完了/削除済みProjectのcanonical情報rootは通常のDocs操作では変更できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        requested_title = (
            str(payload.get("title") or "")
            if "title" in payload
            else None
        )
        if requested_title is not None and not requested_title.strip():
            if not is_explicit_blank_paragraph(
                requested_title,
                normalized_body_json,
                getattr(node, "node_type", "node"),
            ):
                raise DocsOperationError("空行はDocs nodeとして保存できません", status_code=400)
        current_project_id = parse_uuid(node.project_id)
        requested_project_id = (
            parse_uuid(payload.get("project_id"))
            if "project_id" in payload
            else current_project_id
        )
        if (
            "project_id" in payload
            and payload.get("project_id") not in (None, "")
            and requested_project_id is None
        ):
            raise DocsOperationError("Invalid project_id", status_code=400)
        if requested_project_id != current_project_id:
            if active_project_pointer is not None:
                raise DocsOperationError(
                    "アクティブProjectのcanonical情報rootのProject identityは変更できません",
                    status_code=409,
                    reason_code="docs_business_conflict",
                )
            if current_project_id is None and requested_project_id is not None:
                raise DocsOperationError(
                    "Docs nodeのProject identityは通常の更新では変更できません（案件nodeをDocsルートにはできません）",
                    status_code=400,
                )
            raise DocsOperationError(
                "Docs nodeのProject identityは通常の更新では変更できません",
                status_code=400,
            )
        # A no-op project_id is emitted by older mobile clients on every
        # update.  It is harmless when it matches the persisted identity; a
        # changed value was rejected by the comparison above.
        # A canonical reverse-pointer root may still receive title/body edits,
        # but its parent/identity lifecycle belongs to Project Information
        # APIs, never generic sync operations.
        if active_project_pointer is not None and "parent_id" in payload:
            raise DocsOperationError(
                "アクティブProjectのcanonical情報rootは通常のDocs操作で移動できません",
                status_code=409,
                reason_code="docs_business_conflict",
            )
        if (
            "parent_id" in payload
            and payload.get("parent_id") not in (None, "")
            and parse_uuid(payload.get("parent_id")) is None
        ):
            raise DocsOperationError("Invalid parent_id", status_code=400)
        if node.app_id and node.node_type == "app_readme" and "body_json" in payload:
            return await _update_app_readme_from_docs(
                service,
                node=node,
                user_id=user_id,
                payload=payload,
                readme_lock_held=readme_lock_held,
            )
        final_parent = None
        if "parent_id" in payload:
            requested_parent_id = parse_uuid(payload.get("parent_id"))
            if requested_parent_id is not None:
                final_parent = await _get_node(service, docs_library_id, str(requested_parent_id))
        elif node.parent_id is not None:
            final_parent = await _get_node(service, docs_library_id, str(node.parent_id))
        if final_parent is not None:
            if final_parent.archived_at is not None:
                raise DocsOperationError(
                    "アーカイブ済みnodeの下には移動できません",
                    status_code=409,
                    reason_code="docs_business_conflict",
                )
            if (
                str(getattr(final_parent, "system_key", "") or "").strip()
                == "project_information_root"
                and current_project_id is None
            ):
                raise DocsOperationError(
                    "プロジェクトルート直下にはProject経由でのみ作成/移動できます",
                    status_code=409,
                    reason_code="docs_business_conflict",
                )
            await assert_generic_allowed(final_parent, "docs_rest_update")

        if final_parent is not None:
            parent_project_id = parse_uuid(final_parent.project_id)
            if parent_project_id != current_project_id and (
                active_project_pointer is None
                or "parent_id" in payload
                or "project_id" in payload
            ):
                raise DocsOperationError(
                    "親nodeと異なるProjectには移動できません",
                    status_code=400,
                )
            if current_project_id is not None and (
                "parent_id" in payload or "project_id" in payload
            ):
                await _validate_project_parent(
                    service,
                    parent=final_parent,
                    project_id=current_project_id,
                    docs_library_id=docs_library_id,
                )
        effective_project_id = current_project_id
        if effective_project_id is not None and final_parent is None:
            raise DocsOperationError("案件nodeをDocsルートにはできません", status_code=400)
        await _ensure_docs_project_allowed(
            service,
            effective_project_id,
            user_id,
            docs_library_id=docs_library_id,
        )

        if "query_json" in payload:
            if set(payload) != {"query_json"}:
                raise DocsOperationError("検索条件は単独で保存してください。", status_code=400)
            await service._ensure_write_access(node, user_id, include_archived=False, project_id=current_project_id)
            query = _validated_search_query(node, payload["query_json"])
            if query != node.query_json:
                node.query_json = query
                node.updated_by = user_id
                node.updated_at = datetime.utcnow()
                await service.record_node_change(node, user_id, "検索条件を変更", sync_references=False)
                await service.session.flush()
            return serialize_docs_node(node)

        # parent_id 変更はインデント/アウトデント/移動を包含する。
        if "parent_id" in payload:
            new_parent_id = parse_uuid(payload.get("parent_id"))
            if new_parent_id is None:
                if node.parent_id is not None:
                    node.parent_id = None
                    node.root_page_id = None
                    node.updated_by = user_id
                    node.updated_at = datetime.utcnow()
                    await service.record_node_change(node, user_id, "nodeをトップレベルへ移動")
                    await service.session.flush()
            elif new_parent_id != node.parent_id:
                try:
                    await service.move_node(
                        node=node,
                        new_parent=final_parent,
                        user_id=user_id,
                        leave_reference=bool(payload.get("leave_reference")),
                    )
                except ValueError as exc:
                    raise DocsOperationError(str(exc), status_code=400) from exc
        has_content = any(
            key in payload for key in ("title", "description", "body_json", "source_refs")
        )
        if has_content:
            try:
                body_json = normalized_body_json
                if active_project_pointer is not None:
                    # Project metadata is the title authority.  Generic sync
                    # retries may contain a stale rename or the ordinary blank
                    # paragraph envelope; neither may corrupt the canonical
                    # root.  Preserve the canonical document body when the
                    # editor sends a blank marker.
                    if "title" in payload:
                        payload = dict(payload)
                        payload["title"] = (
                            str(active_project_pointer.name or "").strip()
                            or PROJECT_HUB_TITLE
                        )
                    if body_json is not None and is_explicit_blank_paragraph(
                        "", body_json, getattr(node, "node_type", "node")
                    ):
                        body_json = None
                await service.update_node(
                    node=node,
                    user_id=user_id,
                    title=(
                        (str(active_project_pointer.name or "").strip() or PROJECT_HUB_TITLE)
                        if active_project_pointer is not None
                        else payload.get("title")
                    ),
                    description=payload.get("description"),
                    body_json=body_json,
                    source_refs=source_refs,
                )
            except ValueError as exc:
                raise DocsOperationError(str(exc), status_code=400) from exc
        # スカラー属性（parent 移動時に move が sort_order を再設定するため後で上書き）。
        touched = False
        if payload.get("sort_order") is not None:
            node.sort_order = float(payload["sort_order"])
            touched = True
        if "project_id" in payload:
            # The identity check above allows only a no-op assignment for
            # compatibility with older mobile payloads.
            node.project_id = current_project_id
            touched = True
        if "day_date" in payload:
            node.day_date = _parse_date(payload.get("day_date"))
            touched = True
        if touched:
            node.updated_by = user_id
            node.updated_at = datetime.utcnow()
            await service.session.flush()
            if "project_id" in payload:
                await service.upsert_search_index(node)
                service.notify_reindex(node)
        return serialize_docs_node(node)

    raise DocsOperationError(f"Unsupported node action: {action}", status_code=400)


async def _apply_node_supertag_operation(
    service: DocsGraphService,
    *,
    docs_library_id: UUID,
    user_id: UUID,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    node_ref = payload.get("node_id") or (entity_id.split(":")[0] if entity_id else None)
    if not node_ref:
        raise DocsOperationError("node_id is required", status_code=400)
    node = await _get_node(service, docs_library_id, node_ref)
    system_key = str(getattr(node, "system_key", "") or "").strip()
    if system_key == "project_information_root" or system_key.startswith(
        "project_information:"
    ) or await service._project_pointer_for_node(node.id) is not None:
        raise DocsOperationError(
            "案件情報の正本nodeは通常のDocs supertag操作で変更できません",
            status_code=409,
            reason_code="docs_business_conflict",
        )
    from ..services.managed_docs_policy import assert_managed_docs_tree_mutation_allowed

    try:
        await assert_managed_docs_tree_mutation_allowed(
            service.session,
            node,
            tool_name="docs_sync_node_supertag",
        )
    except PermissionError as exc:
        raise DocsOperationError(str(exc), status_code=403) from exc

    if action == "create":
        supertag_id = parse_uuid(payload.get("supertag_id"))
        if supertag_id is not None:
            tag = await service.resolve_supertag(
                docs_library_id=docs_library_id, tag=str(supertag_id), create=False
            )
        else:
            name = str(payload.get("name") or "").strip()
            if not name:
                raise DocsOperationError("supertag_id or name is required", status_code=400)
            tag = await service.resolve_supertag(docs_library_id=docs_library_id, tag=name, create=True)
        try:
            changed = await service.add_tag(node=node, tag=tag, user_id=user_id)
        except FilmWarehouseTagError as exc:
            # Only the known public policy message crosses the sync boundary.
            raise DocsOperationError(str(exc), status_code=400) from exc
        if changed:
            await _touch_docs_child_version(service, node, user_id)
        link = await service.session.get(
            KnowledgeNodeSupertag, {"node_id": node.id, "supertag_id": tag.id}
        )
        return serialize_docs_node_supertag(link) if link is not None else {
            "node_id": str(node.id), "supertag_id": str(tag.id),
        }

    if action == "delete":
        supertag_ref = payload.get("supertag_id") or (
            entity_id.split(":")[1] if entity_id and ":" in entity_id else None
        )
        if not supertag_ref:
            raise DocsOperationError("supertag_id is required", status_code=400)
        try:
            tag = await service.resolve_supertag(
                docs_library_id=docs_library_id, tag=str(supertag_ref), create=False
            )
        except ValueError as exc:
            raise DocsOperationError(str(exc), status_code=404) from exc
        changed = await service.remove_tag(node=node, tag=tag, user_id=user_id)
        if changed:
            await _touch_docs_child_version(service, node, user_id)
        return {
            "node_id": str(node.id),
            "supertag_id": str(tag.id),
            "deleted": True,
            "updated_at": _iso(node.updated_at),
        }

    raise DocsOperationError(f"Unsupported node_supertag action: {action}", status_code=400)


async def _apply_field_value_operation(
    service: DocsGraphService,
    session: AsyncSession,
    *,
    docs_library_id: UUID,
    user_id: UUID,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
    task_field: KnowledgeField | None = None,
    task_version: datetime | None = None,
) -> dict[str, Any]:
    if action not in ("update", "create"):
        raise DocsOperationError(f"Unsupported field_value action: {action}", status_code=400)
    node_ref = payload.get("node_id") or (entity_id.split(":")[0] if entity_id else None)
    field_ref = payload.get("field_id") or (
        entity_id.split(":")[1] if entity_id and ":" in entity_id else None
    )
    if not node_ref or not field_ref:
        raise DocsOperationError("node_id and field_id are required", status_code=400)
    field_id = parse_uuid(field_ref)
    if field_id is None:
        raise DocsOperationError("invalid field_id", status_code=400)
    node = await _get_node(service, docs_library_id, node_ref)
    system_key = str(getattr(node, "system_key", "") or "").strip()
    if (
        system_key == "project_information_root"
        or system_key.startswith("project_information:")
        or await service._project_pointer_for_node(node.id) is not None
    ):
        raise DocsOperationError(
            "案件情報の正本nodeのProject/Page Role fieldは専用Project APIで管理されます",
            status_code=409,
            reason_code="docs_business_conflict",
        )
    from ..services.managed_docs_policy import assert_managed_docs_tree_mutation_allowed

    try:
        await assert_managed_docs_tree_mutation_allowed(
            service.session,
            node,
            tool_name="docs_sync_field_value",
        )
    except PermissionError as exc:
        raise DocsOperationError(str(exc), status_code=403) from exc
    value = payload.get("value")
    try:
        await service.set_field_by_id(
            node=node, field_id=field_id, value=value, user_id=user_id,
            expected_task_updated_at=task_version,
        )
    except TaskManagementError as exc:
        if exc.status_code == 409 and (exc.detail or {}).get("code") == "task_cas_stale":
            raise DocsOperationError(
                "Taskの属性が変更されています。", status_code=409, reason_code="docs_cas_stale",
            ) from exc
        # Domain conflicts (e.g. unfinished subtasks) cannot be resolved by
        # replaying a write against a more recent snapshot.
        raise DocsOperationError(
            exc.message, status_code=exc.status_code,
            reason_code="docs_business_conflict" if exc.status_code == 409 else None,
        ) from exc
    except ValueError as exc:
        raise DocsOperationError(str(exc), status_code=400) from exc
    await _touch_docs_child_version(service, node, user_id)
    if task_field is not None:
        projected = await service.task_editor_fields(node=node, fields=[task_field], user_id=user_id)
        if projected:
            return serialize_docs_field_value(projected[0])
        raise DocsOperationError("Taskの関連付けが変わりました。", status_code=409)
    row = await session.get(KnowledgeFieldValue, {"node_id": node.id, "field_id": field_id})
    if row is None:
        return {
            "node_id": str(node.id),
            "field_id": str(field_id),
            "deleted": True,
            "updated_at": _iso(node.updated_at),
        }
    return serialize_docs_field_value(row)


async def _apply_supertag_operation(
    service: DocsGraphService,
    *,
    docs_library_id: UUID,
    user_id: UUID,
    action: str,
    entity_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if action != "create":
        raise DocsOperationError(f"Unsupported supertag action: {action}", status_code=400)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise DocsOperationError("name is required", status_code=400)
    definition_role = payload.get("definition_role", "label")
    if not isinstance(definition_role, str) or definition_role not in {"label", "record_schema"}:
        raise DocsOperationError("invalid definition_role", status_code=400)
    supertag_id = parse_uuid(payload.get("id")) or parse_uuid(entity_id)
    tag = KnowledgeSupertag(
        docs_library_id=docs_library_id,
        definition_role=definition_role,
        name=name[:120],
        base_type=str(payload.get("base_type") or "note"),
        color=payload.get("color") or "#64748b",
        icon=payload.get("icon"),
        template_json={},
        pinned_field_ids=[],
        config_json={},
    )
    if supertag_id is not None:
        tag.id = supertag_id
    service.session.add(tag)
    await service.session.flush()
    return serialize_docs_supertag(tag)
