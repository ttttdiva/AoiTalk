"""Discover accepted CrowdWorks opportunities for fulfillment Jobs."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from sqlalchemy import and_, or_, select

from ...memory.models.operations import EngagementOpportunity, ExternalAction
from .client_development import FulfillmentJobCandidate, development_candidate
from .crowdworks_application_validation import (
    CrowdWorksApplicationError,
    resolve_contract_project,
    validate_accepted_application,
)
from .crowdworks_specialists import (
    is_development_kind,
    normalize_worker_kind,
)


class CrowdWorksFulfillmentJobSource:
    def __init__(self, *, db_manager=None, config=None, policy_service=None):
        self.db_manager = db_manager
        self.config = config
        self.policy_service = policy_service

    async def discover(self, session, *, now=None, project_id=None, space_id=None, after=None):
        # The coordinator applies these filters after discovery.  Resolve can
        # create a Project, so it must also respect the requested scope before
        # making any changes. This source does not produce space-scoped work.
        if space_id is not None:
            return []
        query = select(EngagementOpportunity).where(
            EngagementOpportunity.status == "contract_accepted",
            # One card per accepted revision; the card itself says how far it is.
            or_(EngagementOpportunity.metadata_json["fulfillment_card_id"].as_string().is_(None),
                EngagementOpportunity.metadata_json["development_recovery_revision"].as_string().is_not(None)),
        )
        requested_project = None
        if project_id is not None:
            try:
                requested_project = UUID(str(project_id))
            except (TypeError, ValueError):
                return []
            query = query.where(or_(
                EngagementOpportunity.project_id == requested_project,
                and_(
                    EngagementOpportunity.project_id.is_(None),
                    EngagementOpportunity.metadata_json["engagement_project_id"].as_string() == str(requested_project),
                ),
            ))
        result: list[FulfillmentJobCandidate] = []
        visited: set[UUID] = set()
        cursor = after
        while len(result) < 200:
            page_query = query
            if cursor is not None:
                page_query = page_query.where(or_(
                    EngagementOpportunity.updated_at > cursor[0],
                    and_(EngagementOpportunity.updated_at == cursor[0], EngagementOpportunity.id > cursor[1]),
                ))
            rows = (await session.scalars(page_query.order_by(
                EngagementOpportunity.updated_at.asc(), EngagementOpportunity.id.asc()).limit(200))).all()
            if not rows:
                break
            has_more = len(rows) == 200
            if has_more:
                next_cursor = (rows[-1].updated_at, rows[-1].id)
                if next_cursor == cursor:
                    break
                cursor = next_cursor
            for opportunity in rows:
                if opportunity.id in visited:
                    continue
                visited.add(opportunity.id)
                discovery_updated_at, discovery_id = getattr(opportunity, "updated_at", None), str(opportunity.id)
                action = await session.scalar(
                    select(ExternalAction)
                    .where(
                        ExternalAction.opportunity_id == opportunity.id,
                        ExternalAction.action_type == "engagement.submit_application",
                        ExternalAction.status == "succeeded",
                        ExternalAction.origin_agent_id.is_not(None),
                    )
                    .order_by(ExternalAction.created_at.desc())
                    .limit(1)
                )
                metadata = dict(opportunity.metadata_json or {})
                kind = normalize_worker_kind(metadata.get("worker_kind"))
                if action is None:
                    continue
                if is_development_kind(kind):
                    try:
                        await validate_accepted_application(session, opportunity,
                            policy_service=self.policy_service, action=action)
                    except CrowdWorksApplicationError:
                        continue
                    candidate = await development_candidate(session, opportunity, kind)
                    if candidate is not None:
                        result.append(replace(candidate, discovery_updated_at=discovery_updated_at,
                                              discovery_id=discovery_id))
                        if len(result) >= 200:
                            break
                    continue
                accepted = None
                try:
                    if opportunity.project_id is None:
                        accepted = await resolve_contract_project(
                            session, opportunity.id, policy_service=self.policy_service,
                            requested_project=requested_project,
                        )
                        opportunity = accepted.opportunity
                        action = accepted.action
                    else:
                        accepted = await validate_accepted_application(
                            session, opportunity, policy_service=self.policy_service, action=action,
                        )
                except CrowdWorksApplicationError:
                    continue
                revision = accepted.origin_revision
                if revision is None or revision.agent_id != action.origin_agent_id:
                    continue
                from .crowdworks_application_validation import _source_revision

                source_revision = _source_revision(opportunity, action, kind)
                result.append(
                    FulfillmentJobCandidate(
                        source_id=str(opportunity.id),
                        source_revision=source_revision,
                        project_id=str(opportunity.project_id) if opportunity.project_id else None,
                        assigned_agent_id=str(action.origin_agent_id),
                        agent_revision_id=str(revision.id),
                        discovery_updated_at=discovery_updated_at,
                        discovery_id=discovery_id,
                    )
                )
                if len(result) >= 200:
                    break
            if not has_more:
                break
        return result



__all__ = ["CrowdWorksFulfillmentJobSource"]
