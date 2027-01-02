"""Pure ClipIngest v5 contract helpers shared with the Mobile fixtures.

Nothing here performs I/O.  ``mobile/src/lib/clip-ingest-v5.ts`` implements the
same validation, line slicing and normalization and both sides are checked
against ``mobile/src/lib/__tests__/fixtures/clip-ingest-v5/*.json``.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ...utils.url_text import WIDE_URL_BODY

SCHEMA_VERSION = 5
TITLE_LIMIT = 60
LEAD_LIMIT = 120
TEXT_LIMIT = 160
CAPTION_LIMIT = 60
LABEL_LIMIT = 40
TEXT_ITEM_LIMITS = {"brief": 3, "detailed": 8}
VERBATIM_KINDS = ("prompt", "code", "quote")

_SECRET_QUERY = re.compile(
    r"token|secret|password|passwd|key|auth|signature|sig|cookie|credential", re.I
)


class ContractError(ValueError):
    """The card violates the v5 contract."""


def normalize_newlines(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n")


def normalize_prompt(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or "")).strip()).lower()


def normalize_url(value: str) -> str:
    """Canonical URL used for URL rows and duplicate keys (same as Mobile)."""

    parts = urlsplit(str(value or "").strip())
    if (
        parts.scheme.lower() not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise ValueError("invalid URL")
    host = parts.hostname.lower().rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    scheme = parts.scheme.lower()
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host += f":{port}"
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    query = sorted(
        (key, item)
        for key, item in pairs
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, host, path, urlencode(query, doseq=True), ""))


def safe_source_url(value: str) -> str:
    """Normalize a URL and reject credential-bearing query parameters."""

    url = normalize_url(value)
    if any(
        _SECRET_QUERY.search(key)
        for key, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)
    ):
        raise ValueError("URL contains credentials")
    return url


REDACTED_URL = "[REDACTED_URL]"
_ANY_URL = re.compile(rf"[A-Za-z][A-Za-z0-9+.-]*://{WIDE_URL_BODY}")


def _url_has_credentials(token: str) -> bool:
    try:
        parts = urlsplit(token)
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            return True
        keys = [key for key, _ in parse_qsl(parts.query, keep_blank_values=True)]
        keys += [key for key, _ in parse_qsl(parts.fragment, keep_blank_values=True)]
    except ValueError:
        return True
    return any(_SECRET_QUERY.search(key) for key in keys)


def redact_secret_urls(text: str) -> str:
    """Copy for external sends (Jev / generation / research).

    URLs with userinfo or token/secret/key/password/sig/auth-like query
    parameters become ``[REDACTED_URL]``.  URLs never span lines, so line
    numbers stay identical to the stored original, against which line ranges
    are sliced.
    """

    return _ANY_URL.sub(
        lambda match: REDACTED_URL if _url_has_credentials(match.group(0)) else match.group(0),
        str(text or ""),
    )


def redact_mapping(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secret_urls(value)
    if isinstance(value, list):
        return [redact_mapping(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_mapping(item) for key, item in value.items()}
    return value


def key_hash(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def source_lines(text: str) -> list[str]:
    return normalize_newlines(text).split("\n")


def slice_lines(sources: dict[str, str], span: dict[str, Any]) -> str:
    source = span.get("source_id")
    start, end = span.get("start_line"), span.get("end_line")
    if source not in sources or type(start) is not int or type(end) is not int:
        raise ContractError("invalid source range")
    lines = source_lines(sources[source])
    if start < 1 or end < start or end > len(lines):
        raise ContractError("source range outside input")
    return "\n".join(lines[start - 1 : end])


# A label written before a prompt in pasted text ("Negative prompt: ...").
# Only the label at the very start of the range is removed; the body is kept.
_FIELD_LABEL = re.compile(
    r"^[ \t]*(?:negative[ \t]*prompt|prompt|ネガティブ(?:[ \t]*プロンプト)?|プロンプト)[ \t]*[:：][ \t]*",
    re.IGNORECASE,
)


def strip_field_label(value: str) -> str:
    """Remove a known prompt label at the start of the first line only."""

    return _FIELD_LABEL.sub("", value, count=1)


def slice_field_range(sources: dict[str, str], span: dict[str, Any]) -> str:
    """Field value from a line range (typed blocks keep the raw range)."""

    return strip_field_label(slice_lines(sources, span))


def _bounded(value: Any, limit: int, name: str) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ContractError(f"invalid {name}")
    return value


def _range(value: Any, sources: dict[str, str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError("invalid source range")
    span = {
        "source_id": value.get("source_id"),
        "start_line": value.get("start_line"),
        "end_line": value.get("end_line"),
    }
    slice_lines(sources, span)
    return span


def validate_output(
    output: Any,
    *,
    sources: dict[str, str],
    detail_level: str = "brief",
    field_ids: Iterable[str] = (),
    verbatim_field_ids: Iterable[str] = (),
    supertag_ids: Iterable[str] = (),
    target_ids: Iterable[str] = (),
    preview_ids: Iterable[str] = (),
    upload_ids: Iterable[str] = (),
    folded: bool = True,
) -> dict[str, Any]:
    """Validate schema, limits, IDs and ranges; return a normalized copy.

    Unknown decision IDs fall back to ``None``/``none`` (spec 4.3).  Every
    upload appears exactly once in ``items``; missing uploads are appended.
    No semantic heuristics are applied here.
    """

    if not isinstance(output, dict) or output.get("schema_version") != SCHEMA_VERSION:
        raise ContractError("invalid schema version")
    if detail_level not in TEXT_ITEM_LIMITS:
        raise ContractError("invalid detail level")
    field_ids = tuple(str(item) for item in field_ids)
    verbatim_ids = {str(item) for item in verbatim_field_ids}
    upload_ids = tuple(str(item) for item in upload_ids)
    title = _bounded(output.get("title"), TITLE_LIMIT, "title")
    lead = _bounded(output.get("lead", ""), LEAD_LIMIT, "lead")
    decision: dict[str, Any] | None = None
    if folded:
        raw = output.get("decision")
        if not isinstance(raw, dict):
            raise ContractError("invalid decision")
        target = raw.get("target_id")
        tag = raw.get("supertag_id")
        preview = raw.get("preview")
        difficulty = raw.get("difficulty")
        targets = {str(item) for item in target_ids}
        tags = {str(item) for item in supertag_ids}
        previews = {str(item) for item in preview_ids}
        decision = {
            "target_id": target if isinstance(target, str) and target in targets else None,
            "supertag_id": tag if isinstance(tag, str) and tag in tags else "none",
            "preview": preview if isinstance(preview, str) and preview in previews else "none",
            "difficulty": float(difficulty)
            if type(difficulty) in (int, float) and difficulty == difficulty
            else 0.0,
        }
    fields = output.get("fields", {})
    items = output.get("items")
    if not isinstance(fields, dict) or not isinstance(items, list):
        raise ContractError("invalid fields or items")
    result_fields: dict[str, Any] = {}
    for field_id, value in fields.items():
        if field_id not in field_ids:
            raise ContractError("unknown field")
        if isinstance(value, dict):
            result_fields[field_id] = _range(value, sources)
        elif field_id in verbatim_ids:
            raise ContractError("verbatim field requires source range")
        elif isinstance(value, str):
            result_fields[field_id] = value
        elif isinstance(value, list) and all(isinstance(entry, str) for entry in value):
            result_fields[field_id] = list(value)
        else:
            raise ContractError("invalid field value")
    normalized: list[dict[str, Any]] = []
    seen_uploads: set[str] = set()
    text_count = 0
    for item in items:
        if not isinstance(item, dict):
            raise ContractError("invalid item")
        kind = item.get("type")
        if kind == "text":
            text_count += 1
            normalized.append({"type": "text", "text": _bounded(item.get("text"), TEXT_LIMIT, "text")})
        elif kind == "image":
            upload = item.get("upload_id")
            if upload not in upload_ids or upload in seen_uploads:
                raise ContractError("invalid image")
            seen_uploads.add(upload)
            normalized.append(
                {
                    "type": "image",
                    "upload_id": upload,
                    "caption": _bounded(item.get("caption", ""), CAPTION_LIMIT, "caption"),
                }
            )
        elif kind == "verbatim":
            if item.get("kind") not in VERBATIM_KINDS:
                raise ContractError("invalid verbatim kind")
            normalized.append(
                {
                    "type": "verbatim",
                    "kind": item["kind"],
                    "label": _bounded(item.get("label"), LABEL_LIMIT, "label"),
                    **_range(item, sources),
                }
            )
        else:
            raise ContractError("unknown item")
    if text_count > TEXT_ITEM_LIMITS[detail_level]:
        raise ContractError("too many text items")
    for upload in upload_ids:
        if upload not in seen_uploads:
            normalized.append({"type": "image", "upload_id": upload, "caption": ""})
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "title": title,
        "lead": lead,
        "fields": result_fields,
        "items": normalized,
    }
    if decision is not None:
        result["decision"] = decision
    return result


def comparable_text(value: Any) -> str:
    """Compare ignoring whitespace, punctuation/symbols, width and case."""

    return "".join(ch for ch in unicodedata.normalize("NFKC", str(value or "")) if ch.isalnum()).lower()


def field_texts(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    for value in values:
        if isinstance(value, list):
            result.extend(str(item) for item in value)
            result.append("; ".join(str(item) for item in value))
        elif isinstance(value, (str, int, float)):
            result.append(str(value))
    return result


def is_redundant_text(text: str, known: Iterable[str]) -> bool:
    """A text row repeating the lead or a field value adds nothing."""

    key = comparable_text(text)
    return bool(key) and any(key == comparable_text(item) for item in known if item)


def materialize(
    validated: dict[str, Any],
    *,
    sources: dict[str, str],
    urls: Iterable[str] = (),
) -> dict[str, Any]:
    """Return the stored structure (topic + ordered child rows + URL rows)."""

    fields = {
        key: slice_field_range(sources, value) if isinstance(value, dict) else value
        for key, value in validated["fields"].items()
    }
    children: list[dict[str, Any]] = []
    lead = str(validated.get("lead") or "")
    if lead.strip():
        # The lead is shown in the outline as the first text row as well.
        children.append({"type": "text", "text": lead})
    known = [lead, *field_texts(fields.values())]
    for item in validated["items"]:
        if item["type"] == "text" and is_redundant_text(item["text"], known):
            continue
        if item["type"] == "verbatim":
            children.append(
                {
                    "type": "verbatim",
                    "kind": item["kind"],
                    "label": item["label"],
                    "content": slice_lines(sources, item),
                }
            )
        else:
            children.append(dict(item))
    for url in dict.fromkeys(normalize_url(value) for value in urls):
        children.append({"type": "url", "text": url})
    return {
        "title": validated["title"],
        "description": validated["lead"],
        "supertag_id": (validated.get("decision") or {}).get("supertag_id", "none"),
        "fields": fields,
        "children": children,
    }


def validate_and_materialize(
    output: Any,
    *,
    sources: dict[str, str],
    urls: Iterable[str] = (),
    **kwargs: Any,
) -> dict[str, Any]:
    return materialize(
        validate_output(output, sources=sources, **kwargs), sources=sources, urls=urls
    )
