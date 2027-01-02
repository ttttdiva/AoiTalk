"""受注元の応募と案件情報を検証する。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import select

from ...memory.models import (
    Agent,
    AgentRevision,
    AgentRun,
    AgentWorkItem,
    Project,
    User,
)
from ...memory.models.operations import (
    ApplicationDraft,
    EngagementOpportunity,
    OpportunityEvaluation,
    ExternalConnection,
    ExternalAction,
    ExternalActionApproval,
    ExternalActionAttempt,
    ExternalActionReceipt,
)
from ..agent_action_policy_service import naive
from ..operations_service import _connection_snapshot, payload_hash, sha256_json as source_sha256_json


APPLICATION_SOURCE_CHANGED = "crowdworks_application_source_changed"
APPLICATION_MATERIALS_MISSING = "crowdworks_application_materials_missing"
_PROJECT_BINDING_KEY = "crowdworks_contract_project_binding"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class CrowdWorksApplicationError(RuntimeError):
    """Typed, safe failure from the accepted-contract host seam."""

    def __init__(self, code: str, *, configuration: bool = False):
        self.code = code
        self.configuration = configuration
        super().__init__(code)


@dataclass(frozen=True)
class AcceptedApplication:
    opportunity: Any
    action: Any
    origin_run: Any
    origin_revision: Any
    origin_work: Any
    draft: Any | None
    action_attempt: Any | None
    action_receipt: Any | None


def _uid(value: Any, *, required: bool = True) -> UUID | None:
    if value is None and not required:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _hash(value: Any) -> str:
    # Importing the canonical helper here would create a cycle through the
    # operations module.  JSON payloads in this seam are already plain values.
    import json

    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _source_revision(opportunity: Any, action: Any, kind: str) -> str:
    return _hash({
        "source_snapshot_hash": str(opportunity.source_snapshot_hash or ""),
        "evaluation_id": str((opportunity.metadata_json or {}).get("latest_evaluation_id") or ""),
        "worker_kind": kind,
        "action_id": str(action.id),
        "action_version": int(action.action_version or 1),
        "action_payload_hash": str(action.payload_hash or ""),
    })


def _action_payload_is_canonical(action: Any, opportunity: Any, draft: Any | None, connection: Any) -> bool:
    payload = action.payload_json
    if not isinstance(payload, dict) or payload_hash(payload) != action.payload_hash:
        return False
    if str(payload.get("opportunity_id") or "") != str(opportunity.id):
        return False
    # The exact draft-bound payload deliberately omits the untrusted listing URL.
    if (payload.get("operation_key") != "engagement.submit_application"
            or str(payload.get("connection_id") or "") != str(action.connection_id)
            or payload.get("connection") != _connection_snapshot(connection)
            or "source_url" in payload):
        return False
    if draft is not None:
        if (str(payload.get("application_draft_id") or "") != str(draft.id)
                or ("draft_version" in payload and int(payload.get("draft_version") or 0) != int(draft.version or 0))
                or int(action.application_draft_version or 0) != int(draft.version or 0)):
            return False
        if payload.get("message") != draft.message or payload.get("offered_price") != draft.offered_price:
            return False
        if payload.get("currency") != draft.currency or payload.get("delivery_estimate") != draft.delivery_estimate:
            return False
    return True


async def _validate_human_approval(session, action: Any, attempt: Any) -> bool:
    approval = await session.scalar(
        select(ExternalActionApproval)
        .where(
            ExternalActionApproval.action_id == action.id,
            ExternalActionApproval.created_at <= attempt.started_at,
        )
        .order_by(ExternalActionApproval.created_at.desc(),
                  (ExternalActionApproval.decision != "approved").desc(),
                  ExternalActionApproval.id.desc())
        .limit(1)
    )
    if (approval is None or approval.decision != "approved"
            or approval.action_version != int(action.action_version or 1)
            or approval.payload_hash != action.payload_hash
            or approval.owner_user_id != action.owner_user_id
            or approval.artifact_hashes != list(action.artifact_hashes or []) or approval.decided_by is None):
        return False
    owner = await session.get(User, approval.decided_by)
    valid_owner = bool(
        owner is not None and owner.is_active and owner.role == "admin"
        and await session.get(Agent, approval.decided_by) is None
    )
    if not valid_owner:
        return False
    return True


def _application_project_id(opportunity: Any, metadata: Mapping[str, Any], project: Any) -> UUID | None:
    """応募した時点の Project（応募の Draft・Action・Run が結び付いている Project）。

    受注時に専用の Project（``client_engagement``。開発系は契約監視が作る）を割り当てた案件は、
    ``opportunity.project_id`` がその専用 Project になっている。応募はそれより前（元の Project、
    または Project なし）に行われているので、応募の証拠は専用 Project ではなく ``origin_project_id``
    （無ければ Project なし）と照合する。専用 Project だと確認できないときは ``opportunity.project_id``。
    """

    project_metadata = project.project_metadata if project is not None and isinstance(project.project_metadata, dict) else {}
    if (opportunity.project_id is not None
            and metadata.get("engagement_project_id") == str(opportunity.project_id)
            and project_metadata.get("kind") == "client_engagement"
            and project_metadata.get("provider") == "crowdworks"
            and project_metadata.get("opportunity_id") == str(opportunity.id)):
        return _uid(metadata.get("origin_project_id"), required=False)
    return opportunity.project_id


async def validate_accepted_application(
    session: Any,
    opportunity: Any,
    *,
    policy_service: Any = None,
    action: Any | None = None,
    allow_ready_for_review: bool = False,
) -> AcceptedApplication:
    """Validate the immutable accepted-application evidence for one source."""

    metadata = opportunity.metadata_json if isinstance(opportunity.metadata_json, dict) else {}
    if (opportunity.status not in ({"contract_accepted", "ready_for_review"} if allow_ready_for_review else {"contract_accepted"})
            or opportunity.owner_user_id is None or metadata.get("escrow_confirmation") is not True):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    source_hash = str(opportunity.source_snapshot_hash or "").lower()
    if _HEX64.fullmatch(source_hash) is None or not isinstance(opportunity.source_snapshot_json, (dict, list, str)):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if source_sha256_json(opportunity.source_snapshot_json) != source_hash:
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    from .crowdworks_brief import crowdworks_brief_status
    from .crowdworks_requirements import classify_missing_requirements

    if crowdworks_brief_status(opportunity.source_snapshot_json, opportunity.source_text) != "complete":
        raise CrowdWorksApplicationError(APPLICATION_MATERIALS_MISSING)
    evaluation = await session.scalar(
        select(OpportunityEvaluation)
        .where(OpportunityEvaluation.opportunity_id == opportunity.id)
        .order_by(OpportunityEvaluation.version.desc(), OpportunityEvaluation.id.desc())
        .limit(1)
    )
    if evaluation is None:
        raise CrowdWorksApplicationError(APPLICATION_MATERIALS_MISSING)
    metadata_evaluation_id = metadata.get("latest_evaluation_id")
    if metadata_evaluation_id not in (None, "", str(evaluation.id)):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if classify_missing_requirements(evaluation.missing_requirements, brief_text=opportunity.source_text)["blocking"]:
        raise CrowdWorksApplicationError(APPLICATION_MATERIALS_MISSING)
    binding = metadata.get(_PROJECT_BINDING_KEY)
    if binding is not None and not isinstance(binding, dict):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    project = await session.get(Project, opportunity.project_id, populate_existing=True) if opportunity.project_id else None
    if opportunity.project_id is not None and (
        project is None or project.deleted_at is not None or project.owner_id != opportunity.owner_user_id
    ):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if binding is not None:
        if (project is None or binding.get("origin_project_id") is not None
                or binding.get("project_id") != str(opportunity.project_id)
                or binding.get("owner_user_id") != str(opportunity.owner_user_id)
                or binding.get("opportunity_id") != str(opportunity.id)
                or binding.get("source_snapshot_hash") != source_hash
                or metadata.get("origin_project_id") is not None
                or metadata.get("engagement_project_id") != str(opportunity.project_id)
                or not isinstance(project.project_metadata, dict)
                or project.project_metadata.get(_PROJECT_BINDING_KEY) != binding):
            raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    historical_project_id = None if binding is not None else _application_project_id(opportunity, metadata, project)

    if action is None:
        action_id = _uid(metadata.get("external_action_id"), required=False)
        if action_id is not None:
            action = await session.get(ExternalAction, action_id, populate_existing=True)
        else:
            action = await session.scalar(
                select(ExternalAction)
                .where(
                    ExternalAction.opportunity_id == opportunity.id,
                    ExternalAction.action_type == "engagement.submit_application",
                    ExternalAction.status == "succeeded",
                    ExternalAction.origin_agent_id.is_not(None),
                    ExternalAction.origin_agent_run_id.is_not(None),
                )
                .order_by(ExternalAction.created_at.desc(), ExternalAction.id.desc())
                .limit(1)
            )
    if (action is None or action.opportunity_id != opportunity.id
            or action.action_type != "engagement.submit_application"
            or action.status != "succeeded" or action.origin_agent_id is None
            or action.origin_agent_run_id is None or action.owner_user_id != opportunity.owner_user_id
            or action.project_id != historical_project_id
            or opportunity.connection_id != action.connection_id):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    connection = await session.get(ExternalConnection, action.connection_id, populate_existing=True)
    if (connection is None or connection.provider_key != "crowdworks"
            or connection.owner_user_id != opportunity.owner_user_id
            or connection.project_id != historical_project_id):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if action.source_snapshot_hash != source_hash:
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)

    if action.application_draft_id is None:
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    draft = await session.get(ApplicationDraft, action.application_draft_id, populate_existing=True)
    if (draft is None or draft.opportunity_id != opportunity.id
            or draft.owner_user_id != opportunity.owner_user_id
            or draft.project_id != historical_project_id):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if not _action_payload_is_canonical(action, opportunity, draft, connection):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    origin_run = await session.get(AgentRun, action.origin_agent_run_id, populate_existing=True)
    origin_revision = await session.get(AgentRevision, origin_run.agent_revision_id, populate_existing=True) if origin_run else None
    origin_agent = await session.get(Agent, action.origin_agent_id, populate_existing=True)
    # Normal human/API application actions may legitimately carry only the
    # typed AgentRun origin. If an action does claim an origin WorkItem, that
    # row and its exact Agent/Revision binding are mandatory evidence.
    origin_work = await session.get(AgentWorkItem, action.origin_work_item_id, populate_existing=True) if action.origin_work_item_id else None
    origin_work_missing = action.origin_work_item_id is not None and origin_work is None
    if (origin_work_missing or origin_agent is None or origin_agent.state != "active"
            or origin_run is None or origin_revision is None
            or origin_run.agent_id != action.origin_agent_id
            or origin_run.agent_revision_id != origin_revision.id
            or origin_revision.agent_id != action.origin_agent_id
            or origin_run.project_id != historical_project_id
            or str(origin_run.user_id) != str(opportunity.owner_user_id)
            or (origin_work is not None and (
                origin_work.assigned_agent_id != action.origin_agent_id
                or origin_work.agent_revision_id != origin_revision.id
                or origin_run.work_item_id != origin_work.id
                or origin_work.project_id != historical_project_id
            ))
            or origin_run.status not in {"running", "succeeded", "completed"}
            or (origin_work is not None and origin_work.source_type == "marketplace_crowdworks_fulfillment")):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)

    attempt = await session.scalar(
        select(ExternalActionAttempt)
        .where(
            ExternalActionAttempt.action_id == action.id,
            ExternalActionAttempt.status == "succeeded",
            ExternalActionAttempt.action_version == int(action.action_version or 1),
        )
        .order_by(ExternalActionAttempt.finished_at.desc(), ExternalActionAttempt.id.desc())
        .limit(1)
    )
    receipt = await session.scalar(
        select(ExternalActionReceipt)
        .where(ExternalActionReceipt.action_id == action.id,
               ExternalActionReceipt.attempt_id == attempt.id if attempt else ExternalActionReceipt.attempt_id.is_(None))
        .order_by(ExternalActionReceipt.created_at.desc(), ExternalActionReceipt.id.desc())
        .limit(1)
    ) if attempt is not None else None
    if (attempt is None or receipt is None
            or attempt.owner_user_id != action.owner_user_id
            or receipt.owner_user_id != action.owner_user_id
            or receipt.action_id != action.id or receipt.attempt_id != attempt.id
            or receipt.action_version != int(action.action_version or 1)
            or attempt.started_at is None or attempt.finished_at is None or receipt.created_at is None):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    try:
        if not naive(attempt.started_at) <= naive(attempt.finished_at) <= naive(receipt.created_at):
            raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    except (TypeError, ValueError):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED) from None
    if not await _validate_human_approval(session, action, attempt):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if binding is not None and (
        binding.get("action_id") != str(action.id)
        or binding.get("action_version") != int(action.action_version or 1)
        or binding.get("action_payload_hash") != action.payload_hash
        or binding.get("origin_agent_id") != str(action.origin_agent_id)
        or binding.get("origin_revision_id") != str(origin_revision.id)
        or binding.get("origin_run_id") != str(origin_run.id)
        or binding.get("attempt_id") != str(attempt.id)
        or binding.get("receipt_id") != str(receipt.id)
    ):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    return AcceptedApplication(opportunity, action, origin_run, origin_revision, origin_work, draft, attempt, receipt)


async def resolve_contract_project(
    session: Any, opportunity_id: UUID, *, policy_service: Any = None, requested_project: UUID | None = None,
) -> AcceptedApplication:
    """Bind a fully proven global contract to one owner-operated Project.

    The source row lock serializes discovery and the Project is created in the
    caller's transaction. Historical application scope is never rewritten.
    """
    opportunity = await session.scalar(
        select(EngagementOpportunity).where(EngagementOpportunity.id == opportunity_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if opportunity is None:
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if requested_project is not None and not (
        opportunity.project_id == requested_project
        or (opportunity.project_id is None
            and (opportunity.metadata_json or {}).get("engagement_project_id") == str(requested_project))
    ):
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    accepted = await validate_accepted_application(session, opportunity, policy_service=policy_service)
    if opportunity.project_id is not None:
        return accepted
    if (opportunity.metadata_json or {}).get(_PROJECT_BINDING_KEY) is not None:
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    from ...memory.project_repository import ProjectRepository

    action = accepted.action
    binding = {
        "origin_project_id": None,
        "opportunity_id": str(opportunity.id),
        "owner_user_id": str(opportunity.owner_user_id),
        "source_snapshot_hash": str(opportunity.source_snapshot_hash).lower(),
        "action_id": str(action.id),
        "action_version": int(action.action_version or 1),
        "action_payload_hash": action.payload_hash,
        "origin_agent_id": str(action.origin_agent_id),
        "origin_revision_id": str(accepted.origin_revision.id),
        "origin_run_id": str(accepted.origin_run.id),
        "attempt_id": str(accepted.action_attempt.id),
        "receipt_id": str(accepted.action_receipt.id),
    }
    metadata = dict(opportunity.metadata_json or {})
    existing_project_id = metadata.get("engagement_project_id")
    if metadata.get("origin_project_id") is not None:
        raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    if existing_project_id not in (None, ""):
        existing_id = _uid(existing_project_id)
        project = await session.get(Project, existing_id, populate_existing=True) if existing_id else None
        project_metadata = project.project_metadata if project and isinstance(project.project_metadata, dict) else {}
        if (project is None or project.deleted_at is not None or project.owner_id != opportunity.owner_user_id
                or project_metadata.get("kind") != "client_engagement"
                or project_metadata.get("provider") != "crowdworks"
                or project_metadata.get("opportunity_id") != str(opportunity.id)
                or project_metadata.get(_PROJECT_BINDING_KEY) is not None):
            raise CrowdWorksApplicationError(APPLICATION_SOURCE_CHANGED)
    else:
        project = await ProjectRepository.create_project(
            session, opportunity.owner_user_id,
            name=f"CrowdWorks: {str(opportunity.title or '案件')[:150]}",
            allow_join_requests=False,
            project_metadata={"kind": "client_engagement", "provider": "crowdworks",
                              "opportunity_id": str(opportunity.id)},
            commit=False,
        )
    binding["project_id"] = str(project.id)
    project.project_metadata = {**(project.project_metadata or {}), _PROJECT_BINDING_KEY: binding}
    opportunity.project_id = project.id
    opportunity.metadata_json = {**(opportunity.metadata_json or {}), _PROJECT_BINDING_KEY: binding,
                                 "origin_project_id": None, "engagement_project_id": str(project.id)}
    await session.flush()
    return accepted


