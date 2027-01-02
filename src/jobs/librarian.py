"""司書（``ops-librarian``）: 会話からの永続メモリ抽出と、仕事成果の Docs 化を一本化して担う。

司書は道具を持たず、入力（直近の会話、または終わったカードの成果と既存のメモリ・Docs 候補）を読んで
記憶と資料の候補を行ごとに返す。書き込みは必ずこのモジュールが検証した上で ``ScopedMemoryService`` と
``DocsGraphService`` 経由で行う。

"""
from __future__ import annotations

import hashlib
import inspect
import json
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy import func, or_, select

from src.llm.text_records import bounded_lines, log_dropped, split_columns
from src.memory.models.kanban import KanbanCard

from .task_records import append_progress, clip

logger = logging.getLogger(__name__)

LIBRARIAN_SLUG = "ops-librarian"
LIBRARIAN_DISPLAY_NAME = "司書"
SOURCE = "librarian"
DOCS_WRITE = "docs_write"
MEMORY_WRITE = "memory_write"
#: Cards whose result already has a home of its own.
_OWN_RECORDS = frozenset({"character", "rig", "cli_session"})
DOC_KINDS: Mapping[str, str] = {
    "decision": "決定",
    "procedure": "手順",
    "spec": "仕様",
    "research": "調査の結論",
}

DEFAULT_IDLE_SECONDS = 5 * 60

_ALLOWED_MEMORY_TYPES = frozenset({
    "fact",
    "preference",
    "constraint",
    "workflow",
    "relationship",
    "instruction",
    "project",
    "experience",
})
# A single-session inference stays below the always-on guidance importance (8)
# until a direct statement or another session backs it.
_INFERRED_IMPORTANCE_MAX = 7
# The librarian may retire only what an extractor wrote, never a manual, pinned
# or corrected memory.
_FORGETTABLE_SOURCE_PREFIXES = ("librarian", "dreaming", "history_consolidation")
_MEMORY_TYPE_ALIASES: Mapping[str, str] = {
    "hobby": "preference",
    "interest": "preference",
    "interests": "preference",
    "activity": "preference",
    "personal_activity": "preference",
    "personal-activity": "preference",
}

_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class LibrarianSourceTurn:
    """A paired user turn and optional assistant context for librarian memory extraction."""

    session_id: str
    user_message_id: str
    user_text: str
    user_created_at: datetime | None = None
    user_updated_at: datetime | None = None
    project_id: str | None = None
    assistant_message_id: str | None = None
    assistant_text: str = ""
    privacy_mode: str = "direct"
    privacy_context: Mapping[str, Any] | None = None


def _uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _text(value: Any) -> str:
    return str(value or "").strip()


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat()
    text = _text(value)
    return text or None


def _normalize_space(value: str) -> str:
    return _SPACE_RE.sub(" ", value.strip())


def _normalize_key(value: str) -> str:
    lowered = value.casefold()
    lowered = re.sub(r"\bthe\s+user\b|\buser\b|ユーザー|依頼者", "", lowered)
    return re.sub(r"[^0-9a-zぁ-んァ-ン一-龥]+", "", lowered)


def _stable_digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _strongest_privacy_mode(*values: Any) -> str:
    rank = {"direct": 0, "protected": 1, "local_only": 2}
    selected = "direct"
    for value in values:
        if isinstance(value, Mapping):
            policy = value.get("external_model_privacy")
            value = value.get("privacy_mode") or (
                policy.get("mode") if isinstance(policy, Mapping) else None
            )
        mode = _text(value).lower()
        if mode in rank and rank[mode] > rank[selected]:
            selected = mode
    return selected


async def librarian_agent(session: Any, owner_user_id: Any) -> tuple[Any, Any] | None:
    """The active librarian Agent owned by ``owner_user_id`` and its latest revision, if it exists."""
    from src.memory.models import AgentRevision
    from src.services.operations_purpose_teams import owned_team_agents

    owner_text = _text(owner_user_id)
    if not owner_text:
        return None
    try:
        owner_uuid = _uuid(owner_text)
    except (TypeError, ValueError):
        return None

    agent = (await owned_team_agents(session, owner_uuid, (LIBRARIAN_SLUG,))).get(LIBRARIAN_SLUG)
    if agent is None:
        return None
    revision = (await session.execute(
        select(AgentRevision).where(AgentRevision.agent_id == agent.id)
        .order_by(AgentRevision.version.desc()).limit(1)
    )).scalar_one_or_none()
    return (agent, revision) if revision is not None else None


# ---------------------------------------------------------------------------------------------- prompt & parsing

DOC_INSTRUCTIONS = """司書として、長く残す決定・手順・仕様・調査の結論を1件ずつ書きます。なければ「記録: なし」。
記録: decision / procedure / spec / research のいずれか | ノードの題名 | 本文の 1 行
本文: 続きがあれば1行ずつ
更新先: 同じ題材が docs_candidates にあれば node_id
決定は「主題: 結論」で書き、失敗時は確認できた原因・手順と未達の条件を区別します。
"""

LIBRARIAN_INSTRUCTIONS = DOC_INSTRUCTIONS + """
会話から繰り返し参照する事実・嗜好・関係・制約や体験も記録します。主語の省略があっても保存先、作者別やジャンル別の整理、機器やパスは正確に。運用指示は個人情報にせず、勝手に指示やSkillを新設しない。
テスト入力・例文・引用・架空の役柄の発言は、本人の事実や嗜好として記憶しません。
記憶: user または project | 種類 | 重要度1〜10 | 確信度0〜1 | 短い見出し | 単独で意味が通る簡潔な日本語の記憶内容
根拠: direct_user_statement（明言）または inferred（推定） | 本人の発言の逐語引用
種類は user なら fact, preference, relationship, constraint, experience。案件の恒久情報は project にし、workflow, instruction, project も使えます。
よく使う事実は重要度7〜8、軽く触れた体験も3〜5で拾います。必要な行を記憶の後に添えます。
体験: 場所や対象 | 年月日 | 同行者 | 感想
識別: 対象の安定したキー
訂正: 更新する既存記憶のID（target_memory_id）
本人の訂正で無効になり置き換える内容もない場合は「忘却: user または project | 既存記憶のID | 理由」。
"""
DOC_FIELDS = ("記録", "本文", "更新先")
MEMORY_FIELDS = ("記憶", "根拠", "体験", "識別", "訂正", "忘却")


