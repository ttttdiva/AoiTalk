"""Household Ledger (家計簿) service backed strictly by Docs KnowledgeNodes and typed fields.

Canonical storage contract:
- Every transaction is a KnowledgeNode tagged with ``ledger_entry`` (``definition_role='app_record'``).
- Every budget is a KnowledgeNode tagged with ``ledger_budget`` (``definition_role='app_record'``).
- Monetary amounts are strictly integer JPY (Python ``int``); no float arithmetic is ever used
  for totals, balances, or budget comparisons.
- Receipt images are stored as standard ``KnowledgeAttachment`` rows on the transaction node.
"""

from __future__ import annotations

import asyncio
import calendar
import shutil
import hashlib
import mimetypes
import re
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    DocsLibrary,
    KnowledgeAttachment,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSearchIndex,
    KnowledgeSupertag,
)
from .docs_acl import (
    can_read_node,
    can_write_node,
    docs_node_renderable_predicate,
    docs_readable_node_predicate,
)
from .docs_graph_service import DocsGraphService
from .docs_media_storage import docs_media_root, is_docs_media
from .docs_workspace import ensure_docs_library, seed_default_docs_supertags

LEDGER_ENTRY_TAG_KEY = "ledger_entry"
LEDGER_BUDGET_TAG_KEY = "ledger_budget"
LEDGER_ROOT_SYSTEM_KEY = "ledger_root"

LEDGER_CATEGORIES: tuple[str, ...] = (
    "食費",
    "日用品",
    "交通費",
    "住居・光熱",
    "通信",
    "趣味・娯楽",
    "交際費",
    "医療・健康",
    "衣服・美容",
    "教育・書籍",
    "旅行・イベント",
    "家電・家具・PC",
    "給与・収入",
    "その他",
)

LEDGER_PAYMENT_METHODS: tuple[str, ...] = (
    "現金",
    "クレジットカード",
    "電子マネー",
    "QR決済",
    "口座振替",
    "その他",
)

LEDGER_KINDS: tuple[str, ...] = ("支出", "収入")

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_DATE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _today_jst() -> date:
    # AoiTalk users operate in Asia/Tokyo (+09:00)
    from datetime import timedelta

    return (datetime.now(timezone.utc) + timedelta(hours=9)).date()


def parse_yen_int(value: Any, *, allow_zero: bool = False) -> int:
    """Parse an exact integer JPY amount without floating-point drift."""
    if isinstance(value, bool) or value is None:
        raise ValueError("金額は整数で指定してください")
    if isinstance(value, int):
        amount = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError("日本円の金額は整数で指定してください")
        amount = int(value)
    elif isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("¥", "").replace("￥", "").replace("円", "")
        if not cleaned or not re.fullmatch(r"-?\d+", cleaned):
            raise ValueError("金額は整数で指定してください")
        amount = int(cleaned)
    else:
        raise ValueError("金額は整数で指定してください")
    if abs(amount) > 2**53 - 1:
        raise ValueError("金額が安全な整数範囲を超えています")
    if allow_zero:
        if amount < 0:
            raise ValueError("金額は0以上の整数で指定してください")
    else:
        if amount <= 0:
            raise ValueError("金額は1円以上の整数で指定してください")
    return amount


def parse_iso_date(value: str | None) -> str:
    """Validate and normalize YYYY-MM-DD date string."""
    raw = (value or "").strip()
    if not raw:
        return _today_jst().isoformat()
    candidate = raw[:10]
    if not _DATE_RE.fullmatch(candidate):
        raise ValueError("日付は YYYY-MM-DD 形式で指定してください")
    # Validate calendar date (e.g. reject 2026-02-30)
    date.fromisoformat(candidate)
    return candidate


def parse_month(value: str | None) -> str:
    """Validate and normalize YYYY-MM month string."""
    raw = (value or "").strip()
    if not raw:
        return _today_jst().strftime("%Y-%m")
    if not _MONTH_RE.fullmatch(raw):
        raise ValueError("対象月は YYYY-MM 形式で指定してください")
    return raw


def _shift_month(month: str, delta: int) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    total = year * 12 + (mon - 1) + delta
    next_year, next_mon = divmod(total, 12)
    return f"{next_year:04d}-{next_mon + 1:02d}"


def _field_value_to_yen(fv: KnowledgeFieldValue | None) -> int:
    if fv is None:
        return 0
    if isinstance(fv.value_json, int) and not isinstance(fv.value_json, bool):
        return fv.value_json
    if fv.value_number is not None:
        return int(round(fv.value_number))
    if fv.value_text:
        try:
            return parse_yen_int(fv.value_text, allow_zero=True)
        except ValueError:
            return 0
    return 0


def _field_value_to_str(fv: KnowledgeFieldValue | None) -> str:
    if fv is None:
        return ""
    if fv.value_text is not None:
        return str(fv.value_text).strip()
    if fv.value_datetime is not None:
        return fv.value_datetime.date().isoformat()
    if isinstance(fv.value_json, str):
        return fv.value_json.strip()
    return ""


def _field_value_to_date(fv: KnowledgeFieldValue | None) -> str:
    if fv is None:
        return ""
    if fv.value_datetime is not None:
        return fv.value_datetime.date().isoformat()
    if fv.value_text:
        candidate = fv.value_text.strip()[:10]
        if _DATE_RE.fullmatch(candidate):
            return candidate
    if isinstance(fv.value_json, str):
        candidate = fv.value_json.strip()[:10]
        if _DATE_RE.fullmatch(candidate):
            return candidate
    return ""


