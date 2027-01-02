"""ClipIngestの汎用フックへ、個人版の多経路振り分けをつなぐ。"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from ..clip_ingest.extract import is_text_upload
from ..clip_intake_hook import ClipDispatch
from ..outbound_privacy_service import direct_outbound_scope
from . import docs_bridge, ledger
from .classifier import IntakeItem
from .router import IntakeService

logger = logging.getLogger(__name__)

# これより短くURLを含まない本文は、添付に付けた一言として扱う。
NOTE_LIMIT = 500


def build_items(source: str, uploads: list[Any]) -> tuple[list[IntakeItem], bool]:
    """投入内容を一件ずつに分ける。二つ目の値は本文を添付の一言として扱ったか。"""

    text = (source or "").strip()
    as_note = bool(text) and bool(uploads) and len(text) <= NOTE_LIMIT and not ledger.urls_in(text)
    items: list[IntakeItem] = []
    if text and not as_note:
        items.append(IntakeItem(text.encode("utf-8"), filename="", mime="text/plain", kind="text"))
    for upload in uploads:
        items.append(IntakeItem(
            upload.payload_path.read_bytes(), filename=upload.file_name, mime=upload.mime_type,
            note=text if as_note else "", upload_id=str(upload.upload_id),
        ))
    return items, as_note


def result_label(records: list[dict[str, Any]]) -> str:
    if len(records) == 1:
        record = records[0]
        label = str(record.get("destination_label") or "")
        if record.get("status") == "duplicate":
            return f"取り込み済み: {label or '前回と同じ原本'}"[:300]
        if record.get("status") == "needs_review":
            return "要確認に入れました"
        if record.get("status") == "failed":
            return "処理に失敗しました（原本は保存済み）"
        return label or "受け付けました"
    counts = {
        status: sum(1 for record in records if record.get("status") == status)
        for status in ("needs_review", "duplicate", "failed")
    }
    detail = "・".join(
        f"{name}{counts[status]}件"
        for status, name in (("needs_review", "要確認"), ("duplicate", "重複"), ("failed", "失敗"))
        if counts[status]
    )
    return f"{len(records)}件を受け付けました" + (f"（{detail}）" if detail else "")


class PersonalClipIntakeHandler:
    def __init__(self, service: IntakeService) -> None:
        self.service = service

    def scope(self):
        # 個人利用の取り込み経路なので、ローカル限定もマスキングも適用しない。
        return direct_outbound_scope()

    async def dispatch(
        self,
        *,
        user_id: Any,
        source: str,
        upload_ids: list[str],
        attachments: list[dict[str, Any]],
        storage: Any,
        force_docs: bool = False,
        is_retry: bool = False,
        skip_image_recognition: bool = False,
        job_id: Any = None,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> ClipDispatch:
        passthrough = ClipDispatch(source=source, upload_ids=list(upload_ids), attachments=list(attachments))
        uploads = list(storage.resolve_uploads(user_id, upload_ids)) if upload_ids else []
        items, as_note = build_items(source, uploads)
        if not items:
            return passthrough
        owner = UUID(str(user_id))
        batch = await self.service.ingest_items(
            owner, items, source_label="clip_ingest",
            job_id=UUID(str(job_id)) if job_id else None,
            delegate_docs=True, force_docs=force_docs, is_retry=is_retry,
            skip_image_recognition=skip_image_recognition,
            session_id=session_id, project_id=project_id,
        )
        delegated = [outcome for outcome in batch.outcomes if outcome.delegate_docs]
        if not delegated:
            return ClipDispatch(result=await self._result_without_docs(owner, batch.records))
        delegated_items = [outcome.item for outcome in delegated if outcome.item is not None]
        kept = {item.upload_id for item in delegated_items if item.upload_id}
        has_text_file = any(
            item.upload_id and is_text_upload(item.filename, item.mime)
            for item in delegated_items
        )
        keep_text = as_note or any(not item.upload_id for item in delegated_items) or has_text_file
        expanded = next((item for item in delegated_items if item.x_posts), None)
        return ClipDispatch(
            source=expanded.source if expanded else (source if keep_text else ""),
            fetch_source=expanded.fetch_source if expanded else None,
            original_source=source if expanded else None,
            prepare_post=docs_bridge.post_preparer(expanded.x_posts, source) if expanded else None,
            upload_ids=[value for value in upload_ids if str(value) in kept],
            attachments=[
                value for value in attachments
                if not isinstance(value, dict) or str(value.get("upload_id") or "") in kept
            ],
            context={
                # 取り込み済みの原本の台帳行は、行き先を書き換えない。
                "record_ids": [
                    outcome.record["id"] for outcome in delegated if outcome.record["status"] == "processing"
                ],
                "records": batch.records,
            },
        )

    async def _result_without_docs(self, owner: UUID, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Docs取り込みを行わない場合の結果を返す。Inbox/受付箱ノードは作成しない。"""

        node_id = ""
        for record in records:
            meta = record.get("destination_meta") or {}
            candidate = str(meta.get("docs_node_id") or "").strip()
            if not candidate and record.get("route_kind") in {"docs", "contract", "purchase"}:
                candidate = str(record.get("destination_id") or "").strip()
            if candidate:
                node_id = candidate
                break
        duplicated = all(record.get("status") == "duplicate" for record in records)
        needs_review = any(record.get("status") == "needs_review" for record in records)
        label = result_label(records)
        return {
            "target_id": node_id,
            "target_label": label,
            "action": "duplicate_skip" if duplicated else ("needs_review" if needs_review else "create"),
            "open_node_id": node_id,
            "open_node_title": label,
            "intake": {"records": records},
        }

    async def complete(self, user_id: Any, dispatch: ClipDispatch, result: dict[str, Any]) -> dict[str, Any]:
        context = dispatch.context
        if not context:
            return {}
        done = await self.service.complete_docs(UUID(str(user_id)), context["record_ids"], result)
        by_id = {record["id"]: record for record in done}
        return {"intake": {"records": [by_id.get(record["id"], record) for record in context["records"]]}}

    async def hold_review(self, user_id: Any, dispatch: ClipDispatch, exc: Exception) -> dict[str, Any]:
        context = dispatch.context
        owner = UUID(str(user_id))
        if not context:
            return await self._result_without_docs(owner, [])
        review_reason = str(getattr(exc, "review_reason", None) or "docs_needs_review")
        held = await self.service.hold_docs_review(
            owner,
            context["record_ids"],
            review_reason=review_reason,
            reason=str(exc),
        )
        by_id = {record["id"]: record for record in held}
        records = [by_id.get(record["id"], record) for record in context["records"]]
        return await self._result_without_docs(owner, records)

    async def fail(self, user_id: Any, dispatch: ClipDispatch, exc: Exception) -> None:
        context = dispatch.context
        if not context:
            return
        try:
            await self.service.fail_docs(UUID(str(user_id)), context["record_ids"], exc)
        except Exception:
            logger.exception("clip intake failure could not be recorded")
