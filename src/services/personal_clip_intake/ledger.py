"""原本の不変保存、受付台帳、訂正ヒント。"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.runtime_paths import HOME_ROOT
from ...memory.models.personal_clip_intake import (
    PersonalClipIntakeHint,
    PersonalClipIntakeRecord,
)
from ...utils.url_text import extract_urls, replace_urls

ORIGINALS_DIR = "originals"
API_PREFIX = "/api/personal/clip-intake"
CONFIDENCE_THRESHOLD = 0.65

_GENERIC_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "txt", "md", "pdf", "bin", ""}
_GENERIC_MIME_PREFIXES = ("image/", "text/", "video/", "audio/")
_GENERIC_MIMES = {"application/pdf", "application/octet-stream"}
_GENERIC_NAME_TOKENS = {
    "img", "image", "images", "photo", "screenshot", "screen", "scan", "download", "file", "upload",
    "preview", "new", "copy", "untitled", "pasted",
}
_STOPWORDS = {
    "メモ", "これ", "それ", "です", "ます", "した", "して", "保存", "登録", "画像", "写真", "ファイル", "テキスト",
    "株式会社", "有限会社", "合同会社", "さん", "よろしく", "お願い", "the", "and", "for", "with", "this",
    "http", "https", "www", "com", "jpg", "png",
}
_TOKEN_RE = re.compile(r"[一-龠々]{2,}|[ァ-ヶー]{3,}|[A-Za-z][A-Za-z0-9_\-]{2,}")
_HINT_STRENGTH = {"domain": 3, "filename": 2, "keyword": 2, "extension": 1, "mime": 1}


def intake_root() -> Path:
    configured = os.environ.get("AOITALK_PERSONAL_INTAKE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    data = os.environ.get("AOITALK_DATA_DIR")
    base = Path(data).expanduser() if data else HOME_ROOT / "data"
    return (base / "personal_clip_intake").resolve()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store_original(data: bytes) -> tuple[str, str]:
    """原本を内容のSHA-256名で保存する。既にあれば書き換えない。"""

    digest = sha256_bytes(data)
    relative = f"{ORIGINALS_DIR}/{digest[:2]}/{digest}"
    target = intake_root() / relative
    if target.is_file():
        return digest, relative
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".staging-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if not target.exists():
            os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return digest, relative


def original_path(record: PersonalClipIntakeRecord) -> Path:
    root = intake_root()
    path = (root / str(record.original_storage_path)).resolve()
    if root not in path.parents:
        raise FileNotFoundError("original path is outside the intake store")
    return path


def read_original(record: PersonalClipIntakeRecord) -> bytes:
    data = original_path(record).read_bytes()
    if sha256_bytes(data) != record.original_sha256:
        raise IOError("original content does not match the recorded hash")
    return data


def original_url(record_id: Any) -> str:
    return f"{API_PREFIX}/records/{record_id}/original"


async def find_by_sha(session: Any, owner_user_id: UUID, digest: str) -> PersonalClipIntakeRecord | None:
    return await session.scalar(
        select(PersonalClipIntakeRecord).where(
            PersonalClipIntakeRecord.owner_user_id == owner_user_id,
            PersonalClipIntakeRecord.original_sha256 == digest,
        )
    )


async def get_record(session: Any, owner_user_id: UUID, record_id: UUID) -> PersonalClipIntakeRecord | None:
    return await session.scalar(
        select(PersonalClipIntakeRecord).where(
            PersonalClipIntakeRecord.owner_user_id == owner_user_id,
            PersonalClipIntakeRecord.id == record_id,
        )
    )


@dataclass
class Claim:
    """この投入で処理すべき台帳行。``duplicate`` なら処理しない。"""

    record: PersonalClipIntakeRecord
    duplicate: bool
    done: bool = False


async def claim_record(
    session: Any,
    *,
    owner_user_id: UUID,
    digest: str,
    storage_path: str,
    filename: str,
    mime: str,
    byte_size: int,
    item_kind: str,
    source_label: str,
    source_text: str,
    job_id: UUID | None,
) -> Claim:
    """原本ごとに一行だけ確保する。

    途中で失敗した行は処理し直し、同じジョブで決着した行はそのまま返す。
    それ以外の再投入は重複として数える。
    """

    existing = await find_by_sha(session, owner_user_id, digest)
    if existing is None:
        now = datetime.utcnow()
        record = PersonalClipIntakeRecord(
            id=uuid4(),
            owner_user_id=owner_user_id,
            original_sha256=digest,
            original_filename=filename[:255],
            original_mime=(mime or "application/octet-stream")[:128],
            original_byte_size=byte_size,
            original_storage_path=storage_path,
            item_kind=item_kind,
            source_label=(source_label or "")[:64],
            route_kind="unknown",
            status="processing",
            intake_job_id=job_id,
            duplicate_count=0,
            created_at=now,
            updated_at=now,
        )
        record.source_text = source_text
        record.extracted_text = ""
        record.destination_meta_json = {}
        record.task_candidates_json = []
        record.correction_history_json = []
        try:
            async with session.begin_nested():
                session.add(record)
                await session.flush()
            return Claim(record, False)
        except IntegrityError:
            existing = await find_by_sha(session, owner_user_id, digest)
            if existing is None:
                raise
    if existing.status == "processing":
        recent = (
            existing.updated_at is not None
            and (datetime.utcnow() - existing.updated_at) < timedelta(minutes=5)
        )
        if recent and (job_id is None or existing.intake_job_id != job_id):
            existing.duplicate_count = int(existing.duplicate_count or 0) + 1
            existing.updated_at = datetime.utcnow()
            return Claim(existing, True)
        existing.intake_job_id = job_id
        existing.updated_at = datetime.utcnow()
        return Claim(existing, False)
    if existing.status == "failed":
        existing.intake_job_id = job_id
        existing.updated_at = datetime.utcnow()
        return Claim(existing, False)
    if job_id is not None and existing.intake_job_id == job_id:
        # 同じジョブの再実行。行き先が決まった行は、もう一度送らない。
        return Claim(existing, False, done=True)
    existing.duplicate_count = int(existing.duplicate_count or 0) + 1
    existing.updated_at = datetime.utcnow()
    return Claim(existing, True)


# 要確認の安定コード -> （失敗した工程， 人が読める原因， 次に必要な対応）
_REVIEW_GUIDES: dict[str, tuple[str, str, str]] = {
    "llm_compose_failed": (
        "Docsの文章を作成する工程", "文章生成を完了できませんでした",
        "再試行してください。解決しない場合は指示を追加するか、AoiDotsに依頼してください。",
    ),
    "low_confidence": (
        "振り分け工程", "振り分け先を確信を持って決められませんでした",
        "再試行するか、振り分け先を訂正してください。",
    ),
    "docs_needs_review": (
        "Docsへの保存工程", "Docsへの保存を完了できませんでした", "再試行してください。",
    ),
    "docs_routing_unavailable": (
        "Docsの保存先を決める工程", "Docsの保存先を特定できませんでした",
        "再試行するか、振り分け先を訂正してください。",
    ),
    "unclassified_docs_target": (
        "Docsの保存先を決める工程", "Docsの保存先を特定できませんでした",
        "再試行するか、振り分け先を訂正してください。",
    ),
    "no_clip_targets": (
        "Docsの保存先を決める工程", "保存できるDocsの倉庫が見つかりませんでした",
        "Docs倉庫を設定するか、振り分け先を訂正してください。",
    ),
    "verification_failed": (
        "保存結果の確認工程", "保存先を読み直して確認できませんでした", "再試行してください。",
    ),
    "processing_failed": (
        "処理工程", "自動処理を完了できませんでした", "再試行してください。",
    ),
    "x_fetch_failed": (
        "X投稿の本文を取得する工程", "投稿本文を取得できませんでした",
        "URLが開けるか確認して再試行してください。",
    ),
    "x_media_failed": (
        "X投稿の画像・動画を取得する工程", "添付を取得・検証できませんでした", "再試行してください。",
    ),
    "amount_unverified": (
        "金額を読み取る工程", "読み取った金額を裏付けできませんでした",
        "原本の金額を確認して再試行するか、家計で訂正してください。",
    ),
    "amount_not_found": (
        "金額を読み取る工程", "金額を読み取れませんでした",
        "原本を確認して再試行するか、家計で訂正してください。",
    ),
    "date_not_found": (
        "日付を読み取る工程", "日付を読み取れませんでした",
        "原本を確認して再試行するか、家計で訂正してください。",
    ),
    "possible_duplicate": (
        "重複の確認工程", "同じ内容の可能性があります", "家計の既存記録を確認してください。",
    ),
    "person_unclear": (
        "人物を特定する工程", "人物を確信を持って特定できませんでした",
        "人物情報を確認して訂正してください。",
    ),
    "person_name_missing": (
        "人物を特定する工程", "人物名を読み取れませんでした",
        "人物名を確認して訂正してください。",
    ),
    "image_unclear": (
        "画像の種類を判定する工程", "画像の種類を判別できませんでした",
        "再試行するか、振り分け先を訂正してください。",
    ),
}


def review_explanation(record: PersonalClipIntakeRecord) -> dict[str, str]:
    """要確認の理由を、工程・原因・現在の状態・次の対応として人が読める形で返す。

    技術コードは ``code`` に残し、画面の主表示には使わない。既存記録で
    ``review_reason`` に日本語文そのものが入っている場合は、それを原因として扱う。
    """

    code = (record.review_reason or "").strip()
    stage, cause, nxt = _REVIEW_GUIDES.get(code, ("処理工程", "", "再試行してください。"))
    if not cause:
        cause = code if (code and (any(ord(ch) > 127 for ch in code) or " " in code)) else "自動処理を完了できませんでした"
    label = (record.destination_label or "").strip()
    if record.destination_id and label and label != "要確認":
        state = (
            f"保存先の候補「{label}」は保存済みですが、確認が必要です。"
            if record.status == "needs_review"
            else f"保存済みです（{label}）。"
        )
    elif record.status in {"needs_review", "failed"}:
        state = "原本は受付台帳に保存済みです。保存先はまだ確定していません。"
    elif record.destination_id:
        state = "保存済みです。"
    else:
        state = "原本は受付台帳に保存済みです。"
    return {"code": code, "stage": stage, "cause": cause, "state": state, "next": nxt}


def serialize(record: PersonalClipIntakeRecord, *, duplicate: bool = False) -> dict[str, Any]:
    meta = dict(record.destination_meta_json or {})
    payload = {
        "id": str(record.id),
        "status": "duplicate" if duplicate else record.status,
        "route_kind": record.route_kind,
        "sub_kind": record.sub_kind or "",
        "destination_id": record.destination_id or "",
        "destination_url": record.destination_url or "",
        "destination_label": record.destination_label or "",
        "destination_meta": dict(record.destination_meta_json or {}),
        "confidence": round(float(record.confidence or 0.0), 3),
        "model_used": record.model_used or "",
        "reason": record.reason or "",
        "review_reason": record.review_reason or "",
        "review_explanation": (
            review_explanation(record) if record.status in {"needs_review", "failed"} else None
        ),
        "aoidots_chat_id": str(meta.get("aoidots_chat_id") or ""),
        "item_kind": record.item_kind,
        "original_sha256": record.original_sha256,
        "original_filename": record.original_filename or "",
        "original_mime": record.original_mime or "",
        "original_byte_size": int(record.original_byte_size or 0),
        "original_url": original_url(record.id),
        "source_label": record.source_label or "",
        "source_text": record.source_text or "",
        "extracted_text": record.extracted_text or "",
        "task_candidates": [
            {
                **dict(candidate),
                "due_hint": candidate.get("due_hint") or candidate.get("due_date") or None,
                "created_task_id": candidate.get("created_task_id") or candidate.get("task_id") or None,
            }
            if isinstance(candidate, dict) else candidate
            for candidate in (record.task_candidates_json or [])
        ],
        "correction_history": list(record.correction_history_json or []),
        "duplicate_count": int(record.duplicate_count or 0),
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }
    if duplicate:
        payload["existing_status"] = record.status
    return payload


# ---- 訂正ヒント ------------------------------------------------------------


def urls_in(text: str) -> list[str]:
    return extract_urls(text or "")


def domains_in(text: str) -> list[str]:
    result: list[str] = []
    for url in urls_in(text):
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
        if host and host not in result:
            result.append(host)
    return result


def keywords_in(text: str, limit: int = 8) -> list[str]:
    cleaned = replace_urls(text or "", lambda _: " ")
    result: list[str] = []
    for token in _TOKEN_RE.findall(cleaned):
        lowered = token.lower()
        if lowered in _STOPWORDS or lowered in result:
            continue
        result.append(lowered)
        if len(result) >= limit:
            break
    return result


def _name_tokens(filename: str) -> list[str]:
    # 連番や日付を除き、``whiteboard_a`` と ``whiteboard_b`` が同じ語になるようにする。
    stem = re.sub(r"[_\-\s0-9]+", " ", Path(filename or "").stem.lower())
    return [
        token for token in keywords_in(stem, limit=4)
        if token not in _GENERIC_NAME_TOKENS and not re.fullmatch(r"[a-f0-9\-_]{8,}", token)
    ]


def derive_hints(*, filename: str, mime: str, note: str, extracted: str) -> list[tuple[str, str]]:
    hints: list[tuple[str, str]] = [("domain", host) for host in domains_in(f"{note}\n{extracted}")[:3]]
    keywords = keywords_in(note, limit=5)
    keywords += [word for word in keywords_in(extracted, limit=5) if word not in keywords]
    hints += [("keyword", word) for word in keywords[:6]]
    hints += [("filename", token) for token in _name_tokens(filename)[:2]]
    extension = Path(filename or "").suffix.lower().lstrip(".")
    if extension not in _GENERIC_EXTENSIONS:
        hints.append(("extension", extension))
    lowered = (mime or "").lower()
    if lowered and lowered not in _GENERIC_MIMES and not lowered.startswith(_GENERIC_MIME_PREFIXES):
        hints.append(("mime", lowered))
    return list(dict.fromkeys(hints))


def _hint_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def record_hints(
    session: Any,
    *,
    owner_user_id: UUID,
    hints: Iterable[tuple[str, str]],
    route_kind: str,
    sub_kind: str,
    source_record_id: UUID,
) -> int:
    count = 0
    now = datetime.utcnow()
    for hint_type, value in hints:
        digest = _hint_hash(value)
        row = await session.scalar(
            select(PersonalClipIntakeHint).where(
                PersonalClipIntakeHint.owner_user_id == owner_user_id,
                PersonalClipIntakeHint.hint_type == hint_type,
                PersonalClipIntakeHint.hint_hash == digest,
            )
        )
        if row is None:
            row = PersonalClipIntakeHint(
                id=uuid4(), owner_user_id=owner_user_id, hint_type=hint_type, hint_hash=digest,
                route_kind=route_kind, sub_kind=sub_kind, weight=1, source_record_id=source_record_id,
                created_at=now, updated_at=now,
            )
            row.hint_value = value
            session.add(row)
        else:
            if row.route_kind == route_kind and row.sub_kind == sub_kind:
                row.weight = int(row.weight or 0) + 1
            else:
                row.route_kind, row.sub_kind, row.weight = route_kind, sub_kind, 1
            row.source_record_id = source_record_id
            row.updated_at = now
        count += 1
    await session.flush()
    return count


@dataclass(frozen=True)
class Hint:
    hint_type: str
    value: str
    route_kind: str
    sub_kind: str
    weight: int


async def load_hints(session: Any, owner_user_id: UUID) -> list[Hint]:
    rows = (
        await session.execute(
            select(PersonalClipIntakeHint)
            .where(PersonalClipIntakeHint.owner_user_id == owner_user_id)
            .order_by(PersonalClipIntakeHint.updated_at.desc())
            .limit(500)
        )
    ).scalars().all()
    return [
        Hint(row.hint_type, row.hint_value, row.route_kind, row.sub_kind or "", int(row.weight or 1))
        for row in rows
    ]


def score_hints(
    hints: Iterable[Hint], *, filename: str, mime: str, note: str, extracted: str
) -> tuple[tuple[str, str] | None, int, list[str]]:
    """当てはまるヒントを振り分け先ごとに合計し、最も強いものを返す。"""

    text = f"{note}\n{extracted}".lower()
    domains = set(domains_in(text))
    extension = Path(filename or "").suffix.lower().lstrip(".")
    name = Path(filename or "").stem.lower()
    scores: dict[tuple[str, str], int] = {}
    matched: dict[tuple[str, str], list[str]] = {}
    for hint in hints:
        if hint.hint_type == "domain":
            hit = hint.value in domains
        elif hint.hint_type == "keyword":
            hit = hint.value in text
        elif hint.hint_type == "filename":
            hit = hint.value in name
        elif hint.hint_type == "extension":
            hit = hint.value == extension
        else:
            hit = hint.value == (mime or "").lower()
        if not hit:
            continue
        key = (hint.route_kind, hint.sub_kind)
        scores[key] = scores.get(key, 0) + _HINT_STRENGTH.get(hint.hint_type, 1) * min(hint.weight, 3)
        matched.setdefault(key, []).append(f"{hint.hint_type}:{hint.value}")
    if not scores:
        return None, 0, []
    best = max(scores, key=lambda item: scores[item])
    return best, scores[best], matched[best]