async def _ensure_ledger_schema(
    session: AsyncSession,
    user_id: UUID,
) -> tuple[DocsLibrary, KnowledgeSupertag, dict[str, KnowledgeField], KnowledgeSupertag, dict[str, KnowledgeField]]:
    """Ensure the user's personal DocsLibrary has ledger_entry and ledger_budget supertags & fields."""
    library = await ensure_docs_library(session, owner_user_id=user_id)
    await session.execute(select(DocsLibrary.id).where(DocsLibrary.id == library.id).with_for_update())
    await seed_default_docs_supertags(session, library)

    tags = (
        await session.scalars(
            select(KnowledgeSupertag).where(
                KnowledgeSupertag.docs_library_id == library.id,
                KnowledgeSupertag.system_key.in_([LEDGER_ENTRY_TAG_KEY, LEDGER_BUDGET_TAG_KEY]),
            )
        )
    ).all()
    tags_by_key = {t.system_key: t for t in tags}
    entry_tag = tags_by_key[LEDGER_ENTRY_TAG_KEY]
    budget_tag = tags_by_key[LEDGER_BUDGET_TAG_KEY]

    fields = (
        await session.scalars(
            select(KnowledgeField).where(
                KnowledgeField.docs_library_id == library.id,
                KnowledgeField.supertag_id.in_([entry_tag.id, budget_tag.id]),
            )
        )
    ).all()
    entry_fields = {f.system_key: f for f in fields if f.supertag_id == entry_tag.id and f.system_key}
    budget_fields = {f.system_key: f for f in fields if f.supertag_id == budget_tag.id and f.system_key}
    return library, entry_tag, entry_fields, budget_tag, budget_fields


async def set_ledger_accent(session: AsyncSession, actor_user_id: UUID, color: str) -> None:
    _, tag, _, _, _ = await _ensure_ledger_schema(session, actor_user_id)
    tag.config_json = {**(tag.config_json or {}), "accent_color": color}
    tag.updated_at = datetime.utcnow()
    await session.flush()


async def _ensure_ledger_root_node(
    session: AsyncSession,
    library: DocsLibrary,
    user_id: UUID,
) -> KnowledgeNode:
    root_node = await session.scalar(
        select(KnowledgeNode).where(
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.system_key == LEDGER_ROOT_SYSTEM_KEY,
        )
    )
    if root_node is not None:
        if root_node.archived_at is not None:
            root_node.archived_at = None
            root_node.updated_at = datetime.utcnow()
            await session.flush()
        return root_node

    graph = DocsGraphService(session)
    root_node = await graph.create_node(
        docs_library_id=library.id, user_id=user_id,
        title="家計簿", system_key=LEDGER_ROOT_SYSTEM_KEY,
    )
    root_node.root_page_id = root_node.id
    await session.flush()
    return root_node


async def _upsert_search_index(session: AsyncSession, node: KnowledgeNode, extra_text: str = "") -> None:
    title_plain = (node.title or "").strip()
    body_plain = " ".join(part for part in (title_plain, (node.description or "").strip(), extra_text.strip()) if part)
    idx = await session.get(KnowledgeSearchIndex, node.id)
    if idx is None:
        session.add(
            KnowledgeSearchIndex(
                node_id=node.id,
                docs_library_id=node.docs_library_id,
                project_id=node.project_id,
                title_text=title_plain,
                body_text_plain=body_plain,
                updated_at=datetime.utcnow(),
            )
        )
    else:
        idx.title_text = title_plain
        idx.body_text_plain = body_plain
        idx.updated_at = datetime.utcnow()


async def _set_field_value(
    session: AsyncSession,
    *,
    node_id: UUID,
    field: KnowledgeField,
    user_id: UUID,
    text_val: str | None = None,
    int_val: int | None = None,
    date_str: str | None = None,
    target_node_id: UUID | None = None,
) -> None:
    fv = await session.get(KnowledgeFieldValue, {"node_id": node_id, "field_id": field.id})
    if text_val is None and int_val is None and date_str is None and target_node_id is None and fv is None:
        return
    node = await session.get(KnowledgeNode, node_id)
    if node is None:
        raise LookupError("Docs node not found")
    raw = int_val if int_val is not None else date_str if date_str is not None else (
        str(target_node_id) if target_node_id is not None else text_val
    )
    if target_node_id is not None:
        # Cross-library links are explicitly ACL-checked by the ledger caller.
        # The generic writer resolves only in the source library.
        target = await session.get(KnowledgeNode, target_node_id)
        if target is None or not await can_read_node(session, target, user_id):
            raise PermissionError("関連ノードを参照できません")
        if target.docs_library_id != node.docs_library_id:
            if fv is None:
                fv = KnowledgeFieldValue(node_id=node_id, field_id=field.id)
                session.add(fv)
            fv.target_node_id = target_node_id
            fv.value_json = str(target_node_id)
            fv.value_text = str(target_node_id)
            fv.value_number = None
            fv.value_datetime = None
            fv.updated_by = user_id
            fv.updated_at = datetime.utcnow()
            await session.flush()
            return
    await DocsGraphService(session).set_field_by_id(
        node=node, field_id=field.id, value=raw, user_id=user_id,
    )
    if int_val is not None:
        fv = await session.get(KnowledgeFieldValue, {"node_id": node_id, "field_id": field.id})
        fv.value_json = int_val
        fv.value_text = str(int_val)


