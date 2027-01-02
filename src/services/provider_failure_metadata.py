"""Safe, bounded provider HTTP failure metadata for terminal task outcomes.

Only structured status, bounded Retry-After, allowlisted provider categories,
and typed context limits are retained when the exception carries them.
Headers, tokens and raw bodies are never copied, and a quota cause is never
inferred from the status alone.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Mapping


MAX_RETRY_AFTER_SECONDS = 86_400.0

_QUOTA_CATEGORIES = frozenset({
    "insufficient_quota",
    "quota_exceeded",
    "billing_hard_limit_reached",
    "credit_balance_exhausted",
    "project_spend_limit_exceeded",
    "organization_spend_limit_exceeded",
})
_RATE_CATEGORIES = frozenset({"rate_limit_exceeded", "rate_limit_error", "too_many_requests"})
_CATEGORY_ALLOWLIST = _QUOTA_CATEGORIES | _RATE_CATEGORIES | frozenset({
    "authentication_error",
    "permission_error",
    "invalid_request_error",
    "server_error",
    "overloaded_error",
    "context_length_exceeded",
})
_CATEGORY_PATTERN = re.compile(r"[a-z][a-z0-9_]{2,63}")
_CONTEXT_CODES = frozenset({"context_length", "context_length_exceeded"})
_CONTEXT_STATUSES = frozenset({400, 413, 422})
_MAX_ERROR_BODY_LENGTH = 65_536
_MAX_CONTEXT_TOKENS = 2**31 - 1


def _status(exc: BaseException) -> int | None:
    response = getattr(exc, "response", None)
    for candidate in (
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(response, "status_code", None),
        getattr(exc, "code", None),
    ):
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int):
            value = candidate
        elif isinstance(candidate, str) and re.fullmatch(r"[0-9]{3}", candidate.strip()):
            value = int(candidate.strip())
        else:
            continue  # floats such as 429.7 are not valid HTTP statuses
        if 100 <= value <= 599:
            return value
    return None


def _header(exc: BaseException, name: str) -> Any:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    try:
        return headers.get(name)
    except Exception:
        return None


def retry_after_seconds(exc: BaseException) -> float | None:
    """Full provider wait for admission. Only the diagnostic projection is bounded."""
    raw = _header(exc, "retry-after")
    if raw is None:
        raw = _header(exc, "Retry-After")
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if text.isascii() and text.isdigit():
        value = float(text)
    else:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        value = (when - datetime.now(timezone.utc)).total_seconds()
        value = max(0.0, value)
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _category(exc: BaseException) -> str | None:
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, Mapping) else None
    sources = [error, body] if isinstance(error, Mapping) else [body]
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key in ("code", "type"):
            value = source.get(key)
            if isinstance(value, str):
                lowered = value.strip().lower()
                if _CATEGORY_PATTERN.fullmatch(lowered) and lowered in _CATEGORY_ALLOWLIST:
                    return lowered
    # SDK status errors mirror the body's code/type as attributes.  A quota
    # failure that only carries them must still be recognized as quota, so it
    # is never retried as a temporary 429.
    for key in ("code", "type"):
        value = getattr(exc, key, None)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if _CATEGORY_PATTERN.fullmatch(lowered) and lowered in _CATEGORY_ALLOWLIST:
                return lowered
    return None


def _error_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, (str, bytes)) and len(value) <= _MAX_ERROR_BODY_LENGTH:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, Mapping) else {}


def _is_context_code(value: Any) -> bool:
    return isinstance(value, str) and value in _CONTEXT_CODES


def _context_counts(limit: Any, actual: Any) -> dict[str, int]:
    counts = {}
    for key, value in (("context_window_tokens", limit), ("actual_input_tokens", actual)):
        if type(value) is int and 0 < value <= _MAX_CONTEXT_TOKENS:
            counts[key] = value
    return counts


def context_length_evidence(exc: BaseException) -> dict[str, int | str] | None:
    """Recognize explicit context overflows and retain only code, status and token counts."""
    status = _status(exc)
    if status not in _CONTEXT_STATUSES:
        return None
    payload = _error_mapping(getattr(exc, "body", None))
    error = _error_mapping(payload.get("error")) or payload
    metadata = _error_mapping(error.get("metadata"))
    raw = _error_mapping(metadata.get("raw"))
    raw_error = _error_mapping(raw.get("error")) or raw
    evidence: dict[str, int | str] = {"code": "context_length_exceeded", "http_status": status}
    for item in (raw_error, error):
        details = _error_mapping(item.get("details"))
        if (_is_context_code(item.get("code")) or _is_context_code(item.get("type"))
                or _is_context_code(details.get("type"))):
            return {**evidence, **_context_counts(details.get("limit"), details.get("actual"))}
    if _is_context_code(getattr(exc, "code", None)) or _is_context_code(getattr(exc, "type", None)):
        return evidence
    return None


def extract_provider_failure(exc: BaseException) -> dict[str, Any] | None:
    """Return allowlisted provider failure metadata or None."""

    status = _status(exc)
    if status is None:
        return None
    info: dict[str, Any] = {"http_status": status}
    retry_after = retry_after_seconds(exc)
    if retry_after is not None:
        info["retry_after_seconds"] = min(retry_after, MAX_RETRY_AFTER_SECONDS)
    overflow = context_length_evidence(exc)
    category = "context_length_exceeded" if overflow else _category(exc)
    if category is not None:
        info["provider_error_category"] = category
        info["quota_indicated"] = category in _QUOTA_CATEGORIES
    if overflow:
        info.update(_context_counts(overflow.get("context_window_tokens"), overflow.get("actual_input_tokens")))
    return info
