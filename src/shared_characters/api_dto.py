"""共有キャラクターのAPI DTO（将来のFastAPIルーター用）。

transportに依存しない dict 入出力のDTOだけを定義する。FastAPIへの接続は
契約返却後の次工程で行い、既存の characters_routes / OpenAPI にはまだ
触れない。HTTP対応は HTTP_STATUS_BY_CODE を参照する。

- 404: 共有キャラクター / revision / snapshot が無い
- 409: expected_revision の更新競合、同ID別payload
- 503: 41正本に到達できない（既存のローカル採用版を使い続ける）
- 403: 正本の owner が 41 でない、権限境界外の操作
- 422: 不正payload / 未知フィールド / 不正checksum
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .contract import (
    CONTRACT_VERSION,
    MAX_SAFE_INTEGER,
    _is_uuid,
    InvalidPayloadError,
    SharedCharactersError,
    UnknownFieldError,
)

HTTP_STATUS_BY_CODE = {
    "invalid_payload": 422,
    "unknown_field": 422,
    "invalid_checksum": 422,
    "revision_conflict": 409,
    "payload_mismatch": 409,
    "not_found": 404,
    "forbidden_owner": 403,
    "unavailable": 503,
    "storage_transaction_aborted": 503,
}


def error_body(error: SharedCharactersError) -> dict:
    """固定codeのエラー応答。HTTP statusは code から決まる。"""
    return {
        "error": {
            "code": error.code,
            "message": error.message,
            "http_status": HTTP_STATUS_BY_CODE.get(error.code, 400),
        },
        "contract_version": CONTRACT_VERSION,
    }


def _reject_unknown(data: dict, allowed: set, label: str) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise UnknownFieldError(
            f"{label} の未知フィールドです: " + ", ".join(sorted(unknown))
        )


def _require_dict(data: Any, label: str) -> dict:
    if not isinstance(data, dict):
        raise InvalidPayloadError(f"{label} はオブジェクトである必要があります")
    return data


@dataclass(frozen=True)
class RegisterSharedProfileRequest:
    profile: dict
    expected_revision: Optional[int] = None
    operation_key: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Any) -> "RegisterSharedProfileRequest":
        data = _require_dict(data, "RegisterSharedProfileRequest")
        _reject_unknown(
            data,
            {"profile", "expected_revision", "operation_key"},
            "RegisterSharedProfileRequest",
        )
        profile = _require_dict(data.get("profile"), "profile")
        expected_revision = data.get("expected_revision")
        if expected_revision is not None and (
            not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or not 0 <= expected_revision < MAX_SAFE_INTEGER
        ):
            raise InvalidPayloadError("expected_revision は0以上の整数です")
        operation_key = data.get("operation_key")
        if operation_key is not None and not isinstance(operation_key, str):
            raise InvalidPayloadError("operation_key は文字列です")
        return cls(
            profile=profile,
            expected_revision=expected_revision,
            operation_key=operation_key,
        )

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "expected_revision": self.expected_revision,
            "operation_key": self.operation_key,
        }


@dataclass(frozen=True)
class RegisterSharedProfileResponse:
    revision: dict
    replayed: bool

    def to_dict(self) -> dict:
        return {"revision": self.revision, "replayed": self.replayed}


@dataclass(frozen=True)
class AdoptSnapshotRequest:
    profile: dict
    revision_id: str
    revision: int
    canonical_checksum: str
    adopted_by: str
    operation_key: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Any) -> "AdoptSnapshotRequest":
        data = _require_dict(data, "AdoptSnapshotRequest")
        _reject_unknown(
            data,
            {
                "profile",
                "revision_id",
                "revision",
                "canonical_checksum",
                "adopted_by",
                "operation_key",
            },
            "AdoptSnapshotRequest",
        )
        profile = _require_dict(data.get("profile"), "profile")
        revision_id = data.get("revision_id")
        if not _is_uuid(revision_id):
            raise InvalidPayloadError("41発行のrevision_idが必要です")
        revision = data.get("revision")
        if (
            not isinstance(revision, int)
            or isinstance(revision, bool)
            or not 1 <= revision <= MAX_SAFE_INTEGER
        ):
            raise InvalidPayloadError("revision は1以上の整数です")
        canonical_checksum = data.get("canonical_checksum")
        if not isinstance(canonical_checksum, str):
            raise InvalidPayloadError("canonical_checksum は文字列です")
        adopted_by = data.get("adopted_by")
        if not isinstance(adopted_by, str):
            raise InvalidPayloadError("adopted_by は文字列です")
        operation_key = data.get("operation_key")
        if operation_key is not None and not isinstance(operation_key, str):
            raise InvalidPayloadError("operation_key は文字列です")
        return cls(
            profile=profile,
            revision_id=revision_id,
            revision=revision,
            canonical_checksum=canonical_checksum,
            adopted_by=adopted_by,
            operation_key=operation_key,
        )

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "revision_id": self.revision_id,
            "revision": self.revision,
            "canonical_checksum": self.canonical_checksum,
            "adopted_by": self.adopted_by,
            "operation_key": self.operation_key,
        }


@dataclass(frozen=True)
class CheckUpdateRequest:
    shared_id: str
    adopted_revision: int

    @classmethod
    def from_dict(cls, data: Any) -> "CheckUpdateRequest":
        data = _require_dict(data, "CheckUpdateRequest")
        _reject_unknown(data, {"shared_id", "adopted_revision"}, "CheckUpdateRequest")
        shared_id = data.get("shared_id")
        if not _is_uuid(shared_id):
            raise InvalidPayloadError("shared_id はcanonical UUIDです")
        adopted_revision = data.get("adopted_revision")
        if (
            not isinstance(adopted_revision, int)
            or isinstance(adopted_revision, bool)
            or not 0 <= adopted_revision <= MAX_SAFE_INTEGER
        ):
            raise InvalidPayloadError("adopted_revision は0以上の整数です")
        return cls(shared_id=shared_id, adopted_revision=adopted_revision)


@dataclass(frozen=True)
class CheckUpdateResponse:
    shared_id: str
    adopted_revision: int
    head_revision: Optional[int]
    head_revision_id: Optional[str]
    has_update: bool
    withdrawn: bool

    def to_dict(self) -> dict:
        return {
            "shared_id": self.shared_id,
            "adopted_revision": self.adopted_revision,
            "head_revision": self.head_revision,
            "head_revision_id": self.head_revision_id,
            "has_update": self.has_update,
            "withdrawn": self.withdrawn,
        }
