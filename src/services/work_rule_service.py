"""Canonical service for conversational work rules ("仕事のルール").

Stores both active work rules and pending/settled proposals in the existing
``ContextMemory`` table (no new DB table or migration required):

- Active rules:
    ``source_type="work_rule"``, ``memory_type="instruction"``, ``status="active"``
    ``structured_data["work_rule"]`` holds canonical metadata.
- Proposals (confirmation cards):
    ``source_type="work_rule_proposal"``, ``memory_type="workflow"``
    ``ContextMemory.status`` mirrors the proposal lifecycle
    (``pending`` / ``confirmed`` / ``rejected`` / ``reverted``) so proposal rows
    never leak into generic ``status == "active"`` memory retrieval.
"""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import logging
import os
from pathlib import PurePosixPath
import re
from typing import Any, Iterable, Literal
import uuid

from sqlalchemy import asc, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.memory.models.projects import ContextMemory, Project

logger = logging.getLogger(__name__)

WORK_RULE_SOURCE_TYPE = "work_rule"
WORK_RULE_MEMORY_TYPE = "instruction"
WORK_RULE_PROPOSAL_SOURCE_TYPE = "work_rule_proposal"
WORK_RULE_PROPOSAL_MEMORY_TYPE = "workflow"

ScopeKind = Literal["global", "project", "file_type", "work_type"]
ProposalOperation = Literal["add", "update", "delete"]
ProposalStatus = Literal["pending", "confirmed", "rejected", "reverted"]

VALID_SCOPE_KINDS: frozenset[str] = frozenset({"global", "project", "file_type", "work_type"})
VALID_OPERATIONS: frozenset[str] = frozenset({"add", "update", "delete"})
VALID_PROPOSAL_STATUSES: frozenset[str] = frozenset({"pending", "confirmed", "rejected", "reverted"})

_SCOPE_LABELS_JA: dict[str, str] = {
    "global": "全体",
    "project": "プロジェクト",
    "file_type": "ファイル種別",
    "work_type": "作業種別",
}

_FILE_TYPE_ALIASES: dict[str, str] = {
    "md": "md",
    "markdown": "md",
    "マークダウン": "md",
    "pdf": "pdf",
    "csv": "csv",
    "tsv": "tsv",
    "txt": "txt",
    "text": "txt",
    "テキスト": "txt",
    "doc": "docx",
    "docx": "docx",
    "word": "docx",
    "xls": "xlsx",
    "xlsx": "xlsx",
    "excel": "xlsx",
    "エクセル": "xlsx",
    "ppt": "pptx",
    "pptx": "pptx",
    "powerpoint": "pptx",
    "json": "json",
    "yaml": "yaml",
    "yml": "yaml",
    "xml": "xml",
    "html": "html",
    "htm": "html",
    "py": "py",
    "python": "py",
    "js": "js",
    "ts": "ts",
    "png": "image",
    "jpg": "image",
    "jpeg": "image",
    "webp": "image",
    "gif": "image",
    "svg": "image",
    "image": "image",
    "画像": "image",
}

_TOPIC_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("storage_path", ("保存先", "保存場所", "出力先", "格納先", "フォルダ", "ディレクトリ", "置く", "保存する", "入れて", "に入れる")),
    ("naming", ("命名", "ファイル名", "ネーミング", "接頭辞", "接尾辞", "日付を付け", "日付入り", "プレフィックス")),
    ("format", ("フォーマット", "形式", "テンプレート", "書式", "見出し", "箇条書き", "Markdown", "マークダウン")),
    ("minutes", ("議事録", "ミーティングメモ", "会議メモ")),
    ("report", ("レポート", "報告書", "週報", "日報", "まとめ")),
    ("invoice", ("請求書", "見積書", "領収書", "納品書")),
)


class WorkRuleError(Exception):
    """Base error for work-rule operations."""


class WorkRuleValidationError(WorkRuleError):
    """Raised when input arguments are invalid."""


class WorkRuleNotFoundError(WorkRuleError):
    """Raised when a rule or proposal cannot be found."""


class WorkRuleStateError(WorkRuleError):
    """Raised when a proposal transition is invalid for its current status."""


class WorkRulePermissionError(WorkRuleError):
    """Raised when work rules are disallowed (e.g., character mode)."""


# ---------------------------------------------------------------------------
# Turn-local character-mode exclusion flag
# ---------------------------------------------------------------------------

_TURN_CHARACTER_MODE_BLOCKED: ContextVar[bool | None] = ContextVar(
    "aoitalk_turn_work_rule_character_mode_blocked", default=None
)


def set_turn_character_mode_blocked(blocked: bool | None) -> Any:
    """Explicitly mark whether the active turn is in character mode."""
    return _TURN_CHARACTER_MODE_BLOCKED.set(blocked)


def reset_turn_character_mode_blocked(token: Any) -> None:
    try:
        _TURN_CHARACTER_MODE_BLOCKED.reset(token)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Character-mode exclusion helper
# ---------------------------------------------------------------------------

def is_character_mode_blocked(
    *,
    config: Any = None,
    character_name: str | None = None,
    db_record: dict[str, Any] | None = None,
) -> bool:
    """Return True when the active persona is in character mode (rules disallowed)."""
    explicit = _TURN_CHARACTER_MODE_BLOCKED.get()
    if explicit is True:
        return True
    try:
        from src.persona_slot import current as current_persona
    except Exception:
        return False

    persona = current_persona()
    record: dict[str, Any] = dict(db_record) if isinstance(db_record, dict) else {}
    if not record and character_name:
        resolved_config = config
        if resolved_config is None:
            try:
                from src.config import Config
                resolved_config = Config()
            except Exception:
                resolved_config = None
        if resolved_config is not None:
            try:
                char_cfg = resolved_config.get_character_config(str(character_name).strip()) or {}
                if isinstance(char_cfg, dict):
                    maybe_db = char_cfg.get("_db_character")
                    if isinstance(maybe_db, dict):
                        record = maybe_db
            except Exception:
                record = {}
    try:
        return not bool(persona.custom_instructions_allowed(record))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Normalization & formatting helpers
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    # ContextMemory.created_at / updated_at are TIMESTAMP WITHOUT TIME ZONE (naive UTC).
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.isoformat()


