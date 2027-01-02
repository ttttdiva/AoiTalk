"""共有キャラクターのサービス層（41正本側）。

- register: 明示共有profileの新規版を immutable revision として登録する。
  expected_revision による更新競合 409、同 operation + payload の冪等性、
  同ID別payloadの拒否、不正hash / 未知フィールド / 別owner・別agent対象
  の拒否をここで実施する。
- adopt: 73/86 が自分のDB/CASへ保存する採用版snapshotを検証して作る。
  41未導入・不通時でも、payload単体の検証で採用できる。採用は明示だけ
  で行い、旧ローカルsnapshotの自動昇格はしない。
- check_update: 更新比較。進行中の原稿 / Run / 会話は採用版に固定され、
  新版への切替は明示採用でのみ行う。
- withdraw: 正本の撤回。参照snapshotは消さない。

既存 Character 行・既存DBは読まない。合成データのみで検証する。
"""

from __future__ import annotations

import hashlib
from functools import wraps
from typing import Any, Optional

from .contract import (
    CANONICAL_OWNER,
    MAX_SAFE_INTEGER,
    canonical_json,
    _is_uuid,
    AdoptedSnapshot,
    ForbiddenOwnerError,
    InvalidPayloadError,
    LocalSnapshot,
    NotFoundError,
    PayloadMismatchError,
    RevisionConflictError,
    SharedCharacterHead,
    SharedCharacterRevision,
    UnavailableError,
    validate_shared_profile,
    verify_adopted_payload,
)
from .store import SharedCharacterStore, new_revision_id, new_snapshot_id


def _validate_operation_key(operation_key: Any) -> Optional[str]:
    if operation_key is None:
        return None
    if not isinstance(operation_key, str) or not operation_key.strip():
        raise InvalidPayloadError("operation_key は空でない文字列です")
    if len(operation_key) > 200:
        raise InvalidPayloadError("operation_key は200文字以内です")
    return operation_key


