"""Shared title, search text and field-key conventions for project records."""

from datetime import datetime
from typing import Any


def record_field_key(label: str) -> str:
    import re

    key = re.sub(r"[^a-zA-Z0-9_\-\u3040-\u30ff\u3400-\u9fff]+", "_", label)
    key = key.strip("_").lower()
    return key or f"field_{datetime.utcnow().timestamp():.0f}"


def materialize_record_row(values: dict[str, Any], fields: list[Any]) -> dict[str, Any]:
    title_field = next((field for field in fields if field.is_title), None)
    if title_field is None and fields:
        title_field = fields[0]
    title_value = values.get(title_field.key) if title_field else None
    title = None if title_value in (None, "") else str(title_value)[:500]
    search_text = " ".join(
        str(values.get(field.key))
        for field in fields
        if values.get(field.key) not in (None, "")
    )[:8000]
    return {"title": title, "search_text": search_text}
