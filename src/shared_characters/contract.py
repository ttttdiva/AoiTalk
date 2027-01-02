"""共有キャラクター契約 (shared-characters/v1) — 41正本 / 73・86共用。

41が正本として所有する共有キャラクターの共通DTO、immutable revision、
canonical checksum、採用用snapshotの契約を定義する。stdlibのみで実装し、
41 / 73 / 86 で同じ検証を再現できるようにする。

対象範囲（明示共有のみ）:
- 共有一覧: ID / 管理表示名 / 版 / 代表assetのmetadataだけ
- 共有profile: 名前 / 別名 / 基本設定 / 人格 / 口調 / 例 / 基本外見と
  asset ID / hash

対象外（未知フィールドとして拒否する）:
- モデル / tool / 権限 / 会話履歴 / ユーザー記憶 / credentials /
  現system_prompt object丸ごと / 音声設定 / 画像生成設定

既存 Character 行・既存DBは読まない。合成データのみで検証する。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

CONTRACT_VERSION = "shared-characters/v1"
PROFILE_SCHEMA = "shared-character-profile/v1"
CANONICAL_OWNER = "41"

# 一般版と _U1 独自版の種別。一般版と _U1 版は別ID・別履歴。
KIND_GENERAL = "general"
KIND_U1 = "u1"
KINDS = frozenset({KIND_GENERAL, KIND_U1})

ASSET_KINDS = frozenset({"image", "avatar", "reference"})

_MAX_NAME_LEN = 100
_MAX_ALIASES = 20
_MAX_ALIAS_LEN = 100
_MAX_DESCRIPTION_LEN = 4000
_MAX_SUMMARY_LEN = 1000
_MAX_TONE_LEN = 1000
_MAX_EXAMPLES_LEN = 4000
_MAX_APPEARANCE_LEN = 2000
_MAX_ASSET_ID_LEN = 200
MAX_SAFE_INTEGER = 9007199254740991
# Fixed Unicode whitespace set shared with the JSON Schema and JS consumers.
PROFILE_WHITESPACE = "\u0009\u000a\u000b\u000c\u000d\u001c\u001d\u001e\u001f\u0020\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"

# 共有profileとして認めるフィールドだけ。ここに無いキーは未知フィールド。
_PROFILE_FIELDS = frozenset(
    {
        "shared_id",
        "kind",
        "base_shared_id",
        "management_name",
        "name",
        "aliases",
        "description",
        "personality_summary",
        "tone",
        "example_messages",
        "appearance",
        "representative_asset",
        "owner",
    }
)

_ASSET_FIELDS = frozenset({"asset_id", "asset_kind", "asset_sha256", "asset_size"})


# ────────────────────────────────────────────
# エラー（固定code + HTTP対応は api_dto.HTTP_STATUS_BY_CODE を参照）
# ────────────────────────────────────────────


class SharedCharactersError(Exception):
    """共有キャラクター契約のドメインエラー。固定codeを持つ。"""

    code = "shared_characters_error"
    http_status = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class InvalidPayloadError(SharedCharactersError):
    code = "invalid_payload"
    http_status = 422


class UnknownFieldError(SharedCharactersError):
    code = "unknown_field"
    http_status = 422


class InvalidChecksumError(SharedCharactersError):
    code = "invalid_checksum"
    http_status = 422


class RevisionConflictError(SharedCharactersError):
    code = "revision_conflict"
    http_status = 409


class PayloadMismatchError(SharedCharactersError):
    code = "payload_mismatch"
    http_status = 409


class NotFoundError(SharedCharactersError):
    code = "not_found"
    http_status = 404


class ForbiddenOwnerError(SharedCharactersError):
    code = "forbidden_owner"
    http_status = 403


class StorageTransactionError(SharedCharactersError):
    code = "storage_transaction_aborted"
    http_status = 503


class UnavailableError(SharedCharactersError):
    code = "unavailable"
    http_status = 503


# ────────────────────────────────────────────
# canonical JSON / checksum
# ────────────────────────────────────────────


def canonical_json(value: Any) -> str:
    """canonical JSON: キー昇順、UTF-8、区切りは `,` と `:` のみ。"""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def validate_utc_timestamp(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](?:\.[0-9]{1,6})?Z", value):
        raise InvalidPayloadError("timestamp はUTCのRFC3339文字列です")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise InvalidPayloadError("timestamp の日付が不正です") from error
    return value


def _is_uuid(value: Any) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError, TypeError):
        return False


def _is_sha256_hex(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return value == value.lower() and all(c in "0123456789abcdef" for c in value)


def _require_str(
    data: dict, key: str, *, max_len: int, allow_empty: bool = False
) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise InvalidPayloadError(f"{key} は文字列である必要があります")
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError as error:
        raise InvalidPayloadError(f"{key} は有効なUnicode文字列です") from error
    if not allow_empty and not value.strip(PROFILE_WHITESPACE):
        raise InvalidPayloadError(f"{key} は空にできません")
    if len(value) > max_len:
        raise InvalidPayloadError(f"{key} は {max_len} 文字以内です")
    return value


# ────────────────────────────────────────────
# 共有profile
# ────────────────────────────────────────────


@dataclass(frozen=True)
class RepresentativeAsset:
    """代表assetのmetadataだけ。実体は含まない。"""

    asset_id: str
    asset_kind: str
    asset_sha256: str
    asset_size: int

    def to_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "asset_kind": self.asset_kind,
            "asset_sha256": self.asset_sha256,
            "asset_size": self.asset_size,
        }


@dataclass(frozen=True)
class SharedCharacterProfile:
    """明示共有profile。41正本の共有対象だけを載せる。"""

    shared_id: str
    kind: str
    base_shared_id: Optional[str]
    management_name: str
    name: str
    aliases: tuple
    description: str
    personality_summary: str
    tone: str
    example_messages: str
    appearance: str
    representative_asset: Optional[RepresentativeAsset]
    owner: str = CANONICAL_OWNER

    def to_dict(self) -> dict:
        return {
            "shared_id": self.shared_id,
            "kind": self.kind,
            "base_shared_id": self.base_shared_id,
            "management_name": self.management_name,
            "name": self.name,
            "aliases": list(self.aliases),
            "description": self.description,
            "personality_summary": self.personality_summary,
            "tone": self.tone,
            "example_messages": self.example_messages,
            "appearance": self.appearance,
            "representative_asset": (
                self.representative_asset.to_dict()
                if self.representative_asset is not None
                else None
            ),
            "owner": self.owner,
        }

    def checksum_payload(self, revision: int) -> dict:
        """checksum対象。revisionを含めるため版ごとにchecksumが変わる。"""
        payload = self.to_dict()
        payload["schema"] = PROFILE_SCHEMA
        payload["revision"] = revision
        return payload

    def content_checksum(self) -> str:
        """版を含まない内容checksum。同内容の再登録検出に使う。"""
        payload = self.to_dict()
        payload["schema"] = PROFILE_SCHEMA
        return hashlib.sha256(
            (CONTRACT_VERSION + "\n" + canonical_json(payload)).encode("utf-8")
        ).hexdigest()

    def canonical_checksum(self, revision: int) -> str:
        """版を含むcanonical checksum。"""
        return hashlib.sha256(
            (
                CONTRACT_VERSION
                + "\n"
                + canonical_json(self.checksum_payload(revision))
            ).encode("utf-8")
        ).hexdigest()


def validate_shared_profile(data: Any) -> SharedCharacterProfile:
    """共有profileを厳密に検証する。未知フィールドは拒否する。"""
    if not isinstance(data, dict):
        raise InvalidPayloadError("profile はオブジェクトである必要があります")
    unknown = set(data) - _PROFILE_FIELDS
    if unknown:
        raise UnknownFieldError("未知のフィールドです: " + ", ".join(sorted(unknown)))
    missing = _PROFILE_FIELDS - set(data)
    if missing:
        raise InvalidPayloadError(
            "必須フィールドが不足しています: " + ", ".join(sorted(missing))
        )

    shared_id = data["shared_id"]
    if not isinstance(shared_id, str) or not _is_uuid(shared_id):
        raise InvalidPayloadError("shared_id はUUID文字列である必要があります")

    kind = data["kind"]
    if not isinstance(kind, str) or kind not in KINDS:
        raise InvalidPayloadError("kind は general または u1 です")

    base_shared_id = data["base_shared_id"]
    if kind == KIND_GENERAL:
        if base_shared_id is not None:
            raise InvalidPayloadError("general版の base_shared_id は null です")
    else:  # u1版は一般版への関連づけだけを持ち、自動上書きしない
        if base_shared_id is not None and not _is_uuid(base_shared_id):
            raise InvalidPayloadError(
                "u1版の base_shared_id はUUID文字列または null です"
            )
        if base_shared_id == shared_id:
            raise InvalidPayloadError("base_shared_id は自身と別IDです")

    owner = data["owner"]
    if owner != CANONICAL_OWNER:
        raise ForbiddenOwnerError("正本の owner は 41 だけです")

    management_name = _require_str(
        data, "management_name", max_len=_MAX_NAME_LEN
    ).strip(PROFILE_WHITESPACE)
    name = _require_str(data, "name", max_len=_MAX_NAME_LEN).strip(PROFILE_WHITESPACE)

    aliases = data["aliases"]
    if not isinstance(aliases, list):
        raise InvalidPayloadError("aliases は配列です")
    if len(aliases) > _MAX_ALIASES:
        raise InvalidPayloadError(f"aliases は {_MAX_ALIASES} 件以内です")
    clean_aliases = []
    for alias in aliases:
        if not isinstance(alias, str) or not alias.strip(PROFILE_WHITESPACE):
            raise InvalidPayloadError("aliases の各要素は空でない文字列です")
        if len(alias) > _MAX_ALIAS_LEN:
            raise InvalidPayloadError("aliases の各要素は100文字以内です")
        _require_str({"alias": alias}, "alias", max_len=_MAX_ALIAS_LEN)
        clean_aliases.append(alias.strip(PROFILE_WHITESPACE))

    description = _require_str(
        data, "description", max_len=_MAX_DESCRIPTION_LEN, allow_empty=True
    )
    personality_summary = _require_str(
        data, "personality_summary", max_len=_MAX_SUMMARY_LEN, allow_empty=True
    )
    tone = _require_str(data, "tone", max_len=_MAX_TONE_LEN, allow_empty=True)
    example_messages = _require_str(
        data, "example_messages", max_len=_MAX_EXAMPLES_LEN, allow_empty=True
    )
    appearance = _require_str(
        data, "appearance", max_len=_MAX_APPEARANCE_LEN, allow_empty=True
    )

    asset_data = data["representative_asset"]
    asset = None
    if asset_data is not None:
        if not isinstance(asset_data, dict):
            raise InvalidPayloadError(
                "representative_asset はオブジェクトまたは null です"
            )
        unknown_asset = set(asset_data) - _ASSET_FIELDS
        if unknown_asset:
            raise UnknownFieldError(
                "representative_asset の未知フィールドです: "
                + ", ".join(sorted(unknown_asset))
            )
        missing_asset = _ASSET_FIELDS - set(asset_data)
        if missing_asset:
            raise InvalidPayloadError(
                "representative_asset の必須フィールド不足: "
                + ", ".join(sorted(missing_asset))
            )
        asset_id = _require_str(asset_data, "asset_id", max_len=_MAX_ASSET_ID_LEN)
        asset_kind = asset_data["asset_kind"]
        if not isinstance(asset_kind, str) or asset_kind not in ASSET_KINDS:
            raise InvalidPayloadError("asset_kind は image / avatar / reference です")
        asset_sha256 = asset_data["asset_sha256"]
        if not _is_sha256_hex(asset_sha256):
            raise InvalidChecksumError("asset_sha256 は小文字64桁の16進数です")
        asset_size = asset_data["asset_size"]
        if (
            not isinstance(asset_size, int)
            or isinstance(asset_size, bool)
            or not 0 <= asset_size <= MAX_SAFE_INTEGER
        ):
            raise InvalidPayloadError("asset_size は0以上のJavaScript安全整数です")
        asset = RepresentativeAsset(
            asset_id=asset_id,
            asset_kind=asset_kind,
            asset_sha256=asset_sha256,
            asset_size=asset_size,
        )

    return SharedCharacterProfile(
        shared_id=shared_id,
        kind=kind,
        base_shared_id=base_shared_id,
        management_name=management_name,
        name=name,
        aliases=tuple(clean_aliases),
        description=description,
        personality_summary=personality_summary,
        tone=tone,
        example_messages=example_messages,
        appearance=appearance,
        representative_asset=asset,
        owner=owner,
    )


def verify_adopted_payload(
    profile_data: Any, revision: Any, canonical_checksum: Any
) -> SharedCharacterProfile:
    """採用payloadを検証する。checksum再計算・owner・未知フィールドを確認する。

    41正本へ到達できない場合でも、payload単体で検証できる。
    """
    if (
        not isinstance(revision, int)
        or isinstance(revision, bool)
        or not 1 <= revision <= MAX_SAFE_INTEGER
    ):
        raise InvalidPayloadError("revision は1以上のJavaScript安全整数です")
    if not isinstance(canonical_checksum, str) or not _is_sha256_hex(
        canonical_checksum
    ):
        raise InvalidChecksumError("canonical_checksum は小文字64桁の16進数です")
    profile = validate_shared_profile(profile_data)
    if profile.canonical_checksum(revision) != canonical_checksum:
        raise InvalidChecksumError("canonical_checksum が内容と一致しません")
    return profile


# ────────────────────────────────────────────
# revision / head / 一覧 / snapshot
# ────────────────────────────────────────────


@dataclass(frozen=True)
class SharedCharacterRevision:
    """immutable revision。作成後の書き換えはしない。"""

    revision_id: str
    shared_id: str
    revision: int
    previous_revision_id: Optional[str]
    canonical_checksum: str
    profile: SharedCharacterProfile
    created_at: str = field(default_factory=_utcnow_iso)

    def to_dict(self) -> dict:
        return {
            "revision_id": self.revision_id,
            "shared_id": self.shared_id,
            "revision": self.revision,
            "previous_revision_id": self.previous_revision_id,
            "canonical_checksum": self.canonical_checksum,
            "profile": self.profile.to_dict(),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class SharedCharacterHead:
    """共有キャラクターの現head。"""

    shared_id: str
    head_revision_id: str
    head_revision: int
    head_checksum: str
    updated_at: str = field(default_factory=_utcnow_iso)

    def to_dict(self) -> dict:
        return {
            "shared_id": self.shared_id,
            "head_revision_id": self.head_revision_id,
            "head_revision": self.head_revision,
            "head_checksum": self.head_checksum,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class SharedCharacterListItem:
    """共有一覧の1行。ID / 管理表示名 / 版 / 代表assetのmetadataだけ。"""

    shared_id: str
    management_name: str
    name: str
    kind: str
    base_shared_id: Optional[str]
    revision: int
    representative_asset: Optional[dict]
    aliases: tuple
    head_revision_id: Optional[str] = None
    withdrawn: bool = False

    def to_dict(self) -> dict:
        return {
            "shared_id": self.shared_id,
            "management_name": self.management_name,
            "name": self.name,
            "aliases": list(self.aliases),
            "kind": self.kind,
            "base_shared_id": self.base_shared_id,
            "revision": self.revision,
            "representative_asset": self.representative_asset,
        }


@dataclass(frozen=True)
class AdoptedSnapshot:
    """ローカル採用用snapshot。検証済みの内容を凍結して持つ。

    正本を削除しても参照snapshotは消さない。snapshot単体で検証できる。
    """

    snapshot_id: str
    shared_id: str
    revision_id: str
    revision: int
    canonical_checksum: str
    profile: SharedCharacterProfile
    adopted_by: str
    adopted_at: str = field(default_factory=_utcnow_iso)
    source: str = CANONICAL_OWNER
    verified: bool = True

    def to_dict(self) -> dict:
        return {
            "snapshot_id": self.snapshot_id,
            "shared_id": self.shared_id,
            "revision_id": self.revision_id,
            "revision": self.revision,
            "canonical_checksum": self.canonical_checksum,
            "profile": self.profile.to_dict(),
            "adopted_by": self.adopted_by,
            "adopted_at": self.adopted_at,
            "source": self.source,
            "verified": self.verified,
        }

    def verify(self) -> None:
        """snapshotの自己検証。checksum・ownerを確認する。"""
        validate_utc_timestamp(self.adopted_at)
        if self.verified is not True:
            raise InvalidChecksumError("未検証のsnapshotです")
        verify_adopted_payload(
            self.profile.to_dict(), self.revision, self.canonical_checksum
        )
        if (
            self.shared_id != self.profile.shared_id
            or not _is_uuid(self.revision_id)
            or not _is_uuid(self.snapshot_id)
        ):
            raise InvalidPayloadError("snapshot identity が不正です")
        if self.source != CANONICAL_OWNER:
            raise ForbiddenOwnerError("snapshot source が不正です")
        if self.adopted_by not in {"73", "86"}:
            raise InvalidPayloadError("採用先は73または86です")


@dataclass(frozen=True)
class LocalSnapshot:
    """旧ローカルsnapshotの記録。未検証であり、検証済み版へ昇格しない。

    明示採用（adopt）だけが verified な snapshot を作る。昇格APIは無い。
    """

    snapshot_id: str
    shared_id: Optional[str]
    revision: Optional[int]
    profile: Optional[SharedCharacterProfile]
    origin: str = "local"
    verified: bool = False

    def to_dict(self) -> dict:
        return {
            "snapshot_id": self.snapshot_id,
            "shared_id": self.shared_id,
            "revision": self.revision,
            "profile": self.profile.to_dict() if self.profile is not None else None,
            "origin": self.origin,
            "verified": self.verified,
        }