def _transactional(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._store.transaction():
            return method(self, *args, **kwargs)

    return wrapped


def _fingerprint(kind, **payload):
    return hashlib.sha256(
        canonical_json({"kind": kind, **payload}).encode("utf-8")
    ).hexdigest()


class SharedCharacterService:
    """41正本の共有キャラクターサービス。"""

    def __init__(self, store: SharedCharacterStore) -> None:
        self._store = store

    # ── 登録 ──

    @_transactional
    def register_profile(
        self,
        profile_data: Any,
        *,
        expected_revision: Optional[int] = None,
        operation_key: Optional[str] = None,
    ) -> SharedCharacterRevision:
        """共有profileを新規版として登録し、immutable revisionを返す。

        初回は revision=1。更新時は expected_revision が現headと一致する
        こと。同一内容の再登録は head をそのまま返す（冪等）。
        """
        profile = validate_shared_profile(profile_data)
        if profile.owner != CANONICAL_OWNER:
            raise ForbiddenOwnerError("正本の owner は 41 だけです")
        key = _validate_operation_key(operation_key)

        if expected_revision is not None and (
            type(expected_revision) is not int
            or not 0 <= expected_revision < MAX_SAFE_INTEGER
        ):
            raise InvalidPayloadError("expected_revision は0以上の安全整数です")
        fingerprint = _fingerprint(
            "register", profile=profile.to_dict(), expected_revision=expected_revision
        )

        head = self._store.get_head(profile.shared_id)
        if key is not None:
            # 現headの競合判定より先に、同じ要求の再送結果を返す。
            recorded = self._store.lookup_operation(key)
            if recorded is not None:
                if (
                    recorded["kind"] != "register"
                    or recorded["fingerprint"] != fingerprint
                ):
                    raise PayloadMismatchError(
                        "同じ operation_key で別要求が登録済みです"
                    )
                existing = self._store.get_revision(recorded["result_id"])
                if existing is None:
                    raise PayloadMismatchError("operation の結果が見つかりません")
                return existing

        prior_revision = self._store.get_revision(head.head_revision_id) if head else None
        if prior_revision is not None and prior_revision.profile.kind != profile.kind:
            raise InvalidPayloadError("kindは共有ID固有です。別種別は別IDで登録してください")
        if profile.kind == "u1" and profile.base_shared_id is None:
            raise InvalidPayloadError("u1版には一般版の指定が必要です")
        if profile.kind == "u1":
            base_head = self._store.get_head(profile.base_shared_id)
            base = self._store.get_revision(base_head.head_revision_id) if base_head else None
            unchanged_link = (prior_revision is not None and prior_revision.profile.base_shared_id == profile.base_shared_id)
            if base is None and unchanged_link and self._store.is_withdrawn(profile.base_shared_id):
                base = self._store.get_revision_by_number(profile.base_shared_id, 1)
            if base is None:
                raise NotFoundError("u1関連づけ先が見つかりません")
            if base.profile.kind != "general":
                raise InvalidPayloadError("u1関連づけ先はgeneral版です")

        if head is None:
            if self._store.is_withdrawn(profile.shared_id):
                raise NotFoundError(
                    "撤回済みの共有キャラクターです: " + profile.shared_id
                )
            if expected_revision not in (None, 0):
                raise RevisionConflictError(
                    "初回登録の expected_revision は 0 または未指定です"
                )
            revision_no = 1
            previous_revision_id = None
        else:
            if expected_revision is None:
                raise RevisionConflictError("更新には expected_revision が必要です")
            if expected_revision != head.head_revision:
                raise RevisionConflictError(
                    "expected_revision が現headと一致しません: "
                    f"expected={expected_revision} head={head.head_revision}"
                )
            head_revision = self._store.get_revision(head.head_revision_id)
            if (
                head_revision is not None
                and head_revision.profile.content_checksum()
                == profile.content_checksum()
            ):
                # 同内容の再登録は新規版を作らない（内容による冪等）。
                if key is not None:
                    self._store.record_operation(
                        key, "register", fingerprint, head_revision.revision_id
                    )
                return head_revision
            revision_no = head.head_revision + 1
            previous_revision_id = head.head_revision_id

        checksum = profile.canonical_checksum(revision_no)

        revision = SharedCharacterRevision(
            revision_id=new_revision_id(),
            shared_id=profile.shared_id,
            revision=revision_no,
            previous_revision_id=previous_revision_id,
            canonical_checksum=checksum,
            profile=profile,
        )
        new_head = SharedCharacterHead(
            shared_id=profile.shared_id,
            head_revision_id=revision.revision_id,
            head_revision=revision_no,
            head_checksum=checksum,
        )
        self._store.save_revision(revision, new_head)
        if key is not None:
            self._store.record_operation(
                key, "register", fingerprint, revision.revision_id
            )
        return revision

    def get_revision(self, revision_id: str) -> SharedCharacterRevision:
        revision = self._store.get_revision(revision_id)
        if revision is None:
            raise NotFoundError("revision が見つかりません: " + revision_id)
        return revision

    def get_revision_by_number(self, shared_id: str, revision: int) -> SharedCharacterRevision:
        """共有キャラクターの版番号で過去版を含むrevisionを取得する。"""
        if type(revision) is not int or not 1 <= revision <= MAX_SAFE_INTEGER:
            raise InvalidPayloadError("revision は1以上の整数です")
        found = self._store.get_revision_by_number(shared_id, revision)
        if found is None:
            raise NotFoundError("revision が見つかりません: " + shared_id)
        return found

    def get_head(self, shared_id: str) -> SharedCharacterHead:
        head = self._store.get_head(shared_id)
        if head is None:
            raise NotFoundError("共有キャラクターが見つかりません: " + shared_id)
        return head

    def list_shared(self, include_withdrawn: bool = False) -> list:
        items = self._store.list_shared(include_withdrawn=True) if include_withdrawn else self._store.list_shared()
        result = []
        for item in items:
            data = item.to_dict()
            if include_withdrawn:
                if item.head_revision_id is not None:
                    data.update(withdrawn=item.withdrawn, head_revision_id=item.head_revision_id)
                else:
                    revision = self._store.get_revision_by_number(item.shared_id, item.revision)
                    data.update(withdrawn=self._store.is_withdrawn(item.shared_id), head_revision_id=revision.revision_id)
            result.append(data)
        return result

    # ── 採用 ──

    @_transactional
    def adopt_snapshot(
        self,
        *,
        profile_data: Any,
        revision: Any,
        canonical_checksum: Any,
        adopted_by: str,
        revision_id: Optional[str] = None,
        operation_key: Optional[str] = None,
    ) -> AdoptedSnapshot:
        """採用版snapshotを検証して作る。73/86 は自分のDB/CASへ保存する。

        checksum再計算・owner・未知フィールドを検証する。正本へ到達でき
        ない場合でも payload 単体で検証できる。正本側に同版が既知で
        checksumが違う場合は同ID別payloadとして拒否する。
        """
        profile = verify_adopted_payload(profile_data, revision, canonical_checksum)
        if adopted_by not in ("73", "86"):
            raise InvalidPayloadError("adopted_by は73または86です")
        key = _validate_operation_key(operation_key)
        known = self._store.get_revision_by_number(profile.shared_id, revision)
        if revision_id is None and known is not None:
            revision_id = known.revision_id
        if not _is_uuid(revision_id):
            raise InvalidPayloadError("41発行のrevision_idが必要です")
        if known is not None and (known.canonical_checksum, known.revision_id) != (
            canonical_checksum,
            revision_id,
        ):
            raise PayloadMismatchError("同じID・同版で別payloadまたはrevision_idです")
        known_by_id = self._store.get_revision(revision_id)
        if known_by_id is not None and (known_by_id.shared_id, known_by_id.revision, known_by_id.canonical_checksum) != (profile.shared_id, revision, canonical_checksum):
            raise PayloadMismatchError("revision_idが別ID・版・内容へ再使用されています")
        fingerprint = _fingerprint(
            "adopt",
            profile=profile.to_dict(),
            revision=revision,
            revision_id=revision_id,
            canonical_checksum=canonical_checksum,
            adopted_by=adopted_by,
        )
        if key is not None:
            recorded = self._store.lookup_operation(key)
            if recorded is not None:
                if (
                    recorded["kind"] != "adopt"
                    or recorded["fingerprint"] != fingerprint
                ):
                    raise PayloadMismatchError("同じoperation_keyで別採用要求です")
                existing = self._store.get_adopted(recorded["result_id"])
                if existing is None:
                    raise PayloadMismatchError("operationの採用結果が見つかりません")
                existing.verify()
                return existing

        snapshot = AdoptedSnapshot(
            snapshot_id=new_snapshot_id(),
            shared_id=profile.shared_id,
            revision_id=revision_id,
            revision=revision,
            canonical_checksum=canonical_checksum,
            profile=profile,
            adopted_by=adopted_by.strip(),
        )
        self._store.save_adopted(snapshot)
        if key is not None:
            self._store.record_operation(
                key, "adopt", fingerprint, snapshot.snapshot_id
            )
        return snapshot

    def get_verified_snapshot(self, snapshot_id: str) -> AdoptedSnapshot:
        """検証済み採用snapshotだけを返す。旧ローカルsnapshotは対象外。"""
        snapshot = self._store.get_adopted(snapshot_id)
        if snapshot is None:
            raise NotFoundError("採用snapshotが見つかりません: " + snapshot_id)
        snapshot.verify()
        return snapshot

    def list_verified_snapshots(self) -> list:
        snapshots = self._store.list_adopted()
        for snapshot in snapshots:
            snapshot.verify()
        return [s.to_dict() for s in snapshots]

    # ── 旧ローカルsnapshot（未検証・昇格なし） ──

    def record_local_snapshot(
        self,
        *,
        profile_data: Any = None,
        shared_id: Optional[str] = None,
        revision: Optional[int] = None,
    ) -> LocalSnapshot:
        """旧ローカルsnapshotを未検証のまま記録するだけの入口。

        検証済み版への昇格はしない。採用には adopt_snapshot が必要。
        """
        profile = None
        if profile_data is not None:
            profile = validate_shared_profile(profile_data)
        snapshot = LocalSnapshot(
            snapshot_id=new_snapshot_id(),
            shared_id=shared_id,
            revision=revision,
            profile=profile,
            origin="local",
            verified=False,
        )
        self._store.save_local_snapshot(snapshot)
        return snapshot

    def list_local_snapshots(self) -> list:
        return [s.to_dict() for s in self._store.list_local_snapshots()]

    # ── 更新比較・撤回 ──

    def check_update(self, shared_id: str, adopted_revision: int) -> dict:
        """採用版に対する更新有無を返す。41不通時は Unavailable。

        storeが到達不能を示す場合は UnavailableError を投げる。
        現段階のJSON/インメモリstoreは到達不能を起こさない。
        """
        if (
            type(adopted_revision) is not int
            or not 0 <= adopted_revision <= MAX_SAFE_INTEGER
        ):
            raise InvalidPayloadError("adopted_revision は整数です")
        head = self._store.get_head(shared_id)
        if head is None:
            if self._store.is_withdrawn(shared_id):
                return {
                    "shared_id": shared_id,
                    "adopted_revision": adopted_revision,
                    "head_revision": None,
                    "head_revision_id": None,
                    "has_update": False,
                    "withdrawn": True,
                }
            raise NotFoundError("共有キャラクターが見つかりません: " + shared_id)
        return {
            "shared_id": shared_id,
            "adopted_revision": adopted_revision,
            "head_revision": head.head_revision,
            "head_revision_id": head.head_revision_id,
            "has_update": head.head_revision > adopted_revision,
            "withdrawn": False,
        }

    def require_canonical_available(self, available: bool) -> None:
        """41正本への到達可否を明示する。falseの場合は 503 相当で止める。

        呼び出し側（将来のHTTPクライアント）は到達不能を検出したら
        このメソッドで UnavailableError に変換し、既存のローカル採用版
        を使い続ける。進行中の原稿 / Run / 会話は採用版に固定される。
        """
        if not available:
            raise UnavailableError("41正本に到達できません")

    @_transactional
    def withdraw_shared_character(self, shared_id: str) -> None:
        """正本を撤回する。参照snapshotは消さない。

        一覧・headから外れるが、既存 revision と採用snapshotは残る。
        """
        if not self._store.has_shared(shared_id):
            raise NotFoundError("共有キャラクターが見つかりません: " + shared_id)
        self._store.withdraw(shared_id)
