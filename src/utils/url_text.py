"""文章の中のURLを見つけ、どこで終わるかを決める。

URLの終わりの判定はここだけに置く。画面側の同じ規則は
``apps/web/src/features/docs/urlText.ts``、両方が合わせる例は
``tests/fixtures/url_text.json``。
"""
from __future__ import annotations

import re
from typing import Callable, Iterator

# ここに来たら必ず終わる文字。日本語の文字そのものはパスに使われるので含めない。
URL_STOP = "<>\"'`[]{}、。，．（）「」『』【】［］｛｝〈〉《》〔〕“”‘’"
# URLの途中には現れるが、末尾にある時は文の記号とみなす文字。
URL_TRAILING = ".,;:!?！？：；…・"
# 秘密の有無を調べる広い範囲。リンクの終わりより後ろまで見て、伏せ漏れを防ぐ。
WIDE_URL_BODY = r"(?:[^\s<>()\[\]{}\"'、。]|\([^\s<>()\[\]{}\"'、。]*\))+"

_CANDIDATE = re.compile(rf"https?://[^\s{re.escape(URL_STOP)}]+", re.IGNORECASE)
_HAS_HOST = re.compile(r"https?://[^/?#]", re.IGNORECASE)


def trim_url(token: str) -> str:
    """``http(s)://`` で始まる文字列の、URLとして読める先頭部分。無ければ空。"""

    match = _CANDIDATE.match(token)
    if match is None:
        return ""
    url = match.group()
    opened: list[int] = []
    for index, char in enumerate(url):
        if char == "(":
            opened.append(index)
        elif char == ")":
            if not opened:
                url = url[:index]
                break
            opened.pop()
    # 対の半角括弧はURLの一部（Wikipediaの「_(disambiguation)」など）。
    if opened:
        url = url[: opened[0]]
    url = url.rstrip(URL_TRAILING)
    return url if _HAS_HOST.match(url) else ""


def find_urls(text: str) -> Iterator[tuple[int, str]]:
    """文章の中のURLを、始まりの位置と一緒に前から順に返す。"""

    position = 0
    while match := _CANDIDATE.search(text, position):
        url = trim_url(match.group())
        if url:
            yield match.start(), url
        position = match.start() + max(len(url), len("http://"))


def extract_urls(text: str) -> list[str]:
    return [url for _, url in find_urls(text)]


def replace_urls(text: str, replace: Callable[[str], str]) -> str:
    """URLだけを置き換え、前後の文と記号は残す。"""

    parts: list[str] = []
    position = 0
    for start, url in find_urls(text):
        parts += [text[position:start], replace(url)]
        position = start + len(url)
    return "".join([*parts, text[position:]])
