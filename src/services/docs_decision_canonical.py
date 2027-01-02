"""Canonical single-source-of-truth upsert for Docs decision entries.

Automated writers (Project Steward, Daily Intake, Librarian, Project Information
updates) previously appended date-prefixed lines into the ``決定事項`` section,
causing semantic duplicates for the same decision across dates.  This module
maintains one canonical node per decision (topic + scope) while preserving:

- Revision history (``KnowledgeRevision`` + ``body_json.decision_canonical.history``)
- Scope separation (distinct scopes never overwrite each other)
- Rejected / unadopted alternatives (never overwrite an adopted decision)
- Cumulative provenance (``source_refs`` union)
- User approval authority (automatic extraction never silently overwrites a
  ``user_approved`` canonical decision)
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import re
import unicodedata
from typing import Any, Mapping, Sequence
from uuid import UUID

from sqlalchemy import select

from ..memory.models import KnowledgeNode
from .docs_graph_service import DocsGraphService, normalize_docs_title_identity

DECISION_SECTION_TITLES = frozenset({"決定事項", "決定"})
DECISION_FORMAT = "decision_canonical"

_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•・]+|\d+[.)])\s+")
_LEADING_DATE_RE = re.compile(
    r"^\s*(?:[\[【（(]\s*)?(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)(?:\s*[\]】）)])?\s*(?:[:：\-–—|]\s*|\s+)"
)
_EXPLICIT_SCOPE_RE = re.compile(
    r"(?:[\[【（(]\s*(?:適用範囲|対象範囲|対象|scope)\s*[:：]\s*([^\]】）)\n]+?)\s*[\]】）)]"
    r"|(?:^|[\s、,/|])(?:適用範囲|対象範囲|scope)\s*[:：]\s*([^\s、。,;|\]】）)]+))",
    re.IGNORECASE,
)
_REJECTED_PREFIX_RE = re.compile(
    r"^\s*(?:[\[【（(]\s*)?(?:未採用案?|不採用案?|却下案?|見送り案?|非採用|ボツ|rejected|not\s+adopted)(?:\s*[\]】）)])?\s*[:：\-–—]\s*",
    re.IGNORECASE,
)
_REJECTED_MARKER_RE = re.compile(
    r"(?:^\s*(?:[\[【（(]\s*)?(?:未採用案?|不採用案?|却下案?|見送り案?|非採用|ボツ|rejected|not\s+adopted)(?:\s*[\]】）)])?\s*[:：\-–—]?"
    r"|[\[【（(]\s*(?:未採用|不採用|却下|見送り|非採用|ボツ|rejected|not\s+adopted)\s*[\]】）)]"
    r"|(?:は|を)(?:未採用|不採用|却下|見送り)(?:とした|にする|とする|となった|済み|確定)?[。.]?\s*$)",
    re.IGNORECASE,
)
_BRACKET_TOPIC_RE = re.compile(r"^\s*[【\[]([^】\]]{2,80})[】\]]\s*(.+)$")
_COLON_TOPIC_RE = re.compile(r"^\s*([^:：\n]{2,80}?)\s*[:：]\s+(.+)$")
_COLON_TIGHT_TOPIC_RE = re.compile(r"^\s*([^:：\s/]{2,40}?(?:方針|決定|規約|構成|設計|方式|運用|選定|仕様|戦略|ルール|基準))\s*[:：]\s*(.+)$")
_URL_PREFIX_RE = re.compile(r"^\s*https?://", re.IGNORECASE)
_ENV_SCOPE_RE = re.compile(
    r"(?:^|[\s【\[（(])(本番環境|開発環境|検証環境|Personal|Enterprise|Native Mobile|Android|WebUI"
    r"|[a-z0-9_.-]+(?=で)|[\w.-]+?(?=向け|では|における|配下|側では))(?=$|[\s】\]）)]|用|側|向け|で|における|配下)",
    re.IGNORECASE,
)


def is_decision_section(section_title: str | None) -> bool:
    return normalize_docs_title_identity(section_title or "") in {
        normalize_docs_title_identity(name) for name in DECISION_SECTION_TITLES
    }


def _clean_text(value: Any, *, limit: int = 2000) -> str:
    return " ".join(str(value or "").replace("\r\n", "\n").split()).strip()[:limit]


def _norm_token(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join(normalized.split())


def _normalize_date(raw: str | None) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    normalized = (
        text.replace("年", "-")
        .replace("月", "-")
        .replace("日", "")
        .replace("/", "-")
    )
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", normalized)
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    if not (1900 <= year <= 2200 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _dedupe_source_refs(*groups: Sequence[Any] | None) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        if not group:
            continue
        for item in group:
            if not isinstance(item, Mapping):
                continue
            ref = dict(item)
            key = hashlib.sha256(repr(sorted(ref.items())).encode("utf-8")).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            merged.append(ref)
    return merged


@dataclass(frozen=True)
class ParsedDecision:
    canonical_text: str
    decision_key: str
    topic: str
    scope: str
    status: str  # adopted | rejected_option | superseded | proposed
    approval_state: str  # user_approved | auto_extracted | unconfirmed
    decided_on: str | None = None
    explicit_key: bool = False
    source_refs: list[dict[str, Any]] = field(default_factory=list)


def _extract_scope(text: str, explicit_scope: str | None = None) -> tuple[str, str]:
    if explicit_scope and str(explicit_scope).strip():
        return _clean_text(explicit_scope, limit=120), text
    match = _EXPLICIT_SCOPE_RE.search(text)
    if match:
        scope_val = _clean_text(match.group(1) or match.group(2), limit=120)
        return scope_val, text
    env_match = _ENV_SCOPE_RE.search(text)
    if env_match:
        return _clean_text(env_match.group(1), limit=120), text
    return "", text


def _extract_topic(text: str, explicit_topic: str | None = None) -> tuple[str, bool]:
    if explicit_topic and str(explicit_topic).strip():
        return _clean_text(explicit_topic, limit=120), True
    cleaned = _REJECTED_PREFIX_RE.sub("", text).strip()
    cleaned = _EXPLICIT_SCOPE_RE.sub(" ", cleaned).strip()
    if _URL_PREFIX_RE.match(cleaned):
        return "", False
    for pattern in (_BRACKET_TOPIC_RE, _COLON_TIGHT_TOPIC_RE, _COLON_TOPIC_RE):
        match = pattern.match(cleaned)
        if not match:
            continue
        candidate = _clean_text(match.group(1), limit=120)
        remainder = _clean_text(match.group(2), limit=1000)
        # Skip time-like prefixes (e.g. "12:30") or single-char noise.
        if not remainder or re.fullmatch(r"\d{1,2}", candidate) or len(_norm_token(candidate)) < 2:
            continue
        return candidate, True
    return "", False


def _detect_status(text: str, explicit_status: str | None = None) -> str:
    allowed = {"adopted", "rejected_option", "superseded", "proposed"}
    if explicit_status and str(explicit_status).strip().lower() in allowed:
        return str(explicit_status).strip().lower()
    if _REJECTED_MARKER_RE.search(text):
        return "rejected_option"
    return "adopted"


def _normalize_approval_state(value: str | None) -> str:
    allowed = {"user_approved", "auto_extracted", "unconfirmed"}
    cleaned = str(value or "").strip().lower()
    return cleaned if cleaned in allowed else "auto_extracted"


def parse_decision_entry(
    raw_text: str,
    *,
    decision_key: str | None = None,
    topic: str | None = None,
    scope: str | None = None,
    status: str | None = None,
    approval_state: str | None = None,
    decided_on: str | None = None,
    source_refs: Sequence[Mapping[str, Any]] | None = None,
) -> ParsedDecision | None:
    """Normalize a decision line into its canonical text, topic, scope and status."""

    text = str(raw_text or "").replace("\r\n", "\n").strip()
    if not text:
        return None
    text = _BULLET_PREFIX_RE.sub("", text).strip()
    extracted_date: str | None = None
    date_match = _LEADING_DATE_RE.match(text)
    if date_match:
        parsed_date = _normalize_date(date_match.group(1))
        if parsed_date:
            extracted_date = parsed_date
            text = text[date_match.end():].strip()
            text = _BULLET_PREFIX_RE.sub("", text).strip()
    canonical_text = text
    if not canonical_text:
        return None

    resolved_status = _detect_status(canonical_text, status)
    resolved_scope, _ = _extract_scope(canonical_text, scope)
    resolved_topic, has_topic = _extract_topic(canonical_text, topic)
    resolved_date = _normalize_date(decided_on) or extracted_date
    resolved_approval = _normalize_approval_state(approval_state)

    explicit_key = bool(decision_key and str(decision_key).strip())
    if explicit_key:
        norm_key = str(decision_key).strip()
    elif has_topic:
        norm_key = _norm_token(resolved_topic)
    else:
        norm_key = canonical_text

    scope_norm = _norm_token(resolved_scope)
    scoped_key = f"{scope_norm}::{norm_key}" if scope_norm else norm_key
    return ParsedDecision(
        canonical_text=canonical_text,
        decision_key=scoped_key or norm_key,
        topic=resolved_topic,
        scope=resolved_scope,
        status=resolved_status,
        approval_state=resolved_approval,
        decided_on=resolved_date,
        explicit_key=explicit_key,
        source_refs=_dedupe_source_refs(source_refs),
    )


def _node_decision_meta(node: KnowledgeNode) -> tuple[ParsedDecision | None, dict[str, Any]]:
    body_json = dict(node.body_json) if isinstance(node.body_json, dict) else {}
    raw_meta = body_json.get(DECISION_FORMAT)
    meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
    parsed = parse_decision_entry(
        str(node.title or ""),
        topic=meta.get("topic") or None,
        scope=meta.get("scope") or None,
        status=meta.get("status") or None,
        approval_state=meta.get("approval_state") or None,
        decided_on=meta.get("decided_on") or None,
        source_refs=meta.get("source_refs") if isinstance(meta.get("source_refs"), list) else None,
    )
    if parsed and meta.get("title_hash") != hashlib.sha256(parsed.canonical_text.encode("utf-8")).hexdigest():
        # Existing human text and edits made outside this writer have no
        # current automatic ownership. Do not reuse stale topic/approval data.
        return parse_decision_entry(str(node.title or "")), {}
    if parsed is not None and meta.get("decision_key"):
        parsed = replace(parsed, decision_key=str(meta["decision_key"]), explicit_key=bool(meta.get("explicit_key")))
    return parsed, meta


def _matches_decision(existing: ParsedDecision, incoming: ParsedDecision) -> bool:
    if _norm_token(existing.scope) != _norm_token(incoming.scope):
        return False
    if existing.explicit_key or incoming.explicit_key:
        return (existing.explicit_key and incoming.explicit_key
                and existing.decision_key == incoming.decision_key)
    return existing.decision_key == incoming.decision_key or existing.canonical_text == incoming.canonical_text


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _build_decision_metadata(
    parsed: ParsedDecision,
    *,
    existing_meta: Mapping[str, Any] | None = None,
    previous_history_entry: dict[str, Any] | None = None,
    rejected_option_entry: dict[str, Any] | None = None,
    pending_update_entry: dict[str, Any] | None = None,
    updated_on: str | None = None,
) -> dict[str, Any]:
    meta = dict(existing_meta or {})
    history = list(meta.get("history") or [])
    if previous_history_entry is not None:
        history.append(previous_history_entry)
    rejected_options = list(meta.get("rejected_options") or [])
    pending_updates = list(meta.get("pending_updates") or [])
    for entries, entry, key in (
        (rejected_options, rejected_option_entry, "text"),
        (pending_updates, pending_update_entry, "proposed_text"),
    ):
        if not entry:
            continue
        for index, prior in enumerate(entries):
            if (prior.get(key), prior.get("proposed_status")) == (entry[key], entry.get("proposed_status")):
                entries[index] = {**prior, "source_refs": _dedupe_source_refs(prior.get("source_refs"), entry["source_refs"])}
                break
        else:
            entries.append(entry)
    merged_refs = _dedupe_source_refs(
        meta.get("source_refs") if isinstance(meta.get("source_refs"), list) else None,
        parsed.source_refs,
    )
    result: dict[str, Any] = {
        "decision_key": parsed.decision_key,
        "title_hash": hashlib.sha256(parsed.canonical_text.encode("utf-8")).hexdigest(),
        "topic": parsed.topic,
        "scope": parsed.scope,
        "status": parsed.status,
        "approval_state": parsed.approval_state,
        "decided_on": parsed.decided_on or meta.get("decided_on"),
        "updated_on": updated_on or parsed.decided_on or meta.get("updated_on"),
        "explicit_key": bool(meta.get("explicit_key") or parsed.explicit_key),
        "source_refs": merged_refs,
        "history": history,
    }
    if rejected_options:
        result["rejected_options"] = rejected_options
    if pending_updates:
        result["pending_updates"] = pending_updates
    return result


@dataclass
class DecisionUpsertOutcome:
    action: str  # created | updated | unchanged | recorded_rejected_option | preserved_approved
    node: KnowledgeNode


async def upsert_decision_entries(
    session: Any,
    *,
    parent: KnowledgeNode,
    section_title: str = "決定事項",
    text: str,
    user_id: UUID | None,
    change_summary: str = "決定事項を更新",
    source_refs: Sequence[Mapping[str, Any]] | None = None,
    decided_on: str | None = None,
    approval_state: str = "auto_extracted",
    decision_metadata: Mapping[str, Any] | None = None,
    expected_node_id: UUID | None = None,
) -> tuple[KnowledgeNode, list[DecisionUpsertOutcome]]:
    """Upsert one or more decision lines under ``parent > section_title``.

    Each decision line is matched against existing non-archived children of the
    decision section so that updates modify the single canonical node in place
    while preserving revisions, history, scope separation, rejected options,
    provenance, and user approval authority.
    """

    graph = DocsGraphService(session)
    # ensure_child_sections serializes first creation and checks both scopes.
    sections = await graph.ensure_child_sections(
        parent=parent,
        titles=[section_title],
        user_id=user_id,
    )
    section = sections[0]

    raw_lines = [line for line in str(text or "").replace("\r\n", "\n").splitlines() if line.strip()]
    if not raw_lines:
        return section, []

    meta_hint = dict(decision_metadata or {})
    single_entry = len(raw_lines) == 1
    if expected_node_id is not None and not single_entry:
        raise ValueError("指定した決定事項の更新は1件ずつ行ってください")

    existing_children = list(
        (
            await session.execute(
                select(KnowledgeNode)
                .where(
                    KnowledgeNode.docs_library_id == section.docs_library_id,
                    KnowledgeNode.parent_id == section.id,
                    KnowledgeNode.project_id == section.project_id,
                    KnowledgeNode.system_key.is_(None),
                    KnowledgeNode.archived_at.is_(None),
                )
                .order_by(KnowledgeNode.sort_order, KnowledgeNode.created_at, KnowledgeNode.id)
                .with_for_update(nowait=True)
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
    )

    outcomes: list[DecisionUpsertOutcome] = []
    for raw_line in raw_lines:
        parsed = parse_decision_entry(
            raw_line,
            decision_key=meta_hint.get("decision_key") if single_entry else None,
            topic=meta_hint.get("topic") if single_entry else None,
            scope=meta_hint.get("scope"),
            status=meta_hint.get("status") if single_entry else None,
            approval_state=approval_state,
            decided_on=meta_hint.get("decided_on") or decided_on,
            source_refs=source_refs,
        )
        if parsed is None:
            continue

        matched_node: KnowledgeNode | None = None
        matched_parsed: ParsedDecision | None = None
        matched_meta: dict[str, Any] = {}
        for candidate in existing_children:
            if not isinstance(candidate.body_json or {}, dict) or (candidate.body_json or {}).get("format") == "doc_block":
                continue
            cand_parsed, cand_meta = _node_decision_meta(candidate)
            if cand_parsed is not None and _matches_decision(cand_parsed, parsed):
                # Legacy human text has no reliable approval metadata.
                await graph._ensure_write_access(candidate, user_id, project_id=parent.project_id)
                if not cand_meta:
                    if cand_parsed.canonical_text != parsed.canonical_text:
                        continue
                    if parsed.approval_state != "user_approved":
                        matched_node = candidate
                        break
                matched_node = candidate
                matched_parsed = cand_parsed
                matched_meta = cand_meta
                break

        if expected_node_id is not None and (matched_node is None or matched_node.id != expected_node_id):
            raise ValueError("指定した決定事項と現在の正本が一致しません")
        if matched_node is not None and matched_parsed is None:
            outcomes.append(DecisionUpsertOutcome(action="unchanged", node=matched_node))
            continue
        if matched_node is None or matched_parsed is None:
            body_json = {
                DECISION_FORMAT: _build_decision_metadata(parsed, updated_on=parsed.decided_on),
            }
            created = await graph.create_node(
                docs_library_id=section.docs_library_id,
                user_id=user_id,
                parent=section,
                project_id=section.project_id,
                title=parsed.canonical_text,
                body_json=body_json,
                source_refs=parsed.source_refs,
            )
            existing_children.append(created)
            outcomes.append(DecisionUpsertOutcome(action="created", node=created))
            continue

        # Case 1: Rejected / unadopted alternative arriving for an adopted decision.
        if matched_parsed.status == "adopted" and parsed.status == "rejected_option":
            rejected_entry = {
                "recorded_at": _now_iso(),
                "text": parsed.canonical_text,
                "decided_on": parsed.decided_on,
                "source_refs": parsed.source_refs,
            }
            body_json = dict(matched_node.body_json or {})
            body_json[DECISION_FORMAT] = _build_decision_metadata(
                matched_parsed,
                existing_meta=matched_meta,
                rejected_option_entry=rejected_entry,
                updated_on=matched_meta.get("updated_on"),
            )
            if body_json[DECISION_FORMAT] == matched_meta:
                outcomes.append(DecisionUpsertOutcome(action="unchanged", node=matched_node))
                continue
            matched_node.body_json = body_json
            matched_node.updated_by = user_id
            matched_node.updated_at = datetime.utcnow()
            note_title = (
                parsed.canonical_text
                if _REJECTED_PREFIX_RE.match(parsed.canonical_text)
                else f"未採用案: {parsed.canonical_text}"
            )
            await _ensure_child_note(
                graph=graph,
                parent=matched_node,
                user_id=user_id,
                title=note_title,
                source_refs=parsed.source_refs,
            )
            await graph.record_node_change(
                matched_node,
                user_id,
                f"{change_summary}（未採用案を保全）"[:500],
                body_json[DECISION_FORMAT]["source_refs"],
            )
            outcomes.append(DecisionUpsertOutcome(action="recorded_rejected_option", node=matched_node))
            continue

        same_content = matched_parsed.canonical_text == parsed.canonical_text
        same_status = matched_parsed.status == parsed.status
        approval_upgraded = (
            matched_parsed.approval_state != "user_approved"
            and parsed.approval_state == "user_approved"
        )

        # Case 2: Semantically identical re-submission -> idempotent provenance merge only.
        if same_content and same_status:
            prev_refs = matched_meta.get("source_refs") if isinstance(matched_meta.get("source_refs"), list) else []
            merged_refs = _dedupe_source_refs(prev_refs, parsed.source_refs)
            if approval_upgraded or len(merged_refs) != len(prev_refs) or DECISION_FORMAT not in (matched_node.body_json or {}):
                upgraded = replace(
                    matched_parsed,
                    approval_state="user_approved" if approval_upgraded else matched_parsed.approval_state,
                    decided_on=matched_parsed.decided_on or parsed.decided_on,
                    source_refs=merged_refs,
                )
                body_json = dict(matched_node.body_json or {})
                body_json[DECISION_FORMAT] = _build_decision_metadata(
                    upgraded,
                    existing_meta=matched_meta,
                    updated_on=parsed.decided_on,
                )
                matched_node.body_json = body_json
                matched_node.updated_by = user_id
                matched_node.updated_at = datetime.utcnow()
                await graph.record_node_change(
                    matched_node,
                    user_id,
                    f"{change_summary}（出典・承認状態を更新）"[:500],
                    merged_refs,
                )
            outcomes.append(DecisionUpsertOutcome(action="unchanged", node=matched_node))
            continue

        # Case 3: Protect user-approved canonical decision from silent overwrite by auto extraction.
        older = bool(parsed.decided_on and matched_parsed.decided_on
                     and parsed.decided_on < matched_parsed.decided_on)
        if (older or (matched_parsed.status == "adopted" and parsed.status != "adopted")
                or (matched_parsed.approval_state == "user_approved" and parsed.approval_state != "user_approved")):
            pending_entry = {
                "recorded_at": _now_iso(),
                "proposed_text": parsed.canonical_text,
                "proposed_status": parsed.status,
                "decided_on": parsed.decided_on,
                "change_summary": change_summary,
                "source_refs": parsed.source_refs,
            }
            body_json = dict(matched_node.body_json or {})
            body_json[DECISION_FORMAT] = _build_decision_metadata(
                matched_parsed,
                existing_meta=matched_meta,
                pending_update_entry=pending_entry,
                updated_on=matched_meta.get("updated_on"),
            )
            if body_json[DECISION_FORMAT] == matched_meta:
                outcomes.append(DecisionUpsertOutcome(action="unchanged", node=matched_node))
                continue
            matched_node.body_json = body_json
            matched_node.updated_by = user_id
            matched_node.updated_at = datetime.utcnow()
            await _ensure_child_note(
                graph=graph,
                parent=matched_node,
                user_id=user_id,
                title=f"更新候補（未承認）: {parsed.canonical_text}",
                source_refs=parsed.source_refs,
            )
            await graph.record_node_change(
                matched_node,
                user_id,
                f"{change_summary}（ユーザー承認済み正本を保護し更新候補を保全）"[:500],
                body_json[DECISION_FORMAT]["source_refs"],
            )
            outcomes.append(DecisionUpsertOutcome(action="preserved_approved", node=matched_node))
            continue

        # Case 4: Update canonical node in place and preserve prior state in history + KnowledgeRevision.
        history_entry = {
            "recorded_at": _now_iso(),
            "previous_title": matched_parsed.canonical_text,
            "previous_status": matched_parsed.status,
            "previous_approval_state": matched_parsed.approval_state,
            "previous_decided_on": matched_parsed.decided_on,
            "change_summary": change_summary,
            "source_refs": matched_parsed.source_refs,
        }
        updated_parsed = replace(
            parsed,
            decision_key=matched_parsed.decision_key,
            topic=parsed.topic or matched_parsed.topic,
            decided_on=parsed.decided_on or matched_parsed.decided_on,
            source_refs=_dedupe_source_refs(matched_parsed.source_refs, parsed.source_refs),
        )
        body_json = dict(matched_node.body_json or {})
        body_json[DECISION_FORMAT] = _build_decision_metadata(
            updated_parsed,
            existing_meta=matched_meta,
            previous_history_entry=history_entry,
            updated_on=parsed.decided_on,
        )
        matched_node.title = parsed.canonical_text
        matched_node.body_text = parsed.canonical_text
        matched_node.body_json = body_json
        matched_node.updated_by = user_id
        matched_node.updated_at = datetime.utcnow()
        await graph.record_node_change(
            matched_node,
            user_id,
            change_summary[:500],
            body_json[DECISION_FORMAT]["source_refs"],
        )
        outcomes.append(DecisionUpsertOutcome(action="updated", node=matched_node))

    await session.flush()
    return section, outcomes


async def _ensure_child_note(
    *,
    graph: DocsGraphService,
    parent: KnowledgeNode,
    user_id: UUID | None,
    title: str,
    source_refs: list[dict[str, Any]],
) -> KnowledgeNode:
    cleaned = title.strip()
    sibling = await graph.find_child_for_update(
        parent=parent, title=cleaned, user_id=user_id, normalize=True,
    )
    if sibling is not None:
        return sibling
    return await graph.create_node(
        docs_library_id=parent.docs_library_id,
        user_id=user_id,
        parent=parent,
        project_id=parent.project_id,
        title=cleaned,
        source_refs=source_refs,
    )
