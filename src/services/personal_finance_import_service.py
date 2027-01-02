"""明細ファイルの取込・照合・本人確認つきの一括登録。

- ファイル単位: ``(本人, 取込元, SHA-256)`` が一意。同じファイルの再取込は同じ batch。
  同じ冪等キーで別の bytes を送ったときは衝突にする。
- 行単位: ``row_ref`` は本人・取込元・口座・行の同一性から決まる。外部IDが無い行は、
  新しいファイルの先頭が既存の並びと連続して一致する範囲だけ同じ同一性を引き継ぐ。
  一致しない行は別の出現番号になり、別の取引を登録済みの行へまとめない。
  期間が重なるファイルを取り込み直しても、登録済みの行は二重に登録せず、除外した行も戻さない。
- 他の取込元・手入力・レシートとの二重は照合で「疑い」を示し、行ごとの本人の明示確認を
  必須にする。自動では受理も破棄もしない。
- 登録・除外は本人の操作だけ。行の状態は取込行・追記専用の判断記録・確定行から導出する。
  登録済みの明細へレシートを足すときも、金額は変えず、元の出典を残した訂正行を追記する。
- 出典: 確定行は batch・SHA-256・元 CSV の行番号と bytes 範囲を持つ。追加した出典は
  その行を消さずに残す。元の行は保存した bytes の SHA-256 を再計算して一致したときだけ返す。

存在しない台帳・レシート候補の表は、照合の相手がないものとして扱う。
"""

from __future__ import annotations

import base64
import hashlib
import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import exists, inspect as sa_inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from ..memory.models.personal_finance import (
    PersonalFinanceEntry as Entry,
    PersonalFinanceImportBatch as Batch,
    PersonalFinanceImportDecision as Decision,
    PersonalFinanceImportRow as Row,
)
from .personal_async_guard import run_personal_guard
from .personal_finance_contracts import (
    ACTOR_USER_ACTION,
    FinanceActor,
    FinanceContractError,
    FinanceInputError,
    FinanceNotFound,
    FinanceRow,
    FinanceSource,
    FinanceStateConflict,
    ORIGIN_STATEMENT,
    compute_confirmed_digest,
    parse_decision_reason,
    sha256_json,
)
from .personal_finance_matching import (
    MatchFacts,
    STATUS_ALREADY,
    STATUS_LIKELY,
    STATUS_NEW,
    STATUS_POSSIBLE,
    chunked,
    classify,
    facts_key,
    neighbor_keys,
    score_match,
)
from .personal_finance_service import (
    _parse_idempotency_key,
    ensure_entry_match_keys,
    entry_payload,
    new_entry_model,
    record_facts,
    require_owner_actor,
)
from .personal_finance_statement_parser import (
    BLOCKING_REASONS,
    FLAG_CALC_EXCLUDED,
    FLAG_TRANSFER,
    PARSER_VERSION,
    PROVIDER_AUTO,
    codec_of,
    assign_row_identity_keys,
    parse_statement,
    statement_row_ref,
)

STATEMENT_MIME = "text/csv"
MAX_FILE_NAME = 255
MAX_ROW_CANDIDATES = 5
MAX_RECEIPT_SCAN = 200
MAX_LINK_SCAN = 1000
MAX_SELECTIONS = 500
MAX_ROW_PAGE = 500
_SELECTION_FIELDS = frozenset({
    "occurred_on", "kind", "amount_minor", "currency", "account_alias", "category",
    "description", "memo",
})

ROW_REGISTERED = "registered"
ROW_ALREADY = STATUS_ALREADY
ROW_EXCLUDED = "excluded"
ROW_NEEDS_REVIEW = "needs_review"
ROW_STATUSES = (
    STATUS_NEW, ROW_ALREADY, STATUS_LIKELY, STATUS_POSSIBLE,
    ROW_EXCLUDED, ROW_NEEDS_REVIEW, ROW_REGISTERED,
)


@dataclass(frozen=True)
class _Pool:
    registered_refs: frozenset
    entries: Mapping[str, list]
    pending_rows: Mapping[str, list]
    receipts: Sequence[tuple[str, MatchFacts]]


def _facts_from_proposal(proposal: Mapping[str, Any], signed: int | None, meta: Mapping[str, Any]) -> MatchFacts | None:
    occurred_on, amount = proposal.get("occurred_on"), proposal.get("amount_minor")
    if not occurred_on or not amount:
        return None
    kind = proposal.get("kind") or ("income" if (signed or 0) > 0 else "expense")
    return MatchFacts(
        occurred_on=date.fromisoformat(occurred_on), kind=kind, amount_minor=amount,
        currency=proposal.get("currency") or "JPY", account_alias=proposal.get("account_alias"),
        description=proposal.get("description"), external_id=meta.get("external_id"),
        provider=meta.get("provider"),
    )


def _facts_from_row(row: FinanceRow, meta: Mapping[str, Any]) -> MatchFacts:
    return MatchFacts(
        occurred_on=row.occurred_on, kind=row.kind, amount_minor=row.amount_minor,
        currency=row.currency, account_alias=row.account_alias, description=row.description,
        external_id=meta.get("external_id"), provider=meta.get("provider"),
    )


_CONFIDENCE = {STATUS_LIKELY: "high", STATUS_POSSIBLE: "medium", STATUS_NEW: "low"}


def _candidate_out(kind: str, facts: MatchFacts, score: int, reasons: Sequence[str], **refs: Any) -> dict:
    return {
        "kind": kind, "score": score, "confidence": _CONFIDENCE[classify(score)], "reasons": list(reasons),
        "row_ref": refs.get("row_ref"), "batch_ref": refs.get("batch_ref"),
        "line_no": refs.get("line_no"), "receipt_candidate_ref": refs.get("receipt_candidate_ref"),
        "occurred_on": facts.occurred_on.isoformat(), "amount_minor": facts.amount_minor,
        "currency": facts.currency, "account_alias": facts.account_alias,
        "description": facts.description,
    }


def _candidate_group(item: Mapping[str, Any]) -> int:
    if item["kind"] == "receipt":
        return 2
    return 1 if "same_row_pending" in item["reasons"] else 0


