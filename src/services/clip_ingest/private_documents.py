"""Explicit intake for a user's personal document archive.

An explicitly selected archive node (or its descendant) is the opt-in.
Recognition uses the dedicated complimentary vision route when available.
No ordinary clip LLM, Jev, URL fetching or external research. Originals use the normal Docs
attachment writer. Extraction is deliberately conservative.

One original file is one child record named only by its document name.
Read values are stored as typed fields of the ``personal_document``
supertag; how reliably they were read is metadata (``読取確度``), never an
annotation in a node title or body.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from ...memory.models import DocsLibrary, DocsClipIngestKey, KnowledgeAttachment, KnowledgeNode
from ..storage_roots import StorageError, assert_no_links
from .dedupe import target_subtree
from .extract import upload_info
from .models import ClipIngestError
from .targets import resolve_explicit_target
from .writer import WritePlan

ARCHIVE_KEY = "personal_document_archive"
DOCUMENT_TAG_KEY = "personal_document"
DOC_DIGEST_KEY_TYPE = "doc_sha256"
DRIVE_REV_KEY_TYPE = "drive_rev"
CHANNEL_DRIVE = "drive"
CHANNEL_DIRECT_UPLOAD = "direct_upload"
CHANNEL_WEB_DIRECT = "web_direct"
CHANNEL_MOBILE_DIRECT = "mobile_direct"
CHANNEL_CHAT_DIRECT = "chat_direct"
DIRECT_SOURCE_CHANNELS = frozenset(
    {
        CHANNEL_DIRECT_UPLOAD,
        CHANNEL_WEB_DIRECT,
        CHANNEL_MOBILE_DIRECT,
        CHANNEL_CHAT_DIRECT,
    }
)
ALLOWED_SOURCE_CHANNELS = DIRECT_SOURCE_CHANNELS | {CHANNEL_DRIVE}


def normalize_direct_source_channel(value: str | None) -> str:
    """Validate and normalize a non-Drive direct upload entry channel."""

    if value is None:
        return CHANNEL_DIRECT_UPLOAD
    cleaned = str(value).strip()
    if not cleaned:
        return CHANNEL_DIRECT_UPLOAD
    if cleaned not in DIRECT_SOURCE_CHANNELS:
        raise ClipIngestError("個人書類の取込チャネルが不正です")
    return cleaned
CATEGORIES = {
    "receipt": "領収書・支払い",
    "contact": "名刺・連絡先",
    "medical": "医療・健康",
    "identity": "本人確認",
    "housing": "住居・契約",
    "administration": "行政・許認可",
    "other": "未分類・確認待ち",
}
# Name of a document whose kind is known but whose own title was not read.
UNREADABLE_TITLE = "書類画像"
DOCUMENT_TITLES = {
    "receipt": "領収書",
    "contact": "名刺",
    "medical": "医療書類",
    "identity": "本人確認書類",
    "housing": "住居契約書類",
    "administration": "行政・許認可書類",
    "other": UNREADABLE_TITLE,
}
RULES = (
    ("identity", ("運転免許証", "個人番号カード", "マイナンバーカード", "在留カード", "旅券", "パスポート")),
    ("medical", ("診断書", "診療明細", "医療費", "処方箋", "健康診断")),
    ("housing", ("賃貸借契約", "重要事項説明書", "入居契約", "敷金", "賃貸住宅")),
    ("receipt", ("領収書", "領収証", "収書", "レシート", "お買上", "適格請求書", "請求書", "お支払金額", "税込合計")),
    ("administration", ("許可証", "許可申請", "申請書", "届出書", "証明書")),
    ("contact", ("名刺",)),
)
# Field system keys of the ``personal_document`` supertag.
F_ISSUER = "personal_document_issuer"
F_ISSUED = "personal_document_issued"
F_RECEIPT_DATE = "personal_document_receipt_date"
F_PRINTED_DATE = "personal_document_printed_date"
F_CONTRACT_DATE = "personal_document_contract_date"
F_EXPIRY = "personal_document_expiry"
F_DUE = "personal_document_due"
F_AMOUNT = "personal_document_amount"
F_RENT = "personal_document_rent"
F_DEPOSIT = "personal_document_deposit"
F_PERIOD = "personal_document_period"
F_PROCEDURE = "personal_document_procedure"
F_SUMMARY = "personal_document_summary"
F_ACTIONS = "personal_document_actions"
F_CONFIDENCE = "personal_document_confidence"
F_RECOGNITION_NOTE = "personal_document_recognition_note"
CONFIDENCE_AI = "AI読取"
CONFIDENCE_OCR = "OCR読取"
CONFIDENCE_PARTIAL = "一部ページのみ読取"
CONFIDENCE_UNREADABLE = "判読不可"
CONFIDENCE_ORIGINAL_ONLY = "原本のみ"
FIELD_LABELS = {
    F_ISSUER: "発行元", F_ISSUED: "交付・発行日", F_RECEIPT_DATE: "領収日",
    F_PRINTED_DATE: "記載日", F_CONTRACT_DATE: "契約日", F_EXPIRY: "有効期限",
    F_DUE: "支払期日", F_AMOUNT: "金額", F_RENT: "月額賃料", F_DEPOSIT: "敷金",
    F_PERIOD: "対象期間", F_PROCEDURE: "手続き",
}
# Dates shown in a record title, most specific first.
_TITLE_DATE_KEYS = (F_RECEIPT_DATE, F_ISSUED, F_CONTRACT_DATE, F_PRINTED_DATE, F_DUE, F_EXPIRY)
# A plain date without an associated label is not an expiry or issue date.
DATE_RE = re.compile(r"(?:(令和|平成|昭和)(元|\d{1,2})|(20\d{2}|19\d{2}))[年/\.\-](\d{1,2})[月/\.\-](\d{1,2})日?")
DATE_LABELS = (
    (F_EXPIRY, ("有効期限", "有効期間満了日", "満了日", "まで有効")),
    (F_ISSUED, ("交付日", "発行日", "発行年月日", "交付年月日")),
    (F_CONTRACT_DATE, ("契約日", "契約年月日")),
    (F_RECEIPT_DATE, ("領収日", "領収年月日", "購入日")),
    (F_DUE, ("支払期日", "支払期限", "お支払期限")),
)
AMOUNT_RE = re.compile(r"(?:領収金額|お支払金額|お支払合計|ご請求金額|税込合計|(?<!小)合計)(?:金額)?[：:￥¥円金\s]*([0-9][0-9,]{0,11})(?:円|[.。]?\s*$)")
# Reading-status annotations never belong in a document name.
_ANNOTATION_RE = re.compile(
    r"[（(\[【]\s*[^（）()\[\]【】]*(?:読取|読み取り|判読|要確認|要照合|照合|候補|未確定|AI|OCR)[^（）()\[\]【】]*[）)\]】]"
)
_ANNOTATION_WORDS = ("未判読",)
_JST = timezone(timedelta(hours=9))

@dataclass(frozen=True)
class ArchiveScope:
    root_id: UUID
    selected_id: UUID
    category_id: UUID | None
    record_id: UUID | None

@dataclass(frozen=True)
class DriveSourceIdentity:
    """Read-only source identity for one Drive document revision."""

    folder_id: str
    file_id: str
    revision: str
    source_channel: str = "drive"

    def __post_init__(self) -> None:
        if self.source_channel != "drive":
            raise ClipIngestError("個人書類の取込チャネルが不正です")
        for label, value in (
            ("folder_id", self.folder_id),
            ("file_id", self.file_id),
            ("revision", self.revision),
        ):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 256
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            ):
                raise ClipIngestError(f"Drive書類の{label}が不正です")


def drive_revision_digest(user_id: UUID, identity: DriveSourceIdentity) -> str:
    """Deterministic 64-hex key for one owner + Drive file + revision.

    ``folder_id`` is validated on inspection and stored in attachment metadata,
    but omitted from the dedupe digest because Drive ``file_id`` is unique across
    folders and a folder move must not cause duplicate registration of the same
    ``(file_id, revision)``.
    """

    payload = json.dumps(
        [str(user_id), identity.source_channel, identity.file_id, identity.revision],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Extraction:
    category: str
    title: str
    # (field system_key, value): dates are YYYY-MM-DD, amounts int yen.
    fields: tuple[tuple[str, Any], ...]
    status: str
    provider: str = "local"
    model: str = "tesseract/PDF"
    # Labels whose candidates conflicted and were therefore not stored.
    ambiguous: tuple[str, ...] = ()
    # OCR coverage metadata kept separate from original-byte preservation.
    ocr_total_pages: int | None = None
    ocr_read_pages: tuple[int, ...] = ()
    ocr_unread_pages: tuple[int, ...] = ()
    ocr_coverage: str = ""

    def value(self, key: str) -> Any:
        return next((value for name, value in self.fields if name == key), None)

    def to_evidence_dict(self) -> dict[str, Any]:
        """Scalar-only representation for ``PreparedClip`` evidence."""

        return {
            "recognition_status": self.status,
            "recognition_provider": self.provider,
            "recognition_model": self.model,
            "ocr_coverage": ocr_coverage_summary(self),
            "extraction_category": self.category,
            "extraction_title": self.title,
            "extraction_fields": dict(self.fields),
            "extraction_ambiguous": list(self.ambiguous),
        }

    @classmethod
    def from_evidence_dict(cls, item: dict[str, Any] | None) -> "Extraction":
        """Reconstruct from ``PreparedClip`` evidence, failing closed if missing."""

        if not isinstance(item, dict):
            return cls(
                category="other",
                title=UNREADABLE_TITLE,
                fields=(),
                status="review",
                ocr_total_pages=None,
                ocr_read_pages=(),
                ocr_unread_pages=(),
                ocr_coverage="none",
            )
        coverage = item.get("ocr_coverage") or {}
        raw_fields = item.get("extraction_fields") or {}
        return cls(
            category=str(item.get("extraction_category") or "other"),
            title=str(item.get("extraction_title") or UNREADABLE_TITLE),
            fields=tuple(raw_fields.items()),
            status=str(item.get("recognition_status") or "review"),
            provider=str(item.get("recognition_provider") or "local"),
            model=str(item.get("recognition_model") or "tesseract/PDF"),
            ambiguous=tuple(item.get("extraction_ambiguous") or ()),
            ocr_total_pages=coverage.get("total_pages"),
            ocr_read_pages=tuple(coverage.get("read_pages") or ()),
            ocr_unread_pages=tuple(coverage.get("unread_pages") or ()),
            ocr_coverage=str(coverage.get("status") or ""),
        )


def ocr_coverage_summary(result: Extraction) -> dict[str, Any]:
    """Structured OCR coverage record (kept separate from original preservation)."""

    status = result.ocr_coverage
    if not status:
        if result.ocr_unread_pages:
            status = "partial" if result.ocr_read_pages else "none"
        elif result.status == "partial":
            status = "partial"
        elif result.status == "unsupported":
            status = "unsupported"
        elif result.status == "review":
            status = "none"
        else:
            status = "complete"
    return {
        "status": status,
        "read_pages": list(result.ocr_read_pages),
        "unread_pages": list(result.ocr_unread_pages),
        "total_pages": result.ocr_total_pages,
    }


def clean_document_title(value: str) -> str:
    """Strip reading-status annotations (（読取候補）, （判読要確認） ...)."""

    text = str(value or "")
    previous = None
    while previous != text:
        previous = text
        text = _ANNOTATION_RE.sub("", text)
    for word in _ANNOTATION_WORDS:
        text = text.replace(word, "")
    return " ".join(text.split()).strip(" ・/／:：")


def confidence(result: Extraction) -> str:
    if result.status == "unsupported":
        return CONFIDENCE_ORIGINAL_ONLY
    if result.status == "partial":
        return CONFIDENCE_PARTIAL
    if clean_document_title(result.title) in ("", UNREADABLE_TITLE) and not result.fields:
        return CONFIDENCE_UNREADABLE
    return CONFIDENCE_AI if result.provider == "openai" else CONFIDENCE_OCR


def record_fields(result: Extraction) -> dict[str, Any]:
    """Typed field values of one document record, including metadata.

    ``要点`` is composed only from values actually read into typed fields and
    ``対応事項`` only from a procedure printed on the document. Suggested
    rechecks/deadlines stay in follow-up proposals for the owner to accept,
    never mixed into these read-fact fields.
    """

    values: dict[str, Any] = {key: value for key, value in result.fields}
    values[F_CONFIDENCE] = confidence(result)
    if result.status != "unsupported":
        read_fields = {key: value for key, value in result.fields}
        parts: list[str] = []
        name = clean_document_title(result.title)
        if name and name != UNREADABLE_TITLE:
            parts.append(name)
        elif result.category != "other":
            parts.append(CATEGORIES[result.category])
        issuer = read_fields.get(F_ISSUER)
        if issuer:
            parts.append(f"発行元: {issuer}")
        for key in _TITLE_DATE_KEYS:
            when = read_fields.get(key)
            if when:
                parts.append(f"{FIELD_LABELS[key]}: {when}")
        for key in (F_AMOUNT, F_RENT, F_DEPOSIT):
            amount = read_fields.get(key)
            if amount is not None:
                parts.append(f"{FIELD_LABELS[key]}: {int(amount):,}円")
        period = read_fields.get(F_PERIOD)
        if period:
            parts.append(f"対象期間: {period}")
        # Only emit a summary when something was really read, not just a default title.
        if read_fields or (name and name != UNREADABLE_TITLE and name != DOCUMENT_TITLES.get(result.category)):
            summary = " / ".join(parts)[:200]
            if summary:
                values[F_SUMMARY] = summary
        procedure = read_fields.get(F_PROCEDURE)
        if procedure:
            values[F_ACTIONS] = f"書類に記載された手続き: {procedure}"
    notes: list[str] = []
    if result.ambiguous:
        notes.append("複数の値が読み取られたため未設定: " + "、".join(result.ambiguous))
    if result.ocr_unread_pages:
        pages_text = ", ".join(str(page) for page in result.ocr_unread_pages)
        notes.append(f"OCR未読ページあり（{pages_text}頁）。原本は別途全ページ保全")
    if notes:
        values[F_RECOGNITION_NOTE] = " / ".join(notes)
    return values


def record_title(result: Extraction | None, *, fallback_category: str, today: date | None = None) -> str:
    """``書類名 / 発行元 / 日付 / 金額`` from what was read, without hashes."""

    parts: list[str] = []
    if result is not None:
        name = clean_document_title(result.title)
        if name and name != UNREADABLE_TITLE:
            parts.append(name)
        issuer = result.value(F_ISSUER)
        if issuer:
            parts.append(str(issuer))
        when = next((result.value(key) for key in _TITLE_DATE_KEYS if result.value(key)), None)
        if when:
            parts.append(str(when))
        amount = result.value(F_AMOUNT)
        if amount is not None:
            parts.append(f"{int(amount):,}円")
    if parts:
        return " / ".join(parts)
    day = today or datetime.now(_JST).date()
    return f"{CATEGORIES.get(fallback_category, CATEGORIES['other'])}の書類 {day.isoformat()}"


def numbered_titles(names: list[str], existing: list[str]) -> list[str]:
    """Distinguish documents of the same name in one record with （1）（2）."""

    counts = Counter(names)
    counters: dict[str, int] = {}
    result = []
    for name in names:
        if name not in counters:
            pattern = re.compile(re.escape(name) + r"（(\d+)）")
            same = [title for title in existing if title == name or pattern.fullmatch(title)]
            if counts[name] == 1 and not same:
                result.append(name)
                continue
            numbers = [int(m[1]) for title in same if (m := pattern.fullmatch(title))]
            counters[name] = max([*numbers, len(same)], default=0)
        counters[name] += 1
        result.append(f"{name}（{counters[name]}）")
    return result

def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))

def _parse_date(match: re.Match[str]) -> str | None:
    era, ey, western, month, day = match.groups()
    try:
        year = int(western) if western else {"令和": 2018, "平成": 1988, "昭和": 1925}[era] + (1 if ey == "元" else int(ey))
        return date(year, int(month), int(day)).isoformat()
    except (ValueError, TypeError, KeyError):
        return None

def extract_fields(text: str, *, status: str = "success") -> Extraction:
    text = unicodedata.normalize("NFKC", text)
    compact = _compact(text)
    category = "other"
    for key, keywords in RULES:
        if any(word in compact for word in keywords):
            category = key
            break
    title = DOCUMENT_TITLES[category]
    fields: list[tuple[str, Any]] = []
    ambiguous: list[str] = []
    # Do not persist arbitrary OCR text, names, addresses, IDs, diagnoses or
    # account numbers. Persist only specifically labelled dates.
    lines = [_compact(line) for line in text.splitlines() if line.strip()]
    for label, aliases in DATE_LABELS:
        if label == F_RECEIPT_DATE and category == "receipt":
            aliases = (*aliases, "収日")
        values = set()
        for line in lines:
            for alias in aliases:
                if alias not in line:
                    continue
                tail = line.split(alias, 1)[1][:40]
                # Some expiry forms put the label after the date.
                area = (line[max(0, line.index(alias)-25):line.index(alias)] + tail) if alias == "まで有効" else tail
                match = DATE_RE.search(area)
                parsed = _parse_date(match) if match else None
                if parsed:
                    values.add(parsed)
        if len(values) == 1:
            fields.append((label, next(iter(values))))
        elif len(values) > 1:
            ambiguous.append(FIELD_LABELS[label])
    if category == "receipt":
        # A single unlabelled date is a date printed on the document, not
        # necessarily a receipt or issue date. Do not infer its purpose.
        labelled = {F_RECEIPT_DATE, F_ISSUED}
        if not any(key in labelled for key, _ in fields) and not {FIELD_LABELS[k] for k in labelled} & set(ambiguous):
            dates = {parsed for match in DATE_RE.finditer(compact) if (parsed := _parse_date(match))}
            if len(dates) == 1:
                fields.append((F_PRINTED_DATE, next(iter(dates))))
        totals = set()
        for line in text.splitlines():
            match = AMOUNT_RE.search(_compact(line))
            if match:
                try:
                    value = int(match[1].replace(",", ""))
                    if 0 <= value < 100_000_000:
                        totals.add(value)
                except ValueError:
                    pass
        if len(totals) == 1:
            fields.append((F_AMOUNT, next(iter(totals))))
        elif len(totals) > 1:
            ambiguous.append(FIELD_LABELS[F_AMOUNT])
    if (len(compact) < 12 or (category == "other" and not fields)) and status == "success":
        status = "review"
    return Extraction(category, title, tuple(fields), status, ambiguous=tuple(ambiguous))

def _ocr(image: Any, language: str = "script/Japanese") -> str:
    from PIL import ImageOps
    exe = shutil.which("tesseract")
    if exe is None:
        raise RuntimeError("tesseract unavailable")
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((2200, 2200))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    result = subprocess.run(
        [exe, "stdin", "stdout", "-l", language, "--psm", "6"],
        input=stream.getvalue(), capture_output=True, check=True, timeout=25,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.stdout.decode("utf-8", errors="replace")

def _recognize_image(image: Any) -> Extraction:
    # The script-specific Japanese model tends to preserve kanji where
    # the bilingual model substitutes Latin glyphs. Fall back to jpn if
    # the script model is missing or the first pass has little evidence.
    try:
        primary = extract_fields(_ocr(image, "script/Japanese"))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        primary = extract_fields("", status="review")
    if primary.category != "other" and primary.fields:
        return primary
    try:
        alternate = extract_fields(_ocr(image, "jpn"))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return primary
    # Use one pass rather than combine possibly contradictory readings.
    def score(result: Extraction):
        return (len(result.fields), result.category != "other", result.status == "success")
    return alternate if score(alternate) > score(primary) else primary

def analyze_document(path: Path, mime: str) -> Extraction:
    """Bounded offline extraction; failures retain the original for review."""
    try:
        from PIL import Image
        if mime.startswith("image/"):
            with Image.open(path) as image:
                frames = max(1, int(getattr(image, "n_frames", 1)))
                if image.width * image.height > 50_000_000:
                    return replace(
                        extract_fields("", status="review"),
                        ocr_total_pages=frames,
                        ocr_read_pages=(),
                        ocr_unread_pages=tuple(range(1, frames + 1)),
                        ocr_coverage="none",
                    )
                recognized = _recognize_image(image)
                if recognized.status != "success":
                    return replace(
                        recognized,
                        ocr_total_pages=frames,
                        ocr_read_pages=(),
                        ocr_unread_pages=tuple(range(1, frames + 1)),
                        ocr_coverage="none",
                    )
                # Only the first frame of a multi-page TIFF is read.
                return replace(
                    recognized,
                    ocr_total_pages=frames,
                    ocr_read_pages=(1,),
                    ocr_unread_pages=tuple(range(2, frames + 1)),
                    ocr_coverage="partial" if frames > 1 else "complete",
                )
        if mime == "application/pdf":
            import fitz
            chunks = []
            read_pages: list[int] = []
            unread_pages: list[int] = []
            with fitz.open(path) as doc:
                total_pages = len(doc)
                if doc.needs_pass:
                    return replace(
                        extract_fields("", status="review"),
                        ocr_total_pages=total_pages,
                        ocr_read_pages=(),
                        ocr_unread_pages=tuple(range(1, total_pages + 1)),
                        ocr_coverage="none",
                    )
                scanned = 0
                for page_no in range(total_pages):
                    page_number = page_no + 1
                    if page_no >= 6:
                        unread_pages.append(page_number)
                        continue
                    page = doc[page_no]
                    text = page.get_text()[:20_000]
                    if len(_compact(text)) < 20:
                        if scanned >= 3:
                            unread_pages.append(page_number)
                            continue
                        scale = min(2, 1800 / max(page.rect.width, page.rect.height, 1))
                        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                        with Image.open(io.BytesIO(pix.tobytes("png"))) as image:
                            try:
                                text = _ocr(image, "script/Japanese")
                            except (OSError, RuntimeError, subprocess.SubprocessError):
                                try:
                                    text = _ocr(image, "jpn")
                                except (OSError, RuntimeError, subprocess.SubprocessError):
                                    unread_pages.append(page_number)
                                    continue
                        scanned += 1
                        # Empty or near-empty OCR output on a scanned page is unread.
                        if len(_compact(text)) < 12:
                            unread_pages.append(page_number)
                            continue
                    read_pages.append(page_number)
                    chunks.append(text)
            if not read_pages:
                coverage = "none"
                status = "review"
            elif unread_pages:
                coverage = "partial"
                status = "partial"
            else:
                coverage = "complete"
                status = "success"
            extracted = extract_fields("\n".join(chunks), status=status)
            if extracted.status == "review" and coverage == "complete":
                coverage = "none"
            return replace(
                extracted,
                ocr_total_pages=total_pages,
                ocr_read_pages=tuple(read_pages),
                ocr_unread_pages=tuple(unread_pages),
                ocr_coverage=coverage,
            )
    except Exception:  # malformed input / unavailable local OCR: retain original only
        return replace(
            extract_fields("", status="review"),
            ocr_total_pages=None,
            ocr_read_pages=(),
            ocr_unread_pages=(),
            ocr_coverage="none",
        )
    return replace(extract_fields("", status="unsupported"), ocr_coverage="unsupported")


def pdf_page_content_hashes(data_or_path: bytes | Path) -> tuple[str, ...] | None:
    """Compute per-page PDF content stream SHA-256 hashes in page order."""

    import fitz

    try:
        doc = (
            fitz.open(stream=data_or_path, filetype="pdf")
            if isinstance(data_or_path, (bytes, bytearray))
            else fitz.open(data_or_path)
        )
    except Exception as exc:
        raise ClipIngestError("個人書類のPDF原本を読み取れません") from exc
    with doc:
        if not doc.is_pdf or len(doc) <= 0:
            raise ClipIngestError("個人書類のPDF原本が不正です")
        if doc.needs_pass:
            return None
        return tuple(hashlib.sha256(page.read_contents()).hexdigest() for page in doc)


def verify_preserved_original(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
    mime_type: str,
    expected_pdf_page_hashes: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Re-read a stored original file from disk and verify bytes and structure.

    Reuses the Album Inbox re-read verification discipline (no symlinks/links,
    size check on lstat + open fd, streaming SHA-256) independently of OCR.
    """

    try:
        checked = assert_no_links(path)
        info = checked.lstat()
    except (StorageError, OSError) as exc:
        raise ClipIngestError("個人書類の原本再読検証に失敗しました") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
        raise ClipIngestError("個人書類の原本サイズが一致しません")
    try:
        with checked.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size != expected_size:
                raise ClipIngestError("個人書類の原本サイズが再読中に変化しました")
            actual_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    except ClipIngestError:
        raise
    except OSError as exc:
        raise ClipIngestError("個人書類の原本を再読できません") from exc
    if actual_sha256 != str(expected_sha256).lower():
        raise ClipIngestError("個人書類の原本SHA-256が一致しません")

    result: dict[str, Any] = {
        "status": "verified",
        "reread_verified": True,
        "sha256": actual_sha256,
        "size_bytes": expected_size,
        "file_page_count": 1,
        "page_order_verified": True,
        "text_layer_preserved": None,
    }
    if mime_type == "application/pdf":
        try:
            import fitz

            with fitz.open(checked) as doc:
                if not doc.is_pdf or len(doc) <= 0:
                    raise ValueError("invalid pdf")
                result["file_page_count"] = len(doc)
                if doc.needs_pass:
                    result["page_order_verified"] = False
                    result["text_layer_preserved"] = None
                else:
                    page_hashes = tuple(
                        hashlib.sha256(page.read_contents()).hexdigest() for page in doc
                    )
                    if expected_pdf_page_hashes is not None and page_hashes != expected_pdf_page_hashes:
                        raise ClipIngestError("個人書類のPDFページ順序・内容が一致しません")
                    result["pdf_page_hashes"] = list(page_hashes)
                    result["pdf_verified"] = True
                    result["text_layer_preserved"] = any(
                        bool(page.get_text().strip()) for page in doc
                    )
        except ClipIngestError:
            raise
        except Exception as exc:
            if expected_pdf_page_hashes is not None:
                raise ClipIngestError("個人書類のPDF原本を再読検証できません") from exc
            # Byte integrity is already verified above; retain damaged manual PDFs for review.
            result["pdf_verified"] = False
            result["page_order_verified"] = False
    elif mime_type.startswith("image/"):
        try:
            from PIL import Image

            with Image.open(checked) as image:
                image.verify()
            result["image_verified"] = True
        except Exception:
            # Byte integrity is already verified above; retain unreadable images for review.
            result["image_verified"] = False
    return result


