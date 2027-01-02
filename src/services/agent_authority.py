"""Fail-closed effective authority resolver for generic Agents.

The resolver deliberately computes an intersection of independent ceilings. It
does not read Character prompts/tools, Persona text, Team IDs, execution
profiles, model output, or client payloads as grants.  Durable relationship
rows are queried fresh for every decision so revoked assignments cannot remain
cached in a worker.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import inspect
import hashlib
import json
from typing import Any, Iterable, Mapping
from uuid import UUID

from sqlalchemy import select

from ..memory.database import get_database_manager
from ..memory.models import (
    Agent,
    AgentOrganizationProfile,
    AgentProjectGrant,
    AgentRevision,
    AgentSpaceAssignment,
    Organization,
    # edition:personal begin sns
    Persona,
    # edition:personal end sns
    PersonaOperatorAssignment,
    Project,
    Space,
    User,
)
from ..memory.project_repository import ProjectRepository
from .agent_capabilities import AGENT_CAPABILITY_CATALOG
from .agent_revision_v2 import revision_tool_ids
from .project_permissions import normalize_project_member_permissions
from ..features import Features


_AUTHORITY_CAPABILITY_ALIASES = {
    "external_action": "media",
    "external_publish": "media",
    "media_publish": "media",
}


@dataclass(frozen=True, slots=True)
class AuthorityDecision:
    """Safe, audit-friendly authority result."""

    allowed: bool
    agent_id: str | None = None
    agent_revision_id: str | None = None
    organization_id: str | None = None
    project_id: str | None = None
    space_id: str | None = None
    persona_id: str | None = None
    requested_capability: str | None = None
    capabilities: frozenset[str] = field(default_factory=frozenset)
    deny_reasons: tuple[str, ...] = ()
    permission_controls_enabled: bool = True

    @property
    def denied(self) -> bool:
        return not self.allowed

    @property
    def is_allowed(self) -> bool:
        return self.allowed

    @property
    def reason(self) -> str | None:
        return self.deny_reasons[0] if self.deny_reasons else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "agent_id": self.agent_id,
            "agent_revision_id": self.agent_revision_id,
            "organization_id": self.organization_id,
            "project_id": self.project_id,
            "space_id": self.space_id,
            "persona_id": self.persona_id,
            "requested_capability": self.requested_capability,
            "capabilities": sorted(self.capabilities),
            "deny_reasons": list(self.deny_reasons),
            "reason": self.reason,
        }


def _parse_uuid(value: Any) -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


async def owner_controls_scope_allowed(
    session: Any, *, actor_id: Any, project: Any | None,
    project_required: bool = False, space_id: Any | None = None,
    project_permission: str = "manage_settings",
) -> bool:
    """Check whether the actor owns the scope used by controls-off authority."""
    if actor_id is None or (project_required and project is None):
        return False
    project_space_id = _parse_uuid(getattr(project, "space_id", None))
    if project is not None:
        if (project.deleted_at is not None or project.owner_id != actor_id
            or not await ProjectRepository.has_permission(
                session, project.id, actor_id, project_permission
            )):
            return False
        if space_id is not None and space_id != project_space_id:
            return False
    effective_space_id = space_id or project_space_id
    if effective_space_id is not None:
        space = await session.get(Space, effective_space_id)
        if Features.is_enterprise() or space is None or space.owner_id != actor_id:
            return False
    return True


def _active_window(row: Any, *, now: datetime) -> bool:
    if str(getattr(row, "state", "")) != "active":
        return False
    start = getattr(row, "active_from", None)
    end = getattr(row, "active_until", None)
    return not (start and start > now) and not (end and end < now)


def _required_project_permission(capability: str | None) -> str:
    """Map a catalog capability to the least project ACL it requires.

    The old resolver special-cased three write names and treated every other
    capability as read.  That made newly added write-family capabilities
    accidentally executable with a read-only grant.  The canonical Team
    catalog is the authority for access class; unknown values remain
    read-only here and are rejected by the capability validator.
    """

    normalized = str(capability or "").strip()
    normalized = _AUTHORITY_CAPABILITY_ALIASES.get(normalized, normalized)
    item = AGENT_CAPABILITY_CATALOG.get(normalized) or {}
    return "write" if item.get("access") == "write" else "read"


class AgentAuthorityResolver:
    """Resolve the current effective Agent capability intersection."""

    def __init__(self, db_manager: Any | None = None, *, config: Any | None = None) -> None:
        self._db_manager = db_manager
        self.config = config

    async def _session(self):
        manager = self._db_manager or get_database_manager()
        value = manager.get_session()
        return await value if inspect.isawaitable(value) else value

    @staticmethod
    def _revision_capabilities(_revision: AgentRevision) -> set[str]:
        """Return the neutral capability definitions available to a revision.

        Team membership and Subagent topology are historical revision fields.
        The live grant ceiling is the revision's own capability list, which is
        intersected with this catalog by :meth:`resolve`.
        """

        return set(AGENT_CAPABILITY_CATALOG)

    @staticmethod
    def _revision_tool_capabilities(revision: AgentRevision) -> set[str] | None:
        """Project the exact v2 tool policy to capability families.

        ``None`` keeps concrete tool-group IDs (for example ``browser`` or
        ``chat_default``) as a presentation narrowing handled by the tool
        registry. Capability IDs and concrete tools with a known catalog
        family still narrow authority here, while the revision ceiling below
        remains the upper bound.
        """

        ids = revision_tool_ids(revision)
        if ids is None:
            return None
        capabilities = {
            item for item in ids if item in AGENT_CAPABILITY_CATALOG
        }
        try:
            from ..llm.tool_policy import (
                _AGENT_REVISION_TOOL_GROUPS,
                agent_capability_ids_for_tool,
            )

            for item in ids:
                capabilities.update(
                    capability
                    for capability in agent_capability_ids_for_tool(item)
                    if capability in AGENT_CAPABILITY_CATALOG
                )
                if item in AGENT_CAPABILITY_CATALOG:
                    # A tool-group ID can share its name with a catalog ID that
                    # its member tools are not authorized by (a feature module's tool
                    # group whose tools run under ``external_action_propose``).  The
                    # ID then only selects those tools, so the capabilities the
                    # tools actually require must stay reachable; otherwise the
                    # ceiling intersects to nothing and every call is denied.
                    member_capabilities = {
                        capability
                        for member in _AGENT_REVISION_TOOL_GROUPS.get(item, ())
                        for capability in agent_capability_ids_for_tool(member)
                        if capability in AGENT_CAPABILITY_CATALOG
                    }
                    if item not in member_capabilities:
                        capabilities.update(member_capabilities)
        except Exception:
            # Tool-policy loading is optional for read-only authority checks;
            # the stored capability ceiling remains authoritative.
            pass
        # Empty explicit lists mean no concrete Agent tools. An unrecognised
        # non-empty group remains a registry-level narrowing, so do not turn
        # it into a false authority denial here.
        return capabilities if capabilities or not ids else None

    @staticmethod
    def _policy_capabilities(policy: Any, key: str) -> set[str] | None:
        if not isinstance(policy, Mapping) or key not in policy:
            return None
        value = policy.get(key)
        if not isinstance(value, (list, tuple, set)):
            return set()
        if any(str(item).strip() not in AGENT_CAPABILITY_CATALOG for item in value):
            return set()
        return {
            str(item).strip()
            for item in value
            if str(item).strip() in AGENT_CAPABILITY_CATALOG
        }

    @staticmethod
    def _policy_scope_allows(policy: Any, key: str, value: UUID | None) -> bool | None:
        """Evaluate optional bounded project/space/persona scope lists.

        ``None`` means the policy did not declare a scope.  A malformed or
        empty declared list is a deny, never an implicit unrestricted grant.
        """

        if not isinstance(policy, Mapping) or key not in policy:
            return None
        raw = policy.get(key)
        if value is None:
            return None
        if not isinstance(raw, (list, tuple, set, frozenset)):
            return False
        allowed = {str(item).strip() for item in raw if str(item).strip()}
        return str(value) in allowed

    @staticmethod
    def _policy_permission_allows(policy: Any, capability: str | None, *, scope: str | None = None) -> bool | None:
        if not isinstance(policy, Mapping) or not capability:
            return None
        key = "permissions"
        if scope and f"{scope}_permissions" in policy:
            key = f"{scope}_permissions"
        if key not in policy:
            return None
        raw = policy.get(key)
        required = _required_project_permission(capability)
        if isinstance(raw, Mapping):
            return raw.get(required) is True
        if isinstance(raw, (list, tuple, set, frozenset)):
            # A list is a compact ceiling (e.g. ["read"]); write requires an
            # explicit write token and is not implied by read.
            return required in {str(item).strip() for item in raw}
        return False

    async def resolve(
        self,
        *,
        session: Any | None = None,
        agent_id: Any,
        revision_id: Any | None = None,
        actor_user_id: Any | None = None,
        permission_controls_snapshot: Any = True,
        project_id: Any | None = None,
        space_id: Any | None = None,
        persona_id: Any | None = None,
        required_capability: str | None = None,
        tool_capabilities: Iterable[str] | None = None,
        harness_capabilities: Iterable[str] | None = None,
        tool_policy: Any | None = None,
        external_action_approved: bool | None = None,
        external_action_policy: Any | None = None,
        _backend_execution_without_agent_tools: bool = False,
        _owner_job: bool = False,
    ) -> AuthorityDecision:
        aid = _parse_uuid(agent_id)
        rid = _parse_uuid(revision_id)
        pid = _parse_uuid(project_id)
        sid = _parse_uuid(space_id)
        personaid = _parse_uuid(persona_id)
        requested = str(required_capability or "").strip() or None
        requested_catalog_capability = _AUTHORITY_CAPABILITY_ALIASES.get(requested, requested)
        reasons: list[str] = []
        if aid is None:
            return AuthorityDecision(False, requested_capability=requested, deny_reasons=("invalid_agent",))
        for raw, parsed, reason in (
            (revision_id, rid, "invalid_revision"),
            (project_id, pid, "invalid_project"),
            (space_id, sid, "invalid_space"),
            (persona_id, personaid, "invalid_persona"),
        ):
            if raw not in (None, "") and parsed is None:
                return AuthorityDecision(False, agent_id=str(aid), requested_capability=requested, deny_reasons=(reason,))
        if revision_id not in (None, "") and rid is None:
            return AuthorityDecision(False, agent_id=str(aid), requested_capability=requested, deny_reasons=("invalid_revision",))
        if requested and requested_catalog_capability not in AGENT_CAPABILITY_CATALOG:
            return AuthorityDecision(False, agent_id=str(aid), agent_revision_id=str(rid) if rid else None, requested_capability=requested, deny_reasons=("unknown_capability",))
        owns_session = session is None
        if owns_session:
            session = await self._session()
        try:
            agent = await session.get(Agent, aid, populate_existing=True)
            if agent is None:
                reasons.append("agent_not_found")
                return AuthorityDecision(False, agent_id=str(aid), requested_capability=requested, deny_reasons=tuple(reasons))
            if str(agent.state or "") != "active":
                reasons.append("agent_inactive")
            actor_id = _parse_uuid(actor_user_id)
            human = await session.get(User, actor_id, populate_existing=True) if actor_id else None
            # An owner-delegated Job uses the owner's live rights independently
            # of Chat revision preferences. Neither path crosses owner boundaries.
            controls_off = ((_owner_job or (permission_controls_snapshot is False
                and getattr(agent, "permission_controls_enabled", None) is False))
                and str(agent.state or "") == "active" and actor_id is not None
                and agent.created_by is not None and agent.created_by == actor_id
                and human is not None and getattr(human, "is_active", None) is True)
            # Permission controls may be disabled only in the creator's own
            # scope. Space membership alone never grants this exception.
            scoped_project = await session.get(Project, pid) if pid is not None else None
            if pid is None and personaid is not None:
                scoped_persona = None
                # edition:personal begin sns
                scoped_persona = await session.get(Persona, personaid)
                # edition:personal end sns
                inferred_id = getattr(scoped_persona, "project_id", None)
                if inferred_id is not None:
                    scoped_project = await session.get(Project, inferred_id)
                    if scoped_project is None:
                        controls_off = False
            scoped_space_id = _parse_uuid(getattr(scoped_project, "space_id", None))
            if controls_off:
                controls_off = await owner_controls_scope_allowed(
                    session, actor_id=actor_id, project=scoped_project,
                    project_required=pid is not None, space_id=sid,
                )
            if controls_off and sid is None and scoped_space_id is not None:
                sid = scoped_space_id

            async def owner_project_access(project, capability):
                if not controls_off or project is None or project.deleted_at is not None:
                    return False
                return (await ProjectRepository.has_permission(session, project.id, actor_id, "manage_settings")
                    and await ProjectRepository.has_permission(session, project.id, actor_id,
                        _required_project_permission(capability)))
            revision: AgentRevision | None
            if rid is not None:
                revision = await session.get(AgentRevision, rid)
                if revision is None or revision.agent_id != aid:
                    reasons.append("revision_not_bound")
                    revision = None
                else:
                    from .agent_revision_v2 import latest_restoration
                    boundary = await latest_restoration(session, aid)
                    if boundary and revision.version < boundary.version:
                        reasons.append("revision_before_restoration")
                        revision = None
            else:
                revision = (await session.execute(select(AgentRevision).where(AgentRevision.agent_id == aid).order_by(AgentRevision.version.desc()))).scalars().first()
                if revision is None:
                    reasons.append("revision_missing")
            organization = (await session.execute(select(Organization).where(Organization.singleton_key == "installation"))).scalar_one_or_none()
            if organization is None:
                reasons.append("organization_missing")
            elif str(organization.autonomy_level or "disabled") == "disabled":
                reasons.append("organization_runtime_disabled")
            if organization is not None and isinstance(getattr(organization, "policy_json", None), Mapping):
                if (requested or controls_off) and organization.policy_json.get("allow_agent_runtime") is False:
                    reasons.append("organization_policy_denied")
                if requested in {"external_action", "external_publish", "media_publish"} and organization.policy_json.get("allow_external_actions") is False:
                    reasons.append("organization_external_actions_denied")
            if requested == "external_action_propose":
                if not (Features.autonomous_agent_runtime()):
                    reasons.append("agent_runtime_disabled")
                agent_policy = getattr(organization, "policy_json", None)
                if not isinstance(agent_policy, Mapping) or agent_policy.get("allow_agent_runtime") is not True:
                    reasons.append("organization_policy_denied")
                if not isinstance(agent_policy, Mapping) or agent_policy.get("allow_external_actions") is not True:
                    reasons.append("organization_external_actions_denied")
            if revision is not None:
                revision_caps = {
                    str(item).strip()
                    for item in (revision.capability_ceiling_json or [])
                    if str(item).strip() in AGENT_CAPABILITY_CATALOG
                }
                catalog_caps = self._revision_capabilities(revision)
                effective = revision_caps & catalog_caps if revision_caps else set()
                v2_tool_caps = self._revision_tool_capabilities(revision)
                if controls_off and revision.agent_id == aid:
                    effective = set(AGENT_CAPABILITY_CATALOG)
                    v2_tool_caps = None
                if v2_tool_caps is not None and not _backend_execution_without_agent_tools:
                    effective &= v2_tool_caps
                org_policy = getattr(organization, "policy_json", None) if organization else None
                org_caps = self._policy_capabilities(org_policy, "allowed_capabilities")
                if isinstance(org_policy, Mapping) and "allowed_capabilities" in org_policy:
                    raw_org_caps = org_policy.get("allowed_capabilities")
                    if not isinstance(raw_org_caps, (list, tuple, set)) or any(
                        str(item).strip() not in AGENT_CAPABILITY_CATALOG
                        for item in raw_org_caps
                    ):
                        reasons.append("organization_policy_invalid")
                if org_caps is not None and not (controls_off and not Features.is_enterprise()):
                    effective &= org_caps
                for scope_key, selected in (("spaces", sid), ("projects", pid), ("personas", personaid)):
                    allowed_scope = self._policy_scope_allows(org_policy, scope_key, selected)
                    if allowed_scope is False:
                        reasons.append(f"organization_{scope_key}_denied")
                policy_permission = self._policy_permission_allows(org_policy, requested)
                if policy_permission is False:
                    reasons.append("organization_permission_denied")
                for permission_scope in ("project", "space", "persona"):
                    scoped_permission = self._policy_permission_allows(
                        org_policy,
                        requested,
                        scope=permission_scope,
                    )
                    if scoped_permission is False:
                        reasons.append(f"organization_{permission_scope}_permission_denied")
            else:
                effective = set()

            if pid is not None:
                project = await session.get(Project, pid)
                if project is None or getattr(project, "deleted_at", None) is not None:
                    reasons.append("project_not_found")
                if sid is None and project is not None:
                    sid = _parse_uuid(getattr(project, "space_id", None))
                elif project is not None and sid != _parse_uuid(getattr(project, "space_id", None)):
                    reasons.append("space_project_mismatch")
                grant_query = select(AgentProjectGrant).where(
                    AgentProjectGrant.agent_id == aid, AgentProjectGrant.project_id == pid,
                    AgentProjectGrant.state == "active")
                project_grants = (await session.execute(grant_query)).scalars().all()
                grant = next((item for item in project_grants if item.state == "active"), None)
                if await owner_project_access(project, requested):
                    pass
                elif grant is None or not _active_window(grant, now=datetime.utcnow()):
                    reasons.append("project_grant_missing")
                else:
                    permission = _required_project_permission(requested)
                    permissions = normalize_project_member_permissions(grant.permissions)
                    if permissions.get(permission) is not True:
                        reasons.append("project_permission_denied")
                    if requested_catalog_capability and requested_catalog_capability not in effective:
                        reasons.append("capability_ceiling_denied")
            if sid is not None:
                assignment_query = select(AgentSpaceAssignment).where(
                    AgentSpaceAssignment.agent_id == aid, AgentSpaceAssignment.space_id == sid,
                    AgentSpaceAssignment.state == "active")
                assignments = (await session.execute(assignment_query)).scalars().all()
                active_assignments = [
                    assignment
                    for assignment in assignments
                    if _active_window(assignment, now=datetime.utcnow())
                ]
                if not active_assignments:
                    if not controls_off:
                        reasons.append("space_assignment_missing")
                else:
                    for assignment in active_assignments:
                        ceiling = self._policy_capabilities(
                            getattr(assignment, "policy_ceiling_json", None),
                            "allowed_capabilities",
                        )
                        if ceiling is not None:
                            effective &= ceiling
                        space_policy = getattr(
                            assignment, "policy_ceiling_json", None
                        )
                        space_permission = self._policy_permission_allows(
                            space_policy,
                            requested,
                            scope="space",
                        )
                        if space_permission is False:
                            reasons.append("space_permission_denied")
            try:
                profile = await session.get(AgentOrganizationProfile, aid)
            except Exception as exc:
                # A missing table during a rolling pre-WS01 deployment is the
                # only compatibility exception.  Any other lookup failure is
                # an unavailable authority dependency and therefore denies
                # rather than silently dropping the profile ceiling.
                detail = str(exc).casefold()
                if "no such table" in detail and "agent_organization_profile" in detail:
                    profile = None
                elif "undefinedtable" in detail and "agent_organization_profile" in detail:
                    profile = None
                else:
                    profile = None
                    reasons.append("organization_profile_dependency_unavailable")
            if profile is not None:
                if str(profile.employment_state or "") not in {"active", "contractor"}:
                    reasons.append("employment_inactive")
                if str(profile.autonomy_level or "disabled") == "disabled":
                    reasons.append("organization_profile_runtime_disabled")
                profile_caps = self._policy_capabilities(getattr(profile, "company_permission_ceiling_json", None), "capabilities")
                if profile_caps is not None:
                    effective &= profile_caps
                profile_policy = getattr(profile, "company_permission_ceiling_json", None)
                if isinstance(profile_policy, Mapping) and isinstance(profile_policy.get("permissions"), Mapping):
                    permission_map = profile_policy["permissions"]
                    required_permission = _required_project_permission(requested)
                    if requested and required_permission in permission_map and permission_map.get(required_permission) is not True:
                        reasons.append("company_permission_ceiling_denied")
                if isinstance(profile_policy, Mapping):
                    for scope_key, selected in (
                        ("spaces", sid),
                        ("projects", pid),
                        ("personas", personaid),
                    ):
                        if scope_key not in profile_policy:
                            continue
                        raw_scope = profile_policy.get(scope_key)
                        allowed_scope = {
                            str(item).strip()
                            for item in raw_scope
                            if str(item).strip()
                        } if isinstance(raw_scope, (list, tuple, set, frozenset)) else set()
                        if selected is None or str(selected) not in allowed_scope:
                            reasons.append(f"company_{scope_key}_ceiling_denied")
                profile_permission = self._policy_permission_allows(profile_policy, requested)
                if profile_permission is False:
                    reasons.append("company_permission_ceiling_denied")
            if personaid is not None:
                persona = None
                # edition:personal begin sns
                persona = await session.get(Persona, personaid)
                # edition:personal end sns
                if persona is None:
                    reasons.append("persona_not_found")
                elif str(getattr(persona, "state", "")) in {"archived", "retired"}:
                    reasons.append("persona_inactive")
                elif getattr(persona, "project_id", None) is not None:
                    # A PersonaOperatorAssignment is not a project ACL.  If
                    # the Persona is project-bound, resolve that canonical
                    # project and require a separate AgentProjectGrant even
                    # when the caller omitted project_id from the query.
                    persona_project_id = _parse_uuid(persona.project_id)
                    if pid is not None and persona_project_id != pid:
                        reasons.append("persona_project_mismatch")
                    elif pid is None:
                        pid = persona_project_id
                        project = await session.get(Project, persona_project_id)
                        if project is None or getattr(project, "deleted_at", None) is not None:
                            reasons.append("project_not_found")
                        if sid is not None and project is not None and sid != _parse_uuid(getattr(project, "space_id", None)):
                            reasons.append("space_project_mismatch")
                        grant = (
                            (await session.execute(
                                select(AgentProjectGrant).where(
                                    AgentProjectGrant.agent_id == aid,
                                    AgentProjectGrant.project_id == persona_project_id,
                                    AgentProjectGrant.state == "active",
                                )
                            )).scalars().first()
                            if project is not None and persona_project_id is not None
                            else None
                        )
                        if await owner_project_access(project, requested):
                            pass
                        elif grant is None or not _active_window(grant, now=datetime.utcnow()):
                            reasons.append("project_grant_missing")
                        else:
                            permission = _required_project_permission(requested)
                            if normalize_project_member_permissions(grant.permissions).get(permission) is not True:
                                reasons.append("project_permission_denied")
                            if requested_catalog_capability and requested_catalog_capability not in effective:
                                reasons.append("capability_ceiling_denied")
                        if project is not None and sid is None:
                            sid = _parse_uuid(getattr(project, "space_id", None))
                            if sid is not None:
                                inferred_space_assignments = (
                                    await session.execute(
                                        select(AgentSpaceAssignment).where(
                                            AgentSpaceAssignment.agent_id == aid,
                                            AgentSpaceAssignment.space_id == sid,
                                            AgentSpaceAssignment.state == "active",
                                        )
                                    )
                                ).scalars().all()
                                inferred_space_assignments = [
                                    item
                                    for item in inferred_space_assignments
                                    if _active_window(item, now=datetime.utcnow())
                                ]
                                if not inferred_space_assignments:
                                    if not controls_off:
                                        reasons.append("space_assignment_missing")
                                else:
                                    for inferred_space_assignment in inferred_space_assignments:
                                        inferred_ceiling = self._policy_capabilities(
                                            getattr(
                                                inferred_space_assignment,
                                                "policy_ceiling_json",
                                                None,
                                            ),
                                            "allowed_capabilities",
                                        )
                                        if inferred_ceiling is not None:
                                            effective &= inferred_ceiling
                                        inferred_permission = self._policy_permission_allows(
                                            getattr(
                                                inferred_space_assignment,
                                                "policy_ceiling_json",
                                                None,
                                            ),
                                            requested,
                                            scope="space",
                                        )
                                        if inferred_permission is False:
                                            reasons.append("space_permission_denied")
                assignments = (
                    await session.execute(
                        select(PersonaOperatorAssignment).where(
                            PersonaOperatorAssignment.agent_id == aid,
                            PersonaOperatorAssignment.persona_id == personaid,
                            PersonaOperatorAssignment.state == "active",
                        )
                    )
                ).scalars().all()
                active_assignments = [
                    item
                    for item in assignments
                    if _active_window(item, now=datetime.utcnow())
                ]
                persona_roles = org_policy.get("persona_roles") if isinstance(org_policy, Mapping) else None
                if persona_roles is not None:
                    allowed_roles = {
                        str(item).strip().lower()
                        for item in persona_roles
                        if str(item).strip()
                    } if isinstance(persona_roles, (list, tuple, set, frozenset)) else set()
                    active_assignments = [
                        item
                        for item in active_assignments
                        if str(getattr(item, "role", "") or "").strip().lower()
                        in allowed_roles
                    ]
                if not active_assignments:
                    reasons.append("persona_assignment_missing")
                else:
                    # A personal Persona has no project grant to carry owner
                    # authorization.  Require the explicit operator assignment
                    # to have been issued by that Persona's owner; a global
                    # admin may manage the row, but cannot silently turn that
                    # management action into an Agent operating grant.
                    authorized_assignments = active_assignments
                    if (
                        getattr(persona, "project_id", None) is None
                        and getattr(persona, "owner_user_id", None) is not None
                    ):
                        authorized_assignments = [
                            item
                            for item in active_assignments
                            if str(getattr(item, "assigned_by", ""))
                            == str(persona.owner_user_id)
                        ]
                        if not authorized_assignments:
                            reasons.append("persona_owner_authorization_missing")
                    for assignment in authorized_assignments:
                        persona_caps = {
                            str(item).strip()
                            for item in (assignment.capability_ceiling_json or [])
                            if str(item).strip()
                            in AGENT_CAPABILITY_CATALOG
                        }
                        if persona_caps:
                            effective &= persona_caps
            if tool_capabilities is None and tool_policy is not None:
                if isinstance(tool_policy, Mapping):
                    tool_capabilities = tool_policy.get(
                        "capabilities",
                        tool_policy.get(
                            "capability_ids", tool_policy.get("allowed_capabilities")
                        ),
                    )
                else:
                    tool_capabilities = getattr(
                        tool_policy,
                        "capabilities",
                        getattr(tool_policy, "allowed_capabilities", None),
                    )
            if external_action_approved is None and external_action_policy is not None:
                if isinstance(external_action_policy, Mapping):
                    external_action_approved = external_action_policy.get("approved")
                else:
                    external_action_approved = getattr(
                        external_action_policy, "approved", None
                    )
            if tool_capabilities is not None:
                raw_tool = {str(item).strip() for item in tool_capabilities if str(item).strip()}
                if any(item not in AGENT_CAPABILITY_CATALOG for item in raw_tool):
                    reasons.append("invalid_tool_capabilities")
                effective &= raw_tool & set(AGENT_CAPABILITY_CATALOG)
            if harness_capabilities is not None:
                raw_harness = {str(item).strip() for item in harness_capabilities if str(item).strip()}
                if any(item not in AGENT_CAPABILITY_CATALOG for item in raw_harness):
                    reasons.append("invalid_harness_capabilities")
                effective &= raw_harness & set(AGENT_CAPABILITY_CATALOG)
            if external_action_approved is False or (
                requested in {"external_action", "external_publish", "media_publish"}
                and not (_owner_job and controls_off)
                and external_action_approved is not True
            ):
                reasons.append("external_action_approval_required")
            if requested_catalog_capability in AGENT_CAPABILITY_CATALOG and AGENT_CAPABILITY_CATALOG[requested_catalog_capability].get("access") == "write" and not Features.autonomous_agent_runtime():
                reasons.append("autonomous_runtime_disabled")
            # Re-evaluate organization scope lists after Persona inference has
            # filled project/space IDs.  The first pass intentionally skips
            # unresolved optional dimensions rather than denying a valid
            # project-bound Persona call prematurely.
            org_policy = getattr(organization, "policy_json", None) if organization else None
            for scope_key, selected in (("spaces", sid), ("projects", pid), ("personas", personaid)):
                allowed_scope = self._policy_scope_allows(org_policy, scope_key, selected)
                if allowed_scope is False:
                    reasons.append(f"organization_{scope_key}_denied")
            for permission_scope in ("project", "space", "persona"):
                scoped_permission = self._policy_permission_allows(
                    org_policy,
                    requested,
                    scope=permission_scope,
                )
                if scoped_permission is False:
                    reasons.append(f"organization_{permission_scope}_permission_denied")
            if requested_catalog_capability and requested_catalog_capability not in effective:
                reasons.append("capability_denied")
            if requested_catalog_capability in AGENT_CAPABILITY_CATALOG:
                catalog_entry = AGENT_CAPABILITY_CATALOG[requested_catalog_capability]
                if catalog_entry.get("access") == "write" and not Features.autonomous_agent_runtime():
                    reasons.append("autonomous_runtime_disabled")
                family = str(catalog_entry.get("family") or "")
                # A verified owner's personal Docs and Inbox have no Project.
                # The resource service rechecks ACLs on each concrete target.
                if family in {"project", "docs"} and pid is None and not controls_off:
                    reasons.append("project_scope_required")
                if family in {
                    "media",
                    # edition:personal begin media
                    "spotify",
                    # edition:personal end media
                } and personaid is None:
                    reasons.append("persona_scope_required")
            if requested in {"external_action", "external_publish", "media_publish"} and pid is None and personaid is None:
                reasons.append("external_scope_required")
            return AuthorityDecision(
                allowed=not reasons,
                agent_id=str(aid),
                agent_revision_id=str(revision.id) if revision is not None else None,
                organization_id=str(organization.id) if organization is not None else None,
                project_id=str(pid) if pid else None,
                space_id=str(sid) if sid else None,
                persona_id=str(personaid) if personaid else None,
                requested_capability=requested,
                capabilities=frozenset(effective),
                deny_reasons=tuple(dict.fromkeys(reasons)),
                permission_controls_enabled=not (controls_off and revision is not None and
                    (pid is None or await owner_project_access(await session.get(Project, pid), requested))),
            )
        finally:
            if owns_session:
                await session.close()


@dataclass(frozen=True)
class ExecutionAuthority:
    """The effective authority one Agent revision executes with.

    Chat and Job derive what they expose and what the guard allows from this
    single value, so a permission-controls-OFF Agent has the same technical
    ceiling in both. ``capabilities`` is the ceiling used by the guard and by
    tool exposure; ``tool_ids`` is the revision tool-id projection (``None``
    when controls are OFF: tools are not narrowed by id, as in Chat);
    ``exposure_tool_ids`` records the role preference. ``job_tool_ids`` gives the callable families.
    """

    permission_controls_enabled: bool
    capabilities: frozenset[str]
    tool_ids: tuple[str, ...] | None
    exposure_tool_ids: tuple[str, ...]
    delegate_policy: Mapping[str, Any] | None
    allowed_subagent_ids: tuple[str, ...]
    owner_delegated: bool = False


def _revision_ceiling(revision: Any) -> frozenset[str]:
    """The revision ceiling normalized like ``AgentExecutionBindingSnapshot``."""
    raw = getattr(revision, "capability_ceiling_json", None)
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(token for item in list(raw)[:128] if (token := str(item or "").strip()))


def _controls_off_exposure(capabilities: Iterable[str], revision_ids: Iterable[str] | None) -> tuple[str, ...]:
    """Return the preferred tools of a role, independent of the Job's callable tools."""
    from ..llm.tool_policy import _AGENT_REVISION_TOOL_GROUPS, _AGENT_TOOL_CAPABILITY_FAMILIES

    allowed = set(capabilities)
    return tuple(dict.fromkeys(
        item for item in (revision_ids or ())
        if (item in allowed if item in _AGENT_TOOL_CAPABILITY_FAMILIES
            else item not in AGENT_CAPABILITY_CATALOG or item in _AGENT_REVISION_TOOL_GROUPS)
    ))


