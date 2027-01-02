"""投入物を一つの振り分け先へ分類する。

利用者の一言と画像の生成情報のような確かな根拠を先に使い、足りない時だけモデルに読ませる。
過去の訂正から作ったヒントは最後に重ねる。モデルへ渡す内容は伏せ字にしない。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import mimetypes
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Protocol

from ...llm.text_records import bounded_lines, log_dropped, read_records, split_columns
from ..clip_ingest.extract import TEXT_UPLOAD_MIMES, TEXT_UPLOAD_SUFFIXES, decode_text_bytes
from ..personal_finance_receipt_parser import parse_receipt_text
from .ledger import CONFIDENCE_THRESHOLD, Hint, score_hints, urls_in

logger = logging.getLogger(__name__)

ROUTES = ("finance_receipt", "person", "contract", "purchase", "docs", "files")

_TEXT_SUFFIXES = TEXT_UPLOAD_SUFFIXES
_TEXT_FILE_MIMES = TEXT_UPLOAD_MIMES
_DATA_TEXT_SUFFIXES = {
    ".csv", ".tsv", ".json", ".jsonl", ".ndjson",
    ".yaml", ".yml", ".xml", ".ini", ".cfg", ".conf", ".toml",
    ".html", ".htm", ".sql",
}
_DATA_TEXT_MIMES = {
    "text/csv", "text/tab-separated-values",
    "application/json", "application/x-ndjson", "application/jsonl",
    "application/x-yaml", "text/yaml",
    "application/xml", "text/xml",
    "application/toml", "text/html",
}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".heic", ".heif", ".tif", ".tiff"}
_VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
_AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".flac", ".amr"}
MAX_TEXT_CHARS = 20_000

_SAMPLE_RE = re.compile(r"作例|サンプル|参考(画像|用|にし)?|プロンプト|生成(の|用)?参考|sample", re.IGNORECASE)
_FAVORITE_RE = re.compile(r"お気に入り|好み|推し|favorite|fav\b", re.IGNORECASE)
_RECEIPT_RE = re.compile(r"レシート|領収[書証]|請求[書額]?|明細|receipt|invoice", re.IGNORECASE)
_RECEIPT_STRONG_RE = re.compile(r"合\s*計|お会計|お買上|お預り|お釣|税込|内消費税|領収|ご請求金額|支払金額")
_DOCUMENT_RE = re.compile(r"通知|契約|証明書|保険|年金|納税|確定申告|診断書|申込書|見積|お知らせ|源泉徴収")
_BUSINESS_CARD_RE = re.compile(r"名刺|business\s*card", re.IGNORECASE)
_CONTRACT_RE = re.compile(
    r"サブスク|サブスクリプション|月額|年額|定期購読|会員費|利用料金|更新日|解約条件|解約手続き|契約先|契約内容",
    re.IGNORECASE,
)
_PURCHASE_RE = re.compile(
    r"家電購入|購入品|保証期限|保証期間|メーカー保証|型番|シリアル番号|を購入した|を買った",
    re.IGNORECASE,
)

_HONORIFIC = r"(?:さん|氏|くん|君|ちゃん|様)"
_NAME = (
    r"(?:[一-龠々ヶ]{1,4}(?:[ 　]?[一-龠々ァ-ヶぁ-ん]{1,4})??|[ァ-ヶー]{2,12}|[A-Z][a-z]+(?:[ ][A-Z][a-z]+)?)"
)
_PERSON_RE = re.compile(rf"(?P<name>{_NAME}){_HONORIFIC}")
_CASUAL_PERSON_RE = re.compile(
    r"(?:^|[\s、。「『（(])(?P<name>[一-龠々ァ-ヶぁ-んA-Za-z0-9_・]{1,20})(?:って人|という人|っていう人|って方|という方)"
)
_NOT_NAMES = {
    "皆", "客", "お客", "何", "誰", "店員", "母", "父", "奥", "神", "王", "貴", "各位", "担当者",
    "この", "その", "あの", "どの", "私", "僕", "俺", "自分", "人", "方",
}
_LABEL_NAME_RE = re.compile(r"^(?:氏名|名前|人物)\s*[:：]\s*(?P<value>.+)$", re.MULTILINE)
_LABEL_COMPANY_RE = re.compile(r"^(?:会社名?|所属|勤務先)\s*[:：]\s*(?P<value>.+)$", re.MULTILINE)
_LABEL_ROLE_RE = re.compile(r"^(?:役職|職種|肩書き?)\s*[:：]\s*(?P<value>.+)$", re.MULTILINE)
_LABEL_RELATION_RE = re.compile(r"^(?:関係|間柄)\s*[:：]\s*(?P<value>.+)$", re.MULTILINE)
_LABEL_CHANNEL_RE = re.compile(r"^(?:接点|出会い|経路|チャンネル)\s*[:：]\s*(?P<value>.+)$", re.MULTILINE)
_LABEL_CONTACT_RE = re.compile(r"^(?:連絡先|メール|電話|ID)\s*[:：]\s*(?P<value>.+)$", re.MULTILINE)

_CHANNEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Discord", re.compile(r"(?<![A-Za-z0-9])discord(?![A-Za-z0-9])|ディスコード", re.IGNORECASE)),
    ("X", re.compile(r"(?<![A-Za-z0-9])X(?![A-Za-z0-9])|twitter|ツイッター", re.IGNORECASE)),
    ("LINE", re.compile(r"(?<![A-Za-z0-9])line(?![A-Za-z0-9])|ライン", re.IGNORECASE)),
    ("Slack", re.compile(r"(?<![A-Za-z0-9])slack(?![A-Za-z0-9])", re.IGNORECASE)),
    ("GitHub", re.compile(r"(?<![A-Za-z0-9])github(?![A-Za-z0-9])", re.IGNORECASE)),
    ("VRChat", re.compile(r"(?<![A-Za-z0-9])vrchat(?![A-Za-z0-9])", re.IGNORECASE)),
    ("仕事", re.compile(r"仕事|職場|会社|勤務|取引先|同僚|上司|部下")),
    ("学校", re.compile(r"学校|大学|高校|中学|同級生|ゼミ|研究室")),
    ("イベント", re.compile(r"オフ会|イベント|勉強会|カンファレンス|飲み会")),
)
_CONTACT_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|0\d{1,4}-\d{1,4}-\d{3,4})")

_COMPANY_SUFFIX = (
    r"(?:株式会社|合同会社|有限会社|商事|商会|銀行|大学|研究所|事務所|クリニック|病院|工業|製作所|製薬|"
    r"Inc\.?|Corp\.?|Co\.,? ?Ltd\.?|Ltd\.?|LLC|社)"
)
# 法人格が前に付く形は区切りがはっきりするため、最初に使う。
_LEGAL_COMPANY_RE = re.compile(r"(?P<company>(?:株式会社|合同会社|有限会社)[^\s、。はがをにでのへと「」()（）]{1,30})")
_COMPANY_RE = re.compile(rf"(?P<company>[^\s、。はがをにでのへと「」()（）]{{1,30}}?{_COMPANY_SUFFIX})")
# ひらがな混じりの社名を途中から切り出さないよう、直前が文字の一致は助詞の後だけ使う。
_WORK_COMPANY_RE = re.compile(
    r"(?:(?<=[はが])|(?<![ぁ-んA-Za-z0-9一-龠々ァ-ヶー]))(?P<company>[A-Za-z0-9一-龠々ァ-ヶー・&＆]{2,30})(?:で働|に勤|に勤務|勤務|に転職|に入社)"
)
_COMPANY_PREFIX_NOISE_RE = re.compile(
    r"^(?:今度|最近|来年|来月|来週|今月|今年|先日|以前|昔|現在|今は|もうすぐ|近々|新しく|改めて|ついに|いよいよ)+"
)
_WORK_RE = re.compile(r"働い|勤め|勤務|所属|転職|入社|異動|退職|担当|部署|住んで|誕生日|趣味|連絡先|電話番号|メールアドレス|好き")
_ROLE_RE = re.compile(
    r"代表取締役|社長|副社長|専務|常務|部長|次長|課長|係長|主任|マネージャー|エンジニア|デザイナー|営業|"
    r"弁護士|税理士|医師|看護師|教授|講師|代表|CTO|CEO|COO|PM"
)
_RELATION_RE = re.compile(r"元同僚|同僚|友人|友達|知り合い|知人|先輩|後輩|上司|部下|取引先|同級生|家族|親戚")
_TASK_RE = re.compile(r"まで(に)?|期限|締切|締め切り|〆切|TODO|ToDo|やること|してください|すること|要対応|提出|支払期限|予約")
_REFUSAL_RE = re.compile(
    r"(I\s?(?:can(?:'|no)t|am (?:not able|unable)|won't)|I'm (?:not able|unable)|対応できません|お手伝いできません|"
    r"お答えできません|回答できません|説明できません)",
    re.IGNORECASE,
)

ROUTE_PROMPT = """投入を分類し、読み取れた項目を1行ずつ書いてください。
route: finance_receipt(領収書・請求書・支払明細) / person(知人・名刺) / contract(契約) / purchase(購入品) / document(書類) / docs(記事・URL・メモ・画像・動画) / files(その他のファイル)
confidence: 0〜1の確信度。迷う時は0.6以下
reason: 判定理由
text: 読み取れた文字（行ごとに繰り返す）
summary: 要約
receipt: 日付 | 店名 | 合計額 | 通貨 | 分類
person: 名前 | 会社 | 役職 | 関係 | 接点 | 連絡先 | 説明 | メモ
contract: 件名 | 提供元 | 料金 | 更新日 | 解約条件
purchase: 品名 | 購入日 | 価格 | 保証期限
task: 内容 | 期限
日付はYYYY-MM-DD、不明欄は空欄。人名や金額は推測しないでください。
利用者の訂正例: {hints}
"""

PERSON_SUMMARY_PROMPT = """人物ごとに「人物: 元の名前 | 説明文」を1行ずつ書いてください。
関係・接点・会社と見分ける特徴を60字程度の1文にし、名前と資料にない情報は説明に含めません。
"""


def format_byte_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def file_fallback_summary(filename: str, mime: str, size: int) -> str:
    label = filename or "file"
    kind = (mime or "application/octet-stream").split(";")[0].strip() or "application/octet-stream"
    return f"{label} ({kind}, {format_byte_size(size)})"[:200]


def data_file_summary(text: str, filename: str = "", suffix: str = "", mime: str = "") -> str:
    ext = (suffix or Path(filename or "").suffix).lower()
    base_mime = (mime or "").split(";")[0].strip().lower()
    if ext in {".csv", ".tsv"} or base_mime in {"text/csv", "text/tab-separated-values"}:
        delimiter = "\t" if (ext == ".tsv" or base_mime == "text/tab-separated-values") else ","
        try:
            rows = [
                row for row in csv.reader(io.StringIO(text), delimiter=delimiter)
                if any(cell.strip() for cell in row)
            ]
        except csv.Error:
            rows = []
        if rows:
            header = [cell.strip() for cell in rows[0] if cell.strip()]
            cols = ", ".join(header[:10])
            if len(header) > 10:
                cols += f", ... (+{len(header) - 10})"
            data_rows = max(len(rows) - 1, 0)
            return f"列: {cols} / {data_rows}行"[:200]
    return " ".join(text.split())[:200]


class IntakeModel(Protocol):
    model_name: str

    async def complete(self, prompt: str) -> str | None: ...

    async def describe_image(self, prompt: str, data: bytes, mime: str, name: str) -> tuple[str | None, str]: ...

    async def transcribe(self, data: bytes, mime: str, name: str) -> str | None: ...


@dataclass
class IntakeItem:
    """data は原本のまま保持し、分類・Docs向け本文は source から読む。

    ``retry_instruction`` は再試行ごとの追加指示で、原本・SHA・重複判定
    には含めず、分類と文章作成のモデルへの指示としてだけ使う。
    """

    data: bytes
    filename: str = ""
    mime: str = ""
    note: str = ""
    upload_id: str = ""
    kind: str = ""
    x_posts: list[dict[str, Any]] = field(default_factory=list)
    retry_instruction: str = ""

    @property
    def directive(self) -> str:
        return (self.retry_instruction or "").strip()

    @property
    def note_with_directive(self) -> str:
        return "\n".join(part for part in (self.note, self.directive) if part)

    def instruction_block(self) -> str:
        instruction = self.directive
        if not instruction:
            return ""
        return f"再試行時の追加指示（原本には含めない）:\n{bounded_lines(instruction.splitlines(), 4000)}"

    @property
    def source(self) -> str:
        from .x_posts import expanded_source

        if self.kind != "text":
            return self.note
        return expanded_source(self.data.decode("utf-8", "replace"), self.x_posts)

    @property
    def fetch_source(self) -> str | None:
        from .x_posts import remaining_source

        return remaining_source(self.data.decode("utf-8", "replace")) if self.x_posts else None

    def __post_init__(self) -> None:
        if not self.kind:
            self.kind = detect_kind(self.data, self.filename, self.mime)
        if not self.mime:
            self.mime = mimetypes.guess_type(self.filename)[0] or (
                "text/plain" if self.kind == "text" else "application/octet-stream"
            )


@dataclass
class Classification:
    route_kind: str
    confidence: float
    reason: str
    sub_kind: str = ""
    model_used: str = "rules"
    extracted_text: str = ""
    summary: str = ""
    receipt: dict[str, Any] = field(default_factory=dict)
    persons: list[dict[str, Any]] = field(default_factory=list)
    contract: dict[str, str] = field(default_factory=dict)
    purchase: dict[str, str] = field(default_factory=dict)
    generation: dict[str, Any] = field(default_factory=dict)
    task_candidates: list[dict[str, str]] = field(default_factory=list)
    review_reason: str = ""


def detect_kind(data: bytes, filename: str, mime: str) -> str:
    suffix = Path(filename or "").suffix.lower()
    lowered = (mime or "").lower()
    if not filename and lowered.startswith("text/"):
        return "text"
    head = data[:16]
    if (
        lowered.startswith("image/") or suffix in _IMAGE_SUFFIXES
        or head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff")
        or head.startswith(b"GIF8") or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    ):
        return "image"
    if lowered.startswith("video/") or suffix in _VIDEO_SUFFIXES:
        return "video"
    if lowered.startswith("audio/") or suffix in _AUDIO_SUFFIXES:
        return "audio"
    if lowered == "application/pdf" or suffix == ".pdf" or head.startswith(b"%PDF"):
        return "pdf"
    return "file"


def generation_metadata(data: bytes, mime: str, filename: str) -> dict[str, Any]:
    """画像に埋め込まれたプロンプトなどを読む。読めなければ空。"""

    from ..clip_ingest.extract import image_metadata

    suffix = Path(filename or "").suffix or mimetypes.guess_extension(mime or "") or ".img"
    with tempfile.TemporaryDirectory(prefix="intake-meta-") as directory:
        path = Path(directory) / f"image{suffix}"
        path.write_bytes(data)
        metadata = image_metadata(path, mime or "image/png")[2]
    if metadata:
        return metadata
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            info = dict(getattr(image, "text", None) or image.info or {})
    except Exception:  # noqa: BLE001
        return {}
    raw = str(info.get("parameters") or info.get("prompt") or "").strip()
    return {"prompt": raw[:8000]} if raw else {}


def _extract_channels(text: str) -> list[str]:
    channels: list[str] = []
    match = _LABEL_CHANNEL_RE.search(text)
    if match:
        for item in re.split(r"[,、・/\s]+", match.group("value").strip()):
            val = item.strip()
            if val and val not in channels:
                channels.append(val)
    for label, pattern in _CHANNEL_PATTERNS:
        if pattern.search(text) and label not in channels:
            channels.append(label)
    return channels[:10]


def extract_persons(text: str) -> tuple[list[dict[str, Any]], float]:
    """文章から人物と所属・接点・連絡先などを取り出し、確からしさを返す。"""

    def first(pattern: re.Pattern[str]) -> str:
        match = pattern.search(text)
        return match.group("value").strip()[:120] if match else ""

    company_match = (
        _LEGAL_COMPANY_RE.search(text) or _WORK_COMPANY_RE.search(text) or _COMPANY_RE.search(text)
    )
    company = first(_LABEL_COMPANY_RE) or (company_match.group("company") if company_match else "")
    company = _COMPANY_PREFIX_NOISE_RE.sub("", company).strip()
    role_match = _ROLE_RE.search(text)
    role = first(_LABEL_ROLE_RE) or (role_match.group(0) if role_match else "")
    relation_match = _RELATION_RE.search(text)
    relation = first(_LABEL_RELATION_RE) or (relation_match.group(0) if relation_match else "")
    channels = _extract_channels(text)
    contact_match = _CONTACT_RE.search(text)
    contact = first(_LABEL_CONTACT_RE) or (contact_match.group(1) if contact_match else "")

    names: list[str] = []
    labelled = first(_LABEL_NAME_RE)
    if labelled:
        clean_labelled = re.sub(rf"{_HONORIFIC}$", "", labelled).strip()
        if clean_labelled and clean_labelled not in _NOT_NAMES:
            names.append(clean_labelled)
    for match in _CASUAL_PERSON_RE.finditer(text):
        name = re.sub(r"^(?:この|その|あの|さっきの)", "", match.group("name").strip())
        if name and name not in _NOT_NAMES and name not in names:
            names.append(name)
    for match in _PERSON_RE.finditer(text):
        name = re.sub(r"^(?:この|その|あの)", "", match.group("name").strip())
        if name and name not in _NOT_NAMES and name not in names:
            names.append(name)
    if not names:
        return [], 0.0

    persons: list[dict[str, Any]] = [
        {
            "name": name[:80],
            "company": company[:120] if index == 0 else "",
            "role": role if index == 0 else "",
            "relation": relation if index == 0 else "",
            "channels": list(channels) if index == 0 else [],
            "contact": contact[:120] if index == 0 else "",
            "memo": text.strip()[:2000],
        }
        for index, name in enumerate(names[:5])
    ]
    if labelled and (company or role or relation or channels):
        return persons, 0.95
    if company or role or _WORK_RE.search(text):
        return persons, 0.85
    if relation and channels:
        return persons, 0.85
    if relation or channels:
        return persons, 0.75
    return persons, 0.5


def extract_contract(text: str) -> dict[str, str]:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    title = lines[0][:100] if lines else ""
    price_match = re.search(r"(?:月額|年額|料金)?\s*[¥￥]?\s*([0-9,]+)\s*円(?:/[月年])?", text)
    renewal_match = re.search(r"(?:更新日|次回更新|満了日)\s*[:：]?\s*([0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}日?|毎月[0-9]{1,2}日)", text)
    cancel_match = re.search(r"(?:解約条件|解約)\s*[:：]?\s*([^\n。]{2,80})", text)
    provider_match = re.search(r"(?:契約先|サービス|提供元)\s*[:：]\s*([^\n]{1,80})", text)
    return {
        "title": title,
        "provider": provider_match.group(1).strip() if provider_match else "",
        "price": price_match.group(0).strip() if price_match else "",
        "renewal_date": renewal_match.group(1).strip() if renewal_match else "",
        "cancellation_terms": cancel_match.group(1).strip() if cancel_match else "",
    }


def extract_purchase(text: str) -> dict[str, str]:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    title = lines[0][:100] if lines else ""
    date_match = re.search(r"(?:購入日)\s*[:：]?\s*([0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}日?)", text)
    price_match = re.search(r"(?:価格|金額)?\s*[¥￥]?\s*([0-9,]+)\s*円", text)
    warranty_match = re.search(r"(?:保証期限|保証期間)\s*[:：]?\s*([^\n。]{2,80})", text)
    return {
        "title": title,
        "purchase_date": date_match.group(1).strip() if date_match else "",
        "price": price_match.group(0).strip() if price_match else "",
        "warranty_until": warranty_match.group(1).strip() if warranty_match else "",
    }


def extract_task_candidates(text: str, *, today: date | None = None) -> list[dict[str, str]]:
    today = today or date.today()
    result: list[dict[str, str]] = []
    for raw in (text or "").splitlines():
        line = raw.strip(" 　-・*")
        if not line or len(line) > 200 or not _TASK_RE.search(line):
            continue
        due = ""
        match = re.search(r"(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})日?", line)
        if match:
            year = int(match.group(1) or today.year)
            try:
                value = date(year, int(match.group(2)), int(match.group(3)))
                if not match.group(1) and (today - value).days > 180:
                    value = date(year + 1, value.month, value.day)
                due = value.isoformat()
            except ValueError:
                due = ""
        result.append({"title": line[:80], "due_date": due, "source_line": line[:200]})
        if len(result) >= 5:
            break
    return result


def receipt_from_text(text: str) -> dict[str, Any]:
    parsed = parse_receipt_text(text or "")
    values = {key: value["value"] for key, value in parsed["fields"].items()}
    if not values:
        return {}
    merchant = next(
        (line.strip()[:80] for line in (text or "").splitlines()
         if line.strip() and not re.search(r"\d{4}[-/年]|合\s*計|¥|￥|領収|レシート", line)),
        "",
    )
    return {
        "date": values.get("occurred_on", ""),
        "total_minor": values.get("amount_minor"),
        "currency": values.get("currency", ""),
        "merchant": merchant,
        "category": "",
    }


def _receipt_from_model(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    currency = str(raw.get("currency") or "JPY").upper()[:3]
    exponent = {"JPY": 0, "KRW": 0}.get(currency, 2)
    total = raw.get("total")
    minor = None
    try:
        if total not in (None, "", 0):
            minor = int(round(float(str(total).replace(",", "").replace("¥", "")) * (10**exponent)))
    except (ValueError, OverflowError):
        minor = None
    when = str(raw.get("date") or "").strip()
    try:
        when = date.fromisoformat(when).isoformat() if when else ""
    except ValueError:
        when = ""
    result = {
        "date": when,
        "total_minor": minor if minor and minor > 0 else None,
        "currency": currency,
        "merchant": str(raw.get("merchant") or "").strip()[:80],
        "category": str(raw.get("category") or "").strip()[:80],
    }
    return result if (result["total_minor"] or result["date"] or result["merchant"]) else {}


_INTAKE_FIELDS = {
    "receipt": ("date", "merchant", "total", "currency", "category"),
    "person": ("name", "company", "role", "relation", "channels", "contact", "summary", "memo"),
    "contract": ("title", "provider", "price", "renewal_date", "cancellation_terms"),
    "purchase": ("title", "purchase_date", "price", "warranty_until"),
    "task": ("title", "due_date"),
}


def _read_intake(raw: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    fields = ("route", "confidence", "reason", "text", "summary", *_INTAKE_FIELDS)
    dropped = 0
    for key, value in read_records(raw or "", fields, job="personal_clip"):
        if key == "text":
            payload[key] = "\n".join(filter(None, (payload.get(key), value)))
        elif key == "route":
            if value.casefold() in (*ROUTES, "document"):
                payload[key] = value.casefold()
            else:
                dropped += 1
        elif key in _INTAKE_FIELDS:
            names = _INTAKE_FIELDS[key]
            row = dict(zip(names, split_columns(value, len(names))))
            if key in ("person", "task"):
                if row[names[0]]:
                    payload.setdefault("persons" if key == "person" else "task_candidates", []).append(row)
                else:
                    dropped += 1
            elif any(row.values()):
                payload[key] = row
            else:
                dropped += 1
        else:
            payload[key] = value
    log_dropped("personal_clip", dropped)
    return payload


def _from_model(payload: dict[str, Any], model: IntakeModel) -> Classification | None:
    route = str(payload.get("route") or "").strip()
    mapping = {
        "finance_receipt": ("finance_receipt", ""),
        "person": ("person", ""),
        "contract": ("contract", ""),
        "purchase": ("purchase", ""),
        "document": ("files", "document"),
        "docs": ("docs", ""),
        "files": ("files", ""),
    }
    if route not in mapping:
        # An extracted record still identifies its destination if the label is absent.
        route = next((kind for field, kind in (("receipt", "finance_receipt"), ("persons", "person"),
                     ("contract", "contract"), ("purchase", "purchase")) if payload.get(field)), "")
        if not route:
            return None
    try:
        confidence = max(0.0, min(1.0, float(payload.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        log_dropped("personal_clip", 1)
        confidence = 0.0
    persons: list[dict[str, Any]] = []
    for item in (payload.get("persons") or []):
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            continue
        raw_channels = item.get("channels") or []
        if isinstance(raw_channels, str):
            raw_channels = [v.strip() for v in re.split(r"[,、・/]+", raw_channels) if v.strip()]
        persons.append({
            "name": str(item.get("name") or "").strip()[:80],
            "company": str(item.get("company") or "").strip()[:120],
            "role": str(item.get("role") or "").strip()[:120],
            "relation": str(item.get("relation") or "").strip()[:120],
            "channels": [str(c).strip()[:40] for c in raw_channels if str(c).strip()][:10] if isinstance(raw_channels, list) else [],
            "contact": str(item.get("contact") or "").strip()[:120],
            "summary": str(item.get("summary") or "").strip()[:500],
            "memo": str(item.get("memo") or "").strip()[:2000],
        })
    contract_raw = payload.get("contract") if isinstance(payload.get("contract"), dict) else {}
    contract = {
        key: str(contract_raw.get(key) or "").strip()[:200]
        for key in ("title", "provider", "price", "renewal_date", "cancellation_terms")
        if str(contract_raw.get(key) or "").strip()
    }
    purchase_raw = payload.get("purchase") if isinstance(payload.get("purchase"), dict) else {}
    purchase = {
        key: str(purchase_raw.get(key) or "").strip()[:200]
        for key in ("title", "purchase_date", "price", "warranty_until")
        if str(purchase_raw.get(key) or "").strip()
    }
    tasks = [
        {"title": str(item.get("title") or "")[:80], "due_date": str(item.get("due_date") or "")[:10],
         "source_line": str(item.get("title") or "")[:200]}
        for item in (payload.get("task_candidates") or []) if isinstance(item, dict) and item.get("title")
    ]
    return Classification(
        route_kind=mapping[route][0],
        sub_kind=mapping[route][1],
        confidence=confidence,
        reason=str(payload.get("reason") or "モデルの判定")[:400],
        model_used=model.model_name,
        extracted_text=str(payload.get("text") or "")[:MAX_TEXT_CHARS],
        summary=str(payload.get("summary") or "")[:1000],
        receipt=_receipt_from_model(payload.get("receipt")),
        persons=persons[:5],
        contract=contract,
        purchase=purchase,
        task_candidates=tasks[:5],
    )


def _explicit_intent(note: str, kind: str) -> Classification | None:
    """利用者が添えた一言で行き先が分かる場合。"""

    if not note:
        return None
    if _RECEIPT_RE.search(note) and kind in {"image", "pdf", "file"}:
        return Classification("finance_receipt", 0.95, "添えた文でレシート・請求と指定されています")
    if _BUSINESS_CARD_RE.search(note) and kind == "image":
        return Classification("person", 0.9, "添えた文で名刺と指定されています")
    if kind in {"image", "video"}:
        if _SAMPLE_RE.search(note):
            return Classification("docs", 0.95, "作例・参考メディアとして指定されています")
        if _FAVORITE_RE.search(note):
            return Classification("docs", 0.95, "お気に入り画像・動画として指定されています")
    return None


def _classify_text_rules(text: str) -> Classification:
    stripped = text.strip()
    remainder = stripped
    for url in urls_in(stripped):
        remainder = remainder.replace(url, "")
    if urls_in(stripped) and len(re.sub(r"\s", "", remainder)) < 80:
        return Classification("docs", 0.95, "URLの保存です")
    receipt = receipt_from_text(stripped)
    if receipt.get("total_minor") and _RECEIPT_STRONG_RE.search(stripped):
        confidence = 0.9 if receipt.get("date") else 0.7
        return Classification("finance_receipt", confidence, "合計金額の記載があります", receipt=receipt)
    if len(stripped) <= 600:
        persons, confidence = extract_persons(stripped)
        if persons:
            return Classification("person", confidence, "人物の情報が書かれています", persons=persons,
                                  review_reason="person_unclear" if confidence < 0.65 else "")
    if len(stripped) <= 800 and _CONTRACT_RE.search(stripped):
        return Classification("contract", 0.8, "契約・サブスクの情報です", contract=extract_contract(stripped))
    if len(stripped) <= 800 and _PURCHASE_RE.search(stripped):
        return Classification("purchase", 0.8, "購入品・家電の記録です", purchase=extract_purchase(stripped))
    if len(stripped) > 600 or urls_in(stripped):
        return Classification("docs", 0.9, "記事・メモとして保存します")
    return Classification("docs", 0.7, "文章として保存します")


def _image_bytes_for_model(data: bytes, mime: str) -> tuple[bytes, str]:
    """大きな画像はモデルへ送る前に縮める。原本は変えない。"""

    if len(data) <= 4 * 1024 * 1024 and mime in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
        return data, mime
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            image.thumbnail((2048, 2048))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=88)
        return buffer.getvalue(), "image/jpeg"
    except Exception:  # noqa: BLE001
        return data, mime


_JA_CHAR = r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff々〆ヶ]"
_JA_SPACE_RE = re.compile(rf"(?<={_JA_CHAR})[ \t\u3000]+(?={_JA_CHAR})")
_THOUSANDS_SPACE_RE = re.compile(r"(?<=\d)[ \t\u3000]*,[ \t\u3000]*(?=\d{3}(?!\d))")

_RECEIPT_TOTAL_LINE_RE = re.compile(r"合\s*計|お買上げ?計|お支払い?金額|TOTAL", re.IGNORECASE)
_RECEIPT_SUBTOTAL_LINE_RE = re.compile(r"小\s*計|sub\s*total", re.IGNORECASE)
_RECEIPT_TAX_LINE_RE = re.compile(r"消費税|内消費税|外税|内税|税額|tax", re.IGNORECASE)
_RECEIPT_DEPOSIT_LINE_RE = re.compile(r"お?預り|お?預かり", re.IGNORECASE)
_RECEIPT_CHANGE_LINE_RE = re.compile(r"お?釣[り銭]?|釣銭|change", re.IGNORECASE)
_RECEIPT_NON_ITEM_LINE_RE = re.compile(
    r"対象|TEL|電話|〒|登録番号|No\.|レジ|担当|日時|領収|レシート|ありがとう|またの|ポイント|\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}",
    re.IGNORECASE,
)
_LINE_AMOUNT_RE = re.compile(r"(?P<pre>[¥￥])?[ \t]*(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<post>[ \t]*円)?")
_AMOUNT_CONTINUES_RE = re.compile(r"^[ \t]*,[ \t]*\d|^\d")
_AMOUNT_PRECEDED_RE = re.compile(r"(?:\d[ \t]*,[ \t]*|\d|[-/:T])$", re.IGNORECASE)
_AMOUNT_UNIT_SUFFIX_RE = re.compile(r"^[ \t]*(?:%|個|点|本|枚|年|月|日|時|分|-|/)")


def normalize_ocr_text(text: str) -> str:
    """OCR結果の日本語文字間の空白と、桁区切り(コンマ後3桁のみ)の空白を詰める。改行と英単語間の空白は残す。"""

    if not text:
        return ""
    value = _THOUSANDS_SPACE_RE.sub(",", text)
    return _JA_SPACE_RE.sub("", value)


def _extract_line_amounts(line: str, *, require_currency: bool = False) -> list[int]:
    """行内の整数金額(円)候補を抽出する。崩れた桁区切りや日付・数量の断片は除外する。"""

    amounts: list[int] = []
    for match in _LINE_AMOUNT_RE.finditer(line):
        if require_currency and not (match.group("pre") or match.group("post")):
            continue
        before = line[:match.start("num")]
        after = line[match.end("num"):]
        if _AMOUNT_PRECEDED_RE.search(before):
            continue
        if _AMOUNT_CONTINUES_RE.search(after) or _AMOUNT_UNIT_SUFFIX_RE.search(after):
            continue
        raw = match.group("num").replace(",", "")
        if len(raw) > 1 and raw.startswith("0"):
            continue
        value = int(raw)
        if value >= 0:
            amounts.append(value)
    return amounts


def _corroborate_receipt_amount(text: str, total_minor: int, currency: str = "JPY") -> bool:
    """local_ocrの合計金額に、テキスト内の別根拠(b: 別行一致/お預り−お釣り、c: 品目合計/小計+税)があるか調べる。"""

    if currency != "JPY" or not total_minor or total_minor <= 0:
        return False
    subtotals: list[int] = []
    taxes: list[int] = []
    deposits: list[int] = []
    changes: list[int] = []
    items: list[int] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _RECEIPT_DEPOSIT_LINE_RE.search(line):
            vals = _extract_line_amounts(line)
            if vals:
                deposits.append(vals[-1])
            continue
        if _RECEIPT_CHANGE_LINE_RE.search(line):
            vals = _extract_line_amounts(line)
            if vals:
                changes.append(vals[-1])
            continue
        if _RECEIPT_SUBTOTAL_LINE_RE.search(line):
            vals = _extract_line_amounts(line)
            if vals:
                subtotals.append(vals[-1])
            continue
        if _RECEIPT_TAX_LINE_RE.search(line):
            vals = _extract_line_amounts(line)
            if vals:
                taxes.append(vals[-1])
            continue
        if _RECEIPT_TOTAL_LINE_RE.search(line):
            continue
        # b. 合計以外の行に同じ金額がある(現金・お支払い等)
        line_amounts = _extract_line_amounts(line)
        if total_minor in line_amounts:
            return True
        if line_amounts and not _RECEIPT_NON_ITEM_LINE_RE.search(line):
            items.append(line_amounts[-1])
    # b. 「お預り」と「お釣り」がある場合は お預り − お釣り == 合計
    if deposits and changes and (deposits[-1] - changes[-1]) == total_minor:
        return True
    # c. 小計 + 税 == 合計
    if subtotals and taxes and (subtotals[-1] + taxes[-1]) == total_minor:
        return True
    # c. 品目の合計 == 合計
    if items and sum(items) == total_minor:
        return True
    return False


def local_ocr(data: bytes) -> str:
    try:
        from PIL import Image

        from ..clip_ingest.private_documents import _ocr

        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > 50_000_000:
                return ""
            return normalize_ocr_text(_ocr(image))
    except Exception:  # noqa: BLE001 - OCRが使えない環境では空のまま扱う
        return ""


def pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:10])[:MAX_TEXT_CHARS]
    except Exception:  # noqa: BLE001
        return ""


class IntakeClassifier:
    def __init__(
        self,
        model: IntakeModel | None = None,
        *,
        ocr=local_ocr,
        skip_image_recognition: bool = False,
    ) -> None:
        self.model = model
        self.ocr = ocr
        self.skip_image_recognition = bool(skip_image_recognition)

    async def classify(self, item: IntakeItem, hints: Iterable[Hint] = ()) -> Classification:
        hints = list(hints)
        if item.kind == "image":
            result = await self._classify_image(item, hints)
        elif item.kind == "video":
            result = _explicit_intent(item.note_with_directive, "video") or Classification("docs", 0.9, "動画ファイルです")
        elif item.kind == "audio":
            result = await self._classify_audio(item, hints)
        elif item.kind == "pdf":
            result = await self._classify_pdf(item, hints)
        elif item.kind == "text":
            text = item.source
            if not item.x_posts:
                text = text[:MAX_TEXT_CHARS]
            posts = [post for post in item.x_posts if post.get("provider")]
            if any(post.get("article") for post in posts):
                result = Classification("docs", 0.9, "X記事の本文を保存します")
            elif len(posts) > 1:
                # 投稿をまたいで人物と勤務先・連絡先を関連付けない。
                parts = [_classify_text_rules(post["text"]) for post in posts]
                if all(part.route_kind == "person" and part.confidence >= 0.85 for part in parts):
                    result = Classification(
                        "person", min(part.confidence for part in parts), "投稿ごとの人物情報です",
                        persons=[person for part in parts for person in part.persons],
                    )
                else:
                    result = Classification("docs", 0.9, "複数のX投稿をまとめて保存します")
            else:
                rule_text = "\n".join([item.fetch_source or "", posts[0]["text"]]) if posts else text
                result = await self._classify_text(
                    text, hints, rule_text=rule_text, instruction=item.directive,
                )
            result.extracted_text = result.extracted_text or text
        else:
            result = await self._classify_file(item, hints)
        self._apply_hints(item, result, hints)
        if item.x_posts and not item.fetch_source and all(post["status"] == "failed" for post in item.x_posts):
            # URLだけでDocs行きとする既存ルールでは投稿内容を判定できない。
            result.confidence = 0.0
            result.reason = "X投稿の本文を取得できませんでした"
            result.review_reason = "x_fetch_failed"
        self._complete(item, result)
        if result.route_kind == "person" and any(not str(p.get("summary") or "").strip() for p in result.persons):
            await self._summarize_persons(item, result)
        return result

    async def _summarize_persons(self, item: IntakeItem, result: Classification) -> None:
        if self.model is None:
            return
        missing = [p for p in result.persons if not str(p.get("summary") or "").strip()]
        if not missing:
            return
        note = item.note_with_directive if item.kind != "text" else item.directive
        fallback_text = "\n".join(part for part in (note, result.extracted_text) if part).strip()
        entries = [
            {
                "name": str(person.get("name") or ""),
                "company": str(person.get("company") or ""),
                "role": str(person.get("role") or ""),
                "relation": str(person.get("relation") or ""),
                "channels": list(person.get("channels") or []),
                "text": bounded_lines(str(person.get("memo") or fallback_text).splitlines(), 1000),
            }
            for person in missing
        ]
        prompt = PERSON_SUMMARY_PROMPT + "\n人物情報:\n" + json.dumps(entries, ensure_ascii=False)
        try:
            raw = await self.model.complete(prompt)
        except Exception:  # noqa: BLE001 - 要約失敗時は規則の組み立てへ進む
            logger.warning("intake person summary failed", exc_info=True)
            return
        by_name: dict[str, str] = {}
        valid_items: list[str] = []
        rows = read_records(raw or "", ("人物", "person"), job="person_summary")
        for _, value in rows:
            name, summary = split_columns(value, 2)
            if summary:
                valid_items.append(summary[:500])
                if name:
                    by_name[name] = summary[:500]
        log_dropped("person_summary", len(rows) - len(valid_items))
        if not valid_items:
            return
        for person in missing:
            name = str(person.get("name") or "").strip()
            summary = by_name.get(name, "")
            if not summary and len(missing) == 1 and len(valid_items) == 1:
                summary = valid_items[0]
            if summary:
                person["summary"] = summary

    async def _ask_text(
        self, text: str, hints: list[Hint], *, instruction: str = "",
    ) -> Classification | None:
        if self.model is None:
            return None
        prompt = ROUTE_PROMPT.replace("{hints}", _hint_examples(hints)) + "\n投入内容:\n" + bounded_lines(text.splitlines(), 6000)
        instruction = (instruction or "").strip()
        if instruction:
            prompt += f"\n再試行時の追加指示（原本には含めず、分類の指示として扱う）:\n{bounded_lines(instruction.splitlines(), 4000)}"
        try:
            raw = await self.model.complete(prompt)
        except Exception:  # noqa: BLE001 - モデル不調はルールの判定で続ける
            logger.warning("intake text classification failed", exc_info=True)
            return None
        return _from_model(_read_intake(raw), self.model)

    async def _classify_text(
        self, text: str, hints: list[Hint], *, rule_text: str | None = None,
        instruction: str = "",
    ) -> Classification:
        result = _classify_text_rules(rule_text if rule_text is not None else text)
        if result.confidence >= 0.85 and not instruction.strip():
            return result
        proposed = await self._ask_text(text, hints, instruction=instruction)
        if proposed is None:
            return result
        if proposed.route_kind == "person" and not proposed.persons:
            proposed.persons = result.persons
        if proposed.route_kind == "finance_receipt" and not proposed.receipt:
            proposed.receipt = receipt_from_text(text)
        proposed.extracted_text = text
        return proposed

    async def _verify_ocr_receipt(
        self, text: str, receipt: dict[str, Any], hints: list[Hint], *, instruction: str = "",
    ) -> tuple[bool, str, str]:
        """local_ocrの合計金額を a(_ask_text一致) / b(別行・お預り−お釣り) / c(品目合計・小計+税) で裏付ける。"""

        total_minor = receipt.get("total_minor")
        currency = str(receipt.get("currency") or "JPY")
        if not total_minor:
            return False, "", "読み取った文字から金額を確定できませんでした"
        text_proposed = await self._ask_text(text, hints, instruction=instruction)
        if text_proposed is not None:
            model_total = (text_proposed.receipt or {}).get("total_minor")
            if model_total is not None:
                if model_total == total_minor:
                    return True, text_proposed.model_used, "読み取った合計金額がモデルと一致しました"
                # モデルとparserの合計が食い違う時は、どちらかを選ばず要確認にする。
                return False, text_proposed.model_used, "読み取った金額とモデルの合計金額が一致しません"
        if _corroborate_receipt_amount(text, int(total_minor), currency):
            return True, "", "読み取った文字に合計金額の裏付けがあります"
        return False, "", "読み取った金額の裏付けが取れないため確認が必要です"

    async def _classify_image(self, item: IntakeItem, hints: list[Hint]) -> Classification:
        metadata = generation_metadata(item.data, item.mime, item.filename)
        intent = _explicit_intent(item.note_with_directive, "image")
        if intent is None and _RECEIPT_RE.search(item.filename or ""):
            intent = Classification("finance_receipt", 0.85, "ファイル名がレシート・請求を示しています")
        if intent is None and metadata:
            intent = Classification(
                "docs",
                0.95,
                "画像生成のプロンプトが埋め込まれています",
                generation=metadata,
            )
        if intent is not None and intent.route_kind == "docs":
            intent.generation = metadata
            return intent

        proposed: Classification | None = None
        status = "skipped" if self.skip_image_recognition else "unavailable"
        if self.model is not None and not self.skip_image_recognition:
            payload_data, payload_mime = _image_bytes_for_model(item.data, item.mime)
            prompt = ROUTE_PROMPT.replace("{hints}", _hint_examples(hints))
            if item.note:
                prompt += f"\n利用者が添えた文: {bounded_lines(item.note.splitlines(), 1000)}"
            if item.directive:
                prompt += f"\n再試行時の追加指示（原本には含めず、分類の指示として扱う）:\n{bounded_lines(item.directive.splitlines(), 4000)}"
            try:
                raw, status = await self.model.describe_image(prompt, payload_data, payload_mime, item.filename)
            except Exception:  # noqa: BLE001
                logger.warning("intake image recognition failed", exc_info=True)
                raw, status = None, "error"
            payload = _read_intake(raw)
            if payload:
                proposed = _from_model(payload, self.model)
            elif raw and _REFUSAL_RE.search(raw):
                status = "refused"

        if proposed is not None and intent is None:
            if proposed.route_kind == "finance_receipt" and not proposed.receipt:
                proposed.receipt = receipt_from_text(proposed.extracted_text)
            if proposed.route_kind == "person" and not proposed.persons:
                proposed.persons = extract_persons(proposed.extracted_text)[0]
            if proposed.route_kind == "docs" and metadata:
                proposed.generation = metadata
            return proposed

        text = proposed.extracted_text if proposed else ""
        used_local_ocr = False
        if not text:
            text = normalize_ocr_text(self.ocr(item.data))
            used_local_ocr = True
        if intent is not None:
            intent.extracted_text = text
            if intent.route_kind == "finance_receipt":
                model_receipt = proposed.receipt if proposed else {}
                intent.receipt = model_receipt or receipt_from_text(text)
                if proposed:
                    intent.model_used = proposed.model_used
                if used_local_ocr and not (model_receipt and model_receipt.get("total_minor")):
                    if intent.receipt.get("total_minor"):
                        verified, verified_model, verify_reason = await self._verify_ocr_receipt(
                            text, intent.receipt, hints, instruction=item.directive,
                        )
                        if verified_model:
                            intent.model_used = verified_model
                        if not verified:
                            intent.confidence = min(intent.confidence, CONFIDENCE_THRESHOLD - 0.2)
                            intent.review_reason = "amount_unverified"
                            intent.reason = verify_reason
                    else:
                        intent.confidence = min(intent.confidence, CONFIDENCE_THRESHOLD - 0.2)
                        intent.review_reason = "amount_not_found"
                        intent.reason = "請求・領収らしいですが金額を読み取れません"
            elif intent.route_kind == "person":
                intent.persons = (proposed.persons if proposed else []) or extract_persons(f"{item.note}\n{text}")[0]
            return intent
        receipt = receipt_from_text(text)
        if receipt.get("total_minor") and _RECEIPT_STRONG_RE.search(text):
            if used_local_ocr:
                verified, verified_model, verify_reason = await self._verify_ocr_receipt(
                    text, receipt, hints, instruction=item.directive,
                )
                if not verified:
                    return Classification(
                        "finance_receipt",
                        CONFIDENCE_THRESHOLD - 0.2,
                        verify_reason,
                        model_used=verified_model,
                        receipt=receipt,
                        extracted_text=text,
                        review_reason="amount_unverified",
                    )
                return Classification(
                    "finance_receipt",
                    0.8,
                    verify_reason,
                    model_used=verified_model,
                    receipt=receipt,
                    extracted_text=text,
                )
            return Classification("finance_receipt", 0.8, "読み取った文字に合計金額があります",
                                  receipt=receipt, extracted_text=text)
        if len(re.sub(r"\s", "", text)) > 200:
            return Classification("files", 0.5, "文字の多い画像ですが種類を判別できません",
                                  sub_kind="document", extracted_text=text, review_reason="image_unclear")
        if status == "refused":
            reason = "画像認識が回答を控えたため、写真・イラストとしてDocsへ振り分けます"
        elif status == "ok":
            reason = "写真・イラストです"
        else:
            reason = "画像認識を使えないため、写真・イラストとしてDocsへ振り分けます"
        return Classification(
            "docs",
            max(0.75, CONFIDENCE_THRESHOLD),
            reason,
            generation=metadata,
            extracted_text=text,
        )

    async def _classify_audio(self, item: IntakeItem, hints: list[Hint]) -> Classification:
        transcript = ""
        if self.model is not None:
            try:
                transcript = str(await self.model.transcribe(item.data, item.mime, item.filename) or "")
            except Exception:  # noqa: BLE001
                logger.warning("intake audio transcription failed", exc_info=True)
        text = "\n".join(part for part in (item.note, transcript) if part.strip())
        if not text:
            return Classification("files", 0.7, "音声ファイルとして保管します")
        result = await self._classify_text(text, hints, instruction=item.directive)
        result.extracted_text = transcript
        if result.route_kind == "files":
            result.sub_kind = ""
        return result

    async def _classify_pdf(self, item: IntakeItem, hints: list[Hint]) -> Classification:
        text = pdf_text(item.data)
        intent = _explicit_intent(item.note_with_directive, "pdf")
        receipt = receipt_from_text(text)
        if intent is not None:
            intent.extracted_text = text
            intent.receipt = receipt
            return intent
        if receipt.get("total_minor") and (_RECEIPT_STRONG_RE.search(text) or _RECEIPT_RE.search(text + item.filename)):
            return Classification("finance_receipt", 0.85, "請求・領収の金額があります",
                                  receipt=receipt, extracted_text=text)
        if _RECEIPT_RE.search(item.filename or ""):
            return Classification("finance_receipt", 0.6, "請求・領収らしいですが金額を読み取れません",
                                  receipt=receipt, extracted_text=text, review_reason="amount_not_found")
        if text.strip():
            proposed = await self._ask_text(
                f"{item.note}\nファイル名: {item.filename}\n{text}", hints, instruction=item.directive,
            )
            if proposed is not None and proposed.route_kind in {"finance_receipt", "files", "person", "contract", "purchase"}:
                proposed.extracted_text = text
                proposed.receipt = proposed.receipt or receipt
                return proposed
        sub_kind = "document" if _DOCUMENT_RE.search(f"{item.filename}\n{text}") else ""
        return Classification("files", 0.85, "書類ファイルとして保管します", sub_kind=sub_kind, extracted_text=text)

    async def _classify_file(self, item: IntakeItem, hints: list[Hint]) -> Classification:
        suffix = Path(item.filename or "").suffix.lower()
        base_mime = (item.mime or "").split(";")[0].strip().lower()
        is_plain_text = suffix in _TEXT_SUFFIXES or base_mime in _TEXT_FILE_MIMES
        is_data_text = suffix in _DATA_TEXT_SUFFIXES or base_mime in _DATA_TEXT_MIMES
        decoded = decode_text_bytes(item.data) if (is_plain_text or is_data_text) else None
        text = (decoded or "")[:MAX_TEXT_CHARS]
        intent = _explicit_intent(item.note_with_directive, "file")
        if intent is not None:
            intent.extracted_text = text
            intent.receipt = receipt_from_text(text)
            if not intent.summary and is_data_text and text.strip():
                intent.summary = data_file_summary(text, item.filename, suffix, base_mime)
            return intent
        if is_data_text and not is_plain_text:
            summary = (
                data_file_summary(text, item.filename, suffix, base_mime)
                if text.strip()
                else file_fallback_summary(item.filename, base_mime, len(item.data))
            )
            return Classification(
                "files", 0.9, "データファイルとして保管します",
                extracted_text=text, summary=summary,
            )
        if text.strip():
            result = await self._classify_text(
                f"{item.note}\n{text}".strip(), hints, instruction=item.directive,
            )
            result.extracted_text = text
            return result
        if _RECEIPT_RE.search(item.filename or ""):
            return Classification(
                "finance_receipt", 0.6, "ファイル名は請求・領収ですが中身を読めません",
                summary=file_fallback_summary(item.filename, base_mime, len(item.data)),
                review_reason="amount_not_found",
            )
        return Classification(
            "files", 0.9, "ファイルとして保管します",
            summary=file_fallback_summary(item.filename, base_mime, len(item.data)),
        )

    def _apply_hints(self, item: IntakeItem, result: Classification, hints: list[Hint]) -> None:
        if not hints:
            return
        note = item.note if item.kind != "text" else ""
        text = result.extracted_text or (item.data.decode("utf-8", "replace") if item.kind == "text" else "")
        best, score, matched = score_hints(hints, filename=item.filename, mime=item.mime, note=note, extracted=text)
        if best is None:
            return
        route, sub_kind = best
        if route == result.route_kind:
            result.confidence = min(0.98, result.confidence + 0.15)
            result.review_reason = "" if result.confidence >= 0.65 else result.review_reason
            return
        domain_hit = any(value.startswith("domain:") for value in matched)
        if score < 2 or (result.confidence >= 0.9 and not domain_hit):
            return
        result.route_kind, result.sub_kind = route, sub_kind
        result.confidence = min(0.9, 0.7 + 0.03 * score)
        result.reason = f"過去の訂正に合わせました（{', '.join(matched[:3])}）"
        result.model_used = f"{result.model_used}+hint"
        result.review_reason = ""

    def _complete(self, item: IntakeItem, result: Classification) -> None:
        note = item.note if item.kind != "text" else ""
        text = "\n".join(part for part in (note, result.extracted_text) if part)
        if result.route_kind == "person" and not result.persons:
            if len(item.x_posts) > 1:
                result.persons = [
                    person for post in item.x_posts for person in extract_persons(post.get("text", ""))[0]
                ]
            else:
                result.persons, _confidence = extract_persons(text)
            if not result.persons:
                result.confidence = min(result.confidence, 0.5)
                result.review_reason = "person_name_missing"
        if result.route_kind == "finance_receipt" and not result.receipt:
            result.receipt = receipt_from_text(text)
        if result.route_kind == "contract" and not result.contract:
            result.contract = extract_contract(text)
        if result.route_kind == "purchase" and not result.purchase:
            result.purchase = extract_purchase(text)
        if not result.task_candidates:
            result.task_candidates = extract_task_candidates(text)


def _hint_examples(hints: list[Hint]) -> str:
    examples = [
        f"{hint.value}→{hint.route_kind}{'/' + hint.sub_kind if hint.sub_kind else ''}"
        for hint in hints[:15]
    ]
    return ", ".join(examples) or "なし"
