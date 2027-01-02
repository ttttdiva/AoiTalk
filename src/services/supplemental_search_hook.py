"""Docsの検索結果へ、追加の保存先の該当記録を添えるための汎用フック。

何も登録されていなければ常に空を返す。
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

Provider = Callable[[Any, str, int], Awaitable[list[dict[str, Any]]]]

_provider: Provider | None = None


def register_provider(provider: Provider | None) -> None:
    global _provider
    _provider = provider


async def related_records(user_id: Any, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
    """追加の該当記録。失敗しても本来の検索は止めない。"""

    if _provider is None or not user_id or not str(query or "").strip():
        return []
    try:
        return list(await _provider(user_id, str(query), limit))
    except Exception:
        logger.warning("supplemental search failed", exc_info=True)
        return []


def format_lines(records: list[dict[str, Any]]) -> list[str]:
    """テキストで返す検索ツール向けの表示。"""

    if not records:
        return []
    lines = ["", "関連記録:"]
    for record in records:
        links = " ".join(
            f"{name}={record[key]}"
            for key, name in (("url", "開く"), ("original_url", "原本"))
            if record.get(key)
        )
        lines.append(
            f"- [{record.get('kind', '')}] {record.get('title', '')} | {record.get('snippet', '')} {links}".rstrip()
        )
    return lines
