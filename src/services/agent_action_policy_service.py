"""応募条件（Policy とその版）の保存・検証と、応募上限の残り件数。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, select, update

from ..features import Features
from ..memory.models import Agent, Organization, User
from ..memory.models.agent_automation import AgentActionPolicy, AgentActionPolicyRevision
from ..memory.models.automation_platform import AutomationDefinition
from ..memory.models.operations import (
    ApplicationDraft, EngagementOpportunity, ExternalAction, ExternalActionAttempt,
    ExternalConnection, OpportunityEvaluation,
)
from .agent_identity_service import sha256_json
from .marketplace.crowdworks_action import normalize_policy
from .marketplace.crowdworks_browser_provider import resolve_browser_bridge
from ..feature_modules.crowdworks.operations_kernel import (
    _crowdworks_opportunity_projection,
    _is_crowdworks_opportunity,
)

ACTION_TYPE = "engagement.submit_application"


class ActionPolicyError(ValueError):
    def __init__(self, code: str, status_code: int = 422):
        super().__init__(code)
        self.code = self.message = code
        self.status_code = status_code


def uid(value):
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise ActionPolicyError("invalid_identity") from None


def naive(value):
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ActionPolicyError("invalid_date")
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def policy_content(revision):
    return {
        "policy_id": str(revision.policy_id), "action_type": revision.action_type,
        "connection_id": str(revision.connection_id), "constraints": revision.constraints_json,
        "rate_limit": revision.rate_limit_json,
    }


class AgentActionPolicyService:
    def __init__(self, db_manager=None, *, config=None):
        self.db_manager, self.config = db_manager, config

    @staticmethod
    def feature_gate():
        if not Features.autonomous_agent_runtime():
            raise ActionPolicyError("agent_features_disabled", 404)

    async def admin(self, session, actor_user_id):
        self.feature_gate()
        actor = uid(actor_user_id)
        user = await session.get(User, actor)
        if await session.get(Agent, actor) or user is None or not user.is_active or user.role != "admin":
            raise ActionPolicyError("administrator_human_required", 403)
        return actor

    async def _organization(self, session):
        self.feature_gate()
        org = await session.scalar(select(Organization).where(Organization.singleton_key == "installation").execution_options(populate_existing=True))
        if org is None or org.autonomy_level == "disabled":
            raise ActionPolicyError("organization_runtime_disabled", 403)
        policy = org.policy_json or {}
        if policy.get("allow_agent_runtime") is not True or policy.get("allow_external_actions") is not True:
            raise ActionPolicyError("organization_external_actions_denied", 403)

    async def _policy(self, session, policy_id, *, lock=False):
        policy_id = uid(policy_id)
        if lock:
            # This no-op write is also a SQLite write-transaction fence. It
            # serializes cross-process callers, unlike asyncio locks.
            await session.execute(update(AgentActionPolicy).where(AgentActionPolicy.id == policy_id).values(version=AgentActionPolicy.version, updated_at=AgentActionPolicy.updated_at))
        row = await session.scalar(select(AgentActionPolicy).where(AgentActionPolicy.id == policy_id).execution_options(populate_existing=True))
        if row is None:
            raise ActionPolicyError("action_policy_not_found", 404)
        return row

    async def current(self, session, policy_id):
        return await session.scalar(select(AgentActionPolicyRevision).where(AgentActionPolicyRevision.policy_id == uid(policy_id)).order_by(AgentActionPolicyRevision.version.desc()).limit(1))

    async def project(self, session, policy):
        revision = await self.current(session, policy.id)
        return {**policy.to_safe_dict(), "current_revision": revision.to_safe_dict() if revision else None}

    async def list_policies(self, session, *, actor_user_id, connection_id):
        """接続の応募条件。廃止したものは返さない。"""
        await self.admin(session, actor_user_id)
        connection_id = str(uid(connection_id))
        rows = (await session.scalars(select(AgentActionPolicy).where(AgentActionPolicy.state != "retired")
                                      .order_by(AgentActionPolicy.created_at.desc()))).all()
        projected = [await self.project(session, row) for row in rows]
        return [row for row in projected if (row["current_revision"] or {}).get("connection_id") == connection_id]

    async def create_policy(self, session, *, actor_user_id, agent_id, display_name, idempotency_key):
        actor = await self.admin(session, actor_user_id)
        agent_id = uid(agent_id)
        await session.execute(update(Agent).where(Agent.id == agent_id).values(state=Agent.state, updated_at=Agent.updated_at))
        if await session.get(Agent, agent_id) is None:
            raise ActionPolicyError("agent_not_found", 404)
        if not isinstance(display_name, str) or not 1 <= len(display_name.strip()) <= 160:
            raise ActionPolicyError("invalid_display_name")
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 255:
            raise ActionPolicyError("invalid_idempotency_key")
        row = await session.scalar(select(AgentActionPolicy).where(AgentActionPolicy.agent_id == agent_id, AgentActionPolicy.idempotency_key == idempotency_key))
        if row:
            if row.display_name != display_name.strip():
                raise ActionPolicyError("idempotency_conflict", 409)
            return await self.project(session, row)
        row = AgentActionPolicy(id=uuid4(), agent_id=agent_id, display_name=display_name.strip(),
                                created_by=actor, state="draft", version=1, idempotency_key=idempotency_key)
        session.add(row)
        await session.flush()
        return await self.project(session, row)

    async def create_revision(self, session, policy_id, *, actor_user_id, expected_version, idempotency_key,
                              action_type, connection_id, constraints, rate_limit):
        actor = await self.admin(session, actor_user_id)
        policy = await self._policy(session, policy_id, lock=True)
        if action_type != ACTION_TYPE:
            raise ActionPolicyError("action_type_unregistered")
        try:
            constraints = normalize_policy(constraints)
        except (ValueError, TypeError):
            raise ActionPolicyError("action_policy_constraint_failed") from None
        if not isinstance(rate_limit, dict) or set(rate_limit) != {"window_seconds", "max_actions"}:
            raise ActionPolicyError("invalid_rate_limit")
        for key, maximum in (("window_seconds", 31536000), ("max_actions", 10000)):
            if type(rate_limit[key]) is not int or not 1 <= rate_limit[key] <= maximum:
                raise ActionPolicyError("invalid_rate_limit")
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 255:
            raise ActionPolicyError("invalid_idempotency_key")
        connection = await session.get(ExternalConnection, uid(connection_id))
        if connection is None or connection.provider_key != "crowdworks":
            raise ActionPolicyError("integration_provider_mismatch")
        await self._human_owner(session, connection.owner_user_id)
        previous = await self.current(session, policy.id)
        # 接続ごとに条件は1つ。別の接続へ付け替えると、その接続の条件と二重になる。
        if previous is not None and previous.connection_id != connection.id:
            raise ActionPolicyError("action_policy_connection_fixed")
        row = AgentActionPolicyRevision(id=uuid4(), policy_id=policy.id, version=(previous.version + 1 if previous else 1),
            created_by=actor, idempotency_key=idempotency_key, action_type=action_type, connection_id=connection.id,
            constraints_json=constraints, rate_limit_json=rate_limit)
        row.content_hash = sha256_json(policy_content(row))
        replay = await session.scalar(select(AgentActionPolicyRevision).where(AgentActionPolicyRevision.policy_id == policy.id, AgentActionPolicyRevision.idempotency_key == idempotency_key))
        if replay:
            if replay.content_hash != row.content_hash:
                raise ActionPolicyError("idempotency_conflict", 409)
            return await self.project(session, policy)
        if policy.version != expected_version:
            raise ActionPolicyError("stale_version", 409)
        if policy.state == "retired":
            raise ActionPolicyError("action_policy_retired", 409)
        session.add(row)
        policy.version += 1
        await session.flush()
        return await self.project(session, policy)

    async def update_policy(self, session, policy_id, *, actor_user_id, expected_version, display_name=None, state=None):
        await self.admin(session, actor_user_id)
        policy = await self._policy(session, policy_id, lock=True)
        if policy.version != expected_version:
            raise ActionPolicyError("stale_version", 409)
        if policy.state == "retired":
            raise ActionPolicyError("action_policy_retired", 409)
        if state is not None:
            if state not in {"draft", "active", "paused", "retired"}:
                raise ActionPolicyError("invalid_policy_state")
            if state == "active":
                revision = await self.current(session, policy.id)
                if revision is None:
                    raise ActionPolicyError("action_policy_revision_missing", 409)
                await self._revision_integrity(session, revision)
                await self._ready(session, revision)
            else:
                # 止めている間は、自動化の一覧に次の実行を残さない。
                await session.execute(update(AutomationDefinition).where(AutomationDefinition.system_key.in_(
                    [f"crowdworks:scan:{policy.id}", f"crowdworks:monitor:{policy.id}"])).values(next_run_at=None))
            policy.state = state
        if display_name is not None:
            if not isinstance(display_name, str) or not 1 <= len(display_name.strip()) <= 160:
                raise ActionPolicyError("invalid_display_name")
            policy.display_name = display_name.strip()
        policy.version += 1
        await session.flush()
        return await self.project(session, policy)

    async def _human_owner(self, session, owner_id):
        owner = await session.get(User, owner_id)
        if owner is None or not owner.is_active or await session.get(Agent, owner_id) is not None:
            raise ActionPolicyError("human_account_owner_required", 403)
        return owner

    async def _revision_integrity(self, session, revision):
        if revision is None or sha256_json(policy_content(revision)) != revision.content_hash:
            raise ActionPolicyError("action_policy_integrity_failed", 409)
        try:
            valid_constraints = normalize_policy(revision.constraints_json) == revision.constraints_json
        except (ValueError, TypeError):
            valid_constraints = False
        if revision.action_type != ACTION_TYPE or not valid_constraints:
            raise ActionPolicyError("action_policy_constraint_failed", 409)
        await self._organization(session)

    async def _ready(self, session, revision):
        connection = await session.scalar(select(ExternalConnection).where(ExternalConnection.id == revision.connection_id).execution_options(populate_existing=True))
        if connection is None or connection.provider_key != "crowdworks":
            raise ActionPolicyError("integration_provider_mismatch", 409)
        await self._human_owner(session, connection.owner_user_id)
        browser = await resolve_browser_bridge(str(connection.owner_user_id), config=self.config)
        if not browser.ready or browser.bridge is None:
            raise ActionPolicyError(browser.reason_code or "browser_backend_unavailable", 409)
        return connection

    async def _rate(self, session, revision):
        """応募上限の残り。承認待ち・応募中・期間内に応募した件数の合計を、接続ごとに数える。"""
        maximum = revision.rate_limit_json["max_actions"]
        cutoff = datetime.utcnow() - timedelta(seconds=revision.rate_limit_json["window_seconds"])
        base = [ExternalAction.connection_id == revision.connection_id,
                ExternalAction.action_type == revision.action_type]
        submitted_at = select(func.max(ExternalActionAttempt.started_at)).where(
            ExternalActionAttempt.action_id == ExternalAction.id,
            ExternalActionAttempt.status.in_(["running", "uncertain", "succeeded"])).correlate(ExternalAction).scalar_subquery()
        # 応募した時刻の記録が無い応募は、最後に更新した時刻で数える（少なく数えない）。
        used = int(await session.scalar(select(func.count()).select_from(ExternalAction).where(
            *base, ExternalAction.status == "succeeded",
            func.coalesce(submitted_at, ExternalAction.updated_at) >= cutoff)) or 0)
        used += int(await session.scalar(select(func.count()).select_from(ExternalAction).where(
            *base, ExternalAction.status.in_(["approved", "attempting", "running", "uncertain"]))) or 0)
        proposed = (await session.scalars(select(ExternalAction).where(
            *base, ExternalAction.status == "proposed"))).all()
        for action in proposed:
            if used >= maximum:
                break
            used += int(await self._proposal_is_currently_approvable(session, action))
        return max(0, maximum - used)

    async def _proposal_is_currently_approvable(self, session, action):
        """募集が終わった応募案は、承認待ちの件数に入れない。"""
        if action.opportunity_id is None or action.application_draft_id is None:
            return False
        opportunity = await session.get(EngagementOpportunity, action.opportunity_id)
        if opportunity is None:
            return False
        connection = await session.get(ExternalConnection, action.connection_id)
        if not _is_crowdworks_opportunity(connection, opportunity):
            # Preserve reservation semantics for non-CrowdWorks engagement use.
            return True

        metadata = opportunity.metadata_json if isinstance(opportunity.metadata_json, dict) else {}
        if (
            str(metadata.get("external_action_id") or "") != str(action.id)
            or str(metadata.get("external_action_status") or "").lower() != "proposed"
            or str(metadata.get("application_draft_id") or "") != str(action.application_draft_id)
        ):
            return False
        draft = await session.get(ApplicationDraft, action.application_draft_id)
        if (
            draft is None
            or draft.opportunity_id != opportunity.id
            or int(draft.version or 0) != int(action.application_draft_version or 0)
            or str(metadata.get("application_draft_hash") or "") != str(draft.draft_hash or "")
        ):
            return False
        evaluation = await session.scalar(
            select(OpportunityEvaluation)
            .where(OpportunityEvaluation.opportunity_id == opportunity.id)
            .order_by(OpportunityEvaluation.version.desc(), OpportunityEvaluation.id.desc())
            .limit(1)
        )
        projected = _crowdworks_opportunity_projection(
            opportunity,
            {**opportunity.to_safe_dict(), "drafts": [draft.to_safe_dict()]},
            evaluation,
        )
        return projected.get("approval_available") is True

    async def proposal_capacity(self, session, *, policy_revision_id):
        """応募案をあと何件作れるか。0 なら作らない。"""
        revision = await session.get(AgentActionPolicyRevision, uid(policy_revision_id))
        if revision is None:
            raise ActionPolicyError("action_policy_not_found", 404)
        policy = await self._policy(session, revision.policy_id)
        current = await self.current(session, policy.id)
        if policy.state != "active" or current is None or current.id != revision.id:
            raise ActionPolicyError("action_policy_stale", 409)
        await self._revision_integrity(session, revision)
        return await self._rate(session, revision)
