"""完全一致で十分な検索では意味検索の推論を省略するための判定。

Docs / Tasks のハイブリッド検索は、文字検索（lexical）の結果と
EmbeddingGemma 2 の意味検索結果を順位統合する。クエリが ID・
ファイル名・エラーコード・引用フレーズのような決定的な文字列で、
アクセス制御・スコープ適用後の文字検索結果に完全一致ヒットが
既にある場合、意味検索の推論は結果を改善せずコストだけがかかる。

このモジュールは保守的に判定する。少しでも曖昧・不足なら
``None`` を返し、呼び出し側は従来どおりハイブリッド検索を実行する。
判定は純粋関数で、DB・モデル・設定には触れない。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

# Docs の既存 ID 契約（docs_graph_service.search）に合わせる:
# フル UUID・ハイフンなし UUID・8 文字以上の 16 進プレフィックス。
_ID_RE = re.compile(r"[0-9a-fA-F]{8,32}")

# ファイル名らしい単一トークン: 拡張子を持つ、またはパス区切りを含む。
# "3.14" のような数値だけのトークンはファイル名とみなさない。
_FILENAME_RE = re.compile(
    r"(?:[^\s/\\]+[/\\])*[^\s/\\]*[A-Za-z0-9_\-]\.[A-Za-z][A-Za-z0-9]{0,9}"
    r"(?::\d+(?::\d+)?)?"
)
_DOTFILE_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9_\-]*")

# エラーコード・型番らしい単一トークン。
_ERROR_CODE_RES = (
    re.compile(r"0[xX][0-9a-fA-F]{4,}"),  # 0x80070005
    re.compile(r"[A-Za-z]{1,8}[-_]\d{2,}[A-Za-z0-9\-_]*"),  # ERR-4042, E_1234
    re.compile(r"[A-Z]{2,}\d{3,}[A-Za-z0-9\-_]*"),  # ABC1234
    re.compile(r"[A-Za-z]+\d+[-_][A-Za-z0-9\-_]+"),  # H2O-2 のような型番
    re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*_\d{2,}"),  # TASK_2026_001
)

_QUOTE_PAIRS = (('"', '"'), ("'", "'"), ("「", "」"), ("『", "』"))

# 完全一致タイトルとみなす最小クエリ長。短すぎる語は同名の別物や
# 一般語の可能性が高く、意味検索の追加候補を捨てる根拠にならない。
_MIN_EXACT_TITLE_LEN = 3
# タイトル内フレーズ一致とみなす最小クエリ長（空白を含む場合のみ）。
_MIN_TITLE_PHRASE_LEN = 6


def _clean(query: Any) -> str:
    return str(query or "").strip()


def _unquote(query: str) -> Optional[str]:
    """クエリ全体が引用符で囲まれていれば中身を返す。"""
    for opening, closing in _QUOTE_PAIRS:
        if (
            len(query) >= len(opening) + len(closing) + _MIN_EXACT_TITLE_LEN
            and query.startswith(opening)
            and query.endswith(closing)
        ):
            inner = query[len(opening) : len(query) - len(closing)].strip()
            if len(inner) >= _MIN_EXACT_TITLE_LEN:
                return inner
    return None


def exact_query_kind(query: Any) -> Optional[str]:
    """決定的な文字列クエリの種別を返す。曖昧なクエリは ``None``。"""
    text = _clean(query)
    if not text:
        return None
    if _unquote(text) is not None:
        return "quoted_phrase"
    if any(char.isspace() for char in text):
        return None
    if _ID_RE.fullmatch(text.replace("-", "")):
        return "id"
    if _FILENAME_RE.fullmatch(text) or _DOTFILE_RE.fullmatch(text):
        return "filename"
    if any(pattern.fullmatch(text) for pattern in _ERROR_CODE_RES):
        return "error_code"
    return None


def may_have_exact_match(query: Any) -> bool:
    """文字検索を先行させる価値があるクエリか。

    意味検索より先に文字検索が走っていない経路（Tasks）で、
    完全一致判定のために文字検索を前倒しするかの判定に使う。
    決定的な文字列に加え、単一トークンは完全一致タイトルの
    候補として含める。空白を含む通常の自然文クエリは含めない。
    """
    text = _clean(query)
    if not text:
        return False
    if exact_query_kind(text) is not None:
        return True
    return len(text) >= _MIN_EXACT_TITLE_LEN and not any(
        char.isspace() for char in text
    )


def _field_texts(hit: Any, attrs: Iterable[str]) -> list[str]:
    texts: list[str] = []
    for attr in attrs:
        value = getattr(hit, attr, None)
        if isinstance(value, (list, tuple)):
            texts.extend(str(item) for item in value if item)
        elif value:
            texts.append(str(value))
    return texts


def _filename_needles(query: str) -> list[str]:
    """ファイル名クエリから照合用文字列を作る（行番号・パスを許容）。"""
    base = re.split(r"[/\\]", query)[-1]
    base = re.sub(r":\d+(?::\d+)?$", "", base)
    needles = {query.casefold(), base.casefold()}
    return [needle for needle in needles if needle]


def exact_match_skip_reason(
    query: Any,
    hits: Iterable[Any],
    *,
    title_attr: str = "title",
    body_attrs: Iterable[str] = ("description",),
    id_attr: str = "id",
) -> Optional[str]:
    """文字検索結果が十分なら意味検索省略の理由を、不足なら ``None`` を返す。

    ``hits`` はアクセス制御・スコープ適用後の文字検索結果でなければ
    ならない。権限外の一致で省略判定してはならないため、呼び出し側が
    絞り込み済みの結果だけを渡すこと。
    """
    text = _clean(query)
    rows = list(hits or [])
    if not text or not rows:
        return None
    kind = exact_query_kind(text)
    inner = _unquote(text)
    needle = (inner or text).casefold()
    id_prefix = text.replace("-", "").casefold() if kind == "id" else ""
    filename_needles = _filename_needles(text) if kind == "filename" else []

    for hit in rows:
        title = str(getattr(hit, title_attr, "") or "")
        if kind == "id":
            hit_id = str(getattr(hit, id_attr, "") or "").replace("-", "").casefold()
            if hit_id and hit_id.startswith(id_prefix):
                return "exact_id"
        titles = [title, *_field_texts(hit, ("aliases",))]
        if len(text) >= _MIN_EXACT_TITLE_LEN and any(
            item.strip().casefold() in {text.casefold(), needle} for item in titles
        ):
            return "exact_title"
        if kind in ("filename", "error_code", "quoted_phrase"):
            fields = [title, *_field_texts(hit, body_attrs)]
            needles = filename_needles or [needle]
            if any(
                item in field.casefold() for field in fields for item in needles
            ):
                return f"exact_{kind}"
        if (
            kind is None
            and len(text) >= _MIN_TITLE_PHRASE_LEN
            and any(char.isspace() for char in text)
            and text.casefold() in title.casefold()
        ):
            return "exact_title_phrase"
    return None
