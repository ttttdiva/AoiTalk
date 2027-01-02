"""Incremental Files lookup. No request can select the dictionary file."""

from __future__ import annotations

import json
import os
from bisect import bisect_left
from functools import lru_cache
from pathlib import Path
from threading import Lock
import unicodedata

from src.runtime_paths import SOURCE_ROOT

_TABLE = json.loads((SOURCE_ROOT / "contracts" / "romaji.json").read_text(encoding="utf8"))
_lock = Lock()


def _fold(text: str) -> str:
    return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c
                   for c in unicodedata.normalize("NFKC", text).lower())


def reading(text: str) -> str:
    rest = _fold(text.strip())
    result = []
    while rest:
        if rest.startswith("n'"):
            result.append("ん")
            rest = rest[2:]
        elif rest[0] == "n" and (len(rest) == 1 or rest[1] not in "aiueoyn"):
            result.append("ん")
            rest = rest[1:]
        elif len(rest) > 1 and rest[0] == rest[1] and rest[0] in "bcdfghjklmpqrstvwxyz":
            result.append("っ")
            rest = rest[1:]
        else:
            token = next((rest[:n] for n in (3, 2, 1) if rest[:n] in _TABLE), rest[0])
            result.append(_TABLE.get(token, token))
            rest = rest[len(token):]
    return "".join(result)


@lru_cache(maxsize=1)
def _dictionary(configured: str) -> list[tuple[str, list[str]]]:
    source = Path(configured)
    if source.is_dir():
        source /= "migemo-dict"
    rows = []
    try:
        with source.open(encoding="euc_jp", errors="replace") as stream:
            for line in stream:
                if line.startswith(";"):
                    continue
                key, *values = line.rstrip().split("\t")
                if key:
                    rows.append((_fold(key), values))
    except OSError:
        return []
    rows.sort(key=lambda item: item[0])
    return rows


def lookup(query: str, limit: int = 240) -> dict:
    configured = (os.getenv("AOITALK_MIGEMO_DICT_PATH") or os.getenv("AOITALK_MIGEMO_DIR")
                  or "C:/Asr/Plugin/migemo-0.40")
    limit = min(500, max(20, limit))
    prefix = reading(query)
    terms: dict[str, None] = {}

    def add(value: str) -> None:
        if value and len(terms) < limit:
            terms[value] = None

    add(unicodedata.normalize("NFKC", query.strip()).lower())
    add(prefix)
    add("".join(chr(ord(c) + 96) if "ぁ" <= c <= "ゖ" else c for c in prefix))
    rows = []
    if prefix:
        with _lock:
            rows = _dictionary(configured)
        index = bisect_left(rows, (prefix, []))
        for i in range(index, len(rows)):
            key, values = rows[i]
            if not key.startswith(prefix) or len(terms) >= limit:
                break
            add(key)
            for value in values:
                add(value)
    return {"success": True, "query": query, "terms": list(terms), "dictionary_available": bool(rows)}
