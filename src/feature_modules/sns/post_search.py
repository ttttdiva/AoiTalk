"""Yahoo リアルタイム検索による X の投稿検索(個人版だけ)。"""
from __future__ import annotations

import re

from ...services import yahoo_realtime_search_service as yahoo


def is_post_query(query: str) -> bool:
    """Return whether a query is asking for X/Twitter post evidence.

    URL-shaped status references are unambiguous.  The token checks cover
    natural-language requests (Japanese and English) while deliberately
    avoiding a bare single-letter ``x`` match.
    """

    value = str(query or "").strip()
    if not value:
        return False
    # A direct status URL is always an X intent, even when it is supplied
    # without an imperative verb (the URL-ingest caller uses this shape).
    try:
        if any(yahoo.x_status_id(token.rstrip(".,。！？!?")) for token in re.findall(r"https?://[^\s<>]+", value)):
            return True
        return bool(yahoo.looks_like_x_search_request(value))
    except Exception:
        # Keep search usable when the optional Yahoo parser is unavailable
        # during a partial installation; only unambiguous URL forms are
        # accepted by this fallback.
        return bool(
            re.search(
                r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/[^\s?#]*/?(?:status|statuses)/\d+",
                value,
                flags=re.IGNORECASE,
            )
        )


async def search(client, query: str, *, limit: int, privacy_gateway, base_url: str):
    return await yahoo.search_yahoo_realtime(
        client,
        query,
        limit=limit,
        privacy_gateway=privacy_gateway,
        base_url=base_url,
    )
