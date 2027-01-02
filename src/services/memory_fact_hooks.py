"""利用者本人の型付き事実(scoped memory の1種)を扱う追加機能の窓口。

追加機能を持たない配布版では、既存の記憶に事実欄があっても読み出さず(None)、
事実の作成・訂正は受け付けない。
"""
from __future__ import annotations

from typing import Any

__all__ = [
    "PERSONAL_FACT", "PersonalFactError", "is_older_personal_fact", "normalize_personal_fact",
    "personal_fact_content", "personal_fact_from_metadata", "personal_fact_identity",
    "validate_personal_fact_evidence",
]

#: structured_data 上の事実欄の名前。
PERSONAL_FACT = "personal_fact"


class PersonalFactError(ValueError):
    """Invalid personal fact or unverified source."""


def _unavailable(*_args: Any, **_kwargs: Any) -> Any:
    raise PersonalFactError("この版では利用者の事実記憶を扱えません")


def personal_fact_from_metadata(metadata: Any) -> None:
    return None


normalize_personal_fact = _unavailable
validate_personal_fact_evidence = _unavailable
personal_fact_identity = _unavailable
personal_fact_content = _unavailable
is_older_personal_fact = _unavailable

# edition:personal begin personal
from .personal_knowledge import (  # noqa: E402
    PERSONAL_FACT,
    PersonalFactError,
    is_older_personal_fact,
    normalize_personal_fact,
    personal_fact_content,
    personal_fact_from_metadata,
    personal_fact_identity,
    validate_personal_fact_evidence,
)
# edition:personal end personal