async def resolve_execution_authority(
    session: Any, *, agent: Any, revision: Any, actor_user_id: Any, project_id: Any,
    permission_controls_snapshot: Any, config: Any = None, _owner_job: bool = False,
) -> ExecutionAuthority:
    """Resolve the one effective authority shared by Chat turns and Job Attempts.

    Controls OFF is accepted only when the resolver verifies the creator's own
    live scope (owner, Project ACL, organization and Space ceilings); any
    other result keeps the revision's own ceiling and tool ids.
    """
    from .agent_revision_v2 import revision_delegate_policy

    revision_ids = revision_tool_ids(revision)
    if _owner_job or permission_controls_snapshot is False:
        decision = await AgentAuthorityResolver(config=config).resolve(
            session=session, agent_id=getattr(agent, "id", None), revision_id=getattr(revision, "id", None),
            actor_user_id=actor_user_id, permission_controls_snapshot=permission_controls_snapshot, project_id=project_id,
            _owner_job=_owner_job,
        )
        if decision.allowed and decision.permission_controls_enabled is False:
            capabilities = frozenset(decision.capabilities)
            return ExecutionAuthority(
                permission_controls_enabled=False, capabilities=capabilities, tool_ids=None,
                exposure_tool_ids=_controls_off_exposure(capabilities, revision_ids),
                owner_delegated=_owner_job,
                delegate_policy=None, allowed_subagent_ids=(),
            )
    return ExecutionAuthority(
        permission_controls_enabled=True, capabilities=_revision_ceiling(revision),
        tool_ids=tuple(revision_ids) if revision_ids is not None else None,
        exposure_tool_ids=tuple(revision_ids or ()),
        delegate_policy=revision_delegate_policy(revision), allowed_subagent_ids=(),
    )


