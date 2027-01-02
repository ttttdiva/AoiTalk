"""Resolve ClipIngest tag candidates and their effective fields (spec 2.5)."""
from __future__ import annotations

from typing import Any, Iterable
from uuid import UUID

from sqlalchemy import func, select

from ...memory.models.knowledge import (
    KnowledgeField,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    KnowledgeSupertagField,
)
from .dedupe import target_subtree

CANDIDATE_LIMIT = 200
_EXCLUDED = {
    "day",
    "task",
    "email",
    "email_message",
    "meeting",
    "meeting_minutes",
    "project_info",
    "work_intake",
    "person",
    "device",
    "recurring_cost",
}


def _excluded_system(system_key: str) -> bool:
    return system_key in _EXCLUDED or system_key.startswith("scenario_")


def _lineage(tag: Any, by_id: dict[str, Any]) -> list[Any]:
    chain, seen, current = [], set(), tag
    while current is not None and str(current.id) not in seen:
        seen.add(str(current.id))
        chain.append(current)
        parent = getattr(current, "parent_supertag_id", None)
        current = by_id.get(str(parent)) if parent else None
    return chain


def eligible_tags(tags: Iterable[Any], usage: dict[str, int]) -> list[dict[str, Any]]:
    """true ∪ (unset and used under a target); false and system tags excluded."""

    tags = list(tags)
    by_id = {str(tag.id): tag for tag in tags}
    result = []
    for tag in tags:
        setting = (tag.config_json or {}).get("clip_eligible") if isinstance(tag.config_json, dict) else None
        system = str(tag.system_key or "")
        count = int(usage.get(str(tag.id), 0))
        if setting is False:
            continue
        if setting is not True and (not count or _excluded_system(system)):
            continue
        chain = _lineage(tag, by_id)
        result.append(
            {
                "tag": tag,
                "name": " > ".join(item.name for item in reversed(chain)),
                "usage": count,
                "lineage": [str(item.id) for item in chain],
            }
        )
    return sorted(result, key=lambda item: (-item["usage"], item["name"], str(item["tag"].id)))[
        :CANDIDATE_LIMIT
    ]


def field_spec(field: Any) -> dict[str, Any]:
    options = field.options_json if isinstance(field.options_json, dict) else {}
    spec: dict[str, Any] = {
        "id": str(field.id),
        "name": str(field.name),
        "type": str(field.field_type or "text"),
        "verbatim": bool(options.get("verbatim")) and str(field.field_type) == "long_text",
    }
    values = options.get("values")
    if spec["type"] == "options" and isinstance(values, list):
        spec["options"] = [str(value) for value in values][:50]
    return spec


async def load_candidates(
    session: Any,
    *,
    library_id: UUID,
    target_ids: list[UUID],
) -> list[dict[str, Any]]:
    """Tag candidates for one library with flattened names and effective fields."""

    tags = (
        await session.execute(select(KnowledgeSupertag).where(KnowledgeSupertag.docs_library_id == library_id))
    ).scalars().all()
    if not tags:
        return []
    usage: dict[str, int] = {}
    if target_ids:
        subtree = target_subtree(library_id, target_ids)
        rows = (
            await session.execute(
                select(KnowledgeNodeSupertag.supertag_id, func.count())
                .join(KnowledgeNode, KnowledgeNode.id == KnowledgeNodeSupertag.node_id)
                .where(
                    KnowledgeNodeSupertag.node_id.in_(select(subtree.c.id)),
                    KnowledgeNode.archived_at.is_(None),
                )
                .group_by(KnowledgeNodeSupertag.supertag_id)
            )
        ).all()
        usage = {str(tag_id): int(count) for tag_id, count in rows}
    candidates = eligible_tags(tags, usage)
    if not candidates:
        return []
    lineage_ids = sorted({UUID(item) for entry in candidates for item in entry["lineage"]}, key=str)
    owned = (
        await session.execute(
            select(KnowledgeField)
            .where(
                KnowledgeField.docs_library_id == library_id,
                KnowledgeField.supertag_id.in_(lineage_ids),
            )
            .order_by(KnowledgeField.sort_order, KnowledgeField.created_at, KnowledgeField.id)
        )
    ).scalars().all()
    shared_rows = (
        await session.execute(
            select(KnowledgeSupertagField.supertag_id, KnowledgeField)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeSupertagField.field_id)
            .where(
                KnowledgeSupertagField.supertag_id.in_(lineage_ids),
                KnowledgeField.docs_library_id == library_id,
            )
            .order_by(KnowledgeField.sort_order, KnowledgeField.created_at, KnowledgeField.id)
        )
    ).all()
    fields_by_tag: dict[str, list[Any]] = {}
    for field in owned:
        fields_by_tag.setdefault(str(field.supertag_id), []).append(field)
    for tag_id, field in shared_rows:
        fields_by_tag.setdefault(str(tag_id), []).append(field)
    result = []
    for entry in candidates:
        tag = entry["tag"]
        fields: dict[str, Any] = {}
        # Root-first so inherited fields keep a stable order before own fields.
        for tag_id in reversed(entry["lineage"]):
            for field in fields_by_tag.get(tag_id, []):
                fields.setdefault(str(field.id), field)
        result.append(
            {
                "id": str(tag.id),
                "docs_library_id": str(library_id),
                "name": entry["name"],
                "ai_instructions": str(tag.ai_instructions or tag.description or ""),
                "usage": entry["usage"],
                "fields": [field_spec(field) for field in fields.values()],
            }
        )
    return result