async def _load_readable_tagged_records(
    session: AsyncSession,
    actor_user_id: UUID,
    tag_system_key: str,
) -> list[tuple[KnowledgeNode, dict[str, KnowledgeFieldValue], list[KnowledgeAttachment]]]:
    """Load all readable non-archived nodes tagged with ``tag_system_key`` across accessible libraries."""
    libraries = (
        await session.execute(
            select(DocsLibrary.id, DocsLibrary.owner_user_id)
            .join(KnowledgeSupertag, KnowledgeSupertag.docs_library_id == DocsLibrary.id)
            .where(
                KnowledgeSupertag.system_key == tag_system_key,
                KnowledgeSupertag.definition_role == "app_record",
            )
        )
    ).all()

    dialect_name = ""
    try:
        bind = session.get_bind()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
    except Exception:
        dialect_name = ""

    nodes: list[KnowledgeNode] = []
    seen_node_ids: set[UUID] = set()
    for library_id, owner_id in libraries:
        stmt = (
            select(KnowledgeNode)
            .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id)
            .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id)
            .where(
                KnowledgeNode.docs_library_id == library_id,
                KnowledgeSupertag.docs_library_id == library_id,
                KnowledgeSupertag.system_key == tag_system_key,
                KnowledgeSupertag.definition_role == "app_record",
                KnowledgeNode.archived_at.is_(None),
                docs_node_renderable_predicate(KnowledgeNode),
            )
        )
        if dialect_name != "sqlite":
            stmt = stmt.where(
                docs_readable_node_predicate(
                    KnowledgeNode,
                    docs_library_id=library_id,
                    user_id=actor_user_id,
                    library_owner_id=owner_id,
                )
            )
        lib_obj = await session.get(DocsLibrary, library_id) if dialect_name == "sqlite" else None
        for node in (await session.scalars(stmt)).all():
            if node.id in seen_node_ids:
                continue
            if dialect_name == "sqlite" and not await can_read_node(session, node, actor_user_id, library=lib_obj):
                continue
            seen_node_ids.add(node.id)
            nodes.append(node)

    if not nodes:
        return []

    node_ids = [n.id for n in nodes]
    fv_rows = (
        await session.execute(
            select(KnowledgeFieldValue, KnowledgeField.system_key, KnowledgeField.name)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .where(KnowledgeFieldValue.node_id.in_(node_ids))
        )
    ).all()
    fv_map: dict[UUID, dict[str, KnowledgeFieldValue]] = defaultdict(dict)
    for fv, sys_key, name in fv_rows:
        if sys_key:
            fv_map[fv.node_id][sys_key] = fv
        if name:
            fv_map[fv.node_id][name] = fv

    att_rows = (
        await session.scalars(
            select(KnowledgeAttachment)
            .where(KnowledgeAttachment.node_id.in_(node_ids))
            .order_by(KnowledgeAttachment.sort_order.asc().nulls_last(), KnowledgeAttachment.created_at.asc())
        )
    ).all()
    att_map: dict[UUID, list[KnowledgeAttachment]] = defaultdict(list)
    for att in att_rows:
        att_map[att.node_id].append(att)

    return [(node, fv_map.get(node.id, {}), att_map.get(node.id, [])) for node in nodes]


def _serialize_entry(
    node: KnowledgeNode,
    fields: dict[str, KnowledgeFieldValue],
    attachments: list[KnowledgeAttachment],
    related_titles: dict[UUID, str],
) -> dict[str, Any]:
    date_str = _field_value_to_date(fields.get("ledger_date")) or (
        node.created_at.date().isoformat() if node.created_at else _today_jst().isoformat()
    )
    amount = _field_value_to_yen(fields.get("ledger_amount"))
    kind = _field_value_to_str(fields.get("ledger_kind")) or "支出"
    if kind not in LEDGER_KINDS:
        kind = "支出"
    category = _field_value_to_str(fields.get("ledger_category")) or "その他"
    merchant = _field_value_to_str(fields.get("ledger_merchant"))
    payment_method = _field_value_to_str(fields.get("ledger_payment_method"))
    dedupe_key = _field_value_to_str(fields.get("ledger_dedupe_key"))

    rel_fv = fields.get("ledger_related_node")
    related_node_id: UUID | None = rel_fv.target_node_id if rel_fv else None
    if related_node_id is None and rel_fv and rel_fv.value_text:
        try:
            related_node_id = UUID(rel_fv.value_text.strip())
        except ValueError:
            related_node_id = None

    receipts = [
        {
            "id": str(att.id),
            "file_name": att.file_name,
            "mime_type": att.mime_type or "application/octet-stream",
            "url": f"/api/docs/supertag-apps/ledger/attachments/{att.id}",
        }
        for att in attachments
    ]

    return {
        "id": str(node.id),
        "title": node.title or "",
        "date": date_str,
        "amount": amount,
        "kind": kind,
        "category": category,
        "merchant": merchant,
        "payment_method": payment_method,
        "memo": node.description or "",
        "related_node_id": str(related_node_id) if related_node_id else None,
        "related_node_title": related_titles.get(related_node_id) if related_node_id else None,
        "dedupe_key": dedupe_key or None,
        "receipts": receipts,
        "created_at": node.created_at.isoformat() if node.created_at else None,
        "updated_at": node.updated_at.isoformat() if node.updated_at else None,
    }


async def _resolve_related_titles(
    session: AsyncSession,
    records: list[tuple[KnowledgeNode, dict[str, KnowledgeFieldValue], list[KnowledgeAttachment]]],
    actor_user_id: UUID,
) -> dict[UUID, str]:
    rel_ids: set[UUID] = set()
    for _, fields, _ in records:
        rel_fv = fields.get("ledger_related_node")
        if rel_fv is None:
            continue
        if rel_fv.target_node_id is not None:
            rel_ids.add(rel_fv.target_node_id)
        elif rel_fv.value_text:
            try:
                rel_ids.add(UUID(rel_fv.value_text.strip()))
            except ValueError:
                pass
    if not rel_ids:
        return {}
    nodes = (await session.scalars(select(KnowledgeNode).where(KnowledgeNode.id.in_(rel_ids)))).all()
    titles: dict[UUID, str] = {}
    for n in nodes:
        if n.archived_at is None and await can_read_node(session, n, actor_user_id):
            titles[n.id] = n.title or ""
    return titles