def from_records(records: Sequence[tuple[str, str]], info: Mapping[str, Any], owner: Any) -> dict[str, Any]:
    docs, memories = [], []
    doc = memory = None
    empty = False
    dropped = 0
    for key, value in records:
        if key == "記録":
            memory = doc = None
            if value.strip("「」。 ") == "なし":
                empty = True
                continue
            kind, title, line = split_columns(value, 3)
            doc = {"kind": kind, "title": title, "lines": [line] if line else []}
            docs.append(doc)
        elif key == "記憶":
            doc = None
            scope, kind, importance, confidence, title, content = split_columns(value, 6)
            memory = {"scope": scope, "memory_type": kind, "importance": importance, "confidence": confidence,
                      "title": title, "content": content, "evidence": []}
            memories.append(memory)
        elif key == "忘却":
            doc = memory = None
            scope, target, reason = split_columns(value, 3)
            memories.append({"action": "forget_candidate", "scope": scope, "target_memory_id": target, "content": reason})
        elif doc and key == "本文":
            doc["lines"].append(value)
        elif doc and key == "更新先":
            doc["update_node_id"] = value
        elif memory and key == "根拠":
            kind, quote = split_columns(value, 2)
            memory["evidence_kind"] = kind if quote else "inferred"
            memory["evidence"].append({"quote": quote or kind})
        elif memory and key == "体験":
            memory["experience"] = dict(zip(("place", "when", "with_whom", "impression"), split_columns(value, 4)))
        elif memory and key == "識別":
            memory["semantic_key"] = value
        elif memory and key == "訂正":
            memory.update(action="update", target_memory_id=value)
        elif key in DOC_FIELDS or key in MEMORY_FIELDS:
            dropped += 1

    allowed = set(info.get("docs_candidate_ids", ()))
    valid_docs = [item for item in docs if item["kind"] in DOC_KINDS
                  and (not item.get("update_node_id") or item["update_node_id"] in allowed)
                  and not _is_audit_or_low_value_doc_entry(item["title"], item["lines"])]
    # Keep the accepted source rows to recheck them against the live memories before writing.
    candidates = []
    valid = validate_memories(memories, source_turns=info.get("source_turns", ()), accepted_sources=candidates,
                              existing_memories=info.get("existing_memories", ()), user_id=str(owner),
                              project_id=info.get("project_id"), trigger=info["trigger"])
    log_dropped(SOURCE, dropped + len(docs) - len(valid_docs) + len(memories) - len(valid))
    return {"docs": valid_docs, "memories": candidates} if empty or valid_docs or valid else {}


def _lines(value: Any) -> list[str]:
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, Sequence):
        return [" ".join(str(item).split()) for item in value if str(item or "").strip()]
    return []


_AUDIT_DOC_TITLE_RE = re.compile(r"^\s*実行監査(?:\s|$|[:：\-–—]|の改善提案)")
_AUDIT_BOILERPLATE_MARKERS = (
    "試行区間にはモデル応答待ちやツール実行を含む。",
    "内部推論、開始・終了を観測できない稼働、および Gateway と AoiTalk の Job の対応は unknown。",
    "実行者の承認設定が試行に伝播しているか照合し、自動承認を設定した所有者の許可済み操作を再試験する。",
    "経路選択、依存工程、事前制約の判定を調べ、試行作成前の原因コードを記録する。",
    "試行の応答と工程の受入判定を分け、失敗した条件に対応する経路を選ぶ。",
    "記録されたファイルと最終結果の参照を突合し、集約から欠落した理由を特定する。",
    "成功状態と受入条件を照合し、残件または検証不足を Task に戻す。",
    "Docs とメモリの適用を分け、再試行・読み戻しを確認する。",
    "リースと独立に進捗証拠を確認し、外部応答待ちと観測不足の区間を計測する。",
)
_AUDIT_LOG_LINE_RE = re.compile(
    r"^(?:対象期間\s+\d{4}-\d{2}-\d{2}|対象\s*Job\s+\d+\s*件|終了時刻を確認できた試行の区間は|"
    r"Job\s+[0-9a-f-]{8,36}\s*/|失敗分類\s+\S+\s+\d+\s*件|前回の集計（|試行詳細は先頭\s+\d+\s*件を表示|"
    r"保存済み承認ログからタイムアウト|Gateway の(?:永続状態|記録)\s+\d+\s*件)"
)


# ``LIBRARIAN_INSTRUCTIONS`` の出力例そのもの。小さなモデルが例文を埋めずにそのまま返すと
# 「ノードの題名 / 本文の 1 行」のような無内容のノードや記憶が量産されるため、保存しない。
# 値は上のプロンプトの例と同一でなければならない（試験で照合する）。
PROMPT_EXAMPLE_DOC_TITLE = "ノードの題名"
PROMPT_EXAMPLE_DOC_LINE = "本文の 1 行"
PROMPT_EXAMPLE_MEMORY_TITLE = "短い見出し"
PROMPT_EXAMPLE_MEMORY_CONTENT = "単独で意味が通る簡潔な日本語の記憶内容"


def _example_key(value: Any) -> str:
    """空白・記号・全半角の差を除いた、例文照合用の比較キー。"""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


_EXAMPLE_DOC_TITLE_KEY = _example_key(PROMPT_EXAMPLE_DOC_TITLE)
_EXAMPLE_DOC_LINE_KEY = _example_key(PROMPT_EXAMPLE_DOC_LINE)
_EXAMPLE_MEMORY_TITLE_KEY = _example_key(PROMPT_EXAMPLE_MEMORY_TITLE)
_EXAMPLE_MEMORY_CONTENT_KEY = _example_key(PROMPT_EXAMPLE_MEMORY_CONTENT)


def is_prompt_example_memory(title: Any, content: Any) -> bool:
    """プロンプトの記憶出力例（見出し・本文）をそのまま返した候補か。"""
    return (
        _example_key(title) == _EXAMPLE_MEMORY_TITLE_KEY
        or _example_key(content) == _EXAMPLE_MEMORY_CONTENT_KEY
    )


def _filter_non_audit_doc_lines(lines: Sequence[str]) -> list[str]:
    """Drop audit boilerplate / raw run-status lines while keeping durable knowledge."""
    kept: list[str] = []
    for raw in lines:
        line = _text(raw)
        if not line:
            continue
        if any(marker in line for marker in _AUDIT_BOILERPLATE_MARKERS):
            continue
        if _AUDIT_LOG_LINE_RE.match(line):
            continue
        if _example_key(line) == _EXAMPLE_DOC_LINE_KEY:
            continue
        kept.append(line)
    return kept


def _is_audit_or_low_value_doc_entry(title: str, lines: Sequence[str]) -> bool:
    cleaned_title = _text(title)
    if not cleaned_title or _AUDIT_DOC_TITLE_RE.match(cleaned_title):
        return True
    if _example_key(cleaned_title) == _EXAMPLE_DOC_TITLE_KEY:
        return True
    if not re.sub(r"[\W_]+", "", cleaned_title):
        return True
    meaningful_lines = _filter_non_audit_doc_lines(lines)
    return not meaningful_lines


def _outline_text(lines: Sequence[str]) -> str:
    """Docs outline lines; ``#`` and ``::`` would become tags and fields there."""
    return "\n".join(line.replace("#", "＃").replace("::", "：：") for line in lines)


# ---------------------------------------------------------------------------------------------- deterministic gate

def _normalize_memory_type(value: Any) -> str | None:
    raw = _text(value or "fact").lower().replace(" ", "_")
    normalized = _MEMORY_TYPE_ALIASES.get(raw, raw)
    return normalized if normalized in _ALLOWED_MEMORY_TYPES else None