async def resolve_job_authority(
    session: Any, *, agent: Any, revision: Any, actor_user_id: Any, project_id: Any,
    config: Any = None,
) -> ExecutionAuthority:
    """Resolve a server-verified owner delegation, independently of the Chat snapshot."""
    return await resolve_execution_authority(
        session, agent=agent, revision=revision, actor_user_id=actor_user_id, project_id=project_id,
        config=config, permission_controls_snapshot=None, _owner_job=True,
    )


# These registered tools have no Chat revision family. Resolve them only
# for delegated Jobs and only when installed by the runtime registry.
JOB_COMMAND_GROUPS = {"job_command_execute": frozenset({"write_command_input"})}
JOB_WORKSPACE_GROUPS = {
    "job_workspace_read": frozenset({"get_workspace_file_info", "list_workspace_tree"}),
    "job_workspace_write": frozenset({
        "create_workspace_directory", "upload_workspace_file", "delete_workspace_item",
        "move_workspace_item", "copy_workspace_item", "append_to_file", "insert_to_file", "undo_edit",
    }),
}


def job_tool_ids(authority: ExecutionAuthority) -> tuple[str, ...]:
    """Expose all available families for a verified controls-off owner.

    Revision preferences and planner declarations are not grants. The
    registry, live call guard and actual workspace still apply per call.
    """
    from ..llm.tool_policy import _AGENT_TOOL_CAPABILITY_FAMILIES

    if authority.permission_controls_enabled is not False:
        return authority.exposure_tool_ids
    families = (key for key in _AGENT_TOOL_CAPABILITY_FAMILIES if key in authority.capabilities)
    preferred = authority.exposure_tool_ids
    extra = ()
    if getattr(authority, "owner_delegated", False):
        preferred = tuple(tool for tool in preferred if not tool.startswith("deny:"))
        extra = tuple(group for group in (*JOB_WORKSPACE_GROUPS, *JOB_COMMAND_GROUPS)
                      if group.removeprefix("job_") in authority.capabilities)
    return tuple(dict.fromkeys((*preferred, *families, *extra)))


