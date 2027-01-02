"""CrowdWorks 受注制作の開始前確認の読み出しと、人の確認記録。

``GET /api/marketplace/crowdworks/opportunities/{id}/fulfillment`` と
``POST …/fulfillment-confirmation`` の実体。画面（Web / Native Mobile）は同じ API で、
開始前確認が止めている理由（納期・素材・本人情報など）を見て、人にしか確認できない前提
（顧客素材の受領、本人確認書類、契約上の納期）を記録する。AI はこの記録を作らない。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import UUID

from .crowdworks_deadline import (
    DELIVERY_SOURCE_HUMAN,
    DELIVERY_STATUS_DATED,
    apply_delivery_deadline,
    parse_delivery_deadline_input,
)

MAX_RECEIVED_MATERIALS = 20
MAX_MATERIAL_CHARS = 200


class FulfillmentConfirmationError(ValueError):
    """画面へ返す、機械可読の理由コード付きの入力エラー。"""

    def __init__(self, code: str, status_code: int = 400):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def clean_received_materials(values: Any) -> list[str]:
    """人が登録した受領済み素材の名称・保管場所のメモを、重複なしの短い文字列にそろえる。"""

    if not isinstance(values, (list, tuple)):
        return []
    result: list[str] = []
    for value in values:
        text = " ".join(str(value or "").split())[:MAX_MATERIAL_CHARS]
        if text and text not in result:
            result.append(text)
        if len(result) >= MAX_RECEIVED_MATERIALS:
            break
    return result


def _public_conditions(conditions: Mapping[str, Any]) -> dict[str, Any]:
    """画面へ返す開始前確認の条件。応募者プロフィールの本文は返さない（有無だけ）。"""

    personal = dict(conditions.get("personal_info") or {})
    personal.pop("profile", None)
    return {
        "worker_kind": conditions.get("worker_kind"),
        "deadline": dict(conditions.get("deadline") or {}),
        "ai_usage": dict(conditions.get("ai_usage") or {}),
        "materials": dict(conditions.get("materials") or {}),
        "personal_info": personal,
    }


async def _card(session: Any, opportunity: Any) -> Any:
    """案件の受注カード。"""
    from ...memory.models import KanbanCard

    identifier = (opportunity.metadata_json or {}).get("fulfillment_card_id")
    card = await session.get(KanbanCard, UUID(str(identifier)), populate_existing=True) if identifier else None
    return card if card is not None and card.owner_id == opportunity.owner_user_id else None


async def fulfillment_status(session: Any, opportunity: Any) -> dict[str, Any]:
    """受注カード・開始前確認（いまの状態と最後の記録）・採用判定・人の確認記録。"""

    from .crowdworks_fulfillment_flow import evaluate_fulfillment_conditions

    metadata = opportunity.metadata_json if isinstance(opportunity.metadata_json, dict) else {}
    live: dict[str, Any] | None = None
    if opportunity.status == "contract_accepted":
        try:
            # 応募・契約の再検証はカードの実行時に行う。画面には、いま人が解消できる前提だけを返す。
            live = await evaluate_fulfillment_conditions(session, opportunity, check_application=False)
        except Exception:
            live = None
    card = await _card(session, opportunity)
    return {
        "opportunity_id": str(opportunity.id),
        "title": str(opportunity.title or "")[:200] or None,
        "status": opportunity.status,
        "workflow_stage": metadata.get("workflow_stage"),
        "worker_kind": metadata.get("worker_kind"),
        "fulfillment_card_id": str(card.id) if card is not None else None,
        "fulfillment_card_status": card.status if card is not None else None,
        "fulfillment_blocked_reason": metadata.get("fulfillment_blocked_reason"),
        "blocking": list((live or {}).get("blocking") or []),
        "conditions": _public_conditions(live["conditions"]) if live else None,
        "preflight": metadata.get("fulfillment_preflight"),
        "preflight_history": metadata.get("fulfillment_preflight_history") or [],
        "decision": metadata.get("fulfillment_decision"),
        "decision_history": metadata.get("fulfillment_decision_history") or [],
        "confirmation": metadata.get("fulfillment_confirmation"),
        "review_artifact_version_ids": metadata.get("review_artifact_version_ids") or [],
        "question": card.error if card is not None and card.status == "blocked" else None,
    }


async def record_confirmation(
    session: Any,
    opportunity: Any,
    *,
    confirmed_by: str,
    materials_confirmed: bool,
    identity_confirmed: bool,
    delivery_deadline_confirmed: bool,
    delivery_deadline_at: str | None,
    received_materials: Any,
    note: str,
    resume: bool,
) -> dict[str, Any]:
    """人の確認を案件に記録し、前提が揃ったら、止まっている受注カードを続行させる。"""

    if opportunity.status != "contract_accepted":
        raise FulfillmentConfirmationError("fulfillment_not_active", 409)
    metadata = dict(opportunity.metadata_json or {})
    now = datetime.now(timezone.utc)
    deadline_iso: str | None = None
    if delivery_deadline_at is not None and str(delivery_deadline_at).strip():
        try:
            deadline_iso = parse_delivery_deadline_input(delivery_deadline_at)
        except ValueError:
            raise FulfillmentConfirmationError("delivery_deadline_invalid") from None
    if deadline_iso is not None:
        apply_delivery_deadline(
            metadata,
            {"status": DELIVERY_STATUS_DATED, "at": deadline_iso, "evidence": "人が入力した納期"},
            source=DELIVERY_SOURCE_HUMAN, now=now,
        )
    confirmation = {
        "materials_confirmed": bool(materials_confirmed),
        "identity_confirmed": bool(identity_confirmed),
        "delivery_deadline_confirmed": bool(delivery_deadline_confirmed),
        "received_materials": clean_received_materials(received_materials),
        "note": str(note or "").strip()[:2000],
        "confirmed_by": str(confirmed_by),
        "confirmed_at": now.isoformat(),
    }
    metadata["fulfillment_confirmation"] = confirmation
    opportunity.metadata_json = metadata
    await session.commit()

    resumed = False
    if resume:
        resumed = await resume_blocked_card(session, opportunity)
    return {**confirmation, "resumed": resumed}


async def resume_blocked_card(session: Any, opportunity: Any) -> bool:
    """開始前確認で止まった受注カードを、前提が解消したときだけ続行させる。

    まだ止める理由が残っているなら続行しない（続行しても同じ確認で止まる）。
    """

    from ..aoidots_kanban import find_kanban
    from .crowdworks_fulfillment_flow import evaluate_fulfillment_conditions

    preflight = (opportunity.metadata_json or {}).get("fulfillment_preflight")
    card, board = await _card(session, opportunity), find_kanban()
    if board is None or card is None or card.status != "blocked" or not isinstance(preflight, dict) or preflight.get("passed") is not False:
        return False
    live = await evaluate_fulfillment_conditions(session, opportunity, check_application=False)
    await session.commit()
    if live["blocking"]:
        return False
    try:
        await board.again(card.owner_id, card.id)
    except (LookupError, ValueError):
        # 別の画面が先に続行した、カードが終わったなど。記録は済んでいるので、続行できなかったとだけ返す。
        return False
    return True


__all__ = [
    "FulfillmentConfirmationError",
    "clean_received_materials",
    "fulfillment_status",
    "record_confirmation",
    "resume_blocked_card",
]
