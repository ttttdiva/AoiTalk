"""案件の一覧と概要。応募・受注の段階、報酬、締切、判定の理由を、保存済みの記録だけから読む。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, select

from ..memory.models import (
    ApplicationDraft,
    EngagementOpportunity,
    ExternalAction,
)

VIEWS = ("current", "passed", "archived")
NEW_DAYS = 14
PASSED_DAYS = 7
_WAITING = ("proposed", "uncertain", "failed")
_UNDERWAY = ("approved", "attempting")
_ACCEPTED = ("contract_accepted", "ready_for_review")
_NOT_READ = "not_assessed_in_run"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _state(row: Any, action: Any, drafted: bool, scan: Any) -> tuple[str, str]:
    """(一覧の区分, 状態)。"""

    if row.status == "archived":
        return "archived", "archived"
    if row.status == "contract_accepted":
        return "active", "contract"
    if row.status == "ready_for_review":
        return "active", "review"
    if action is not None and action.status in _WAITING:
        return "confirm", action.status
    if action is not None and action.status in _UNDERWAY:
        return "active", action.status
    if action is not None and action.status == "succeeded":
        return "reply", "applied"
    if action is not None:
        return "passed", action.status
    if drafted:
        return "new", "drafted"
    if scan is not None and scan.decision == "rejected":
        return "passed", "unread" if scan.reason_code == _NOT_READ else "rejected"
    return "new", scan.decision if scan is not None and scan.decision else "registered"


async def _latest(service: Any, session: Any, model: Any, ids: list[Any], *order: Any) -> dict[Any, Any]:
    result: dict[Any, Any] = {}
    if ids:
        rows = await service._scalars(session, select(model).where(model.opportunity_id.in_(ids)).order_by(*order))
        for item in rows:
            result.setdefault(item.opportunity_id, item)
    return result


async def describe(service: Any, session: Any, rows: list[Any]) -> list[dict[str, Any]]:
    ids = [row.id for row in rows]
    actions = await _latest(service, session, ExternalAction, ids,
                            ExternalAction.created_at.desc(), ExternalAction.id.desc())
    drafts = await _latest(service, session, ApplicationDraft, ids, ApplicationDraft.version.desc())
    scans = await service._worklist_scans(session, ids)
    result = []
    for row in rows:
        action, draft, scan = actions.get(row.id), drafts.get(row.id), scans.get(row.id)
        group, state = _state(row, action, draft is not None, scan)
        metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        card_id = metadata.get("fulfillment_card_id")
        result.append({
            "id": str(row.id),
            "title": row.title,
            "group": group,
            "state": state,
            "reason": (str(scan.reason or "").strip()[:2000] or None) if scan is not None else None,
            "action_id": str(action.id) if action is not None else None,
            "action_at": _iso(action.updated_at) if action is not None else None,
            "card_id": str(card_id) if card_id else None,
            "offered_price": draft.offered_price if draft is not None else None,
            "currency": draft.currency if draft is not None else None,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
            **service._listed_terms(row),
        })
    return result


async def list_work(
    service: Any, session: Any, actor: Any, *, view: str = "current", query: str | None = None,
    limit: int = 100, offset: int = 0,
) -> dict[str, Any]:
    """view=current は要確認・進行中・返事待ち・新着の全部、passed は直近の見送り、archived は保管済み。

    query があれば区分を問わず案件名で探す。取得した案件は1件も隠れない。
    """

    if view not in VIEWS:
        raise ValueError("view is invalid")
    now = datetime.utcnow()
    scope = await service._scope_less_condition(session, actor, EngagementOpportunity)
    has_action = select(ExternalAction.id).where(ExternalAction.opportunity_id == EngagementOpportunity.id).exists()
    has_draft = select(ApplicationDraft.id).where(ApplicationDraft.opportunity_id == EngagementOpportunity.id).exists()
    fresh = EngagementOpportunity.created_at >= now - timedelta(days=NEW_DAYS)
    passed, fresh_work = service._worklist_conditions(now, fresh)
    passed = and_(EngagementOpportunity.status == "open", ~has_action, ~has_draft, passed)
    order = (EngagementOpportunity.updated_at.desc(), EngagementOpportunity.id.desc())
    text = (query or "").strip()
    statement = select(EngagementOpportunity).where(scope)
    if text:
        pattern = "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"
        statement = statement.where(EngagementOpportunity.title.ilike(pattern, escape="\\"))
    elif view == "archived":
        statement = statement.where(EngagementOpportunity.status == "archived")
    elif view == "passed":
        statement = statement.where(passed)
    else:
        statement = statement.where(EngagementOpportunity.status != "archived").where(
            EngagementOpportunity.status.in_(_ACCEPTED) | has_action | has_draft | fresh_work
        )
    rows = await service._scalars(session, statement.order_by(*order).limit(limit).offset(offset))
    items = await describe(service, session, list(rows))
    if not text and view == "current":
        # 締切を過ぎた新着は選びようがないので出さない。応募の確認待ちは、片付けられるよう残す。
        items = [item for item in items
                 if item["group"] not in ("passed", "archived")
                 and not (item["group"] == "new" and item["deadline_passed"])]

    async def count(condition: Any) -> int:
        return int(await service._scalar(
            session, select(func.count()).select_from(EngagementOpportunity).where(scope, condition)) or 0)

    return {
        "items": items,
        "more": len(rows) == limit,
        "passed_count": await count(passed),
        "archived_count": await count(EngagementOpportunity.status == "archived"),
    }


async def action_context(service: Any, session: Any, actions: list[Any]) -> dict[Any, dict[str, Any]]:
    """操作ごとの対象名と締切。操作の記録だけでは、何の確認か分からない。"""

    async def rows(model: Any, ids: set[Any]) -> dict[Any, Any]:
        if not ids:
            return {}
        return {row.id: row for row in await service._scalars(session, select(model).where(model.id.in_(ids)))}

    works = await rows(EngagementOpportunity, {row.opportunity_id for row in actions if row.opportunity_id})
    content_titles = await service._action_content_titles(session, actions)
    result = {}
    for row in actions:
        work = works.get(row.opportunity_id)
        terms = service._listed_terms(work) if work is not None else {}
        result[row.id] = {
            "title": work.title if work is not None else content_titles.get(row.content_item_id),
            "deadline_at": terms.get("deadline_at"),
            "deadline_passed": bool(terms.get("deadline_passed")),
        }
    return result
