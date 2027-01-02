"""Deterministic evidence gate for CrowdWorks opportunity briefs."""

from __future__ import annotations

import hashlib
import re
from typing import Any


MINIMUM_CROWDWORKS_DETAIL_CHARS = 120

# CrowdWorks の案件詳細ページで、依頼本文が載る欄の見出しと、その欄を終える見出し。
CROWDWORKS_DETAIL_HEADING = "仕事の詳細"
CROWDWORKS_DETAIL_END_MARKERS = (
    "クライアント情報", "応募画面へ", "最近応募したクラウドワーカー", "この仕事への不満を伝える",
)

# 案件ページとして閲覧できないとき、CrowdWorks は依頼本文の代わりに案内文を出す
# （「このページは表示できません この仕事は非公開または下書き状態のため…」など）。
# ページ全体は 120 文字を超えるため、長さとハッシュだけでは本文と区別できない。
# 理由コードは (非公開 / 削除・不存在 / ログイン要求 / その他の閲覧不可) の順に判定する。
_UNAVAILABLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private", re.compile(r"非公開|下書き")),
    ("deleted", re.compile(r"削除されました|削除済み|存在しません|見つかりません")),
    ("login_required", re.compile(r"ログインしてください|ログインが必要|ログイン後に")),
    (
        "unavailable",
        re.compile(r"このページは表示できません|閲覧することができません|閲覧できません|アクセスできません|メンテナンス中"),
    ),
)
SECTION_MISSING_REASON = "section_missing"
DETAIL_UNAVAILABLE_REASONS = frozenset({
    "private", "deleted", "login_required", "unavailable", SECTION_MISSING_REASON,
})
# 取得失敗の error_code と、scan item の reason_code。
DETAIL_UNAVAILABLE_ERROR_CODES = {
    reason: f"crowdworks_detail_{reason}" for reason in sorted(DETAIL_UNAVAILABLE_REASONS)
}
DETAIL_UNAVAILABLE_REASON_BY_ERROR_CODE = {code: reason for reason, code in DETAIL_UNAVAILABLE_ERROR_CODES.items()}
DETAIL_UNAVAILABLE_SCAN_REASON_CODES = {
    reason: f"detail_{reason}" for reason in sorted(DETAIL_UNAVAILABLE_REASONS)
}
DETAIL_UNAVAILABLE_MESSAGES = {
    "private": "案件ページが非公開または下書き状態のため、依頼本文を取得できません。",
    "deleted": "案件ページが削除済みまたは存在しないため、依頼本文を取得できません。",
    "login_required": "案件ページがログインを要求しているため、依頼本文を取得できません。",
    "unavailable": "案件ページを表示できないため、依頼本文を取得できません。",
    SECTION_MISSING_REASON: "案件ページに「仕事の詳細」欄が見つからないため、依頼本文を取得できません。",
}


def _normalized(text: Any) -> str:
    return " ".join(str(text or "").split())


def crowdworks_detail_section(text: Any) -> str | None:
    """「仕事の詳細」欄の本文を返す。見出しが無ければ None（欄が空でも見出しがあれば空文字）。"""

    value = _normalized(text)
    start = value.find(CROWDWORKS_DETAIL_HEADING)
    if start < 0:
        return None
    body_start = start + len(CROWDWORKS_DETAIL_HEADING)
    ends = [
        index for index in (value.find(marker, body_start) for marker in CROWDWORKS_DETAIL_END_MARKERS)
        if index >= 0
    ]
    return value[body_start:min(ends) if ends else len(value)].strip()


def crowdworks_unavailable_reason(text: Any) -> str | None:
    """閲覧不可・非公開・削除・ログイン要求のページ本文なら、その理由コードを返す。

    「仕事の詳細」欄がある本文は案件ページそのものなので判定しない（依頼本文に
    「非公開」などの語が出てくるだけで、案件を取得不可と誤判定しない）。
    """

    value = _normalized(text)
    if not value or CROWDWORKS_DETAIL_HEADING in value:
        return None
    for reason, pattern in _UNAVAILABLE_PATTERNS:
        if pattern.search(value):
            return reason
    return None


def crowdworks_detail_page_problem(text: Any) -> str | None:
    """詳細ページ本文を「取得済み」と扱えない理由コード。取得済みと扱えるなら None。

    閲覧不可ページを除き、「仕事の詳細」欄が実在して中身がある本文だけを取得済みとする。
    """

    reason = crowdworks_unavailable_reason(text)
    if reason is not None:
        return reason
    if not crowdworks_detail_section(text):
        return SECTION_MISSING_REASON
    return None


def crowdworks_brief_status(source_snapshot: Any, source_text: Any) -> str:
    """Return complete only for a bounded, verified detailed-page capture.

    Listing-card text and legacy manually-created rows are not enough evidence
    for evaluation or an application draft. This is an evidence-presence gate;
    the normal evaluation must still identify missing requirements.
    """
    if not isinstance(source_snapshot, dict):
        return "unverified"
    if source_snapshot.get("detail_capture_status") != "complete":
        return "unverified"
    if not isinstance(source_text, str):
        return "unverified"
    normalized = " ".join(source_text.split())
    if len(normalized) < MINIMUM_CROWDWORKS_DETAIL_CHARS:
        return "unverified"
    chars = source_snapshot.get("detail_text_chars")
    if type(chars) is not int or chars != len(normalized):
        return "unverified"
    digest = source_snapshot.get("detail_text_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        return "unverified"
    if hashlib.sha256(normalized.encode("utf-8")).hexdigest() != digest:
        return "unverified"
    if crowdworks_unavailable_reason(normalized) is not None:
        return "unverified"
    return "complete"


__all__ = [
    "CROWDWORKS_DETAIL_END_MARKERS",
    "CROWDWORKS_DETAIL_HEADING",
    "DETAIL_UNAVAILABLE_ERROR_CODES",
    "DETAIL_UNAVAILABLE_MESSAGES",
    "DETAIL_UNAVAILABLE_REASONS",
    "DETAIL_UNAVAILABLE_REASON_BY_ERROR_CODE",
    "DETAIL_UNAVAILABLE_SCAN_REASON_CODES",
    "MINIMUM_CROWDWORKS_DETAIL_CHARS",
    "SECTION_MISSING_REASON",
    "crowdworks_brief_status",
    "crowdworks_detail_page_problem",
    "crowdworks_detail_section",
    "crowdworks_unavailable_reason",
]
