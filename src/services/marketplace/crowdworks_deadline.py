"""Conservative deadline parsing for CrowdWorks listing snapshots."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any


_TOKYO = ZoneInfo("Asia/Tokyo")
_LABEL = r"(?:応募|募集|掲載)?(?:期限|終了予定|終了|締切|〆切)(?:日時|日)?"
_LABELED_COUNTDOWN_WITH_DATE = re.compile(
    rf"{_LABEL}(?:まで)?\s*(?:あと|残り)\s*(?P<days>\d{{1,3}})\s*日[^()（）]{{0,40}}[（(]\s*"
    r"(?P<month>\d{1,2})月\s*(?P<day>\d{1,2})日(?:まで)?\s*[）)]"
)
_FULL_DATE = re.compile(
    rf"{_LABEL}[^\d年月日]{{0,24}}(?P<year>20\d{{2}})[年./-]"
    r"(?P<month>\d{1,2})[月./-](?P<day>\d{1,2})日?"
    r"(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
)
_MONTH_DAY = re.compile(
    rf"{_LABEL}[^\d年月日]{{0,24}}(?P<month>\d{{1,2}})月"
    r"(?P<day>\d{1,2})日(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
)


def _local(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(_TOKYO)
    if value.tzinfo is None:
        # Operations timestamps are stored as naive UTC datetimes.
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_TOKYO)


def _end_of_day(year: int, month: int, day: int, hour: int | None = None,
                minute: int | None = None) -> datetime | None:
    try:
        if hour is None:
            return datetime.combine(date(year, month, day), time.max, tzinfo=_TOKYO)
        return datetime(year, month, day, hour, minute or 0, 59, 999999, tzinfo=_TOKYO)
    except ValueError:
        return None


def _yearless_date(
    month: int,
    day: int,
    *,
    captured_at: datetime,
    relative_days: int | None = None,
    hour: int | None = None,
    minute: int | None = None,
) -> datetime | None:
    anchor = _local(captured_at)
    if relative_days is not None:
        if relative_days > 366:
            return None
        expected = anchor.date() + timedelta(days=relative_days)
        if (expected.month, expected.day) == (month, day):
            return _end_of_day(expected.year, month, day, hour, minute)
        # Conflicting countdown and calendar date is ambiguous evidence. Do
        # not prefer the date that would make the listing appear active.
        return None

    candidate = _end_of_day(anchor.year, month, day, hour, minute)
    if candidate is None:
        return None
    # Without a year, dates close to the capture date are unambiguous enough
    # for this screening gate. A date more than six months in the past may be
    # a next-year deadline, so fail closed and require verification instead.
    if candidate < anchor - timedelta(days=183):
        return None
    return candidate


def _parse_text(text: str, *, captured_at: datetime) -> datetime | None:
    normalized = unicodedata.normalize("NFKC", text)
    countdown_date = _LABELED_COUNTDOWN_WITH_DATE.search(normalized)
    if countdown_date:
        return _yearless_date(
            int(countdown_date.group("month")),
            int(countdown_date.group("day")),
            captured_at=captured_at,
            relative_days=int(countdown_date.group("days")),
        )

    full = _FULL_DATE.search(normalized)
    if full:
        return _end_of_day(
            int(full.group("year")), int(full.group("month")), int(full.group("day")),
            int(full.group("hour")) if full.group("hour") else None,
            int(full.group("minute")) if full.group("minute") else None,
        )

    month_day = _MONTH_DAY.search(normalized)
    if month_day:
        return _yearless_date(
            int(month_day.group("month")), int(month_day.group("day")),
            captured_at=captured_at,
            hour=int(month_day.group("hour")) if month_day.group("hour") else None,
            minute=int(month_day.group("minute")) if month_day.group("minute") else None,
        )

    # A relative countdown is only deadline evidence when the deadline label
    # is adjacent. Other listing prose may mention unrelated delivery dates.
    countdown = re.search(
        rf"{_LABEL}(?:まで)?\s*(?:あと|残り)\s*(?P<days>\d{{1,3}})\s*日",
        normalized,
    )
    if countdown:
        days = int(countdown.group("days"))
        if days <= 366:
            due = _local(captured_at).date() + timedelta(days=days)
            return _end_of_day(due.year, due.month, due.day)

    return None


def crowdworks_deadline(
    *,
    source_snapshot: Any = None,
    source_text: Any = None,
    captured_at: datetime | None = None,
    now: datetime | None = None,
) -> tuple[str | None, str]:
    """Return (deadline ISO-8601, state) without changing the source record.

    States are ``open``, ``expired`` and ``unverified``. Unparseable or
    ambiguous deadlines are never treated as eligible.
    """

    snapshot = source_snapshot if isinstance(source_snapshot, dict) else {}
    anchor = _local(captured_at)
    deadline: datetime | None = None
    raw_deadline = snapshot.get("deadline_at")
    if isinstance(raw_deadline, str) and raw_deadline.strip():
        try:
            deadline = _local(datetime.fromisoformat(raw_deadline.strip()))
        except ValueError:
            deadline = None

    if deadline is None:
        fragments: list[str] = []
        for key in ("deadline", "deadline_text", "deadline_display", "context"):
            value = snapshot.get(key)
            if isinstance(value, str) and value.strip():
                fragments.append(value)
        if isinstance(source_text, str) and source_text.strip():
            fragments.append(source_text)
        deadline = next(
            (parsed for fragment in fragments if (parsed := _parse_text(fragment, captured_at=anchor))),
            None,
        )

    if deadline is None:
        return None, "unverified"
    normalized_now = _local(now)
    return deadline.isoformat(), "expired" if deadline <= normalized_now else "open"


# --------------------------------------------------------------------------- #
# 納期（契約後の納品期限）
#
# 応募期限（上の ``crowdworks_deadline``）とは別の値。案件詳細ページの概要欄「納品希望日」、
# 依頼本文の「納期」、契約ページの「納品期限」から、**絶対日付が書かれている場合だけ**
# 納期として読む。「相談して決める」「契約から1週間以内」のような日付でない記載は日付に
# 変換せず（契約日・仮払い日が分からないため推測しない）、「未確認」のまま人の確認に回す。
# --------------------------------------------------------------------------- #

DELIVERY_SOURCE_LISTING = "listing_body"
DELIVERY_SOURCE_CONTRACT = "contract_page"
DELIVERY_SOURCE_HUMAN = "human"
DELIVERY_STATUS_DATED = "dated"
DELIVERY_STATUS_UNSPECIFIED = "unspecified"
DELIVERY_STATUS_RELATIVE = "relative"
DELIVERY_STATUS_NONE_FOUND = "none_found"
_DELIVERY_SOURCE_RANK = {DELIVERY_SOURCE_LISTING: 1, DELIVERY_SOURCE_CONTRACT: 2, DELIVERY_SOURCE_HUMAN: 3}

_DELIVERY_FIELD_LABEL = "納品希望日"  # 案件詳細ページの概要欄にある構造化された項目。値は日付か「-」。
_DELIVERY_FREE_LABEL = re.compile(r"(?:納品期限|納品予定日|納品日|納期(?:期限|日)?|作業期限|完了期限)")
_DELIVERY_SEGMENT_END = re.compile(r"[。【■◆▼●]|応募期限|掲載日|募集期限|契約金額|報酬")
_DELIVERY_FULL_DATE = re.compile(
    r"(?P<year>20\d{2})\s*[年./-]\s*(?P<month>\d{1,2})\s*[月./-]\s*(?P<day>\d{1,2})\s*日?"
    r"(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
)
_DELIVERY_MONTH_DAY = re.compile(
    r"(?<![\d./-])(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日?(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
)
_DELIVERY_RELATIVE = re.compile(
    r"\d+\s*(?:営業日|日|週間|週|か月|ヶ月|カ月|ケ月|時間)\s*(?:以内|後|程度|前後|ほど)|契約(?:から|後)|仮払い(?:から|後)"
)
_DELIVERY_EVIDENCE_CHARS = 120
_DELIVERY_REGION_START = "仕事の概要"


def _delivery_region(text: str) -> str:
    """案件詳細ページのうち、概要欄と依頼本文だけ（ヘッダ・クライアント欄・最近の応募者欄を除く）。"""

    from .crowdworks_brief import CROWDWORKS_DETAIL_END_MARKERS, CROWDWORKS_DETAIL_HEADING

    start = text.find(_DELIVERY_REGION_START)
    if start < 0:
        start = text.find(CROWDWORKS_DETAIL_HEADING)
    if start < 0:
        return text
    ends = [i for i in (text.find(marker, start) for marker in CROWDWORKS_DETAIL_END_MARKERS) if i >= 0]
    return text[start:min(ends) if ends else len(text)]


def _date_mentions(segment: str) -> int:
    rest = _DELIVERY_FULL_DATE.sub(" ", segment)
    return len(_DELIVERY_FULL_DATE.findall(segment)) + len(_DELIVERY_MONTH_DAY.findall(rest))


def _delivery_date(segment: str, *, anchor: datetime) -> tuple[datetime, str] | None:
    """``segment`` に絶対日付がちょうど 1 つあるときだけ ``(日時, 日付の記載)`` を返す。

    「10月10日までに最初の5本、残りは10月15日まで」のように日付が複数ある記載は、どれが
    最終の納期か分からないので日付として読まない。
    """

    fulls = list(_DELIVERY_FULL_DATE.finditer(segment))
    rest = _DELIVERY_FULL_DATE.sub(" ", segment)
    month_days = list(_DELIVERY_MONTH_DAY.finditer(rest))
    if len(fulls) + len(month_days) != 1:
        return None
    if fulls:
        full = fulls[0]
        due = _end_of_day(
            int(full.group("year")), int(full.group("month")), int(full.group("day")),
            int(full.group("hour")) if full.group("hour") else None,
            int(full.group("minute")) if full.group("minute") else None,
        )
        return (due, full.group(0).strip()) if due is not None else None
    month_day = month_days[0]
    due = _yearless_date(
        int(month_day.group("month")), int(month_day.group("day")), captured_at=anchor,
        hour=int(month_day.group("hour")) if month_day.group("hour") else None,
        minute=int(month_day.group("minute")) if month_day.group("minute") else None,
    )
    return (due, month_day.group(0).strip()) if due is not None else None


def _evidence(label: str, segment: str) -> str:
    return " ".join(f"{label} {segment}".split())[:_DELIVERY_EVIDENCE_CHARS]


def crowdworks_delivery_deadline(
    text: Any,
    *,
    captured_at: datetime | None = None,
    whole_page: bool = False,
) -> dict[str, Any]:
    """案件詳細・契約ページの本文から納期を読む。推測しない。

    返り値は ``{"at", "status", "label", "evidence"}``。``status`` は
    ``dated``（絶対日付が書かれている。``at`` は ISO-8601）、
    ``unspecified``（概要欄の「納品希望日」が「-」で、依頼者は日付を指定していない）、
    ``relative``（「契約から1週間以内」のような相対表現だけ。日付に変換しない）、
    ``none_found``（納期の記載を見つけられない）。``whole_page=True`` は契約ページ全体を対象にする
    （既定は案件詳細ページの概要欄・依頼本文だけ）。
    """

    value = unicodedata.normalize("NFKC", " ".join(str(text or "").split()))
    anchor = _local(captured_at)
    region = value if whole_page else _delivery_region(value)
    candidates: list[tuple[str, str]] = []
    unspecified: tuple[str, str] | None = None
    relative: tuple[str, str] | None = None

    field = region.find(_DELIVERY_FIELD_LABEL)
    if field >= 0:
        segment = region[field + len(_DELIVERY_FIELD_LABEL):field + len(_DELIVERY_FIELD_LABEL) + 24].strip()
        head = segment.split(" ", 1)[0] if segment else ""
        if _DELIVERY_FULL_DATE.match(segment) or _DELIVERY_MONTH_DAY.match(segment):
            candidates.append((_DELIVERY_FIELD_LABEL, segment))
        elif head in {"-", "ー", "―", "—", "–", "−", ""} or head.startswith("未"):
            unspecified = (_DELIVERY_FIELD_LABEL, head or "-")

    for match in _DELIVERY_FREE_LABEL.finditer(region):
        tail = region[match.end():match.end() + 60]
        end = _DELIVERY_SEGMENT_END.search(tail)
        segment = (tail[:end.start()] if end else tail).strip(" :：】]）)　")
        if not segment:
            continue
        candidates.append((match.group(0), segment))
        if relative is None and (_DELIVERY_RELATIVE.search(segment) or _date_mentions(segment) > 1):
            # 日付として読めない記載（相対表現、複数日付）は、日付に変換せず記載をそのまま残す。
            relative = (match.group(0), segment)

    for label, segment in candidates:
        parsed = _delivery_date(segment, anchor=anchor)
        if parsed is not None:
            return {"at": parsed[0].isoformat(), "status": DELIVERY_STATUS_DATED, "label": label,
                    "evidence": _evidence(label, parsed[1])}
    if relative is not None:
        return {"at": None, "status": DELIVERY_STATUS_RELATIVE, "label": relative[0],
                "evidence": _evidence(*relative)}
    if unspecified is not None:
        return {"at": None, "status": DELIVERY_STATUS_UNSPECIFIED, "label": unspecified[0],
                "evidence": _evidence(*unspecified)}
    return {"at": None, "status": DELIVERY_STATUS_NONE_FOUND, "label": None, "evidence": None}


def apply_delivery_deadline(
    metadata: dict[str, Any],
    found: dict[str, Any],
    *,
    source: str,
    now: datetime | None = None,
) -> bool:
    """``found``（``crowdworks_delivery_deadline`` の結果）を案件 metadata に反映する。変更したら True。

    出典の優先は 人の入力 > 契約ページ > 案件詳細。優先度の低い出典で上書きしない。
    日付が読めなかった結果で、すでに記録された日付を消さない。
    """

    if source not in _DELIVERY_SOURCE_RANK:
        raise ValueError("unknown delivery deadline source")
    current_source = metadata.get("delivery_deadline_source")
    current_rank = _DELIVERY_SOURCE_RANK.get(current_source, 0)
    has_date = bool(metadata.get("delivery_deadline_at"))
    dated = found.get("status") == DELIVERY_STATUS_DATED and bool(found.get("at"))
    checked_at = (now or datetime.now(timezone.utc)).isoformat()
    if dated:
        if has_date and current_rank > _DELIVERY_SOURCE_RANK[source]:
            return False
        changed = (metadata.get("delivery_deadline_at"), current_source) != (found["at"], source)
        metadata.update({
            "delivery_deadline_at": found["at"], "delivery_deadline_status": DELIVERY_STATUS_DATED,
            "delivery_deadline_source": source, "delivery_deadline_evidence": found.get("evidence"),
            "delivery_deadline_checked_at": checked_at,
        })
        return changed
    if has_date:
        return False
    status = found.get("status") or DELIVERY_STATUS_NONE_FOUND
    if status == DELIVERY_STATUS_NONE_FOUND and metadata.get("delivery_deadline_status"):
        # 何も見つからなかった確認で、前の確認（相対表現など）の記録を消さない。
        return False
    changed = (metadata.get("delivery_deadline_status"), metadata.get("delivery_deadline_evidence")) != (
        status, found.get("evidence"))
    metadata.update({
        "delivery_deadline_status": status, "delivery_deadline_source": source,
        "delivery_deadline_evidence": found.get("evidence"), "delivery_deadline_checked_at": checked_at,
    })
    return changed


def parse_delivery_deadline_input(value: Any) -> str:
    """人が画面で入力した納期（``YYYY-MM-DD`` か ISO-8601 日時）を ISO-8601（JST）にする。

    日付だけなら、その日の終わり（JST）とする。解釈できなければ ``ValueError``。
    """

    text = unicodedata.normalize("NFKC", str(value or "")).strip().replace("/", "-")
    if not text:
        raise ValueError("empty delivery deadline")
    if re.fullmatch(r"20\d{2}-\d{1,2}-\d{1,2}", text):
        year, month, day = (int(part) for part in text.split("-"))
        due = _end_of_day(year, month, day)
        if due is None:
            raise ValueError("invalid delivery deadline date")
        return due.isoformat()
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_TOKYO)
    if not 2000 <= parsed.year <= 2100:
        raise ValueError("delivery deadline out of range")
    return parsed.astimezone(_TOKYO).isoformat()


__all__ = [
    "DELIVERY_SOURCE_CONTRACT",
    "DELIVERY_SOURCE_HUMAN",
    "DELIVERY_SOURCE_LISTING",
    "DELIVERY_STATUS_DATED",
    "DELIVERY_STATUS_NONE_FOUND",
    "DELIVERY_STATUS_RELATIVE",
    "DELIVERY_STATUS_UNSPECIFIED",
    "apply_delivery_deadline",
    "crowdworks_deadline",
    "crowdworks_delivery_deadline",
    "parse_delivery_deadline_input",
]


def _deadline_state(row) -> tuple[str | None, str]:
    snapshot = getattr(row, "source_snapshot_json", None)
    metadata = getattr(row, "metadata_json", None)
    if isinstance(metadata, dict) and isinstance(metadata.get("deadline_at"), str):
        snapshot = {**(snapshot if isinstance(snapshot, dict) else {}), "deadline_at": metadata["deadline_at"]}
    return crowdworks_deadline(
        source_snapshot=snapshot,
        source_text=getattr(row, "source_text", None),
        captured_at=getattr(row, "created_at", None),
    )