async def list_ledger_entries(
    session: AsyncSession,
    actor_user_id: UUID,
    *,
    month: str | None = None,
    day: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    kind: str | None = None,
    category: str | None = None,
    payment_method: str | None = None,
    related_node_id: UUID | None = None,
    q: str | None = None,
    limit: int | None = 200,
) -> list[dict[str, Any]]:
    records = await _load_readable_tagged_records(session, actor_user_id, LEDGER_ENTRY_TAG_KEY)
    related_titles = await _resolve_related_titles(session, records, actor_user_id)
    entries = [_serialize_entry(n, f, a, related_titles) for n, f, a in records]

    norm_month = parse_month(month) if month else None
    norm_day = parse_iso_date(day) if day else None
    norm_from = parse_iso_date(date_from) if date_from else None
    norm_to = parse_iso_date(date_to) if date_to else None
    q_low = (q or "").strip().casefold()

    filtered: list[dict[str, Any]] = []
    for item in entries:
        if norm_month and not item["date"].startswith(norm_month):
            continue
        if norm_day and item["date"] != norm_day:
            continue
        if norm_from and item["date"] < norm_from:
            continue
        if norm_to and item["date"] > norm_to:
            continue
        if kind and item["kind"] != kind:
            continue
        if category and item["category"] != category:
            continue
        if payment_method and item["payment_method"] != payment_method:
            continue
        if related_node_id and item["related_node_id"] != str(related_node_id):
            continue
        if q_low:
            haystack = " ".join(
                [
                    item["title"],
                    item["category"],
                    item["merchant"],
                    item["payment_method"],
                    item["memo"],
                    item["related_node_title"] or "",
                ]
            ).casefold()
            if q_low not in haystack:
                continue
        filtered.append(item)

    filtered.sort(key=lambda x: (x["date"], x["created_at"] or "", x["id"]), reverse=True)
    return filtered if limit is None else filtered[: max(1, min(limit, 1000))]


async def list_ledger_budgets(
    session: AsyncSession,
    actor_user_id: UUID,
    *,
    month: str | None = None,
) -> list[dict[str, Any]]:
    target_month = parse_month(month) if month else _today_jst().strftime("%Y-%m")
    records = await _load_readable_tagged_records(session, actor_user_id, LEDGER_BUDGET_TAG_KEY)

    # Prefer month-specific budget over "default" for the same category.
    by_category: dict[str, dict[str, Any]] = {}
    for node, fields, _ in records:
        b_month = _field_value_to_str(fields.get("ledger_budget_month")) or "default"
        b_category = _field_value_to_str(fields.get("ledger_budget_category")) or "全体"
        b_amount = _field_value_to_yen(fields.get("ledger_budget_amount"))
        if b_month not in {target_month, "default"}:
            continue
        existing = by_category.get(b_category)
        if existing is not None and existing["month"] == target_month and b_month == "default":
            continue
        by_category[b_category] = {
            "id": str(node.id),
            "month": b_month,
            "category": b_category,
            "amount": b_amount,
            "is_default": b_month == "default",
        }

    ordered = sorted(
        by_category.values(),
        key=lambda item: (0 if item["category"] == "全体" else 1, item["category"]),
    )
    return ordered