def extract_deadline_proposals(
    extractions: list[Extraction],
    *,
    topic_id: UUID,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Build printed-deadline and recheck proposals only from complete OCR reads.

    Reuses ``PersonalDraftService``'s public ``normalize_proposal`` schema
    validation without forging ``user_action_actor`` or ``owner_explicit_text_v1``
    manual evidence. Never creates a deadline or recheck suggestion when ANY
    page in the document has partial, none, or unsupported OCR coverage, or when
    multiple pages yield conflicting dates for the same field.
    """

    # edition:personal begin personal
    from ..personal_draft_service import normalize_proposal

    if not extractions:
        return []

    # Whole-document fail-closed check: if ANY page/file in the document has
    # incomplete OCR coverage or unread pages, never emit deadline/recheck proposals.
    coverages = [ocr_coverage_summary(result) for result in extractions]
    for result, coverage in zip(extractions, coverages):
        if (
            coverage["status"] != "complete"
            or result.status != "success"
            or bool(coverage["unread_pages"])
        ):
            return []

    # Collect per-field candidates across all pages and suppress cross-page conflicts.
    field_dates: dict[str, set[str]] = {}
    ambiguous_labels: set[str] = set()
    for result in extractions:
        ambiguous_labels.update(result.ambiguous)
        for field_key in (F_EXPIRY, F_DUE):
            raw_date = result.value(field_key)
            if isinstance(raw_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
                field_dates.setdefault(field_key, set()).add(raw_date)

    reference_day = today or datetime.now(_JST).date()
    proposals: list[dict[str, Any]] = []
    emitted: set[str] = set()
    for page_idx, (result, coverage) in enumerate(zip(extractions, coverages), 1):
        for field_key, margin_days, reason, action in (
            (F_EXPIRY, 7, "有効期限の1週間前に更新の要否を確認するため", "更新の要否を確認する"),
            (F_DUE, 1, "支払期日の前日に支払い状況を確認するため", "支払い状況を確認する"),
        ):
            label = FIELD_LABELS[field_key]
            if field_key in emitted or label in ambiguous_labels:
                continue
            dates_for_field = field_dates.get(field_key, set())
            if len(dates_for_field) != 1:
                continue
            raw_date = result.value(field_key)
            if not isinstance(raw_date, str) or raw_date not in dates_for_field:
                continue
            try:
                due = date.fromisoformat(raw_date)
            except ValueError:
                continue
            emitted.add(field_key)
            doc_name = clean_document_title(result.title) or DOCUMENT_TITLES.get(result.category, UNREADABLE_TITLE)
            proposal_label = f"{doc_name}（{label}）"[:120]
            evidence_text = f"{proposal_label}: {raw_date}"
            subject_key = f"doc_{topic_id.hex[:16]}_{field_key.removeprefix('personal_document_')}"
            draft_proposal = normalize_proposal(
                {
                    "kind": "deadline",
                    "data": {
                        "subject_key": subject_key,
                        "due_date": raw_date,
                        "label": proposal_label,
                    },
                }
            )
            recheck_suggestion: dict[str, str] | None = None
            if (due - reference_day).days > margin_days:
                recheck_suggestion = {
                    "kind": "suggested_recheck",
                    "date": (due - timedelta(days=margin_days)).isoformat(),
                    "reason": reason,
                    "action": action,
                    "evidence_label": label,
                    "printed_date": raw_date,
                }
            proposals.append(
                {
                    "page_index": page_idx,
                    "field_key": field_key,
                    "field_label": label,
                    "provenance": "ocr_candidate",
                    "requires_owner_confirmation": True,
                    "effective_ledger_change": False,
                    "printed_deadline": {
                        "kind": "printed_deadline",
                        "date": raw_date,
                        "evidence_text": evidence_text,
                        "draft_proposal": draft_proposal,
                    },
                    "recheck_suggestion": recheck_suggestion,
                    "ocr_coverage": coverage,
                }
            )
    return proposals
    # edition:personal end personal
    return []

async def archive_scope(session: Any, *, user_id: UUID, target_node_id: UUID | None) -> ArchiveScope | None:
    if target_node_id is None:
        return None
    target_node_id = UUID(str(target_node_id))
    chain = []
    node = await session.get(KnowledgeNode, target_node_id)
    seen = set()
    while node is not None:
        node_id = getattr(node, "id", None)
        if node_id is None:
            return None
        if node_id in seen or len(chain) >= 128:
            raise ClipIngestError("書類の保存先の階層が不正です")
        seen.add(node_id)
        chain.append(node)
        if getattr(node, "system_key", None) == ARCHIVE_KEY:
            library = await session.get(DocsLibrary, node.docs_library_id)
            if library is None or library.library_type != "personal" or library.owner_user_id != user_id:
                raise ClipIngestError("個人書類は所有者のみ取り込めます")
            if any(n.docs_library_id != node.docs_library_id or n.archived_at is not None or n.project_id is not None for n in chain):
                raise ClipIngestError("個人書類の保存先が無効です")
            ordered = list(reversed(chain))
            return ArchiveScope(node.id, target_node_id, ordered[1].id if len(ordered)>1 else None, ordered[2].id if len(ordered)>2 else None)
        parent_id = getattr(node, "parent_id", None)
        if parent_id is None:
            break
        node = await session.get(KnowledgeNode, parent_id)
    return None

def document_digest(infos: list[dict[str, Any]]) -> str:
    """Deterministic whole-document SHA-256 over ordered page SHA-256s."""

    payload = "\n".join(
        [f"pages={len(infos)}", *(f"{index}:{info['sha256']}" for index, info in enumerate(infos))]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _is_different_drive_revision(
    session: Any,
    topic_id: UUID,
    source_identity: DriveSourceIdentity,
) -> bool:
    """Return True if *topic_id* already represents a different Drive revision of the same file_id."""

    metas = (
        await session.execute(
            select(KnowledgeAttachment.attachment_metadata)
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeAttachment.node_id)
            .where(
                KnowledgeNode.parent_id == topic_id,
                KnowledgeNode.archived_at.is_(None),
            )
        )
    ).scalars().all()
    for meta in metas:
        if not isinstance(meta, dict):
            continue
        if (
            meta.get("source_channel") == CHANNEL_DRIVE
            and meta.get("source_file_id") == source_identity.file_id
            and meta.get("source_revision") not in (None, "", source_identity.revision)
        ):
            return True
        for receipt in meta.get("intake_receipts") or []:
            if (
                isinstance(receipt, dict)
                and receipt.get("channel") == CHANNEL_DRIVE
                and receipt.get("source_file_id") == source_identity.file_id
                and receipt.get("source_revision") not in (None, "", source_identity.revision)
            ):
                return True
    return False


async def prepare_private_document(*, read_scope: Any, user_id: UUID, scope: ArchiveScope, uploads: list[Any], source: str = "", skip_recognition: bool = False, config: Any = None, session_context: Any = None, project_metadata: Any = None, source_identity: DriveSourceIdentity | None = None, source_channel: str | None = None):
    from .pipeline import PreparedClip

    if not uploads:
        raise ClipIngestError("個人書類の取り込みには写真またはPDFを添付してください")
    if source_identity is not None and scope.record_id is not None:
        raise ClipIngestError("Drive書類の取り込み先はアーカイブまたはカテゴリを指定してください")
    # One selection is one document (possibly several pages).
    resolved_channel = (
        source_identity.source_channel
        if source_identity is not None
        else normalize_direct_source_channel(source_channel)
    )
    infos = [upload_info(upload, source=ARCHIVE_KEY) for upload in uploads]
    for info in infos:
        info["generation_metadata"] = {}
        info["source_channel"] = resolved_channel
        if source_identity is not None:
            info["source_folder_id"] = source_identity.folder_id
            info["source_file_id"] = source_identity.file_id
            info["source_revision"] = source_identity.revision
    doc_digest = document_digest(infos)
    rev_digest = drive_revision_digest(user_id, source_identity) if source_identity is not None else None
    is_single_file = len(infos) == 1
    page_hashes = {info["sha256"] for info in infos}
    async with read_scope() as session:
        # Resolve explicit ACL again and use the archive subtree for duplicate lookup.
        root_target = await resolve_explicit_target(session, user_id=user_id, target_node_id=scope.root_id)
        selected = await resolve_explicit_target(session, user_id=user_id, target_node_id=scope.selected_id)
        tree = target_subtree(root_target.docs_library_id, [scope.root_id], name="private_document_lookup")
        matched: set[UUID] = set()
        matched_by_doc_digest = False
        matched_by_drive_rev = False
        if scope.record_id is None:
            from sqlalchemy import and_, or_

            if rev_digest is not None:
                # Drive revision intake keys on (owner, folder, file_id, revision)
                # and also checks whole-document doc_sha256 for cross-entry dedupe
                # (direct upload <-> Drive), while keeping new revisions of the
                # same Drive file_id as separate records.
                conditions = [
                    and_(
                        DocsClipIngestKey.key_type == DRIVE_REV_KEY_TYPE,
                        DocsClipIngestKey.key_hash == rev_digest,
                    ),
                    and_(
                        DocsClipIngestKey.key_type == DOC_DIGEST_KEY_TYPE,
                        DocsClipIngestKey.key_hash == doc_digest,
                    ),
                ]
            else:
                conditions = [
                    and_(
                        DocsClipIngestKey.key_type == DOC_DIGEST_KEY_TYPE,
                        DocsClipIngestKey.key_hash == doc_digest,
                    )
                ]
                # For multi-page documents, never merge solely on an individual page hash
                # (two distinct documents may share an identical cover page).
                if is_single_file:
                    conditions.append(
                        and_(
                            DocsClipIngestKey.key_type == "sha256",
                            DocsClipIngestKey.key_hash.in_(page_hashes),
                        )
                    )
            rows = (await session.execute(
                select(DocsClipIngestKey.topic_node_id, DocsClipIngestKey.key_type)
                .join(tree, DocsClipIngestKey.topic_node_id == tree.c.id)
                .where(
                    DocsClipIngestKey.docs_library_id == root_target.docs_library_id,
                    or_(*conditions),
                )
            )).all()
            if rev_digest is not None:
                drive_rev_topics = {row[0] for row in rows if row[1] == DRIVE_REV_KEY_TYPE}
                if drive_rev_topics:
                    matched = drive_rev_topics
                    matched_by_drive_rev = True
                    matched_by_doc_digest = False
                else:
                    doc_topics = {row[0] for row in rows if row[1] == DOC_DIGEST_KEY_TYPE}
                    eligible: set[UUID] = set()
                    for candidate_id in doc_topics:
                        if not await _is_different_drive_revision(session, candidate_id, source_identity):
                            eligible.add(candidate_id)
                    matched = eligible
                    matched_by_doc_digest = bool(eligible)
                    matched_by_drive_rev = False
            else:
                matched = {row[0] for row in rows}
                matched_by_doc_digest = any(row[1] == DOC_DIGEST_KEY_TYPE for row in rows)
                matched_by_drive_rev = any(row[1] == DRIVE_REV_KEY_TYPE for row in rows)
        if len(matched) > 1:
            raise ClipIngestError("複数の既存書類に一致しました。書類を分けて取り込んでください")
        existing_id = scope.record_id or next(iter(matched), None)
        existing = await session.get(KnowledgeNode, existing_id) if existing_id else None
        if existing_id and (existing is None or existing.archived_at is not None):
            raise ClipIngestError("既存書類を確認できません")
        if existing and matched_by_drive_rev:
            stored_metas = (await session.execute(
                select(KnowledgeAttachment.attachment_metadata)
                .join(KnowledgeNode, KnowledgeNode.id == KnowledgeAttachment.node_id)
                .where(
                    KnowledgeNode.parent_id == existing.id,
                    KnowledgeNode.archived_at.is_(None),
                )
            )).scalars().all()
            stored_doc_digests = {
                str(meta.get("document_sha256"))
                for meta in stored_metas
                if isinstance(meta, dict) and meta.get("document_sha256")
            }
            if stored_doc_digests != {doc_digest}:
                raise ClipIngestError("同一ファイルID・版の書類内容が既存記録と一致しません")
        known = set()
        if existing and scope.record_id is not None:
            known = set((await session.execute(
                select(DocsClipIngestKey.key_hash).where(
                    DocsClipIngestKey.topic_node_id == existing.id,
                    DocsClipIngestKey.key_type == "sha256",
                )
            )).scalars().all())
        categories = (await session.execute(select(KnowledgeNode).where(
            KnowledgeNode.parent_id == scope.root_id, KnowledgeNode.archived_at.is_(None)
        ))).scalars().all()
        category_ids = {str(n.system_key).split(":")[-1]: n.id for n in categories if str(n.system_key or "").startswith(ARCHIVE_KEY+":")}
        existing_title = existing.title if existing else None
        existing_updated = existing.updated_at if existing else None
        existing_child_titles: list[str] = []
        if existing:
            existing_child_titles = [str(title or "") for title in (await session.execute(
                select(KnowledgeNode.title).where(
                    KnowledgeNode.parent_id == existing.id, KnowledgeNode.archived_at.is_(None),
                )
            )).scalars().all()]

    # Recognize only new files via the dedicated guarded route.
    new_uploads = []
    new_infos = []
    is_exact_duplicate = bool(
        existing_id and scope.record_id is None and (matched_by_drive_rev or matched_by_doc_digest or is_single_file)
    )
    if is_exact_duplicate:
        # Exact document-level or Drive-revision duplicate: do not re-analyze or append pages.
        pass
    elif scope.record_id is None:
        # New document creation preserves every page in exact order (even if two
        # pages inside the same document have identical bytes, such as blank pages).
        new_uploads = list(uploads)
        new_infos = list(infos)
    else:
        for upload, info in zip(uploads, infos):
            if info["sha256"] in known:
                continue
            known.add(info["sha256"])
            new_uploads.append(upload)
            new_infos.append(info)
    for page_index, info in enumerate(new_infos, 1):
        info["document_sha256"] = doc_digest
        if scope.record_id is not None:
            info["page_index"] = len(existing_child_titles) + page_index
        else:
            info["page_index"] = page_index
            info["page_count"] = len(infos)
    if scope.record_id is not None:
        keys: set[tuple[str, str]] = {("sha256", info["sha256"]) for info in new_infos}
    elif rev_digest is not None:
        keys = {(DRIVE_REV_KEY_TYPE, rev_digest), (DOC_DIGEST_KEY_TYPE, doc_digest)}
    elif is_single_file:
        keys = {("sha256", infos[0]["sha256"]), (DOC_DIGEST_KEY_TYPE, doc_digest)}
    else:
        keys = {(DOC_DIGEST_KEY_TYPE, doc_digest)}
    gate = asyncio.Semaphore(3)
    async def analyze(upload, info):
        if skip_recognition:
            return replace(extract_fields("", status="unsupported"), ocr_coverage="unsupported")
        async with gate:
            # edition:personal begin free-team
            if config is not None:
                from .document_vision import recognize_document
                try:
                    return await recognize_document(Path(upload.payload_path), info["mime_type"], config=config, user_id=user_id, session_context=session_context, project_metadata=project_metadata)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Fail closed on quota/egress/API errors; retain the original
                    # and mark a local OCR fallback, never use a paid provider.
                    local = await asyncio.to_thread(analyze_document, Path(upload.payload_path), info["mime_type"])
                    fallback_coverage = "none" if local.ocr_coverage == "complete" else local.ocr_coverage
                    return replace(
                        local,
                        status="review",
                        model="tesseract/PDF (OpenAI unavailable)",
                        ocr_coverage=fallback_coverage,
                    )
            # edition:personal end free-team
            return await asyncio.to_thread(analyze_document, Path(upload.payload_path), info["mime_type"])
    results = await asyncio.gather(*(analyze(u, i) for u, i in zip(new_uploads,new_infos)))
    recognized = {r.category for r in results if r.category != "other"}
    category = next(iter(recognized)) if len(recognized)==1 else "other"
    if existing_id:
        target = root_target
    else:
        category_id = scope.category_id or category_ids.get(category) or category_ids.get("other")
        async with read_scope() as session:
            target = await resolve_explicit_target(session, user_id=user_id, target_node_id=category_id or scope.root_id)
    selected_category = next((k for k, v in category_ids.items() if v == scope.category_id), None) if scope.category_id else None
    lead_result = next((r for r in results if r.category == category), results[0] if results else None)
    title = existing_title or record_title(lead_result, fallback_category=selected_category or category)
    names = numbered_titles(
        [clean_document_title(result.title) or UNREADABLE_TITLE for result in results],
        existing_child_titles,
    )
    items = []
    warnings = []
    evidence = {}
    for index, (upload, info, result, name) in enumerate(zip(new_uploads,new_infos,results,names),1):
        if result.status != "success":
            warnings.append(f"{index}件目の書類（{name}）は読取範囲または精度を確認してください")
        # One original file = one record named by its document name; the
        # read values and their reliability are typed fields, not text rows.
        items.append({
            "type":"image","upload_id":info["upload_id"],"caption":name,
            "supertag_system_key":DOCUMENT_TAG_KEY,"field_values":record_fields(result),
        })
        evidence[info["upload_id"]] = result.to_evidence_dict()
    if len(recognized)>1:
        warnings.append("種類の異なる書類が含まれている可能性があります")
    # The user may enter an optional note; keep it verbatim and never fetch URLs from it.
    # Never append a note mutation onto an idempotent duplicate replay.
    note = source.replace("\r\n", "\n").replace("\r", "\n")
    if not is_exact_duplicate and note.strip():
        items.append({"type":"verbatim","kind":"quote","label":"利用者メモ","source_id":"source:0","start_line":1,"end_line":len(note.split("\n"))})
    intake_source_meta: dict[str, str] = {}
    if source_identity is not None:
        intake_source_meta = {
            "source_folder_id": source_identity.folder_id,
            "source_file_id": source_identity.file_id,
            "source_revision": source_identity.revision,
        }
    plan=WritePlan(
        target=target,mode="append" if existing_id else "create",title=title,
        lead="",
        items=items,urls=[],sources={"source:0":note} if note.strip() else {},keys=keys,existing_topic_id=existing_id,
        archive_root_id=scope.root_id,
        existing_updated_at=existing_updated,upload_info={i["upload_id"]:i for i in infos},
        evidence=evidence,source_refs=[],
        intake_channel=resolved_channel,
        intake_source_meta=intake_source_meta,
    )
    return PreparedClip(write_plan=plan,uploads=uploads,preview_upload_ids=[],fetch_results=[],
        supplemental_sources=[],attachment_evidence=list(evidence.values()),input_urls=[],
        decision_engine="none",model_tier="none",preview_used=False,
        supertag_name=None,unconfirmed=warnings)
