"""UTC timestamps for persisted events."""

from datetime import datetime, timezone
import os
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def resolve_timezone(timezone_name: str | None = None) -> ZoneInfo | None:
    """Resolve the configured zone, or use the server's local zone when unset."""
    name = str(timezone_name or os.getenv("AOITALK_TIMEZONE") or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError(
            "Invalid AOITALK_TIMEZONE; configure an IANA timezone such as Asia/Tokyo"
        ) from exc


def utc_isoformat(value: Any) -> str | None:
    """Format a database UTC timestamp as ISO 8601 with a Z suffix."""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
