"""CrowdWorks の案件・受注の操作(``OperationsService`` に足す。個人版だけ)。"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from sqlalchemy import and_, delete, select
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from ...memory.models.operations import CrowdWorksScanItem
from ...memory.models import (
    ApplicationDraft,
    EngagementOpportunity,
    ExternalAction,
    ExternalConnection,
    OpportunityEvaluation,
)
from ...services.marketplace.crowdworks_scan_records import opportunity_reward_terms
from ...services.marketplace.crowdworks_brief import crowdworks_brief_status
from ...services.marketplace.crowdworks_deadline import (
    _deadline_state,
    DELIVERY_SOURCE_LISTING,
    apply_delivery_deadline,
    crowdworks_deadline,
    crowdworks_delivery_deadline,
)
from ...services.marketplace.crowdworks_requirements import classify_missing_requirements


_REWARD = re.compile(
    r"(?P<kind>固定報酬制|時間単価制)\s*(?P<range>[\d,]+\s*円(?:\s*[〜～~]\s*[\d,]+\s*円)?)"
)
_DELIVERY = re.compile(r"納品希望日\s*(?P<date>20\d{2}年\s*\d{1,2}月\s*\d{1,2}日)")
_HEADER_CHARS = 6000


class _Ops:
    """``operations_service`` は自分の組み立て中にこの module を読むため、名前は実行時に引く。"""

    def __getattr__(self, name: str):
        from ...services import operations_service

        return getattr(operations_service, name)


ops = _Ops()


_CROWDWORKS_DETAIL_RETRY_ATTEMPT_LIMIT = 3


def _crowdworks_detail_retry_priority(
    metadata: Mapping[str, Any],
    *,
    min_expected_profit: float,
    min_profit_per_hour: float,
) -> int:
    """Prioritize deadline refreshes only when stored economics meet policy."""

    deadline_unverified = (
        metadata.get("deadline_status") == "unverified"
        or metadata.get("screening_status") == "deadline_unverified"
    )
    profit = metadata.get("expected_profit")
    profit_per_hour = metadata.get("expected_profit_per_hour")
    if (
        deadline_unverified
        and isinstance(profit, (int, float))
        and not isinstance(profit, bool)
        and math.isfinite(float(profit))
        and float(profit) >= min_expected_profit
        and isinstance(profit_per_hour, (int, float))
        and not isinstance(profit_per_hour, bool)
        and math.isfinite(float(profit_per_hour))
        and float(profit_per_hour) >= min_profit_per_hour
    ):
        return 0
    return 1


def _is_crowdworks_url(value: Any) -> bool:
    try:
        host = (urlsplit(str(value or "")).hostname or "").casefold()
    except ValueError:
        return False
    return host in {"crowdworks.jp", "www.crowdworks.jp"}


def _is_crowdworks_opportunity(connection: Any, opportunity: EngagementOpportunity) -> bool:
    snapshot = opportunity.source_snapshot_json if isinstance(opportunity.source_snapshot_json, dict) else {}
    return (
        getattr(connection, "provider_key", None) == "crowdworks"
        or snapshot.get("provider") == "crowdworks"
        or _is_crowdworks_url(opportunity.source_url)
    )


def _crowdworks_opportunity_projection(row: EngagementOpportunity, payload: dict[str, Any], evaluation=None) -> dict[str, Any]:
    parsed = urlsplit(str(row.source_url or ""))
    if (parsed.hostname or "").casefold() not in {"crowdworks.jp", "www.crowdworks.jp"}:
        return payload

    deadline_at, deadline_status = crowdworks_deadline(
        source_snapshot=row.source_snapshot_json,
        source_text=row.source_text,
        captured_at=row.created_at,
        now=datetime.now(timezone.utc),
    )
    metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    qa_status = metadata.get("application_qa_status")
    qa = metadata.get("application_qa")
    if qa_status is None and isinstance(qa, dict):
        qa_status = qa.get("status")
    qa_matches_proposal = bool(
        isinstance(qa, dict)
        and qa_status == "passed"
        and evaluation is not None
        and qa.get("evaluation_id") == str(evaluation.id)
        and qa.get("draft_id") == metadata.get("application_draft_id")
        and qa.get("draft_version") == metadata.get("application_draft_version")
        and qa.get("draft_hash") == metadata.get("application_draft_hash")
    )
    stage = str(metadata.get("workflow_stage") or "").upper()
    candidate_stage = stage in {"INGESTED", "EVALUATED", "APPLICATION_PROPOSED"}
    missing = (
        list(evaluation.missing_requirements or [])
        if evaluation is not None and isinstance(evaluation.missing_requirements, (list, tuple))
        else ["不足要件の評価を確認できません"]
        if candidate_stage and stage != "INGESTED"
        else []
    )
    requirement_classification = classify_missing_requirements(missing, brief_text=row.source_text)
    blocking_requirements = requirement_classification["blocking"]
    clarification_questions = requirement_classification["clarifiable"]
    qa_matches_proposal = qa_matches_proposal and (
        not clarification_questions
        or (isinstance(qa, dict) and qa.get("clarification_questions_hash") == ops.sha256_json(clarification_questions))
    )
    if clarification_questions and isinstance(payload.get("drafts"), list):
        matching_draft = next((
            draft for draft in payload["drafts"]
            if isinstance(draft, dict) and draft.get("id") == metadata.get("application_draft_id")
        ), None)
        qa_matches_proposal = qa_matches_proposal and bool(
            matching_draft
            and isinstance(matching_draft.get("message"), str)
            and all(question in matching_draft["message"] for question in clarification_questions)
        )
    payload["deadline_at"] = deadline_at
    payload["deadline_status"] = deadline_status
    snapshot = row.source_snapshot_json if isinstance(row.source_snapshot_json, dict) else {}
    brief_status = crowdworks_brief_status(snapshot, row.source_text)
    payload["brief_evidence_status"] = brief_status
    payload["application_qa_status"] = qa_status
    def safe_route_projection(value: Any) -> dict[str, str] | None:
        if not isinstance(value, dict):
            return None
        model = value.get("model")
        fallback = value.get("route_fallback", "none")
        if (
            not isinstance(model, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model) is None
            or not isinstance(fallback, str)
            or fallback not in {"none", "luna"}
        ):
            return None
        return {"route_model": model, "route_fallback": fallback}

    model_routes = metadata.get("model_routes")
    model_routes = model_routes if isinstance(model_routes, dict) else {}
    application_qa = metadata.get("application_qa")
    application_qa = application_qa if isinstance(application_qa, dict) else {}
    payload["application_generation_route"] = safe_route_projection(
        model_routes.get("application")
    )
    payload["application_qa_route"] = safe_route_projection(
        application_qa.get("reviewer_route")
    )
    payload["blocking_requirement_count"] = len(blocking_requirements)
    payload["clarification_questions"] = clarification_questions
    approval_block_reason = None
    if candidate_stage:
        if deadline_status == "expired":
            payload["screening_status"] = "deadline_expired"
            approval_block_reason = "CrowdWorks掲載期限が終了しているため応募できません"
        elif deadline_status != "open":
            payload["screening_status"] = "deadline_unverified"
            approval_block_reason = "応募期限を確認できないため追加確認が必要です"
        elif brief_status != "complete":
            payload["screening_status"] = "brief_unverified"
            approval_block_reason = "案件詳細本文の完全性を確認できないため評価・応募案作成を保留しています"
        elif blocking_requirements:
            payload["screening_status"] = "requirements_incomplete"
            approval_block_reason = f"阻害要件が{len(blocking_requirements)}件残っているため応募できません"
        elif stage == "APPLICATION_PROPOSED" and not qa_matches_proposal:
            payload["screening_status"] = "application_qa_unverified"
            approval_block_reason = "応募案の独立AIレビューが確認できないため承認できません"
        elif clarification_questions:
            payload["screening_status"] = "clarifications_required"
        if approval_block_reason:
            payload["screening_reason"] = approval_block_reason
    payload["approval_available"] = bool(
        stage == "APPLICATION_PROPOSED"
        and str(metadata.get("external_action_status") or "").lower() == "proposed"
        and deadline_status == "open"
        and brief_status == "complete"
        and not blocking_requirements
        and qa_matches_proposal
    )
    payload["approval_block_reason"] = approval_block_reason
    return payload


class CrowdWorksKernel:
    """``OperationsService`` の CrowdWorks の部分。"""

    async def _crowdworks_retry_children_exist(self, session: Any, opportunity_id: UUID) -> bool:
        # An Evaluation does not make a listing immutable: legacy records can
        # still lack verified deadlines or a complete brief. Drafts and Actions
        # are downstream user-facing bindings and must remain untouched.
        for model in (ApplicationDraft, ExternalAction):
            child_id = await self._scalar(
                session,
                select(model.id).where(model.opportunity_id == opportunity_id).limit(1),
            )
            if child_id is not None:
                return True
        return False

    async def _crowdworks_detail_retry_target(
        self,
        session: Any,
        actor: Any,
        opportunity: EngagementOpportunity,
        *,
        connection_id: UUID | str,
        max_attempts: int,
    ) -> tuple[bool, int]:
        owner_id = ops._actor_id(actor)
        connection_uuid = ops._as_uuid(connection_id, "connection_id")
        connection = await self._get_or_404(session, ExternalConnection, connection_uuid, "connection_id")
        await self._assert_entity_access(session, actor, connection, permission="write")
        if (
            connection.owner_user_id != owner_id
            or connection.provider_key != "crowdworks"
            or opportunity.owner_user_id != owner_id
            or opportunity.connection_id != connection.id
            or opportunity.project_id != connection.project_id
            or opportunity.status != "open"
        ):
            return False, 0
        snapshot = opportunity.source_snapshot_json if isinstance(opportunity.source_snapshot_json, dict) else {}
        metadata = opportunity.metadata_json if isinstance(opportunity.metadata_json, dict) else {}
        if snapshot.get("provider") != "crowdworks" and metadata.get("provider") != "crowdworks":
            return False, 0
        if not isinstance(opportunity.source_url, str) or not opportunity.source_url.startswith(
            "https://crowdworks.jp/public/jobs/"
        ):
            return False, 0
        deadline_snapshot = dict(snapshot)
        if isinstance(metadata.get("deadline_at"), str):
            deadline_snapshot["deadline_at"] = metadata["deadline_at"]
        _deadline_at, deadline_status = crowdworks_deadline(
            source_snapshot=deadline_snapshot,
            source_text=opportunity.source_text,
            captured_at=opportunity.created_at,
        )
        if (
            snapshot.get("detail_capture_status") == "complete"
            and crowdworks_brief_status(snapshot, opportunity.source_text) == "complete"
            and deadline_status != "unverified"
        ):
            return False, 0
        try:
            attempts = max(0, int(metadata.get("detail_retry_attempts") or 0))
        except (TypeError, ValueError):
            attempts = 0
        if attempts >= max_attempts or await self._crowdworks_retry_children_exist(session, opportunity.id):
            return False, attempts
        return True, attempts

    async def list_crowdworks_detail_retry_candidates(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        connection_id: UUID | str,
        source_urls: Sequence[str],
        max_attempts: int = 3,
        min_expected_profit: float = 5000.0,
        min_profit_per_hour: float = 2500.0,
    ) -> dict[str, dict[str, Any]]:
        """Select owner-bound, unprocessed legacy listings eligible for detail retry."""

        session = self._resolve_session(session)
        if actor is None:
            raise ops.OperationsValidationError("actor is required")
        if type(max_attempts) is not int or max_attempts < 1:
            raise ops.OperationsValidationError("max_attempts must be a positive integer")
        max_attempts = min(max_attempts, _CROWDWORKS_DETAIL_RETRY_ATTEMPT_LIMIT)
        if (
            type(min_expected_profit) not in (int, float)
            or not math.isfinite(float(min_expected_profit))
            or type(min_profit_per_hour) not in (int, float)
            or not math.isfinite(float(min_profit_per_hour))
        ):
            raise ops.OperationsValidationError("detail retry thresholds must be finite numbers")
        min_expected_profit = float(min_expected_profit)
        min_profit_per_hour = float(min_profit_per_hour)
        urls = list(dict.fromkeys(str(value) for value in source_urls if isinstance(value, str)))[:100]
        if not urls:
            return {}
        connection_uuid = ops._as_uuid(connection_id, "connection_id")
        connection = await self._get_or_404(session, ExternalConnection, connection_uuid, "connection_id")
        await self._assert_entity_access(session, actor, connection, permission="write")
        owner_id = ops._actor_id(actor)
        if connection.owner_user_id != owner_id or connection.provider_key != "crowdworks":
            return {}
        rows = await self._scalars(
            session,
            select(EngagementOpportunity)
            .where(
                EngagementOpportunity.owner_user_id == owner_id,
                EngagementOpportunity.connection_id == connection_uuid,
                EngagementOpportunity.project_id == connection.project_id,
                EngagementOpportunity.source_url.in_(urls),
                EngagementOpportunity.status == "open",
            )
            .order_by(EngagementOpportunity.created_at.asc(), EngagementOpportunity.id.asc())
            .limit(100),
        )
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            eligible, attempts = await self._crowdworks_detail_retry_target(
                session, actor, row, connection_id=connection_uuid, max_attempts=max_attempts
            )
            if eligible and row.source_url:
                metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
                result[row.source_url] = {
                    "opportunity_id": str(row.id),
                    "attempts": attempts,
                    "detail_priority": _crowdworks_detail_retry_priority(
                        metadata,
                        min_expected_profit=min_expected_profit,
                        min_profit_per_hour=min_profit_per_hour,
                    ),
                }
        return result

    async def begin_crowdworks_detail_retry(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        opportunity_id: UUID | str,
        connection_id: UUID | str,
        max_attempts: int = 3,
    ) -> int | None:
        """Atomically reserve one bounded read-only detail refresh attempt."""

        session = self._resolve_session(session)
        if actor is None:
            raise ops.OperationsValidationError("actor is required")
        if type(max_attempts) is not int or max_attempts < 1:
            raise ops.OperationsValidationError("max_attempts must be a positive integer")
        max_attempts = min(max_attempts, _CROWDWORKS_DETAIL_RETRY_ATTEMPT_LIMIT)
        opportunity = await self._get_or_404(
            session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True
        )
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        eligible, attempts = await self._crowdworks_detail_retry_target(
            session, actor, opportunity, connection_id=connection_id, max_attempts=max_attempts
        )
        if not eligible:
            return None
        attempt = attempts + 1
        metadata = dict(opportunity.metadata_json or {})
        evaluation_id = await self._scalar(
            session,
            select(OpportunityEvaluation.id)
            .where(OpportunityEvaluation.opportunity_id == opportunity.id)
            .order_by(OpportunityEvaluation.version.desc())
            .limit(1),
        )
        metadata["detail_retry_attempts"] = attempt
        metadata["detail_retry_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
        metadata["detail_retry_evaluation_id"] = (
            str(evaluation_id) if evaluation_id is not None else None
        )
        metadata.pop("detail_retry_last_error_code", None)
        opportunity.metadata_json = metadata
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="opportunity",
            entity_id=opportunity.id,
            event_type="opportunity.crowdworks_detail_retry_started",
            owner_user_id=opportunity.owner_user_id,
            project_id=opportunity.project_id,
            payload={"attempt": attempt, "attempt_limit": max_attempts},
        )
        await self._flush_commit(session)
        return attempt

    async def finish_crowdworks_detail_retry(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        opportunity_id: UUID | str,
        connection_id: UUID | str,
        attempt: int,
        listing: Any,
    ) -> bool:
        """Apply detail refreshes until a Draft or Action binds the opportunity."""

        session = self._resolve_session(session)
        if actor is None:
            raise ops.OperationsValidationError("actor is required")
        if type(attempt) is not int or not 1 <= attempt <= _CROWDWORKS_DETAIL_RETRY_ATTEMPT_LIMIT:
            raise ops.OperationsValidationError("attempt is outside the retry limit")
        opportunity = await self._get_or_404(
            session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True
        )
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        eligible, stored_attempts = await self._crowdworks_detail_retry_target(
            session, actor, opportunity, connection_id=connection_id, max_attempts=4
        )
        if not eligible or stored_attempts != attempt:
            await self._event(
                session,
                actor=actor,
                entity_type="opportunity",
                entity_id=opportunity.id,
                event_type="opportunity.crowdworks_detail_retry_deferred",
                owner_user_id=opportunity.owner_user_id,
                project_id=opportunity.project_id,
                payload={"attempt": int(attempt), "reason_code": "target_no_longer_eligible"},
            )
            await self._flush_commit(session)
            return False
        metadata = dict(opportunity.metadata_json or {})
        evaluation_id = await self._scalar(
            session,
            select(OpportunityEvaluation.id)
            .where(OpportunityEvaluation.opportunity_id == opportunity.id)
            .order_by(OpportunityEvaluation.version.desc())
            .limit(1),
        )
        expected_evaluation_id = metadata.get("detail_retry_evaluation_id")
        current_evaluation_id = str(evaluation_id) if evaluation_id is not None else None
        if expected_evaluation_id != current_evaluation_id:
            await self._event(
                session,
                actor=actor,
                entity_type="opportunity",
                entity_id=opportunity.id,
                event_type="opportunity.crowdworks_detail_retry_deferred",
                owner_user_id=opportunity.owner_user_id,
                project_id=opportunity.project_id,
                payload={
                    "attempt": int(attempt),
                    "reason_code": "evaluation_changed_during_detail_retry",
                },
            )
            await self._flush_commit(session)
            return False
        detail_status = str(getattr(listing, "detail_status", "") or "")
        if detail_status != "complete":
            metadata["detail_retry_last_error_code"] = "crowdworks_detail_capture_failed"
            metadata["detail_retry_last_result"] = "failed"
            opportunity.metadata_json = metadata
            await self._flush_only(session)
            await self._event(
                session,
                actor=actor,
                entity_type="opportunity",
                entity_id=opportunity.id,
                event_type="opportunity.crowdworks_detail_retry_failed",
                owner_user_id=opportunity.owner_user_id,
                project_id=opportunity.project_id,
                payload={"attempt": int(attempt), "error_code": "crowdworks_detail_capture_failed"},
            )
            await self._flush_commit(session)
            return False

        detail_text = str(getattr(listing, "detail_text", "") or "")
        snapshot = listing.snapshot()
        brief_status = crowdworks_brief_status(snapshot, detail_text)
        deadline_status = str(getattr(listing, "deadline_status", "unverified") or "unverified")
        metadata.update(
            {
                "provider": "crowdworks",
                "compensation_yen": getattr(listing, "compensation_yen", None),
                "compensation_type": getattr(listing, "compensation_type", None),
                "compensation_parse_code": getattr(
                    listing, "compensation_parse_code", None
                ),
                "deadline_at": getattr(listing, "deadline_at", None),
                "deadline_status": deadline_status,
                "detail_capture_status": "complete",
                "brief_evidence_status": brief_status,
                "detail_retry_last_result": "complete",
            }
        )
        metadata.pop("detail_retry_last_error_code", None)
        metadata.pop("detail_retry_evaluation_id", None)
        # 応募期限（上の deadline_at）とは別に、契約後の納期を詳細ページから読んで記録する。
        # 日付が書かれていなければ日付は作らず、受注後の開始前確認で「未確認」として人の確認に回す。
        apply_delivery_deadline(
            metadata,
            crowdworks_delivery_deadline(detail_text, captured_at=datetime.now(timezone.utc)),
            source=DELIVERY_SOURCE_LISTING,
        )
        if deadline_status == "expired":
            metadata["screening_status"] = "deadline_expired"
            metadata["screening_reason"] = "CrowdWorks掲載期限が取得時点ですでに終了しています"
        elif deadline_status != "open":
            metadata["screening_status"] = "deadline_unverified"
            metadata["screening_reason"] = "応募期限を確認できないため、候補評価・応募案作成を保留しています"
        elif brief_status != "complete":
            metadata["screening_status"] = "brief_unverified"
            metadata["screening_reason"] = "案件詳細本文が短いか、完全な指示内容を確認できないため評価を保留しています"
        else:
            metadata.pop("screening_status", None)
            metadata.pop("screening_reason", None)
        if current_evaluation_id is not None:
            # This evaluation used the old, incomplete listing. Mark it stale
            # so the ordinary evaluation lane refreshes it before Draft/QA.
            metadata["workflow_stage"] = "DETAIL_CAPTURED"
            metadata["evaluation_refresh_required"] = True
        opportunity.source_text = detail_text
        opportunity.source_snapshot_json = snapshot
        opportunity.source_snapshot_hash = ops.sha256_json(snapshot)
        opportunity.metadata_json = metadata
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="opportunity",
            entity_id=opportunity.id,
            event_type="opportunity.crowdworks_detail_retry_completed",
            owner_user_id=opportunity.owner_user_id,
            project_id=opportunity.project_id,
            payload={
                "attempt": int(attempt),
                "deadline_status": deadline_status if deadline_status in {"open", "expired", "unverified"} else "unverified",
                "brief_evidence_status": brief_status,
                "detail_text_chars": len(detail_text),
                "detail_text_sha256": ops.sha256_text(detail_text),
            },
        )
        await self._flush_commit(session)
        return True

    async def retry_development(
        self, session: Any | None = None, actor: Any | None = None,
        opportunity_id: UUID | str | None = None, *, expected_work_item_id: str,
        expected_run_id: str, idempotency_key: str, note: str | None = None,
    ) -> dict[str, Any]:
        """Request one new development source revision after a proven failure."""
        from ...memory.models import AgentRun, AgentWorkItem
        from ...services.marketplace.client_development import development_source_revision

        session = self._resolve_session(session)
        if actor is None or opportunity_id is None:
            raise ops.OperationsValidationError("actor and opportunity_id are required")
        key = str(idempotency_key or "").strip()
        note = str(note or "").strip() or None
        if not key or len(key) > 200 or (note and len(note) > 2000):
            raise ops.OperationsValidationError("invalid retry request")
        opportunity = await self._get_or_404(session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True)
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        metadata = dict(opportunity.metadata_json or {})
        request = {"work_item_id": str(expected_work_item_id), "run_id": str(expected_run_id), "note": note}
        receipts = list(metadata.get("development_recovery_receipts") or [])
        for receipt in receipts:
            if isinstance(receipt, dict) and receipt.get("idempotency_key") == key:
                if receipt.get("request") != request:
                    raise ops.OperationsConflictError("idempotency key already used for a different retry")
                return opportunity.to_safe_dict()
        if opportunity.status != "contract_accepted":
            raise ops.OperationsConflictError("opportunity is not in contract_accepted status")
        revision = metadata.get("development_recovery_revision", 0)
        if type(revision) is not int or revision < 0:
            raise ops.OperationsConflictError("invalid development recovery revision")
        kind = str(metadata.get("worker_kind") or "").strip().lower().replace("-", "_")
        if kind == "code":
            kind = "app_development"
        if kind not in {"web_development", "app_development"}:
            raise ops.OperationsValidationError("retry applies only to Web/App development")
        work = await self._get_or_404(session, AgentWorkItem, expected_work_item_id, "expected_work_item_id", for_update=True)
        run = await self._get_or_404(session, AgentRun, expected_run_id, "expected_run_id", for_update=True)
        if (work.source_type != "marketplace_crowdworks_fulfillment"
            or work.source_id != str(opportunity.id) or work.project_id != opportunity.project_id
            or work.intent_key != f"marketplace.crowdworks.develop:{kind}"
            or work.execution_adapter != f"crowdworks_development_{kind}"
            or (work.metadata_json or {}).get("worker_kind") != kind
            or run.work_item_id != work.id or run.project_id != opportunity.project_id
            or (run.user_id is not None and str(run.user_id) != str(opportunity.owner_user_id))
            or run.agent_id != work.assigned_agent_id or run.agent_revision_id != work.agent_revision_id):
            raise ops.OperationsConflictError("development attempt binding mismatch")
        if work.source_revision != development_source_revision(opportunity, kind, agent_revision_id=str(work.agent_revision_id)):
            raise ops.OperationsConflictError("development source revision changed")
        development = metadata.get("development") if isinstance(metadata.get("development"), dict) else {}
        if development.get("status") == "uncertain":
            raise ops.OperationsConflictError("uncertain development cannot be retried")
        for field, expected in (("opportunity_id", str(opportunity.id)), ("project_id", str(opportunity.project_id or "")),
                                ("work_item_id", str(work.id)), ("agent_run_id", str(run.id)),
                                ("source_revision", work.source_revision), ("worker_kind", kind)):
            value = development.get(field)
            if value not in (None, "") and str(value) != expected:
                raise ops.OperationsConflictError("development metadata binding mismatch")
        latest = await self._scalar(session, select(AgentRun).where(AgentRun.work_item_id == work.id)
                                    .order_by(AgentRun.work_item_attempt.desc(), AgentRun.created_at.desc(), AgentRun.id.desc()).limit(1))
        if latest is None or latest.id != run.id or run.status not in {"failed", "cancelled", "blocked"}:
            raise ops.OperationsConflictError("latest development run is not a retryable terminal failure")
        if work.state not in {"failed", "cancelled", "blocked", "dead_letter"} or any(
            getattr(work, field) is not None for field in ("lease_owner", "lease_token", "lease_expires_at", "active_agent_run_id")
        ):
            raise ops.OperationsConflictError("development work is active or not conclusively terminal")
        # Guard against a newer or active work item for this source, including
        # revisions created by a concurrent discovery before this row was locked.
        others = await self._scalars(session, select(AgentWorkItem).where(
            AgentWorkItem.source_type == work.source_type, AgentWorkItem.source_id == work.source_id,
            AgentWorkItem.intent_key == work.intent_key, AgentWorkItem.id != work.id))
        if any(item.created_at > work.created_at or item.state in {"pending", "claimed", "running", "retry_wait", "uncertain", "awaiting_approval"}
               or any(getattr(item, field) is not None for field in ("lease_owner", "lease_token", "lease_expires_at", "active_agent_run_id")) for item in others):
            raise ops.OperationsConflictError("another development attempt is active or newer")
        revision += 1
        receipts.append({"idempotency_key": key, "request": request, "revision": revision,
                         "previous_development": development, "work_state": work.state,
                         "run_status": run.status, "work_result": work.result_summary_json,
                         "requested_at": datetime.utcnow().isoformat()})
        metadata["development_recovery_revision"] = revision
        metadata["development_recovery_receipts"] = receipts
        metadata["development"] = {"status": "retry_requested", "worker_kind": kind}
        opportunity.metadata_json = metadata
        await self._flush_commit(session)
        return opportunity.to_safe_dict()

    async def resolve_development_requirements(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        opportunity_id: UUID | str | None = None,
        *,
        resolved: bool,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Record the human gate for customer-development prerequisites."""

        session = self._resolve_session(session)
        if actor is None or opportunity_id is None:
            raise ops.OperationsValidationError("actor and opportunity_id are required")
        opportunity = await self._get_or_404(session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True)
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        metadata = dict(opportunity.metadata_json or {})
        kind = str(metadata.get("worker_kind") or "").strip().lower().replace("-", "_")
        if kind == "code":
            kind = "app_development"
        if kind not in {"web_development", "app_development"}:
            raise ops.OperationsValidationError("development requirements apply only to Web/App opportunities")
        previous_value = metadata.get("development_requirements_resolved")
        previous_resolved = previous_value if isinstance(previous_value, bool) else None
        revision_was_present = "development_requirements_revision" in metadata
        try:
            decision_revision = max(0, int(metadata.get("development_requirements_revision") or 0))
        except (TypeError, ValueError):
            decision_revision = 0
        if previous_resolved is True and not revision_was_present:
            decision_revision = 1
        decision_changed = previous_resolved is not None and previous_resolved != bool(resolved)
        first_resolution = bool(resolved) and previous_resolved is not True
        if first_resolution:
            decision_revision += 1
        elif decision_changed and not resolved:
            # A human can explicitly revoke a previous resolution, but this
            # must never create a new runnable attempt by itself.  The next
            # true decision advances the revision and unlocks one new source
            # revision.
            decision_revision = max(1, decision_revision)
        metadata["development_requirements_resolved"] = bool(resolved)
        metadata["development_requirements_revision"] = decision_revision
        metadata["development_requirements_note"] = str(note or "").strip()[:2000] or None
        if decision_changed or previous_resolved is None:
            metadata["development_requirements_resolved_at"] = datetime.utcnow().isoformat() if resolved else None
        development = metadata.get("development")
        if isinstance(development, dict) and isinstance(development.get("requirements"), dict):
            development = dict(development)
            requirements = dict(development["requirements"])
            requirements["status"] = "resolved" if resolved else "awaiting_client_input"
            development["requirements"] = requirements
            if resolved and development.get("status") == "blocked":
                development["blocking_reason"] = None
            metadata["development"] = development
        opportunity.metadata_json = metadata
        await self._flush_commit(session)
        return opportunity.to_safe_dict()

    async def _assert_crowdworks_brief(
        self, session: Any, opportunity: EngagementOpportunity
    ) -> None:
        connection = (
            await session.get(ExternalConnection, opportunity.connection_id)
            if opportunity.connection_id is not None else None
        )
        if not _is_crowdworks_opportunity(connection, opportunity):
            return
        snapshot = opportunity.source_snapshot_json if isinstance(opportunity.source_snapshot_json, dict) else {}
        if crowdworks_brief_status(snapshot, opportunity.source_text) != "complete":
            raise ops.OperationsConflictError("crowdworks_brief_unverified")

    async def _crowdworks_application_block_code(
        self,
        session: Any,
        opportunity: EngagementOpportunity,
        draft: ApplicationDraft | None,
    ) -> str | None:
        _deadline_at, deadline_status = crowdworks_deadline(
            source_snapshot=opportunity.source_snapshot_json,
            source_text=opportunity.source_text,
            captured_at=opportunity.created_at,
            now=datetime.now(timezone.utc),
        )
        if deadline_status == "expired":
            return "crowdworks_deadline_expired"
        if deadline_status != "open":
            return "crowdworks_deadline_unverified"
        snapshot = opportunity.source_snapshot_json if isinstance(opportunity.source_snapshot_json, dict) else {}
        if crowdworks_brief_status(snapshot, opportunity.source_text) != "complete":
            return "crowdworks_brief_unverified"
        evaluation = await session.scalar(
            select(OpportunityEvaluation)
            .where(OpportunityEvaluation.opportunity_id == opportunity.id)
            .order_by(OpportunityEvaluation.version.desc())
            .limit(1)
        )
        missing = (
            evaluation.missing_requirements
            if evaluation is not None and isinstance(evaluation.missing_requirements, (list, tuple))
            else None
        )
        requirements = classify_missing_requirements(missing, brief_text=opportunity.source_text)
        if requirements["blocking"]:
            return "crowdworks_requirements_incomplete"
        metadata = opportunity.metadata_json if isinstance(opportunity.metadata_json, dict) else {}
        qa = metadata.get("application_qa")
        if (
            draft is None
            or not isinstance(qa, dict)
            or qa.get("status") != "passed"
            or evaluation is None
            or qa.get("evaluation_id") != str(evaluation.id)
            or qa.get("draft_hash") != draft.draft_hash
            or qa.get("draft_id") != str(draft.id)
            or qa.get("draft_version") != int(draft.version)
            or (requirements["clarifiable"] and (
                qa.get("clarification_questions_hash") != ops.sha256_json(requirements["clarifiable"])
                or not isinstance(draft.message, str)
                or not all(question in draft.message for question in requirements["clarifiable"])
            ))
        ):
            return "crowdworks_application_qa_required"
        return None

    # -- OperationsService の差し込み口

    def _default_auth_status(self, provider: str) -> str:
        # CrowdWorks はこのPCのブラウザーのログインを使う。巡回はこの状態の接続だけを読む。
        return "browser_session" if provider == "crowdworks" else super()._default_auth_status(provider)

    async def _delete_connection_schedules(self, session: Any, policies: list[Any]) -> None:
        from ...memory.models.automation_platform import AutomationDefinition

        await super()._delete_connection_schedules(session, policies)
        for policy in policies:
            await session.execute(delete(AutomationDefinition).where(AutomationDefinition.system_key.in_(
                [f"crowdworks:scan:{policy.id}", f"crowdworks:monitor:{policy.id}"])))

    def _project_opportunity(self, row: Any, payload: dict[str, Any], evaluation: Any = None) -> dict[str, Any]:
        return _crowdworks_opportunity_projection(row, payload, evaluation)

    async def _assert_opportunity_archivable(self, session: Any, opportunity: Any, metadata: dict) -> None:
        from ...memory.models import KanbanCard

        await super()._assert_opportunity_archivable(session, opportunity, metadata)
        if await self._scalars(session, select(KanbanCard).where(
            KanbanCard.folded_into.is_(None), KanbanCard.source == "crowdworks_fulfillment", KanbanCard.source_ref == str(opportunity.id),
            KanbanCard.status.in_(("queued", "running", "blocked")),
        ).with_for_update()):
            raise ops.OperationsConflictError("チャットで進行中の受注作業を止めてからアーカイブしてください")

    def _engagement_providers(self) -> frozenset[str]:
        return super()._engagement_providers() | {"crowdworks"}

    async def _assert_opportunity_ready(self, session: Any, opportunity: Any) -> None:
        await super()._assert_opportunity_ready(session, opportunity)
        await self._assert_crowdworks_brief(session, opportunity)

    async def _assert_application_approvable(
        self, session: Any, connection: Any, opportunity: Any, action: Any
    ) -> None:
        await super()._assert_application_approvable(session, connection, opportunity, action)
        is_crowdworks = (
            connection is not None and connection.provider_key == "crowdworks"
        ) or _is_crowdworks_url(action.source_url) or (
            opportunity is not None and _is_crowdworks_opportunity(connection, opportunity)
        )
        if not is_crowdworks:
            return
        if opportunity is None:
            raise ops.OperationsConflictError("crowdworks_opportunity_missing")
        draft = await session.get(ApplicationDraft, action.application_draft_id)
        blocked = await self._crowdworks_application_block_code(session, opportunity, draft)
        if blocked:
            raise ops.OperationsConflictError(blocked)

    def _application_approved_reason(self) -> str:
        return "実応募を承認済み。CrowdWorks担当が応募送信を実行します"

    async def _application_block_code(
        self, session: Any, connection: Any, opportunity: Any, draft: Any
    ) -> str | None:
        if _is_crowdworks_opportunity(connection, opportunity):
            blocked = await self._crowdworks_application_block_code(session, opportunity, draft)
            if blocked:
                return blocked
        return await super()._application_block_code(session, connection, opportunity, draft)

    def _listed_terms(self, row: Any) -> dict[str, Any]:
        """募集ページに書かれた報酬と納品希望日、読み取った報酬、応募の締切。"""

        header = str(row.source_text or "")[:_HEADER_CHARS]
        reward = _REWARD.search(header)
        delivery = _DELIVERY.search(header)
        try:
            amount, kind, unit = opportunity_reward_terms(row)
        except (TypeError, ValueError):
            amount, kind, unit = None, None, None
        try:
            deadline_at, deadline_status = _deadline_state(row)
        except (TypeError, ValueError):
            deadline_at, deadline_status = None, "unverified"
        return {
            "reward_text": reward["kind"] + " " + re.sub(r"\s+", "", reward["range"]) if reward else None,
            "reward_yen": amount,
            "reward_kind": kind,
            "reward_unit": unit,
            "delivery_text": re.sub(r"\s+", "", delivery["date"]) if delivery else None,
            "deadline_at": deadline_at,
            "deadline_passed": deadline_status == "expired",
        }

    async def _worklist_scans(self, session: Any, ids: list[Any]) -> dict[Any, Any]:
        result: dict[Any, Any] = {}
        if ids:
            rows = await self._scalars(session, select(CrowdWorksScanItem).where(
                CrowdWorksScanItem.opportunity_id.in_(ids),
            ).order_by(CrowdWorksScanItem.created_at.desc(), CrowdWorksScanItem.id.desc()))
            for item in rows:
                result.setdefault(item.opportunity_id, item)
        return result

    def _worklist_conditions(self, now: datetime, fresh: Any) -> tuple[Any, Any]:
        from ...services.operations_worklist import _NOT_READ, PASSED_DAYS

        scanned = select(CrowdWorksScanItem.id).where(
            CrowdWorksScanItem.opportunity_id == EngagementOpportunity.id)
        passed = scanned.where(
            CrowdWorksScanItem.decision == "rejected", CrowdWorksScanItem.reason_code != _NOT_READ,
            CrowdWorksScanItem.created_at >= now - timedelta(days=PASSED_DAYS),
        ).exists()
        chosen = scanned.where(CrowdWorksScanItem.decision.in_(("adopted", "pending"))).exists()
        return passed, and_(fresh, chosen) | and_(fresh, ~scanned.exists())