def authority_grants(authority: ExecutionAuthority, capability: str, *, shown_only: bool = False) -> bool:
    """The one judgement of whether an authority really provides ``capability``.

    The capability must be in the ceiling. With controls OFF that is enough
    (the Attempt receives all permitted families via ``job_tool_ids``).
    With controls ON, or with ``shown_only`` (does the Agent's own role show
    it?), a capability with a tool family also needs at least one of its
    tools exposed by ``exposure_tool_ids``.
    """
    from ..llm.tool_policy import _AGENT_TOOL_CAPABILITY_FAMILIES

    if capability not in authority.capabilities:
        return False
    if not shown_only and authority.permission_controls_enabled is False:
        return True
    family = _AGENT_TOOL_CAPABILITY_FAMILIES.get(capability)
    if not family:
        return True
    from ..jobs.executors.tool_bridge import exposed_tool_names

    return bool(set(family) & set(exposed_tool_names(authority.exposure_tool_ids)))


async def capability_available(
    session: Any, *, agent: Any, revision: Any, actor_user_id: Any, project_id: Any,
    permission_controls_snapshot: Any, capability: str, config: Any = None,
) -> bool:
    """Whether the effective authority permits using this capability."""
    authority = await resolve_execution_authority(
        session, agent=agent, revision=revision, actor_user_id=actor_user_id, project_id=project_id,
        permission_controls_snapshot=permission_controls_snapshot, config=config,
    )
    return authority_grants(authority, capability)