async def get_ledger_summary(
    session: AsyncSession,
    actor_user_id: UUID,
    *,
    month: str | None = None,
    related_node_id: UUID | None = None,
) -> dict[str, Any]:
    target_month = parse_month(month)
    prev_month = _shift_month(target_month, -1)
    trend_months = [_shift_month(target_month, offset) for offset in range(-5, 1)]

    records = await _load_readable_tagged_records(session, actor_user_id, LEDGER_ENTRY_TAG_KEY)
    related_titles = await _resolve_related_titles(session, records, actor_user_id)
    entries = [_serialize_entry(n, f, a, related_titles) for n, f, a in records]
    if related_node_id is not None:
        target_rel = str(related_node_id)
        entries = [e for e in entries if e["related_node_id"] == target_rel]

    budgets = await list_ledger_budgets(session, actor_user_id, month=target_month)
    budget_by_cat = {b["category"]: int(b["amount"]) for b in budgets}

    month_income = 0
    month_expense = 0
    month_count = 0
    prev_income = 0
    prev_expense = 0

    cat_expense: dict[str, int] = defaultdict(int)
    cat_count: dict[str, int] = defaultdict(int)
    daily_expense: dict[str, int] = defaultdict(int)
    daily_income: dict[str, int] = defaultdict(int)
    daily_count: dict[str, int] = defaultdict(int)
    trend_income: dict[str, int] = defaultdict(int)
    trend_expense: dict[str, int] = defaultdict(int)

    for e in entries:
        e_month = e["date"][:7]
        amt = int(e["amount"])
        if e_month == target_month:
            month_count += 1
            daily_count[e["date"]] += 1
            if e["kind"] == "収入":
                month_income += amt
                daily_income[e["date"]] += amt
            else:
                month_expense += amt
                cat_expense[e["category"]] += amt
                cat_count[e["category"]] += 1
                daily_expense[e["date"]] += amt
        elif e_month == prev_month:
            if e["kind"] == "収入":
                prev_income += amt
            else:
                prev_expense += amt

        if e_month in trend_months:
            if e["kind"] == "収入":
                trend_income[e_month] += amt
            else:
                trend_expense[e_month] += amt

    # Category breakdown with budget comparison
    all_cats = set(cat_expense.keys()) | {c for c in budget_by_cat.keys() if c != "全体"}
    categories: list[dict[str, Any]] = []
    for cat in all_cats:
        spent = int(cat_expense.get(cat, 0))
        budget_amt = budget_by_cat.get(cat)
        share_pct = round((spent * 1000) / month_expense) / 10 if month_expense > 0 else 0.0
        remaining = (budget_amt - spent) if budget_amt is not None else None
        utilization_pct = (
            round((spent * 1000) / budget_amt) / 10 if (budget_amt is not None and budget_amt > 0) else None
        )
        categories.append(
            {
                "category": cat,
                "amount": spent,
                "count": int(cat_count.get(cat, 0)),
                "share_pct": share_pct,
                "budget": budget_amt,
                "remaining": remaining,
                "utilization_pct": utilization_pct,
            }
        )
    categories.sort(key=lambda x: (-x["amount"], x["category"]))

    # Daily calendar/heatmap cells for target_month
    year_num, mon_num = int(target_month[:4]), int(target_month[5:7])
    days_in_month = calendar.monthrange(year_num, mon_num)[1]
    max_daily_exp = max(daily_expense.values(), default=0)
    daily_series: list[dict[str, Any]] = []
    for day_num in range(1, days_in_month + 1):
        d_str = f"{year_num:04d}-{mon_num:02d}-{day_num:02d}"
        d_exp = int(daily_expense.get(d_str, 0))
        d_inc = int(daily_income.get(d_str, 0))
        d_cnt = int(daily_count.get(d_str, 0))
        if d_exp <= 0 or max_daily_exp <= 0:
            level = 0
        else:
            ratio = d_exp / max_daily_exp
            level = 1 if ratio <= 0.25 else 2 if ratio <= 0.5 else 3 if ratio <= 0.75 else 4
        daily_series.append(
            {
                "date": d_str,
                "expense": d_exp,
                "income": d_inc,
                "count": d_cnt,
                "level": level,
            }
        )

    monthly_trend = [
        {
            "month": m,
            "income": int(trend_income.get(m, 0)),
            "expense": int(trend_expense.get(m, 0)),
            "balance": int(trend_income.get(m, 0)) - int(trend_expense.get(m, 0)),
        }
        for m in trend_months
    ]

    overall_budget = budget_by_cat.get("全体")
    expense_diff = month_expense - prev_expense
    expense_diff_pct = (
        round((expense_diff * 1000) / prev_expense) / 10 if prev_expense > 0 else None
    )

    # Read accent color from user's ledger_entry supertag if present
    accent_color = "#10b981"
    entry_tag = await session.scalar(
        select(KnowledgeSupertag)
        .join(DocsLibrary, DocsLibrary.id == KnowledgeSupertag.docs_library_id)
        .where(
            DocsLibrary.owner_user_id == actor_user_id,
            KnowledgeSupertag.system_key == LEDGER_ENTRY_TAG_KEY,
            KnowledgeSupertag.definition_role == "app_record",
        )
        .limit(1)
    )
    if entry_tag is not None:
        cfg = entry_tag.config_json if isinstance(entry_tag.config_json, dict) else {}
        accent_color = str(cfg.get("accent_color") or entry_tag.color or "#10b981")

    return {
        "month": target_month,
        "prev_month": prev_month,
        "income": month_income,
        "expense": month_expense,
        "balance": month_income - month_expense,
        "count": month_count,
        "prev_income": prev_income,
        "prev_expense": prev_expense,
        "prev_balance": prev_income - prev_expense,
        "expense_diff": expense_diff,
        "expense_diff_pct": expense_diff_pct,
        "overall_budget": overall_budget,
        "overall_remaining": (overall_budget - month_expense) if overall_budget is not None else None,
        "categories": categories,
        "daily": daily_series,
        "monthly_trend": monthly_trend,
        "budgets": budgets,
        "accent_color": accent_color,
        "supertag_id": str(entry_tag.id) if entry_tag is not None else None,
    }


async def get_daily_ledger_summary(
    session: AsyncSession,
    actor_user_id: UUID,
    day_date: str,
) -> dict[str, Any]:
    norm_day = parse_iso_date(day_date)
    entries = await list_ledger_entries(session, actor_user_id, day=norm_day, limit=None)
    expense = sum(int(e["amount"]) for e in entries if e["kind"] != "収入")
    income = sum(int(e["amount"]) for e in entries if e["kind"] == "収入")
    return {
        "date": norm_day,
        "expense": expense,
        "income": income,
        "balance": income - expense,
        "count": len(entries),
        "entries": entries,
    }


