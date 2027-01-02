"""Editable Docs ``doc_block`` payloads for loss-sensitive source ranges."""
from __future__ import annotations

import hashlib
from typing import Any

from .contract import normalize_newlines

LABEL_LIMIT = 120


def clean_label(value: Any, limit: int = LABEL_LIMIT) -> str:
    return " ".join(str(value or "").split())[:limit]


def doc_block_body(
    content: Any,
    *,
    kind: str,
    label: str,
    source_id: str,
    start_line: int,
    end_line: int,
    source_type: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    """Build the typed block body (spec 1: ``format=doc_block``).

    Only LF newline normalization is applied so source hashes and line
    ranges stay stable.  ``code`` becomes a code block; prompts and quotes
    are markdown blocks.
    """

    text = normalize_newlines(content)
    block_type = "code" if str(kind or "").strip().lower() in {"code", "script"} else "markdown"
    start = max(1, int(start_line or 1))
    end = max(start, int(end_line or start))
    return {
        "format": "doc_block",
        "block_type": block_type,
        "content": text,
        "label": clean_label(label) or "原文",
        "clip_ingest": {
            "source_id": str(source_id or ""),
            "source_type": str(source_type or ""),
            "source_url": str(source_url or ""),
            "kind": str(kind or ""),
            "start_line": start,
            "end_line": end,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "char_count": len(text),
            "line_count": text.count("\n") + 1,
            "blank_line_count": sum(line == "" for line in text.split("\n")),
        },
    }