async def graph_individual_controls_off(session: Any, *, agent_id: Any, revision_id: Any,
                                        actor_user_id: Any, project_id: Any,
                                        permission_controls_snapshot: Any = True,
                                        config: Any = None) -> bool:
    """Recheck a graph actor's live owner and project boundaries before relaxing its policy."""
    decision = await AgentAuthorityResolver(config=config).resolve(
        session=session, agent_id=agent_id, revision_id=revision_id,
        actor_user_id=actor_user_id, project_id=project_id,
        permission_controls_snapshot=permission_controls_snapshot,
        required_capability="workspace_read",
    )
    return decision.allowed and getattr(decision, "permission_controls_enabled", True) is False


def run_permission_controls_snapshot(run: Any) -> bool:
    """Return OFF only from an intact persisted manifest; all unknowns stay ON."""
    manifest = getattr(run, "resolved_execution_manifest", None)
    if not isinstance(manifest, dict) or manifest.get("permission_controls_enabled") is not False:
        return True
    for key in ("agent_id", "agent_revision_id"):
        value = getattr(run, key, None)
        if not value or str(manifest.get(key) or "") != str(value):
            return True
    try:
        encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return True
    return hashlib.sha256(encoded).hexdigest() != getattr(run, "execution_manifest_hash", None)


async def resolve_agent_authority(*args: Any, **kwargs: Any) -> AuthorityDecision:
    """Convenience facade for one-shot authority inspection."""

    resolver = kwargs.pop("resolver", None)
    return await (resolver or AgentAuthorityResolver()).resolve(*args, **kwargs)


resolve_effective_agent_authority = resolve_agent_authority
resolve_effective_authority = resolve_agent_authority
AuthorityResult = AuthorityDecision
EffectiveAuthority = AuthorityDecision
AgentAuthority = AgentAuthorityResolver
AgentAuthorityResolver.resolve_effective = AgentAuthorityResolver.resolve  # type: ignore[attr-defined]


__all__ = [
    "AuthorityDecision",
    "AgentAuthorityResolver",
    "ExecutionAuthority",
    "resolve_execution_authority",
    "capability_available",
    "authority_grants",
    "job_tool_ids",
    "resolve_agent_authority",
    "resolve_effective_agent_authority",
    "resolve_effective_authority",
    "AuthorityResult",
    "EffectiveAuthority",
    "AgentAuthority",
]
