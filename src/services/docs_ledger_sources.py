"""Docsに残っている購入記録・領収書・定期支出を家計簿へつなぐ。

- 原本(家電購入、購入品・家電、個人書類)は変えない。家計簿の明細を1件作り、関連ノードで原本を指す。
- 重複防止キー ``source:<原本のID>`` は消した明細にも残るため、何度実行しても増えず、消した物も戻らない。
- 日付や金額が足りない記録は推測で埋めず、足りない項目を添えて返す。
- 定期支出(固定費・サブスク)は見込みの金額なので、支出の実績には足さない。
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    DocsLibrary,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    KnowledgeSupertagField,
)
from . import docs_ledger_service as ledger
from .docs_acl import can_write_node
from .docs_graph_service import DocsGraphService
from .docs_workspace import ensure_docs_library

SOURCE_KEY_PREFIX = "source:"
PURCHASE_CATEGORY = "家電・家具・PC"
PURCHASE_TAG_KEY = "personal_purchase"
PURCHASE_TAG_NAME = "家電購入"
DOCUMENT_TAG_KEY = "personal_document"
DOCUMENT_ARCHIVE_KEY = "personal_document_archive"
RECURRING_TAG_KEY = "recurring_cost"
CONTRACT_TAG_KEY = "personal_contract"
PRECISION_FIELD_KEY = "ledger_date_precision"
STATUS_ACTIVE = "利用中"
STATUS_ENDED = "解約済み"

_RECURRING_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("recurring_cost_category", "区分", "options"),
    ("recurring_cost_provider", "支払先・サービス", "text"),
    ("recurring_cost_monthly", "月額", "number"),
    ("recurring_cost_contract", "年額・契約額", "text"),
    ("recurring_cost_condition", "条件", "text"),
    ("recurring_cost_next_on", "次回請求日", "date"),
    ("recurring_cost_payment_method", "支払い方法", "options"),
    ("recurring_cost_status", "状態", "options"),
)
_SHOPS = {
    "amazon.co.jp": "Amazon", "amazon.com": "Amazon.com", "sofmap.com": "ソフマップ",
    "tsukumo.co.jp": "ツクモ", "pc-koubou.jp": "パソコン工房", "yodobashi.com": "ヨドバシカメラ",
    "biccamera.com": "ビックカメラ", "biccamera.rakuten.co.jp": "楽天ビック", "rakuten.co.jp": "楽天市場",
    "joshinweb.jp": "Joshin", "dell.com": "Dell", "kagg.jp": "Kagg", "e-earphone.jp": "eイヤホン",
}
_CATEGORY_WORDS: tuple[tuple[str, str], ...] = (
    ("医療・健康", r"薬局|クリニック|病院|医院|歯科|診療|調剤|OPTIQUE|眼鏡|メガネ|ドラッグ"),
    ("旅行・イベント", r"ホテル|旅館|宿泊|航空|イベント|入場"),
    ("食費", r"飲食|食品|食料|食事|まいばすけっと|スーパー|サイゼリヤ|とんかつ|うな|横丁|弁当|レストラン|カフェ|ラーメン|買い物"),
    ("住居・光熱", r"家賃|賃貸|保証委託|レジデンシャル|電力|水道|ガス"),
    ("交通費", r"鉄道|タクシー|乗車|駐車|高速"),
    (PURCHASE_CATEGORY, r"デスク|家具|家電|パソコン|カメラ"),
    ("日用品", r"日用品|雑貨|文具"),
    ("衣服・美容", r"衣料|洋服|美容|理容"),
)
_YEN = re.compile(r"[¥]?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,12})円?")
_TOTAL_YEN = re.compile(r"合計(?:[¥]\s*([0-9][0-9,]*)|([0-9][0-9,]*)円)")
_DAY = re.compile(r"(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})日?")
_MONTH = re.compile(r"(\d{4})[-./年](\d{1,2})月?")
_PURCHASED = re.compile(r"購入(?:日|時期)[:：]\s*([0-9][0-9年月日/.\-]*)")
_PAID_DOCUMENT = re.compile(r"領収|レシート|売上票|買上|支払明細|受領証")
_RECEIPT_WORDS = re.compile(r"の?(?:請求書兼)?(?:領収書|領収証|レシート|支払明細書).*$")
_TEXT_DOCUMENT = re.compile(r"領収日[:：]\s*([0-9\-/.年月日]+).*?合計金額[:：]\s*([0-9,]+)円", re.S)
_TEXT_ISSUER = re.compile(r"発行元[:：]\s*(\S+)")


@dataclass(frozen=True)
class SourceRecord:
    """原本1件。金額か日付が無い物も、足りない記録として残す。"""

    id: UUID
    kind: str  # purchase / receipt
    title: str
    amount: int | None
    day: str | None  # YYYY-MM-DD。月までしか分からない時は1日
    precision: str = "日"
    group: str = ""
    item_type: str = ""
    quantity: int = 1
    merchant: str = ""
    category: str = "その他"
    payment_method: str = ""
    raw_amount: str = ""

    @property
    def key(self) -> str:
        return f"{SOURCE_KEY_PREFIX}{self.id}"

    @property
    def missing(self) -> list[str]:
        return [name for name, value in (("日付", self.day), ("金額", self.amount)) if not value]


@dataclass(frozen=True)
class SourceState:
    """linked=明細あり / new=これから作る / missing=項目不足 / duplicate=同じ買い物 / removed=本人が消した"""

    record: SourceRecord
    state: str
    entry_id: str | None = None
    duplicate_of: str | None = None


def _plain(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def parse_amount(value: Any) -> int | None:
    match = _YEN.fullmatch(_plain(value).replace(" ", ""))
    return int(match[1].replace(",", "")) or None if match else None


def parse_day(value: Any) -> tuple[str | None, str]:
    text = _plain(value).replace(" ", "")
    for pattern, precision in ((_DAY, "日"), (_MONTH, "月")):
        match = pattern.fullmatch(text)
        if match:
            parts = [int(part) for part in match.groups()] + ([1] if precision == "月" else [])
            try:
                return date(*parts).isoformat(), precision
            except ValueError:
                return None, "日"
    return None, "日"


def shop_from_url(value: Any) -> str:
    host = (urlsplit(str(value or "").strip()).hostname or "").removeprefix("www.")
    return next((name for domain, name in _SHOPS.items() if host == domain or host.endswith("." + domain)), host)


def guess_category(*texts: str) -> str:
    text = _plain(" ".join(texts))
    return next((name for name, words in _CATEGORY_WORDS if re.search(words, text)), "その他")


def guess_payment(title: str) -> str:
    if re.search(r"PayPay|QR", title):
        return "QR決済"
    return "クレジットカード" if "クレジット" in title else ""


def purchase_record(
    node_id: UUID, title: str, group: str, description: str, values: Mapping[str, str],
) -> SourceRecord:
    note = _plain(description)
    raw = values.get("価格", "")
    amount = parse_amount(raw)
    try:
        quantity = max(1, int(float(values.get("数量") or 1)))
    except ValueError:
        quantity = 1
    total = _TOTAL_YEN.search(note)
    if quantity > 1 and total:
        amount = int((total[1] or total[2]).replace(",", ""))
    day, precision = parse_day(values.get("購入日"))
    if day is None and (noted := _PURCHASED.search(note)):
        day, precision = parse_day(noted[1])
    return SourceRecord(
        id=node_id, kind="purchase", title=title, amount=amount, day=day, precision=precision,
        group=group, item_type=values.get("種別", ""), quantity=quantity,
        merchant=shop_from_url(values.get("URL") or values.get("出典")),
        category=PURCHASE_CATEGORY, raw_amount="" if amount else raw,
    )


def receipt_record(
    node_id: UUID, title: str, group: str, values: Mapping[str, str],
) -> SourceRecord | None:
    """支払い済みと読める書類だけを返す。請求書は支払いの実績にしない。"""

    issuer = values.get("personal_document_issuer", "")
    paid_on = values.get("personal_document_receipt_date", "")
    amount = parse_amount(values.get("personal_document_amount", "").removesuffix(".0"))
    if amount is None and not paid_on:
        return None
    if not paid_on:
        if not _PAID_DOCUMENT.search(title):
            return None
        paid_on = values.get("personal_document_issued") or values.get("personal_document_printed_date") or ""
    day, precision = parse_day(paid_on)
    name = _RECEIPT_WORDS.sub("", title).strip() if title != issuer else ""
    return SourceRecord(
        id=node_id, kind="receipt", title=name or issuer or title, amount=amount, day=day, precision=precision,
        group=group, merchant=issuer, category=guess_category(title, issuer), payment_method=guess_payment(title),
    )


def text_receipt_record(node_id: UUID, title: str, group: str, text: str) -> SourceRecord | None:
    """属性を持たない書類ノード。本文に領収日と合計金額がそろう物だけを読む。"""

    match = _TEXT_DOCUMENT.search(_plain(text))
    if not match or not _PAID_DOCUMENT.search(title):
        return None
    issuer = _TEXT_ISSUER.search(_plain(text))
    return receipt_record(node_id, title, group, {
        "personal_document_issuer": issuer[1] if issuer else "",
        "personal_document_receipt_date": match[1], "personal_document_amount": match[2],
    })


def _names(*texts: str) -> set[str]:
    return {word for text in texts for word in re.findall(r"[a-z]{4,}", _plain(text).casefold())}


def _shares_name(left: str, right: str) -> bool:
    a, b = (_plain(text).casefold().replace(" ", "") for text in (left, right))
    return bool(a and b) and a[:4] == b[:4]


def _same_purchase(one: SourceRecord, other: SourceRecord) -> bool:
    if not one.amount or one.amount != other.amount:
        return False
    if one.day and other.day:
        if "月" in (one.precision, other.precision):
            close = one.day[:7] == other.day[:7]
        else:
            close = abs(date.fromisoformat(one.day).toordinal() - date.fromisoformat(other.day).toordinal()) <= 3
        if one.kind != other.kind:
            return close or bool(_names(one.title, one.merchant) & _names(other.title, other.merchant))
        # 同じ種類どうしは、別の日・別の店・別の品なら別の支払いとして残す。
        return one.day == other.day and one.title == other.title and one.merchant == other.merchant
    return bool(one.item_type and one.item_type == other.item_type) or any(
        _shares_name(left, right)
        for left, right in ((one.title, other.title), (one.merchant, other.merchant))
    )


def match_sources(
    records: Iterable[SourceRecord], entries: Iterable[Mapping[str, Any]], known_keys: Mapping[str, str | None],
) -> list[SourceState]:
    """原本ごとの状態を決める。``known_keys`` は消した明細も含む重複防止キー(値は残っている明細のID)。"""

    ordered = sorted(records, key=lambda r: (r.day is None, r.kind != "purchase", str(r.id)))
    manual = [
        SourceRecord(id=UUID(int=0), kind="entry", title=str(e["title"]), amount=int(e["amount"]),
                     day=str(e["date"]), merchant=str(e.get("merchant") or ""), raw_amount=str(e["id"]))
        for e in entries
        if e["kind"] == "支出" and not str(e.get("dedupe_key") or "").startswith(SOURCE_KEY_PREFIX)
    ]
    kept: list[SourceRecord] = []
    states: list[SourceState] = []
    for record in ordered:
        if record.key in known_keys:
            entry_id = known_keys[record.key]
            states.append(SourceState(record, "linked" if entry_id else "removed", entry_id))
            kept.append(record)
            continue
        twin = next((item for item in manual if record.amount and _same_purchase(record, item)), None)
        if twin:
            states.append(SourceState(record, "duplicate", entry_id=twin.raw_amount))
            continue
        twin = next((item for item in kept if _same_purchase(record, item)), None)
        if twin:
            states.append(SourceState(record, "duplicate", duplicate_of=str(twin.id)))
            continue
        states.append(SourceState(record, "missing" if record.missing else "new"))
        if not record.missing:
            kept.append(record)
    return states


# --- 読み込み ---------------------------------------------------------------


async def _own_library(session: AsyncSession, user_id: UUID) -> DocsLibrary | None:
    return await session.scalar(select(DocsLibrary).where(DocsLibrary.owner_user_id == user_id).limit(1))


async def _tagged_values(
    session: AsyncSession, library_id: UUID, tag_filter: Any,
) -> list[tuple[KnowledgeNode, str, dict[str, KnowledgeFieldValue]]]:
    """タグの付いた現行ノード、親の名前、属性(名前とシステムキーの両方で引ける)を返す。"""

    nodes = list((await session.scalars(
        select(KnowledgeNode)
        .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id)
        .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id)
        .where(
            KnowledgeNode.docs_library_id == library_id, KnowledgeNode.archived_at.is_(None),
            KnowledgeSupertag.docs_library_id == library_id, tag_filter,
        )
        .order_by(KnowledgeNode.sort_order, KnowledgeNode.created_at, KnowledgeNode.id)
    )).unique().all())
    if not nodes:
        return []
    values: dict[UUID, dict[str, KnowledgeFieldValue]] = defaultdict(dict)
    for value, key, name in (await session.execute(
        select(KnowledgeFieldValue, KnowledgeField.system_key, KnowledgeField.name)
        .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
        .where(KnowledgeFieldValue.node_id.in_([node.id for node in nodes]))
    )).all():
        for ref in (key, name):
            if ref:
                values[value.node_id][ref] = value
    parents = {
        row.id: row.title or "" for row in (await session.scalars(
            select(KnowledgeNode).where(KnowledgeNode.id.in_({n.parent_id for n in nodes if n.parent_id}))
        )).all()
    }
    return [(node, parents.get(node.parent_id, ""), values.get(node.id, {})) for node in nodes]


def _texts(values: Mapping[str, KnowledgeFieldValue]) -> dict[str, str]:
    result: dict[str, str] = {}
    for ref, value in values.items():
        text = ledger._field_value_to_str(value)
        if not text and value.value_number is not None:
            text = f"{value.value_number:g}" if value.value_number % 1 else str(int(value.value_number))
        if text:
            result[ref] = text
    return result


async def read_source_records(session: AsyncSession, user_id: UUID) -> list[SourceRecord]:
    library = await _own_library(session, user_id)
    if library is None:
        return []
    records: list[SourceRecord] = []
    purchases = or_(
        KnowledgeSupertag.system_key == PURCHASE_TAG_KEY, KnowledgeSupertag.name == PURCHASE_TAG_NAME,
    )
    for node, group, values in await _tagged_values(session, library.id, purchases):
        records.append(purchase_record(node.id, node.title or "", group, node.description or "", _texts(values)))
    documents = await _tagged_values(session, library.id, KnowledgeSupertag.system_key == DOCUMENT_TAG_KEY)
    for node, group, values in documents:
        record = receipt_record(node.id, node.title or "", group, _texts(values))
        if record:
            records.append(record)
    seen = {node.id for node, _, _ in documents}
    archive = select(KnowledgeNode.id).where(
        KnowledgeNode.docs_library_id == library.id, KnowledgeNode.system_key == DOCUMENT_ARCHIVE_KEY,
    )
    for node in (await session.scalars(select(KnowledgeNode).where(
        KnowledgeNode.docs_library_id == library.id, KnowledgeNode.archived_at.is_(None),
        KnowledgeNode.root_page_id.in_(archive),
    ))).all():
        if node.id not in seen:
            record = text_receipt_record(node.id, node.title or "", "", node.description or "")
            if record:
                records.append(record)
    return list({record.id: record for record in records}.values())


async def _known_source_keys(session: AsyncSession, user_id: UUID) -> dict[str, str | None]:
    """作成済みのキー。消した明細のキーも含める。"""

    library = await _own_library(session, user_id)
    if library is None:
        return {}
    keys: dict[str, str | None] = {}
    for text, node_id, archived_at in (await session.execute(
        select(KnowledgeFieldValue.value_text, KnowledgeNode.id, KnowledgeNode.archived_at)
        .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
        .join(KnowledgeNode, KnowledgeNode.id == KnowledgeFieldValue.node_id)
        .where(KnowledgeNode.docs_library_id == library.id, KnowledgeField.system_key == "ledger_dedupe_key")
    )).all():
        if str(text or "").startswith(SOURCE_KEY_PREFIX):
            keys[text] = str(node_id) if archived_at is None else keys.get(text)
    return keys


async def _statement_entries(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    """CSVやレシートの取り込みで確定した明細(円だけ)。訂正は取り込みの画面で行う。"""

    from ..memory.models.personal_finance import PersonalFinanceEntry
    from .personal_finance_service import current_entry_filter

    items = []
    for entry in (await session.scalars(select(PersonalFinanceEntry).where(
        PersonalFinanceEntry.owner_user_id == user_id, *current_entry_filter(PersonalFinanceEntry),
    ))).all():
        row = entry.payload["row"]
        if row["currency"] != "JPY":
            continue
        items.append({
            "id": f"finance:{entry.row_ref}", "title": row.get("description") or row.get("category") or "明細",
            "date": row["occurred_on"], "amount": int(row["amount_minor"]),
            "kind": "収入" if row["kind"] == "income" else "支出",
            "category": row.get("category") or "その他", "merchant": row.get("description") or "",
            "payment_method": row.get("account_alias") or "", "memo": row.get("memo") or "",
            "receipts": [], "origin": "statement",
        })
    return items


async def _all_entries(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    entries = await ledger.list_ledger_entries(session, user_id, limit=None)
    for entry in entries:
        entry["origin"] = "ledger"
    return entries + await _statement_entries(session, user_id)


async def _states(session: AsyncSession, user_id: UUID) -> tuple[list[dict[str, Any]], list[SourceState]]:
    entries = await _all_entries(session, user_id)
    return entries, match_sources(
        await read_source_records(session, user_id), entries, await _known_source_keys(session, user_id),
    )


# --- 定期支出 ---------------------------------------------------------------


def recurring_name(title: str) -> str:
    """「サービス：980円（条件）」の金額より前を名前にする。"""

    return re.sub(r"[：:\s]*(?:月換算|推定)?\s*[¥￥]?[0-9][0-9,.]*\s*円.*$", "", title).strip("：: ") or title


def _contract_monthly(text: str) -> float | None:
    plain = _plain(text).replace(" ", "")
    match = re.fullmatch(r"(月額|年額|月|年)?[:]?¥?([0-9][0-9,]*)円?(?:/(月|年))?", plain)
    if not match:
        return None
    unit = (match[1] or "") + (match[3] or "")
    amount = int(match[2].replace(",", ""))
    return amount / 12 if "年" in unit else amount if "月" in unit else None


async def list_recurring_costs(session: AsyncSession, user_id: UUID) -> list[dict[str, Any]]:
    library = await _own_library(session, user_id)
    if library is None:
        return []
    items = []
    for node, _, raw in await _tagged_values(session, library.id, KnowledgeSupertag.system_key == RECURRING_TAG_KEY):
        values = _texts(raw)
        group = values.get("recurring_cost_category", "")
        if "合計" in group:
            continue
        monthly = raw.get("recurring_cost_monthly")
        items.append({
            "id": str(node.id), "kind": "recurring", "name": recurring_name(node.title or ""),
            "group": group or "その他",
            "monthly": float(monthly.value_number) if monthly is not None and monthly.value_number is not None else None,
            "contract": values.get("recurring_cost_contract", ""),
            "condition": values.get("recurring_cost_condition", ""),
            "next_on": ledger._field_value_to_date(raw.get("recurring_cost_next_on")) or None,
            "payment_method": values.get("recurring_cost_payment_method", ""),
            "status": values.get("recurring_cost_status") or STATUS_ACTIVE,
            "updated_at": node.updated_at.isoformat() if node.updated_at else None,
        })
    for node, _, raw in await _tagged_values(session, library.id, KnowledgeSupertag.system_key == CONTRACT_TAG_KEY):
        values = _texts(raw)
        items.append({
            "id": str(node.id), "kind": "contract", "name": values.get("contract_provider") or node.title or "",
            "group": "契約・サブスク", "monthly": _contract_monthly(values.get("contract_price", "")),
            "contract": values.get("contract_price", ""), "condition": values.get("contract_cancellation_terms", ""),
            "next_on": parse_day(values.get("contract_renewal_date"))[0], "payment_method": "",
            "status": STATUS_ACTIVE, "updated_at": node.updated_at.isoformat() if node.updated_at else None,
        })
    return items


async def _ensure_field(
    session: AsyncSession, library: DocsLibrary, tag: KnowledgeSupertag, key: str, name: str, field_type: str,
) -> KnowledgeField:
    field = await session.scalar(select(KnowledgeField).where(
        KnowledgeField.supertag_id == tag.id, KnowledgeField.system_key == key,
    ))
    if field is None:
        count = len((await session.scalars(
            select(KnowledgeField.id).where(KnowledgeField.supertag_id == tag.id)
        )).all())
        field = KnowledgeField(
            docs_library_id=library.id, supertag_id=tag.id, system_key=key, name=name,
            field_type=field_type, required=False, options_json={}, sort_order=count,
        )
        session.add(field)
        await session.flush()
        session.add(KnowledgeSupertagField(
            supertag_id=tag.id, field_id=field.id, sort_order=count, required=False,
            show_in_template=True, optional=False,
        ))
        await session.flush()
    return field


async def _recurring_tag(session: AsyncSession, library: DocsLibrary) -> tuple[KnowledgeSupertag, dict[str, KnowledgeField]]:
    await session.execute(select(DocsLibrary.id).where(DocsLibrary.id == library.id).with_for_update())
    tag = await session.scalar(select(KnowledgeSupertag).where(
        KnowledgeSupertag.docs_library_id == library.id, KnowledgeSupertag.system_key == RECURRING_TAG_KEY,
    ))
    if tag is None:
        names = set((await session.scalars(
            select(KnowledgeSupertag.name).where(KnowledgeSupertag.docs_library_id == library.id)
        )).all())
        tag = KnowledgeSupertag(
            docs_library_id=library.id, system_key=RECURRING_TAG_KEY, definition_role="record_schema",
            name="定期支出" if "定期支出" not in names else f"定期支出 ({RECURRING_TAG_KEY})",
            base_type="record", template_json={}, pinned_field_ids=[], config_json={},
        )
        session.add(tag)
        await session.flush()
    return tag, {
        key: await _ensure_field(session, library, tag, key, name, kind) for key, name, kind in _RECURRING_FIELDS
    }


def _recurring_values(changes: Mapping[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if "monthly" in changes:
        monthly = changes["monthly"]
        if monthly is not None and not 0 <= float(monthly) <= 1e10:
            raise ValueError("月額は0円以上で指定してください")
        values["recurring_cost_monthly"] = monthly
    if changes.get("next_on"):
        values["recurring_cost_next_on"] = ledger.parse_iso_date(changes["next_on"])
    elif "next_on" in changes:
        values["recurring_cost_next_on"] = None
    if "status" in changes:
        if changes["status"] not in {STATUS_ACTIVE, STATUS_ENDED}:
            raise ValueError("状態を確認してください")
        values["recurring_cost_status"] = changes["status"]
    for key, field in (("group", "recurring_cost_category"), ("payment_method", "recurring_cost_payment_method"),
                       ("contract", "recurring_cost_contract"), ("condition", "recurring_cost_condition")):
        if key in changes:
            values[field] = str(changes[key] or "").strip() or None
    return values


def _recurring_title(name: str, monthly: float | None) -> str:
    return name if monthly is None else f"{name}：{monthly:,.10g}円"


async def save_recurring_cost(
    session: AsyncSession, user_id: UUID, node_id: UUID | None, changes: Mapping[str, Any],
) -> dict[str, Any]:
    """定期支出を1件追加する(node_idなし)か、渡した項目だけを直す。"""

    values = _recurring_values(changes)
    name = str(changes.get("name") or "").strip()
    if "name" in changes and not name:
        raise ValueError("名前を入力してください")
    graph = DocsGraphService(session)
    if node_id is None:
        if not name:
            raise ValueError("名前を入力してください")
        library = await ensure_docs_library(session, owner_user_id=user_id)
        tag, fields = await _recurring_tag(session, library)
        root = await ledger._ensure_ledger_root_node(session, library, user_id)
        node = await graph.create_node(
            docs_library_id=library.id, user_id=user_id, parent=root,
            title=_recurring_title(name, changes.get("monthly")),
        )
        await graph.add_tag(node=node, tag=tag, user_id=user_id)
        values.setdefault("recurring_cost_provider", name)
        values.setdefault("recurring_cost_category", "趣味")
    else:
        node = await session.get(KnowledgeNode, node_id)
        current = next((item for item in await list_recurring_costs(session, user_id)
                        if item["id"] == str(node_id) and item["kind"] == "recurring"), None)
        if node is None or current is None:
            raise LookupError("定期支出が見つかりません")
        library = await session.get(DocsLibrary, node.docs_library_id)
        if library is None or not await can_write_node(session, node, user_id, library=library):
            raise PermissionError("この定期支出を編集する権限がありません")
        _, fields = await _recurring_tag(session, library)
        if name or "monthly" in changes:
            await graph.update_node(
                node=node, user_id=user_id, change_summary="定期支出を更新",
                title=_recurring_title(name or current["name"], changes.get("monthly", current["monthly"])),
            )
        if name:
            values["recurring_cost_provider"] = name
    await graph.set_fields(node=node, values={fields[key].id: value for key, value in values.items()}, user_id=user_id)
    await session.flush()
    return next(item for item in await list_recurring_costs(session, user_id) if item["id"] == str(node.id))


# --- 取り込みと一覧 ----------------------------------------------------------


async def set_entry_precision(session: AsyncSession, user_id: UUID, node_id: UUID, precision: str) -> None:
    node = await session.get(KnowledgeNode, node_id)
    library = await session.get(DocsLibrary, node.docs_library_id) if node is not None else None
    if library is None:
        raise LookupError("取引レコードが見つかりません")
    tag = await session.scalar(select(KnowledgeSupertag).where(
        KnowledgeSupertag.docs_library_id == library.id, KnowledgeSupertag.system_key == ledger.LEDGER_ENTRY_TAG_KEY,
    ))
    field = await _ensure_field(session, library, tag, PRECISION_FIELD_KEY, "日付の精度", "options")
    await DocsGraphService(session).set_field_by_id(node=node, field_id=field.id, value=precision, user_id=user_id)


async def sync_ledger_sources(session: AsyncSession, user_id: UUID, *, apply: bool = True) -> dict[str, int]:
    """未登録の原本を明細にする。commit / rollback は呼び出し元が行う。"""

    library = await _own_library(session, user_id)
    if library is None:
        return {"created": 0, "linked": 0, "duplicate": 0, "missing": 0, "removed": 0}
    if apply:
        # 同時に開いた画面からの取り込みを直列にし、待った後で読み直す。
        await session.execute(select(DocsLibrary.id).where(DocsLibrary.id == library.id).with_for_update())
    _, states = await _states(session, user_id)
    counts = {"created": 0, "linked": 0, "duplicate": 0, "missing": 0, "removed": 0}
    for item in states:
        record = item.record
        if item.state != "new":
            counts[item.state] += 1
            continue
        counts["created"] += 1
        if not apply:
            continue
        entry, _ = await ledger.create_ledger_entry(
            session, user_id, title=record.title, amount=record.amount, entry_date=record.day,
            category=record.category, merchant=record.merchant, payment_method=record.payment_method,
            related_node_id=record.id, dedupe_key=record.key,
        )
        if record.precision == "月":
            await set_entry_precision(session, user_id, UUID(entry["id"]), "月")
    return counts


async def get_ledger_dashboard(session: AsyncSession, user_id: UUID) -> dict[str, Any]:
    """画面の統計と表が同じ明細を使えるよう、全期間の明細と原本の状態をまとめて返す。"""

    entries, states = await _states(session, user_id)
    by_id = {str(state.record.id): state.record for state in states}
    precisions = {
        str(node_id): text for node_id, text in (await session.execute(
            select(KnowledgeFieldValue.node_id, KnowledgeFieldValue.value_text)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .where(KnowledgeField.system_key == PRECISION_FIELD_KEY)
        )).all()
    }
    for entry in entries:
        record = by_id.get(str(entry.get("related_node_id") or ""))
        entry["date_precision"] = "月" if precisions.get(entry["id"]) == "月" else "日"
        entry["item_type"] = record.item_type if record else ""
        if record and entry["origin"] == "ledger":
            entry["origin"] = record.kind
    sources = [{
        "id": str(state.record.id), "kind": state.record.kind, "state": state.state,
        "title": state.record.title, "amount": state.record.amount, "raw_amount": state.record.raw_amount,
        "date": state.record.day, "date_precision": state.record.precision, "group": state.record.group,
        "item_type": state.record.item_type, "quantity": state.record.quantity,
        "merchant": state.record.merchant, "category": state.record.category,
        "payment_method": state.record.payment_method, "missing": state.record.missing,
        "entry_id": state.entry_id, "duplicate_of": state.duplicate_of,
    } for state in states]
    records = await ledger._load_readable_tagged_records(session, user_id, ledger.LEDGER_BUDGET_TAG_KEY)
    return {
        "today": ledger._today_jst().isoformat(),
        "entries": entries,
        "sources": sources,
        "recurring": await list_recurring_costs(session, user_id),
        "budgets": [{
            "id": str(node.id),
            "month": ledger._field_value_to_str(fields.get("ledger_budget_month")) or "default",
            "category": ledger._field_value_to_str(fields.get("ledger_budget_category")) or "全体",
            "amount": ledger._field_value_to_yen(fields.get("ledger_budget_amount")),
        } for node, fields, _ in records],
    }
