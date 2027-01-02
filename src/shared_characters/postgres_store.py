"""41正本専用のPostgreSQL adapter。既存Characterや利用側snapshotを扱わない。

認証済みuser IDをHTTP compositionで注入する。profile.owner='41'はアプリの
出自であり、この認証スコープを置き換えない。専用の未使用sync Sessionを返す
factory（DatabaseManager.get_sync_session等）を渡す。既存request Sessionを
共有しない。READ COMMITTEDとowner単位transaction advisory lockにより、
存在しないIDの初回作成も含め、serviceのread/compare/write全体を直列化する。
owner内は粗粒度lockを採用し、異なるownerは独立。全DBのmemoryコピーはしない。
"""

from __future__ import annotations

import hashlib
import threading
from contextlib import contextmanager
from typing import Callable, Iterator

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError, DataError, IntegrityError
from sqlalchemy.orm import Session

from .contract import (
    InvalidPayloadError,
    NotFoundError,
    PayloadMismatchError,
    RevisionConflictError,
    SharedCharacterHead,
    SharedCharacterListItem,
    SharedCharacterRevision,
    StorageTransactionError,
    UnavailableError,
    _is_sha256_hex,
    _is_uuid,
    validate_utc_timestamp,
)
from .store import _revision_from_dict

# Dedicated metadata: never create_all() against an application database. Apply
# the reviewed Alembic migration separately. No legacy Character relationships.
metadata = sa.MetaData()
identities = sa.Table(
    "shared_character_identities",
    metadata,
    sa.Column("owner_user_id", sa.String(255), primary_key=True),
    sa.Column("shared_id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("head_revision_id", sa.Uuid(as_uuid=False), nullable=False),
    sa.Column("head_revision", sa.BigInteger, nullable=False),
    sa.Column("head_checksum", sa.String(64), nullable=False),
    sa.Column("updated_at", sa.String(27), nullable=False),
    sa.Column("withdrawn", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.UniqueConstraint(
        "owner_user_id", "shared_id", "kind", name="uq_sc_identity_kind"
    ),
    sa.CheckConstraint("kind IN ('general', 'u1')", name="ck_sc_identity_kind"),
    sa.CheckConstraint(
        "head_revision BETWEEN 1 AND 9007199254740991", name="ck_sc_head_number"
    ),
)
revisions = sa.Table(
    "shared_character_revisions",
    metadata,
    sa.Column("owner_user_id", sa.String(255), primary_key=True),
    sa.Column("revision_id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("shared_id", sa.Uuid(as_uuid=False), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("revision", sa.BigInteger, nullable=False),
    sa.Column("previous_revision_id", sa.Uuid(as_uuid=False)),
    sa.Column("previous_revision", sa.BigInteger),
    sa.Column("canonical_checksum", sa.String(64), nullable=False),
    sa.Column("profile", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
    # Preserve the contract's exact UTC text for idempotent round-trip equality.
    sa.Column("created_at", sa.String(27), nullable=False),
    sa.UniqueConstraint(
        "owner_user_id", "shared_id", "revision", name="uq_sc_revision_number"
    ),
    sa.UniqueConstraint(
        "owner_user_id",
        "shared_id",
        "revision_id",
        "revision",
        name="uq_sc_revision_link",
    ),
    sa.UniqueConstraint(
        "owner_user_id",
        "shared_id",
        "revision_id",
        "revision",
        "canonical_checksum",
        name="uq_sc_revision_head",
    ),
    sa.CheckConstraint(
        "revision BETWEEN 1 AND 9007199254740991", name="ck_sc_revision_number"
    ),
    sa.CheckConstraint(
        "(revision = 1 AND previous_revision_id IS NULL AND previous_revision IS NULL) OR "
        "(revision > 1 AND previous_revision_id IS NOT NULL AND previous_revision IS NOT NULL AND previous_revision = revision - 1)",
        name="ck_sc_revision_previous",
    ),
    sa.ForeignKeyConstraint(
        ["owner_user_id", "shared_id", "kind"],
        [
            "shared_character_identities.owner_user_id",
            "shared_character_identities.shared_id",
            "shared_character_identities.kind",
        ],
        name="fk_sc_revision_identity",
        ondelete="RESTRICT",
    ),
    sa.ForeignKeyConstraint(
        ["owner_user_id", "shared_id", "previous_revision_id", "previous_revision"],
        [
            "shared_character_revisions.owner_user_id",
            "shared_character_revisions.shared_id",
            "shared_character_revisions.revision_id",
            "shared_character_revisions.revision",
        ],
        name="fk_sc_revision_previous",
        ondelete="RESTRICT",
    ),
)
identities.append_constraint(
    sa.ForeignKeyConstraint(
        [
            "owner_user_id",
            "shared_id",
            "head_revision_id",
            "head_revision",
            "head_checksum",
        ],
        [
            "shared_character_revisions.owner_user_id",
            "shared_character_revisions.shared_id",
            "shared_character_revisions.revision_id",
            "shared_character_revisions.revision",
            "shared_character_revisions.canonical_checksum",
        ],
        name="fk_sc_identity_head",
        deferrable=True,
        initially="DEFERRED",
        use_alter=True,
    )
)
operations = sa.Table(
    "shared_character_operations",
    metadata,
    sa.Column("owner_user_id", sa.String(255), primary_key=True),
    sa.Column("operation_key", sa.String(200), primary_key=True),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("fingerprint", sa.String(64), nullable=False),
    sa.Column("result_id", sa.Uuid(as_uuid=False), nullable=False),
    sa.CheckConstraint("kind = 'register'", name="ck_sc_operation_kind"),
    sa.ForeignKeyConstraint(
        ["owner_user_id", "result_id"],
        [
            "shared_character_revisions.owner_user_id",
            "shared_character_revisions.revision_id",
        ],
        name="fk_sc_operation_result",
        ondelete="RESTRICT",
    ),
)


def _owner_lock_key(owner_user_id: str) -> int:
    digest = hashlib.sha256(
        ("41.shared_characters/v1\0" + owner_user_id).encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _validate_postgres_values(value) -> None:
    """Reject values PostgreSQL text/JSONB cannot represent, without echoing data.

    This is an adapter storage constraint, not a change to the shared contract.
    JSON escaping does not make U+0000 representable in JSONB.
    Visit object keys as well as nested values and array members.
    """
    if isinstance(value, str):
        if "\x00" in value:
            raise InvalidPayloadError("PostgreSQL保存値にNUL文字は使用できません")
        try:
            value.encode("utf-8", "strict")
        except UnicodeEncodeError as error:
            raise InvalidPayloadError(
                "PostgreSQL保存値は有効なUnicode文字列です"
            ) from error
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_postgres_values(key)
            _validate_postgres_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _validate_postgres_values(item)


class PostgresSharedCharacterStore:
    """Canonical-only store. Consumer adoption APIs deliberately fail closed.

    Share the factory, not a Session. Thread-local transaction state permits a
    store to be used concurrently by synchronous workers. Do not cross async
    tasks with an open sync transaction; offload the whole service call instead.
    No connection or schema operation occurs during construction.
    """

    def __init__(
        self, session_factory: Callable[[], Session], *, authenticated_user_id: str
    ):
        if (
            not isinstance(authenticated_user_id, str)
            or not authenticated_user_id.strip()
            or authenticated_user_id != authenticated_user_id.strip()
            or len(authenticated_user_id) > 255
            or "\x00" in authenticated_user_id
        ):
            raise InvalidPayloadError(
                "認証済みuser IDは空でない255文字以内の文字列です"
            )
        try:
            authenticated_user_id.encode("utf-8", "strict")
        except UnicodeEncodeError as error:
            raise InvalidPayloadError("認証済みuser IDが不正です") from error
        self._owner = authenticated_user_id
        self._session_factory = session_factory
        self._state = threading.local()

    def _lock_owner(self, session: Session) -> None:
        connection = session.connection()
        if connection.dialect.name != "postgresql":
            raise StorageTransactionError("このadapterにはPostgreSQLが必要です")
        if (
            connection.get_isolation_level() != "READ COMMITTED"
            or getattr(connection.connection.dbapi_connection, "autocommit", False)
            is True
        ):
            raise StorageTransactionError("専用SessionにはREAD COMMITTEDが必要です")
        session.execute(
            sa.text("SELECT pg_advisory_xact_lock(:owner_lock_key)"),
            {"owner_lock_key": _owner_lock_key(self._owner)},
        )

    @contextmanager
    def transaction(self) -> Iterator[PostgresSharedCharacterStore]:
        """Join nested calls; even a caught nested failure makes outer rollback-only."""
        if getattr(self._state, "session", None) is not None:
            try:
                if self._state.failed:
                    raise StorageTransactionError("transactionはrollback-onlyです")
                yield self
            except BaseException:
                self._state.failed = True
                raise
            return

        session = self._session_factory()
        # Caller-owned transaction must never be committed, rolled back or closed.
        if session.in_transaction():
            raise StorageTransactionError("未使用の専用Sessionを返すfactoryが必要です")
        self._state.session = session
        self._state.failed = False
        try:
            with session.begin():
                self._lock_owner(session)
                yield self
                if self._state.failed:
                    raise StorageTransactionError(
                        "transaction内の失敗により全操作を取り消しました"
                    )
        except IntegrityError as error:
            raise PayloadMismatchError(
                "共有revision・head・operationの整合性制約に違反しました"
            ) from error
        except DataError as error:
            raise InvalidPayloadError("PostgreSQLへ保存できない値です") from error
        except DBAPIError as error:
            raise UnavailableError(
                "共有キャラクターの保存に失敗しました。operation_keyで結果を確認してください"
            ) from error
        finally:
            self._state.session = None
            self._state.failed = False
            session.close()

    def _where(self, table):
        return table.c.owner_user_id == self._owner

    def _one(self, table, *conditions):
        return (
            self._state.session.execute(
                sa.select(table).where(self._where(table), *conditions).limit(1)
            )
            .mappings()
            .one_or_none()
        )

    def _identity(self, shared_id):
        return self._one(identities, identities.c.shared_id == shared_id)

    @staticmethod
    def _decode_revision(row) -> SharedCharacterRevision:
        data = {
            key: row[key]
            for key in (
                "revision_id",
                "shared_id",
                "revision",
                "previous_revision_id",
                "canonical_checksum",
                "profile",
                "created_at",
            )
        }
        _validate_postgres_values(data)
        revision = _revision_from_dict(data)
        if (
            row["kind"] != revision.profile.kind
            or row["profile"] != revision.profile.to_dict()
        ):
            raise InvalidPayloadError("保存済みprofile identity・正規化が不正です")
        expected_previous = revision.revision - 1 if revision.revision > 1 else None
        if row["previous_revision"] != expected_previous or (
            revision.previous_revision_id is None
        ) != (revision.revision == 1):
            raise InvalidPayloadError("保存済みrevision chainが不正です")
        return revision

    def _validated_revision(self, row) -> SharedCharacterRevision:
        revision = self._decode_revision(row)
        identity = self._identity(revision.shared_id)
        if (
            identity is None
            or identity["kind"] != revision.profile.kind
            or revision.revision > identity["head_revision"]
        ):
            raise InvalidPayloadError("保存済みrevisionのowner・kind参照が不正です")
        if revision.previous_revision_id is not None:
            previous_row = self._one(
                revisions, revisions.c.revision_id == revision.previous_revision_id
            )
            if previous_row is None:
                raise InvalidPayloadError("保存済みprevious revisionがありません")
            previous = self._decode_revision(previous_row)
            if (previous.shared_id, previous.revision, previous.profile.kind) != (
                revision.shared_id,
                revision.revision - 1,
                revision.profile.kind,
            ):
                raise InvalidPayloadError("保存済みrevision chainの参照が不正です")
        if revision.profile.base_shared_id is not None:
            base = self._identity(revision.profile.base_shared_id)
            if base is None or base["kind"] != "general":
                raise InvalidPayloadError("保存済みgeneral関連づけが不正です")
        return revision

    def _validated_head(self, identity) -> SharedCharacterHead:
        row = self._one(
            revisions, revisions.c.revision_id == identity["head_revision_id"]
        )
        if row is None:
            raise InvalidPayloadError("保存済みhead revisionがありません")
        revision = self._validated_revision(row)
        if (
            identity["shared_id"],
            identity["head_revision"],
            identity["head_checksum"],
        ) != (revision.shared_id, revision.revision, revision.canonical_checksum):
            raise InvalidPayloadError("保存済みheadとrevisionが一致しません")
        if (
            self._one(
                revisions,
                revisions.c.shared_id == revision.shared_id,
                revisions.c.revision > revision.revision,
            )
            is not None
        ):
            raise InvalidPayloadError("保存済みheadが最新revisionではありません")
        validate_utc_timestamp(identity["updated_at"])
        return SharedCharacterHead(
            identity["shared_id"],
            revision.revision_id,
            revision.revision,
            revision.canonical_checksum,
            identity["updated_at"],
        )

    def get_head(self, shared_id: str):
        with self.transaction():
            identity = self._identity(shared_id)
            if identity is None:
                return None
            head = self._validated_head(identity)
            return None if identity["withdrawn"] else head

    def get_revision(self, revision_id: str):
        with self.transaction():
            row = self._one(revisions, revisions.c.revision_id == revision_id)
            return self._validated_revision(row) if row is not None else None

    def get_revision_by_number(self, shared_id: str, revision: int):
        with self.transaction():
            row = self._one(
                revisions,
                revisions.c.shared_id == shared_id,
                revisions.c.revision == revision,
            )
            return self._validated_revision(row) if row is not None else None

    def has_shared(self, shared_id: str) -> bool:
        with self.transaction():
            identity = self._identity(shared_id)
            if identity is not None:
                self._validated_head(identity)
            return identity is not None

    def is_withdrawn(self, shared_id: str) -> bool:
        with self.transaction():
            identity = self._identity(shared_id)
            if identity is not None:
                self._validated_head(identity)
            return identity is not None and identity["withdrawn"]

    def list_shared(self, include_withdrawn: bool = False) -> list[SharedCharacterListItem]:
        with self.transaction():
            conditions = [self._where(identities)]
            if not include_withdrawn:
                conditions.append(identities.c.withdrawn.is_(False))
            previous = revisions.alias("previous")
            base = identities.alias("base")
            newer = revisions.alias("newer")
            source = identities.outerjoin(revisions, sa.and_(
                revisions.c.owner_user_id == identities.c.owner_user_id,
                revisions.c.revision_id == identities.c.head_revision_id,
            )).outerjoin(previous, sa.and_(
                previous.c.owner_user_id == revisions.c.owner_user_id,
                previous.c.revision_id == revisions.c.previous_revision_id,
            )).outerjoin(base, sa.and_(
                base.c.owner_user_id == identities.c.owner_user_id,
                sa.cast(base.c.shared_id, sa.String) == revisions.c.profile["base_shared_id"].as_string(),
            ))
            has_newer = sa.exists(sa.select(1).select_from(newer).where(
                newer.c.owner_user_id == identities.c.owner_user_id,
                newer.c.shared_id == identities.c.shared_id,
                newer.c.revision > identities.c.head_revision,
            ))
            columns = [c.label("identity_" + c.name) for c in identities.c]
            columns += [c.label("revision_" + c.name) for c in revisions.c]
            columns += [c.label("previous_" + c.name) for c in previous.c]
            columns += [base.c.kind.label("base_kind"), has_newer.label("has_newer")]
            rows = self._state.session.execute(sa.select(*columns).select_from(source).where(*conditions)).mappings()
            items = []
            for row in rows:
                identity = {c.name: row["identity_" + c.name] for c in identities.c}
                revision_row = {c.name: row["revision_" + c.name] for c in revisions.c}
                if revision_row["revision_id"] is None:
                    raise InvalidPayloadError("保存済みhead revisionがありません")
                revision = self._decode_revision(revision_row)
                if (identity["shared_id"], identity["kind"], identity["head_revision"], identity["head_checksum"]) != (revision.shared_id, revision.profile.kind, revision.revision, revision.canonical_checksum) or row["has_newer"]:
                    raise InvalidPayloadError("保存済みheadとrevisionが一致しません")
                if revision.previous_revision_id is not None:
                    previous_row = {c.name: row["previous_" + c.name] for c in previous.c}
                    if previous_row["revision_id"] is None:
                        raise InvalidPayloadError("保存済みprevious revisionがありません")
                    prior = self._decode_revision(previous_row)
                    if (prior.shared_id, prior.revision, prior.profile.kind) != (revision.shared_id, revision.revision - 1, revision.profile.kind):
                        raise InvalidPayloadError("保存済みrevision chainの参照が不正です")
                if revision.profile.base_shared_id is not None and row["base_kind"] != "general":
                    raise InvalidPayloadError("保存済みgeneral関連づけが不正です")
                validate_utc_timestamp(identity["updated_at"])
                head = SharedCharacterHead(identity["shared_id"], revision.revision_id, revision.revision, revision.canonical_checksum, identity["updated_at"])
                profile = revision.profile
                items.append(
                    SharedCharacterListItem(
                        head.shared_id,
                        profile.management_name,
                        profile.name,
                        profile.kind,
                        profile.base_shared_id,
                        head.head_revision,
                        profile.representative_asset.to_dict()
                        if profile.representative_asset
                        else None,
                        profile.aliases,
                        revision.revision_id,
                        identity["withdrawn"],
                    )
                )
            return sorted(items, key=lambda item: item.management_name)

    def save_revision(
        self, revision: SharedCharacterRevision, head: SharedCharacterHead
    ) -> None:
        with self.transaction():
            revision_data = revision.to_dict()
            _validate_postgres_values((self._owner, revision_data, head.to_dict()))
            checked = _revision_from_dict(revision_data)
            if checked != revision:
                raise InvalidPayloadError("profileは正規化済みである必要があります")
            validate_utc_timestamp(head.updated_at)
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
                raise InvalidPayloadError("headとrevisionが一致しません")
            previous_by_id = self.get_revision(revision.revision_id)
            previous_by_number = self.get_revision_by_number(
                revision.shared_id, revision.revision
            )
            identity = self._identity(revision.shared_id)
            old_head = self._validated_head(identity) if identity is not None else None
            if previous_by_id is not None or previous_by_number is not None:
                if previous_by_id != revision or previous_by_number != revision:
                    raise PayloadMismatchError("immutable revisionの置換はできません")
                if identity["withdrawn"] or old_head != head:
                    raise RevisionConflictError(
                        "既存revisionへのhead巻き戻しはできません"
                    )
                return
            if identity is not None:
                if identity["withdrawn"]:
                    raise NotFoundError("撤回済みの共有キャラクターです")
                if identity["kind"] != revision.profile.kind:
                    raise InvalidPayloadError("kindは共有ID固有です")
                if (revision.revision, revision.previous_revision_id) != (
                    old_head.head_revision + 1,
                    old_head.head_revision_id,
                ):
                    raise RevisionConflictError("revisionの前提が現headと一致しません")
            elif revision.revision != 1 or revision.previous_revision_id is not None:
                raise RevisionConflictError("初回登録はrevision=1です")
            base_id = revision.profile.base_shared_id
            if base_id is not None:
                base_head = self.get_head(base_id)
                base_identity = self._identity(base_id)
                previous = (
                    self.get_revision(old_head.head_revision_id) if old_head else None
                )
                unchanged = (
                    previous is not None and previous.profile.base_shared_id == base_id
                )
                if base_identity is None or base_identity["kind"] != "general":
                    raise NotFoundError("general関連づけ先がありません")
                if base_head is None and not (unchanged and base_identity["withdrawn"]):
                    raise NotFoundError("新しい関連づけには有効なgeneral版が必要です")
            values = dict(
                head_revision_id=head.head_revision_id,
                head_revision=head.head_revision,
                head_checksum=head.head_checksum,
                updated_at=head.updated_at,
            )
            session = self._state.session
            if identity is None:
                session.execute(
                    identities.insert().values(
                        owner_user_id=self._owner,
                        shared_id=revision.shared_id,
                        kind=revision.profile.kind,
                        withdrawn=False,
                        **values,
                    )
                )
            session.execute(
                revisions.insert().values(
                    owner_user_id=self._owner,
                    kind=revision.profile.kind,
                    previous_revision=revision.revision - 1
                    if revision.revision > 1
                    else None,
                    **revision.to_dict(),
                )
            )
            if identity is not None:
                # Defense in depth: the owner lock protects the service's expected_revision
                # comparison; the conditional update also rejects stale direct saves.
                changed = session.execute(
                    identities.update()
                    .where(
                        self._where(identities),
                        identities.c.shared_id == revision.shared_id,
                        identities.c.head_revision_id == old_head.head_revision_id,
                        identities.c.head_revision == old_head.head_revision,
                        identities.c.withdrawn.is_(False),
                    )
                    .values(**values)
                )
                if changed.rowcount != 1:
                    raise RevisionConflictError("headの更新が競合しました")

    def lookup_operation(self, operation_key: str):
        with self.transaction():
            self._validate_operation_key(operation_key)
            row = self._one(operations, operations.c.operation_key == operation_key)
            if row is None:
                return None
            if (
                row["kind"] != "register"
                or not _is_sha256_hex(row["fingerprint"])
                or self.get_revision(row["result_id"]) is None
            ):
                raise InvalidPayloadError("保存済みoperationが不正です")
            return {key: row[key] for key in ("kind", "fingerprint", "result_id")}

    @staticmethod
    def _validate_operation_key(key):
        if (
            not isinstance(key, str)
            or not key.strip()
            or len(key) > 200
            or "\x00" in key
        ):
            raise InvalidPayloadError("operation_keyは空でない200文字以内の文字列です")
        try:
            key.encode("utf-8", "strict")
        except UnicodeEncodeError as error:
            raise InvalidPayloadError("operation_keyが不正です") from error

    def record_operation(
        self,
        operation_key: str,
        operation_kind: str,
        request_fingerprint: str,
        result_id: str,
    ):
        with self.transaction():
            _validate_postgres_values(
                (operation_key, operation_kind, request_fingerprint, result_id)
            )
            self._validate_operation_key(operation_key)
            if (
                operation_kind != "register"
                or not _is_sha256_hex(request_fingerprint)
                or not _is_uuid(result_id)
            ):
                raise InvalidPayloadError(
                    "41正本のoperationはregister revisionのみです"
                )
            if self.get_revision(result_id) is None:
                raise InvalidPayloadError("operationの結果revisionがありません")
            record = dict(
                kind=operation_kind,
                fingerprint=request_fingerprint,
                result_id=result_id,
            )
            prior = self.lookup_operation(operation_key)
            if prior is not None:
                if prior != record:
                    raise PayloadMismatchError("operation recordは置換できません")
                return
            self._state.session.execute(
                operations.insert().values(
                    owner_user_id=self._owner,
                    operation_key=operation_key,
                    **record,
                )
            )

    def withdraw(self, shared_id: str):
        with self.transaction():
            identity = self._identity(shared_id)
            if identity is None:
                raise NotFoundError("共有キャラクターが見つかりません")
            self._validated_head(identity)
            self._state.session.execute(
                identities.update()
                .where(
                    self._where(identities),
                    identities.c.shared_id == shared_id,
                )
                .values(withdrawn=True)
            )

    def _consumer_owned(self, *args, **kwargs):
        with self.transaction():
            raise InvalidPayloadError("採用・local snapshotは73/86側の保存領域です")

    save_adopted = _consumer_owned
    get_adopted = _consumer_owned
    list_adopted = _consumer_owned
    save_local_snapshot = _consumer_owned
    get_local_snapshot = _consumer_owned
    list_local_snapshots = _consumer_owned
