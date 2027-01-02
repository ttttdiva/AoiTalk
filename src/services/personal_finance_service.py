"""F1 personal finance ENTRY service (owner-confirmed append only).

Trusted caller convention: the actor is issued by the contracts factories and
is *not* an authentication proof.  The service still refuses model actors and
any ``owner_confirmed`` value other than the exact boolean ``True``.

Only append exists here: no update, delete, summary, receipt, or model
auto-accept path.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Protocol
from uuid import UUID, uuid4

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from .personal_finance_contracts import (
    ACTOR_USER_ACTION,
    FinanceActor,
    FinanceActorNotAllowed,
    FinanceConflict,
    FinanceContractError,
    FinanceDigestMismatch,
    FinanceDuplicateRowRef,
    FinanceEntryView,
    FinanceIdempotencyRace,
    FinanceRow,
    FinanceSource,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    ORIGIN_KINDS,
    ORIGIN_MANUAL,
    compute_confirmed_digest,
)
from .personal_finance_matching import (
    MatchFacts,
    MatchScore,
    chunked,
    facts_key,
    match_key,
    neighbor_keys,
    score_match,
)
from .personal_async_guard import run_personal_guard

MAX_MATCH_RESULTS = 20
#: ``match_key`` を埋め戻すときに一度に復号する確定行の数。
MATCH_KEY_BACKFILL_PAGE = 200


def _parse_idempotency_key(value: object) -> str:
    if not isinstance(value, str):
        raise FinanceContractError("idempotency_key must be a string")
    key = value.strip()
    if not key or len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise FinanceContractError(
            f"idempotency_key must be 1..{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
        )
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in key):
        raise FinanceContractError("idempotency_key must not carry control characters")
    return key


def require_owner_actor(actor: object) -> FinanceActor:
    if not isinstance(actor, FinanceActor):
        raise FinanceActorNotAllowed("actor must be an issued FinanceActor")
    if actor.kind != ACTOR_USER_ACTION:
        raise FinanceActorNotAllowed("owner action required for finance entries")
    return actor


def entry_match_key(owner_user_id: UUID, row: FinanceRow) -> str:
    """照合用の鍵。行の中身を復号せずに候補を SQL で絞る。"""

    return match_key(
        owner_user_id, currency=row.currency, kind=row.kind,
        amount_minor=row.amount_minor, occurred_on=row.occurred_on,
    )


def entry_payload(
    row: FinanceRow,
    source: FinanceSource | None,
    *,
    meta: Mapping[str, Any] | None = None,
    additional_sources: Sequence[FinanceSource] | None = None,
) -> dict[str, Any]:
    """確定行の暗号化 payload。``meta`` は照合に使う取込元の識別子など。

    ``additional_sources`` は元の出典を置き換えない。空のときは鍵を足さない。
    """

    payload: dict[str, Any] = {
        "row": row.to_canonical(),
        "source": None if source is None else source.to_canonical(),
    }
    extras = tuple(additional_sources or ())
    if extras:
        payload["additional_sources"] = [item.to_canonical() for item in extras]
    if meta:
        payload["meta"] = dict(meta)
    return payload


def new_entry_model(
    *,
    owner_user_id: UUID,
    row: FinanceRow,
    content_digest: str,
    idempotency_key: str,
    payload: Mapping[str, Any],
    origin_kind: str,
    supersedes_entry_id: UUID | None = None,
) -> Any:
    """追記する確定行の ORM オブジェクト。取込の一括登録も同じ形で書く。

    訂正は前の行を指す新しい行の追記で、前の行は消さない。
    """

    from ..memory.models.personal_finance import PersonalFinanceEntry

    entry = PersonalFinanceEntry(
        id=uuid4(),
        owner_user_id=owner_user_id,
        row_ref=row.row_ref,
        idempotency_key=idempotency_key,
        content_digest=content_digest,
        confirmed_by_kind=ACTOR_USER_ACTION,
        origin_kind=origin_kind,
        entry_kind="record",
        supersedes_entry_id=supersedes_entry_id,
        match_key=entry_match_key(owner_user_id, row),
    )
    entry.payload = dict(payload)
    return entry


def current_entry_filter(model: Any) -> tuple[Any, ...]:
    """取り消されても、引き継がれてもいない現在の行だけを選ぶ条件。"""

    successor = aliased(model)
    return (
        model.entry_kind == "record",
        ~exists(select(1).select_from(successor).where(
            successor.owner_user_id == model.owner_user_id,
            successor.supersedes_entry_id == model.id,
        )),
    )


def record_facts(record: Mapping[str, Any]) -> MatchFacts:
    payload = record.get("payload") or {}
    row = payload.get("row") or {}
    meta = payload.get("meta") or {}
    return MatchFacts(
        occurred_on=date.fromisoformat(row["occurred_on"]), kind=row["kind"],
        amount_minor=row["amount_minor"], currency=row["currency"],
        account_alias=row.get("account_alias"), description=row.get("description"),
        external_id=meta.get("external_id"), provider=meta.get("provider"),
    )


async def ensure_entry_match_keys(
    session: Any,
    owner_user_id: UUID,
    *,
    guard: Callable[[], Any] | None = None,
) -> int:
    """照合用の ``match_key`` が空の確定行へ、本人の分だけ値を埋める。冪等。埋めた件数を返す。

    古い staged ``0201`` を適用済みの DB では、``match_key`` 列は nullable のまま追加され、
    upgrade 前に確定した手入力・レシートの行は値を持たない。値は本人ごとの HMAC（データ鍵が
    必要）なので migration の SQL では計算できず、照合が候補を探す直前にここで埋める。
    埋めないと、その行は候補に一切出ず、同じ取引の取込が確認なしで二重に登録される。

    対象は ``owner_user_id`` の ``entry_kind='record'`` だけ。payload から行の事実を取れない
    行は飛ばす（次回も空のまま）。埋めた分は flush のあと、この関数が commit する。
    """

    from ..memory.models.personal_finance import PersonalFinanceEntry as model

    filled = 0
    last_id: UUID | None = None
    while True:
        query = select(model).where(
            model.owner_user_id == owner_user_id,
            model.entry_kind == "record",
            model.match_key.is_(None),
        )
        if last_id is not None:
            query = query.where(model.id > last_id)
        result = await session.execute(query.order_by(model.id).limit(MATCH_KEY_BACKFILL_PAGE))
        await run_personal_guard(guard)
        page = result.scalars().all()
        if not page:
            break
        for entry in page:
            try:
                key = facts_key(owner_user_id, record_facts({"payload": entry.payload}))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            entry.match_key = key
            filled += 1
        last_id = page[-1].id
        if len(page) < MATCH_KEY_BACKFILL_PAGE:
            break
    if filled:
        await session.flush()
        await run_personal_guard(guard)
        await session.commit()
    return filled


class PersonalFinanceRepository(Protocol):
    """Owner-filtered storage contract used by the service."""

    async def get_by_idempotency_key(
        self,
        *,
        owner_user_id: UUID,
        idempotency_key: str,
        guard: Callable[[], Any] | None = None,
    ) -> Mapping[str, Any] | None: ...

    async def get_by_row_ref(
        self,
        *,
        owner_user_id: UUID,
        row_ref: UUID,
        guard: Callable[[], Any] | None = None,
    ) -> Mapping[str, Any] | None: ...

    async def list_by_owner(
        self,
        *,
        owner_user_id: UUID,
        limit: int,
        guard: Callable[[], Any] | None = None,
    ) -> list[Mapping[str, Any]]: ...

    async def list_by_match_keys(
        self,
        *,
        owner_user_id: UUID,
        match_keys: Sequence[str],
        guard: Callable[[], Any] | None = None,
    ) -> list[Mapping[str, Any]]: ...

    async def insert(
        self,
        *,
        owner_user_id: UUID,
        idempotency_key: str,
        row: FinanceRow,
        content_digest: str,
        confirmed_by_kind: str,
        payload: Mapping[str, Any],
        origin_kind: str,
        guard: Callable[[], Any] | None = None,
    ) -> Mapping[str, Any]: ...


def _view_from_record(record: Mapping[str, Any], *, replayed: bool) -> FinanceEntryView:
    payload = record.get("payload") or {}
    row = payload.get("row") or {}
    source = payload.get("source")
    return FinanceEntryView(
        owner_user_id=record["owner_user_id"],
        row_ref=record["row_ref"],
        occurred_on=row["occurred_on"],
        kind=row["kind"],
        amount_minor=row["amount_minor"],
        currency=row["currency"],
        account_alias=row["account_alias"],
        category=row.get("category"),
        source=None if source is None else dict(source),
        content_digest=record["content_digest"],
        idempotency_key=record["idempotency_key"],
        confirmed_by_kind=record["confirmed_by_kind"],
        replayed=replayed,
        description=row.get("description"),
        memo=row.get("memo"),
        origin_kind=record.get("origin_kind") or ORIGIN_MANUAL,
        additional_sources=tuple(dict(item) for item in (payload.get("additional_sources") or ())),
    )


class PersonalFinanceService:
    """Bounded F1 entry service: append confirmed entry, nothing else."""

    def __init__(self, repository: PersonalFinanceRepository) -> None:
        self._repository = repository

    async def list_confirmed_entries(
        self,
        actor: FinanceActor,
        *,
        limit: int = 100,
        guard: Callable[[], None] | None = None,
    ) -> tuple[FinanceEntryView, ...]:
        """Return a bounded, owner-filtered view of confirmed entries.

        The repository applies the owner predicate in SQL before decrypting
        payloads and invokes ``guard`` immediately after the query.  This read
        adapter exposes only the same canonical private row/source projection
        as the append service; it does not widen dataset or project scope.
        """

        if not isinstance(actor, FinanceActor) or actor.kind != ACTOR_USER_ACTION:
            raise FinanceActorNotAllowed("owner action required to read finance entries")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise FinanceContractError("limit must be within 1..1000")
        records = await self._repository.list_by_owner(
            owner_user_id=actor.owner_user_id,
            limit=limit,
            guard=guard,
        )
        await run_personal_guard(guard)
        return tuple(_view_from_record(record, replayed=False) for record in records)

    async def get_confirmed_entry(
        self,
        actor: FinanceActor,
        *,
        row_ref: UUID,
        guard: Callable[[], None] | None = None,
    ) -> FinanceEntryView | None:
        """Return one confirmed row only within the authenticated owner scope."""

        if not isinstance(actor, FinanceActor) or actor.kind != ACTOR_USER_ACTION:
            raise FinanceActorNotAllowed("owner action required to read finance entries")
        if not isinstance(row_ref, UUID):
            raise FinanceContractError("row_ref must be a UUID")
        record = await self._repository.get_by_row_ref(
            owner_user_id=actor.owner_user_id,
            row_ref=row_ref,
            guard=guard,
        )
        await run_personal_guard(guard)
        return None if record is None else _view_from_record(record, replayed=False)

    async def match_candidates(
        self,
        actor: FinanceActor,
        *,
        facts: MatchFacts,
        exclude_row_refs: Sequence[UUID] = (),
        guard: Callable[[], None] | None = None,
    ) -> tuple[tuple[FinanceEntryView, MatchScore], ...]:
        """照合の候補になる確定行を、点数の高い順に返す（前後 ``MAX_DATE_DISTANCE`` 日）。"""

        if not isinstance(actor, FinanceActor) or actor.kind != ACTOR_USER_ACTION:
            raise FinanceActorNotAllowed("owner action required to read finance entries")
        records = await self._repository.list_by_match_keys(
            owner_user_id=actor.owner_user_id,
            match_keys=neighbor_keys(actor.owner_user_id, facts),
            guard=guard,
        )
        await run_personal_guard(guard)
        excluded = set(exclude_row_refs)
        found = []
        for record in records:
            if record["row_ref"] in excluded:
                continue
            score = score_match(facts, record_facts(record))
            if score is not None:
                found.append((_view_from_record(record, replayed=False), score))
        found.sort(key=lambda item: (-item[1].score, str(item[0].row_ref)))
        return tuple(found)

    async def append_confirmed_entry(
        self,
        actor: FinanceActor,
        *,
        row: Mapping[str, Any],
        source: Mapping[str, Any] | None = None,
        confirmed_digest: str,
        owner_confirmed: bool,
        idempotency_key: str,
        origin_kind: str = ORIGIN_MANUAL,
        guard: Callable[[], Any] | None = None,
    ) -> FinanceEntryView:
        if not isinstance(actor, FinanceActor):
            raise FinanceActorNotAllowed("actor must be an issued FinanceActor")
        if actor.kind != ACTOR_USER_ACTION:
            raise FinanceActorNotAllowed("model actors cannot confirm finance entries")
        if owner_confirmed is not True:
            raise FinanceContractError("owner_confirmed must be exactly True")
        if origin_kind not in ORIGIN_KINDS:
            raise FinanceContractError("unsupported origin kind")

        key = _parse_idempotency_key(idempotency_key)
        entry_row = FinanceRow.from_mapping(row)
        entry_source = None if source is None else FinanceSource.from_mapping(source)

        expected_digest = compute_confirmed_digest(
            owner_user_id=actor.owner_user_id,
            row=entry_row,
            source=entry_source,
        )
        if not isinstance(confirmed_digest, str):
            raise FinanceDigestMismatch("confirmed_digest must be a SHA256 hex digest")
        if confirmed_digest.strip().lower() != expected_digest:
            raise FinanceDigestMismatch(
                "confirmed_digest does not bind the owner and normalized content"
            )

        payload = entry_payload(entry_row, entry_source)

        existing = await self._repository.get_by_idempotency_key(
            owner_user_id=actor.owner_user_id,
            idempotency_key=key,
            guard=guard,
        )
        await run_personal_guard(guard)
        if existing is not None:
            return self._replay_or_conflict(existing, content_digest=expected_digest)

        duplicate = await self._repository.get_by_row_ref(
            owner_user_id=actor.owner_user_id,
            row_ref=entry_row.row_ref,
            guard=guard,
        )
        await run_personal_guard(guard)
        if duplicate is not None:
            raise FinanceDuplicateRowRef(
                "row_ref is already stored for this owner by another operation"
            )

        try:
            record = await self._repository.insert(
                owner_user_id=actor.owner_user_id,
                idempotency_key=key,
                row=entry_row,
                content_digest=expected_digest,
                confirmed_by_kind=actor.kind,
                payload=payload,
                origin_kind=origin_kind,
                guard=guard,
            )
            await run_personal_guard(guard)
        except FinanceIdempotencyRace:
            raced = await self._repository.get_by_idempotency_key(
                owner_user_id=actor.owner_user_id,
                idempotency_key=key,
                guard=guard,
            )
            await run_personal_guard(guard)
            if raced is None:  # pragma: no cover - defensive
                raise
            return self._replay_or_conflict(raced, content_digest=expected_digest)

        return _view_from_record(record, replayed=False)

    @staticmethod
    def _replay_or_conflict(
        record: Mapping[str, Any],
        *,
        content_digest: str,
    ) -> FinanceEntryView:
        if record.get("content_digest") != content_digest:
            raise FinanceConflict(
                "idempotency_key already recorded with different content"
            )
        return _view_from_record(record, replayed=True)


def _record_from_entry(entry: Any) -> dict[str, Any]:
    return {
        "entry_id": entry.id,
        "owner_user_id": entry.owner_user_id,
        "row_ref": entry.row_ref,
        "idempotency_key": entry.idempotency_key,
        "content_digest": entry.content_digest,
        "confirmed_by_kind": entry.confirmed_by_kind,
        "origin_kind": entry.origin_kind,
        "payload": entry.payload,
    }


def _translate_integrity_error(exc: IntegrityError) -> FinanceContractError:
    detail = str(getattr(exc, "orig", exc))
    if "uq_personal_finance_entries_owner_row_ref" in detail:
        return FinanceDuplicateRowRef(
            "row_ref is already stored for this owner by another operation"
        )
    if "uq_personal_finance_entries_owner_idempotency_key" in detail:
        return FinanceIdempotencyRace(
            "concurrent append collided on the owner idempotency key"
        )
    return FinanceContractError("finance entry insert failed a uniqueness rule")


class SqlPersonalFinanceRepository:
    """AsyncSession-factory repository with owner-filtered reads/inserts."""

    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    async def _open(self) -> Any:
        """本番の DatabaseManager.get_session() は coroutine を返すため、awaitable なら解決してから使う。"""
        session = self._session_factory()
        if inspect.isawaitable(session):
            session = await session
        return session

    @staticmethod
    def _model() -> Any:
        from ..memory.models.personal_finance import PersonalFinanceEntry

        return PersonalFinanceEntry

    async def get_by_idempotency_key(
        self,
        *,
        owner_user_id: UUID,
        idempotency_key: str,
        guard: Callable[[], Any] | None = None,
    ) -> dict[str, Any] | None:
        model = self._model()
        async with await self._open() as session:
            result = await session.execute(
                select(model).where(
                    model.owner_user_id == owner_user_id,
                    model.idempotency_key == idempotency_key,
                )
            )
            await run_personal_guard(guard)
            entry = result.scalar_one_or_none()
            return None if entry is None else _record_from_entry(entry)

    async def get_by_row_ref(
        self,
        *,
        owner_user_id: UUID,
        row_ref: UUID,
        guard: Callable[[], Any] | None = None,
    ) -> dict[str, Any] | None:
        """``guard`` (trusted read hook) runs right after the DB await, before payload decryption."""
        model = self._model()
        async with await self._open() as session:
            result = await session.execute(
                select(model).where(
                    model.owner_user_id == owner_user_id,
                    model.row_ref == row_ref,
                )
            )
            await run_personal_guard(guard)
            entry = result.scalar_one_or_none()
            return None if entry is None else _record_from_entry(entry)

    async def list_by_owner(
        self,
        *,
        owner_user_id: UUID,
        limit: int,
        guard: Callable[[], Any] | None = None,
    ) -> list[dict[str, Any]]:
        """いま有効な行だけ。訂正で引き継がれた行は含めない。復号の前に本人の範囲を確かめる。"""

        model = self._model()
        async with await self._open() as session:
            result = await session.execute(
                select(model)
                .where(
                    model.owner_user_id == owner_user_id,
                    model.confirmed_by_kind == ACTOR_USER_ACTION,
                    *current_entry_filter(model),
                )
                .order_by(model.created_at.desc(), model.id.desc())
                .limit(limit)
            )
            await run_personal_guard(guard)
            entries = result.scalars().all()
            return [_record_from_entry(entry) for entry in entries]

    async def list_by_match_keys(
        self,
        *,
        owner_user_id: UUID,
        match_keys: Sequence[str],
        guard: Callable[[], Any] | None = None,
    ) -> list[dict[str, Any]]:
        """照合の鍵に当たる現在の行。owner の SQL 条件で絞ってから payload を復号する。

        鍵が空の行（古い staged 0201 の DB で upgrade 前に確定した行）は、先に本人の分だけ埋める。
        """

        model = self._model()
        entries: list[Any] = []
        async with await self._open() as session:
            await ensure_entry_match_keys(session, owner_user_id, guard=guard)
            for batch in chunked(dict.fromkeys(match_keys)):
                result = await session.execute(select(model).where(
                    model.owner_user_id == owner_user_id,
                    model.match_key.in_(batch),
                    *current_entry_filter(model),
                ))
                await run_personal_guard(guard)
                entries.extend(result.scalars().all())
            return [_record_from_entry(entry) for entry in entries]

    async def insert(
        self,
        *,
        owner_user_id: UUID,
        idempotency_key: str,
        row: FinanceRow,
        content_digest: str,
        confirmed_by_kind: str,
        payload: Mapping[str, Any],
        origin_kind: str = ORIGIN_MANUAL,
        guard: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        entry = new_entry_model(
            owner_user_id=owner_user_id, row=row, content_digest=content_digest,
            idempotency_key=idempotency_key, payload=payload, origin_kind=origin_kind,
        )
        row_ref = row.row_ref
        record = {
            "entry_id": entry.id,
            "owner_user_id": owner_user_id,
            "row_ref": row_ref,
            "idempotency_key": idempotency_key,
            "content_digest": content_digest,
            "confirmed_by_kind": confirmed_by_kind,
            "origin_kind": origin_kind,
            "payload": dict(payload),
        }
        async with await self._open() as session:
            session.add(entry)
            try:
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise _translate_integrity_error(exc) from exc
        return record
