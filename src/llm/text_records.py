"""Line-oriented replies for internal model jobs. Keep source text out of logs."""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from unicodedata import normalize

logger = logging.getLogger(__name__)
_BULLET = re.compile(r"^(?:[-－*＊+•・●]|[0-9０-９]+[.)．）])\s*")
_SEPARATOR = re.compile("[:：]")
_COLUMNS = re.compile("[|｜]")


def log_dropped(job: str, count: int | Counter[str]) -> None:
    """Reason keys must be fixed by the reader. Never pass model text or exceptions."""
    if isinstance(count, Counter):
        if count:
            reasons = " ".join(f"{key}={n}" for key, n in sorted(count.items()))
            logger.warning("model reply job=%s dropped=%d %s", job, count.total(), reasons)
    elif count:
        logger.warning("model reply job=%s dropped=%d", job, count)


def split_columns(value: str, count: int) -> list[str]:
    """Only split the fixed prefix, leaving separators in the final text."""
    if count == 1:
        return [value.strip()]
    parts = [part.strip() for part in _COLUMNS.split(value, maxsplit=count - 1)]
    return parts + [""] * (count - len(parts))


def bounded_lines(lines: Iterable[str], max_chars: int) -> str:
    """Fit complete items in priority order, including the cost of newlines."""
    kept = []
    for line in lines:
        cost = len(line) + bool(kept)
        if cost <= max_chars:
            kept.append(line)
            max_chars -= cost
    return "\n".join(kept)


def _label(text: str) -> str:
    return normalize("NFKC", text).strip(" \t#*`【】[]").casefold()


def read_records(
    text: str,
    fields: Iterable[str] | Mapping[str, str],
    *,
    job: str,
    unlabelled_columns: str | None = None,
) -> list[tuple[str, str]]:
    """Read repeated 'label: value' or 'label:' followed by list items.

    Aliases map to the caller's field names. Only normalize the syntax, never
    names, identifiers or other content supplied as values.
    """
    pairs = fields.items() if isinstance(fields, Mapping) else ((name, name) for name in fields)
    names = {_label(alias): name for alias, name in pairs}
    rows = []
    dropped: Counter[str] = Counter()
    section = None
    pending = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(("```", "~~~")):
            if not pending:
                section = None
            continue
        bullet = _BULLET.match(line) if not line.startswith(("**", "＊＊")) else None
        if bullet:
            line = line[bullet.end():]
        key, *tail = _SEPARATOR.split(line, maxsplit=1)
        name = names.get(_label(key))
        if name is not None:
            if pending:
                dropped["line.empty_field"] += 1
            value = tail[0].strip() if tail else ""
            for mark in ("**", "＊＊"):
                if key.startswith(mark) and not key.endswith(mark):
                    value = value.removeprefix(mark).strip()
            if value:
                rows.append((name, value))
            pending = not value
            section = name if pending else None
        elif section and (bullet or (pending and not tail) or line.startswith(("[", "［"))):
            if line:
                rows.append((section, line))
                pending = False
            else:
                dropped["line.empty_bullet"] += 1
        elif unlabelled_columns and _COLUMNS.search(line):
            # Some models use the first column itself as the heading.
            rows.append((unlabelled_columns, line))
        elif tail or bullet:
            # A bad row inside a list must not orphan the following bullets.
            dropped["line.unknown_label" if tail else "line.extra_bullet"] += 1
    if pending:
        dropped["line.empty_field"] += 1
    log_dropped(job, dropped)
    return rows
