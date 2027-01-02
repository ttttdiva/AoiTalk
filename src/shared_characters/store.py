"""共有キャラクターの永続化。

合成試験用の保存adapter。JSONファイル保存（単一process・transaction）と
インメモリ保存を提供する。PostgreSQLへの移行は契約返却後の次工程で行い、
その対応表は engineering/shared-characters-contract.md に記す。

正本を削除しても参照snapshotは消さない。採用snapshotは revision とは
別領域に保存し、正本の削除・撤回は採用snapshotへ波及させない。
"""

from __future__ import annotations

import json
import copy
import threading
from functools import wraps
from contextlib import contextmanager
import os
import tempfile
import uuid
from typing import Dict, List, Optional, Protocol

from .contract import (
    AdoptedSnapshot,
    LocalSnapshot,
    SharedCharacterHead,
    SharedCharacterListItem,
    SharedCharacterRevision,
    validate_shared_profile,
    verify_adopted_payload,
    validate_utc_timestamp,
    InvalidPayloadError,
    PayloadMismatchError,
    StorageTransactionError,
    _is_uuid,
)

STORE_FORMAT = "shared-characters-store/v1"


class SharedCharacterStore(Protocol):
    """共有キャラクター保存の最小interface。"""

    def transaction(self):
        """Serialize compare/write and atomically commit data with operation records."""
        ...

    def get_head(self, shared_id: str) -> Optional[SharedCharacterHead]: ...

    def get_revision(self, revision_id: str) -> Optional[SharedCharacterRevision]: ...

    def get_revision_by_number(
        self, shared_id: str, revision: int
    ) -> Optional[SharedCharacterRevision]: ...

    def has_shared(self, shared_id: str) -> bool: ...

    def is_withdrawn(self, shared_id: str) -> bool: ...

    def list_shared(self, include_withdrawn: bool = False) -> List[SharedCharacterListItem]: ...

    def save_revision(
        self, revision: SharedCharacterRevision, head: SharedCharacterHead
    ) -> None: ...

    def lookup_operation(self, operation_key: str) -> Optional[dict]: ...

    def record_operation(
        self,
        operation_key: str,
        operation_kind: str,
        request_fingerprint: str,
        result_id: str,
    ) -> None: ...

    def withdraw(self, shared_id: str) -> None: ...

    def save_adopted(self, snapshot: AdoptedSnapshot) -> None: ...

    def get_adopted(self, snapshot_id: str) -> Optional[AdoptedSnapshot]: ...

    def list_adopted(self) -> List[AdoptedSnapshot]: ...

    def save_local_snapshot(self, snapshot: LocalSnapshot) -> None: ...

    def get_local_snapshot(self, snapshot_id: str) -> Optional[LocalSnapshot]: ...

    def list_local_snapshots(self) -> List[LocalSnapshot]: ...


def _revision_from_dict(data: dict) -> SharedCharacterRevision:
    if not isinstance(data, dict) or set(data) != {
        "revision_id",
        "shared_id",
        "revision",
        "previous_revision_id",
        "canonical_checksum",
        "profile",
        "created_at",
    }:
        raise InvalidPayloadError("revision record fields が不正です")
    validate_utc_timestamp(data["created_at"])
    profile = verify_adopted_payload(
        data["profile"], data["revision"], data["canonical_checksum"]
    )
    if data["shared_id"] != profile.shared_id or not _is_uuid(data["revision_id"]):
        raise InvalidPayloadError("revision identity が不正です")
    if data["previous_revision_id"] is not None and not _is_uuid(
        data["previous_revision_id"]
    ):
        raise InvalidPayloadError("previous revision identity が不正です")
    return SharedCharacterRevision(
        revision_id=data["revision_id"],
        shared_id=data["shared_id"],
        revision=data["revision"],
        previous_revision_id=data["previous_revision_id"],
        canonical_checksum=data["canonical_checksum"],
        profile=validate_shared_profile(data["profile"]),
        created_at=data["created_at"],
    )


def _head_from_dict(data: dict) -> SharedCharacterHead:
    validate_utc_timestamp(data["updated_at"])
    return SharedCharacterHead(
        shared_id=data["shared_id"],
        head_revision_id=data["head_revision_id"],
        head_revision=data["head_revision"],
        head_checksum=data["head_checksum"],
        updated_at=data["updated_at"],
    )


