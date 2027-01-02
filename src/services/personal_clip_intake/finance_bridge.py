"""レシート・請求を家計台帳へ登録する。重複らしい時と項目が足りない時は登録せず保留する。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import select

from ...memory.models.personal_finance_receipt import PersonalFinanceReceiptCandidate
from ..personal_draft_service import digest
from ..personal_finance_contracts import (
    ORIGIN_RECEIPT,
    FinanceRow,
    FinanceSource,
    compute_confirmed_digest,
    finance_owner_actor,
)
from ..personal_finance_matching import STATUS_NEW, MatchFacts, classify
from ..personal_finance_receipt_service import receipt_entry_ref
from ..personal_finance_service import PersonalFinanceService, SqlPersonalFinanceRepository

logger = logging.getLogger(__name__)

_CANDIDATE_NAMESPACE = UUID("8d5e4b1e-52a6-4a5e-9f0e-6e2c9d7a1b30")
ACCOUNT_ALIAS = "未指定"


@dataclass
class FinanceOutcome:
    needs_review: bool
    review_reason: str = ""
    entry_ref: str = ""
    candidate_ref: str = ""
    label: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def candidate_id(record_id: UUID) -> UUID:
    return uuid5(_CANDIDATE_NAMESPACE, str(record_id))


def normalize_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    value = dict(receipt or {})
    result = {
        "date": str(value.get("date") or ""),
        "total_minor": value.get("total_minor"),
        "currency": str(value.get("currency") or "JPY").upper(),
        "merchant": str(value.get("merchant") or "")[:200],
        "category": str(value.get("category") or "")[:80],
        "account_alias": str(value.get("account_alias") or ACCOUNT_ALIAS)[:64],
    }
    try:
        result["total_minor"] = int(result["total_minor"]) if result["total_minor"] else None
    except (TypeError, ValueError):
        result["total_minor"] = None
    if result["date"]:
        try:
            result["date"] = date.fromisoformat(result["date"]).isoformat()
        except ValueError:
            result["date"] = ""
    return result


def receipt_label(receipt: dict[str, Any]) -> str:
    amount = receipt.get("total_minor")
    text = ""
    if amount:
        text = f"{amount:,}円" if receipt.get("currency") == "JPY" else f"{amount / 100:.2f} {receipt.get('currency')}"
    return " ".join(part for part in (receipt.get("date"), receipt.get("merchant"), text) if part) or "金額未確認のレシート"


async def save_candidate(
    session: Any,
    owner_user_id: UUID,
    *,
    record_id: UUID,
    source_ref: UUID,
    sha256: str,
    mime: str,
    byte_size: int,
    receipt: dict[str, Any],
    text: str,
    model_used: str,
    review_reasons: list[str],
) -> UUID:
    """既存のレシート候補として残し、家計画面からも確認できるようにする。"""

    identifier = candidate_id(record_id)
    row = await session.scalar(
        select(PersonalFinanceReceiptCandidate).where(PersonalFinanceReceiptCandidate.id == identifier)
    )
    fields: dict[str, Any] = {}
    for key, value in (
        ("amount_minor", receipt.get("total_minor")),
        ("currency", receipt.get("currency")),
        ("occurred_on", receipt.get("date")),
    ):
        if value:
            fields[key] = {"value": value, "span": {"start": 0, "end": 0}}
    payload = {
        "schema": 1,
        "evidence": {
            "source_ref": str(source_ref), "source_sha256": sha256, "mime_type": mime, "byte_size": byte_size,
            "processor": {"name": "clip_intake", "version": model_used[:80]},
            "parser_version": "clip_intake_v1", "text": text[:16_000],
        },
        "proposal": {
            "kind": "expense", "fields": fields, "review_reasons": review_reasons, "needs_review": True,
        },
    }
    payload["request_digest"] = digest(payload["evidence"])
    if row is None:
        row = PersonalFinanceReceiptCandidate(
            id=identifier, owner_user_id=owner_user_id, source_ref=source_ref, source_sha256=sha256,
            operation_key=f"clip-intake:{record_id.hex}", status="needs_review",
        )
        session.add(row)
    row.payload = payload
    await session.flush()
    return identifier


class FinanceBridge:
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory
        self.entries = PersonalFinanceService(SqlPersonalFinanceRepository(session_factory))

    async def register(
        self,
        owner_user_id: UUID,
        *,
        record_id: UUID,
        source_ref: UUID,
        sha256: str,
        mime: str,
        byte_size: int,
        receipt: dict[str, Any],
        duplicate_confirmed: bool = False,
    ) -> FinanceOutcome:
        value = normalize_receipt(receipt)
        identifier = candidate_id(record_id)
        outcome = FinanceOutcome(False, candidate_ref=str(identifier), label=receipt_label(value), meta={"receipt": value})
        if not value["total_minor"] or value["total_minor"] <= 0:
            outcome.needs_review, outcome.review_reason = True, "amount_not_found"
            return outcome
        if not value["date"]:
            outcome.needs_review, outcome.review_reason = True, "date_not_found"
            return outcome
        actor = finance_owner_actor(owner_user_id)
        row_ref = receipt_entry_ref(identifier)
        existing = await self.entries.get_confirmed_entry(actor, row_ref=row_ref)
        if existing is not None:
            return await self._amend(actor, row_ref, value, outcome)
        facts = MatchFacts(
            occurred_on=date.fromisoformat(value["date"]), kind="expense",
            amount_minor=value["total_minor"], currency=value["currency"],
            description=value["merchant"] or None,
        )
        matches = await self.entries.match_candidates(actor, facts=facts, exclude_row_refs=(row_ref,))
        likely = [view for view, score in matches if classify(score.score) != STATUS_NEW]
        if likely and not duplicate_confirmed:
            outcome.needs_review, outcome.review_reason = True, "possible_duplicate"
            outcome.meta["duplicate_entry_refs"] = [str(view.row_ref) for view in likely[:5]]
            return outcome
        row = {
            "row_ref": str(row_ref),
            "occurred_on": value["date"],
            "kind": "expense",
            "amount_minor": value["total_minor"],
            "currency": value["currency"],
            "account_alias": value["account_alias"],
            "category": value["category"] or None,
            "description": value["merchant"] or None,
            "memo": "クリップ取り込み",
        }
        source = None
        if byte_size <= 10 * 1024 * 1024:
            source = {"source_ref": str(source_ref), "source_sha256": sha256, "mime_type": mime,
                      "byte_size": byte_size}
        confirmed = compute_confirmed_digest(
            owner_user_id=owner_user_id,
            row=FinanceRow.from_mapping(row),
            source=None if source is None else FinanceSource.from_mapping(source),
        )
        await self.entries.append_confirmed_entry(
            actor, row=row, source=source, confirmed_digest=confirmed, owner_confirmed=True,
            idempotency_key=f"clip-intake-{record_id.hex}", origin_kind=ORIGIN_RECEIPT,
        )
        outcome.entry_ref = str(row_ref)
        return outcome

    async def _amend(self, actor: Any, row_ref: UUID, value: dict[str, Any], outcome: FinanceOutcome) -> FinanceOutcome:
        """登録済みの明細は、既存の訂正（前の行を指す新しい行）で直す。"""

        from ..personal_finance_contracts import FinanceInputError, FinanceStateConflict
        from ..personal_finance_import_service import PersonalFinanceImportService

        imports = PersonalFinanceImportService(self.session_factory)
        values = {
            "occurred_on": value["date"], "amount_minor": value["total_minor"], "currency": value["currency"],
            "category": value["category"] or None, "description": value["merchant"] or None,
        }
        try:
            preview = await imports.preview_correction(actor, row_ref=row_ref, values=values)
            result = await imports.correct_entry(
                actor, row_ref=row_ref, values=values, confirmed_digest=preview["confirmed_digest"],
                owner_confirmed=True, idempotency_key=f"clip-amend-{preview['confirmed_digest'][:32]}",
            )
            outcome.entry_ref = str(result["row_ref"])
        except FinanceInputError as exc:
            if "correction_no_change" not in str(exc):
                raise
            outcome.entry_ref = str(row_ref)
        except FinanceStateConflict:
            # 家計画面で先に訂正された行は上書きしない。
            outcome.entry_ref = str(row_ref)
            outcome.meta["amend_skipped"] = "entry_superseded"
        return outcome
