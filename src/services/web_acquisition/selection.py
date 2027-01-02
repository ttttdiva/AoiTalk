"""Validate measured backend choices; unavailable adapters remain unavailable."""
from datetime import date
import json
from pathlib import Path

CORPUS_REVISION = "f666acce764bf555"

CONSERVATIVE = {
    # Static HTML: Scrapling parses the HTML fetched by the guarded HTTP path;
    # the existing BeautifulSoup extractor is the single fallback parser.
    "html": ("scrapling", "http"),
    "selector": ("scrapling", None),
    # Public JS rendering / screenshots: Firecrawl Local (Chrome via --browser auto).
    "javascript": ("firecrawl", None),
    "document": ("document_worker", "firecrawl"),
    "map": ("firecrawl", None),
    "crawl": ("firecrawl", None),
    "batch": ("firecrawl", None),
    "private": ("scrapling", "http"),
}
VERSION_KEYS = frozenset({"firecrawl_checksum", "scrapling_version", "chromium_major", "sanitizer_version", "corpus_revision"})
_CHOICES = {
    "html": {"scrapling", "http"},
    "selector": {"scrapling"},
    "private": {"scrapling", "http"},
    "javascript": {"firecrawl"},
    "document": {"document_worker", "firecrawl"},
    "map": {"firecrawl"},
    "crawl": {"firecrawl"},
    "batch": {"firecrawl"},
}


def load_selection(profile, path, versions, *, today=None):
    """Return (effective profile, choices); reject incomplete or stale evidence."""
    conservative = dict(CONSERVATIVE)
    if profile != "measured" or set(versions) != VERSION_KEYS or not all(versions.values()):
        return "conservative", conservative
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        measured = date.fromisoformat(data["measured_at"])
        age = ((today or date.today()) - measured).days
        if not 0 <= age <= 90 or data["versions"] != versions:
            return "conservative", conservative
        raw = data["choices"]
        if set(raw) != set(CONSERVATIVE):
            return "conservative", conservative
        choices = {}
        for purpose, choice in raw.items():
            first, fallback = choice["primary"], choice["fallback"]
            allowed = _CHOICES[purpose]
            if first not in allowed or (fallback is not None and fallback not in allowed):
                return "conservative", conservative
            if first == fallback:
                return "conservative", conservative
            choices[purpose] = (first, fallback)
        return "measured", choices
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "conservative", conservative