def _adopted_from_dict(data: dict) -> AdoptedSnapshot:
    return AdoptedSnapshot(
        snapshot_id=data["snapshot_id"],
        shared_id=data["shared_id"],
        revision_id=data["revision_id"],
        revision=data["revision"],
        canonical_checksum=data["canonical_checksum"],
        profile=validate_shared_profile(data["profile"]),
        adopted_by=data["adopted_by"],
        adopted_at=data["adopted_at"],
        source=data["source"],
        verified=data["verified"],
    )


def _local_from_dict(data: dict) -> LocalSnapshot:
    profile_data = data["profile"]
    return LocalSnapshot(
        snapshot_id=data["snapshot_id"],
        shared_id=data["shared_id"],
        revision=data["revision"],
        profile=validate_shared_profile(profile_data) if profile_data else None,
        origin=data["origin"],
        verified=data["verified"],
    )


def _read_locked(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapped


class InMemorySharedCharacterStore:
    """テスト・検証用のインメモリ保存。"""

    def __init__(self) -> None:
        self._revisions: Dict[str, SharedCharacterRevision] = {}
        self._heads: Dict[str, SharedCharacterHead] = {}
        self._operations: Dict[str, dict] = {}
        self._adopted: Dict[str, AdoptedSnapshot] = {}
        self._local: Dict[str, LocalSnapshot] = {}
        self._withdrawn: set = set()
        self._lock = threading.RLock()
        self._transaction_depth = 0
        self._transaction_failed = False

    _STATE_FIELDS = (
        "_revisions",
        "_heads",
        "_operations",
        "_adopted",
        "_local",
        "_withdrawn",
    )

    @contextmanager
    def transaction(self):
        """Single-process test adapter transaction. Production requires PostgreSQL CAS."""
        with self._lock:
            outer = self._transaction_depth == 0
            before = (
                {
                    name: copy.deepcopy(getattr(self, name))
                    for name in self._STATE_FIELDS
                }
                if outer
                else None
            )
            if outer:
                self._transaction_failed = False
            self._transaction_depth += 1
            try:
                yield self
                if outer:
                    if self._transaction_failed:
                        raise StorageTransactionError("transaction内の失敗により全操作を取り消しました")
                    self._persist()
            except BaseException:
                self._transaction_failed = True
                if outer:
                    for name, value in before.items():
                        setattr(self, name, value)
                raise
            finally:
                self._transaction_depth -= 1

    def _persist(self):
        pass

    @_read_locked
    def get_head(self, shared_id: str) -> Optional[SharedCharacterHead]:
        return self._heads.get(shared_id)

    @_read_locked
    def get_revision(self, revision_id: str) -> Optional[SharedCharacterRevision]:
        return self._revisions.get(revision_id)

    @_read_locked
    def get_revision_by_number(
        self, shared_id: str, revision: int
    ) -> Optional[SharedCharacterRevision]:
        for rev in self._revisions.values():
            if rev.shared_id == shared_id and rev.revision == revision:
                return rev
        return None

    @_read_locked
    def has_shared(self, shared_id: str) -> bool:
        return any(r.shared_id == shared_id for r in self._revisions.values())

    @_read_locked
    def is_withdrawn(self, shared_id: str) -> bool:
        return shared_id in self._withdrawn

    @_read_locked
    def list_shared(self, include_withdrawn: bool = False) -> List[SharedCharacterListItem]:
        items = []
        revisions = [self._revisions.get(head.head_revision_id) for head in self._heads.values()]
        if include_withdrawn:
            for shared_id in self._withdrawn:
                revisions.append(max((r for r in self._revisions.values() if r.shared_id == shared_id), key=lambda r: r.revision))
        for rev in revisions:
            if rev is None:
                continue
            profile = rev.profile
            items.append(
                SharedCharacterListItem(
                    shared_id=rev.shared_id,
                    management_name=profile.management_name,
                    name=profile.name,
                    aliases=profile.aliases,
                    head_revision_id=rev.revision_id,
                    withdrawn=rev.shared_id in self._withdrawn,
                    kind=profile.kind,
                    base_shared_id=profile.base_shared_id,
                    revision=rev.revision,
                    representative_asset=(
                        profile.representative_asset.to_dict()
                        if profile.representative_asset is not None
                        else None
                    ),
                )
            )
        return sorted(items, key=lambda item: item.management_name)

    def save_revision(
        self, revision: SharedCharacterRevision, head: SharedCharacterHead
    ) -> None:
        with self.transaction():
            _revision_from_dict(revision.to_dict())
            prior = self._revisions.get(revision.revision_id)
            numbered = self.get_revision_by_number(
                revision.shared_id, revision.revision
            )
            if (prior is not None and prior != revision) or (
                numbered is not None and numbered != revision
            ):
                raise PayloadMismatchError("immutable revision の置換はできません")
            if (
                head.shared_id,
                head.head_revision_id,
                head.head_revision,
                head.head_checksum,
            ) != (
                revision.shared_id,
                revision.revision_id,
                revision.revision,
                revision.canonical_checksum,
            ):
                raise InvalidPayloadError("head と revision が一致しません")
            self._revisions[revision.revision_id] = revision
            self._heads[head.shared_id] = head
            self._withdrawn.discard(head.shared_id)

    @_read_locked
    def lookup_operation(self, operation_key: str) -> Optional[dict]:
        return copy.deepcopy(self._operations.get(operation_key))

    def record_operation(
        self,
        operation_key: str,
        operation_kind: str,
        request_fingerprint: str,
        result_id: str,
    ) -> None:
        with self.transaction():
            record = {
                "kind": operation_kind,
                "fingerprint": request_fingerprint,
                "result_id": result_id,
            }
            old = self._operations.get(operation_key)
            if old is not None and old != record:
                raise PayloadMismatchError("operation record は置換できません")
            self._operations[operation_key] = record

    def withdraw(self, shared_id: str) -> None:
        with self.transaction():
            self._heads.pop(shared_id, None)
            self._withdrawn.add(shared_id)

    def _validate_adopted_identity(self, snapshot: AdoptedSnapshot) -> None:
        snapshot.verify()
        for old in self._adopted.values():
            if old.revision_id == snapshot.revision_id and (old.shared_id, old.revision, old.canonical_checksum) != (snapshot.shared_id, snapshot.revision, snapshot.canonical_checksum):
                raise PayloadMismatchError("revision_idが別ID・版・内容へ再使用されています")
            if (
                old.shared_id == snapshot.shared_id
                and old.revision == snapshot.revision
            ):
                if (old.canonical_checksum, old.revision_id) != (
                    snapshot.canonical_checksum,
                    snapshot.revision_id,
                ):
                    raise PayloadMismatchError(
                        "同じID・版の採用内容が矛盾しています"
                    )
        known = self.get_revision(snapshot.revision_id)
        numbered = self.get_revision_by_number(snapshot.shared_id, snapshot.revision)
        identity = (snapshot.shared_id, snapshot.revision, snapshot.canonical_checksum)
        if known is not None and (known.shared_id, known.revision, known.canonical_checksum) != identity:
            raise PayloadMismatchError("採用revision_idと既知の正本版が矛盾しています")
        if numbered is not None and (numbered.revision_id, numbered.canonical_checksum) != (snapshot.revision_id, snapshot.canonical_checksum):
            raise PayloadMismatchError("採用ID・版と既知の正本版が矛盾しています")

    def save_adopted(self, snapshot: AdoptedSnapshot) -> None:
        with self.transaction():
            self._validate_adopted_identity(snapshot)
            prior = self._adopted.get(snapshot.snapshot_id)
            if prior is not None and prior != snapshot:
                raise PayloadMismatchError("immutable snapshot の置換はできません")
            self._adopted[snapshot.snapshot_id] = snapshot

    @_read_locked
    def get_adopted(self, snapshot_id: str) -> Optional[AdoptedSnapshot]:
        return self._adopted.get(snapshot_id)

    @_read_locked
    def list_adopted(self) -> List[AdoptedSnapshot]:
        return sorted(self._adopted.values(), key=lambda s: s.adopted_at)

    def save_local_snapshot(self, snapshot: LocalSnapshot) -> None:
        with self.transaction():
            if snapshot.verified is not False or snapshot.origin != "local":
                raise InvalidPayloadError("local snapshot は未検証です")
            self._local[snapshot.snapshot_id] = snapshot

    @_read_locked
    def get_local_snapshot(self, snapshot_id: str) -> Optional[LocalSnapshot]:
        return self._local.get(snapshot_id)

    @_read_locked
    def list_local_snapshots(self) -> List[LocalSnapshot]:
        return list(self._local.values())


class JsonFileSharedCharacterStore(InMemorySharedCharacterStore):
    """合成試験専用。単一process内transactionを一度のos.replaceで保存する。
    41本番のPostgreSQL保存や複数process用lockの代用品ではない。"""

    def __init__(self, path: str) -> None:
        super().__init__()
        self._path = path
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self._path):
            return
        with open(self._path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if data.get("format") != STORE_FORMAT:
            raise ValueError(f"対応していないstore形式です: {data.get('format')}")
        for item in data.get("revisions", []):
            rev = _revision_from_dict(item)
            if (
                rev.revision_id in self._revisions
                or self.get_revision_by_number(rev.shared_id, rev.revision) is not None
            ):
                raise InvalidPayloadError("保存済みrevisionが重複しています")
            self._revisions[rev.revision_id] = rev
        for shared_id, item in data.get("heads", {}).items():
            head = _head_from_dict(item)
            rev = self._revisions.get(head.head_revision_id)
            if rev is None or (
                shared_id,
                head.shared_id,
                head.head_revision,
                head.head_checksum,
            ) != (rev.shared_id, rev.shared_id, rev.revision, rev.canonical_checksum):
                raise InvalidPayloadError("保存済みheadの参照が不正です")
            self._heads[shared_id] = head
        self._operations = dict(data.get("operations", {}))
        for item in data.get("adopted", []):
            snap = _adopted_from_dict(item)
            snap.verify()
            if snap.snapshot_id in self._adopted:
                raise InvalidPayloadError("保存済みsnapshotが重複しています")
            self._validate_adopted_identity(snap)
            self._adopted[snap.snapshot_id] = snap
        for item in data.get("local", []):
            local = _local_from_dict(item)
            if local.verified is not False or local.origin != "local":
                raise InvalidPayloadError("local snapshot は未検証です")
            self._local[local.snapshot_id] = local
        for key, record in self._operations.items():
            if (
                not isinstance(key, str)
                or not key.strip()
                or not isinstance(record, dict)
                or set(record) != {"kind", "fingerprint", "result_id"}
            ):
                raise InvalidPayloadError("operation record が不正です")
            kind = record["kind"]
            if kind not in ("register", "adopt"):
                raise InvalidPayloadError("operation kind が不正です")
            results = self._revisions if kind == "register" else self._adopted
            if (
                record["result_id"] not in results
                or not isinstance(record["fingerprint"], str)
                or len(record["fingerprint"]) != 64
            ):
                raise InvalidPayloadError("operation result が不正です")
        self._withdrawn = set(data.get("withdrawn", []))
        if self._withdrawn.intersection(self._heads):
            raise InvalidPayloadError("撤回済みheadが残っています")
        for rev in self._revisions.values():
            previous = (
                self._revisions.get(rev.previous_revision_id)
                if rev.previous_revision_id
                else None
            )
            if (rev.revision == 1 and rev.previous_revision_id is not None) or (
                rev.revision > 1
                and (
                    previous is None
                    or previous.shared_id != rev.shared_id
                    or previous.revision != rev.revision - 1
                )
            ):
                raise InvalidPayloadError("revision chain が不正です")

    def _persist(self) -> None:
        data = {
            "format": STORE_FORMAT,
            "revisions": [r.to_dict() for r in self._revisions.values()],
            "heads": {k: v.to_dict() for k, v in self._heads.items()},
            "operations": self._operations,
            "adopted": [s.to_dict() for s in self._adopted.values()],
            "local": [s.to_dict() for s in self._local.values()],
            "withdrawn": sorted(self._withdrawn),
        }
        directory = os.path.dirname(os.path.abspath(self._path))
        fd, tmp_path = tempfile.mkstemp(prefix=".shared-characters-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


def new_snapshot_id() -> str:
    return str(uuid.uuid4())


def new_revision_id() -> str:
    return str(uuid.uuid4())
