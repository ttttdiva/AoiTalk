"""受付台帳・人物・家計簿・Docsをまとめて探し、原本の場所を返す。"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any
from uuid import UUID

from sqlalchemy import select

from ...memory.models.personal_clip_intake import PersonalClipIntakeRecord
from ..personal_finance_contracts import finance_owner_actor
from ..personal_finance_service import PersonalFinanceService, SqlPersonalFinanceRepository
from . import ledger, people_service

logger = logging.getLogger(__name__)

# 台帳の本文は暗号化しているため、新しい順にこの件数までを読んで突き合わせる。
LEDGER_SCAN_LIMIT = 2000
FINANCE_SCAN_LIMIT = 1000
_SPLIT_RE = re.compile(r"[\s、。,.・/?？!！「」『』()（）:：]+")
# 質問文の言い回しは検索語にしない。
_STOP_WORDS = {
    "の", "は", "を", "に", "で", "と", "が", "も", "や", "から", "まで", "して", "です", "ます",
    "教えて", "ください", "探して", "検索", "情報", "いつ", "どこ", "誰", "なに", "何", "全部", "一覧",
}
_PARTICLE_RE = re.compile(r"(?:について|に関する|さんの|の|は|を|に|で|が)")
_JA_CHAR = r"[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々〆〇]"
_JA_SPACE_RE = re.compile(rf"(?<={_JA_CHAR})[ \t\u3000]+(?={_JA_CHAR})")


def _fold(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def _compact_with_map(folded: str) -> tuple[str, list[int]]:
    drop = {idx for match in _JA_SPACE_RE.finditer(folded) for idx in range(match.start(), match.end())}
    if not drop:
        return folded, []
    chars: list[str] = []
    positions: list[int] = []
    for idx, ch in enumerate(folded):
        if idx not in drop:
            chars.append(ch)
            positions.append(idx)
    return "".join(chars), positions


def query_terms(query: str) -> list[str]:
    terms: list[str] = []
    for chunk in _SPLIT_RE.split(_fold(query)):
        parts = [chunk, *_PARTICLE_RE.split(chunk)]
        for part in parts:
            part = part.removesuffix("さん")
            if len(part) >= 2 and part not in _STOP_WORDS and part not in terms:
                terms.append(part)
    return terms[:12]


def match_score(terms: list[str], *texts: Any) -> int:
    haystack = _fold(" ".join(str(text or "") for text in texts))
    compact = _JA_SPACE_RE.sub("", haystack)
    return sum(len(term) for term in terms if term in haystack or term in compact)


def _snippet(terms: list[str], text: str, width: int = 160) -> str:
    body = " ".join(str(text or "").split())
    folded = _fold(body)
    compact, index_map = _compact_with_map(folded)
    positions: list[int] = []
    for term in terms:
        pos = folded.find(term)
        if pos >= 0:
            positions.append(pos)
            continue
        cpos = compact.find(term)
        if cpos >= 0:
            positions.append(index_map[cpos] if index_map else cpos)
    start = max(min(positions) - 30, 0) if positions else 0
    return body[start:start + width]


def _hit(kind: str, *, hit_id: str, title: str, snippet: str, url: str, score: int,
         original_url: str = "", **extra: Any) -> dict[str, Any]:
    return {
        "kind": kind, "id": hit_id, "title": title[:300], "snippet": snippet, "url": url,
        "destination_url": url, "original_url": original_url, "original_link": original_url,
        "score": score, **extra,
    }


async def _search_ledger(session: Any, owner: UUID, terms: list[str]) -> list[dict[str, Any]]:
    rows = await session.scalars(
        select(PersonalClipIntakeRecord)
        .where(PersonalClipIntakeRecord.owner_user_id == owner)
        .order_by(PersonalClipIntakeRecord.created_at.desc())
        .limit(LEDGER_SCAN_LIMIT)
    )
    hits: list[dict[str, Any]] = []
    for record in rows:
        meta = record.destination_meta_json or {}
        meta_text = " ".join(
            str(value) for value in meta.values() if isinstance(value, (str, int, float, list))
        )
        fields = (record.destination_label, record.original_filename, record.source_text,
                  record.extracted_text, meta_text)
        score = match_score(terms, *fields)
        if not score:
            continue
        kind = "receipt" if record.route_kind == "finance_receipt" else "intake"
        hits.append(_hit(
            kind, hit_id=str(record.id),
            title=record.destination_label or record.original_filename or "受付記録",
            snippet=_snippet(terms, f"{record.source_text} {record.extracted_text} {meta_text}"),
            url=record.destination_url or "", original_url=ledger.original_url(record.id),
            score=score, route_kind=record.route_kind, status=record.status,
            created_at=record.created_at.isoformat() if record.created_at else "",
        ))
    return hits


async def _search_people(session: Any, owner: UUID, terms: list[str]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for entity in await people_service.list_people(session, owner):
        summary = people_service.person_summary(entity)
        notes = summary.get("notes") or []
        note_texts = [str(note.get("text") or note.get("memo") or "") for note in notes]
        score = match_score(terms, summary.get("name"), summary.get("company"), summary.get("relation"),
                            " ".join(note_texts))
        if not score:
            continue
        sources = [
            {
                "source": note.get("source_label") or note.get("source") or "",
                "captured_at": note.get("at") or note.get("captured_at") or "",
                "original_url": note.get("original_url") or "",
                "memo": note.get("text") or note.get("memo") or "",
            }
            for note in notes[-5:]
        ]
        latest = sources[-1] if sources else {}
        node_id = summary.get("docs_node_id") or ""
        hits.append(_hit(
            "person", hit_id=str(summary.get("id")),
            title=" / ".join(value for value in (summary.get("name"), summary.get("company")) if value),
            snippet=" / ".join(
                value for value in (summary.get("relation"), str(latest.get("memo") or "")) if value
            )[:160],
            url=f"#/docs/{node_id}" if node_id else "",
            original_url=str(latest.get("original_url") or ""),
            # 人物名の一致は本文の一致より上に出す。
            score=score * 3, sources=sources,
        ))
    return hits


async def _search_finance(session_factory: Any, owner: UUID, terms: list[str]) -> list[dict[str, Any]]:
    service = PersonalFinanceService(SqlPersonalFinanceRepository(session_factory))
    entries = await service.list_confirmed_entries(finance_owner_actor(owner), limit=FINANCE_SCAN_LIMIT)
    hits: list[dict[str, Any]] = []
    for entry in entries:
        label = f"{entry.occurred_on} {entry.amount_minor:,} {entry.currency} {entry.category or ''}".strip()
        score = match_score(terms, label, entry.account_alias, str(entry.amount_minor))
        if not score:
            continue
        hits.append(_hit(
            "finance_entry", hit_id=str(entry.row_ref), title=label,
            snippet=entry.account_alias or "", url="#/personal/finance", score=score,
        ))
    return hits


async def _search_docs(session: Any, owner: UUID, query: str, limit: int) -> list[dict[str, Any]]:
    from ..docs_graph_service import DocsGraphService

    service = DocsGraphService(session)
    library = await service.ensure_library(owner)
    found: dict[str, dict[str, Any]] = {}
    terms = query_terms(query)
    for term in [query, *terms[:3]]:
        for node in await service.search(
            docs_library_id=library.id, user_id=owner, query=term, limit=limit
        ):
            node_id = str(node.id)
            if node_id in found:
                continue
            found[node_id] = _hit(
                "docs", hit_id=node_id, title=str(node.title or ""),
                snippet=_snippet(terms, str(node.body_text or "")),
                url=f"#/docs/{node_id}", score=max(match_score(terms, node.title, node.body_text), 1),
            )
    return list(found.values())


async def cross_search(
    get_session: Any,
    owner_user_id: UUID,
    query: str,
    *,
    limit: int = 20,
    include_docs: bool = True,
) -> dict[str, Any]:
    """``get_session`` は新しいセッションを返すコルーチン関数。

    一部の保存先が使えなくても他の結果は返し、使えなかった先を ``unavailable`` に入れる。
    """

    terms = query_terms(query)
    if not terms:
        return {"query": query, "results": [], "unavailable": []}
    hits: list[dict[str, Any]] = []
    unavailable: list[str] = []

    async def with_session(name: str, search):
        try:
            session = await get_session()
            try:
                hits.extend(await search(session))
            finally:
                await session.close()
        except Exception:
            logger.warning("cross search source failed: %s", name, exc_info=True)
            unavailable.append(name)

    await with_session("intake", lambda session: _search_ledger(session, owner_user_id, terms))
    await with_session("people", lambda session: _search_people(session, owner_user_id, terms))
    if include_docs:
        await with_session("docs", lambda session: _search_docs(session, owner_user_id, query, limit))
    try:
        hits.extend(await _search_finance(get_session, owner_user_id, terms))
    except Exception:
        logger.warning("cross search source failed: finance", exc_info=True)
        unavailable.append("finance")
    hits.sort(key=lambda hit: hit["score"], reverse=True)
    return {"query": query, "results": hits[: max(limit, 1)], "unavailable": unavailable}