def _normalize_importance(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (numeric == numeric and abs(numeric) != float("inf")):
        return None
    if 0.0 < numeric < 1.0:
        numeric *= 10.0
    rounded = round(numeric)
    if abs(numeric - rounded) > 1e-6:
        return None
    result = int(rounded)
    return result if 1 <= result <= 10 else None


def _experience_fields(value: Any) -> dict[str, str]:
    """Structured fields of a lightly mentioned experience (place, when, with whom, impression)."""
    if not isinstance(value, Mapping):
        return {}
    fields: dict[str, str] = {}
    for key in ("place", "when", "with_whom", "impression"):
        text_value = _text(value.get(key))[:200]
        if text_value:
            fields[key] = text_value
    return fields


def _merge_evidence_refs(*groups: Any) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        if not isinstance(group, Iterable) or isinstance(group, (str, bytes, Mapping)):
            continue
        for raw in group:
            if not isinstance(raw, Mapping):
                continue
            ref = dict(raw)
            sid = _text(ref.get("session_id"))
            mid = _text(ref.get("message_id", ref.get("user_message_id")))
            key = f"conversation:{sid}:{mid}" if mid else _stable_digest(ref)
            if key in seen:
                continue
            seen.add(key)
            merged.append(ref)
    return merged


def validate_memories(
    raw_items: Sequence[Any],
    *,
    source_turns: Sequence[LibrarianSourceTurn] = (),
    existing_memories: Sequence[Mapping[str, Any]] = (),
    user_id: str,
    project_id: str | None = None,
    trigger: str = "conversation",
    accepted_sources: list[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Deterministic validation gate for librarian memory candidates.

    Enforces:
    - Verbatim quote matching against ``role == "user"`` turns for conversation batches
    - Secret / sensitive PII / transient expression rejection
    - Strict ``scope="project"`` boundary (only allowed when ``project_id`` is fixed)
    - User memories are personal reference facts/preferences, not operational rules.
    - Every accepted item is active at once; nothing waits for approval.  For
      user scope a direct user statement with verified verbatim evidence, or
      >= 2 distinct sessions, is ``verified``; a single-session inference is
      ``inferred`` and capped below the always-on importance.
    """
    existing_by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    existing_by_norm: dict[tuple[str, str], Mapping[str, Any]] = {}
    existing_by_id: dict[str, Mapping[str, Any]] = {}
    for mem in existing_memories:
        if not isinstance(mem, Mapping):
            continue
        mem_scope = _text(mem.get("scope_type"))
        if mem_scope not in {"user", "project"}:
            continue
        mid = _text(mem.get("id"))
        key = _text(mem.get("dedupe_key"))
        norm = _normalize_key(_text(mem.get("content")))
        if mid:
            existing_by_id[mid] = mem
        if key:
            existing_by_key[(mem_scope, key)] = mem
        if norm:
            existing_by_norm[(mem_scope, norm)] = mem

    turns_by_pair = {
        (turn.session_id, turn.user_message_id): turn
        for turn in source_turns
        if turn.user_text
    }
    accepted: list[dict[str, Any]] = []
    seen_dedupe: set[tuple[str, str]] = set()

    for item in raw_items or ():
        if not isinstance(item, Mapping):
            continue
        action = _text(item.get("action") or "upsert").lower()
        if action not in {"upsert", "update", "forget_candidate"}:
            continue

        scope = _text(item.get("scope") or "user").lower()
        if scope not in {"user", "project"}:
            continue
        if scope == "project" and not _text(project_id):
            continue

        target_memory_id = _text(item.get("target_memory_id")) or None
        target = existing_by_id.get(target_memory_id) if target_memory_id else None
        if target_memory_id and (target is None or _text(target.get("scope_type")) != scope):
            continue
        if action == "update" and target is None:
            continue
        if scope == "user" and trigger == "card_outcome":
            continue
        if action == "forget_candidate":
            if target is None:
                continue
            if accepted_sources is not None:
                accepted_sources.append(item)
            accepted.append({
                "action": "forget_candidate",
                "scope": scope,
                "target_memory_id": target_memory_id,
                "reason": clip(item.get("content") or item.get("title") or "忘却候補", 300),
            })
            continue

        # Paths can contain significant repeated spaces; do not rewrite their text.
        content = _text(item.get("content"))
        title = _text(item.get("title"))[:200] or None
        if is_prompt_example_memory(title, content):
            continue
        memory_type = _normalize_memory_type(item.get("memory_type") or ("project" if scope == "project" else "fact"))
        importance = _normalize_importance(item.get("importance", 0))
        try:
            confidence = float(item.get("confidence", 0.0))
        except (TypeError, ValueError, OverflowError):
            continue

        if (
            not content
            or memory_type is None
            or importance is None
            or not 0.8 <= confidence <= 1.0
            # A lightly mentioned experience is worth keeping at any importance.
            or (importance < 6 and memory_type != "experience")
        ):
            continue

        if scope == "user" and memory_type not in {
            "fact", "preference", "relationship", "constraint", "experience",
        }:
            continue
        if memory_type == "experience" and (scope != "user" or trigger != "conversation"):
            continue
        evidence_kind = _text(item.get("evidence_kind") or "inferred").lower()
        if evidence_kind not in {"direct_user_statement", "inferred"}:
            continue

        evidence_input = item.get("evidence")
        evidence_refs: list[dict[str, Any]] = []
        matched_turns: list[LibrarianSourceTurn] = []

        if trigger == "conversation":
            if not isinstance(evidence_input, list) or not evidence_input:
                continue
            valid_evidence = True
            for raw_ref in evidence_input:
                if not isinstance(raw_ref, Mapping):
                    valid_evidence = False
                    break
                ref_sid = _text(raw_ref.get("session_id"))
                ref_mid = _text(raw_ref.get("message_id", raw_ref.get("user_message_id")))
                ref_quote = _text(raw_ref.get("quote"))
                if not ref_quote:
                    valid_evidence = False
                    break
                turn = turns_by_pair.get((ref_sid, ref_mid)) if (ref_sid and ref_mid) else None
                if turn is None:
                    # Also allow matching by exact verbatim quote against user turns only
                    # when session/message IDs were omitted by a small model (never assistant text).
                    if ref_sid or ref_mid:
                        valid_evidence = False
                        break
                    candidates = [t for t in source_turns if ref_quote in t.user_text]
                    if not candidates:
                        valid_evidence = False
                        break
                    turn = candidates[0]
                elif ref_quote not in turn.user_text:
                    valid_evidence = False
                    break
                matched_turns.append(turn)
                evidence_refs.append({
                    "type": "conversation",
                    "session_id": turn.session_id,
                    "message_id": turn.user_message_id,
                    "quote": ref_quote,
                    "created_at": _iso(turn.user_created_at or turn.user_updated_at),
                })
            if not valid_evidence or not matched_turns:
                continue
        else:
            if isinstance(evidence_input, list):
                for raw_ref in evidence_input:
                    if isinstance(raw_ref, Mapping):
                        ref_quote = _text(raw_ref.get("quote"))
                        evidence_refs.append({
                            "type": "kanban_card",
                            "quote": ref_quote,
                            **({"session_id": _text(raw_ref.get("session_id"))} if raw_ref.get("session_id") else {}),
                            **({"message_id": _text(raw_ref.get("message_id"))} if raw_ref.get("message_id") else {}),
                        })

        norm_content = _normalize_key(content)
        semantic_key = _text(item.get("semantic_key"))[:200] or None
        base_dedupe_key = _stable_digest({
            "scope": scope,
            "type": memory_type,
            "key": semantic_key or norm_content,
        })[:128]
        if (scope, base_dedupe_key) in seen_dedupe:
            continue

        previous = (
            target
            if target_memory_id
            else existing_by_key.get((scope, base_dedupe_key))
            or existing_by_norm.get((scope, norm_content))
        )

        # Merge previous evidence sessions for cross-session corroboration.
        merged_refs = _merge_evidence_refs(
            previous.get("evidence_refs") if isinstance(previous, Mapping) else (),
            evidence_refs,
        )
        session_ids = {
            _text(ref.get("session_id"))
            for ref in merged_refs
            if _text(ref.get("session_id"))
        }
        prev_structured = (
            dict(previous.get("structured_data") or {})
            if isinstance(previous, Mapping) and isinstance(previous.get("structured_data"), Mapping)
            else {}
        )
        for sid in prev_structured.get("source_session_ids") or ():
            if _text(sid):
                session_ids.add(_text(sid))

        if scope == "user":
            # An unbacked single-session inference is active too, but it is not
            # an established fact: it neither backs a repeat nor resists a rewrite.
            previous_active = bool(
                isinstance(previous, Mapping)
                and _text(previous.get("status")).lower() == "active"
                and _text(previous.get("trust_level")).lower() != "inferred"
            )
            corroborated = len(session_ids) >= 2
            direct_statement = bool(
                matched_turns and evidence_kind == "direct_user_statement" and confidence >= 0.85
            )
            # Replacing an established fact requires a direct new statement.
            if previous_active and _text(previous.get("content")) != content and not direct_statement:
                continue
            # Nothing waits for approval: every accepted item is active at once.
            # What used to be an approval-wait candidate is kept as ``inferred``.
            backed = previous_active or corroborated or direct_statement
            trust_level = "verified" if backed else "inferred"
            dedupe_key = (
                _text(previous.get("dedupe_key"))
                if isinstance(previous, Mapping) and _text(previous.get("dedupe_key"))
                else base_dedupe_key
            )
        else:
            # Project scope
            backed = trigger == "card_outcome" or bool(matched_turns and confidence >= 0.9)
            trust_level = "inferred"
            dedupe_key = base_dedupe_key
        status = "active"
        if not backed:
            importance = min(importance, _INFERRED_IMPORTANCE_MAX)

        source_message_ids = sorted({
            _text(ref.get("message_id"))
            for ref in merged_refs
            if _text(ref.get("message_id"))
        })
        seen_dedupe.add((scope, base_dedupe_key))
        if accepted_sources is not None:
            accepted_sources.append(item)
        accepted.append({
            "action": action,
            "scope": scope,
            "project_id": str(project_id) if scope == "project" else None,
            "memory_type": memory_type,
            "title": title,
            "content": content,
            "semantic_key": semantic_key if scope == "project" else None,
            "target_memory_id": target_memory_id,
            "previous_memory_id": _text(previous.get("id")) if isinstance(previous, Mapping) else None,
            "is_pinned": bool(previous.get("is_pinned")) if isinstance(previous, Mapping) else False,
            "evidence_refs": merged_refs,
            "quote": _text(evidence_refs[0].get("quote")) if evidence_refs else "",
            "source_session_ids": sorted(session_ids),
            "source_message_ids": source_message_ids,
            "confidence": confidence,
            "importance": importance,
            "status": status,
            "trust_level": trust_level,
            "experience": _experience_fields(item.get("experience")) if memory_type == "experience" else {},
            "dedupe_key": dedupe_key,
            "user_id": str(user_id),
        })

    return accepted


# ---------------------------------------------------------------------------------------------- privacy protection

async def _protect_prompt_if_needed(
    prompt: str,
    *,
    privacy_mode: str,
    user_id: str,
    session_id: str | None = None,
    project_metadata: Mapping[str, Any] | None = None,
    config: Any = None,
    privacy_gateway: Any = None,
) -> str:
    """Apply OutboundPrivacyGateway for ``protected`` batches before model selection."""
    mode = _text(privacy_mode or "direct").lower()
    if mode != "protected":
        return prompt
    gateway = privacy_gateway
    if gateway is None:
        from src.services.outbound_privacy_service import OutboundPrivacyGateway

        gateway = OutboundPrivacyGateway(
            config,
            user_id=str(user_id),
            session_id=str(session_id or ""),
            session_context={"privacy_mode": "protected"},
            project_metadata=dict(project_metadata or {}),
        )
    protect = getattr(gateway, "protect", None)
    if not callable(protect):
        raise RuntimeError("privacy gateway cannot protect librarian batch")
    result = protect(
        {"prompt": prompt},
        provider="librarian",
        source_kind="librarian_conversation",
    )
    if inspect.isawaitable(result):
        result = await result
    payload = getattr(result, "payload", result)
    if isinstance(payload, Mapping) and isinstance(payload.get("prompt"), str):
        return payload["prompt"]
    if isinstance(payload, str):
        return payload
    raise RuntimeError("privacy gateway returned no protected prompt")


# ---------------------------------------------------------------------------------------------- making a card

async def _docs_candidates(
    session: Any, owner: uuid.UUID, task: Any | None, title_hint: str = "", *, project: Any = None,
) -> list[dict[str, Any]]:
    """Task links are hints, never permission to include a title in a model request."""
    from src.memory.models import DocsLibrary, KnowledgeNode, TaskReference
    from src.services.docs_acl import apply_docs_visibility
    from src.services.docs_graph_service import DocsGraphService
    from src.services.docs_workspace import get_project_docs_library
    from src.services.project_information_docs import is_default_inbox_project

    if task is not None and task.project_id != getattr(project, "id", None):
        return []
    found: dict[str, dict[str, Any]] = {}
    try:
        async with session.begin_nested():
            if project is not None and not is_default_inbox_project(project):
                scope = project.id
                library = await get_project_docs_library(session, project_id=scope, actor_user_id=owner)
            else:
                scope = None
                library = (await session.scalars(select(DocsLibrary).where(
                    DocsLibrary.owner_user_id == owner, DocsLibrary.library_type == "personal",
                ))).one_or_none()
            if library is None:
                return []
            if task is not None:
                named = (await session.scalars(select(TaskReference.target_id).where(
                    TaskReference.task_id == task.id, TaskReference.reference_type == "docs_node",
                    TaskReference.relation_type == "related",
                ))).all()
                linked = select(KnowledgeNode.id, KnowledgeNode.title).where(
                    KnowledgeNode.id.in_([_uuid(value) for value in named]), KnowledgeNode.archived_at.is_(None),
                    KnowledgeNode.docs_library_id == library.id, KnowledgeNode.project_id == scope,
                ).order_by(KnowledgeNode.updated_at.desc(), KnowledgeNode.id).limit(12)
                linked = apply_docs_visibility(
                    linked, docs_library_id=library.id, user_id=owner, library_owner_id=library.owner_user_id,
                )
                for node_id, title in await session.execute(linked):
                    found[str(node_id)] = {"node_id": str(node_id), "title": title, "linked_to_this_task": True}
            query = str((task.title if task is not None else None) or title_hint or "")[:80]
            if query and len(found) < 12:
                docs = DocsGraphService(session)
                for node in await docs.search(
                    docs_library_id=library.id, project_id=scope, query=query, limit=8, user_id=owner,
                ):
                    if node.project_id == scope:
                        found.setdefault(str(node.id), {"node_id": str(node.id), "title": node.title})
    except Exception:  # noqa: BLE001 - no candidate is safer than an unverified fallback
        logger.info("Librarian Docs search unavailable")
        return []
    return list(found.values())[:12]


def _memory_service(board: Any):
    from src.services.scoped_memory_service import ScopedMemoryService

    async def session():
        value = board.db.get_session()
        return await value if inspect.isawaitable(value) else value
    return ScopedMemoryService(session_factory=session, config=board.config)


async def _existing_memories_snapshot(
    user_id: str,
    *,
    project_id: str | None = None,
    memory_service: Any,
    strict: bool = False,
) -> list[dict[str, Any]]:
    service = memory_service
    results: list[dict[str, Any]] = []
    try:
        user_mems = await service.list_memories(actor_id=str(user_id), scope_type="user", limit=100)
        for mem in user_mems or ():
            if isinstance(mem, Mapping):
                results.append(dict(mem))
    except Exception:
        if strict:
            raise
        logger.debug("Librarian existing user memories lookup failed", exc_info=True)
    if project_id:
        try:
            proj_mems = await service.list_memories(
                actor_id=str(user_id), scope_type="project", project_id=str(project_id), limit=100
            )
            for mem in proj_mems or ():
                if isinstance(mem, Mapping):
                    results.append(dict(mem))
        except Exception:
            if strict:
                raise
            logger.debug("Librarian existing project memories lookup failed", exc_info=True)
    return results


async def outcome(board: Any, session: Any, source: KanbanCard):
    if source.status not in ("done", "failed") or source.source in _OWN_RECORDS or not (source.task_id or source.project_id):
        return
    from src.memory.models import ConversationSession, Project, Task
    from src.services.outbound_privacy_service import effective_privacy_mode

    owner = source.owner_id
    found = await librarian_agent(session, owner)
    if found is None:
        logger.info("Librarian outcome skipped: owner has no active librarian agent (owner=%s, card=%s)", owner, source.id)
        return None
    task = await session.get(Task, source.task_id) if source.task_id else None
    if task is not None and task.deleted_at is not None:
        task = None
    project_id = (task.project_id if task is not None else None) or source.project_id
    project = await session.get(Project, project_id) if project_id else None
    from src.memory.project_repository import ProjectRepository
    if (project is None or project.deleted_at or not await ProjectRepository.has_permission(session, project.id, owner, "read")):
        return None
    origin = await session.get(ConversationSession, source.conversation_id) if source.conversation_id else None
    if source.conversation_id and (origin is None or str(origin.user_id) != str(owner)
                                   or origin.deleted_at is not None or origin.is_group_chat):
        return None
    context_of_chat = origin.context if origin is not None else None
    metadata = project.project_metadata
    privacy_mode = _strongest_privacy_mode(
        effective_privacy_mode(board.config, session_context=context_of_chat, project_metadata=metadata),
        context_of_chat, metadata)
    docs = await _docs_candidates(session, owner, task, title_hint=source.title, project=project)
    context = {
        "trigger": "card_outcome",
        "project_id": str(project.id),
        "work": {
            "title": clip(_text(source.title), 200),
            "goal": bounded_lines(_text(source.body).splitlines(), 2000),
            "status": source.status,
            "result_summary": bounded_lines(_text(source.summary).splitlines(), 5000),
            "error": bounded_lines(_text(source.error).splitlines(), 2000),
        },
        "task": {"id": str(task.id), "title": clip(_text(task.title), 200)} if task is not None else None,
        "docs_candidates": docs,
    }
    body = await _protect_prompt_if_needed(
        json.dumps(context, ensure_ascii=False), privacy_mode=privacy_mode, user_id=str(owner),
        session_id=str(source.conversation_id or ""), project_metadata=metadata, config=board.config)
    return body, {"agent_id": str(found[0].id), "trigger": "card_outcome", "card_id": str(source.id),
                  "task_id": str(task.id) if task is not None else None, "project_id": str(project.id),
                  "docs_candidate_ids": [item["node_id"] for item in docs], "privacy_mode": privacy_mode}


async def _conversation(
    board: Any,
    session: Any,
    *,
    user_id: str,
    session_id: str,
    source_turns: Sequence[LibrarianSourceTurn],
    privacy_mode: str = "direct",
    project_id: str | None = None,
    project_metadata: Mapping[str, Any] | None = None,
    trigger_reason: str = "idle",
    privacy_gateway: Any = None,
) -> tuple[str, dict] | None:
    """Ask for the durable memories in one batch of a conversation, all of one privacy mode."""
    turns = [turn for turn in source_turns if turn.user_text]
    if not turns:
        return None
    modes = {_text(turn.privacy_mode or privacy_mode or "direct").lower() for turn in turns}
    if len(modes) > 1:
        raise ValueError("librarian privacy modes must be partitioned")
    effective_mode = next(iter(modes), _text(privacy_mode or "direct").lower())

    from src.memory.models import ConversationSession

    try:
        session_uuid = _uuid(session_id)
    except (TypeError, ValueError):
        session_uuid = None
    conv = await session.get(ConversationSession, session_uuid) if session_uuid else None
    if conv is None or not _text(conv.user_id) or _text(conv.user_id) != _text(user_id):
        logger.warning(
            "Librarian conversation skipped: session owner mismatch or missing "
            "(session_id=%s, session_user_id=%s, requested_user_id=%s)",
            session_id,
            getattr(conv, "user_id", None),
            user_id,
        )
        return None
    if any(_text(turn.session_id) != _text(session_id) for turn in turns):
        logger.warning("Librarian conversation skipped: source session mismatch (session_id=%s)", session_id)
        return None

    found = await librarian_agent(session, user_id)
    if found is None:
        logger.info(
            "Librarian conversation skipped: owner has no active librarian agent "
            "(owner_user_id=%s, session_id=%s, trigger_reason=%s)",
            user_id,
            session_id,
            trigger_reason,
        )
        return None
    agent, _revision = found

    existing_memories = await _existing_memories_snapshot(
        str(user_id),
        project_id=project_id,
        memory_service=_memory_service(board),
    )
    compact_memories = []
    remaining = 12_000
    for m in existing_memories:
        item = {"id": str(m.get("id") or ""), "scope": m.get("scope_type"), "type": m.get("memory_type"),
                "status": m.get("status"), "title": m.get("title") or "", "content": m.get("content") or ""}
        cost = len(json.dumps(item, ensure_ascii=False)) + 2
        if cost <= remaining:
            compact_memories.append(item)
            remaining -= cost

    # Only included utterances are marked read. The clock picks up the next batch.
    turn_payload = []
    remaining = 32_000
    for t in turns:
        row = {"created_at": _iso(t.user_created_at), "role": "user", "user_text": t.user_text}
        if t.assistant_text and len(t.assistant_text) <= 600:
            row["assistant_context_only"] = t.assistant_text
        cost = len(json.dumps(row, ensure_ascii=False)) + 2
        if turn_payload and cost > remaining:
            break
        turn_payload.append(row)
        remaining -= cost
    context = {
        "trigger": "conversation",
        "trigger_reason": trigger_reason,
        "session_id": str(session_id),
        "project_id": str(project_id) if project_id else None,
        "privacy_mode": effective_mode,
        "existing_memories": compact_memories,
        "turns": turn_payload,
    }
    body = await _protect_prompt_if_needed(
        json.dumps(context, ensure_ascii=False),
        privacy_mode=effective_mode,
        user_id=str(user_id),
        session_id=str(session_id),
        project_metadata=project_metadata,
        config=board.config,
        privacy_gateway=privacy_gateway,
    )

    return body, {
        "agent_id": str(agent.id), "trigger": "conversation", "session_id": str(session_id),
        "project_id": str(project_id) if project_id else None, "privacy_mode": effective_mode,
        "source_turns": turns[:len(turn_payload)], "more_turns": len(turn_payload) < len(turns),
        "existing_memories": existing_memories,
    }


# ---------------------------------------------------------------------------------------------- applying results

async def _write_docs(
    session: Any,
    owner: uuid.UUID,
    source: KanbanCard | None,
    task: Any | None,
    entries: Sequence[Mapping[str, Any]],
    allowed_update_ids: set[str],
    *,
    project_id: uuid.UUID | None = None,
) -> list[Any]:
    """Create or update Docs nodes through ``DocsGraphService`` and link them to the Task."""
    from src.memory.models import Project, TaskReference
    from src.services.docs_graph_service import DocsGraphService
    from src.services.docs_workspace import get_canonical_project_information_node
    from src.services.project_information_docs import ensure_project_information_doc, is_default_inbox_project

    docs = DocsGraphService(session)
    resolved_project_id = project_id or (task.project_id if task is not None else None) or (source.project_id if source is not None else None)
    if resolved_project_id:
        resolved_project_id = _uuid(resolved_project_id)
    if task is not None and task.project_id and _uuid(task.project_id) != resolved_project_id:
        return []
    if source is not None and source.project_id and _uuid(source.project_id) != resolved_project_id:
        return []
    project = await session.get(Project, resolved_project_id) if resolved_project_id else None
    if resolved_project_id and (project is None or project.is_completed or project.deleted_at is not None):
        return []
    parent = None
    if project is not None and not is_default_inbox_project(project) and not project.is_completed:
        parent = await get_canonical_project_information_node(session, project_id=project.id, actor_user_id=owner)
        if parent is None:
            parent = await ensure_project_information_doc(session, project=project, user_id=owner)
    if parent is None:
        library = await docs.ensure_library(owner)
        parent, _, _ = await docs.ensure_daily_page(docs_library_id=library.id, user_id=owner, day=date.today())
        if parent.docs_library_id != library.id or parent.project_id is not None:
            raise ValueError("個人用の記録先の所属が一致しません")
    elif parent.project_id != resolved_project_id:
        raise ValueError("プロジェクトの記録先の所属が一致しません")

    source_refs = [{"kind": kind, "id": str(row.id)} for kind, row in (("kanban_card", source), ("task", task)) if row is not None]
    written = []
    for entry in entries:
        title = clip(entry.get("title") or "", 200)
        lines = _filter_non_audit_doc_lines(_lines(entry.get("lines")))
        if not title or not lines:
            continue
        kind = str(entry.get("kind") or "")
        section = DOC_KINDS.get(kind, "記録")
        update_id = str(entry.get("update_node_id") or "").strip()
        if update_id and update_id not in allowed_update_ids:
            raise ValueError("司書の更新先が候補に含まれていません")

        # Project-scoped decisions are upserted into one canonical entry under
        # the Project's 決定事項 section instead of creating duplicate nodes.
        if kind == "decision" and parent.project_id is not None:
            from src.services.docs_decision_canonical import parse_decision_entry, upsert_decision_entries

            decision_text = f"{title}: {' / '.join(lines)}"
            # A rejected option may be labelled in the first line instead of the title.
            first_line = parse_decision_entry(lines[0])
            metadata = {"topic": title}
            if first_line and first_line.status == "rejected_option":
                metadata["status"] = first_line.status
            _, outcomes = await upsert_decision_entries(
                session,
                parent=parent,
                section_title="決定事項",
                text=decision_text,
                user_id=owner,
                change_summary="司書による決定事項の更新",
                source_refs=source_refs,
                approval_state="auto_extracted",
                decision_metadata=metadata,
                expected_node_id=_uuid(update_id) if update_id else None,
            )
            if not outcomes:
                continue
            target = outcomes[0].node
        else:
            target = await docs.find_child_for_update(
                parent=parent, title=title, user_id=owner, normalize=True,
                child_id=_uuid(update_id) if update_id else None,
            )
            if target is None:
                target = await docs.create_node(
                    docs_library_id=parent.docs_library_id,
                    user_id=owner,
                    title=title,
                    parent=parent,
                    project_id=parent.project_id,
                    source_refs=source_refs,
                )
            await docs.append_to_section(
                parent=target, section_title=section, text=_outline_text(lines),
                operation="replace", user_id=owner,
            )
        if task is not None:
            exists = (await session.execute(select(TaskReference).where(
                TaskReference.task_id == task.id,
                TaskReference.reference_type == "docs_node",
                TaskReference.relation_type == "related",
                TaskReference.target_id == str(target.id),
            ).limit(1))).scalar_one_or_none()
            if exists is None:
                session.add(TaskReference(
                    task_id=task.id,
                    project_id=task.project_id,
                    reference_type="docs_node",
                    relation_type="related",
                    target_id=str(target.id),
                    display_name=clip(target.title or title, 500),
                    dedupe_key=f"librarian:{target.id}",
                    reference_metadata={"card_id": str(source.id)} if source is not None else {},
                    created_by=owner,
                ))
        await session.flush()
        if task is not None:
            await append_progress(
                session,
                task.id,
                kind="librarian",
                message=f"司書: Docs「{target.title}」に{section}を書きました。",
                detail={"node_id": str(target.id)},
            )
        written.append(target)
    return written


async def _apply_memories(
    owner_user_id: str,
    validated_items: Sequence[Mapping[str, Any]],
    *,
    source_ref: str,
    session_id: str | None = None,
    memory_service: Any,
) -> list[dict[str, Any]]:
    """Persist validated memories exclusively via ``ScopedMemoryService``."""
    if not validated_items:
        return []
    from src.services.scoped_memory_service import ScopedMemoryStaleEvidence, project_memory_semantic_identity

    service = memory_service
    stored: list[dict[str, Any]] = []
    for item in validated_items:
        action = str(item.get("action") or "upsert")
        if action == "forget_candidate":
            target_id = _text(item.get("target_memory_id"))
            if target_id:
                try:
                    # The librarian's decision is carried out, not parked for a
                    # person: an extracted memory it found invalid is forgotten
                    # (soft, audited and restorable).
                    target = await service.get_memory(target_id, actor_id=str(owner_user_id))
                    if (
                        isinstance(target, Mapping)
                        and _text(target.get("status")).lower() == "active"
                        and not target.get("is_pinned")
                        and _text(target.get("source_type")).lower().startswith(_FORGETTABLE_SOURCE_PREFIXES)
                    ):
                        forgotten = await service.forget_memory(
                            target_id,
                            actor_id=str(owner_user_id),
                            expected_version=int(target.get("version") or 1),
                            reason="librarian_forget",
                        )
                        if isinstance(forgotten, Mapping):
                            stored.append(dict(forgotten))
                except Exception:
                    logger.debug("Librarian forget skipped for %s", target_id, exc_info=True)
            continue

        scope = str(item.get("scope") or "user")
        content = str(item["content"])
        memory_type = str(item["memory_type"])
        title = item.get("title")
        evidence_refs = list(item.get("evidence_refs") or [])
        quote = _text(item.get("quote"))
        structured_data: dict[str, Any] = {
            "librarian": {
                "source_ref": source_ref,
                "evidence_count": len(evidence_refs),
            },
            "source_session_ids": list(item.get("source_session_ids") or []),
            "source_message_ids": list(item.get("source_message_ids") or []),
        }
        if item.get("experience"):
            structured_data["experience"] = dict(item["experience"])
        if scope == "project":
            project_id = _text(item.get("project_id"))
            if not project_id:
                continue
            semantic_key = _text(item.get("semantic_key")) or None
            semantic_identity = str(project_memory_semantic_identity(semantic_key or content))
            content_identity = str(project_memory_semantic_identity(content))
            structured_data["semantic_identity"] = semantic_identity
            if semantic_key:
                structured_data["semantic_key"] = semantic_key
            source_msg_id = (item.get("source_message_ids") or [None])[0]
            write_kwargs = {
                "content": content,
                "memory_type": memory_type,
                "title": title,
                "structured_data": structured_data,
                "source_type": "librarian_project",
                "source_ref": source_ref,
                "confidence": float(item["confidence"]),
                "importance": int(item["importance"]),
                "evidence_refs": evidence_refs,
                "evidence_span": {"text": quote} if quote else {},
                "status": str(item["status"]),
                "dedupe_key": str(item["dedupe_key"]),
                "idempotency_key": f"librarian:{project_id}:{semantic_identity}"[:128],
            }
            if source_msg_id and session_id and callable(getattr(service, "upsert_project_memory_reconciled", None)):
                res = await service.upsert_project_memory_reconciled(
                    actor_id=str(owner_user_id),
                    project_id=project_id,
                    evidence_ids=[f"chat:{source_msg_id}"],
                    semantic_identities=list(dict.fromkeys([semantic_identity, content_identity])),
                    source_session_id=str(session_id),
                    source_message_id=str(source_msg_id),
                    source_user_input=quote or None,
                    upsert_kwargs=write_kwargs,
                )
            else:
                res = await service.upsert_memory(
                    actor_id=str(owner_user_id),
                    scope_type="project",
                    scope_id=project_id,
                    project_id=project_id,
                    **write_kwargs,
                )
        else:
            try:
                res = await service.upsert_memory(
                    actor_id=str(owner_user_id), scope_type="user", scope_id=str(owner_user_id),
                    project_id=None, content=content, memory_type=memory_type, title=title,
                    structured_data=structured_data, source_type="librarian_auto", source_ref=source_ref,
                    confidence=float(item["confidence"]), importance=int(item["importance"]),
                    trust_level=str(item.get("trust_level") or "verified"),
                    evidence_refs=evidence_refs, evidence_span={"text": quote} if quote else {},
                    dedupe_key=str(item["dedupe_key"]), status=str(item["status"]),
                    is_pinned=bool(item.get("is_pinned")),
                    expected_replaces_id=item.get("previous_memory_id") or None,
                    idempotency_key=f"librarian:{_stable_digest([source_ref, owner_user_id, item['dedupe_key']])}",
                )
            except ScopedMemoryStaleEvidence:
                # A deleted fact must not pin this batch in the unread ledger.
                continue
        mem = res.get("memory") if isinstance(res, Mapping) else res
        if isinstance(mem, Mapping):
            stored.append(dict(mem))
    return stored


async def _apply_docs(session: Any, owner: uuid.UUID, info: Mapping[str, Any], data: Mapping[str, Any]) -> int:
    from src.memory.models import Task
    from src.memory.project_repository import ProjectRepository

    entries = []
    for item in data.get("docs") or []:
        if not isinstance(item, Mapping) or not _text(item.get("title")):
            continue
        lines = _lines(item.get("lines"))
        if (all(_text(line) for line in lines)
                and not _is_audit_or_low_value_doc_entry(clip(item.get("title") or "", 200), lines)):
            entries.append({**item, "lines": _filter_non_audit_doc_lines(lines)})
    if not entries:
        return 0
    source = await session.get(KanbanCard, _uuid(info["card_id"])) if info.get("card_id") else None
    task = await session.get(Task, _uuid(info["task_id"])) if info.get("task_id") else None
    if info.get("task_id") and (task is None or task.deleted_at is not None or task.archived_at is not None):
        return 0
    project_id = task.project_id if task is not None else _uuid(info["project_id"]) if info.get("project_id") else None
    if project_id and not await ProjectRepository.has_permission(session, project_id, owner, "write"):
        return 0
    return len(await _write_docs(session, owner, source, task, entries, set(info.get("docs_candidate_ids") or []),
                                 project_id=project_id))


async def _apply_conversation_memories(owner_id: uuid.UUID, entry_id: uuid.UUID, info: Mapping[str, Any], data: Mapping[str, Any],
                                       service: Any) -> None:
    raw = data.get("memories") or []
    if not raw:
        return
    owner, project_id = str(owner_id), _text(info.get("project_id")) or None
    existing = await _existing_memories_snapshot(owner, project_id=project_id, memory_service=service, strict=True)
    valid = validate_memories(raw, source_turns=info["source_turns"], existing_memories=existing, user_id=owner,
                              project_id=project_id, trigger=str(info["trigger"]))
    if any(item["scope"] == "user" for item in valid):
        settings = await service.get_settings(actor_id=owner)
        if settings.get("user_auto_enabled") is not True:
            valid = [item for item in valid if item["scope"] != "user"]
    await _apply_memories(owner, valid, source_ref=f"{SOURCE}:{entry_id}",
                                    session_id=_text(info.get("session_id")) or None, memory_service=service)


def _message_stamp(message: Any) -> datetime | None:
    return message.updated_at or message.created_at


async def _seed_read_ledger(db: Any, conv: Any) -> None:
    """One-time carry-over from the retired timestamp cursor.

    The old cursor is the stamp embedded in the latest done DayEntry key
    (``quiet:{session}:{stamp}``). Utterances it already covered are recorded
    as read so switching to the ledger does not re-read the conversation
    history. Runs only while the session has no ledger rows at all.
    """
    from src.memory.models import ConversationMessage as Message, DayEntry, LibrarianReadMessage

    has_rows = await db.scalar(select(LibrarianReadMessage.message_id).where(
        LibrarianReadMessage.session_id == conv.id).limit(1))
    if has_rows is not None:
        return
    prefix = f"quiet:{conv.id}:"
    key = await db.scalar(select(DayEntry.key).where(
        DayEntry.key.startswith(prefix), DayEntry.state.in_(("done", "undone")),
    ).order_by(DayEntry.key.desc()).limit(1))
    if not key:
        return
    try:
        stamp = datetime.fromisoformat(key[len(prefix):])
    except ValueError:
        return
    covered = (await db.scalars(select(Message).where(
        Message.session_id == conv.id, Message.role == "user",
        Message.deleted_at.is_(None), Message.is_active_branch.is_not(False),
        Message.created_at <= stamp, func.coalesce(Message.updated_at, Message.created_at) <= stamp,
    ))).all()
    for message in covered:
        db.add(LibrarianReadMessage(message_id=message.id, session_id=conv.id,
                                    user_id=str(conv.user_id), message_updated_at=_message_stamp(message)))
    if covered:
        await db.flush()


async def unread_messages(db: Any, conv: Any) -> list[Any]:
    """User utterances of this conversation not yet read by the librarian.

    Identity-based, not a timestamp window: an utterance saved late (its
    created_at behind where a cursor would be) is still unread, an utterance
    edited after being read becomes unread again, and a read utterance is
    never read twice.
    """
    from src.memory.models import ConversationMessage as Message, LibrarianReadMessage

    if (getattr(conv, "context", None) or {}).get("qa_fixture") is True:
        return []
    await _seed_read_ledger(db, conv)
    stmt = select(Message).outerjoin(
        LibrarianReadMessage, LibrarianReadMessage.message_id == Message.id,
    ).where(
        Message.session_id == conv.id, Message.role == "user",
        Message.deleted_at.is_(None), Message.is_active_branch.is_not(False),
        or_(LibrarianReadMessage.message_id.is_(None),
            LibrarianReadMessage.message_updated_at < func.coalesce(Message.updated_at, Message.created_at)),
    ).order_by(Message.created_at, Message.id)
    return (await db.scalars(stmt)).all()


def unread_fingerprint(messages: Sequence[Any]) -> str:
    """Digest of the unread set; changes on any new or edited utterance."""
    return _stable_digest([[str(m.id), _iso(_message_stamp(m))] for m in messages])[:32]


async def _mark_turns_read(board: Any, owner: Any, info: Mapping[str, Any], snapshots: Mapping[Any, Any]) -> None:
    from src.memory.models import LibrarianReadMessage

    async with board.session() as db:
        for turn in info["source_turns"]:
            message_id = _uuid(turn.user_message_id)
            stamp = (snapshots.get(message_id) or turn.user_updated_at or turn.user_created_at
                     or datetime.utcnow())
            row = await db.get(LibrarianReadMessage, message_id)
            if row is None:
                db.add(LibrarianReadMessage(message_id=message_id, session_id=_uuid(info["session_id"]),
                                            user_id=str(owner), message_updated_at=stamp))
            else:
                row.session_id, row.user_id, row.message_updated_at = _uuid(info["session_id"]), str(owner), stamp
        await db.commit()


async def quiet(board, db, conv):
    """Only this conversation's unread user utterances, paired with their replies."""
    from src.memory.models import ConversationMessage as Message, Project
    from src.services.outbound_privacy_service import effective_privacy_mode

    project = await db.get(Project, conv.project_id) if conv.project_id else None
    meta = project.project_metadata if project else {}
    ctx = conv.context or {}
    mode = _strongest_privacy_mode(effective_privacy_mode(board.config, session_context=ctx, project_metadata=meta), ctx, meta)
    active = (Message.session_id == conv.id, Message.deleted_at.is_(None), Message.is_active_branch.is_not(False))
    messages = await unread_messages(db, conv)
    if not messages:
        return
    replies = (await db.scalars(select(Message).where(*active, Message.role == "assistant",
        Message.parent_message_id.in_([msg.id for msg in messages])).order_by(Message.created_at))).all()
    paired = {msg.parent_message_id: msg for msg in replies}
    turns = []
    for msg in messages:
        reply = paired.get(msg.id)
        turns.append(LibrarianSourceTurn(
            session_id=str(conv.id), user_message_id=str(msg.id), user_text=_text(msg.content),
            user_created_at=msg.created_at, user_updated_at=msg.updated_at,
            project_id=str(conv.project_id) if conv.project_id else None, privacy_mode=mode,
            assistant_message_id=str(reply.id) if reply else None, assistant_text=_text(reply.content) if reply else ""))
    return await _conversation(board, db, user_id=str(conv.user_id), session_id=str(conv.id), source_turns=turns,
                               privacy_mode=mode, project_id=str(conv.project_id) if conv.project_id else None,
                               project_metadata=meta)


async def apply(board, owner, entry_id, info, data):
    snapshots: dict[Any, Any] = {}
    async with board.session() as db:
        found = await librarian_agent(db, owner)
        if found is None or str(found[0].id) != info["agent_id"]:
            return
        if info["trigger"] == "conversation":
            from src.memory.models import ConversationSession, ConversationMessage

            conv = await db.get(ConversationSession, _uuid(info["session_id"]))
            if (not conv or conv.deleted_at or conv.is_group_chat or conv.user_id != str(owner)
                    or (conv.context or {}).get("surface") == "chat"
                    or (conv.context or {}).get("qa_fixture") is True
                    or conv.project_id != (_uuid(info["project_id"]) if info["project_id"] else None)):
                return
            turns = {_uuid(t.user_message_id): t for t in info["source_turns"]}
            live = (await db.scalars(select(ConversationMessage).where(
                ConversationMessage.id.in_(turns), ConversationMessage.session_id == conv.id,
                ConversationMessage.deleted_at.is_(None), ConversationMessage.is_active_branch.is_not(False)))).all()
            if len(live) != len(turns) or any(msg.updated_at != turns[msg.id].user_updated_at for msg in live):
                return
            snapshots = {msg.id: _message_stamp(msg) for msg in live}
        tools = set(found[1].tool_ids or ())
        if DOCS_WRITE in tools:
            await _apply_docs(db, owner, info, data)
            await db.commit()
    if MEMORY_WRITE in tools and info["trigger"] == "conversation":
        await _apply_conversation_memories(owner, entry_id, info, data, _memory_service(board))
        # Only a completed pass marks its turns read; a failure above leaves
        # them unread so the retry reads the same utterances again.
        await _mark_turns_read(board, owner, info, snapshots)
        return info.get("more_turns", False)
