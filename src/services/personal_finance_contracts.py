"""F1 personal finance ENTRY contracts.

Scope: owner-confirmed finance ENTRY (income / expense) append only.
No receipts, summaries, UI, monetary parser/formatter, automatic duplicate
acceptance, inferred rates, update, or delete.

``FinanceActor`` issuance is a *trusted caller convention*, not an
authentication proof.  The factories keep model actors and owner actors
separable so a model-facing caller cannot claim owner confirmation.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

ACTOR_USER_ACTION = "user_action"
ACTOR_MODEL = "model"
ACTOR_KINDS = frozenset({ACTOR_USER_ACTION, ACTOR_MODEL})

MAX_AMOUNT_MINOR = 9_007_199_254_740_991
MAX_SOURCE_BYTE_SIZE = 10_485_760
MAX_CATEGORY_LENGTH = 80
MAX_ACCOUNT_ALIAS_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 200
MAX_MEMO_LENGTH = 200
MAX_MIME_TYPE_LENGTH = 128
MAX_IDEMPOTENCY_KEY_LENGTH = 128
MAX_SOURCE_SHA256_LENGTH = 64
MAX_MATCH_REASONS = 12
MAX_DECISION_REASON_LENGTH = 200

SUPPORTED_ENTRY_KINDS = frozenset({"income", "expense"})
UNSUPPORTED_ENTRY_KINDS = frozenset({"balance", "transfer", "adjustment"})

#: 確定行の出所。``personal_finance_entries.origin_kind`` と同じ値。
ORIGIN_MANUAL = "manual"
ORIGIN_STATEMENT = "statement_import"
ORIGIN_RECEIPT = "receipt"
ORIGIN_KINDS = (ORIGIN_MANUAL, ORIGIN_STATEMENT, ORIGIN_RECEIPT)

_ROW_FIELDS = (
    "row_ref",
    "occurred_on",
    "kind",
    "amount_minor",
    "currency",
    "account_alias",
    "category",
    "description",
    "memo",
)
_OPTIONAL_ROW_FIELDS = frozenset({"category", "description", "memo"})
_SOURCE_FIELDS = (
    "source_ref",
    "source_sha256",
    "mime_type",
    "byte_size",
    "locator",
    "match_reasons",
)
_OPTIONAL_SOURCE_FIELDS = frozenset({"locator", "match_reasons"})
_FORBIDDEN_ROW_FIELDS = frozenset(
    {
        "actor",
        "actor_owner_user_id",
        "confirmed_digest",
        "content_digest",
        "idempotency_key",
        "owner",
        "owner_id",
        "owner_user_id",
        "payload",
        "session",
        "session_id",
        "tenant_id",
        "user_id",
    }
)
_FORBIDDEN_SOURCE_FIELDS = frozenset(
    {
        "actor",
        "actor_owner_user_id",
        "bytes_",
        "content",
        "data",
        "file_path",
        "owner",
        "owner_id",
        "owner_user_id",
        "path",
        "payload",
        "session",
        "session_id",
        "uri",
        "url",
    }
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REASON_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


class FinanceContractError(ValueError):
    """Bounded F1 contract rejection."""


class FinanceActorNotAllowed(FinanceContractError):
    """Actor kind is not allowed to append an owner-confirmed entry."""


class FinanceDigestMismatch(FinanceContractError):
    """Caller supplied digest does not bind the normalized entry content."""


class FinanceConflict(FinanceContractError):
    """Same owner + idempotency key already holds different content."""


class FinanceDuplicateRowRef(FinanceContractError):
    """Same owner already stored the row_ref with a different operation."""


class FinanceIdempotencyRace(FinanceContractError):
    """Concurrent insert collided on the owner + idempotency key unique index."""


class FinanceNotFound(FinanceContractError):
    """The owner-scoped finance record does not exist."""


class FinanceInputError(FinanceContractError):
    """The statement or import request cannot be used."""


class FinanceStateConflict(FinanceConflict):
    """Stored finance state rejects this operation."""


_ISSUER_SENTINEL = object()


@dataclass(frozen=True)
class FinanceActor:
    """Frozen actor descriptor; construct through the module factories only."""

    kind: str
    owner_user_id: UUID
    _issuer: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer is not _ISSUER_SENTINEL:
            raise FinanceActorNotAllowed(
                "FinanceActor must be issued by finance_owner_actor or "
                "finance_model_actor"
            )
        if self.kind not in ACTOR_KINDS:
            raise FinanceActorNotAllowed(f"unsupported actor kind: {self.kind!r}")
        if not isinstance(self.owner_user_id, UUID):
            raise FinanceContractError("actor owner_user_id must be a UUID")

    @property
    def is_owner_action(self) -> bool:
        return self.kind == ACTOR_USER_ACTION

    @property
    def is_model(self) -> bool:
        return self.kind == ACTOR_MODEL


def finance_owner_actor(owner_user_id: UUID) -> FinanceActor:
    """Issue an owner (human action) actor for one owner scope."""

    return FinanceActor(
        kind=ACTOR_USER_ACTION,
        owner_user_id=owner_user_id,
        _issuer=_ISSUER_SENTINEL,
    )


def finance_model_actor(owner_user_id: UUID) -> FinanceActor:
    """Issue a model actor; it can never append a confirmed entry."""

    return FinanceActor(
        kind=ACTOR_MODEL,
        owner_user_id=owner_user_id,
        _issuer=_ISSUER_SENTINEL,
    )


def _normalized_key(key: object) -> str:
    return str(key).strip().lower().replace("-", "_")


def _require_mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FinanceContractError(f"{label} must be a mapping")
    return value


def _reject_unknown_fields(
    mapping: Mapping[str, Any],
    *,
    allowed: tuple[str, ...],
    forbidden: frozenset[str],
    label: str,
) -> None:
    for raw_key in mapping:
        key = _normalized_key(raw_key)
        if key in forbidden:
            raise FinanceContractError(f"{label} must not carry field {key!r}")
        if key not in allowed:
            raise FinanceContractError(f"{label} has unsupported field {key!r}")


def _parse_uuid(value: object, label: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError as exc:
            raise FinanceContractError(f"{label} must be a UUID") from exc
    raise FinanceContractError(f"{label} must be a UUID")


def _parse_occurred_on(value: object) -> date:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise FinanceContractError("occurred_on must be an explicit YYYY-MM-DD date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise FinanceContractError("occurred_on must be a valid calendar date") from exc


def _parse_amount_minor(value: object) -> int:
    if type(value) is not int:  # bool and float are excluded on purpose
        raise FinanceContractError("amount_minor must be an integer minor amount")
    if value < 0 or value > MAX_AMOUNT_MINOR:
        raise FinanceContractError(
            f"amount_minor must be within 0..{MAX_AMOUNT_MINOR}"
        )
    return value


def _parse_currency(value: object) -> str:
    if not isinstance(value, str):
        raise FinanceContractError("currency must be a 3-letter uppercase code")
    if len(value) != 3 or not value.isalpha() or not value.isupper():
        raise FinanceContractError("currency must be a 3-letter uppercase code")
    return value


def _parse_alias(value: object) -> str:
    if not isinstance(value, str):
        raise FinanceContractError("account_alias must be a string")
    alias = value.strip()
    if not alias or len(alias) > MAX_ACCOUNT_ALIAS_LENGTH:
        raise FinanceContractError(
            f"account_alias must be 1..{MAX_ACCOUNT_ALIAS_LENGTH} characters"
        )
    return alias


def _parse_category(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise FinanceContractError("category must be a string or null")
    category = value.strip()
    if not category:
        return None
    if len(category) > MAX_CATEGORY_LENGTH:
        raise FinanceContractError(
            f"category must be at most {MAX_CATEGORY_LENGTH} characters"
        )
    return category


def _parse_optional_text(value: object, label: str, limit: int) -> str | None:
    """制御文字を空白にして前後を落とす。空なら ``None``。"""

    if value is None:
        return None
    if not isinstance(value, str):
        raise FinanceContractError(f"{label} must be a string or null")
    text = _CONTROL_RE.sub(" ", value).strip()
    if not text:
        return None
    if len(text) > limit:
        raise FinanceContractError(f"{label} must be at most {limit} characters")
    return text


@dataclass(frozen=True)
class FinanceRow:
    """Normalized finance ENTRY row (private content, integer fixtures only)."""

    row_ref: UUID
    occurred_on: date
    kind: str
    amount_minor: int
    currency: str
    account_alias: str
    category: str | None = None
    description: str | None = None
    memo: str | None = None

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> "FinanceRow":
        mapping = _require_mapping(row, "row")
        _reject_unknown_fields(
            mapping,
            allowed=_ROW_FIELDS,
            forbidden=_FORBIDDEN_ROW_FIELDS,
            label="row",
        )
        required = [name for name in _ROW_FIELDS if name not in _OPTIONAL_ROW_FIELDS]
        missing = [name for name in required if name not in mapping]
        if missing:
            raise FinanceContractError(
                "row is missing required field(s): " + ", ".join(sorted(missing))
            )
        kind = mapping["kind"]
        if not isinstance(kind, str):
            raise FinanceContractError("kind must be a string")
        normalized_kind = kind.strip().lower()
        if normalized_kind in UNSUPPORTED_ENTRY_KINDS:
            raise FinanceContractError(
                f"kind {normalized_kind!r} is not supported by the F1 entry slice"
            )
        if normalized_kind not in SUPPORTED_ENTRY_KINDS:
            raise FinanceContractError("kind must be income or expense")
        return cls(
            row_ref=_parse_uuid(mapping["row_ref"], "row_ref"),
            occurred_on=_parse_occurred_on(mapping["occurred_on"]),
            kind=normalized_kind,
            amount_minor=_parse_amount_minor(mapping["amount_minor"]),
            currency=_parse_currency(mapping["currency"]),
            account_alias=_parse_alias(mapping["account_alias"]),
            category=_parse_category(mapping.get("category")),
            description=_parse_optional_text(
                mapping.get("description"), "description", MAX_DESCRIPTION_LENGTH
            ),
            memo=_parse_optional_text(mapping.get("memo"), "memo", MAX_MEMO_LENGTH),
        )

    def to_canonical(self) -> dict[str, Any]:
        """正規化した行。``description`` / ``memo`` は値がある行だけに含める。

        既存の行の確認ダイジェストは、この2項目を持たない形で計算済みのため、
        空のときは出力しないことで同じダイジェストを保つ。
        """

        canonical = {
            "row_ref": str(self.row_ref),
            "occurred_on": self.occurred_on.isoformat(),
            "kind": self.kind,
            "amount_minor": self.amount_minor,
            "currency": self.currency,
            "account_alias": self.account_alias,
            "category": self.category,
        }
        if self.description is not None:
            canonical["description"] = self.description
        if self.memo is not None:
            canonical["memo"] = self.memo
        return canonical


def _parse_locator(value: object) -> dict[str, Any] | None:
    """出典の中の位置。明細 CSV は行番号と元 bytes の範囲。"""

    if value is None:
        return None
    mapping = _require_mapping(value, "locator")
    if mapping.get("kind") != "csv_line" or set(mapping) != {"kind", "line", "byte_start", "byte_end"}:
        raise FinanceContractError("locator must be a csv_line position")
    values = {}
    for name, minimum in (("line", 1), ("byte_start", 0), ("byte_end", 1)):
        item = mapping[name]
        if type(item) is not int or item < minimum or item > MAX_SOURCE_BYTE_SIZE:
            raise FinanceContractError(f"locator {name} is out of range")
        values[name] = item
    if values["byte_end"] <= values["byte_start"]:
        raise FinanceContractError("locator range is empty")
    return {"kind": "csv_line", **values}


def _parse_match_reasons(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise FinanceContractError("match_reasons must be a list")
    if len(value) > MAX_MATCH_REASONS or any(
        not isinstance(item, str) or not _REASON_RE.match(item) for item in value
    ):
        raise FinanceContractError("match_reasons are invalid")
    return tuple(dict.fromkeys(value))


@dataclass(frozen=True)
class FinanceSource:
    """Private source descriptor; no paths, URLs, or content bytes.

    ``locator`` は出典の中の位置（明細 CSV の行番号と bytes 範囲）、
    ``match_reasons`` は本人が重複の疑いを確認して登録したときの照合理由コード。
    """

    source_ref: UUID
    source_sha256: str
    mime_type: str
    byte_size: int
    locator: Mapping[str, Any] | None = None
    match_reasons: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, source: Mapping[str, Any]) -> "FinanceSource":
        mapping = _require_mapping(source, "source")
        _reject_unknown_fields(
            mapping,
            allowed=_SOURCE_FIELDS,
            forbidden=_FORBIDDEN_SOURCE_FIELDS,
            label="source",
        )
        required = [name for name in _SOURCE_FIELDS if name not in _OPTIONAL_SOURCE_FIELDS]
        missing = [name for name in required if name not in mapping]
        if missing:
            raise FinanceContractError(
                "source is missing required field(s): " + ", ".join(sorted(missing))
            )
        sha256 = mapping["source_sha256"]
        if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
            raise FinanceContractError(
                "source_sha256 must be 64 lowercase hex characters"
            )
        mime_type = mapping["mime_type"]
        if not isinstance(mime_type, str):
            raise FinanceContractError("mime_type must be a string")
        normalized_mime = mime_type.strip()
        if (
            not normalized_mime
            or len(normalized_mime) > MAX_MIME_TYPE_LENGTH
            or any(ch in normalized_mime for ch in "\r\n\t ")
        ):
            raise FinanceContractError(
                f"mime_type must be 1..{MAX_MIME_TYPE_LENGTH} characters"
            )
        byte_size = mapping["byte_size"]
        if type(byte_size) is not int:
            raise FinanceContractError("byte_size must be an integer")
        if byte_size < 1 or byte_size > MAX_SOURCE_BYTE_SIZE:
            raise FinanceContractError(
                f"byte_size must be within 1..{MAX_SOURCE_BYTE_SIZE}"
            )
        return cls(
            source_ref=_parse_uuid(mapping["source_ref"], "source_ref"),
            source_sha256=sha256,
            mime_type=normalized_mime,
            byte_size=byte_size,
            locator=_parse_locator(mapping.get("locator")),
            match_reasons=_parse_match_reasons(mapping.get("match_reasons")),
        )

    def to_canonical(self) -> dict[str, Any]:
        """``locator`` / ``match_reasons`` は値があるときだけ含める（既存の出典は不変）。"""

        canonical: dict[str, Any] = {
            "source_ref": str(self.source_ref),
            "source_sha256": self.source_sha256,
            "mime_type": self.mime_type,
            "byte_size": self.byte_size,
        }
        if self.locator is not None:
            canonical["locator"] = dict(self.locator)
        if self.match_reasons:
            canonical["match_reasons"] = list(self.match_reasons)
        return canonical


@dataclass(frozen=True)
class FinanceEntryView:
    """Bounded read view of one appended entry."""

    owner_user_id: UUID
    row_ref: UUID
    occurred_on: str
    kind: str
    amount_minor: int
    currency: str
    account_alias: str
    category: str | None
    source: dict[str, Any] | None
    content_digest: str
    idempotency_key: str
    confirmed_by_kind: str
    replayed: bool = False
    description: str | None = None
    memo: str | None = None
    origin_kind: str = ORIGIN_MANUAL
    additional_sources: tuple[dict[str, Any], ...] = ()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_json(value: Any) -> str:
    """正規化した JSON の SHA-256。取込の確認値など、行以外の確認に使う。"""

    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def parse_decision_reason(value: object) -> str:
    """本人が行を除外する理由。空は拒否する。"""

    reason = _parse_optional_text(value, "reason", MAX_DECISION_REASON_LENGTH)
    if reason is None:
        raise FinanceInputError("decision_reason_required")
    return reason


def compute_confirmed_digest(
    *,
    owner_user_id: UUID,
    row: FinanceRow,
    source: FinanceSource | None = None,
    additional_sources: Sequence[FinanceSource] | None = None,
) -> str:
    """SHA256 binding actor owner UUID + normalized row/source content.

    ``additional_sources`` が空のときは鍵を足さない。既存の確認値は変わらない。
    """

    if not isinstance(owner_user_id, UUID):
        raise FinanceContractError("digest owner_user_id must be a UUID")
    if not isinstance(row, FinanceRow):
        raise FinanceContractError("digest row must be a FinanceRow")
    if source is not None and not isinstance(source, FinanceSource):
        raise FinanceContractError("digest source must be a FinanceSource or None")
    extras = tuple(additional_sources or ())
    if any(not isinstance(item, FinanceSource) for item in extras):
        raise FinanceContractError("digest additional source must be a FinanceSource")
    payload = {
        "version": 1,
        "actor_owner_user_id": str(owner_user_id),
        "row": row.to_canonical(),
        "source": None if source is None else source.to_canonical(),
    }
    if extras:
        payload["additional_sources"] = [item.to_canonical() for item in extras]
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