def _parse_uuid(value: Any) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def _clean_text(value: Any, *, max_len: int = 2000) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def normalize_scope_kind(
    scope_kind: str | None,
    *,
    project_id: str | None = None,
    file_type: str | None = None,
    work_type: str | None = None,
) -> ScopeKind:
    raw = str(scope_kind or "").strip().lower()
    if raw in VALID_SCOPE_KINDS:
        return raw  # type: ignore[return-value]
    if project_id:
        return "project"
    if file_type:
        return "file_type"
    if work_type:
        return "work_type"
    return "global"


def normalize_file_type(value: str | None) -> str | None:
    cleaned = _clean_text(value, max_len=64)
    if not cleaned:
        return None
    stripped = cleaned.lstrip(".").lower()
    return _FILE_TYPE_ALIASES.get(stripped, stripped)


def normalize_storage_path(value: str | None) -> str | None:
    cleaned = _clean_text(value, max_len=500)
    if not cleaned:
        return None
    normalized = cleaned.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.strip("/")
    if not normalized or normalized == ".":
        return None
    parts = [part for part in normalized.split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise WorkRuleValidationError("保存先に '..' は指定できません。")
    return "/".join(parts) if parts else None


def build_scope_label(
    scope_kind: str,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    file_type: str | None = None,
    work_type: str | None = None,
) -> str:
    kind = str(scope_kind or "global").strip().lower()
    if kind == "project":
        target = project_name or project_id
        return f"プロジェクト: {target}" if target else "プロジェクト"
    if kind == "file_type":
        return f"ファイル種別: {file_type}" if file_type else "ファイル種別"
    if kind == "work_type":
        return f"作業種別: {work_type}" if work_type else "作業種別"
    return _SCOPE_LABELS_JA.get(kind, "全体")


def infer_dedupe_topic(
    rule_text: str,
    *,
    dedupe_topic: str | None = None,
    storage_path: str | None = None,
    naming_pattern: str | None = None,
) -> str:
    explicit = _clean_text(dedupe_topic, max_len=120)
    if explicit:
        return explicit.lower()
    if storage_path:
        return "storage_path"
    if naming_pattern:
        return "naming"
    lowered = str(rule_text or "").lower()
    for topic, keywords in _TOPIC_KEYWORDS:
        if any(kw.lower() in lowered for kw in keywords):
            return topic
    compact = re.sub(r"[\s　、。,.・/\\\-_:;!?「」『』（）()]+", "", lowered)
    return compact[:40] or "general"


def _token_set(text: str) -> set[str]:
    cleaned = re.sub(r"[\s　、。,.・/\\\-_:;!?「」『』（）()]+", " ", str(text or "").lower()).strip()
    tokens: set[str] = set()
    for part in cleaned.split():
        if len(part) >= 2:
            tokens.add(part)
        if len(part) >= 4:
            for idx in range(len(part) - 2):
                tokens.add(part[idx : idx + 3])
    return tokens


def _rules_overlap(
    candidate: dict[str, Any],
    existing: dict[str, Any],
) -> tuple[bool, str | None]:
    """Check whether a new rule proposal overlaps or conflicts with an active rule."""
    c_scope = candidate["scope_kind"]
    e_scope = existing["scope_kind"]
    c_proj = candidate.get("project_id")
    e_proj = existing.get("project_id")
    c_ft = normalize_file_type(candidate.get("file_type"))
    e_ft = normalize_file_type(existing.get("file_type"))
    c_wt = (_clean_text(candidate.get("work_type")) or "").lower() or None
    e_wt = (_clean_text(existing.get("work_type")) or "").lower() or None
    c_sp = candidate.get("storage_path")
    e_sp = existing.get("storage_path")
    c_topic = candidate.get("dedupe_topic")
    e_topic = existing.get("dedupe_topic")

    same_scope = c_scope == e_scope and (
        (c_scope == "global")
        or (c_scope == "project" and c_proj and c_proj == e_proj)
        or (c_scope == "file_type" and c_ft and c_ft == e_ft)
        or (c_scope == "work_type" and c_wt and c_wt == e_wt)
    )

    if same_scope:
        if c_sp and e_sp:
            if c_sp != e_sp:
                return True, (
                    f"既存の保存先ルール（{existing['scope_label']} → {e_sp}）と保存先が競合するため、"
                    f"差し替えます。"
                )
            return True, (
                f"既存の保存先ルール（{existing['scope_label']} → {e_sp}）と重複するため、"
                f"まとめます。"
            )
        if c_topic and e_topic and c_topic == e_topic:
            return True, (
                f"同じ適用範囲（{existing['scope_label']}）に類似テーマの既存ルールがあるため、"
                f"差し替えます。"
            )
        c_tokens = _token_set(candidate.get("rule_text", ""))
        e_tokens = _token_set(existing.get("rule_text", ""))
        if c_tokens and e_tokens:
            overlap = len(c_tokens & e_tokens) / max(1, min(len(c_tokens), len(e_tokens)))
            if overlap >= 0.45:
                return True, (
                    f"同じ適用範囲（{existing['scope_label']}）の既存ルールと内容が重なるため、"
                    f"差し替えます。"
                )

    if c_sp and e_sp:
        if c_ft and e_ft and c_ft == e_ft and c_proj == e_proj:
            return True, (
                f"ファイル種別「{c_ft}」の保存先ルール（既存: {e_sp}）と競合するため、"
                f"差し替えます。"
            )
        if c_wt and e_wt and c_wt == e_wt and c_proj == e_proj:
            return True, (
                f"作業種別「{candidate.get('work_type')}」の保存先ルール（既存: {e_sp}）と競合するため、"
                f"差し替えます。"
            )

    return False, None


def _rule_payload_from_row(row: ContextMemory) -> dict[str, Any]:
    raw = (row.structured_data or {}).get("work_rule")
    data = dict(raw) if isinstance(raw, dict) else {}
    rule_id = str(data.get("rule_id") or row.id)
    scope_kind = normalize_scope_kind(
        data.get("scope_kind"),
        project_id=data.get("project_id") or (str(row.project_id) if row.project_id else None),
        file_type=data.get("file_type"),
        work_type=data.get("work_type"),
    )
    project_id = data.get("project_id") or (str(row.project_id) if row.project_id else None)
    project_name = data.get("project_name")
    file_type = data.get("file_type")
    work_type = data.get("work_type")
    storage_path = data.get("storage_path")
    rule_text = str(data.get("rule_text") or row.content or "").strip()
    scope_label = str(
        data.get("scope_label")
        or build_scope_label(
            scope_kind,
            project_name=project_name,
            project_id=project_id,
            file_type=file_type,
            work_type=work_type,
        )
    )
    return {
        "kind": str(data.get("kind") or "work_rule"),
        "rule_id": rule_id,
        "memory_id": str(row.id),
        "rule_text": rule_text,
        "scope_kind": scope_kind,
        "scope_label": scope_label,
        "project_id": project_id,
        "project_name": project_name,
        "file_type": file_type,
        "work_type": work_type,
        "storage_path": storage_path,
        "naming_pattern": data.get("naming_pattern"),
        "dedupe_topic": data.get("dedupe_topic") or infer_dedupe_topic(
            rule_text, storage_path=storage_path, naming_pattern=data.get("naming_pattern")
        ),
        "version": int(row.version or 1),
        "status": str(row.status or "active"),
        "updated_at": _iso(row.updated_at or row.created_at),
    }


def _proposal_payload_from_row(row: ContextMemory) -> dict[str, Any]:
    raw = (row.structured_data or {}).get("work_rule_proposal")
    data = dict(raw) if isinstance(raw, dict) else {}
    proposal_id = str(data.get("proposal_id") or row.id)
    operation = str(data.get("operation") or "add")
    if operation not in VALID_OPERATIONS:
        operation = "add"
    status = str(data.get("status") or row.status or "pending")
    if status not in VALID_PROPOSAL_STATUSES:
        status = "pending"
    scope_kind = normalize_scope_kind(
        data.get("scope_kind"),
        project_id=data.get("project_id") or (str(row.project_id) if row.project_id else None),
        file_type=data.get("file_type"),
        work_type=data.get("work_type"),
    )
    project_id = data.get("project_id") or (str(row.project_id) if row.project_id else None)
    project_name = data.get("project_name")
    file_type = data.get("file_type")
    work_type = data.get("work_type")
    scope_label = str(
        data.get("scope_label")
        or build_scope_label(
            scope_kind,
            project_name=project_name,
            project_id=project_id,
            file_type=file_type,
            work_type=work_type,
        )
    )
    return {
        "proposal_id": proposal_id,
        "operation": operation,
        "status": status,
        "rule_text": str(data.get("rule_text") or row.content or "").strip(),
        "previous_rule_text": data.get("previous_rule_text"),
        "target_rule_id": data.get("target_rule_id"),
        "scope_kind": scope_kind,
        "scope_label": scope_label,
        "project_id": project_id,
        "project_name": project_name,
        "file_type": file_type,
        "work_type": work_type,
        "storage_path": data.get("storage_path"),
        "ambiguity_note": data.get("ambiguity_note"),
        "conflict_summary": data.get("conflict_summary"),
        "confirmation_text": data.get("confirmation_text"),
        "can_undo": bool(data.get("can_undo", False)),
        "applied_rule_id": data.get("applied_rule_id"),
        "updated_at": data.get("updated_at") or _iso(row.updated_at or row.created_at),
    }


def _build_confirmation_text(
    operation: str,
    *,
    scope_label: str,
    storage_path: str | None = None,
) -> str:
    details = [f"適用範囲: {scope_label}"]
    if storage_path:
        details.append(f"保存先: {storage_path}")
    detail_str = " / ".join(details)
    if operation == "update":
        return f"仕事のルールを更新しました（{detail_str}）。"
    if operation == "delete":
        return f"仕事のルールを削除しました（{detail_str}）。"
    return f"仕事のルールを保存しました（{detail_str}）。"


# ---------------------------------------------------------------------------
# Core async service operations
# ---------------------------------------------------------------------------

async def _resolve_project_name(
    session: AsyncSession,
    project_id: str | None,
    provided_name: str | None = None,
) -> str | None:
    if provided_name:
        return _clean_text(provided_name, max_len=200)
    pid = _parse_uuid(project_id)
    if pid is None:
        return None
    try:
        row = await session.get(Project, pid)
        if row is not None:
            return _clean_text(getattr(row, "name", None), max_len=200)
    except Exception:
        logger.debug("Could not resolve project name for %s", project_id, exc_info=True)
    return None


async def _load_active_rule_rows(
    session: AsyncSession,
    user_id: str,
) -> list[ContextMemory]:
    stmt = (
        select(ContextMemory)
        .where(
            ContextMemory.user_id == str(user_id),
            ContextMemory.source_type == WORK_RULE_SOURCE_TYPE,
            ContextMemory.memory_type == WORK_RULE_MEMORY_TYPE,
            ContextMemory.status == "active",
        )
        .order_by(desc(ContextMemory.updated_at), desc(ContextMemory.created_at))
    )
    rows = (await session.execute(stmt)).scalars().all()
    return list(rows)


async def _find_active_rule_row(
    session: AsyncSession,
    user_id: str,
    rule_id: str,
) -> ContextMemory | None:
    target = str(rule_id or "").strip()
    if not target:
        return None
    rows = await _load_active_rule_rows(session, user_id)
    for row in rows:
        payload = _rule_payload_from_row(row)
        if payload["rule_id"] == target or str(row.id) == target:
            return row
    return None


async def _find_proposal_row(
    session: AsyncSession,
    user_id: str,
    proposal_id: str,
) -> ContextMemory | None:
    pid = _parse_uuid(proposal_id)
    if pid is not None:
        row = await session.get(ContextMemory, pid)
        if (
            row is not None
            and str(row.user_id) == str(user_id)
            and row.source_type == WORK_RULE_PROPOSAL_SOURCE_TYPE
        ):
            return row
    stmt = select(ContextMemory).where(
        ContextMemory.user_id == str(user_id),
        ContextMemory.source_type == WORK_RULE_PROPOSAL_SOURCE_TYPE,
    )
    for row in (await session.execute(stmt)).scalars().all():
        payload = _proposal_payload_from_row(row)
        if payload["proposal_id"] == str(proposal_id).strip():
            return row
    return None


async def list_active_work_rules(
    session: AsyncSession,
    user_id: str,
    *,
    scope_kind: str | None = None,
    project_id: str | None = None,
    file_type: str | None = None,
    work_type: str | None = None,
) -> list[dict[str, Any]]:
    rows = await _load_active_rule_rows(session, user_id)
    rules = [_rule_payload_from_row(row) for row in rows]
    norm_scope = str(scope_kind or "").strip().lower() or None
    norm_proj = str(project_id or "").strip() or None
    norm_ft = normalize_file_type(file_type)
    norm_wt = (_clean_text(work_type) or "").lower() or None

    filtered: list[dict[str, Any]] = []
    for rule in rules:
        if norm_scope and rule["scope_kind"] != norm_scope:
            continue
        if norm_proj and rule.get("project_id") != norm_proj:
            continue
        if norm_ft and normalize_file_type(rule.get("file_type")) != norm_ft:
            continue
        if norm_wt and (_clean_text(rule.get("work_type")) or "").lower() != norm_wt:
            continue
        filtered.append(rule)
    return filtered


async def create_proposal(
    session: AsyncSession,
    user_id: str,
    *,
    rule_text: str | None = None,
    operation: str = "add",
    target_rule_id: str | None = None,
    scope_kind: str | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
    file_type: str | None = None,
    work_type: str | None = None,
    storage_path: str | None = None,
    naming_pattern: str | None = None,
    dedupe_topic: str | None = None,
    ambiguity_note: str | None = None,
    session_id: str | None = None,
    show_in_conversation: bool = False,
) -> dict[str, Any]:
    op = str(operation or "add").strip().lower()
    if op not in VALID_OPERATIONS:
        raise WorkRuleValidationError(f"不正な操作種別です: {operation}")

    cleaned_rule_text = _clean_text(rule_text, max_len=2000) or ""
    cleaned_target_id = _clean_text(target_rule_id, max_len=128)
    cleaned_project_id = _clean_text(project_id, max_len=128)
    cleaned_file_type = normalize_file_type(file_type)
    cleaned_work_type = _clean_text(work_type, max_len=120)
    cleaned_storage_path = normalize_storage_path(storage_path)
    cleaned_naming_pattern = _clean_text(naming_pattern, max_len=200)
    cleaned_ambiguity = _clean_text(ambiguity_note, max_len=500)

    resolved_scope = normalize_scope_kind(
        scope_kind,
        project_id=cleaned_project_id,
        file_type=cleaned_file_type,
        work_type=cleaned_work_type,
    )
    resolved_project_name = await _resolve_project_name(session, cleaned_project_id, project_name)

    previous_rule_text: str | None = None
    conflict_summary: str | None = None

    if op in ("update", "delete"):
        target_row = await _find_active_rule_row(session, user_id, cleaned_target_id or "")
        if target_row is None:
            raise WorkRuleNotFoundError("対象の仕事のルールが見つかりません。")
        existing = _rule_payload_from_row(target_row)
        cleaned_target_id = existing["rule_id"]
        previous_rule_text = existing["rule_text"]
        if op == "delete" and not cleaned_rule_text:
            cleaned_rule_text = existing["rule_text"]
        if not scope_kind:
            resolved_scope = existing["scope_kind"]  # type: ignore[assignment]
        if cleaned_project_id is None:
            cleaned_project_id = existing.get("project_id")
            resolved_project_name = existing.get("project_name")
        if cleaned_file_type is None:
            cleaned_file_type = existing.get("file_type")
        if cleaned_work_type is None:
            cleaned_work_type = existing.get("work_type")
        if cleaned_storage_path is None and op == "delete":
            cleaned_storage_path = existing.get("storage_path")
    else:
        if not cleaned_rule_text:
            raise WorkRuleValidationError("ルール文面 (rule_text) は必須です。")
        topic = infer_dedupe_topic(
            cleaned_rule_text,
            dedupe_topic=dedupe_topic,
            storage_path=cleaned_storage_path,
            naming_pattern=cleaned_naming_pattern,
        )
        candidate = {
            "rule_text": cleaned_rule_text,
            "scope_kind": resolved_scope,
            "project_id": cleaned_project_id,
            "file_type": cleaned_file_type,
            "work_type": cleaned_work_type,
            "storage_path": cleaned_storage_path,
            "dedupe_topic": topic,
        }
        active_rows = await _load_active_rule_rows(session, user_id)
        for row in active_rows:
            existing = _rule_payload_from_row(row)
            overlaps, summary = _rules_overlap(candidate, existing)
            if overlaps:
                op = "update"
                cleaned_target_id = existing["rule_id"]
                previous_rule_text = existing["rule_text"]
                conflict_summary = summary
                break

    if op != "delete" and not cleaned_rule_text:
        raise WorkRuleValidationError("ルール文面 (rule_text) は必須です。")

    scope_label = build_scope_label(
        resolved_scope,
        project_name=resolved_project_name,
        project_id=cleaned_project_id,
        file_type=cleaned_file_type,
        work_type=cleaned_work_type,
    )
    topic_final = infer_dedupe_topic(
        cleaned_rule_text,
        dedupe_topic=dedupe_topic,
        storage_path=cleaned_storage_path,
        naming_pattern=cleaned_naming_pattern,
    )

    proposal_uuid = uuid.uuid4()
    proposal_id = str(proposal_uuid)
    parsed_session_id = _parse_uuid(session_id)
    now = _utcnow()
    now_iso = _iso(now)

    proposal_data: dict[str, Any] = {
        "proposal_id": proposal_id,
        "operation": op,
        "status": "pending",
        "rule_text": cleaned_rule_text,
        "previous_rule_text": previous_rule_text,
        "target_rule_id": cleaned_target_id,
        "scope_kind": resolved_scope,
        "scope_label": scope_label,
        "project_id": cleaned_project_id,
        "project_name": resolved_project_name,
        "file_type": cleaned_file_type,
        "work_type": cleaned_work_type,
        "storage_path": cleaned_storage_path,
        "naming_pattern": cleaned_naming_pattern,
        "dedupe_topic": topic_final,
        "ambiguity_note": cleaned_ambiguity,
        "conflict_summary": conflict_summary,
        "confirmation_text": None,
        "can_undo": False,
        "applied_rule_id": None,
        "previous_memory_id": None,
        "created_memory_id": None,
        "updated_at": now_iso,
    }
    if show_in_conversation and parsed_session_id is not None:
        proposal_data["shown"] = False

    row = ContextMemory(
        id=proposal_uuid,
        user_id=str(user_id),
        project_id=_parse_uuid(cleaned_project_id),
        session_id=parsed_session_id,
        scope_type="project" if resolved_scope == "project" and _parse_uuid(cleaned_project_id) else "user",
        scope_id=cleaned_project_id if resolved_scope == "project" and cleaned_project_id else str(user_id),
        memory_type=WORK_RULE_PROPOSAL_MEMORY_TYPE,
        title=f"仕事のルール提案 ({scope_label})"[:200],
        source_type=WORK_RULE_PROPOSAL_SOURCE_TYPE,
        dedupe_key=f"work_rule_proposal:{proposal_id}",
        status="pending",
        confidence=1.0,
        importance=6,
        trust_level="user_confirmed",
        created_at=now,
        updated_at=now,
    )
    row.content = cleaned_rule_text
    row.structured_data = {"work_rule_proposal": proposal_data}
    session.add(row)
    await session.flush()

    return _proposal_payload_from_row(row)


async def get_proposal(
    session: AsyncSession,
    user_id: str,
    proposal_id: str,
) -> dict[str, Any]:
    row = await _find_proposal_row(session, user_id, proposal_id)
    if row is None:
        raise WorkRuleNotFoundError("仕事のルール提案が見つかりません。")
    return _proposal_payload_from_row(row)


async def confirm_proposal(
    session: AsyncSession,
    user_id: str,
    proposal_id: str,
    *,
    rule_text: str | None = None,
    scope_kind: str | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
    file_type: str | None = None,
    work_type: str | None = None,
    storage_path: str | None = None,
    naming_pattern: str | None = None,
) -> dict[str, Any]:
    row = await _find_proposal_row(session, user_id, proposal_id)
    if row is None:
        raise WorkRuleNotFoundError("仕事のルール提案が見つかりません。")

    data = dict((row.structured_data or {}).get("work_rule_proposal") or {})
    status = str(data.get("status") or row.status or "pending")
    if status != "pending":
        raise WorkRuleStateError(f"この提案はすでに確定または処理済みです（状態: {status}）。")

    operation = str(data.get("operation") or "add")
    final_rule_text = (
        _clean_text(rule_text, max_len=2000)
        if rule_text is not None
        else str(data.get("rule_text") or "").strip()
    )
    if operation != "delete" and not final_rule_text:
        raise WorkRuleValidationError("ルール文面 (rule_text) は空にできません。")

    final_project_id = _clean_text(project_id, max_len=128) if project_id is not None else data.get("project_id")
    final_file_type = normalize_file_type(file_type) if file_type is not None else data.get("file_type")
    final_work_type = _clean_text(work_type, max_len=120) if work_type is not None else data.get("work_type")
    final_storage_path = normalize_storage_path(storage_path) if storage_path is not None else data.get("storage_path")
    final_naming_pattern = (
        _clean_text(naming_pattern, max_len=200)
        if naming_pattern is not None
        else data.get("naming_pattern")
    )
    final_scope_kind = (
        normalize_scope_kind(
            scope_kind,
            project_id=final_project_id,
            file_type=final_file_type,
            work_type=final_work_type,
        )
        if scope_kind is not None
        else str(data.get("scope_kind") or "global")
    )
    final_project_name = await _resolve_project_name(
        session,
        final_project_id,
        project_name if project_name is not None else data.get("project_name"),
    )
    final_scope_label = build_scope_label(
        final_scope_kind,
        project_name=final_project_name,
        project_id=final_project_id,
        file_type=final_file_type,
        work_type=final_work_type,
    )
    final_topic = infer_dedupe_topic(
        final_rule_text or "",
        dedupe_topic=data.get("dedupe_topic"),
        storage_path=final_storage_path,
        naming_pattern=final_naming_pattern,
    )

    now = _utcnow()
    applied_rule: dict[str, Any] | None = None
    previous_memory_id: str | None = None
    created_memory_id: str | None = None
    applied_rule_id: str | None = None

    if operation == "add":
        new_rule_uuid = uuid.uuid4()
        applied_rule_id = str(new_rule_uuid)
        rule_struct = {
            "kind": "work_rule",
            "rule_id": applied_rule_id,
            "rule_text": final_rule_text,
            "scope_kind": final_scope_kind,
            "scope_label": final_scope_label,
            "project_id": final_project_id,
            "project_name": final_project_name,
            "file_type": final_file_type,
            "work_type": final_work_type,
            "storage_path": final_storage_path,
            "naming_pattern": final_naming_pattern,
            "dedupe_topic": final_topic,
        }
        rule_row = ContextMemory(
            id=new_rule_uuid,
            user_id=str(user_id),
            project_id=_parse_uuid(final_project_id),
            scope_type="project" if final_scope_kind == "project" and _parse_uuid(final_project_id) else "user",
            scope_id=final_project_id if final_scope_kind == "project" and final_project_id else str(user_id),
            memory_type=WORK_RULE_MEMORY_TYPE,
            title=f"仕事のルール ({final_scope_label})"[:200],
            source_type=WORK_RULE_SOURCE_TYPE,
            source_ref=f"proposal:{proposal_id}",
            dedupe_key=f"work_rule:{applied_rule_id}:v1",
            status="active",
            version=1,
            confidence=1.0,
            importance=8,
            trust_level="user_confirmed",
            created_at=now,
            updated_at=now,
        )
        rule_row.content = final_rule_text or ""
        rule_row.structured_data = {"work_rule": rule_struct}
        session.add(rule_row)
        await session.flush()
        created_memory_id = str(rule_row.id)
        applied_rule = _rule_payload_from_row(rule_row)

    elif operation == "update":
        target_id = str(data.get("target_rule_id") or "").strip()
        old_row = await _find_active_rule_row(session, user_id, target_id)
        if old_row is None:
            raise WorkRuleNotFoundError("更新対象の仕事のルールが見つかりません。")
        old_payload = _rule_payload_from_row(old_row)
        applied_rule_id = old_payload["rule_id"]
        previous_memory_id = str(old_row.id)
        old_row.status = "superseded"
        old_row.updated_at = now
        await session.flush()

        new_mem_uuid = uuid.uuid4()
        rule_struct = {
            "kind": "work_rule",
            "rule_id": applied_rule_id,
            "rule_text": final_rule_text,
            "scope_kind": final_scope_kind,
            "scope_label": final_scope_label,
            "project_id": final_project_id,
            "project_name": final_project_name,
            "file_type": final_file_type,
            "work_type": final_work_type,
            "storage_path": final_storage_path,
            "naming_pattern": final_naming_pattern,
            "dedupe_topic": final_topic,
        }
        new_row = ContextMemory(
            id=new_mem_uuid,
            user_id=str(user_id),
            project_id=_parse_uuid(final_project_id),
            scope_type="project" if final_scope_kind == "project" and _parse_uuid(final_project_id) else "user",
            scope_id=final_project_id if final_scope_kind == "project" and final_project_id else str(user_id),
            memory_type=WORK_RULE_MEMORY_TYPE,
            title=f"仕事のルール ({final_scope_label})"[:200],
            source_type=WORK_RULE_SOURCE_TYPE,
            source_ref=f"proposal:{proposal_id}",
            dedupe_key=f"work_rule:{applied_rule_id}:v{int(old_row.version or 1) + 1}",
            supersedes_id=old_row.id,
            version=int(old_row.version or 1) + 1,
            status="active",
            confidence=1.0,
            importance=8,
            trust_level="user_confirmed",
            created_at=now,
            updated_at=now,
        )
        new_row.content = final_rule_text or ""
        new_row.structured_data = {"work_rule": rule_struct}
        session.add(new_row)
        await session.flush()
        created_memory_id = str(new_row.id)
        applied_rule = _rule_payload_from_row(new_row)

    elif operation == "delete":
        target_id = str(data.get("target_rule_id") or "").strip()
        old_row = await _find_active_rule_row(session, user_id, target_id)
        if old_row is None:
            raise WorkRuleNotFoundError("削除対象の仕事のルールが見つかりません。")
        old_payload = _rule_payload_from_row(old_row)
        applied_rule_id = old_payload["rule_id"]
        previous_memory_id = str(old_row.id)
        old_row.status = "forgotten"
        old_row.updated_at = now
        await session.flush()
        applied_rule = None
    else:
        raise WorkRuleValidationError(f"不正な操作種別です: {operation}")

    confirmation_text = _build_confirmation_text(
        operation,
        scope_label=final_scope_label,
        storage_path=final_storage_path,
    )
    now_iso = _iso(now)
    data.update(
        {
            "status": "confirmed",
            "rule_text": final_rule_text or "",
            "scope_kind": final_scope_kind,
            "scope_label": final_scope_label,
            "project_id": final_project_id,
            "project_name": final_project_name,
            "file_type": final_file_type,
            "work_type": final_work_type,
            "storage_path": final_storage_path,
            "naming_pattern": final_naming_pattern,
            "dedupe_topic": final_topic,
            "confirmation_text": confirmation_text,
            "can_undo": True,
            "applied_rule_id": applied_rule_id,
            "previous_memory_id": previous_memory_id,
            "created_memory_id": created_memory_id,
            "updated_at": now_iso,
        }
    )
    row.status = "confirmed"
    row.content = final_rule_text or ""
    row.updated_at = now
    row.structured_data = {"work_rule_proposal": data}
    await session.flush()

    return {
        "proposal": _proposal_payload_from_row(row),
        "rule": applied_rule,
        "confirmation_text": confirmation_text,
    }


async def reject_proposal(
    session: AsyncSession,
    user_id: str,
    proposal_id: str,
) -> dict[str, Any]:
    row = await _find_proposal_row(session, user_id, proposal_id)
    if row is None:
        raise WorkRuleNotFoundError("仕事のルール提案が見つかりません。")

    data = dict((row.structured_data or {}).get("work_rule_proposal") or {})
    status = str(data.get("status") or row.status or "pending")
    if status != "pending":
        raise WorkRuleStateError(f"この提案はすでに処理済みです（状態: {status}）。")

    now = _utcnow()
    data.update(
        {
            "status": "rejected",
            "can_undo": False,
            "updated_at": _iso(now),
        }
    )
    row.status = "rejected"
    row.updated_at = now
    row.structured_data = {"work_rule_proposal": data}
    await session.flush()

    return {
        "proposal": _proposal_payload_from_row(row),
        "message": "ルール提案を見送りました。既存のルールは変更されていません。",
    }


async def undo_proposal(
    session: AsyncSession,
    user_id: str,
    proposal_id: str,
) -> dict[str, Any]:
    row = await _find_proposal_row(session, user_id, proposal_id)
    if row is None:
        raise WorkRuleNotFoundError("仕事のルール提案が見つかりません。")

    data = dict((row.structured_data or {}).get("work_rule_proposal") or {})
    status = str(data.get("status") or row.status or "pending")
    if status != "confirmed" or not data.get("can_undo"):
        raise WorkRuleStateError("このルール変更は取り消せません。")

    operation = str(data.get("operation") or "add")
    created_mem_id = _parse_uuid(data.get("created_memory_id"))
    previous_mem_id = _parse_uuid(data.get("previous_memory_id"))
    now = _utcnow()

    if operation == "add":
        if created_mem_id is not None:
            created_row = await session.get(ContextMemory, created_mem_id)
            if created_row is not None and str(created_row.user_id) == str(user_id):
                created_row.status = "forgotten"
                created_row.updated_at = now
                await session.flush()
    elif operation == "update":
        if created_mem_id is not None:
            created_row = await session.get(ContextMemory, created_mem_id)
            if created_row is not None and str(created_row.user_id) == str(user_id):
                created_row.status = "forgotten"
                created_row.updated_at = now
                await session.flush()
        if previous_mem_id is not None:
            prev_row = await session.get(ContextMemory, previous_mem_id)
            if prev_row is not None and str(prev_row.user_id) == str(user_id):
                prev_row.status = "active"
                prev_row.updated_at = now
                await session.flush()
    elif operation == "delete":
        if previous_mem_id is not None:
            prev_row = await session.get(ContextMemory, previous_mem_id)
            if prev_row is not None and str(prev_row.user_id) == str(user_id):
                prev_row.status = "active"
                prev_row.updated_at = now
                await session.flush()

    data.update(
        {
            "status": "reverted",
            "can_undo": False,
            "updated_at": _iso(now),
        }
    )
    row.status = "reverted"
    row.updated_at = now
    row.structured_data = {"work_rule_proposal": data}
    await session.flush()

    return {
        "proposal": _proposal_payload_from_row(row),
        "message": "直前の仕事のルール変更を元に戻しました。",
    }


async def undo_last_work_rule(
    session: AsyncSession,
    user_id: str,
) -> dict[str, Any]:
    stmt = (
        select(ContextMemory)
        .where(
            ContextMemory.user_id == str(user_id),
            ContextMemory.source_type == WORK_RULE_PROPOSAL_SOURCE_TYPE,
            ContextMemory.status == "confirmed",
        )
        .order_by(desc(ContextMemory.updated_at), desc(ContextMemory.created_at))
    )
    rows = (await session.execute(stmt)).scalars().all()
    for row in rows:
        payload = _proposal_payload_from_row(row)
        if payload.get("can_undo"):
            return await undo_proposal(session, user_id, payload["proposal_id"])
    raise WorkRuleNotFoundError("取り消せる確定済みの仕事のルール変更はありません。")


async def take_unshown_work_rule_proposals(
    user_id: str | None,
    session_id: str | None,
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """Read unshown work-rule cards for a user/conversation oldest-first and mark them shown."""
    uid = str(user_id or "").strip()
    sid = _parse_uuid(session_id)
    if not uid or sid is None:
        return []

    async def _collect(db_session: AsyncSession) -> list[dict[str, Any]]:
        stmt = (
            select(ContextMemory)
            .where(
                ContextMemory.user_id == uid,
                ContextMemory.session_id == sid,
                ContextMemory.source_type == WORK_RULE_PROPOSAL_SOURCE_TYPE,
            )
            .order_by(asc(ContextMemory.created_at), asc(ContextMemory.id))
        )
        rows = (await db_session.execute(stmt)).scalars().all()
        collected: list[dict[str, Any]] = []
        for row in rows:
            structured = row.structured_data or {}
            raw = structured.get("work_rule_proposal")
            if not isinstance(raw, dict) or raw.get("shown") is not False:
                continue
            updated_data = dict(raw)
            updated_data["shown"] = True
            row.structured_data = {**structured, "work_rule_proposal": updated_data}
            collected.append(_proposal_payload_from_row(row))
        return collected

    if session is not None:
        items = await _collect(session)
        if items:
            await session.flush()
        return items

    from src.memory.database import get_database_manager

    db = get_database_manager()
    if not db.is_initialized:
        return []
    async with await db.get_session() as db_session:
        items = await _collect(db_session)
        if items:
            await db_session.commit()
        return items


async def enrich_work_rule_proposals(
    session: AsyncSession,
    user_id: str,
    proposals: Iterable[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    items = [dict(item) for item in (proposals or ()) if isinstance(item, dict)]
    if not items:
        return []
    proposal_uuids = {
        pid
        for item in items
        if (pid := _parse_uuid(item.get("proposal_id"))) is not None
    }
    by_id: dict[str, dict[str, Any]] = {}
    if proposal_uuids:
        stmt = select(ContextMemory).where(
            ContextMemory.id.in_(proposal_uuids),
            ContextMemory.user_id == str(user_id),
            ContextMemory.source_type == WORK_RULE_PROPOSAL_SOURCE_TYPE,
        )
        for row in (await session.execute(stmt)).scalars().all():
            payload = _proposal_payload_from_row(row)
            by_id[payload["proposal_id"]] = payload
    enriched: list[dict[str, Any]] = []
    for item in items:
        pid = str(item.get("proposal_id") or "")
        if pid in by_id:
            enriched.append(by_id[pid])
        else:
            enriched.append(item)
    return enriched


# ---------------------------------------------------------------------------
# Prompt formatting & loading
# ---------------------------------------------------------------------------

WORK_RULE_BEHAVIOR_GUIDANCE = """【仕事のルールの扱い方】
- 今後も続けて守ってほしいルール（保存先・命名規則・出力形式・進め方など）を本人が言ったら、確認を求めずに `propose_work_rule` でその場で保存してください。今回限りの指示は保存しません。
- 適用範囲や保存先にあいまいな所がある時は、一番ありそうな方で保存し、迷った点を `ambiguity_note` に短く書いてください。
- 変更・削除も同じ `propose_work_rule` を使います（`operation="update"` / `"delete"` は先に `list_work_rules` で対象IDを調べて指定）。既存ルールと重なる新規保存は自動で更新になります。
- 保存した・変えた・消したと言えるのは、この返事の中で `propose_work_rule` が `success: true` を返した時だけです。道具が無い・失敗した・呼んでいない時は「まだ保存できていない」と正直に伝えてください。
- 確定済み・元に戻すカードはプログラムが返事の下に出します。返事の本文でカード風の表示やボタンを真似て書かないでください。
- 一覧の確認は `list_work_rules`、直前の保存・変更・削除の取り消しは `undo_last_work_rule` を使います。"""


def format_active_work_rules_prompt(
    rules: Iterable[dict[str, Any]],
    *,
    project_id: str | None = None,
    include_guidance: bool = True,
) -> str:
    """Format active work rules + operational guidance for LLM system prompt injection."""
    norm_proj = str(project_id or "").strip() or None
    applicable: list[dict[str, Any]] = []
    for rule in rules or ():
        if not isinstance(rule, dict):
            continue
        if rule.get("scope_kind") == "project" and (not norm_proj or rule.get("project_id") != norm_proj):
            continue
        applicable.append(rule)

    sections: list[str] = []
    if applicable:
        lines = ["【有効な仕事のルール（確定済み）】"]
        for rule in applicable:
            scope_label = rule.get("scope_label") or build_scope_label(
                str(rule.get("scope_kind") or "global"),
                project_name=rule.get("project_name"),
                project_id=rule.get("project_id"),
                file_type=rule.get("file_type"),
                work_type=rule.get("work_type"),
            )
            storage_suffix = f"（保存先: {rule['storage_path']}）" if rule.get("storage_path") else ""
            lines.append(f"- [{scope_label}] {rule.get('rule_text', '')}{storage_suffix}")
        sections.append("\n".join(lines))

    if include_guidance:
        sections.append(WORK_RULE_BEHAVIOR_GUIDANCE)

    return "\n\n".join(part for part in sections if part).strip()


async def load_active_work_rules_prompt_async(
    user_id: str,
    *,
    project_id: str | None = None,
    include_guidance: bool = True,
) -> str:
    if not str(user_id or "").strip():
        return format_active_work_rules_prompt([], project_id=project_id, include_guidance=include_guidance)
    try:
        from src.memory.database import get_database_manager

        db = get_database_manager()
        if not db.is_initialized:
            return format_active_work_rules_prompt([], project_id=project_id, include_guidance=include_guidance)
        async with await db.get_session() as session:
            rules = await list_active_work_rules(session, str(user_id))
        return format_active_work_rules_prompt(rules, project_id=project_id, include_guidance=include_guidance)
    except Exception:
        logger.debug("Failed to load active work rules for prompt", exc_info=True)
        return format_active_work_rules_prompt([], project_id=project_id, include_guidance=include_guidance)


def _list_active_work_rules_sync(user_id: str) -> list[dict[str, Any]]:
    """Synchronous DB query for active work rules (safe inside a running asyncio event loop)."""
    uid = str(user_id or "").strip()
    if not uid:
        return []
    session = None
    try:
        from src.memory.database import get_database_manager

        db = get_database_manager()
        session = db.get_sync_session()
        stmt = (
            select(ContextMemory)
            .where(
                ContextMemory.user_id == uid,
                ContextMemory.source_type == WORK_RULE_SOURCE_TYPE,
                ContextMemory.memory_type == WORK_RULE_MEMORY_TYPE,
                ContextMemory.status == "active",
            )
            .order_by(desc(ContextMemory.updated_at), desc(ContextMemory.created_at))
        )
        rows = session.execute(stmt).scalars().all()
        return [_rule_payload_from_row(r) for r in rows]
    except Exception:
        logger.debug("Sync active work-rule query failed", exc_info=True)
        return []
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


def load_active_work_rules_prompt_sync(
    user_id: str,
    *,
    project_id: str | None = None,
    include_guidance: bool = True,
) -> str:
    """Synchronous helper for prompt builders (works both inside and outside an asyncio loop)."""
    if not str(user_id or "").strip():
        return format_active_work_rules_prompt([], project_id=project_id, include_guidance=include_guidance)
    rules = _list_active_work_rules_sync(str(user_id))
    return format_active_work_rules_prompt(rules, project_id=project_id, include_guidance=include_guidance)


# ---------------------------------------------------------------------------
# Storage path resolution for file creation / upload tools
# ---------------------------------------------------------------------------

def _is_unscoped_destination(path: str | None, *, has_separate_filename: bool) -> bool:
    raw = str(path or "").strip().replace("\\", "/")
    if has_separate_filename:
        return raw in ("", ".", "/", "./")
    if not raw:
        return False
    if raw.startswith("/") or re.match(r"^[A-Za-z]:/", raw):
        return False
    trimmed = raw[2:] if raw.startswith("./") else raw
    return "/" not in trimmed


def resolve_work_rule_storage_path(
    rules: Iterable[dict[str, Any]],
    *,
    filename: str | None = None,
    path: str | None = None,
    project_id: str | None = None,
    work_type: str | None = None,
) -> dict[str, Any] | None:
    """Resolve destination folder/path from active storage-path work rules.

    Applies ONLY when the caller did not specify an explicit directory (i.e.,
    root/empty folder for ``upload_workspace_file`` or bare filename for
    ``create_file``). Returns ``{"resolved_path", "storage_path", "applied_rule"}``
    or ``None`` if no rule applies.
    """
    has_separate_filename = bool(filename and str(filename).strip())
    if not _is_unscoped_destination(path, has_separate_filename=has_separate_filename):
        return None

    target_name = str(filename or path or "").strip().replace("\\", "/")
    if target_name.startswith("./"):
        target_name = target_name[2:]
    base_name = PurePosixPath(target_name).name if target_name else ""
    if not base_name:
        return None

    _, ext = os.path.splitext(base_name)
    detected_ft = normalize_file_type(ext) if ext else None
    norm_proj = str(project_id or "").strip() or None
    norm_wt = (_clean_text(work_type) or "").lower() or None
    lower_name = base_name.lower()

    best_score = -1
    best_rule: dict[str, Any] | None = None

    for rule in rules or ():
        if not isinstance(rule, dict):
            continue
        sp = normalize_storage_path(rule.get("storage_path"))
        if not sp:
            continue
        sk = str(rule.get("scope_kind") or "global")
        r_proj = str(rule.get("project_id") or "").strip() or None
        r_ft = normalize_file_type(rule.get("file_type"))
        r_wt = (_clean_text(rule.get("work_type")) or "").lower() or None

        if sk == "project":
            if not norm_proj or r_proj != norm_proj:
                continue
            score = 30
            if r_ft and detected_ft and r_ft == detected_ft:
                score += 15
            elif r_ft and detected_ft and r_ft != detected_ft:
                continue
            if r_wt and ((norm_wt and r_wt == norm_wt) or r_wt in lower_name):
                score += 10
        elif sk == "file_type":
            if not r_ft or not detected_ft or r_ft != detected_ft:
                continue
            if r_proj and r_proj != norm_proj:
                continue
            score = 25 + (10 if r_proj and r_proj == norm_proj else 0)
        elif sk == "work_type":
            if not r_wt:
                continue
            if not ((norm_wt and r_wt == norm_wt) or r_wt in lower_name):
                continue
            if r_proj and r_proj != norm_proj:
                continue
            score = 20 + (10 if r_proj and r_proj == norm_proj else 0)
        else:
            if r_ft and detected_ft and r_ft != detected_ft:
                continue
            score = 10

        if score > best_score:
            best_score = score
            best_rule = {**rule, "storage_path": sp}

    if best_rule is None:
        return None

    sp = best_rule["storage_path"]
    resolved_path = sp if has_separate_filename else f"{sp}/{base_name}"
    return {
        "resolved_path": resolved_path,
        "storage_path": sp,
        "applied_rule": best_rule,
    }


async def resolve_work_rule_storage_path_for_user(
    user_id: str | None,
    *,
    filename: str | None = None,
    path: str | None = None,
    project_id: str | None = None,
    work_type: str | None = None,
) -> dict[str, Any] | None:
    """Load active work rules from DB and resolve storage path for a user."""
    uid = str(user_id or "").strip()
    if not uid:
        return None
    has_separate_filename = bool(filename and str(filename).strip())
    if not _is_unscoped_destination(path, has_separate_filename=has_separate_filename):
        return None
    try:
        from src.memory.database import get_database_manager

        db = get_database_manager()
        if not db.is_initialized:
            return None
        async with await db.get_session() as session:
            rules = await list_active_work_rules(session, uid)
        return resolve_work_rule_storage_path(
            rules,
            filename=filename,
            path=path,
            project_id=project_id,
            work_type=work_type,
        )
    except Exception:
        logger.debug("Failed to resolve work-rule storage path", exc_info=True)
        return None


def resolve_work_rule_storage_path_for_turn_sync(
    *,
    filename: str | None = None,
    path: str | None = None,
    work_type: str | None = None,
) -> dict[str, Any] | None:
    """Synchronous turn-aware storage-path resolution for file tools."""
    has_separate_filename = bool(filename and str(filename).strip())
    if not _is_unscoped_destination(path, has_separate_filename=has_separate_filename):
        return None
    try:
        from src.services.project_context import get_runtime_project_context
        from src.services.turn_context import get_turn_context

        turn = get_turn_context()
        user_id = str(getattr(turn, "user_id", None) or "").strip()
        if not user_id:
            return None
        if is_character_mode_blocked(character_name=getattr(turn, "character_name", None)):
            return None
        project_id = str(
            getattr(turn, "project_id", None)
            or (get_runtime_project_context() or {}).get("id")
            or ""
        ).strip() or None
    except Exception:
        return None

    rules = _list_active_work_rules_sync(user_id)
    return resolve_work_rule_storage_path(
        rules,
        filename=filename,
        path=path,
        project_id=project_id,
        work_type=work_type,
    )
