"""受け付けた投入物を台帳に残し、分類して既存の保存先へ渡す。"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable
from uuid import UUID

from . import docs_bridge, files_bridge, ledger, people_service, x_posts
from .classifier import (
    Classification,
    IntakeClassifier,
    IntakeItem,
    extract_contract,
    extract_persons,
    extract_purchase,
    extract_task_candidates,
    file_fallback_summary,
    local_ocr,
    pdf_text,
    receipt_from_text,
)
from .finance_bridge import FinanceBridge, receipt_label, save_candidate
from .llm_bridge import open_intake_model

logger = logging.getLogger(__name__)

ROUTE_ALIASES = {
    "receipt": "finance_receipt", "finance": "finance_receipt", "finance_receipt": "finance_receipt",
    "file": "files", "files": "files",
    "person": "person", "people": "person",
    "contract": "contract", "subscription": "contract",
    "purchase": "purchase", "appliance": "purchase",
    "docs": "docs", "doc": "docs",
}
SUB_KIND_ALIASES = {"document": "document"}


class IntakeError(ValueError):
    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class ItemOutcome:
    record: dict[str, Any]
    # Docsの取り込み経路へ任せる投入物（呼び出し元が処理して ``complete_docs`` を呼ぶ）。
    delegate_docs: bool = False
    item: IntakeItem | None = None


@dataclass
class IntakeBatch:
    outcomes: list[ItemOutcome] = field(default_factory=list)

    @property
    def records(self) -> list[dict[str, Any]]:
        return [outcome.record for outcome in self.outcomes]


class IntakeService:
    def __init__(
        self,
        *,
        get_db_manager: Callable[[], Any],
        config: Any = None,
        plan_llm_factory: Callable[..., Any] | None = None,
        storage: Any = None,
        model_opener: Callable[..., Any] | None = None,
        ocr: Callable[[bytes], str] = local_ocr,
    ) -> None:
        self.get_db_manager = get_db_manager
        self.config = config
        self.plan_llm_factory = plan_llm_factory
        self.storage = storage
        self.model_opener = model_opener or open_intake_model
        self.ocr = ocr
        self.finance = FinanceBridge(self._session)

    async def _session(self):
        return await self.get_db_manager().get_session()

    # ---- 受付 ------------------------------------------------------------

    async def ingest_items(
        self,
        owner_user_id: UUID,
        items: list[IntakeItem],
        *,
        source_label: str = "clip_ingest",
        job_id: UUID | None = None,
        delegate_docs: bool = False,
        force_docs: bool = False,
        is_retry: bool = False,
        skip_image_recognition: bool = False,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> IntakeBatch:
        """``delegate_docs`` はDocs行きを呼び出し元の既存取り込みに任せる。

        ``force_docs`` は利用者が保存先ノードを指定した場合で、分類せずDocsへ渡す。
        """

        batch = IntakeBatch()
        pending: list[tuple[UUID, IntakeItem]] = []
        for item in items:
            record_id, settled = await self._claim(owner_user_id, item, source_label, job_id)
            if settled is not None and not is_retry:
                item.x_posts = settled["destination_meta"].get("x_posts", [])
                # 保存先を指定した再投入は、台帳では重複でも指定先へは書く。
                batch.outcomes.append(
                    ItemOutcome(settled, delegate_docs=force_docs and delegate_docs, item=item)
                )
                continue
            pending.append((record_id, item))
        if not pending:
            return batch

        classification = nullcontext(None) if force_docs else self.model_opener(
            self.config, self.plan_llm_factory, user_id=owner_user_id,
            session_id=session_id, project_id=project_id,
        )
        async with classification as model:
            classifier = IntakeClassifier(model, ocr=self.ocr, skip_image_recognition=skip_image_recognition)
            for record_id, item in pending:
                try:
                    await self._expand(owner_user_id, record_id, item, session_id, project_id)
                    if force_docs:
                        result = Classification("docs", 1.0, "保存先が指定されています")
                        result.extracted_text = (
                            item.source if item.kind == "text" else ""
                        )
                        result.task_candidates = extract_task_candidates(f"{item.note}\n{result.extracted_text}")
                    else:
                        hints = await self._hints(owner_user_id)
                        result = await classifier.classify(item, hints)
                    outcome = await self._apply(owner_user_id, record_id, item, result,
                                                delegate_docs=delegate_docs)
                except Exception as exc:  # noqa: BLE001 - 一件の失敗で他を止めない
                    logger.exception("clip intake item failed: %s", record_id)
                    outcome = ItemOutcome(await self._mark_failed(owner_user_id, record_id, exc), item=item)
                batch.outcomes.append(outcome)
        return batch

    async def _expand(
        self, owner_user_id: UUID, record_id: UUID, item: IntakeItem,
        session_id: str | None = None, project_id: str | None = None,
    ) -> None:
        if item.kind != "text" or (item.x_posts and all(post["status"] == "success" for post in item.x_posts)):
            return
        item.x_posts = await x_posts.expand(
            item.data.decode("utf-8", "replace"), config=self.config, user_id=owner_user_id,
            previous=item.x_posts,
            session_id=session_id, project_id=project_id,
        )
        if item.x_posts:
            await self._update(owner_user_id, record_id, {
                "destination_meta_json": {"x_posts": item.x_posts}, "extracted_text": item.source,
            })

    async def _claim(
        self, owner_user_id: UUID, item: IntakeItem, source_label: str, job_id: UUID | None
    ) -> tuple[UUID, dict[str, Any] | None]:
        digest, path = ledger.store_original(item.data)
        session = await self._session()
        try:
            claim = await ledger.claim_record(
                session, owner_user_id=owner_user_id, digest=digest, storage_path=path,
                filename=item.filename, mime=item.mime, byte_size=len(item.data), item_kind=item.kind,
                source_label=source_label,
                source_text=item.data.decode("utf-8", "replace") if item.kind == "text" else item.note,
                job_id=job_id,
            )
            record_id = claim.record.id
            settled = (
                ledger.serialize(claim.record, duplicate=claim.duplicate)
                if claim.duplicate or claim.done else None
            )
            await session.commit()
            return record_id, settled
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def _hints(self, owner_user_id: UUID):
        session = await self._session()
        try:
            return await ledger.load_hints(session, owner_user_id)
        finally:
            await session.close()

    async def _update(self, owner_user_id: UUID, record_id: UUID, values: dict[str, Any]) -> dict[str, Any]:
        session = await self._session()
        try:
            record = await ledger.get_record(session, owner_user_id, record_id)
            if record is None:
                raise IntakeError("受付記録が見つかりません", status_code=404)
            # Docs委譲完了・保留・訂正で保存先のメタ情報を置き換えても取得記録は残す。
            posts = (record.destination_meta_json or {}).get("x_posts")
            if posts and "destination_meta_json" in values:
                values["destination_meta_json"] = {"x_posts": posts, **values["destination_meta_json"]}
            for key, value in values.items():
                setattr(record, key, value)
            record.updated_at = datetime.utcnow()
            payload = ledger.serialize(record)
            await session.commit()
            return payload
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def _mark_failed(self, owner_user_id: UUID, record_id: UUID, exc: Exception) -> dict[str, Any]:
        return await self._update(owner_user_id, record_id, {
            "status": "failed", "review_reason": "processing_failed",
            "reason": f"処理に失敗しました（{type(exc).__name__}）。原本は保存しています。",
        })

    async def _apply(
        self,
        owner_user_id: UUID,
        record_id: UUID,
        item: IntakeItem,
        result: Classification,
        *,
        delegate_docs: bool,
        confirmed: bool = False,
        options: dict[str, Any] | None = None,
    ) -> ItemOutcome:
        if x_posts.has_media(item.x_posts):
            if confirmed and result.route_kind != "docs":
                raise IntakeError("メディア付きX投稿の保存先は登録済みDocs倉庫のみです", status_code=400)
            result = Classification(
                "docs", 1.0, "メディア付きX投稿", extracted_text=item.source,
                task_candidates=result.task_candidates,
            )
        values: dict[str, Any] = {
            "route_kind": result.route_kind,
            "sub_kind": result.sub_kind,
            "confidence": float(result.confidence),
            "model_used": result.model_used,
            "reason": result.reason[:1000],
            "extracted_text": result.extracted_text if item.x_posts else result.extracted_text[:20_000],
            "task_candidates_json": result.task_candidates,
        }
        if not confirmed and result.confidence < ledger.CONFIDENCE_THRESHOLD:
            meta = {"proposal": self._proposal(result)}
            values.update(status="needs_review", review_reason=result.review_reason or "low_confidence",
                          destination_meta_json=meta, destination_id="", destination_url="",
                          destination_label="要確認")
            return ItemOutcome(await self._update(owner_user_id, record_id, values), item=item)
        if result.route_kind == "docs" and delegate_docs:
            values.update(status="processing", review_reason="")
            record = await self._update(owner_user_id, record_id, values)
            return ItemOutcome(record, delegate_docs=True, item=item)
        handler = {
            "finance_receipt": self._to_finance,
            "person": self._to_person,
            "contract": self._to_contract,
            "purchase": self._to_purchase,
            "files": self._to_files,
            "docs": self._to_docs,
        }[result.route_kind]
        dispatched = await handler(owner_user_id, record_id, item, result, options or {})
        values.update(dispatched)
        values.setdefault("review_reason", "")
        values.setdefault("status", "routed")
        return ItemOutcome(await self._update(owner_user_id, record_id, values), item=item)

    @staticmethod
    def _proposal(result: Classification) -> dict[str, Any]:
        proposal: dict[str, Any] = {"route_kind": result.route_kind, "sub_kind": result.sub_kind}
        if result.receipt:
            proposal["receipt"] = result.receipt
        if result.persons:
            proposal["persons"] = result.persons
        if result.contract:
            proposal["contract"] = result.contract
        if result.purchase:
            proposal["purchase"] = result.purchase
        return proposal

    # ---- 保存先 ----------------------------------------------------------

    async def _to_finance(self, owner_user_id, record_id, item, result, options) -> dict[str, Any]:
        receipt = {**(result.receipt or {}), **(options.get("receipt") or {})}
        session = await self._session()
        try:
            stored = await files_bridge.store_user_file(
                session, owner_user_id, data=item.data, filename=item.filename or f"receipt-{record_id.hex}.txt",
                mime=item.mime, sha256=ledger.sha256_bytes(item.data), folder=files_bridge.RECEIPT_FOLDER,
            )
            candidate = await save_candidate(
                session, owner_user_id, record_id=record_id, source_ref=stored.entry_id,
                sha256=ledger.sha256_bytes(item.data), mime=item.mime, byte_size=len(item.data),
                receipt=receipt, text=result.extracted_text, model_used=result.model_used, review_reasons=[],
            )
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
        outcome = await self.finance.register(
            owner_user_id, record_id=record_id, source_ref=stored.entry_id,
            sha256=ledger.sha256_bytes(item.data), mime=item.mime, byte_size=len(item.data),
            receipt=receipt, duplicate_confirmed=bool(options.get("duplicate_confirmed")),
        )
        meta = dict(outcome.meta)
        meta.update(candidate_ref=str(candidate), files_path=stored.rel_path)
        if outcome.entry_ref:
            meta["entry_ref"] = outcome.entry_ref
        meta["document_archive"] = await self._archive_document(owner_user_id, item)
        return {
            "destination_id": outcome.entry_ref or str(candidate),
            "destination_url": "#/personal/finance",
            "destination_label": (
                f"家計台帳: {outcome.label}" if not outcome.needs_review else f"家計の確認待ち: {outcome.label}"
            )[:300],
            "destination_meta_json": meta,
            "status": "needs_review" if outcome.needs_review else "routed",
            "review_reason": outcome.review_reason,
        }

    async def _archive_document(self, owner_user_id: UUID, item: IntakeItem) -> dict[str, Any]:
        """スキャン書類の保存先があれば既存の書類取り込みにも残す（失敗しても台帳は残す）。"""

        if self.storage is None or item.kind not in {"image", "pdf"}:
            return {"status": "not_applicable"}
        session = await self._session()
        try:
            archive = await docs_bridge.personal_archive_node_id(session, owner_user_id)
            if archive is None:
                return {"status": "no_archive"}
            await session.rollback()  # 読取だけのtransactionを、認識を待つ前に終える。
            upload_id = await docs_bridge.stage_original(
                self.storage, owner_user_id, data=item.data, filename=item.filename, mime=item.mime
            )
            opened = await docs_bridge.run_docs_ingest(
                session, config=self.config, storage=self.storage, plan_llm_factory=None,
                owner_user_id=owner_user_id, source=item.note, upload_ids=[upload_id],
                target_node_id=archive, require_private_document=True,
                plan_session_factory=self._session,
            )
            return {"status": "stored", "node_id": opened["open_node_id"]}
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            logger.warning("document archive copy failed", exc_info=True)
            return {"status": "failed", "error": type(exc).__name__}
        finally:
            await session.close()

    async def _to_person(self, owner_user_id, record_id, item, result, options) -> dict[str, Any]:
        persons = result.persons
        action = str(options.get("person_action") or "")
        person_id = options.get("person_id")
        saved: list[dict[str, Any]] = []
        candidates: list[dict[str, str]] = []
        review_reason = ""
        session = await self._session()
        try:
            for index, person in enumerate(persons):
                outcome = await people_service.upsert_person(
                    session, owner_user_id, person, record_id=record_id,
                    source_label=str(options.get("source_label") or "clip_ingest"),
                    original_url=ledger.original_url(record_id),
                    action=action if index == 0 else "", person_id=person_id if index == 0 else None,
                )
                if outcome.needs_review:
                    review_reason = review_reason or outcome.review_reason
                    candidates = candidates or outcome.candidates
                    continue
                entity = outcome.entity
                summary = people_service.person_summary(entity)
                summary["created"] = outcome.created
                try:
                    async with session.begin_nested():
                        people_parent = await docs_bridge.ensure_personal_ledger_section(
                            session, owner_user_id, "people"
                        )
                        summary["docs_node_id"] = await people_service.link_contact_node(
                            session, owner_user_id, entity, parent=people_parent, memo=person.get("memo", ""),
                        )
                except Exception:  # noqa: BLE001 - Docs連携は人物記録を妨げない
                    logger.warning("contact node link failed", exc_info=True)
                saved.append({key: summary[key] for key in
                              ("id", "name", "company", "role", "relation", "channels", "docs_node_id", "created")})
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            raise IntakeError(str(exc), status_code=404) from exc
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
        meta: dict[str, Any] = {"people": saved}
        if candidates:
            meta["person_candidates"] = candidates
            meta["pending_persons"] = persons
        first = saved[0] if saved else None
        docs_node = first.get("docs_node_id") if first else None
        if docs_node:
            meta["docs_node_id"] = docs_node
        return {
            "destination_id": first["id"] if first else "",
            "destination_url": f"#/docs/{docs_node}" if docs_node else "",
            "destination_label": (
                "人物: " + "、".join(f"{p['name']}（{p['company']}）" if p["company"] else p["name"] for p in saved)
                if saved else "人物の確認待ち"
            )[:300],
            "destination_meta_json": meta,
            "status": "needs_review" if review_reason or not saved else "routed",
            "review_reason": review_reason or ("" if saved else "person_name_missing"),
        }

    async def _to_contract(self, owner_user_id, record_id, item, result, options) -> dict[str, Any]:
        text = result.extracted_text or (item.data.decode("utf-8", "replace") if item.kind == "text" else item.note)
        info = {**extract_contract(text), **(result.contract or {})}
        title = info.get("title") or info.get("provider") or item.filename or "契約・サブスク"
        desc = result.summary or " ".join(text.split())[:300]
        field_values = {
            "契約先": info.get("provider", ""),
            "料金": info.get("price", ""),
            "更新日": info.get("renewal_date", ""),
            "解約条件": info.get("cancellation_terms", ""),
        }
        memo_lines = [line.strip() for line in text.splitlines() if line.strip()][:10]
        memo_lines.append(f"原本: {ledger.original_url(record_id)}")
        session = await self._session()
        try:
            node_id = await docs_bridge.create_or_update_ledger_entry(
                session,
                owner_user_id,
                section="contracts",
                title=title,
                description=desc,
                supertag_fn=docs_bridge.ensure_contract_supertag,
                field_values=field_values,
                memo_lines=memo_lines,
            )
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
        return {
            "destination_id": node_id,
            "destination_url": f"#/docs/{node_id}",
            "destination_label": f"契約・サブスク: {title}"[:300],
            "destination_meta_json": {"docs_node_id": node_id, "section": "contracts", "contract": info},
        }

    async def _to_purchase(self, owner_user_id, record_id, item, result, options) -> dict[str, Any]:
        text = result.extracted_text or (item.data.decode("utf-8", "replace") if item.kind == "text" else item.note)
        info = {**extract_purchase(text), **(result.purchase or {})}
        title = info.get("title") or item.filename or "購入品・家電"
        desc = result.summary or " ".join(text.split())[:300]
        field_values = {
            "購入日": info.get("purchase_date", ""),
            "価格": info.get("price", ""),
            "保証期限": info.get("warranty_until", ""),
        }
        memo_lines = [line.strip() for line in text.splitlines() if line.strip()][:10]
        memo_lines.append(f"原本: {ledger.original_url(record_id)}")
        session = await self._session()
        try:
            node_id = await docs_bridge.create_or_update_ledger_entry(
                session,
                owner_user_id,
                section="purchases",
                title=title,
                description=desc,
                supertag_fn=docs_bridge.ensure_purchase_supertag,
                field_values=field_values,
                memo_lines=memo_lines,
            )
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
        return {
            "destination_id": node_id,
            "destination_url": f"#/docs/{node_id}",
            "destination_label": f"購入品・家電: {title}"[:300],
            "destination_meta_json": {"docs_node_id": node_id, "section": "purchases", "purchase": info},
        }

    async def _to_files(self, owner_user_id, record_id, item, result, options) -> dict[str, Any]:
        text = result.extracted_text
        if not text and item.kind == "pdf":
            text = pdf_text(item.data)
        summary = (
            result.summary
            or " ".join(text.split())[:200]
            or item.note[:200]
            or file_fallback_summary(item.filename, item.mime, len(item.data))
        )
        name = item.filename or f"{record_id.hex}.bin"
        tags = ["クリップ受付", item.kind] + (["書類"] if result.sub_kind == "document" else [])
        session = await self._session()
        try:
            stored = await files_bridge.store_user_file(
                session, owner_user_id, data=item.data, filename=name, mime=item.mime,
                sha256=ledger.sha256_bytes(item.data),
            )
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
        meta: dict[str, Any] = {
            "files_path": stored.rel_path,
            "workspace_file_id": str(stored.entry_id),
            "tags": tags,
            "summary": summary,
        }
        if result.sub_kind == "document":
            meta["document_archive"] = await self._archive_document(owner_user_id, item)
        return {
            "destination_id": str(stored.entry_id),
            "destination_url": "#/files",
            "destination_label": f"Files: {stored.rel_path}"[:300],
            "destination_meta_json": meta,
        }

    async def _to_docs(self, owner_user_id, record_id, item, result, options) -> dict[str, Any]:
        from ..clip_ingest.models import ClipIngestError, ClipIngestNeedsReviewError
        from ..docs_ingest_service import DocsIngestUnavailableError

        if self.storage is None and item.kind != "text":
            raise IntakeError("添付の取り込み領域がありません", status_code=503)
        session = await self._session()
        try:
            upload_ids: list[str] = []
            source = item.source
            if item.kind != "text":
                upload_ids = [await docs_bridge.stage_original(
                    self.storage, owner_user_id, data=item.data, filename=item.filename, mime=item.mime
                )]
                if item.kind == "audio" and result.extracted_text:
                    source = f"{source}\n{result.extracted_text}".strip()
            if item.directive:
                source = (
                    "再試行時の追加指示（原本には含めず、文章作成の指示として扱う）:\n"
                    f"{item.directive[:4000]}\n\n---\n原本:\n{source}"
                )
            opened = await docs_bridge.run_docs_ingest(
                session, config=self.config, storage=self.storage, plan_llm_factory=self.plan_llm_factory,
                owner_user_id=owner_user_id, source=source, upload_ids=upload_ids,
                fetch_source=item.fetch_source,
                posts=item.x_posts,
                original_source=item.data.decode("utf-8", "replace") if item.x_posts else None,
                quality=str(options.get("quality") or "auto"),
                is_retry=bool(options.get("is_retry")),
                plan_session_factory=self._session,
            )
        except ClipIngestNeedsReviewError as exc:
            await session.rollback()
            return self._docs_needs_review_result(result, review_reason=exc.review_reason, reason=str(exc))
        except ClipIngestError as exc:
            await session.rollback()
            return self._docs_needs_review_result(
                result,
                review_reason="docs_routing_unavailable",
                reason=str(exc),
            )
        except (DocsIngestUnavailableError, RuntimeError) as exc:
            await session.rollback()
            return self._docs_needs_review_result(
                result,
                review_reason="llm_compose_failed",
                reason=f"文章生成LLMを利用できなかったため、Docsへ原文保存せず受付台帳の「要確認」に保留しました（{exc}）",
            )
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
        return self.docs_destination(opened)

    def _docs_needs_review_result(
        self,
        result: Classification,
        *,
        review_reason: str,
        reason: str,
    ) -> dict[str, Any]:
        return {
            "destination_id": "",
            "destination_url": "",
            "destination_label": "要確認",
            "destination_meta_json": {
                "proposal": self._proposal(result),
                "docs_needs_review": True,
                "review_reason": review_reason,
            },
            "status": "needs_review",
            "review_reason": review_reason[:120],
            "reason": str(reason)[:1000],
        }

    @staticmethod
    def docs_destination(opened: dict[str, Any]) -> dict[str, Any]:
        node_id = str(opened.get("open_node_id") or "")
        return {
            "destination_id": node_id,
            "destination_url": f"#/docs/{node_id}" if node_id else "",
            "destination_label": f"Docs: {opened.get('open_node_title') or opened.get('target_label') or ''}"[:300],
            "destination_meta_json": {"action": opened.get("action", ""), "target_label": opened.get("target_label", "")},
        }

    async def complete_docs(
        self, owner_user_id: UUID, record_ids: list[str], opened: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """既存取り込みが成功した後に、任せた行の行き先を確定する。"""

        values = self.docs_destination(opened)
        values.update(status="routed", review_reason="")
        return [await self._update(owner_user_id, UUID(value), dict(values)) for value in record_ids]

    async def hold_docs_review(
        self, owner_user_id: UUID, record_ids: list[str], *, review_reason: str, reason: str
    ) -> list[dict[str, Any]]:
        """Docs分類・文章生成が確定できなかった行を、Docs Inboxへ保存せず要確認に残す。"""

        values = {
            "status": "needs_review",
            "review_reason": str(review_reason or "docs_needs_review")[:120],
            "reason": str(reason or "分類・文章生成を完了できなかったため要確認に残しました")[:1000],
            "destination_id": "",
            "destination_url": "",
            "destination_label": "要確認",
            "destination_meta_json": {
                "docs_needs_review": True,
                "review_reason": str(review_reason or "docs_needs_review")[:120],
            },
        }
        return [await self._update(owner_user_id, UUID(value), dict(values)) for value in record_ids]

    async def fail_docs(self, owner_user_id: UUID, record_ids: list[str], exc: Exception) -> None:
        for value in record_ids:
            await self._mark_failed(owner_user_id, UUID(value), exc)

    async def list_targets(self, owner_user_id: UUID) -> dict[str, Any]:
        """単一クリップ受付の振り分け先一覧を返す（Inbox・fallbackは含めない）。"""

        from ..clip_ingest.models import ClipIngestError
        from ..clip_ingest.targets import load_targets

        session = await self._session()
        try:
            try:
                targets = await load_targets(session, owner_user_id, writable_only=True)
            except ClipIngestError:
                targets = []
        finally:
            await session.close()

        docs_targets = [
            {
                "node_id": str(target.node_id),
                "label": target.label,
                "breadcrumb": list(target.breadcrumb),
                "routing_hint": target.routing_hint,
            }
            for target in targets
        ]
        routes = [
            {"route_kind": "finance_receipt", "label": "家計簿（レシート・領収書・請求書）"},
            {"route_kind": "person", "label": "個人台帳＞人物（知人・名刺）"},
            {"route_kind": "contract", "label": "個人台帳＞契約・サブスク"},
            {"route_kind": "purchase", "label": "個人台帳＞購入品・家電"},
            {"route_kind": "docs", "label": "Docs倉庫（記事・URL・技術メモ）", "docs_target_count": len(docs_targets)},
            {"route_kind": "files", "label": "Files（書類・その他ファイル）"},
        ]
        return {
            "routes": routes,
            "docs_targets": docs_targets,
            "fallback_policy": "needs_review",
        }

    async def retry(
        self,
        owner_user_id: UUID,
        record_id: UUID,
        *,
        quality: str = "high",
        note: str = "",
    ) -> dict[str, Any]:
        """保存済みの原本で再分類・再振り分けを実行し、保存結果の実在を検証する。

        ``note`` は再試行ごとの追加指示としてだけ使い、原本・台帳の
        ``source_text``・訂正学習には混ぜない。既に保存が確定した記録は
        二重タップや応答消失後の再送でも再処理しない。
        """

        from ...memory.models.knowledge import KnowledgeNode

        session = await self._session()
        try:
            record = await ledger.get_record(session, owner_user_id, record_id)
            if record is None:
                raise IntakeError("受付記録が見つかりません", status_code=404)
            if record.status in {"routed", "corrected"} and (record.destination_id or "").strip():
                return ledger.serialize(record)
            data = ledger.read_original(record)
            stored_note = "" if record.item_kind == "text" else record.source_text or ""
            item = IntakeItem(
                data=data,
                filename=record.original_filename,
                mime=record.original_mime,
                note=stored_note,
                kind=record.item_kind,
                x_posts=(record.destination_meta_json or {}).get("x_posts", []),
                retry_instruction=note.strip()[:4000],
            )
            source_label = record.source_label
        finally:
            await session.close()

        async with self.model_opener(
            self.config, self.plan_llm_factory, user_id=owner_user_id,
        ) as model:
            classifier = IntakeClassifier(model, ocr=self.ocr)
            await self._expand(owner_user_id, record_id, item)
            hints = await self._hints(owner_user_id)
            result = await classifier.classify(item, hints)
            outcome = await self._apply(
                owner_user_id,
                record_id,
                item,
                result,
                delegate_docs=False,
                options={
                    "quality": quality if quality in {"auto", "high"} else "high",
                    "source_label": source_label,
                    "is_retry": True,
                },
            )

        updated = outcome.record
        if updated.get("status") == "routed" and updated.get("route_kind") in {"docs", "contract", "purchase"}:
            dest_id = str(updated.get("destination_id") or "").strip()
            verified = False
            if dest_id:
                session = await self._session()
                try:
                    node = await session.get(KnowledgeNode, UUID(dest_id))
                    verified = node is not None and node.archived_at is None
                except ValueError:
                    verified = False
                finally:
                    await session.close()
            if not verified:
                updated = await self._update(
                    owner_user_id,
                    record_id,
                    {
                        "status": "needs_review",
                        "review_reason": "verification_failed",
                        "reason": "保存先Docsノードの再読取を確認できなかったため、要確認に保留しました。",
                        "destination_id": "",
                        "destination_url": "",
                        "destination_label": "要確認",
                    },
                )
        return updated

    async def link_aoidots(
        self, owner_user_id: UUID, record_id: UUID, chat_id: str,
    ) -> dict[str, Any]:
        """AoiDots依頼のチャットを記録に紐付ける（保存完了とは混同しない）。"""

        session = await self._session()
        try:
            record = await ledger.get_record(session, owner_user_id, record_id)
            if record is None:
                raise IntakeError("受付記録が見つかりません", status_code=404)
            meta = dict(record.destination_meta_json or {})
            meta["aoidots_chat_id"] = str(chat_id)
            meta["aoidots_requested_at"] = datetime.utcnow().isoformat()
        finally:
            await session.close()
        return await self._update(owner_user_id, record_id, {"destination_meta_json": meta})

    # ---- 訂正・タスク化 ----------------------------------------------------

    async def correct(
        self,
        owner_user_id: UUID,
        record_id: UUID,
        *,
        route_kind: str = "",
        sub_kind: str = "",
        note: str = "",
        receipt: dict[str, Any] | None = None,
        person: dict[str, Any] | None = None,
        person_action: str = "",
        person_id: UUID | None = None,
        duplicate_confirmed: bool = False,
    ) -> dict[str, Any]:
        session = await self._session()
        try:
            record = await ledger.get_record(session, owner_user_id, record_id)
            if record is None:
                raise IntakeError("受付記録が見つかりません", status_code=404)
            previous = ledger.serialize(record)
            data = ledger.read_original(record)
            stored_note = "" if record.item_kind == "text" else record.source_text or ""
            item = IntakeItem(
                data=data, filename=record.original_filename, mime=record.original_mime,
                note="\n".join(part for part in (stored_note, note) if part), kind=record.item_kind,
            )
            extracted = record.extracted_text or ""
            history = list(record.correction_history_json or [])
            source_label = record.source_label
        finally:
            await session.close()

        requested_route = (route_kind or previous["route_kind"] or "").strip()
        target = ROUTE_ALIASES.get(requested_route)
        if target is None:
            raise IntakeError("振り分け先が不正です")
        sub = SUB_KIND_ALIASES.get(sub_kind, "") if sub_kind else ""
        if sub_kind and not sub:
            raise IntakeError("sub_kind が不正です")
        if person_action and person_action not in {"create", "merge"}:
            raise IntakeError("person_action は create か merge です")
        if person_action == "merge" and person_id is None:
            raise IntakeError("merge には person_id が必要です")
        if not sub and target == previous["route_kind"]:
            sub = previous["sub_kind"]

        result = Classification(
            target, 1.0, "利用者の訂正", sub_kind=sub, model_used="user",
            extracted_text=extracted or (data.decode("utf-8", "replace") if item.kind == "text" else ""),
        )
        meta = previous["destination_meta"]
        item.x_posts = meta.get("x_posts", [])
        proposal = meta.get("proposal") or {}
        text = "\n".join(part for part in (item.note, result.extracted_text) if part)
        if target == "finance_receipt":
            if not result.extracted_text and item.kind == "image":
                result.extracted_text = self.ocr(data)
                text = result.extracted_text
            result.receipt = {
                **(receipt_from_text(text)),
                **(proposal.get("receipt") or meta.get("receipt") or {}),
                **{key: value for key, value in (receipt or {}).items() if value not in (None, "")},
            }
        elif target == "person":
            pending = proposal.get("persons") or meta.get("pending_persons") or extract_persons(text)[0]
            if person:
                base = dict(pending[0]) if pending else {"memo": text[:2000]}
                base.update({key: value for key, value in person.items() if value not in (None, "", [])})
                pending = [base, *pending[1:]]
            result.persons = list(pending)
            if not result.persons:
                raise IntakeError("人物名を指定してください（person.name）")
        elif target == "contract":
            result.contract = proposal.get("contract") or extract_contract(text)
        elif target == "purchase":
            result.purchase = proposal.get("purchase") or extract_purchase(text)
        result.task_candidates = previous["task_candidates"] or extract_task_candidates(text)

        outcome = await self._apply(
            owner_user_id, record_id, item, result, delegate_docs=False, confirmed=True,
            options={
                "receipt": receipt or {}, "person_action": person_action, "person_id": person_id,
                "duplicate_confirmed": duplicate_confirmed, "source_label": source_label,
            },
        )

        # 保存先への再振り分けが成功した後にだけ、旧人物メモを外す（失敗時のデータ消失を防ぐ）。
        if previous["route_kind"] == "person" and target != "person" and outcome.record["status"] == "routed":
            session = await self._session()
            try:
                await people_service.remove_record_note(session, owner_user_id, record_id)
                await session.commit()
            except Exception:
                await session.rollback()
                logger.warning("failed to remove previous person note after correction", exc_info=True)
            finally:
                await session.close()

        history.append({
            "at": datetime.utcnow().isoformat(),
            "from_route": previous["route_kind"],
            "to_route": target,
            "learned": True,
            "from": {key: previous[key] for key in
                     ("route_kind", "sub_kind", "destination_id", "destination_label", "status", "confidence")},
            "to": {"route_kind": target, "sub_kind": result.sub_kind},
            "note": note[:500],
        })
        updates: dict[str, Any] = {"correction_history_json": history[-50:]}
        if outcome.record["status"] == "routed":
            updates["status"] = "corrected"
        record_payload = await self._update(owner_user_id, record_id, updates)

        # 保存先を変えた、または利用者が確定した内容を次回の判定に使う。
        session = await self._session()
        try:
            hints = ledger.derive_hints(
                filename=item.filename, mime=item.mime,
                note=item.note if item.kind != "text" else "", extracted=result.extracted_text,
            )
            await ledger.record_hints(
                session, owner_user_id=owner_user_id, hints=hints, route_kind=target,
                sub_kind="", source_record_id=record_id,
            )
            await session.commit()
        except Exception:
            await session.rollback()
            logger.warning("failed to store intake hints", exc_info=True)
        finally:
            await session.close()
        return record_payload

    async def create_task(self, owner_user_id: UUID, record_id: UUID, *, index: int = 0,
                          project_id: str = "") -> tuple[dict[str, Any], str]:
        from ..task_management_service import TaskManagementError, TaskManagementService

        session = await self._session()
        try:
            record = await ledger.get_record(session, owner_user_id, record_id)
            if record is None:
                raise IntakeError("受付記録が見つかりません", status_code=404)
            candidates = [dict(value) for value in (record.task_candidates_json or [])]
            if not 0 <= index < len(candidates):
                raise IntakeError("タスク候補がありません", status_code=404)
            candidate = candidates[index]
            if candidate.get("task_id") or candidate.get("created_task_id"):
                return ledger.serialize(record), str(candidate.get("task_id") or candidate.get("created_task_id"))
            end_at = None
            if candidate.get("due_date"):
                try:
                    end_at = datetime.fromisoformat(f"{candidate['due_date']}T23:59:00")
                except ValueError:
                    end_at = None
            try:
                task = await TaskManagementService().create_task(
                    session,
                    user_id=owner_user_id,
                    title=candidate["title"],
                    description=(
                        f"クリップ取り込みから作成\n原本: {ledger.original_url(record_id)}\n"
                        f"{candidate.get('source_line', '')}"
                    ),
                    project_id=UUID(str(project_id)) if project_id else None,
                    end_at=end_at,
                    task_metadata={"clip_intake_record_id": str(record_id)},
                )
            except (TaskManagementError, ValueError, PermissionError) as exc:
                raise IntakeError(f"タスクを作成できません: {exc}", status_code=409) from exc
            task_id = str(task["id"])
            candidate["task_id"] = task_id
            candidate["created_task_id"] = task_id
            candidates[index] = candidate
            record = await ledger.get_record(session, owner_user_id, record_id)
            record.task_candidates_json = candidates
            record.updated_at = datetime.utcnow()
            result = ledger.serialize(record)
            await session.commit()
            return result, task_id
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


__all__ = ["IntakeBatch", "IntakeError", "IntakeService", "ItemOutcome", "receipt_label"]
