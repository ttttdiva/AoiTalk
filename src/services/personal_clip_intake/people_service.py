"""知人の情報を人物エンティティへ出典と日時付きで積む。同名の別人らしいときは保留する。"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from ...memory.models.knowledge import KnowledgeNode, KnowledgeNodeSupertag
from ...memory.models.personal_clip_intake import PersonalPersonEntity

logger = logging.getLogger(__name__)

_HONORIFIC_RE = re.compile(r"(さん|氏|くん|君|ちゃん|様)$")
_COMPANY_NOISE_RE = re.compile(r"株式会社|合同会社|有限会社|\(株\)|（株）|inc\.?|corp\.?|co\.,? ?ltd\.?|ltd\.?|llc|\s")


def normalize_name(name: str) -> str:
    value = unicodedata.normalize("NFKC", str(name or "")).strip()
    value = _HONORIFIC_RE.sub("", value)
    return re.sub(r"\s+", "", value).lower()


def normalize_company(company: str) -> str:
    return _COMPANY_NOISE_RE.sub("", unicodedata.normalize("NFKC", str(company or "")).lower())


def name_key(name: str) -> str:
    return hashlib.sha256(normalize_name(name).encode("utf-8")).hexdigest()


def companies_compatible(left: str, right: str) -> bool:
    first, second = normalize_company(left), normalize_company(right)
    return not first or not second or first in second or second in first


@dataclass
class PersonOutcome:
    needs_review: bool
    review_reason: str = ""
    entity: PersonalPersonEntity | None = None
    created: bool = False
    candidates: list[dict[str, str]] = field(default_factory=list)


def person_summary(entity: PersonalPersonEntity) -> dict[str, Any]:
    payload = dict(entity.payload or {})
    return {
        "id": str(entity.id),
        "name": payload.get("name", ""),
        "company": payload.get("company", ""),
        "role": payload.get("role", ""),
        "relation": payload.get("relation", ""),
        "channels": list(payload.get("channels") or []),
        "contact": payload.get("contact", ""),
        "summary": payload.get("summary", ""),
        "previous_companies": list(payload.get("previous_companies") or []),
        "notes": list(payload.get("notes") or []),
        "docs_node_id": str(entity.docs_node_id) if entity.docs_node_id else None,
        "created_at": entity.created_at.isoformat() if entity.created_at else None,
        "updated_at": entity.updated_at.isoformat() if entity.updated_at else None,
    }


async def list_people(session: Any, owner_user_id: UUID, *, limit: int = 2000) -> list[PersonalPersonEntity]:
    return list(
        (
            await session.execute(
                select(PersonalPersonEntity)
                .where(PersonalPersonEntity.owner_user_id == owner_user_id)
                .order_by(PersonalPersonEntity.updated_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    )


async def _matches(session: Any, owner_user_id: UUID, name: str) -> tuple[list, list]:
    """完全一致と、姓だけ・名前だけのような部分一致を分けて返す。"""

    wanted = normalize_name(name)
    exact, partial = [], []
    for entity in await list_people(session, owner_user_id):
        payload = dict(entity.payload or {})
        names = [normalize_name(value) for value in [payload.get("name", ""), *(payload.get("aliases") or [])]]
        if wanted in names:
            exact.append(entity)
        elif len(wanted) >= 2 and any(
            value and (value.startswith(wanted) or wanted.startswith(value)) for value in names
        ):
            partial.append(entity)
    return exact, partial


def _candidates(entities: list) -> list[dict[str, str]]:
    return [
        {"id": str(entity.id), "name": str((entity.payload or {}).get("name", "")),
         "company": str((entity.payload or {}).get("company", ""))}
        for entity in entities[:8]
    ]


def _append(
    entity: PersonalPersonEntity,
    person: dict[str, Any],
    note: dict[str, Any],
    *,
    is_new: bool = False,
) -> None:
    payload = dict(entity.payload or {})
    previous_summary = str(payload.get("summary") or "").strip()
    previous_head = _person_description_head(payload)
    existing_notes = list(payload.get("notes") or [])
    previous_same_record = next(
        (item for item in existing_notes if item.get("record_id") == note["record_id"]),
        None,
    )
    company = str(person.get("company") or "")
    current = str(payload.get("company") or "")
    if company and current and not companies_compatible(current, company):
        previous = list(payload.get("previous_companies") or [])
        previous.append(current)
        payload["previous_companies"] = previous[-10:]
        payload["company"] = company
    elif company and len(company) >= len(current):
        payload["company"] = company
    for key in ("role", "relation", "contact"):
        if person.get(key):
            payload[key] = str(person[key])
    raw_channels = person.get("channels") or []
    if isinstance(raw_channels, str):
        raw_channels = [item.strip() for item in re.split(r"[,、・/]+", raw_channels) if item.strip()]
    if isinstance(raw_channels, list) and raw_channels:
        channels = list(payload.get("channels") or [])
        for ch in raw_channels:
            val = str(ch or "").strip()
            if val and val not in channels:
                channels.append(val)
        payload["channels"] = channels[:20]
    if normalize_name(str(person.get("name") or "")) != normalize_name(str(payload.get("name") or "")):
        aliases = list(payload.get("aliases") or [])
        if person.get("name") and person["name"] not in aliases:
            aliases.append(str(person["name"]))
        payload["aliases"] = aliases[-10:]
    same_record_unchanged = (
        not is_new
        and bool(previous_summary)
        and previous_same_record is not None
        and str(previous_same_record.get("text") or "") == str(note.get("text") or "")
    )
    if not same_record_unchanged:
        payload["summary"] = _merge_person_summary(
            previous_summary,
            previous_head=previous_head,
            current_payload=payload,
            person=person,
            memo=str(note.get("text") or ""),
            is_new=is_new,
        )
    notes = [item for item in existing_notes if item.get("record_id") != note["record_id"]]
    notes.append(note)
    payload["notes"] = notes[-200:]
    entity.payload = payload
    entity.updated_at = datetime.utcnow()


async def upsert_person(
    session: Any,
    owner_user_id: UUID,
    person: dict[str, Any],
    *,
    record_id: UUID,
    source_label: str,
    original_url: str,
    action: str = "",
    person_id: UUID | None = None,
) -> PersonOutcome:
    """``action`` は訂正時だけ指定する（``create`` は別人として、``merge`` は ``person_id`` へ追記）。"""

    name = str(person.get("name") or "").strip()[:80]
    if not name:
        return PersonOutcome(True, "person_name_missing")
    note = {
        "text": str(person.get("memo") or "")[:2000],
        "company": str(person.get("company") or ""),
        "role": str(person.get("role") or ""),
        "at": datetime.utcnow().isoformat(),
        "record_id": str(record_id),
        "source_label": source_label,
        "original_url": original_url,
    }
    target: PersonalPersonEntity | None = None
    if action == "merge":
        target = await session.scalar(
            select(PersonalPersonEntity).where(
                PersonalPersonEntity.owner_user_id == owner_user_id, PersonalPersonEntity.id == person_id
            )
        )
        if target is None:
            raise ValueError("追記先の人物が見つかりません")
    elif action != "create":
        exact, partial = await _matches(session, owner_user_id, name)
        company = str(person.get("company") or "")
        already = [entity for entity in exact + partial
                   if any(item.get("record_id") == str(record_id) for item in (entity.payload or {}).get("notes") or [])]
        if already:
            target = already[0]
        elif exact:
            compatible = [e for e in exact if companies_compatible((e.payload or {}).get("company", ""), company)]
            if len(compatible) == 1:
                target = compatible[0]
            else:
                return PersonOutcome(True, "possible_namesake", candidates=_candidates(exact))
        elif partial:
            compatible = [
                e for e in partial
                if company and (e.payload or {}).get("company")
                and companies_compatible((e.payload or {}).get("company", ""), company)
            ]
            if len(compatible) == 1:
                target = compatible[0]
            elif not company:
                return PersonOutcome(True, "possible_namesake", candidates=_candidates(partial))

    if target is None:
        now = datetime.utcnow()
        target = PersonalPersonEntity(
            id=uuid4(), owner_user_id=owner_user_id, name_key=name_key(name), created_at=now, updated_at=now,
        )
        target.payload = {
            "name": name,
            "company": "",
            "role": "",
            "relation": "",
            "channels": [],
            "contact": "",
            "summary": "",
            "notes": [],
        }
        session.add(target)
        _append(target, {**person, "name": name}, note, is_new=True)
        await session.flush()
        return PersonOutcome(False, entity=target, created=True)
    _append(target, {**person, "name": name}, note, is_new=False)
    await session.flush()
    return PersonOutcome(False, entity=target)


async def remove_record_note(session: Any, owner_user_id: UUID, record_id: UUID) -> None:
    """訂正で人物以外へ移した時、この投入で積んだメモを外す。"""

    for entity in await list_people(session, owner_user_id):
        payload = dict(entity.payload or {})
        notes = list(payload.get("notes") or [])
        kept = [item for item in notes if item.get("record_id") != str(record_id)]
        if len(kept) == len(notes):
            continue
        payload["notes"] = kept
        entity.payload = payload
        entity.updated_at = datetime.utcnow()
    await session.flush()


async def _create_unique(session, service, library_id, owner_user_id, parent, titles: list[str]):
    """同じ親に同名があれば次の候補の題名で作る。"""

    for index, title in enumerate(titles):
        try:
            async with session.begin_nested():
                return await service.create_node(
                    docs_library_id=library_id, user_id=owner_user_id, title=title[:500], parent=parent,
                )
        except Exception:
            if index == len(titles) - 1:
                raise
    raise ValueError("Docsノードを作成できません")


_TRAILING_CLAUSE_NOISE_RE = re.compile(
    r"(?:なんだけど|だけどね|だけど|なんです|なんだ|なのです|なのだ|んだよね|よね|だよ|ですね|です|だ|である|でした|かな|って)+$"
)
_LEADING_PRONOUN_RE = re.compile(r"^(?:この|その|あの)(?:人の|人は|人が|人)")
_REDUNDANT_WORK_RE = re.compile(
    r"^(?:で働いてい?る|に勤めてい?る|に勤務してい?る|に転職した|に入社した|勤務|所属|仕事|職場|会社|で|に|の|と|・|\s)+$"
)


def _strip_redundant_person_memo(
    memo_line: str,
    *,
    name: str,
    channels: list[str],
    relation: str,
    company: str,
    role: str,
) -> str:
    """原文の1行目から名前の前置きと見出しと重複する節を落とす。"""

    if not memo_line:
        return ""
    name_prefix_re = (
        re.compile(
            rf"^(?:この|その|あの)?{re.escape(name)}"
            rf"(?:って人|という人|っていう人|って方|という方|(?:さん|氏|くん|君|ちゃん|様))(?:[はがの]|って)?"
        )
        if name
        else None
    )
    parts = re.split(r"([、。]+)", memo_line)
    kept: list[tuple[str, str]] = []
    for index in range(0, len(parts), 2):
        clause = parts[index].strip()
        delim = parts[index + 1] if index + 1 < len(parts) else ""
        if not clause:
            continue
        if name_prefix_re is not None:
            clause = name_prefix_re.sub("", clause).strip()
        clause = _LEADING_PRONOUN_RE.sub("", clause).strip()
        if not clause:
            continue
        probe = _TRAILING_CLAUSE_NOISE_RE.sub("", clause).strip()
        for value in (company, role, relation):
            if value:
                probe = probe.replace(value, "")
        for ch in channels:
            if ch:
                probe = re.sub(re.escape(ch), "", probe, flags=re.IGNORECASE)
        probe = probe.strip()
        if not probe or _REDUNDANT_WORK_RE.match(probe):
            continue
        kept.append((clause, delim))
    if not kept:
        return ""
    pieces: list[str] = []
    for idx, (clause, delim) in enumerate(kept):
        pieces.append(clause)
        if idx < len(kept) - 1:
            pieces.append(delim or "、")
    return "".join(pieces).strip(" 、。")


_DESCRIPTION_LIMIT = 500
_DEDUP_PUNCT_RE = re.compile(r"[、。,.・:：/／\s「」『』()（）\[\]【】!！?？]+")
_HEAD_BOUNDARY_CHARS = ("。", "．", "、", " ", "　", "/", "／", "\n")
_SENTENCE_END_CHARS = ("。", "．", "!", "?", "！", "？")


def _normalize_for_dedup(text: str) -> str:
    return _DEDUP_PUNCT_RE.sub("", unicodedata.normalize("NFKC", str(text or "")).lower())


def _split_description_segments(text: str) -> list[str]:
    segments: list[str] = []
    for line in str(text or "").splitlines():
        for part in re.split(r"[。．]+", line):
            cleaned = part.strip(" 、。．")
            if cleaned:
                segments.append(cleaned)
    return segments


def _person_description_head(payload: dict[str, Any]) -> str:
    channels = [str(c).strip() for c in (payload.get("channels") or []) if str(c).strip()]
    relation = str(payload.get("relation") or "").strip()
    company = str(payload.get("company") or "").strip()
    role = str(payload.get("role") or "").strip()
    head_parts: list[str] = []
    if channels and relation:
        head_parts.append(f"{'・'.join(channels[:3])}の{relation}")
    elif relation:
        head_parts.append(relation)
    elif channels:
        head_parts.append("・".join(channels[:3]))
    if company:
        head_parts.append(f"{company}{' ' + role if role else ''}".strip())
    elif role:
        head_parts.append(role)
    return " / ".join(head_parts)


def _build_fallback_description(payload: dict[str, Any], memo: str) -> str:
    channels = [str(c).strip() for c in (payload.get("channels") or []) if str(c).strip()]
    relation = str(payload.get("relation") or "").strip()
    company = str(payload.get("company") or "").strip()
    role = str(payload.get("role") or "").strip()
    head = _person_description_head(payload)
    memo_line = next((line.strip() for line in (memo or "").splitlines() if line.strip()), "")
    if head and memo_line:
        detail = _strip_redundant_person_memo(
            memo_line,
            name=str(payload.get("name") or "").strip(),
            channels=channels,
            relation=relation,
            company=company,
            role=role,
        )
        if detail and detail not in head:
            return f"{head}。{detail}"[:_DESCRIPTION_LIMIT]
        return head[:_DESCRIPTION_LIMIT]
    return (head or memo_line)[:_DESCRIPTION_LIMIT]


def _missing_head_parts(
    current_payload: dict[str, Any],
    *,
    previous_head: str,
    known_text: str,
) -> list[str]:
    """見出しの構成要素のうち、旧見出しにも既知の文にも出てこない事実だけを返す。"""

    old_head_parts = {
        _normalize_for_dedup(p) for p in str(previous_head or "").split(" / ") if p.strip()
    }
    norm_known = _normalize_for_dedup(known_text)

    def _is_known(value: str) -> bool:
        norm = _normalize_for_dedup(value)
        return not norm or norm in norm_known

    channels = [str(c).strip() for c in (current_payload.get("channels") or []) if str(c).strip()][:3]
    relation = str(current_payload.get("relation") or "").strip()
    company = str(current_payload.get("company") or "").strip()
    role = str(current_payload.get("role") or "").strip()

    missing: list[str] = []

    rel_part = ""
    if channels and relation:
        rel_part = f"{'・'.join(channels)}の{relation}"
    elif relation:
        rel_part = relation
    elif channels:
        rel_part = "・".join(channels)
    if rel_part and _normalize_for_dedup(rel_part) not in old_head_parts:
        missing_channels = [ch for ch in channels if not _is_known(ch)]
        missing_relation = relation if (relation and not _is_known(relation)) else ""
        if missing_channels and missing_relation:
            missing.append(f"{'・'.join(missing_channels)}の{missing_relation}")
        elif missing_relation:
            missing.append(missing_relation)
        elif missing_channels:
            missing.append("・".join(missing_channels))

    work_part = ""
    if company:
        work_part = f"{company}{' ' + role if role else ''}".strip()
    elif role:
        work_part = role
    if work_part and _normalize_for_dedup(work_part) not in old_head_parts:
        missing_company = company if (company and not _is_known(company)) else ""
        missing_role = role if (role and not _is_known(role)) else ""
        if missing_company and missing_role:
            missing.append(f"{missing_company} {missing_role}")
        elif missing_company:
            missing.append(missing_company)
        elif missing_role:
            missing.append(missing_role)

    return missing


def _merge_person_summary(
    previous_summary: str,
    *,
    previous_head: str,
    current_payload: dict[str, Any],
    person: dict[str, Any],
    memo: str,
    is_new: bool,
) -> str:
    """人物の説明・要約を前の内容を失わずに更新する。"""

    prev = str(previous_summary or "").strip()
    if is_new or not prev:
        explicit = str(person.get("summary") or "").strip()
        if explicit:
            return explicit[:_DESCRIPTION_LIMIT]
        return _build_fallback_description(current_payload, memo)

    channels = [str(c).strip() for c in (current_payload.get("channels") or []) if str(c).strip()]
    relation = str(current_payload.get("relation") or "").strip()
    company = str(current_payload.get("company") or "").strip()
    role = str(current_payload.get("role") or "").strip()
    name = str(current_payload.get("name") or "").strip()

    explicit_incoming = str(person.get("summary") or "").strip()
    raw_incoming = explicit_incoming
    if not raw_incoming:
        raw_incoming = next((line.strip() for line in (memo or "").splitlines() if line.strip()), "")

    incoming_segments: list[str] = []
    for seg in _split_description_segments(raw_incoming):
        cleaned = _strip_redundant_person_memo(
            seg,
            name=name,
            channels=channels,
            relation=relation,
            company=company,
            role=role,
        )
        if cleaned:
            incoming_segments.append(cleaned)

    head_old = str(previous_head or "").strip()
    head_new = _person_description_head(current_payload).strip()
    base = prev
    extra_head_parts: list[str] = []
    if head_new and head_new != head_old:
        if head_old and (
            prev == head_old
            or (prev.startswith(head_old) and prev[len(head_old)] in _HEAD_BOUNDARY_CHARS)
        ):
            candidate_base = f"{head_new}{prev[len(head_old):]}"
            if len(candidate_base) <= _DESCRIPTION_LIMIT:
                base = candidate_base
        elif (
            not head_old
            and not explicit_incoming
            and _normalize_for_dedup(head_new) not in _normalize_for_dedup(prev)
        ):
            candidate_base = f"{head_new}。{prev}"
            if len(candidate_base) <= _DESCRIPTION_LIMIT:
                base = candidate_base
        else:
            known_text = "。".join(part for part in (head_old, prev, *incoming_segments) if part)
            extra_head_parts = _missing_head_parts(
                current_payload,
                previous_head=head_old,
                known_text=known_text,
            )

    candidates = (
        [*incoming_segments, *extra_head_parts]
        if explicit_incoming
        else [*extra_head_parts, *incoming_segments]
    )

    for part in candidates:
        norm_part = _normalize_for_dedup(part)
        if not norm_part or norm_part in _normalize_for_dedup(base):
            continue
        sep = "" if base.endswith(_SENTENCE_END_CHARS) else "。"
        candidate = f"{base}{sep}{part}"
        if len(candidate) <= _DESCRIPTION_LIMIT:
            base = candidate
    return base


def _person_description(payload: dict[str, Any], memo: str) -> str:
    """人物ノードの説明文を、識別できる要約として組み立てる。"""

    explicit = str(payload.get("summary") or "").strip()
    if explicit:
        return explicit[:_DESCRIPTION_LIMIT]
    return _build_fallback_description(payload, memo)


async def link_contact_node(
    session: Any,
    owner_user_id: UUID,
    entity: PersonalPersonEntity,
    *,
    parent: KnowledgeNode | None = None,
    memo: str = "",
) -> str | None:
    """「個人台帳 > 人物 > 人名」のDocsノードを結び、人物スーパータグ・フィールド・説明・メモを反映する。"""

    from ..docs_graph_service import DocsGraphService
    from . import docs_bridge

    service = DocsGraphService(session)
    library = await service.ensure_library(owner_user_id)
    if parent is None:
        parent = await docs_bridge.ensure_personal_ledger_section(session, owner_user_id, "people")
    payload = dict(entity.payload or {})
    name = str(payload.get("name") or "人物").strip()
    node = await session.get(KnowledgeNode, entity.docs_node_id) if entity.docs_node_id else None
    if node is not None and node.archived_at is not None:
        node = None
    tag = await docs_bridge.ensure_person_supertag(session, library.id)
    if node is None:
        # まず個人台帳 > 人物 配下の同名ノードを優先して再利用する。
        candidate = await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.parent_id == parent.id,
                KnowledgeNode.title == name,
                KnowledgeNode.archived_at.is_(None),
            )
        )
        if candidate is not None:
            used = await session.scalar(
                select(PersonalPersonEntity.id).where(
                    PersonalPersonEntity.owner_user_id == owner_user_id,
                    PersonalPersonEntity.docs_node_id == candidate.id,
                    PersonalPersonEntity.id != entity.id,
                )
            )
            if used is None:
                node = candidate
    if node is None and tag is not None:
        existing = list(
            (
                await session.execute(
                    select(KnowledgeNode)
                    .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id)
                    .where(
                        KnowledgeNodeSupertag.supertag_id == tag.id,
                        KnowledgeNode.title == name,
                        KnowledgeNode.archived_at.is_(None),
                    )
                    .limit(2)
                )
            ).scalars().all()
        )
        # 別の人物が既に使っているノードは結ばない。
        for candidate in existing:
            used = await session.scalar(
                select(PersonalPersonEntity.id).where(
                    PersonalPersonEntity.owner_user_id == owner_user_id,
                    PersonalPersonEntity.docs_node_id == candidate.id,
                )
            )
            if used is None and len(existing) == 1:
                node = candidate
    description = _person_description(payload, memo)
    if node is None:
        titles = [name, f"{name}（{payload.get('company') or datetime.now().strftime('%Y-%m-%d %H%M%S')}）"]
        node = await _create_unique(session, service, library.id, owner_user_id, parent, titles)
    current_description = (node.description or "").strip()
    last_generated = str(payload.get("generated_description") or "").strip()
    can_update_description = (not current_description) or (
        bool(last_generated) and current_description == last_generated
    )
    if description and can_update_description:
        if description != current_description:
            await service.update_node(node=node, user_id=owner_user_id, description=description)
        if last_generated != description:
            payload["generated_description"] = description
            entity.payload = payload
    if tag is not None:
        await service.add_tag(node=node, tag=tag, user_id=owner_user_id)
        channels = [str(c).strip() for c in (payload.get("channels") or []) if str(c).strip()]
        raw_values = {
            "関係": str(payload.get("relation") or "").strip(),
            "接点": "・".join(channels) if channels else "",
            "会社・所属": str(payload.get("company") or "").strip(),
            "連絡先": str(payload.get("contact") or "").strip(),
        }
        values = {key: value for key, value in raw_values.items() if value}
        if values:
            await service.set_fields(node=node, values=values, user_id=owner_user_id)
    lines = [line.strip() for line in (memo or "").splitlines() if line.strip()]
    if lines:
        existing_children = set(
            (
                await session.scalars(
                    select(KnowledgeNode.title).where(
                        KnowledgeNode.parent_id == node.id,
                        KnowledgeNode.archived_at.is_(None),
                    )
                )
            ).all()
        )
        for line in list(dict.fromkeys(lines))[:30]:
            if line[:500] in existing_children:
                continue
            await service.create_node(
                docs_library_id=library.id, user_id=owner_user_id, title=line[:500], parent=node,
            )
            existing_children.add(line[:500])
    entity.docs_node_id = node.id
    await session.flush()
    return str(node.id)
