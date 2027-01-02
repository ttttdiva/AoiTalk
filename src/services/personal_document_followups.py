"""Follow-ups read from a personal document, decided only by its owner.

A printed deadline and a suggested recheck are separate rows with their own
basis. Neither creates a task, reminder or calendar entry until the owner
accepts it; ``extract_deadline_proposals`` already withholds both whenever any
page was not read completely or dates conflict.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from ..memory.models.knowledge import KnowledgeNode
from ..memory.models.personal_document_intake import PersonalDocumentFollowup as Followup
from .clip_ingest.private_documents import (
    F_DUE, F_EXPIRY, Extraction, extract_deadline_proposals,
)

_DEADLINE_ACTIONS = {F_EXPIRY: "有効期限", F_DUE: "支払期日"}
_NOTIFY_AT = time(9, 0)


class FollowupError(Exception):
    def __init__(self, message: str, status: int = 400):
        self.status = status
        super().__init__(message)


async def record_followups(
    session: Any,
    *,
    owner_id: UUID,
    topic_id: UUID,
    evidence: list[dict[str, Any] | None],
    today: date | None = None,
) -> list[Followup]:
    """Persist suggestions for a newly stored document in the caller's transaction."""

    reference = today or datetime.now().date()
    rows: list[Followup] = []
    for proposal in extract_deadline_proposals(
        [Extraction.from_evidence_dict(item) for item in evidence], topic_id=topic_id, today=reference
    ):
        printed = date.fromisoformat(proposal["printed_deadline"]["date"])
        if printed < reference:
            continue
        label = proposal["field_label"]
        name = str(proposal["printed_deadline"]["draft_proposal"]["data"]["label"]).removesuffix(f"（{label}）")
        shared = {
            "owner_user_id": owner_id, "topic_node_id": topic_id, "field_key": proposal["field_key"],
            "printed_date": printed, "document_name": name[:120], "field_label": label,
            "page_index": proposal["page_index"],
        }
        rows.append(Followup(
            id=uuid4(), kind="printed_deadline", suggested_date=printed,
            basis=proposal["printed_deadline"]["evidence_text"],
            action=_DEADLINE_ACTIONS[proposal["field_key"]], **shared,
        ))
        recheck = proposal["recheck_suggestion"]
        if recheck:
            rows.append(Followup(
                id=uuid4(), kind="suggested_recheck", suggested_date=date.fromisoformat(recheck["date"]),
                basis=recheck["reason"], action=recheck["action"], **shared,
            ))
    session.add_all(rows)
    await session.flush()
    return rows


def _view(row: Followup, title: str) -> dict[str, Any]:
    return {
        "id": str(row.id), "topic_node_id": str(row.topic_node_id), "document_title": title,
        "document_name": row.document_name, "kind": row.kind, "field_label": row.field_label,
        "suggested_date": row.suggested_date.isoformat(), "printed_date": row.printed_date.isoformat(),
        "page_index": row.page_index, "basis": row.basis, "action": row.action, "status": row.status,
        "task_id": str(row.task_id) if row.task_id else None,
    }


class PersonalDocumentFollowupService:
    def __init__(self, session_factory, *, task_service=None):
        self.session_factory = session_factory
        self._task_service = task_service

    async def list(self, owner: UUID, *, status: str = "open", limit: int = 100) -> list[dict[str, Any]]:
        async with await self.session_factory() as session:
            rows = (await session.execute(
                select(Followup, KnowledgeNode.title)
                .join(KnowledgeNode, KnowledgeNode.id == Followup.topic_node_id)
                .where(Followup.owner_user_id == owner, Followup.status == status,
                       KnowledgeNode.archived_at.is_(None))
                .order_by(Followup.suggested_date, Followup.id).limit(limit)
            )).all()
            return [_view(row, title) for row, title in rows]

    async def _locked(self, session, owner: UUID, followup_id: UUID) -> tuple[Followup, str]:
        row = (await session.execute(
            select(Followup).where(Followup.id == followup_id, Followup.owner_user_id == owner).with_for_update()
        )).scalar_one_or_none()
        topic = await session.get(KnowledgeNode, row.topic_node_id) if row else None
        if row is None or topic is None or topic.archived_at is not None:
            raise FollowupError("提案が見つかりません。", 404)
        return row, topic.title

    async def accept(self, owner: UUID, followup_id: UUID, *, on_date: date | None = None) -> dict[str, Any]:
        """Create one private Inbox task with a reminder; a repeat returns the same task."""

        async with await self.session_factory() as session:
            row, title = await self._locked(session, owner, followup_id)
            if row.status == "accepted":
                return _view(row, title)
            if row.status == "dismissed":
                raise FollowupError("この提案は見送り済みです。", 409)
            when = on_date or row.suggested_date
            deadline = row.kind == "printed_deadline"
            heading = f"{row.document_name}の{row.action}" if deadline else f"{row.document_name}：{row.action}"
            base_date = row.printed_date if deadline else row.suggested_date
            date_note = f"（設定した日付: {when.isoformat()}）" if when != base_date else ""
            description = "\n".join((
                f"書類: {title}",
                f"{'書類に記載の期限' if deadline else 'AoiTalkが提案した再確認日'}: {base_date.isoformat()}{date_note}",
                f"根拠: {row.basis}" + ("" if deadline else f"（{row.field_label} {row.printed_date.isoformat()}）"),
            ))
            if self._task_service is None:
                from .task_management_service import TaskManagementService

                self._task_service = TaskManagementService()
            task = await self._task_service.create_task(
                session, user_id=owner, title=heading, description=description,
                end_at=datetime.combine(when, _NOTIFY_AT), reminder_offsets=[0], notifications_enabled=True,
                source="personal_document", commit=False,
                task_metadata={"personal_document": {"followup_id": str(row.id), "topic_node_id": str(row.topic_node_id)}},
            )
            row.status = "accepted"
            row.task_id = UUID(str(task["id"]))
            row.decided_at = datetime.utcnow()
            await session.commit()
            return _view(row, title)

    async def dismiss(self, owner: UUID, followup_id: UUID) -> dict[str, Any]:
        async with await self.session_factory() as session:
            row, title = await self._locked(session, owner, followup_id)
            if row.status == "accepted":
                raise FollowupError("この提案はタスクに登録済みです。", 409)
            row.status = "dismissed"
            row.decided_at = row.decided_at or datetime.utcnow()
            await session.commit()
            return _view(row, title)
