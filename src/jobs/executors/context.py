from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class ExecutorContext:
    config: Any
    session_factory: Callable[..., Any] | None = None
    owner_user_id: str | None = None
    mcp_server_entry: str | None = None
    workspace_root: str | None = None
    # edition:personal begin personal-ai
    muse_adapter: Any | None = None
    # edition:personal end personal-ai
    engine: Any | None = None

    # edition:personal begin personal-ai
    async def resolve_muse_authority(
        self, owner_id: str, agent_id: str, revision_id: str, *, job_id=None, step_id=None, attempt_id=None,
    ) -> dict[str, Any] | None:
        """Resolve delegation for a running card, or for a pinned revision."""
        import inspect
        import uuid
        from src.memory.models.agent_identity import AgentRevision

        if self.session_factory is None:
            return None
        try:
            revision_uuid = uuid.UUID(str(revision_id))
            agent_uuid = uuid.UUID(str(agent_id))
        except (ValueError, TypeError, AttributeError):
            return None
        session = self.session_factory()
        if inspect.isawaitable(session):
            session = await session
        try:
            revision = session.get(AgentRevision, revision_uuid)
            if inspect.isawaitable(revision):
                revision = await revision
            if revision is None or revision.agent_id != agent_uuid:
                return None
            if job_id:
                from src.memory.models import Agent
                from src.services.kanban_attempts import active_attempt
                from src.services.agent_authority import resolve_job_authority

                # The card's owner asked for exactly this running attempt.
                active = await active_attempt(session, card_id=job_id, attempt_id=attempt_id, agent_id=agent_uuid,
                                              revision_id=revision_uuid, owner_id=owner_id)
                if not active:
                    return None
                card = active.card
                authority = await resolve_job_authority(
                    session, agent=await session.get(Agent, agent_uuid), revision=revision,
                    actor_user_id=card.owner_id, project_id=card.project_id, config=self.config)
                return {"owner_id": owner_id, "agent_id": str(agent_uuid), "agent_revision_id": str(revision_uuid),
                        "capabilities": sorted(authority.capabilities)}
            ceiling = revision.capability_ceiling_json
            if not isinstance(ceiling, list) or not all(isinstance(item, str) for item in ceiling):
                return None
            return {"owner_id": owner_id, "agent_id": str(agent_uuid),
                    "agent_revision_id": str(revision_uuid), "capabilities": list(ceiling)}
        finally:
            closed = session.close()
            if inspect.isawaitable(closed):
                await closed
    # edition:personal end personal-ai


# edition:personal begin personal-ai
def build_muse_adapter(context: ExecutorContext) -> Any | None:
    """Construct the existing Muse ports when the remote target is enabled."""
    from collections.abc import Mapping

    config = context.config
    getter = getattr(config, "get", None)
    if not callable(getter):
        return None
    target = getter("remote_targets.muse", None)
    if not isinstance(target, Mapping):
        section = getter("remote_targets", {})
        target = section.get("muse", {}) if isinstance(section, Mapping) else {}
    if not isinstance(target, Mapping) or str(target.get("enabled", "")).lower() not in {"true", "1", "yes", "on"}:
        return None
    # These are the prerequisites enforced by MuseRemoteTargetResolver.
    # Keep an unconfigured registry usable, with Muse reporting UNAVAILABLE.
    if context.session_factory is None:
        return None
    if not all(target.get(key) for key in ("state_root", "vm_id", "allowed_owner_ids")):
        return None
    if not (target.get("auth_fingerprint") or target.get("credential_identity_hash")):
        return None
    if not any(target.get(key) for key in ("credential_ref", "owner_credential_refs", "credentials_by_owner", "credential_refs")):
        return None
    # Authentication can be renewed after the registry is built.  Keep the
    # adapter available and let the resolver enforce its current value on
    # every call instead of freezing an unauthenticated startup state.
    if str(target.get("egress_enabled", "")).lower() not in {"true", "1", "yes", "on"}:
        return None
    from src.services.muse_remote_execution import MuseRemoteClient, MuseRemoteExecutionAdapter
    from src.services.muse_remote_session_store import (MuseRemotePrivacyGateway, MuseRemoteSessionStore, MuseRemoteTargetResolver)

    from src.services.shared_resources.muse import muse_section
    from src.services.muse_remote_execution import managed_muse_cli_executable

    executable = managed_muse_cli_executable()
    if executable is None:
        return None

    class _SessionManager:
        def get_session(self) -> Any:
            return session_factory()

    session_factory = context.session_factory
    manager = _SessionManager() if session_factory else None
    return MuseRemoteExecutionAdapter(
        client=MuseRemoteClient(executable=str(executable)),
        admission=lambda **kwargs: muse_section(maintenance=False, config=config, session_factory=session_factory, **kwargs),
        credential_resolver=MuseRemoteTargetResolver(config, job_team_allowed=True),
        binding_store=MuseRemoteSessionStore(manager),
        privacy_gateway=MuseRemotePrivacyGateway(config),
        wait_seconds=target.get("wait_seconds", 30.0),
        reconcile_timeout_seconds=target.get("reconcile_timeout_seconds", 120.0),
        poll_interval_seconds=target.get("poll_interval_seconds", 2.0),
    )
# edition:personal end personal-ai