class PersonalFinanceImportService:
    def __init__(self, session_factory: Callable[[], Any]):
        self._session_factory = session_factory

    async def _open(self):
        session = self._session_factory()
        if inspect.isawaitable(session):
            session = await session
        return session

    async def _has_table(self, session, name: str) -> bool:
        connection = await session.connection()
        return await connection.run_sync(lambda sync_conn: sa_inspect(sync_conn).has_table(name))

    async def create_batch(
        self,
        actor: FinanceActor,
        *,
        file_name: str,
        content: bytes,
        idempotency_key: str,
        provider: str = PROVIDER_AUTO,
        column_map: Mapping[str, str] | None = None,
        default_account_alias: str | None = None,
        guard: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        actor = require_owner_actor(actor)
        owner = actor.owner_user_id
        key = _parse_idempotency_key(idempotency_key)
        if not isinstance(file_name, str) or not file_name.strip() or len(file_name) > MAX_FILE_NAME:
            raise FinanceInputError("statement_file_name_invalid")
        parsed = parse_statement(
            content, provider=provider, column_map=column_map,
            default_account_alias=default_account_alias,
        )
        sha256 = hashlib.sha256(content).hexdigest()

        existing = await self._existing_batch(owner, key=key, provider=parsed.provider, sha256=sha256, guard=guard)
        if existing is not None:
            return await self._batch_view(actor, existing, replayed=True, guard=guard)
        if parsed.needs_mapping:
            return {
                "batch_ref": None, "provider": parsed.provider, "file_name": file_name.strip(),
                "source_sha256": sha256, "encoding": parsed.encoding, "row_count": 0,
                "counts": {status: 0 for status in ROW_STATUSES}, "needs_mapping": True,
                "headers": list(parsed.headers), "column_map": dict(parsed.column_map),
                "missing_fields": list(parsed.missing_fields), "replayed": False, "created_at": None,
            }

        session = await self._open()
        try:
            prior_by_account = await self._prior_identity_keys(session, owner, parsed.provider, guard)
        finally:
            await session.close()
        identity_keys = assign_row_identity_keys(parsed.rows, prior_by_account)

        batch = Batch(
            id=uuid4(), owner_user_id=owner, idempotency_key=key, provider=parsed.provider,
            source_sha256=sha256, byte_size=len(content), encoding=parsed.encoding,
            parser_version=PARSER_VERSION, row_count=len(parsed.rows),
        )
        batch.payload = {
            "file_name": file_name.strip(),
            "content_base64": base64.b64encode(content).decode("ascii"),
            "headers": list(parsed.headers),
            "column_map": dict(parsed.column_map),
            "default_account_alias": default_account_alias,
        }
        rows = []
        for item, identity_key in zip(parsed.rows, identity_keys):
            proposal = {
                "occurred_on": item.occurred_on, "kind": item.kind, "amount_minor": item.amount_minor,
                "currency": item.currency, "account_alias": item.account_alias,
                "category": item.category, "description": item.description, "memo": item.memo,
            }
            meta = {
                "provider": parsed.provider, "external_id": item.external_id, "identity_key": identity_key,
            }
            facts = _facts_from_proposal(proposal, item.signed_amount, meta)
            row = Row(
                id=uuid4(), owner_user_id=owner, batch_id=batch.id, line_no=item.line_no,
                row_ref=statement_row_ref(owner, parsed.provider, item.account_alias, identity_key),
                match_key=None if facts is None else facts_key(owner, facts),
            )
            row.payload = {
                "cells": dict(item.cells), "proposal": proposal, "signed_amount": item.signed_amount,
                "flags": list(item.flags), "review_reasons": list(item.review_reasons), "meta": meta,
                "locator": {"kind": "csv_line", "line": item.line_no,
                            "byte_start": item.byte_start, "byte_end": item.byte_end},
            }
            rows.append(row)

        session = await self._open()
        raced = False
        batch_id = batch.id
        try:
            session.add(batch)
            try:
                await session.flush()
                session.add_all(rows)
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raced = True
        finally:
            await session.close()
        if raced:
            winner = await self._existing_batch(owner, key=key, provider=parsed.provider, sha256=sha256, guard=guard)
            if winner is None:
                raise FinanceStateConflict("import_conflict")
            return await self._batch_view(actor, winner, replayed=True, guard=guard)
        return await self._batch_view(actor, batch_id, replayed=False, guard=guard)

    async def _existing_batch(self, owner: UUID, *, key: str, provider: str, sha256: str, guard) -> UUID | None:
        session = await self._open()
        try:
            if not await self._has_table(session, Batch.__tablename__):
                return None
            by_key = (await session.execute(select(Batch.id, Batch.provider, Batch.source_sha256).where(
                Batch.owner_user_id == owner, Batch.idempotency_key == key))).first()
            await run_personal_guard(guard)
            if by_key is not None:
                if by_key.provider != provider or by_key.source_sha256 != sha256:
                    raise FinanceStateConflict("idempotency_key_reused")
                return by_key.id
            found = (await session.execute(select(Batch.id).where(
                Batch.owner_user_id == owner, Batch.provider == provider,
                Batch.source_sha256 == sha256))).scalar_one_or_none()
            await run_personal_guard(guard)
            return found
        finally:
            await session.close()

    async def _prior_identity_keys(self, session, owner: UUID, provider: str, guard) -> dict[str, list[str]]:
        """同じ取込元の、既に保存した行の同一性。口座ごと、取り込み順。"""

        if not await self._has_table(session, Batch.__tablename__):
            return {}
        batches = list((await session.execute(select(Batch).where(
            Batch.owner_user_id == owner, Batch.provider == provider,
        ).order_by(Batch.created_at, Batch.id))).scalars().all())
        await run_personal_guard(guard)
        grouped: dict[str, list[str]] = {}
        for batch in batches:
            stored = list((await session.execute(select(Row).where(
                Row.owner_user_id == owner, Row.batch_id == batch.id,
            ).order_by(Row.line_no))).scalars().all())
            await run_personal_guard(guard)
            for row in stored:
                payload = row.payload or {}
                identity_key = (payload.get("meta") or {}).get("identity_key")
                if not isinstance(identity_key, str) or not identity_key:
                    continue
                account = (payload.get("proposal") or {}).get("account_alias") or ""
                grouped.setdefault(account, []).append(identity_key)
        return grouped

    async def _load_batch(self, session, owner: UUID, batch_ref: UUID, guard) -> Any:
        if not isinstance(batch_ref, UUID):
            raise FinanceInputError("import_batch_ref_invalid")
        batch = (await session.execute(select(Batch).where(
            Batch.owner_user_id == owner, Batch.id == batch_ref))).scalar_one_or_none()
        await run_personal_guard(guard)
        if batch is None:
            raise FinanceNotFound("import_batch_not_found")
        return batch

    async def _decisions(self, session, owner: UUID, row_ids: Sequence[UUID], guard) -> dict[UUID, Any]:
        found: dict[UUID, Any] = {}
        if not row_ids or not await self._has_table(session, Decision.__tablename__):
            return found
        for batch in chunked(row_ids):
            result = await session.execute(select(Decision).where(
                Decision.owner_user_id == owner, Decision.row_id.in_(batch)))
            await run_personal_guard(guard)
            for decision in result.scalars().all():
                current = found.get(decision.row_id)
                if current is None or decision.decision == ROW_REGISTERED:
                    found[decision.row_id] = decision
        return found

    async def _excluded_refs(self, session, owner: UUID, rows: Sequence[Any], guard) -> set:
        """本人がどこかの取込で除外した行の ``row_ref``。

        期間が重なるファイルを取り込み直しても、除外した行が新しい batch に戻らない。
        """

        found: set = set()
        if not rows or not await self._has_table(session, Decision.__tablename__):
            return found
        for batch in chunked([row.row_ref for row in rows]):
            result = await session.execute(
                select(Row.row_ref).join(
                    Decision, (Decision.owner_user_id == Row.owner_user_id) & (Decision.row_id == Row.id),
                ).where(
                    Row.owner_user_id == owner, Row.row_ref.in_(batch), Decision.decision == ROW_EXCLUDED,
                )
            )
            await run_personal_guard(guard)
            found.update(result.scalars().all())
        return found

    async def _load_rows(self, session, owner: UUID, batch_ref: UUID, guard) -> tuple[list, dict]:
        rows = list((await session.execute(select(Row).where(
            Row.owner_user_id == owner, Row.batch_id == batch_ref).order_by(Row.line_no))).scalars().all())
        await run_personal_guard(guard)
        return rows, await self._decisions(session, owner, [row.id for row in rows], guard)

    async def _receipt_facts(self, session, owner: UUID, guard, linked_refs: set[str] | None = None) -> list[tuple[str, MatchFacts]]:
        if not await self._has_table(session, "personal_finance_receipt_candidates"):
            return []
        from ..memory.models.personal_finance_receipt import PersonalFinanceReceiptCandidate as ReceiptCandidate
        from .personal_finance_receipt_service import receipt_entry_ref

        candidates = list((await session.execute(select(ReceiptCandidate).where(
            ReceiptCandidate.owner_user_id == owner,
        ).order_by(ReceiptCandidate.recorded_at.desc()).limit(MAX_RECEIPT_SCAN))).scalars().all())
        await run_personal_guard(guard)
        refs = [receipt_entry_ref(candidate.id) for candidate in candidates]
        used: set = set()
        if await self._has_table(session, Entry.__tablename__):
            for batch in chunked(refs):
                result = await session.execute(select(Entry.row_ref).where(
                    Entry.owner_user_id == owner, Entry.row_ref.in_(batch)))
                await run_personal_guard(guard)
                used.update(result.scalars().all())
        found = []
        linked = linked_refs or set()
        for candidate in candidates:
            if receipt_entry_ref(candidate.id) in used or str(candidate.id) in linked:
                continue
            fields = ((candidate.payload or {}).get("proposal") or {}).get("fields") or {}
            try:
                found.append((str(candidate.id), MatchFacts(
                    occurred_on=date.fromisoformat(fields["occurred_on"]["value"]), kind="expense",
                    amount_minor=fields["amount_minor"]["value"], currency=fields["currency"]["value"],
                )))
            except (KeyError, TypeError, ValueError):
                continue
        return found

    async def _pool(self, session, owner: UUID, batch_ref: UUID, rows: Sequence[Any],
                    facts: Sequence[MatchFacts | None], guard) -> _Pool:
        keys: list[str] = []
        for item in facts:
            if item is not None:
                keys.extend(neighbor_keys(owner, item))
        keys = list(dict.fromkeys(keys))
        registered: set = set()
        entries: dict[str, list] = {}
        linked_receipts: set[str] = set()
        if await self._has_table(session, Entry.__tablename__):
            # upgrade 前に確定した行は照合の鍵が空なので、候補に出る前に本人の分だけ埋める。
            await ensure_entry_match_keys(session, owner, guard=guard)
            for batch in chunked([row.row_ref for row in rows]):
                result = await session.execute(select(Entry.row_ref).where(
                    Entry.owner_user_id == owner, Entry.row_ref.in_(batch)))
                await run_personal_guard(guard)
                registered.update(result.scalars().all())
            successor = aliased(Entry)
            current = (
                Entry.entry_kind == "record",
                ~exists(select(1).select_from(successor).where(
                    successor.owner_user_id == Entry.owner_user_id,
                    successor.supersedes_entry_id == Entry.id,
                )),
            )
            entry_rows: list = []
            for batch in chunked(keys):
                result = await session.execute(select(Entry).where(
                    Entry.owner_user_id == owner, Entry.match_key.in_(batch), *current))
                await run_personal_guard(guard)
                entry_rows.extend(result.scalars().all())
            for entry in entry_rows:
                record = {"payload": entry.payload}
                entries.setdefault(entry.match_key, []).append((entry.row_ref, record_facts(record)))
                for ref in ((entry.payload or {}).get("meta") or {}).get("receipt_candidate_refs") or ():
                    if isinstance(ref, str):
                        linked_receipts.add(ref)

        pending: list = []
        for batch in chunked(keys):
            result = await session.execute(select(Row).where(
                Row.owner_user_id == owner, Row.batch_id != batch_ref, Row.match_key.in_(batch)))
            await run_personal_guard(guard)
            pending.extend(result.scalars().all())
        decided = await self._decisions(session, owner, [row.id for row in pending], guard)
        excluded_refs = await self._excluded_refs(session, owner, pending, guard)
        pending_refs: set = set()
        if pending and await self._has_table(session, Entry.__tablename__):
            for batch in chunked([row.row_ref for row in pending]):
                result = await session.execute(select(Entry.row_ref).where(
                    Entry.owner_user_id == owner, Entry.row_ref.in_(batch)))
                await run_personal_guard(guard)
                pending_refs.update(result.scalars().all())
        pending_by_key: dict[str, list] = {}
        for row in pending:
            if row.id in decided or row.row_ref in pending_refs or row.row_ref in excluded_refs:
                continue
            payload = row.payload
            if {FLAG_TRANSFER, FLAG_CALC_EXCLUDED} & set(payload.get("flags") or ()):
                continue
            item = _facts_from_proposal(payload.get("proposal") or {}, payload.get("signed_amount"), payload.get("meta") or {})
            if item is not None:
                pending_by_key.setdefault(row.match_key, []).append((row, item))
        return _Pool(
            frozenset(registered), entries, pending_by_key,
            await self._receipt_facts(session, owner, guard, linked_receipts),
        )

    @staticmethod
    def _receipt_hits(pool: _Pool, facts: MatchFacts) -> list[dict[str, Any]]:
        """まだどの明細にも結び付いていないレシート候補のうち、この行と同じ購入に見えるもの。"""

        hits = []
        for candidate_ref, other in pool.receipts:
            scored = score_match(facts, other)
            if scored is not None:
                hits.append(_candidate_out(
                    "receipt", other, scored.score, scored.reasons, receipt_candidate_ref=candidate_ref))
        return hits

    @staticmethod
    def _match(pool: _Pool, owner: UUID, row_ref: UUID, facts: MatchFacts | None) -> dict[str, Any]:
        if row_ref in pool.registered_refs:
            return {"status": STATUS_ALREADY, "candidates": []}
        if facts is None:
            return {"status": STATUS_NEW, "candidates": []}
        candidates: list[dict] = []
        best = 0
        for key in neighbor_keys(owner, facts):
            for other_ref, other in pool.entries.get(key, ()):
                scored = score_match(facts, other)
                if scored is None or other_ref == row_ref:
                    continue
                best = max(best, scored.score)
                candidates.append(_candidate_out("entry", other, scored.score, scored.reasons, row_ref=str(other_ref)))
            for other_row, other in pool.pending_rows.get(key, ()):
                scored = score_match(facts, other)
                if scored is None:
                    continue
                reasons = scored.reasons
                if other_row.row_ref == row_ref:
                    reasons = (*reasons, "same_row_pending")
                else:
                    best = max(best, scored.score)
                candidates.append(_candidate_out(
                    "import_row", other, scored.score, reasons, row_ref=str(other_row.row_ref),
                    batch_ref=str(other_row.batch_id), line_no=other_row.line_no))
        candidates.extend(PersonalFinanceImportService._receipt_hits(pool, facts))
        candidates.sort(key=lambda item: (
            _candidate_group(item), -item["score"], 0 if item["kind"] == "entry" else 1, item["occurred_on"]))
        return {"status": classify(best), "candidates": candidates[:MAX_ROW_CANDIDATES]}

    @staticmethod
    def _row_status(payload: Mapping[str, Any], decision: Any, match_status: str, *, excluded_before: bool) -> str:
        if decision is not None and decision.decision == ROW_REGISTERED:
            return ROW_REGISTERED
        if match_status == STATUS_ALREADY:
            return ROW_ALREADY
        if (decision is not None or excluded_before
                or {FLAG_TRANSFER, FLAG_CALC_EXCLUDED} & set(payload.get("flags") or ())):
            return ROW_EXCLUDED
        if BLOCKING_REASONS & set(payload.get("review_reasons") or ()):
            return ROW_NEEDS_REVIEW
        return match_status

    async def _evaluate(self, session, owner: UUID, batch: Any, guard) -> list[dict[str, Any]]:
        rows, decisions = await self._load_rows(session, owner, batch.id, guard)
        payloads = [row.payload for row in rows]
        facts = [_facts_from_proposal(p.get("proposal") or {}, p.get("signed_amount"), p.get("meta") or {}) for p in payloads]
        pool = await self._pool(session, owner, batch.id, rows, facts, guard)
        excluded_refs = await self._excluded_refs(session, owner, rows, guard)
        evaluated = []
        for row, payload, item in zip(rows, payloads, facts):
            match = self._match(pool, owner, row.row_ref, item)
            decision = decisions.get(row.id)
            if decision is not None and decision.decision == ROW_REGISTERED and item is not None:
                # 登録済みの行には、後からレシートを結び付けられる。結び付けていないレシートだけを返す。
                match = {**match, "candidates": self._receipt_hits(pool, item)[:MAX_ROW_CANDIDATES]}
            flags = list(payload.get("flags") or ())
            status = self._row_status(
                payload, decision, match["status"], excluded_before=row.row_ref in excluded_refs)
            evaluated.append({
                "line_no": row.line_no,
                "row_ref": str(row.row_ref),
                "status": status,
                "selectable": status not in {ROW_REGISTERED, ROW_ALREADY} and FLAG_TRANSFER not in flags,
                "proposal": dict(payload.get("proposal") or {}),
                "signed_amount": payload.get("signed_amount"),
                "flags": flags,
                "review_reasons": list(payload.get("review_reasons") or ()),
                "match": match,
                "decision": None if decision is None else decision.decision,
                "source": {"locator": dict(payload.get("locator") or {})},
            })
        return evaluated

    @staticmethod
    def _counts(evaluated: Sequence[Mapping[str, Any]]) -> dict[str, int]:
        counts = {status: 0 for status in ROW_STATUSES}
        for item in evaluated:
            counts[item["status"]] += 1
        return counts

    @staticmethod
    def _header(batch: Any, *, replayed: bool, counts: Mapping[str, int]) -> dict[str, Any]:
        payload = batch.payload
        return {
            "batch_ref": str(batch.id), "provider": batch.provider,
            "file_name": payload.get("file_name") or "", "source_sha256": batch.source_sha256,
            "encoding": batch.encoding, "row_count": batch.row_count, "counts": dict(counts),
            "needs_mapping": False, "headers": list(payload.get("headers") or ()),
            "column_map": dict(payload.get("column_map") or {}), "missing_fields": [],
            "replayed": replayed, "created_at": batch.created_at,
        }

    async def _batch_view(self, actor: FinanceActor, batch_ref: UUID, *, replayed: bool, guard) -> dict[str, Any]:
        session = await self._open()
        try:
            batch = await self._load_batch(session, actor.owner_user_id, batch_ref, guard)
            evaluated = await self._evaluate(session, actor.owner_user_id, batch, guard)
            return self._header(batch, replayed=replayed, counts=self._counts(evaluated))
        finally:
            await session.close()

    # --- 読み取り ---------------------------------------------------------

    async def _evaluated(self, actor: FinanceActor, batch_ref: UUID, guard) -> list[dict[str, Any]]:
        session = await self._open()
        try:
            batch = await self._load_batch(session, actor.owner_user_id, batch_ref, guard)
            return await self._evaluate(session, actor.owner_user_id, batch, guard)
        finally:
            await session.close()

    async def get_batch(self, actor: FinanceActor, *, batch_ref: UUID, guard=None) -> dict[str, Any]:
        actor = require_owner_actor(actor)
        return await self._batch_view(actor, batch_ref, replayed=False, guard=guard)

    async def list_batches(self, actor: FinanceActor, *, limit: int = 50, guard=None) -> list[dict[str, Any]]:
        actor = require_owner_actor(actor)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise FinanceInputError("import_limit_invalid")
        owner = actor.owner_user_id
        session = await self._open()
        try:
            if not await self._has_table(session, Batch.__tablename__):
                return []
            batches = list((await session.execute(select(Batch).where(Batch.owner_user_id == owner).order_by(
                Batch.created_at.desc(), Batch.id.desc()).limit(limit))).scalars().all())
            await run_personal_guard(guard)
            summaries = []
            for batch in batches:
                row_ids = list((await session.execute(select(Row.id).where(
                    Row.owner_user_id == owner, Row.batch_id == batch.id))).scalars().all())
                await run_personal_guard(guard)
                decisions = await self._decisions(session, owner, row_ids, guard)
                registered = sum(1 for item in decisions.values() if item.decision == ROW_REGISTERED)
                summaries.append({
                    "batch_ref": str(batch.id), "provider": batch.provider,
                    "file_name": batch.payload.get("file_name") or "", "source_sha256": batch.source_sha256,
                    "row_count": batch.row_count, "registered_count": registered,
                    "excluded_count": len(decisions) - registered, "created_at": batch.created_at,
                })
            return summaries
        finally:
            await session.close()

    async def list_rows(
        self, actor: FinanceActor, *, batch_ref: UUID, status: str | None = None,
        limit: int = 200, offset: int = 0, guard=None,
    ) -> dict[str, Any]:
        actor = require_owner_actor(actor)
        if status is not None and status not in ROW_STATUSES:
            raise FinanceInputError("import_status_invalid")
        if type(limit) is not int or not 1 <= limit <= MAX_ROW_PAGE or type(offset) is not int or offset < 0:
            raise FinanceInputError("import_page_invalid")
        evaluated = await self._evaluated(actor, batch_ref, guard)
        selected = [item for item in evaluated if status is None or item["status"] == status]
        return {
            "rows": selected[offset:offset + limit], "total": len(selected),
            "counts": self._counts(evaluated),
        }

    async def row_matches(self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, guard=None) -> dict[str, Any]:
        """1行の照合結果。台帳・レシート候補・別 batch の行のどれと重なるかを点数つきで返す。"""

        actor = require_owner_actor(actor)
        for item in await self._evaluated(actor, batch_ref, guard):
            if item["line_no"] == line_no:
                return {"batch_ref": str(batch_ref), **item}
        raise FinanceNotFound("import_row_not_found")

    async def review_plan(self, actor: FinanceActor, *, batch_ref: UUID, guard=None) -> dict[str, Any]:
        """確認待ちの行の整理。台帳は変えない（登録は本人の確認操作だけ）。"""

        actor = require_owner_actor(actor)
        evaluated = await self._evaluated(actor, batch_ref, guard)
        lines = {status: [item["line_no"] for item in evaluated if item["status"] == status]
                 for status in ROW_STATUSES}
        return {
            "batch_ref": str(batch_ref),
            "ready_to_review": lines[STATUS_NEW][:MAX_SELECTIONS],
            "needs_duplicate_review": (lines[STATUS_LIKELY] + lines[STATUS_POSSIBLE])[:MAX_SELECTIONS],
            "needs_correction": lines[ROW_NEEDS_REVIEW][:MAX_SELECTIONS],
            "excluded": lines[ROW_EXCLUDED][:MAX_SELECTIONS],
            "counts": self._counts(evaluated),
            "effective_ledger_change": False,
            "requires_owner_confirmation": True,
        }

    # --- 出典 -------------------------------------------------------------

    @staticmethod
    def _slice_source(batch: Any, locator: Mapping[str, Any], expected_sha256: str) -> str:
        """保存した bytes の SHA-256 を再計算し、期待値と一致したときだけ元の行を返す。"""

        if locator.get("kind") != "csv_line":
            raise FinanceNotFound("source_text_unavailable")
        content = base64.b64decode(batch.payload.get("content_base64") or "")
        if hashlib.sha256(content).hexdigest() != expected_sha256 or batch.source_sha256 != expected_sha256:
            raise FinanceStateConflict("source_hash_mismatch")
        start, end = locator["byte_start"], locator["byte_end"]
        if not 0 <= start < end <= len(content):
            raise FinanceStateConflict("source_hash_mismatch")
        try:
            return content[start:end].decode(codec_of(batch.encoding))
        except UnicodeDecodeError:
            raise FinanceStateConflict("source_hash_mismatch") from None

    async def source_text(self, actor: FinanceActor, *, source: FinanceSource, guard=None) -> str:
        """確定行の出典が指す元の CSV の行。"""

        actor = require_owner_actor(actor)
        locator = source.locator or {}
        if locator.get("kind") != "csv_line":
            raise FinanceNotFound("source_text_unavailable")
        session = await self._open()
        try:
            batch = await self._load_batch(session, actor.owner_user_id, source.source_ref, guard)
        finally:
            await session.close()
        return self._slice_source(batch, locator, source.source_sha256)

    async def row_source_text(self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, guard=None) -> str:
        """未登録の行を含む、取込行の元の CSV の行。"""

        actor = require_owner_actor(actor)
        owner = actor.owner_user_id
        session = await self._open()
        try:
            batch = await self._load_batch(session, owner, batch_ref, guard)
            row = (await session.execute(select(Row).where(
                Row.owner_user_id == owner, Row.batch_id == batch.id, Row.line_no == line_no,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
        finally:
            await session.close()
        if row is None:
            raise FinanceNotFound("import_row_not_found")
        return self._slice_source(batch, row.payload.get("locator") or {}, batch.source_sha256)

    # --- 確認と登録 -------------------------------------------------------

    @staticmethod
    def _parse_selections(selections: Any) -> list[tuple[int, dict, bool]]:
        if not isinstance(selections, Sequence) or isinstance(selections, (str, bytes)):
            raise FinanceInputError("import_selection_invalid")
        if not 1 <= len(selections) <= MAX_SELECTIONS:
            raise FinanceInputError("import_selection_invalid")
        parsed = []
        for item in selections:
            if not isinstance(item, Mapping):
                raise FinanceInputError("import_selection_invalid")
            line_no, row = item.get("line_no"), item.get("row")
            duplicate_confirmed = item.get("duplicate_confirmed", False)
            if (type(line_no) is not int or line_no < 1 or not isinstance(row, Mapping)
                    or set(row) - _SELECTION_FIELDS or type(duplicate_confirmed) is not bool):
                raise FinanceInputError("import_selection_invalid")
            parsed.append((line_no, dict(row), duplicate_confirmed))
        if len({line for line, _, _ in parsed}) != len(parsed):
            raise FinanceInputError("import_selection_duplicated")
        return sorted(parsed, key=lambda value: value[0])

    async def _prepare(self, session, owner: UUID, batch: Any, selections, guard) -> tuple[list[dict], str]:
        rows, decisions = await self._load_rows(session, owner, batch.id, guard)
        by_line = {row.line_no: row for row in rows}
        prepared: list[dict] = []
        facts: list[MatchFacts] = []
        for line_no, values, duplicate_confirmed in selections:
            row = by_line.get(line_no)
            if row is None:
                raise FinanceNotFound("import_row_not_found")
            payload = row.payload
            decision = decisions.get(row.id)
            if decision is not None and decision.decision == ROW_REGISTERED:
                raise FinanceStateConflict("import_row_already_registered")
            if FLAG_TRANSFER in (payload.get("flags") or ()):
                raise FinanceInputError("import_row_transfer_not_registrable")
            try:
                entry_row = FinanceRow.from_mapping({**values, "row_ref": row.row_ref})
            except FinanceContractError:
                raise FinanceInputError("import_row_values_invalid") from None
            if entry_row.amount_minor <= 0:
                raise FinanceInputError("import_row_values_invalid")
            meta = {key: value for key, value in (payload.get("meta") or {}).items() if value}
            item = _facts_from_row(entry_row, meta)
            facts.append(item)
            prepared.append({"row": row, "payload": payload, "entry_row": entry_row, "meta": meta,
                             "facts": item, "duplicate_confirmed": duplicate_confirmed})
        pool = await self._pool(session, owner, batch.id, [item["row"] for item in prepared], facts, guard)
        for item in prepared:
            match = self._match(pool, owner, item["row"].row_ref, item["facts"])
            if match["status"] == STATUS_ALREADY:
                raise FinanceStateConflict("import_row_already_registered")
            required = match["status"] in {STATUS_LIKELY, STATUS_POSSIBLE}
            reasons: Sequence[str] = match["candidates"][0]["reasons"] if required else ()
            source = FinanceSource.from_mapping({
                "source_ref": batch.id, "source_sha256": batch.source_sha256,
                "mime_type": STATEMENT_MIME, "byte_size": batch.byte_size,
                "locator": item["payload"]["locator"], "match_reasons": list(reasons),
            })
            item.update(
                match=match, duplicate_required=required, source=source,
                confirmed_digest=compute_confirmed_digest(
                    owner_user_id=owner, row=item["entry_row"], source=source),
            )
        confirmation = sha256_json({
            "operation": "import_register",
            "actor_owner_user_id": str(owner), "batch_ref": str(batch.id),
            "rows": [{"line_no": item["row"].line_no, "confirmed_digest": item["confirmed_digest"],
                      "duplicate_confirmed": item["duplicate_confirmed"]} for item in prepared],
        })
        return prepared, confirmation

    async def preview_register(
        self, actor: FinanceActor, *, batch_ref: UUID, selections: Sequence[Mapping[str, Any]], guard=None,
    ) -> dict[str, Any]:
        """登録内容の確認値。台帳は変えない。重複の疑いがある行は ``duplicate_required``。"""

        actor = require_owner_actor(actor)
        parsed = self._parse_selections(selections)
        session = await self._open()
        try:
            batch = await self._load_batch(session, actor.owner_user_id, batch_ref, guard)
            prepared, confirmation = await self._prepare(session, actor.owner_user_id, batch, parsed, guard)
        finally:
            await session.close()
        return {
            "batch_ref": str(batch_ref),
            "rows": [{
                "line_no": item["row"].line_no, "row": item["entry_row"].to_canonical(),
                "confirmed_digest": item["confirmed_digest"],
                "duplicate_required": item["duplicate_required"],
                "duplicate_confirmed": item["duplicate_confirmed"], "match": item["match"],
            } for item in prepared],
            "confirmation_digest": confirmation,
        }

    async def _replayed_registration(self, session, owner: UUID, key: str, lines: Sequence[int],
                                     confirmation_digest: str, guard) -> list[dict] | None:
        keys = {f"r:{key}:{line}": line for line in lines}
        found: list = []
        for batch in chunked(keys):
            result = await session.execute(select(Decision, Entry.row_ref).join(
                Entry, (Entry.owner_user_id == Decision.owner_user_id) & (Entry.id == Decision.entry_id)
            ).where(Decision.owner_user_id == owner, Decision.idempotency_key.in_(batch)))
            await run_personal_guard(guard)
            found.extend(result.all())
        if not found:
            return None
        if len(found) != len(keys) or any(item.request_digest != confirmation_digest for item, _ in found):
            raise FinanceStateConflict("idempotency_key_reused")
        return sorted(
            ({"line_no": keys[item.idempotency_key], "row_ref": str(ref), "replayed": True} for item, ref in found),
            key=lambda value: value["line_no"],
        )

    async def register(
        self, actor: FinanceActor, *, batch_ref: UUID, selections: Sequence[Mapping[str, Any]],
        confirmation_digest: str, owner_confirmed: bool, idempotency_key: str, guard=None,
    ) -> dict[str, Any]:
        """本人が確認した行を1つのトランザクションで台帳へ追記する。

        確認値（``preview_register``）と一致しない、重複の疑いを本人が確認していない、
        登録済みの行を含む、のいずれかなら何も書かない。同じ冪等キーの再送は同じ結果。
        """

        actor = require_owner_actor(actor)
        if owner_confirmed is not True:
            raise FinanceContractError("owner_confirmed must be exactly True")
        owner = actor.owner_user_id
        key = _parse_idempotency_key(idempotency_key)
        parsed = self._parse_selections(selections)
        session = await self._open()
        try:
            batch = await self._load_batch(session, owner, batch_ref, guard)
            replayed = await self._replayed_registration(
                session, owner, key, [line for line, _, _ in parsed], confirmation_digest, guard)
            if replayed is not None:
                return {"batch_ref": str(batch_ref), "results": replayed, "replayed": True}
            prepared, expected = await self._prepare(session, owner, batch, parsed, guard)
            if confirmation_digest != expected:
                raise FinanceStateConflict("confirmation_digest_mismatch")
            if any(item["duplicate_required"] and not item["duplicate_confirmed"] for item in prepared):
                raise FinanceStateConflict("duplicate_confirmation_required")
            results = []
            try:
                for item in prepared:
                    line_no = item["row"].line_no
                    entry = new_entry_model(
                        owner_user_id=owner, row=item["entry_row"], content_digest=item["confirmed_digest"],
                        idempotency_key=f"import:{batch.id}:{line_no}",
                        payload=entry_payload(item["entry_row"], item["source"], meta=item["meta"]),
                        origin_kind=ORIGIN_STATEMENT,
                    )
                    session.add(entry)
                    await session.flush()
                    decision = Decision(
                        id=uuid4(), owner_user_id=owner, row_id=item["row"].id, decision=ROW_REGISTERED,
                        entry_id=entry.id, idempotency_key=f"r:{key}:{line_no}",
                        request_digest=confirmation_digest, confirmed_by_kind=ACTOR_USER_ACTION,
                    )
                    decision.payload = {}
                    session.add(decision)
                    results.append({"line_no": line_no, "row_ref": str(item["entry_row"].row_ref), "replayed": False})
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise FinanceStateConflict("import_registration_conflict") from None
        finally:
            await session.close()
        return {"batch_ref": str(batch_ref), "results": results, "replayed": False}

    async def exclude(
        self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, reason: str,
        idempotency_key: str, guard=None,
    ) -> dict[str, Any]:
        """本人が行を台帳に入れないと決める。理由を残し、同じ行を含む別ファイルでも戻らない。"""

        actor = require_owner_actor(actor)
        owner = actor.owner_user_id
        key = f"x:{_parse_idempotency_key(idempotency_key)}"
        note = parse_decision_reason(reason)
        session = await self._open()
        try:
            await self._load_batch(session, owner, batch_ref, guard)
            row = (await session.execute(select(Row).where(
                Row.owner_user_id == owner, Row.batch_id == batch_ref, Row.line_no == line_no,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
            if row is None:
                raise FinanceNotFound("import_row_not_found")
            digest = sha256_json({"row_id": str(row.id), "reason": note})
            existing = (await session.execute(select(Decision).where(
                Decision.owner_user_id == owner, Decision.idempotency_key == key))).scalar_one_or_none()
            await run_personal_guard(guard)
            if existing is not None:
                if existing.request_digest != digest:
                    raise FinanceStateConflict("idempotency_key_reused")
                return {"batch_ref": str(batch_ref), "line_no": line_no, "decision": ROW_EXCLUDED, "replayed": True}
            decisions = await self._decisions(session, owner, [row.id], guard)
            if row.id in decisions and decisions[row.id].decision == ROW_REGISTERED:
                raise FinanceStateConflict("import_row_already_registered")
            decision = Decision(
                id=uuid4(), owner_user_id=owner, row_id=row.id, decision=ROW_EXCLUDED, entry_id=None,
                idempotency_key=key, request_digest=digest, confirmed_by_kind=ACTOR_USER_ACTION,
            )
            decision.payload = {"reason": note}
            session.add(decision)
            try:
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise FinanceStateConflict("import_registration_conflict") from None
        finally:
            await session.close()
        return {"batch_ref": str(batch_ref), "line_no": line_no, "decision": ROW_EXCLUDED, "replayed": False}

    # --- 明細とレシートの出典 -------------------------------------------------

    async def _current_entry(self, session, owner: UUID, entry_id: UUID, guard):
        """訂正で引き継がれた先まで進んだ、いま有効な行。"""

        current = (await session.execute(select(Entry).where(
            Entry.owner_user_id == owner, Entry.id == entry_id,
        ))).scalar_one_or_none()
        await run_personal_guard(guard)
        seen = set()
        while current is not None and current.id not in seen:
            seen.add(current.id)
            successor = (await session.execute(select(Entry).where(
                Entry.owner_user_id == owner, Entry.supersedes_entry_id == current.id,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
            if successor is None:
                return current
            current = successor
        raise FinanceStateConflict("entry_correction_cycle")

    async def _linked_receipt_refs(self, session, owner: UUID, guard) -> set[str]:
        """いま有効な行が既に出典へ足しているレシート候補。走査しきれないときは拒否する。"""

        if not await self._has_table(session, Entry.__tablename__):
            return set()
        successor = aliased(Entry)
        current = (
            Entry.entry_kind == "record",
            ~exists(select(1).select_from(successor).where(
                successor.owner_user_id == Entry.owner_user_id,
                successor.supersedes_entry_id == Entry.id,
            )),
        )
        rows = list((await session.execute(select(Entry).where(
            Entry.owner_user_id == owner, *current,
        ).limit(MAX_LINK_SCAN + 1))).scalars().all())
        await run_personal_guard(guard)
        if len(rows) > MAX_LINK_SCAN:
            raise FinanceStateConflict("receipt_link_scan_incomplete")
        found: set[str] = set()
        for entry in rows:
            for ref in ((entry.payload or {}).get("meta") or {}).get("receipt_candidate_refs") or ():
                if isinstance(ref, str):
                    found.add(ref)
        return found

    @staticmethod
    def _receipt_evidence_source(candidate: Any) -> FinanceSource:
        """レシート候補が指す画像の出典。画像の SHA-256 と大きさだけで、画像そのものは持たない。"""

        evidence = ((candidate.payload or {}).get("evidence") or {})
        try:
            return FinanceSource.from_mapping({
                "source_ref": evidence["source_ref"],
                "source_sha256": evidence["source_sha256"],
                "mime_type": evidence["mime_type"],
                "byte_size": evidence["byte_size"],
            })
        except (KeyError, FinanceContractError):
            raise FinanceInputError("receipt_evidence_invalid") from None

    async def _registered_line(self, session, owner: UUID, batch, line_no: int, guard) -> tuple[Any, Any]:
        """取込行と、本人が登録した判断。未登録の行は拒否する。"""

        row = (await session.execute(select(Row).where(
            Row.owner_user_id == owner, Row.batch_id == batch.id, Row.line_no == line_no,
        ))).scalar_one_or_none()
        await run_personal_guard(guard)
        if row is None:
            raise FinanceNotFound("import_row_not_found")
        decisions = await self._decisions(session, owner, [row.id], guard)
        decision = decisions.get(row.id)
        if decision is None or decision.decision != ROW_REGISTERED or decision.entry_id is None:
            raise FinanceStateConflict("import_row_not_registered")
        return row, decision

    async def _receipt_candidate(self, session, owner: UUID, receipt_candidate_ref: UUID, guard) -> Any:
        from ..memory.models.personal_finance_receipt import PersonalFinanceReceiptCandidate as ReceiptCandidate

        if not isinstance(receipt_candidate_ref, UUID):
            raise FinanceInputError("receipt_candidate_ref_invalid")
        candidate = (await session.execute(select(ReceiptCandidate).where(
            ReceiptCandidate.owner_user_id == owner, ReceiptCandidate.id == receipt_candidate_ref,
        ))).scalar_one_or_none()
        await run_personal_guard(guard)
        if candidate is None:
            raise FinanceNotFound("receipt_candidate_not_found")
        return candidate

    async def _prepare_receipt_link(self, session, owner: UUID, batch, line_no: int, receipt_candidate_ref: UUID, guard):
        """登録済み明細へレシートを足す内容。台帳はまだ変えない。"""

        if not isinstance(receipt_candidate_ref, UUID):
            raise FinanceInputError("receipt_candidate_ref_invalid")
        row, decision = await self._registered_line(session, owner, batch, line_no, guard)
        candidate = await self._receipt_candidate(session, owner, receipt_candidate_ref, guard)
        additional = self._receipt_evidence_source(candidate)
        fields = ((candidate.payload or {}).get("proposal") or {}).get("fields") or {}
        try:
            receipt_facts = MatchFacts(
                occurred_on=date.fromisoformat(fields["occurred_on"]["value"]), kind="expense",
                amount_minor=fields["amount_minor"]["value"], currency=fields["currency"]["value"],
            )
        except (KeyError, TypeError, ValueError):
            raise FinanceInputError("receipt_evidence_invalid") from None
        payload = row.payload or {}
        statement_facts = _facts_from_proposal(
            payload.get("proposal") or {}, payload.get("signed_amount"), payload.get("meta") or {},
        )
        scored = None if statement_facts is None else score_match(statement_facts, receipt_facts)
        if scored is None:
            raise FinanceStateConflict("receipt_not_matched")
        current = await self._current_entry(session, owner, decision.entry_id, guard)
        if current is None:
            raise FinanceNotFound("entry_not_found")
        if str(candidate.id) in await self._linked_receipt_refs(session, owner, guard):
            raise FinanceStateConflict("receipt_already_linked")
        current_payload = current.payload or {}
        primary_raw = current_payload.get("source")
        if not isinstance(primary_raw, Mapping):
            raise FinanceStateConflict("entry_source_missing")
        try:
            primary = FinanceSource.from_mapping(primary_raw)
            carried = [FinanceSource.from_mapping(item) for item in current_payload.get("additional_sources") or ()]
        except FinanceContractError:
            raise FinanceStateConflict("entry_source_missing") from None
        if any(item.source_ref == additional.source_ref and item.source_sha256 == additional.source_sha256
               for item in (primary, *carried)):
            raise FinanceStateConflict("receipt_already_linked")
        additional = FinanceSource.from_mapping({**additional.to_canonical(), "match_reasons": list(scored.reasons)})
        successor_ref = statement_row_ref(
            owner, batch.provider, None, f"receipt-link|{current.id}|{candidate.id}|{additional.source_sha256}",
        )
        try:
            successor_row = FinanceRow.from_mapping({**current_payload["row"], "row_ref": successor_ref})
        except (KeyError, FinanceContractError):
            raise FinanceStateConflict("entry_source_missing") from None
        meta = dict(current_payload.get("meta") or {})
        refs = [item for item in meta.get("receipt_candidate_refs") or [] if isinstance(item, str)]
        refs.append(str(candidate.id))
        meta["receipt_candidate_refs"] = refs
        sources = (*carried, additional)
        digest = compute_confirmed_digest(
            owner_user_id=owner, row=successor_row, source=primary, additional_sources=sources,
        )
        return {
            "row": row, "current": current, "successor_row": successor_row, "primary": primary,
            "sources": sources, "meta": meta, "digest": digest, "candidate": candidate,
            "origin_kind": current.origin_kind,
        }

    async def preview_receipt_link(
        self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, receipt_candidate_ref: UUID, guard=None,
    ) -> dict[str, Any]:
        """レシートを明細の追加出典にする確認値。金額も元の出典も台帳も変えない。"""

        actor = require_owner_actor(actor)
        if type(line_no) is not int or line_no < 1:
            raise FinanceInputError("import_row_not_found")
        session = await self._open()
        try:
            batch = await self._load_batch(session, actor.owner_user_id, batch_ref, guard)
            prepared = await self._prepare_receipt_link(
                session, actor.owner_user_id, batch, line_no, receipt_candidate_ref, guard)
        finally:
            await session.close()
        return {
            "batch_ref": str(batch_ref), "line_no": line_no,
            "row_ref": str(prepared["successor_row"].row_ref),
            "supersedes_row_ref": str(prepared["current"].row_ref),
            "row": prepared["successor_row"].to_canonical(),
            "source": prepared["primary"].to_canonical(),
            "additional_sources": [item.to_canonical() for item in prepared["sources"]],
            "confirmed_digest": prepared["digest"],
            "effective_amount_change": False,
        }

    async def link_receipt(
        self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, receipt_candidate_ref: UUID,
        confirmation_digest: str, owner_confirmed: bool, idempotency_key: str, guard=None,
    ) -> dict[str, Any]:
        """本人が確認したレシートを、登録済み明細の追加出典として追記する。

        元の確定行は残し、同じ金額の新しい行がそれを引き継ぐ。二重の収支にはしない。
        """

        actor = require_owner_actor(actor)
        if owner_confirmed is not True:
            raise FinanceContractError("owner_confirmed must be exactly True")
        if type(line_no) is not int or line_no < 1:
            raise FinanceInputError("import_row_not_found")
        owner = actor.owner_user_id
        key = _parse_idempotency_key(idempotency_key)
        stored_key = "l:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        session = await self._open()
        try:
            batch = await self._load_batch(session, owner, batch_ref, guard)
            existing = (await session.execute(select(Entry).where(
                Entry.owner_user_id == owner, Entry.idempotency_key == stored_key,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
            if existing is not None:
                if existing.content_digest != confirmation_digest:
                    raise FinanceStateConflict("idempotency_key_reused")
                return {
                    "batch_ref": str(batch_ref), "line_no": line_no,
                    "row_ref": str(existing.row_ref), "replayed": True,
                }
            prepared = await self._prepare_receipt_link(
                session, owner, batch, line_no, receipt_candidate_ref, guard)
            if confirmation_digest != prepared["digest"]:
                raise FinanceStateConflict("confirmation_digest_mismatch")
            entry = new_entry_model(
                owner_user_id=owner, row=prepared["successor_row"], content_digest=prepared["digest"],
                idempotency_key=stored_key,
                payload=entry_payload(
                    prepared["successor_row"], prepared["primary"],
                    meta=prepared["meta"], additional_sources=prepared["sources"],
                ),
                origin_kind=prepared["origin_kind"], supersedes_entry_id=prepared["current"].id,
            )
            session.add(entry)
            try:
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise FinanceStateConflict("import_registration_conflict") from None
        finally:
            await session.close()
        return {
            "batch_ref": str(batch_ref), "line_no": line_no,
            "row_ref": str(prepared["successor_row"].row_ref), "replayed": False,
        }

    async def _prepare_receipt_unlink(self, session, owner: UUID, batch, line_no: int, receipt_candidate_ref: UUID, guard):
        """結び付けたレシートを追加出典から外す内容。台帳はまだ変えない。

        外した後の行は新しく追記し、結び付けた行も、その出典も消さない（出典の履歴は残る）。
        """

        row, decision = await self._registered_line(session, owner, batch, line_no, guard)
        candidate = await self._receipt_candidate(session, owner, receipt_candidate_ref, guard)
        removed = self._receipt_evidence_source(candidate)
        current = await self._current_entry(session, owner, decision.entry_id, guard)
        if current is None:
            raise FinanceNotFound("entry_not_found")
        current_payload = current.payload or {}
        meta = dict(current_payload.get("meta") or {})
        refs = [item for item in meta.get("receipt_candidate_refs") or [] if isinstance(item, str)]
        if str(candidate.id) not in refs:
            raise FinanceStateConflict("receipt_not_linked")
        primary_raw = current_payload.get("source")
        if not isinstance(primary_raw, Mapping):
            raise FinanceStateConflict("entry_source_missing")
        try:
            primary = FinanceSource.from_mapping(primary_raw)
            carried = [FinanceSource.from_mapping(item) for item in current_payload.get("additional_sources") or ()]
        except FinanceContractError:
            raise FinanceStateConflict("entry_source_missing") from None
        remaining = [item for item in carried
                     if not (item.source_ref == removed.source_ref and item.source_sha256 == removed.source_sha256)]
        if len(remaining) == len(carried):
            raise FinanceStateConflict("receipt_not_linked")
        successor_ref = statement_row_ref(
            owner, batch.provider, None, f"receipt-unlink|{current.id}|{candidate.id}|{removed.source_sha256}",
        )
        try:
            successor_row = FinanceRow.from_mapping({**current_payload["row"], "row_ref": successor_ref})
        except (KeyError, FinanceContractError):
            raise FinanceStateConflict("entry_source_missing") from None
        remaining_refs = [item for item in refs if item != str(candidate.id)]
        if remaining_refs:
            meta["receipt_candidate_refs"] = remaining_refs
        else:
            meta.pop("receipt_candidate_refs", None)
        digest = compute_confirmed_digest(
            owner_user_id=owner, row=successor_row, source=primary, additional_sources=remaining,
        )
        return {
            "row": row, "current": current, "successor_row": successor_row, "primary": primary,
            "sources": tuple(remaining), "meta": meta, "digest": digest, "candidate": candidate,
            "origin_kind": current.origin_kind,
        }

    async def preview_receipt_unlink(
        self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, receipt_candidate_ref: UUID, guard=None,
    ) -> dict[str, Any]:
        """レシートを明細の追加出典から外す確認値。金額も元の出典も台帳も変えない。"""

        actor = require_owner_actor(actor)
        if type(line_no) is not int or line_no < 1:
            raise FinanceInputError("import_row_not_found")
        session = await self._open()
        try:
            batch = await self._load_batch(session, actor.owner_user_id, batch_ref, guard)
            prepared = await self._prepare_receipt_unlink(
                session, actor.owner_user_id, batch, line_no, receipt_candidate_ref, guard)
        finally:
            await session.close()
        return {
            "batch_ref": str(batch_ref), "line_no": line_no,
            "row_ref": str(prepared["successor_row"].row_ref),
            "supersedes_row_ref": str(prepared["current"].row_ref),
            "row": prepared["successor_row"].to_canonical(),
            "source": prepared["primary"].to_canonical(),
            "additional_sources": [item.to_canonical() for item in prepared["sources"]],
            "confirmed_digest": prepared["digest"],
            "effective_amount_change": False,
        }

    async def unlink_receipt(
        self, actor: FinanceActor, *, batch_ref: UUID, line_no: int, receipt_candidate_ref: UUID,
        confirmation_digest: str, owner_confirmed: bool, idempotency_key: str, guard=None,
    ) -> dict[str, Any]:
        """本人が確認して、結び付けたレシートを追加出典から外す。

        外した内容の新しい行を追記する。結び付けた行とレシートの出典は履歴に残り、
        レシート候補は再び照合の相手になる。
        """

        actor = require_owner_actor(actor)
        if owner_confirmed is not True:
            raise FinanceContractError("owner_confirmed must be exactly True")
        if type(line_no) is not int or line_no < 1:
            raise FinanceInputError("import_row_not_found")
        owner = actor.owner_user_id
        key = _parse_idempotency_key(idempotency_key)
        stored_key = "u:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        session = await self._open()
        try:
            batch = await self._load_batch(session, owner, batch_ref, guard)
            existing = (await session.execute(select(Entry).where(
                Entry.owner_user_id == owner, Entry.idempotency_key == stored_key,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
            if existing is not None:
                if existing.content_digest != confirmation_digest:
                    raise FinanceStateConflict("idempotency_key_reused")
                return {
                    "batch_ref": str(batch_ref), "line_no": line_no,
                    "row_ref": str(existing.row_ref), "replayed": True,
                }
            prepared = await self._prepare_receipt_unlink(
                session, owner, batch, line_no, receipt_candidate_ref, guard)
            if confirmation_digest != prepared["digest"]:
                raise FinanceStateConflict("confirmation_digest_mismatch")
            entry = new_entry_model(
                owner_user_id=owner, row=prepared["successor_row"], content_digest=prepared["digest"],
                idempotency_key=stored_key,
                payload=entry_payload(
                    prepared["successor_row"], prepared["primary"],
                    meta=prepared["meta"], additional_sources=prepared["sources"],
                ),
                origin_kind=prepared["origin_kind"], supersedes_entry_id=prepared["current"].id,
            )
            session.add(entry)
            try:
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise FinanceStateConflict("import_registration_conflict") from None
        finally:
            await session.close()
        return {
            "batch_ref": str(batch_ref), "line_no": line_no,
            "row_ref": str(prepared["successor_row"].row_ref), "replayed": False,
        }

    # --- 確定行の訂正 -----------------------------------------------------------

    async def _prepare_correction(self, session, owner: UUID, row_ref: UUID, values: Any, guard):
        """確定行の金額・日付・分類などを直した内容。元の行は残し、台帳はまだ変えない。"""

        if not isinstance(row_ref, UUID):
            raise FinanceInputError("entry_row_ref_invalid")
        if not isinstance(values, Mapping) or not values or set(values) - _SELECTION_FIELDS:
            raise FinanceInputError("correction_values_invalid")
        if not await self._has_table(session, Entry.__tablename__):
            raise FinanceNotFound("entry_not_found")
        entry = (await session.execute(select(Entry).where(
            Entry.owner_user_id == owner, Entry.row_ref == row_ref,
        ))).scalar_one_or_none()
        await run_personal_guard(guard)
        if entry is None or entry.entry_kind != "record":
            raise FinanceNotFound("entry_not_found")
        current = await self._current_entry(session, owner, entry.id, guard)
        if current is None or current.id != entry.id:
            # 画面が古い。訂正済みの行を、更に古い値で上書きしない。
            raise FinanceStateConflict("entry_superseded")
        payload = current.payload or {}
        try:
            old_row = FinanceRow.from_mapping(payload["row"])
        except (KeyError, FinanceContractError):
            raise FinanceStateConflict("entry_source_missing") from None
        previous = old_row.to_canonical()
        previous.pop("row_ref")
        # 項目を省いた分は元の値のまま。値を空にしたい項目は null で送る。
        merged = {name: previous.get(name) for name in _SELECTION_FIELDS}
        merged.update(values)
        try:
            probe = FinanceRow.from_mapping({**merged, "row_ref": old_row.row_ref})
        except FinanceContractError:
            raise FinanceInputError("correction_values_invalid") from None
        if probe.amount_minor <= 0:
            raise FinanceInputError("correction_values_invalid")
        updated = probe.to_canonical()
        updated.pop("row_ref")
        if updated == previous:
            raise FinanceInputError("correction_no_change")
        changed = sorted(name for name in _SELECTION_FIELDS if updated.get(name) != previous.get(name))
        successor_ref = statement_row_ref(
            owner, "correction", None, f"correction|{current.id}|{sha256_json(updated)}",
        )
        successor_row = FinanceRow.from_mapping({**merged, "row_ref": successor_ref})
        primary_raw = payload.get("source")
        try:
            primary = None if primary_raw is None else FinanceSource.from_mapping(primary_raw)
            carried = [FinanceSource.from_mapping(item) for item in payload.get("additional_sources") or ()]
        except FinanceContractError:
            raise FinanceStateConflict("entry_source_missing") from None
        digest = compute_confirmed_digest(
            owner_user_id=owner, row=successor_row, source=primary, additional_sources=carried,
        )
        return {
            "current": current, "successor_row": successor_row, "primary": primary, "sources": tuple(carried),
            "meta": dict(payload.get("meta") or {}), "digest": digest, "changed": changed,
            "origin_kind": current.origin_kind,
        }

    @staticmethod
    def _correction_view(prepared: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "row_ref": str(prepared["successor_row"].row_ref),
            "supersedes_row_ref": str(prepared["current"].row_ref),
            "row": prepared["successor_row"].to_canonical(),
            "source": None if prepared["primary"] is None else prepared["primary"].to_canonical(),
            "additional_sources": [item.to_canonical() for item in prepared["sources"]],
            "changed_fields": list(prepared["changed"]),
            "confirmed_digest": prepared["digest"],
        }

    async def preview_correction(
        self, actor: FinanceActor, *, row_ref: UUID, values: Mapping[str, Any], guard=None,
    ) -> dict[str, Any]:
        """確定行を直したあとの内容と確認値。台帳は変えない。"""

        actor = require_owner_actor(actor)
        session = await self._open()
        try:
            prepared = await self._prepare_correction(session, actor.owner_user_id, row_ref, values, guard)
        finally:
            await session.close()
        return self._correction_view(prepared)

    async def correct_entry(
        self, actor: FinanceActor, *, row_ref: UUID, values: Mapping[str, Any], confirmed_digest: str,
        owner_confirmed: bool, idempotency_key: str, guard=None,
    ) -> dict[str, Any]:
        """本人が確認した訂正を、前の行を指す新しい行として追記する。

        元の行・元の出典・追加した出典は残り、一覧と集計は新しい行だけを数える。
        同じ冪等キー・同じ確認値の再送は、何も増やさず同じ結果を返す。
        """

        actor = require_owner_actor(actor)
        if owner_confirmed is not True:
            raise FinanceContractError("owner_confirmed must be exactly True")
        owner = actor.owner_user_id
        key = _parse_idempotency_key(idempotency_key)
        stored_key = "c:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        session = await self._open()
        try:
            existing = (await session.execute(select(Entry).where(
                Entry.owner_user_id == owner, Entry.idempotency_key == stored_key,
            ))).scalar_one_or_none() if await self._has_table(session, Entry.__tablename__) else None
            await run_personal_guard(guard)
            if existing is not None:
                if existing.content_digest != confirmed_digest:
                    raise FinanceStateConflict("idempotency_key_reused")
                return {"row_ref": str(existing.row_ref), "replayed": True}
            prepared = await self._prepare_correction(session, owner, row_ref, values, guard)
            if confirmed_digest != prepared["digest"]:
                raise FinanceStateConflict("confirmation_digest_mismatch")
            entry = new_entry_model(
                owner_user_id=owner, row=prepared["successor_row"], content_digest=prepared["digest"],
                idempotency_key=stored_key,
                payload=entry_payload(
                    prepared["successor_row"], prepared["primary"],
                    meta=prepared["meta"], additional_sources=prepared["sources"],
                ),
                origin_kind=prepared["origin_kind"], supersedes_entry_id=prepared["current"].id,
            )
            session.add(entry)
            try:
                await session.flush()
                await run_personal_guard(guard)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise FinanceStateConflict("entry_superseded") from None
        finally:
            await session.close()
        return {"row_ref": str(prepared["successor_row"].row_ref), "replayed": False}

    async def _entry_chain(self, session, owner: UUID, row_ref: UUID, guard) -> list[Any]:
        """行から訂正の鎖をたどった、古い順の確定行。最後が、いま有効な行。"""

        if not await self._has_table(session, Entry.__tablename__):
            raise FinanceNotFound("entry_not_found")
        entry = (await session.execute(select(Entry).where(
            Entry.owner_user_id == owner, Entry.row_ref == row_ref,
        ))).scalar_one_or_none()
        await run_personal_guard(guard)
        if entry is None:
            raise FinanceNotFound("entry_not_found")
        chain = []
        seen: set = set()
        current = entry
        while current is not None and current.id not in seen:
            chain.append(current)
            seen.add(current.id)
            if current.supersedes_entry_id is None:
                break
            current = (await session.execute(select(Entry).where(
                Entry.owner_user_id == owner, Entry.id == current.supersedes_entry_id,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
        chain.reverse()
        tip = chain[-1]
        while True:
            successor = (await session.execute(select(Entry).where(
                Entry.owner_user_id == owner, Entry.supersedes_entry_id == tip.id,
            ))).scalar_one_or_none()
            await run_personal_guard(guard)
            if successor is None or successor.id in seen:
                break
            seen.add(successor.id)
            chain.append(successor)
            tip = successor
        return chain

    @staticmethod
    def _chain_sources(chain: Sequence[Any]) -> list[dict[str, Any]]:
        sources: list[dict[str, Any]] = []
        seen_sources: set = set()
        for item in chain:
            payload = item.payload or {}
            raw_sources = []
            if isinstance(payload.get("source"), Mapping):
                raw_sources.append(payload["source"])
            raw_sources.extend(item for item in (payload.get("additional_sources") or ()) if isinstance(item, Mapping))
            for source in raw_sources:
                locator = source.get("locator") or {}
                key = (
                    source.get("source_ref"), source.get("source_sha256"), locator.get("kind"),
                    locator.get("line"), locator.get("byte_start"), locator.get("byte_end"),
                )
                if key in seen_sources:
                    continue
                seen_sources.add(key)
                sources.append(dict(source))
        return sources

    async def trace_entry_sources(self, actor: FinanceActor, *, row_ref: UUID, guard=None) -> list[dict[str, Any]]:
        """確認・登録・訂正のあとでも、元の出典と後から足した出典を、古い順に返す。"""

        actor = require_owner_actor(actor)
        if not isinstance(row_ref, UUID):
            raise FinanceInputError("entry_row_ref_invalid")
        session = await self._open()
        try:
            chain = await self._entry_chain(session, actor.owner_user_id, row_ref, guard)
        finally:
            await session.close()
        return self._chain_sources(chain)

    async def describe_entry_sources(self, actor: FinanceActor, *, row_ref: UUID, guard=None) -> list[dict[str, Any]]:
        """確定行の出典を、画面で並べられる形で古い順に返す。

        ``current`` はいま有効な行が持っている出典（解除したレシートは履歴として残るが ``False``）。
        ``receipt_candidate_ref`` は、いま結び付いているレシートの候補（解除の操作に使う）。
        """

        actor = require_owner_actor(actor)
        if not isinstance(row_ref, UUID):
            raise FinanceInputError("entry_row_ref_invalid")
        owner = actor.owner_user_id
        session = await self._open()
        try:
            chain = await self._entry_chain(session, owner, row_ref, guard)
            tip_payload = chain[-1].payload or {}
            candidates: dict[tuple[str, str], str] = {}
            refs = [
                UUID(item) for item in ((tip_payload.get("meta") or {}).get("receipt_candidate_refs") or ())
                if isinstance(item, str)
            ]
            if refs and await self._has_table(session, "personal_finance_receipt_candidates"):
                from ..memory.models.personal_finance_receipt import PersonalFinanceReceiptCandidate as ReceiptCandidate

                found = (await session.execute(select(ReceiptCandidate).where(
                    ReceiptCandidate.owner_user_id == owner, ReceiptCandidate.id.in_(refs),
                ))).scalars().all()
                await run_personal_guard(guard)
                for candidate in found:
                    try:
                        evidence = self._receipt_evidence_source(candidate)
                    except FinanceContractError:
                        continue
                    candidates[(str(evidence.source_ref), evidence.source_sha256)] = str(candidate.id)
        finally:
            await session.close()
        current_keys = {
            (item.get("source_ref"), item.get("source_sha256"))
            for item in (tip_payload.get("source"), *(tip_payload.get("additional_sources") or ()))
            if isinstance(item, Mapping)
        }
        described = []
        for source in self._chain_sources(chain):
            key = (source.get("source_ref"), source.get("source_sha256"))
            locator = source.get("locator") or {}
            is_statement = locator.get("kind") == "csv_line"
            described.append({
                **source,
                "kind": "statement_csv" if is_statement else (
                    "receipt" if str(source.get("mime_type") or "").startswith("image/") else "other"),
                "current": key in current_keys,
                "receipt_candidate_ref": None if is_statement else candidates.get(key),
            })
        return described
