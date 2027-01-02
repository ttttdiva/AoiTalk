"""Read the optional event catalog without retaining its private contents."""

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .storage_roots import StorageError, assert_no_links, is_link


@dataclass(frozen=True)
class ImportEvent:
    name: str
    day: date
    venue: str
    event_url: str


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return "T" in value or " " in value
    except ValueError:
        return False


def _results(value):
    # Empty objects, placeholders and zero quantities are not evidence.
    if isinstance(value, list):
        return any(_results(item) for item in value if isinstance(item, dict))
    if isinstance(value, dict):
        # An explicit zero quantity or failed purchase cannot establish attendance.
        for key in ("quantity", "count"):
            if key in value and (
                isinstance(value[key], bool)
                or not isinstance(value[key], (int, float))
                or value[key] <= 0
            ):
                return False
        if value.get("success") is False:
            return False
        if str(value.get("status", "")).strip().lower() in {
            "failed",
            "cancelled",
            "canceled",
            "planned",
        }:
            return False
        # A result must identify an acquired item; status text alone is not evidence.
        return any(
            _results(value.get(key))
            for key in ("item", "item_name", "title", "name", "items")
        )
    if isinstance(value, str):
        return bool(value.strip())
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _purchase_results(value):
    return isinstance(value, (list, dict)) and _results(value)


def find_event(root: str, day: date) -> ImportEvent | None:
    if not root:
        return None
    try:
        path = Path(root)
        if not path.is_absolute() or path == Path(path.anchor):
            return None
        path = assert_no_links(path)
        if not path.is_dir():
            return None
        matches = []
        for child in path.iterdir():
            if is_link(child.lstat()) or not child.is_dir():
                continue
            source = child / "event.json"
            if not source.exists():
                continue
            assert_no_links(source)
            if not source.is_file() or source.stat().st_size > 1_000_000:
                return None
            payload = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return None
            event = payload.get("event", payload)
            if not isinstance(event, dict):
                return None
            metadata = payload.get("metadata")
            if not isinstance(metadata, dict):
                metadata = {}

            def get(key):
                return event.get(key, payload.get(key, metadata.get(key)))

            raw_date = get("date")
            if not isinstance(raw_date, str):
                continue
            try:
                event_day = date.fromisoformat(raw_date)
            except ValueError:
                continue
            if raw_date != event_day.isoformat() or event_day != day:
                continue
            name = get("name")
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
                return None
            circles = payload.get("circles", event.get("circles", []))
            if isinstance(circles, dict):
                circles = list(circles.values())
            circle_results = (
                any(
                    _purchase_results(circle.get("purchase_results"))
                    for circle in circles
                    if isinstance(circle, dict)
                )
                if isinstance(circles, list)
                else False
            )
            matches.append(
                (
                    ImportEvent(
                        name.strip(),
                        event_day,
                        get("venue") if isinstance(get("venue"), str) else "",
                        get("event_url") if isinstance(get("event_url"), str) else "",
                    ),
                    get("completed") is True
                    and (
                        _timestamp(get("shopping_started_at"))
                        or _timestamp(get("shopping_ended_at"))
                        or _purchase_results(get("purchase_results"))
                        or circle_results
                    ),
                )
            )
        return matches[0][0] if len(matches) == 1 and matches[0][1] else None
    except (OSError, ValueError, RuntimeError, UnicodeError, StorageError):
        return None
