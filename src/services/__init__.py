"""
Services package for AoiTalk.

Contains service modules for various functionalities.
"""

from .mention_resolver import (
    CanonicalMention,
    MentionResolution,
    MentionResolver,
    normalize_mentions,
    resolve_mentions,
)

__all__ = [
    "ProjectContextResolver",
    "build_project_context",
    "format_minimal_project_context_for_chat_prompt",
    "format_project_context_for_chat_prompt",
    "format_project_context_for_prompt",
    "get_runtime_project_context",
    "merge_project_metadata",
    "normalize_project_metadata",
    "reset_runtime_project_context",
    "sanitize_project_context_for_chat",
    "set_runtime_project_context",
    "CanonicalMention",
    "MentionResolution",
    "MentionResolver",
    "normalize_mentions",
    "resolve_mentions",
    "ActorPrincipal",
    "ActorPrincipalError",
    "AuthorityDecision",
    "AgentAuthorityResolver",
    "AgentIdentityService",
    "AgentService",
    "OrganizationService",
    "OrganizationSettingsService",
    "OrganizationBootstrapService",
]


_PROJECT_CONTEXT_EXPORTS = {
    "ProjectContextResolver",
    "build_project_context",
    "format_minimal_project_context_for_chat_prompt",
    "format_project_context_for_chat_prompt",
    "format_project_context_for_prompt",
    "get_runtime_project_context",
    "merge_project_metadata",
    "normalize_project_metadata",
    "reset_runtime_project_context",
    "sanitize_project_context_for_chat",
    "set_runtime_project_context",
}


def __getattr__(name):
    """Lazily expose services without importing asyncio on model load.

    Alembic's minimal CI install has no greenlet. Importing task models must
    not pull ``sqlalchemy.ext.asyncio`` through this package.
    """

    if name in _PROJECT_CONTEXT_EXPORTS:
        from . import project_context

        value = getattr(project_context, name)
    elif name in {"ActorPrincipal", "ActorPrincipalError"}:
        from .actor_principal import ActorPrincipal, ActorPrincipalError

        value = {
            "ActorPrincipal": ActorPrincipal,
            "ActorPrincipalError": ActorPrincipalError,
        }[name]
    elif name in {"AuthorityDecision", "AgentAuthorityResolver"}:
        from .agent_authority import AuthorityDecision, AgentAuthorityResolver

        value = {
            "AuthorityDecision": AuthorityDecision,
            "AgentAuthorityResolver": AgentAuthorityResolver,
        }[name]
    elif name in {
        "AgentIdentityService",
        "AgentService",
        "OrganizationService",
        "OrganizationSettingsService",
        "OrganizationBootstrapService",
    }:
        from .agent_identity_service import (
            AgentIdentityService,
            AgentService,
            OrganizationService,
        )

        value = {
            "AgentIdentityService": AgentIdentityService,
            "AgentService": AgentService,
            "OrganizationService": OrganizationService,
            "OrganizationSettingsService": OrganizationService,
            "OrganizationBootstrapService": OrganizationService,
        }[name]
    else:
        raise AttributeError(name)
    globals()[name] = value
    return value
