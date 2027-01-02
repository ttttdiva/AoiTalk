"""Typed personal facts, stored only in the existing user-scoped memory.

No inference, OCR, permission grant, or database access occurs here.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Mapping
from datetime import date
from typing import Any

PERSONAL_FACT = "personal_fact"


class PersonalFactError(ValueError):
    """Invalid personal fact or unverified source."""


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        raise PersonalFactError("personal fact fields must be text")
    value = value.strip()
    if not value or len(value) > limit or any(
        unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in value
    ):
        raise PersonalFactError("invalid personal fact field")
    return value


def normalize_personal_fact(value: Any) -> dict[str, str]:
    """Flexible category/field names, exact display value, optional observation date."""
    if not isinstance(value, Mapping) or set(value) - {
        "category", "field", "value", "observed_on",
    }:
        raise PersonalFactError("invalid personal fact fields")
    fact = {
        "category": _text(value.get("category"), 48),
        "field": _text(value.get("field"), 80),
        "value": _text(value.get("value"), 500),
    }
    observed = value.get("observed_on")
    if observed is not None and observed != "":
        if not isinstance(observed, str):
            raise PersonalFactError("observation date must be YYYY-MM-DD")
        try:
            parsed = date.fromisoformat(observed)
        except ValueError as exc:
            raise PersonalFactError("observation date must be YYYY-MM-DD") from exc
        if observed != parsed.isoformat():
            raise PersonalFactError("observation date must be YYYY-MM-DD")
        fact["observed_on"] = observed
    return fact


def personal_fact_from_metadata(metadata: Any) -> dict[str, str] | None:
    if not isinstance(metadata, Mapping) or PERSONAL_FACT not in metadata:
        return None
    return normalize_personal_fact(metadata[PERSONAL_FACT])


def personal_fact_identity(fact: Mapping[str, str]) -> str:
    parts = [
        unicodedata.normalize("NFKC", fact[key]).casefold().strip()
        for key in ("category", "field")
    ]
    return "personal-fact:" + hashlib.sha256(
        "\0".join(parts).encode("utf-8")
    ).hexdigest()


def personal_fact_content(fact: Mapping[str, str]) -> str:
    text = f"{fact['category']} / {fact['field']}: {fact['value']}"
    if fact.get("observed_on"):
        text += f" (確認日: {fact['observed_on']})"
    return text


def validate_personal_fact_evidence(
    fact: Mapping[str, str], *, quote: Any, source: Any,
) -> None:
    """Require an exact owner statement, not a model-generated value."""
    if not isinstance(quote, str) or not isinstance(source, str):
        raise PersonalFactError("an exact user statement is required")
    if not quote.strip() or len(quote) > 2000 or quote not in source:
        raise PersonalFactError("personal fact evidence does not match the user message")
    if fact["value"] not in quote or (
        fact.get("observed_on") and fact["observed_on"] not in quote
    ):
        raise PersonalFactError("personal fact value/date is not in the user statement")


def is_older_personal_fact(
    previous: Mapping[str, str], incoming: Mapping[str, str],
) -> bool:
    """An undated or older observation must not replace a dated observation."""
    old_date = previous.get("observed_on")
    new_date = incoming.get("observed_on")
    return bool(old_date and (not new_date or new_date < old_date))