async def create_ledger_entry(
    session: AsyncSession,
    actor_user_id: UUID,
    *,
    title: str,
    amount: Any,
    entry_date: str | None = None,
    kind: str = "支出",
    category: str = "食費",
    merchant: str = "",
    payment_method: str = "",
    memo: str = "",
    related_node_id: UUID | None = None,
    dedupe_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Create a household ledger entry as a tagged KnowledgeNode.

    Returns ``(entry_dict, created)`` where ``created=False`` if ``dedupe_key`` matched an existing entry.
    """
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("取引内容を入力してください")
    yen = parse_yen_int(amount)
    norm_date = parse_iso_date(entry_date)
    norm_kind = (kind or "支出").strip()
    if norm_kind not in LEDGER_KINDS:
        raise ValueError("区分は「支出」または「収入」を指定してください")
    norm_category = (category or ("給与・収入" if norm_kind == "収入" else "その他")).strip()

    library, entry_tag, entry_fields, _, _ = await _ensure_ledger_schema(session, actor_user_id)
    root_node = await _ensure_ledger_root_node(session, library, actor_user_id)

    # Deduplication check
    clean_dedupe = (dedupe_key or "").strip()
    if clean_dedupe and "ledger_dedupe_key" in entry_fields:
        existing_node = await session.scalar(
            select(KnowledgeNode)
            .join(KnowledgeFieldValue, KnowledgeFieldValue.node_id == KnowledgeNode.id)
            .where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.archived_at.is_(None),
                KnowledgeFieldValue.field_id == entry_fields["ledger_dedupe_key"].id,
                KnowledgeFieldValue.value_text == clean_dedupe,
            )
            .limit(1)
        )
        if existing_node is not None:
            records = await _load_readable_tagged_records(session, actor_user_id, LEDGER_ENTRY_TAG_KEY)
            for record in records:
                if record[0].id == existing_node.id:
                    return _serialize_entry(*record, await _resolve_related_titles(session, [record], actor_user_id)), False
            raise ValueError("重複防止キーの既存レコードを解決できません")

    # Validate related_node_id readability if provided
    valid_related_id: UUID | None = None
    if related_node_id is not None:
        rel_node = await session.get(KnowledgeNode, related_node_id)
        if rel_node is None or rel_node.archived_at is not None or not await can_read_node(session, rel_node, actor_user_id):
            raise ValueError("指定された関連ノードが見つからないか権限がありません")
        valid_related_id = rel_node.id

    graph = DocsGraphService(session)
    node = await graph.create_node(
        docs_library_id=library.id, user_id=actor_user_id,
        parent=root_node, title=clean_title,
    )
    if memo.strip():
        await graph.update_node(node=node, user_id=actor_user_id, description=memo.strip())
    await graph.add_tag(node=node, tag=entry_tag, user_id=actor_user_id)

    if "ledger_date" in entry_fields:
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_date"], user_id=actor_user_id, date_str=norm_date)
    if "ledger_amount" in entry_fields:
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_amount"], user_id=actor_user_id, int_val=yen)
    if "ledger_kind" in entry_fields:
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_kind"], user_id=actor_user_id, text_val=norm_kind)
    if "ledger_category" in entry_fields:
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_category"], user_id=actor_user_id, text_val=norm_category)
    if "ledger_merchant" in entry_fields and merchant.strip():
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_merchant"], user_id=actor_user_id, text_val=merchant.strip())
    if "ledger_payment_method" in entry_fields and payment_method.strip():
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_payment_method"], user_id=actor_user_id, text_val=payment_method.strip())
    if "ledger_related_node" in entry_fields and valid_related_id is not None:
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_related_node"], user_id=actor_user_id, target_node_id=valid_related_id)
    if "ledger_dedupe_key" in entry_fields and clean_dedupe:
        await _set_field_value(session, node_id=node.id, field=entry_fields["ledger_dedupe_key"], user_id=actor_user_id, text_val=clean_dedupe)

    extra_search = " ".join(part for part in (norm_date, norm_kind, norm_category, merchant.strip(), payment_method.strip(), f"{yen}円") if part)
    await _upsert_search_index(session, node, extra_search)
    await session.flush()

    related_titles: dict[UUID, str] = {}
    if valid_related_id is not None:
        rel = await session.get(KnowledgeNode, valid_related_id)
        if rel is not None:
            related_titles[valid_related_id] = rel.title or ""

    return {
        "id": str(node.id),
        "title": node.title,
        "date": norm_date,
        "amount": yen,
        "kind": norm_kind,
        "category": norm_category,
        "merchant": merchant.strip(),
        "payment_method": payment_method.strip(),
        "memo": node.description or "",
        "related_node_id": str(valid_related_id) if valid_related_id else None,
        "related_node_title": related_titles.get(valid_related_id) if valid_related_id else None,
        "dedupe_key": clean_dedupe or None,
        "receipts": [],
        "created_at": node.created_at.isoformat() if node.created_at else None,
        "updated_at": node.updated_at.isoformat() if node.updated_at else None,
    }, True


async def update_ledger_entry(
    session: AsyncSession,
    actor_user_id: UUID,
    node_id: UUID,
    *,
    title: str | None = None,
    amount: Any = None,
    entry_date: str | None = None,
    kind: str | None = None,
    category: str | None = None,
    merchant: str | None = None,
    payment_method: str | None = None,
    memo: str | None = None,
    related_node_id: UUID | None = None,
    clear_related_node: bool = False,
) -> dict[str, Any]:
    node = await session.get(KnowledgeNode, node_id)
    if node is None or node.archived_at is not None:
        raise LookupError("取引レコードが見つかりません")
    library = await session.get(DocsLibrary, node.docs_library_id)
    if library is None or not await can_write_node(session, node, actor_user_id, library=library):
        raise PermissionError("この取引レコードを編集する権限がありません")

    tag = await session.scalar(
        select(KnowledgeSupertag)
        .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id)
        .where(
            KnowledgeNodeSupertag.node_id == node.id,
            KnowledgeSupertag.system_key == LEDGER_ENTRY_TAG_KEY,
            KnowledgeSupertag.docs_library_id == node.docs_library_id,
            KnowledgeSupertag.definition_role == "app_record",
        )
        .limit(1)
    )
    if tag is None:
        raise LookupError("家計簿レコードではありません")

    fields = (
        await session.scalars(select(KnowledgeField).where(KnowledgeField.supertag_id == tag.id))
    ).all()
    fields_by_key = {f.system_key: f for f in fields if f.system_key}

    graph = DocsGraphService(session)
    if title is not None and not title.strip():
        raise ValueError("取引内容は空にできません")
    await graph.update_node(
        node=node, user_id=actor_user_id,
        title=title.strip() if title is not None else None,
        description=memo.strip() if memo is not None else None,
        change_summary="家計簿の取引を更新",
    )

    if amount is not None and "ledger_amount" in fields_by_key:
        yen = parse_yen_int(amount)
        await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_amount"], user_id=actor_user_id, int_val=yen)
    if entry_date is not None and "ledger_date" in fields_by_key:
        norm_date = parse_iso_date(entry_date)
        await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_date"], user_id=actor_user_id, date_str=norm_date)
        if "ledger_date_precision" in fields_by_key:
            # 日を選んだので「月までしか分からない」印を外す。
            await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_date_precision"], user_id=actor_user_id)
    if kind is not None and "ledger_kind" in fields_by_key:
        norm_kind = kind.strip()
        if norm_kind not in LEDGER_KINDS:
            raise ValueError("区分は「支出」または「収入」を指定してください")
        await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_kind"], user_id=actor_user_id, text_val=norm_kind)
    if category is not None and "ledger_category" in fields_by_key:
        await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_category"], user_id=actor_user_id, text_val=category.strip() or "その他")
    if merchant is not None and "ledger_merchant" in fields_by_key:
        await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_merchant"], user_id=actor_user_id, text_val=merchant.strip() or None)
    if payment_method is not None and "ledger_payment_method" in fields_by_key:
        await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_payment_method"], user_id=actor_user_id, text_val=payment_method.strip() or None)
    if "ledger_related_node" in fields_by_key:
        if clear_related_node:
            await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_related_node"], user_id=actor_user_id)
        elif related_node_id is not None:
            rel_node = await session.get(KnowledgeNode, related_node_id)
            if rel_node is None or rel_node.archived_at is not None or not await can_read_node(session, rel_node, actor_user_id):
                raise ValueError("指定された関連ノードが見つからないか権限がありません")
            await _set_field_value(session, node_id=node.id, field=fields_by_key["ledger_related_node"], user_id=actor_user_id, target_node_id=rel_node.id)

    node.updated_at = datetime.utcnow()
    node.updated_by = actor_user_id
    await session.flush()

    # Re-hydrate updated record
    fv_rows = (
        await session.execute(
            select(KnowledgeFieldValue, KnowledgeField.system_key)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .where(KnowledgeFieldValue.node_id == node.id)
        )
    ).all()
    fv_map = {sys_key: fv for fv, sys_key in fv_rows if sys_key}
    attachments = list(
        (await session.scalars(select(KnowledgeAttachment).where(KnowledgeAttachment.node_id == node.id))).all()
    )
    related_titles = await _resolve_related_titles(session, [(node, fv_map, attachments)], actor_user_id)
    entry = _serialize_entry(node, fv_map, attachments, related_titles)

    extra_search = " ".join(
        part
        for part in (entry["date"], entry["kind"], entry["category"], entry["merchant"], entry["payment_method"], f"{entry['amount']}円")
        if part
    )
    await _upsert_search_index(session, node, extra_search)
    await session.flush()
    return entry


async def _require_ledger_entry_node(session: AsyncSession, node: KnowledgeNode) -> None:
    tag_id = await session.scalar(
        select(KnowledgeSupertag.id)
        .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id)
        .where(
            KnowledgeNodeSupertag.node_id == node.id,
            KnowledgeSupertag.docs_library_id == node.docs_library_id,
            KnowledgeSupertag.system_key == LEDGER_ENTRY_TAG_KEY,
            KnowledgeSupertag.definition_role == "app_record",
        ).limit(1)
    )
    if tag_id is None:
        raise LookupError("家計簿レコードではありません")


async def delete_ledger_entry(
    session: AsyncSession,
    actor_user_id: UUID,
    node_id: UUID,
) -> bool:
    node = await session.get(KnowledgeNode, node_id)
    if node is None or node.archived_at is not None:
        raise LookupError("取引レコードが見つかりません")
    library = await session.get(DocsLibrary, node.docs_library_id)
    if library is None or not await can_write_node(session, node, actor_user_id, library=library):
        raise PermissionError("この取引レコードを削除する権限がありません")
    await _require_ledger_entry_node(session, node)
    await DocsGraphService(session).archive_node(node=node, user_id=actor_user_id)
    return True


async def upsert_ledger_budget(
    session: AsyncSession,
    actor_user_id: UUID,
    *,
    category: str,
    amount: Any,
    month: str | None = None,
) -> dict[str, Any]:
    norm_category = (category or "全体").strip() or "全体"
    raw_month = (month or "").strip()
    norm_month = "default" if raw_month.casefold() == "default" else parse_month(raw_month or None)
    yen = parse_yen_int(amount, allow_zero=True)

    library, _, _, budget_tag, budget_fields = await _ensure_ledger_schema(session, actor_user_id)
    root_node = await _ensure_ledger_root_node(session, library, actor_user_id)

    # Check if a budget node already exists for (norm_month, norm_category)
    existing_records = await _load_readable_tagged_records(session, actor_user_id, LEDGER_BUDGET_TAG_KEY)
    target_node: KnowledgeNode | None = None
    for node, fields, _ in existing_records:
        if node.docs_library_id != library.id:
            continue
        m_val = _field_value_to_str(fields.get("ledger_budget_month")) or "default"
        c_val = _field_value_to_str(fields.get("ledger_budget_category")) or "全体"
        if m_val == norm_month and c_val == norm_category:
            target_node = node
            break

    title = f"{'既定' if norm_month == 'default' else norm_month} {norm_category} 予算"
    graph = DocsGraphService(session)
    if target_node is None:
        target_node = await graph.create_node(
            docs_library_id=library.id, user_id=actor_user_id,
            parent=root_node, title=title,
        )
        await graph.add_tag(node=target_node, tag=budget_tag, user_id=actor_user_id)
    else:
        await graph.update_node(node=target_node, user_id=actor_user_id, title=title)

    if "ledger_budget_month" in budget_fields:
        await _set_field_value(session, node_id=target_node.id, field=budget_fields["ledger_budget_month"], user_id=actor_user_id, text_val=norm_month)
    if "ledger_budget_category" in budget_fields:
        await _set_field_value(session, node_id=target_node.id, field=budget_fields["ledger_budget_category"], user_id=actor_user_id, text_val=norm_category)
    if "ledger_budget_amount" in budget_fields:
        await _set_field_value(session, node_id=target_node.id, field=budget_fields["ledger_budget_amount"], user_id=actor_user_id, int_val=yen)

    await _upsert_search_index(session, target_node, f"{norm_month} {norm_category} {yen}円 予算")
    await session.flush()

    return {
        "id": str(target_node.id),
        "month": norm_month,
        "category": norm_category,
        "amount": yen,
        "is_default": norm_month == "default",
    }


def _receipt_hash(source: Path) -> str:
    with source.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()[:10]


async def attach_receipt(
    session: AsyncSession,
    actor_user_id: UUID,
    *,
    node_id: UUID,
    file_name: str,
    source: Path,
    move: bool = False,
    mime_type: str | None,
    workspace_root: Path,
) -> dict[str, Any]:
    """Save a receipt image as a standard KnowledgeAttachment on a ledger entry node."""
    node = await session.get(KnowledgeNode, node_id)
    if node is None or node.archived_at is not None:
        raise LookupError("取引レコードが見つかりません")
    library = await session.get(DocsLibrary, node.docs_library_id)
    if library is None or not await can_write_node(session, node, actor_user_id, library=library):
        raise PermissionError("この取引レコードへレシートを添付する権限がありません")
    await _require_ledger_entry_node(session, node)
    size = source.stat().st_size
    if size == 0:
        raise ValueError("空のファイルは添付できません")

    safe_name = _SAFE_FILENAME_RE.sub("_", Path(file_name or "receipt.jpg").name).strip("._") or "receipt.jpg"
    resolved_mime = (mime_type or "").strip().lower() or mimetypes.guess_type(safe_name)[0] or "image/jpeg"
    media_kind = "image" if resolved_mime.startswith("image/") else "file"

    storage_root = docs_media_root(workspace_root) if is_docs_media(resolved_mime) else workspace_root.resolve()
    rel_dir = Path("_docs") / "attachments" / str(node.id)
    target_dir = (storage_root / rel_dir).resolve()
    if not target_dir.is_relative_to(storage_root.resolve()):
        raise ValueError("添付ファイルの保存先が不正です")
    target_dir.mkdir(parents=True, exist_ok=True)

    stem = Path(safe_name).stem[:60] or "receipt"
    suffix = Path(safe_name).suffix[:16] or ".jpg"
    short_hash = await asyncio.to_thread(_receipt_hash, source)
    unique_name = f"{stem}_{short_hash}{suffix}"
    target_path = (target_dir / unique_name).resolve()
    if not target_path.is_relative_to(target_dir):
        raise ValueError("添付ファイルの保存先が不正です")
    rel_path = target_path.relative_to(storage_root.resolve()).as_posix()
    existing = await session.scalar(select(KnowledgeAttachment).where(
        KnowledgeAttachment.node_id == node.id, KnowledgeAttachment.file_path == rel_path,
    ).limit(1))
    if existing is not None:
        return {"id": str(existing.id), "file_name": existing.file_name,
                "mime_type": existing.mime_type, "url": f"/api/docs/supertag-apps/ledger/attachments/{existing.id}"}
    if move:
        source.replace(target_path)
    else:
        await asyncio.to_thread(shutil.copyfile, source, target_path)
    att = KnowledgeAttachment(
        id=uuid.uuid4(),
        node_id=node.id,
        file_name=unique_name,
        file_path=rel_path,
        mime_type=resolved_mime,
        size_bytes=size,
        sort_order=0,
        media_kind=media_kind,
        attachment_metadata={"kind": "ledger_receipt"},
        created_by=actor_user_id,
    )
    session.add(att)
    await session.flush()

    return {
        "id": str(att.id),
        "file_name": att.file_name,
        "mime_type": att.mime_type or resolved_mime,
        "url": f"/api/docs/supertag-apps/ledger/attachments/{att.id}",
    }


async def resolve_readable_attachment(
    session: AsyncSession,
    actor_user_id: UUID,
    attachment_id: UUID,
    workspace_root: Path,
) -> tuple[KnowledgeAttachment, Path]:
    att = await session.get(KnowledgeAttachment, attachment_id)
    if att is None:
        raise LookupError("添付ファイルが見つかりません")
    node = await session.get(KnowledgeNode, att.node_id)
    if node is None or node.archived_at is not None:
        raise LookupError("添付ファイルが見つかりません")
    library = await session.get(DocsLibrary, node.docs_library_id)
    if library is None or not await can_read_node(session, node, actor_user_id, library=library):
        raise PermissionError("添付ファイルを閲覧する権限がありません")

    await _require_ledger_entry_node(session, node)
    candidates: list[Path] = []
    if is_docs_media(att.mime_type):
        try:
            candidates.append(docs_media_root(workspace_root).resolve())
        except ValueError:
            pass
    candidates.append(workspace_root.resolve())

    for root in candidates:
        candidate = (root / att.file_path).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return att, candidate
    raise LookupError("添付ファイルの実体が見つかりません")
