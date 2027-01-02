"""Request-scoped execution adapter for Agent-backed Chat turns.

The adapter is deliberately small: conversation identity is resolved from the
durable session/run boundary, while provider construction and work-lease
bookkeeping remain transport concerns.  Character and Persona state never
participate in this identity.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import weakref
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
from typing import TYPE_CHECKING, Any, Mapping
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from .agent_role_context import build_agent_role_context
from .agent_model_routing import (
    AgentModelRoute,
    AgentModelRouteError,
    AgentRoutingPins,
    resolve_agent_role_route,
    safe_route_projection,
)
from ..llm.tool_policy import (
    reset_current_agent_tool_scope,
    set_current_agent_tool_scope,
)
from ..memory.database import get_database_manager
from ..memory.models import (
    Agent,
    AgentExecutionBinding,
    AgentRevision,
    AgentRun,
    ConversationMessage,
    ConversationSession,
    User,
)
from .turn_context import (
    TurnContext,
    get_turn_context,
    reset_turn_context,
    set_turn_context,
)
from .agent_delegate_policy import revision_has_new_delegate_policy
from .companion_r18 import R18_SYSTEM_PROMPT
from .agent_revision_v2 import revision_delegate_policy, revision_tool_ids

logger = logging.getLogger(__name__)


if TYPE_CHECKING:
    from .conversation_agent_service import AgentExecutionBindingSnapshot




class InteractiveNativeRunRoutePersistenceError(RuntimeError):
    """A resolved native CLI route could not be pinned to its interactive Run."""

    code = "agent_run_scope_route_persistence_failed"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = str(code or self.code)[:96]


# edition:personal begin personal
_PERSONAL_DEADLINE_LOCAL_PROVIDERS = frozenset(
    {"openai_compatible_local", "ollama", "sglang"}
)
_PERSONAL_DEADLINE_PROOF_ATTRIBUTE = "_personal_deadline_caller_route_proof"
_PERSONAL_DEADLINE_PROOF_ISSUER = object()
_PERSONAL_DEADLINE_FALLBACK_ROUTE_SOURCES = frozenset(
    {"standard_model", "legacy_profile", "legacy_policy_override", "main_inherit"}
)
_PERSONAL_DEADLINE_PROFILE_ID = "personal-firearms-admin"
_PERSONAL_DEADLINE_CAPABILITY = "personal_deadline_draft"
_PERSONAL_DEADLINE_TOOL_GATE = "personal.deadline_chat_draft.enabled"


@dataclass(frozen=True, slots=True)
class PersonalDeadlineCallerRouteProof:
    """Immutable server proof for one personal local Chat caller."""

    owner_user_id: str
    session_id: str
    message_id: str
    agent_id: str
    agent_revision_id: str
    agent_role: str
    binding_id: str
    binding_snapshot_hash: str
    binding_object_id: int
    route_source: str
    route_effort: str
    route_backend: str
    route_inherits_main: bool
    route_notes: tuple[str, ...]
    provider: str
    model: str
    base_url: str
    client_object_id: int
    route_candidates_json: str = "{}"
    _binding_ref: weakref.ReferenceType[Any] | None = field(
        default=None, repr=False, compare=False
    )
    _client_ref: weakref.ReferenceType[Any] | None = field(
        default=None, repr=False, compare=False
    )
    _issuer_token: object | None = field(default=None, repr=False, compare=False)

def _clear_personal_deadline_caller_route_proof(
    execution: Any | None,
    *,
    source_client: Any | None = None,
) -> None:
    """Clear stale request-local proof markers before a new build."""

    binding = getattr(execution, "binding", None)
    for target in (binding, source_client):
        if target is None:
            continue
        for name in (
            _PERSONAL_DEADLINE_PROOF_ATTRIBUTE,
        ):
            try:
                object.__delattr__(target, name)
            except (AttributeError, TypeError):
                try:
                    delattr(target, name)
                except (AttributeError, TypeError):
                    pass


def _clear_private_marker(target: Any, name: str) -> None:
    if target is None:
        return
    try:
        object.__delattr__(target, name)
    except (AttributeError, TypeError):
        try:
            delattr(target, name)
        except (AttributeError, TypeError):
            pass


def _personal_deadline_endpoint(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        if (
            parsed.scheme.casefold() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            return ""
        host = parsed.hostname.rstrip(".").casefold()
        host = host if ":" not in host else f"[{host}]"
        port = f":{parsed.port}" if parsed.port is not None else ""
        return urlunsplit(
            (parsed.scheme.casefold(), f"{host}{port}", parsed.path.rstrip("/"), "", "")
        )
    except (TypeError, ValueError):
        return ""


def _personal_deadline_client_endpoint(client: Any) -> str:
    value = getattr(client, "base_url", None)
    if not value:
        value = getattr(getattr(client, "_openai_client", None), "base_url", None)
    if not value:
        value = getattr(getattr(client, "client", None), "base_url", None)
    return _personal_deadline_endpoint(value)


def _personal_deadline_client_provider(client: Any) -> str:
    value = getattr(client, "provider_label", None)
    if not value:
        value = getattr(getattr(client, "_turn_runner", None), "provider_label", None)
    return str(value or "").strip().casefold()


def _personal_deadline_client_model(client: Any) -> str:
    return str(getattr(client, "model_name", "") or "").strip()


def _personal_deadline_cloud_context_is_default() -> bool:
    """Reject any ambient Cloud Advisor parent scope, including ContextVars."""

    try:
        from .cloud_advisor_service import (
            CloudAdvisorEscalationAssessment,
            CloudAdvisorTriggerOrigin,
            get_cloud_advisor_invocation_context,
        )

        invocation = get_cloud_advisor_invocation_context()
        return (
            type(invocation.origin) is CloudAdvisorTriggerOrigin
            and invocation.origin is CloudAdvisorTriggerOrigin.MAIN_AGENT
            and type(invocation.assessment) is CloudAdvisorEscalationAssessment
            and invocation.assessment == CloudAdvisorEscalationAssessment()
        )
    except Exception:
        return False


def _route_contract_json(route: Mapping[str, Any]) -> str:
    def plain(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {key: plain(item) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [plain(item) for item in value]
        return value

    return json.dumps(plain({key: route[key] for key in (
        "candidate_routes", "allow_paid_fallback", "fallback_on"
    ) if key in route}), sort_keys=True, separators=(",", ":"))


def _personal_deadline_route_snapshot_matches(binding: Any, route: Any) -> bool:
    snapshot = getattr(binding, "route_snapshot", None)
    if not isinstance(snapshot, Mapping):
        return False
    role = str(getattr(route, "role", "") or "").strip().casefold()
    roles = snapshot.get("roles", snapshot)
    frozen = roles.get(role) if isinstance(roles, Mapping) else None
    if not isinstance(frozen, Mapping) or frozen.get("error"):
        return False
    actual = route.provenance()
    if _route_contract_json(frozen) != _route_contract_json(actual):
        return False
    for name, expected in frozen.items():
        if name in {"candidate_routes", "allow_paid_fallback", "fallback_on"}:
            continue
        if name == "effort":
            if str(actual.get(name) or "") != str(expected or ""):
                return False
            continue
        if name == "notes":
            if list(actual.get(name) or []) != list(expected or []):
                return False
            continue
        if actual.get(name) != expected:
            return False
    return all(
        actual.get(name) == frozen.get(name)
        for name in (
            "agent_id",
            "agent_revision_id",
            "role",
            "provider",
            "model",
            "route_source",
            "inherits_main",
            "backend",
        )
    )


def _set_personal_deadline_marker(target: Any, name: str, value: Any) -> bool:
    try:
        object.__setattr__(target, name, value)
        return True
    except Exception:
        try:
            setattr(target, name, value)
            return True
        except Exception:
            return False


def _personal_deadline_route_ready(
    *,
    ambient_turn: Any,
    execution: Any,
    client: Any,
    config: Any,
    session_id: str | None,
    project_id: str | None,
    require_client_scope: bool = True,
) -> tuple[dict[str, str], str] | None:
    try:
        from .conversation_agent_service import AgentExecutionBindingSnapshot
    except Exception:
        return None
    if (
        type(ambient_turn) is not TurnContext
        or type(execution) is not ChatAgentExecution
        or type(execution.binding) is not AgentExecutionBindingSnapshot
        or type(execution.route) is not AgentModelRoute
        or ambient_turn.agent_execution_binding is not execution.binding
    ):
        return None
    owner = str(ambient_turn.user_id or "").strip()
    session = str(ambient_turn.session_id or "").strip()
    message = str(ambient_turn.message_id or "").strip()
    if not owner or not session or not message:
        return None
    if session_id and str(session_id).strip() != session:
        return None
    if project_id or ambient_turn.project_id is not None:
        return None
    if ambient_turn.context_project_hint_id:
        return None
    if (
        ambient_turn.cloud_advisor_origin is not None
        or ambient_turn.cloud_advisor_assessment is not None
    ):
        return None
    if not _personal_deadline_cloud_context_is_default():
        return None

    binding = execution.binding
    route = execution.route
    binding_id = str(binding.binding_id or "").strip()
    binding_hash = str(binding.snapshot_hash or "").strip()
    agent_id = str(binding.agent_id or "").strip()
    revision_id = str(binding.agent_revision_id or "").strip()
    if (
        not all((binding_id, binding_hash, agent_id, revision_id))
        or str(binding.session_id or "").strip() != session
        or str(route.agent_id or "").strip() != agent_id
        or str(route.agent_revision_id or "").strip() != revision_id
    ):
        return None
    role = str(route.role or "").strip()
    provider = str(route.provider or "").strip().casefold()
    model = str(route.model or "").strip()
    route_source = str(route.route_source or "").strip()
    route_effort = str(route.effort or "").strip()
    route_backend = str(route.backend or "").strip().casefold()
    route_inherits_main = bool(route.inherits_main)
    route_notes = tuple(str(item) for item in route.notes)
    if (
        role != "operator"
        or provider not in _PERSONAL_DEADLINE_LOCAL_PROVIDERS
        or not model
        or route_backend != "api"
        or bool(route.inherits_main)
        or route_source.casefold() in _PERSONAL_DEADLINE_FALLBACK_ROUTE_SOURCES
        or "fallback" in route_source.casefold()
        or not _personal_deadline_route_snapshot_matches(binding, route)
    ):
        return None
    for name, expected in (
        ("agent_id", agent_id),
        ("agent_revision_id", revision_id),
        ("agent_role", role),
    ):
        observed = str(getattr(ambient_turn, name, "") or "").strip()
        if not observed:
            return None
        if name == "agent_role":
            if observed.casefold() != expected.casefold():
                return None
        elif observed != expected:
            return None

    actual_provider = _personal_deadline_client_provider(client)
    actual_model = _personal_deadline_client_model(client)
    actual_endpoint = _personal_deadline_client_endpoint(client)
    if actual_provider != provider or actual_model != model or not actual_endpoint:
        return None
    try:
        from .personal_agent_controller import _resolve_local_provider_endpoint
        from .outbound_privacy_service import (
            OutboundPrivacyGateway,
            provider_classification,
        )

        expected_endpoint = _personal_deadline_endpoint(
            _resolve_local_provider_endpoint(config, route)
        )
        if expected_endpoint != actual_endpoint:
            return None
        if provider_classification(provider, base_url=actual_endpoint) != "local":
            return None
        gateway = getattr(client, "_privacy_gateway", None)
        if gateway is None:
            gateway = getattr(
                getattr(client, "_turn_runner", None),
                "privacy_gateway",
                None,
            )
        if not isinstance(gateway, OutboundPrivacyGateway):
            gateway = OutboundPrivacyGateway(config)
        if gateway.provider_class(provider, base_url=actual_endpoint) != "local":
            return None
    except Exception:
        return None
    client_project = str(getattr(client, "current_project_id", "") or "").strip()
    client_session = str(getattr(client, "current_session_id", "") or "").strip()
    client_owner = str(getattr(client, "session_user_id", "") or "").strip()
    if require_client_scope and (
        client_owner != owner
        or client_session != session
        or client_project
    ):
        return None
    if not require_client_scope and (
        client_project or (client_session and client_session != session)
    ):
        return None
    return (
        {
            "owner_user_id": owner,
            "session_id": session,
            "message_id": message,
            "agent_id": agent_id,
            "agent_revision_id": revision_id,
            "agent_role": role,
            "route_source": route_source,
            "route_effort": route_effort,
            "route_backend": route_backend,
            "route_inherits_main": route_inherits_main,
            "route_notes": route_notes,
            "route_candidates_json": _route_contract_json(route.provenance()),
            "binding_id": binding_id,
            "binding_snapshot_hash": binding_hash,
            "provider": provider,
            "model": model,
            "base_url": actual_endpoint,
        },
        actual_endpoint,
    )


def _issue_personal_deadline_caller_route_proof(
    *,
    ambient_turn: Any,
    execution: Any,
    client: Any,
    config: Any,
    session_id: str | None,
    project_id: str | None,
) -> PersonalDeadlineCallerRouteProof | None:
    ready = _personal_deadline_route_ready(
        ambient_turn=ambient_turn,
        execution=execution,
        client=client,
        config=config,
        session_id=session_id,
        project_id=project_id,
    )
    if ready is None:
        return None
    values, _ = ready
    try:
        binding_ref = weakref.ref(execution.binding)
        client_ref = weakref.ref(client)
    except TypeError:
        return None
    proof = PersonalDeadlineCallerRouteProof(
        **values,
        binding_object_id=id(execution.binding),
        client_object_id=id(client),
        _binding_ref=binding_ref,
        _client_ref=client_ref,
        _issuer_token=_PERSONAL_DEADLINE_PROOF_ISSUER,
    )
    if not _set_personal_deadline_marker(
        execution.binding,
        _PERSONAL_DEADLINE_PROOF_ATTRIBUTE,
        proof,
    ):
        return None
    if not _set_personal_deadline_marker(
        client,
        _PERSONAL_DEADLINE_PROOF_ATTRIBUTE,
        proof,
    ):
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return None
    return proof


def _personal_deadline_live_route_matches(
    proof: PersonalDeadlineCallerRouteProof,
    turn: Any,
) -> bool:
    if proof._issuer_token is not _PERSONAL_DEADLINE_PROOF_ISSUER:
        return False
    binding = getattr(turn, "agent_execution_binding", None)
    if binding is None or id(binding) != proof.binding_object_id:
        return False
    if proof._binding_ref() is not binding:
        return False
    if (
        str(binding.binding_id or "").strip() != proof.binding_id
        or str(binding.snapshot_hash or "").strip() != proof.binding_snapshot_hash
        or str(binding.agent_id or "").strip() != proof.agent_id
        or str(binding.agent_revision_id or "").strip() != proof.agent_revision_id
    ):
        return False
    if (
        str(getattr(turn, "user_id", "") or "").strip() != proof.owner_user_id
        or str(getattr(turn, "session_id", "") or "").strip() != proof.session_id
        or str(getattr(turn, "message_id", "") or "").strip() != proof.message_id
        or str(getattr(turn, "agent_id", "") or "").strip() != proof.agent_id
        or str(getattr(turn, "agent_revision_id", "") or "").strip()
        != proof.agent_revision_id
        or str(getattr(turn, "agent_role", "") or "").strip()
        != proof.agent_role
        or getattr(turn, "project_id", None) is not None
        or str(getattr(turn, "context_project_hint_id", "") or "").strip()
        or getattr(turn, "cloud_advisor_origin", None) is not None
        or getattr(turn, "cloud_advisor_assessment", None) is not None
    ):
        return False
    if not _personal_deadline_cloud_context_is_default():
        return False
    client = proof._client_ref()
    if (
        client is None
        or id(client) != proof.client_object_id
        or getattr(client, _PERSONAL_DEADLINE_PROOF_ATTRIBUTE, None) is not proof
        or getattr(client, "_agent_execution_binding", None) is not binding
        or _personal_deadline_client_provider(client) != proof.provider
        or _personal_deadline_client_model(client) != proof.model
        or _personal_deadline_client_endpoint(client) != proof.base_url
        or str(getattr(client, "session_user_id", "") or "").strip()
        != proof.owner_user_id
        or str(getattr(client, "current_project_id", "") or "").strip()
        or str(getattr(client, "current_session_id", "") or "").strip()
        != proof.session_id
    ):
        return False
    route = getattr(client, "_agent_route", None)
    if not isinstance(route, Mapping):
        return False
    expected_route = {
        "agent_id": proof.agent_id,
        "agent_revision_id": proof.agent_revision_id,
        "role": proof.agent_role,
        "provider": proof.provider,
        "model": proof.model,
        "effort": proof.route_effort,
        "route_source": proof.route_source,
        "inherits_main": proof.route_inherits_main,
        "backend": proof.route_backend,
    }
    for name, expected in expected_route.items():
        observed = route.get(name)
        if name == "effort":
            if str(observed or "") != str(expected or ""):
                return False
        elif observed != expected:
            return False
    observed_notes = tuple(str(item) for item in route.get("notes") or ())
    return (observed_notes == proof.route_notes
            and _route_contract_json(route) == proof.route_candidates_json)


def get_personal_deadline_caller_route_proof(
    turn: Any | None = None,
) -> PersonalDeadlineCallerRouteProof | None:
    """Return the live proof for the current exact personal local caller."""

    current = turn if turn is not None else get_turn_context()
    binding = getattr(current, "agent_execution_binding", None)
    proof = getattr(binding, _PERSONAL_DEADLINE_PROOF_ATTRIBUTE, None)
    if not isinstance(proof, PersonalDeadlineCallerRouteProof):
        return None
    try:
        return proof if _personal_deadline_live_route_matches(proof, current) else None
    except Exception:
        return None


def _personal_deadline_gate_enabled(config: Any) -> bool:
    """Only a literal server-config ``True`` enables the chat draft seam."""

    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            if getter(_PERSONAL_DEADLINE_TOOL_GATE, None) is True:
                return True
        except (KeyError, TypeError, AttributeError):
            pass
    if isinstance(config, Mapping):
        value: Any = config
        for part in _PERSONAL_DEADLINE_TOOL_GATE.split("."):
            if not isinstance(value, Mapping) or part not in value:
                return False
            value = value[part]
        return value is True
    return False


def _personal_deadline_turn_has_private_owner_origin(turn: Any) -> bool:
    """Reject project and Cloud Advisor turn origins."""

    if (
        type(turn) is not TurnContext
        or not str(turn.user_id or "").strip()
        or not str(turn.session_id or "").strip()
        or not str(turn.message_id or "").strip()
        or turn.project_id is not None
        or bool(turn.context_project_hint_id)
        or bool(turn.include_project_context)
        or bool(turn.verified_project_attachment)
        or turn.cloud_advisor_origin is not None
        or turn.cloud_advisor_assessment is not None
    ):
        return False
    try:
        from ..llm.tool_policy import get_current_shared_resource_scope

        if get_current_shared_resource_scope() is not None:
            return False
    except Exception:
        return False
    return _personal_deadline_cloud_context_is_default()


def _personal_deadline_controller_execution_matches(
    execution: Any,
    selected: Any,
    client: Any,
) -> bool:
    """Match the Chat build against a fresh profile/capability resolution."""

    try:
        from .agent_authority import AuthorityDecision
        from .conversation_agent_service import AgentExecutionBindingSnapshot
        from .personal_agent_controller import PersonalAgentExecution
    except ImportError:
        return False
    if (
        type(execution) is not ChatAgentExecution
        or type(execution.binding) is not AgentExecutionBindingSnapshot
        or type(execution.route) is not AgentModelRoute
        or type(selected) is not PersonalAgentExecution
        or type(selected.binding_snapshot) is not AgentExecutionBindingSnapshot
        or type(selected.authority) is not AuthorityDecision
        or type(selected.route) is not AgentModelRoute
    ):
        return False
    binding = execution.binding
    resolved = selected.binding_snapshot
    authority = selected.authority
    turn = get_turn_context()
    capability_ceiling = tuple(
        str(item or "").strip().casefold() for item in binding.capability_ceiling
    )
    if (
        len(capability_ceiling) != 1
        or capability_ceiling != (_PERSONAL_DEADLINE_CAPABILITY,)
        or selected.profile_id != _PERSONAL_DEADLINE_PROFILE_ID
        or selected.required_capability != _PERSONAL_DEADLINE_CAPABILITY
        or type(turn) is not TurnContext
        or selected.owner_id != str(turn.user_id or "")
        or selected.session_id != str(binding.session_id)
        or selected.agent_id != str(binding.agent_id)
        or selected.agent_revision_id != str(binding.agent_revision_id)
        or selected.binding_id != str(binding.binding_id or "")
        or selected.revision_version != int(binding.revision_version)
        or resolved.session_id != str(binding.session_id)
        or resolved.agent_id != str(binding.agent_id)
        or resolved.agent_revision_id != str(binding.agent_revision_id)
        or resolved.binding_id != str(binding.binding_id or "")
        or resolved.snapshot_hash != binding.snapshot_hash
        or tuple(
            str(item or "").strip().casefold()
            for item in resolved.capability_ceiling
        ) != (_PERSONAL_DEADLINE_CAPABILITY,)
        or selected.route.provenance() != execution.route.provenance()
        or selected.route.role != "operator"
        or selected.route.backend != "api"
        or selected.route.inherits_main
        or authority.allowed is not True
        or authority.requested_capability != _PERSONAL_DEADLINE_CAPABILITY
        or authority.capabilities != frozenset({_PERSONAL_DEADLINE_CAPABILITY})
        or authority.agent_id != str(binding.agent_id)
        or authority.agent_revision_id != str(binding.agent_revision_id)
        or authority.project_id is not None
        or authority.space_id is not None
        or authority.organization_id is not None
        or authority.persona_id is not None
    ):
        return False
    return True


async def activate_personal_deadline_current_turn_tool_after_persist(
    client: Any,
    execution: Any,
    *,
    config: Any,
    session_id: str | None,
    project_id: str | None,
) -> bool:
    """Expose the one personal deadline candidate tool after a canonical row exists.

    TerminalMode calls this only after it has bound the persisted user-message
    UUID into TurnContext (or has received the already-persisted UUID). All
    identities come from that trusted current turn and the pinned execution;
    this hook accepts no owner, message, proposal, or date arguments.
    """

    if not _personal_deadline_gate_enabled(config):
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False

    turn = get_turn_context()
    execution_binding = getattr(execution, "binding", None)
    execution_route = getattr(execution, "route", None)
    if (
        not _personal_deadline_turn_has_private_owner_origin(turn)
        or get_turn_context() is not turn
        or project_id is not None
        or str(session_id or "").strip() != str(turn.session_id or "").strip()
        or str(getattr(turn, "agent_role", "") or "").strip().casefold()
        != "operator"
        or str(getattr(turn, "agent_id", "") or "").strip()
        != str(getattr(execution_binding, "agent_id", "") or "").strip()
        or str(getattr(turn, "agent_revision_id", "") or "").strip()
        != str(getattr(execution_binding, "agent_revision_id", "") or "").strip()
        or getattr(turn, "agent_execution_binding", None)
        is not execution_binding
        or getattr(turn, "agent_execution_config", None) is not config
        or str(getattr(client, "agent_id", "") or "").strip()
        != str(getattr(execution_binding, "agent_id", "") or "").strip()
        or str(getattr(client, "agent_revision_id", "") or "").strip()
        != str(getattr(execution_binding, "agent_revision_id", "") or "").strip()
        or getattr(client, "_agent_execution_binding", None)
        is not execution_binding
        or type(execution) is not ChatAgentExecution
        or type(execution_route) is not AgentModelRoute
        or str(execution_route.role or "").strip().casefold() != "operator"
        or str(execution_route.backend or "").strip().casefold() != "api"
        or bool(execution_route.inherits_main)
        or set(
            str(item or "").strip().casefold()
            for item in getattr(execution_binding, "capability_ceiling", ())
        )
        != {_PERSONAL_DEADLINE_CAPABILITY}
        or not isinstance(getattr(client, "_agent_route", None), Mapping)
        or getattr(client, "_agent_route", None)
        != execution_route.provenance()
    ):
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False
    try:
        UUID(str(turn.message_id))
        owner_id = str(UUID(str(turn.user_id)))
        sid = str(UUID(str(turn.session_id)))
    except (TypeError, ValueError, AttributeError):
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False

    # These markers are rebound only on the isolated, server-built target
    # after its binding and route have matched the exact trusted turn.
    try:
        client.session_user_id = owner_id
        client.current_session_id = sid
        client.current_project_id = None
        client.current_include_project_context = False
    except Exception:
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False

    try:
        from .conversation_agent_service import AgentExecutionBindingSnapshot
    except ImportError:
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False

    if (
        type(execution) is not ChatAgentExecution
        or type(execution.binding) is not AgentExecutionBindingSnapshot
        or type(execution.route) is not AgentModelRoute
        or not _personal_deadline_route_ready(
            ambient_turn=turn,
            execution=execution,
            client=client,
            config=config,
            session_id=sid,
            project_id=None,
        )
    ):
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False

    try:
        from .personal_agent_controller import (
            PersonalAgentExecutionResolver,
            _resolve_local_provider_endpoint,
        )
        from .personal_agent_tools import (
            PersonalAgentTools,
            bind_personal_agent_local_route,
        )
        from .personal_deadline_chat_draft import PersonalDeadlineChatDraftAdapter
        from .personal_draft_service import PersonalDraftService
        from .personal_ledger_service import (
            LedgerPermissionError,
            PersonalLedgerService,
        )
        from .outbound_privacy_service import OutboundPrivacyGateway

        db_manager = get_database_manager()
        resolver = PersonalAgentExecutionResolver(db_manager, config=config)
        initial = await resolver.resolve(
            owner_id=owner_id,
            session_id=sid,
            profile_id=_PERSONAL_DEADLINE_PROFILE_ID,
            required_capability=_PERSONAL_DEADLINE_CAPABILITY,
        )
        if (
            get_turn_context() is not turn
            or not _personal_deadline_gate_enabled(config)
            or not _personal_deadline_turn_has_private_owner_origin(turn)
            or not _personal_deadline_controller_execution_matches(
                execution,
                initial,
                client,
            )
            or _personal_deadline_endpoint(initial.base_url)
            != _personal_deadline_client_endpoint(client)
            or _personal_deadline_endpoint(
                _resolve_local_provider_endpoint(config, execution.route)
            )
            != _personal_deadline_endpoint(initial.base_url)
        ):
            _clear_personal_deadline_caller_route_proof(
                execution,
                source_client=client,
            )
            return False

        _issue_personal_deadline_caller_route_proof(
            ambient_turn=turn,
            execution=execution,
            client=client,
            config=config,
            session_id=sid,
            project_id=None,
        )
        proof = get_personal_deadline_caller_route_proof(turn)
        if proof is None:
            return False

        gateway = OutboundPrivacyGateway(
            config,
            user_id=owner_id,
            session_id=sid,
            session_context={"privacy_mode": "local_only"},
            project_metadata=None,
        )

        async def current_authority_guard():
            if (
                not _personal_deadline_gate_enabled(config)
                or get_turn_context() is not turn
                or not _personal_deadline_turn_has_private_owner_origin(turn)
                or get_personal_deadline_caller_route_proof(turn) is not proof
            ):
                raise LedgerPermissionError("personal deadline turn authority changed")
            current = await resolver.resolve(
                owner_id=owner_id,
                session_id=sid,
                profile_id=_PERSONAL_DEADLINE_PROFILE_ID,
                required_capability=_PERSONAL_DEADLINE_CAPABILITY,
            )
            if (
                get_turn_context() is not turn
                or get_personal_deadline_caller_route_proof(turn) is not proof
                or not _personal_deadline_controller_execution_matches(
                    execution,
                    current,
                    client,
                )
                or current.fingerprint() != initial.fingerprint()
            ):
                raise LedgerPermissionError("personal deadline authority was revoked")
            return True

        def tool_available() -> str | None:
            if not _personal_deadline_gate_enabled(config):
                return "personal deadline chat draft is disabled"
            if (
                get_turn_context() is not turn
                or not _personal_deadline_turn_has_private_owner_origin(turn)
                or get_personal_deadline_caller_route_proof(turn) is not proof
                or getattr(client, "_agent_execution_binding", None)
                is not execution.binding
                or getattr(client, "_agent_route", None)
                != execution.route.provenance()
            ):
                return "personal deadline current-turn proof is stale"
            return None

        session_factory = db_manager.get_session
        personal_tools = PersonalAgentTools(
            PersonalLedgerService(session_factory),
            PersonalDraftService(session_factory),
            enabled=True,
        )
        route_context = {
            "profile_id": _PERSONAL_DEADLINE_PROFILE_ID,
            "gateway": gateway,
            "provider": proof.provider,
            "base_url": proof.base_url,
            "allow_external_fallback": False,
            "current_authority_guard": current_authority_guard,
        }
        with bind_personal_agent_local_route(**route_context):
            actor = await personal_tools._authorize_current(
                "private.draft.propose",
                "deadline",
            )
            pinned_guard = personal_tools._pinned_guard(
                "private.draft.propose",
                "deadline",
                actor,
            )
            # The canonical current user row is checked before the schema can
            # become visible. No history/ledger rows are read here.
            await PersonalDeadlineChatDraftAdapter(
                personal_tools
            )._read_current_message(turn, pinned_guard)
            await pinned_guard()

        async def create_personal_deadline_candidate():
            if tool_available() is not None:
                raise LedgerPermissionError("personal deadline current-turn tool is unavailable")
            with bind_personal_agent_local_route(**route_context):
                return await PersonalDeadlineChatDraftAdapter(
                    personal_tools
                ).create_current_turn_draft()

        from ..llm.runtime_tool_registry import (
            register_personal_deadline_current_turn_tool,
        )

        return register_personal_deadline_current_turn_tool(
            client,
            handler=create_personal_deadline_candidate,
            activation_enabled=True,
            availability_check=tool_available,
        )
    except Exception:
        logger.debug(
            "Personal deadline current-turn tool was not exposed",
            exc_info=True,
        )
        _clear_personal_deadline_caller_route_proof(
            execution,
            source_client=client,
        )
        return False
# edition:personal end personal


















@dataclass(frozen=True)
class ChatAgentExecution:
    """Immutable identity and routing snapshot for one Chat generation."""

    binding: "AgentExecutionBindingSnapshot"
    route: AgentModelRoute
    system_prompt: str
    default_chat_agent: bool = False
    # P2 fields are optional during the rolling deployment. ``None`` keeps the
    # existing capability based exposure for legacy revisions; an empty tuple
    # is an intentional "show no tools" policy on a migrated revision.
    tool_ids: tuple[str, ...] | None = None
    model_overrides: Mapping[str, Any] | None = None
    delegate_policy: Mapping[str, Any] | None = None
    required_tool_name: str | None = None
    required_tool_graph_context: Mapping[str, Any] | None = None
    permission_controls_enabled: bool = True
    technical_capabilities: tuple[str, ...] | None = None
    technical_allowed_subagent_ids: tuple[str, ...] | None = None
    # The companion speaks this answer. The route stays; it only thinks less.
    companion: bool = False
    companion_r18: bool = False

    @property
    def client_effort(self) -> str | None:
        quick = self.companion and self.route.effort and self.route.provider in {"openai", "claude-cli", "codex-cli"}
        return "low" if quick else self.route.effort

    @property
    def consulting_chat(self) -> bool:
        """The owner's ordinary chat: one model using its tools directly.

        Identified by the default-chat-Agent flag; the legacy ``delegate``
        tool id on pre-existing revisions is kept only as a marker so those
        Agents stay inside the same explicit tool catalog (the delegation
        tools themselves no longer exist).
        """
        if self.default_chat_agent:
            return True
        ids = self.tool_ids
        if ids is None:
            ids = getattr(self.binding, "tool_ids", None)
        return isinstance(ids, (list, tuple, set, frozenset)) and "delegate" in {str(item).casefold() for item in ids}

    @property
    def agent_id(self) -> str:
        return self.binding.agent_id

    @property
    def agent_revision_id(self) -> str:
        return self.binding.agent_revision_id

    def manifest(self) -> dict[str, Any]:
        pins = self.binding.routing_pins()
        manifest = {
            "schema_version": 1,
            "source": "conversation_agent",
            "agent_id": self.binding.agent_id,
            "agent_revision_id": self.binding.agent_revision_id,
            "agent_revision_version": self.binding.revision_version,
            "capabilities": list(self.binding.capability_ceiling),
            "route_snapshot": dict(pins.route_snapshot or {}),
        }
        return manifest

    def metadata(self) -> dict[str, Any]:
        """Bounded audit metadata; prose stays in the request-local prompt."""

        return {
            "binding_id": self.binding.binding_id,
            "snapshot_hash": self.binding.snapshot_hash,
            "agent_id": self.binding.agent_id,
            "agent_revision_id": self.binding.agent_revision_id,
            "agent_revision_version": self.binding.revision_version,
            "capability_ceiling": list(self.binding.capability_ceiling),
            "route": self.route.provenance(),
            **(
                {"tool_ids": list(self.tool_ids)}
                if self.tool_ids is not None
                else {}
            ),
        }


async def persist_interactive_native_run_route(
    agent_run_service: Any,
    run_id: str,
    execution: ChatAgentExecution,
) -> Mapping[str, Any]:
    """Persist and verify a resolved native CLI route before issuing its scope.

    ``execution`` is produced by the server-side route resolver. The caller
    invokes this only on the native CLI path, so user-supplied route data is
    never accepted here. A missing or mismatched read-back fails closed.
    """

    if not isinstance(execution, ChatAgentExecution):
        raise InteractiveNativeRunRoutePersistenceError(
            "native CLI route was not resolved by the Agent execution adapter",
            code="agent_run_scope_route_unverified",
        )
    route = execution.route
    provider = str(getattr(route, "provider", "") or "").strip().casefold()
    model = str(getattr(route, "model", "") or "").strip()
    if provider not in {
        "claude-cli",
        "codex-cli",
        "grok-cli",
        "antigravity-cli",
    } or not model:
        raise InteractiveNativeRunRoutePersistenceError(
            "resolved native CLI route is incomplete",
            code="agent_run_scope_route_unverified",
        )

    try:
        saved = await agent_run_service.update_runtime_route(
            run_id,
            provider=provider,
            model=model,
            route_source=str(getattr(route, "route_source", "") or "agent_revision"),
            reasoning_effort=str(getattr(route, "effort", "") or "") or None,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise InteractiveNativeRunRoutePersistenceError(
            "resolved native CLI route could not be persisted"
        ) from exc

    if (
        not isinstance(saved, Mapping)
        or str(saved.get("provider") or "").strip().casefold() != provider
        or str(saved.get("model") or "").strip() != model
    ):
        raise InteractiveNativeRunRoutePersistenceError(
            "resolved native CLI route could not be verified"
        )
    return saved


def _read(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _clean(value: Any) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, (str, UUID, int)):
        return str(value).strip()
    return ""




def consulting_chat_instructions() -> str:
    return (
        "あなたは所有者の相談相手です。質問に答える・調べる・相談に乗るのは自分で行います。"
        "Web検索は web_search、URLの本文を読むだけなら web_fetch を先に使ってください（見えないときは load_tool_pack で web pack を読み込む）。JavaScriptで描画されるページの読み取りも browser_agent ではなく web_fetch の mode=dynamic（Firecrawl Local描画）を使ってください。autoで本文が取れなければ dynamic で再取得してください。browser_agent（候補判断には Jev を使う）はクリック・入力・ログイン等の操作が必要なときと既存タブ（engine=edge）のときに使い、読み取り専用で中断されたら同じ操作を繰り返さず web_fetch に切り替えてください。Windows画面の読み取りは computer_observe、操作は computer_use、ファイルの作成・編集・削除は create_file / edit_file / delete_file を自分で使って完結してください。"
        "裏の別エージェントや別モデルへ作業を渡す手段はありません。分担作業は Aoi Dots の役割です。"
        "ローカルPC上のコマンド実行には execute_command を使います。長時間処理は run_in_background と read_command_output / stop_command を使ってください。"
        "所有者から担当モデルの期間限定の優先や回避を指示されたときは model_priority（set / list / clear）を使います。"
        "「Claude Code を優先」なら lead に claude_opus、coding と worker に claude_sonnet を当て、"
        "期限は持ち主が言った日時（expires_at）か週次のリセットまで（until_reset=true）にします。"
        "作った指示（対象モデル・用途・優先/避ける・期限）は日本語で短く復唱してください。"
        "所有者への返信に内部のIDを書かないでください。"
    )


def consulting_chat_prompt(execution: ChatAgentExecution, prompt: str) -> str:
    return "\n\n".join((prompt, consulting_chat_instructions())) if execution.consulting_chat else prompt


def _system_prompt(binding: "AgentExecutionBindingSnapshot") -> str:
    """Compatibility wrapper around the shared immutable role builder."""

    return build_agent_role_context(binding).text


def _chat_route_from_mapping(
    raw_route: Any,
    *,
    pins: Any,
    source: str,
) -> AgentModelRoute | None:
    """Adapt a P2 model-role route to the existing Chat route DTO."""

    if isinstance(raw_route, AgentModelRoute):
        return raw_route.with_role("chat")
    if not isinstance(raw_route, Mapping):
        return None
    route_notes: tuple[str, ...] = ()
    provider = str(raw_route.get("provider") or "").strip().casefold()
    model = str(raw_route.get("model") or "").strip()
    pool_id = str(raw_route.get("pool_id") or "").strip()
    # edition:personal begin free-team
    # ``kind=pool`` is represented by the existing routing-profile client.
    if str(raw_route.get("kind") or "llm").strip().casefold() == "pool":
        provider, model = "routing-profile", "free-team"
    # edition:personal end free-team
    if provider == "routing-profile" and pool_id:
        route_notes = (f"pool_id:{pool_id[:96]}",)
    if not provider or not model:
        return None
    effort = str(
        raw_route.get("effort") or raw_route.get("reasoning_effort") or ""
    ).strip()
    backend = str(raw_route.get("backend") or "").strip().casefold()
    if not backend:
        backend = "cli" if provider.endswith("-cli") else "api"
        # edition:personal begin personal-ai
        if provider == "muse-remote":
            backend = "remote"
        # edition:personal end personal-ai
    return AgentModelRoute(
        provider=provider,
        model=model,
        effort=effort or None,
        billing=raw_route.get("billing") if raw_route.get("billing") == "paid" else None,
        route_source=str(source or "agent_revision")[:96],
        inherits_main=bool(raw_route.get("inherit_model", False)),
        backend=backend,
        role="chat",
        agent_id=pins.agent_id,
        agent_revision_id=pins.agent_revision_id,
        notes=route_notes,
    )


def _route_pool_id(route: Any) -> str:
    """Read a trusted Free Team pool id preserved in route notes."""

    pool_id = getattr(route, "pool_id", None)
    if pool_id:
        return str(pool_id)[:128]
    notes = getattr(route, "notes", ())
    for note in notes if isinstance(notes, (list, tuple)) else ():
        text = str(note or "").strip()
        if text.startswith("pool_id:"):
            return text[len("pool_id:") :].strip()[:128]
    return ""


def _session_route_mapping(value: Any) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    provider = str(value.get("provider") or "").strip().casefold()
    model = str(value.get("model") or "").strip()
    if not provider or not model:
        return None
    effort = str(value.get("effort") or value.get("reasoning_effort") or "").strip()
    result = {"kind": "llm", "provider": provider, "model": model}
    if value.get("billing") == "paid":
        result["billing"] = "paid"
    pool_id = str(value.get("pool_id") or "").strip()
    if pool_id:
        result["pool_id"] = pool_id[:128]
    if effort:
        result["effort"] = effort
    return result


async def _session_db(db_manager: Any | None = None) -> Any:
    manager = db_manager or get_database_manager()
    value = manager.get_session()
    return await value if inspect.isawaitable(value) else value


@dataclass(frozen=True)
class CanonicalSessionAgent:
    """Canonical session Agent identity as read for an expected-ID check.

    ``implicit_default`` is true only when ``agent_id`` is the owner's default
    Agent the Server bound to a session whose user never selected an Agent.
    """

    agent_id: str | None = None
    implicit_default: bool = False


async def resolve_canonical_session_agent_binding(
    *,
    session_id: str | None,
    config: Any | None = None,
    db_manager: Any | None = None,
    db_session: Any | None = None,
) -> CanonicalSessionAgent:
    """Read only the canonical session Agent identity for expected-ID checks.

    This helper deliberately does not construct a revision snapshot or route.
    The durable run service owns the transaction-local pin; callers use this
    read only when an offline client supplied ``expected_agent_id``.
    """

    _ = config
    sid = _clean(session_id)
    if not sid:
        return CanonicalSessionAgent()
    try:
        session_uuid = UUID(sid)
    except (TypeError, ValueError, AttributeError):
        # Lightweight legacy fakes use symbolic session IDs and provide no
        # canonical DB row.  Preserve their human-only compatibility path.
        return CanonicalSessionAgent()
    own = db_session is None
    session = db_session or await _session_db(db_manager)
    try:
        row = await session.get(ConversationSession, session_uuid)
        if row is None or getattr(row, "deleted_at", None) is not None:
            return CanonicalSessionAgent()
        agent_id = _clean(getattr(row, "agent_id", None)) or None
        if agent_id is None:
            return CanonicalSessionAgent()
        from .conversation_agent_service import implicit_default_chat_agent_id

        return CanonicalSessionAgent(
            agent_id=agent_id,
            implicit_default=implicit_default_chat_agent_id(
                agent_id, getattr(row, "context", None)
            )
            is not None,
        )
    finally:
        if own:
            await session.close()


_ROUTE_EVIDENCE_FIELDS = frozenset(
    {"provider", "model", "effort", "reasoning_effort", "target_type"}
)


def _manifest_has_route_fields(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    if any(key in value and value.get(key) not in (None, "") for key in _ROUTE_EVIDENCE_FIELDS):
        return True
    return any(_manifest_has_route_fields(item) for item in value.values())


def _route_snapshot_matches(actual: Any, evidence: Any) -> bool:
    """Compare manifest route evidence without treating it as authority."""

    if not isinstance(actual, Mapping) or not isinstance(evidence, Mapping):
        return actual == evidence
    actual_roles = actual.get("roles") if isinstance(actual.get("roles"), Mapping) else actual
    evidence_roles = evidence.get("roles") if isinstance(evidence.get("roles"), Mapping) else evidence
    if not isinstance(actual_roles, Mapping) or not isinstance(evidence_roles, Mapping):
        return False
    for key, expected in evidence_roles.items():
        if key not in actual_roles:
            return False
        observed = actual_roles[key]
        if isinstance(expected, Mapping):
            if not _route_snapshot_matches(observed, expected):
                return False
        elif observed != expected:
            return False
    return True










async def resolve_chat_agent_execution(
    *,
    session_id: str | None,
    run: Mapping[str, Any] | Any | None = None,
    config: Any | None = None,
    db_manager: Any | None = None,
    db_session: Any | None = None,
    run_id: str | None = None,
    session_route_override: Mapping[str, Any] | None = None,
    default_chat_agent: bool | None = None,
) -> ChatAgentExecution | None:
    """Resolve a canonical session Agent and exact run revision.

    A typed persisted run is authoritative.  A request payload never supplies
    the identity, and a run-less call returns no execution snapshot because
    the durable run service must pin the immutable binding transactionally.
    """

    sid = _clean(session_id)
    if not sid:
        return None
    run_agent_id = _clean(_read(run, "agent_id"))
    run_revision_id = _clean(_read(run, "agent_revision_id"))
    effective_revision_tool_ids: tuple[str, ...] | None = None
    effective_revision_delegate_policy: Mapping[str, Any] | None = None
    required_tool_name: str | None = None
    required_tool_graph_context: Mapping[str, Any] | None = None
    p2_is_default_chat_agent = False
    # A durable human run has no typed Agent identity.  Do not query the
    # session binding in that case: a Character compatibility turn must remain
    # independent from whatever Agent is selected for a later turn.
    if run is not None and not run_agent_id:
        return None
    # A run-less lookup cannot prove the immutable transaction-local binding.
    # The durable AgentRun service pins it during run creation; execution
    # reconstruction must start from that persisted exact identity.
    if run is None:
        return None
    own = db_session is None
    session = db_session or await _session_db(db_manager)
    try:
        if run_agent_id and not run_revision_id:
            raise ValueError("typed Chat Agent run has no exact AgentRevision")
        if run_agent_id and run_revision_id:
            from .conversation_agent_service import ConversationAgentService

            run_metadata = _read(run, "run_metadata") or _read(run, "metadata")
            binding_metadata = (
                run_metadata.get("agent_binding")
                if isinstance(run_metadata, Mapping)
                else None
            )
            binding_id = (
                binding_metadata.get("binding_id")
                if isinstance(binding_metadata, Mapping)
                else None
            )
            snapshot_hash = (
                binding_metadata.get("snapshot_hash")
                if isinstance(binding_metadata, Mapping)
                else None
            )
            if not binding_id:
                raise ValueError("typed AgentRun is missing its immutable binding_id")
            if not snapshot_hash:
                raise ValueError("typed AgentRun is missing its immutable snapshot_hash")
            binding = await ConversationAgentService(
                db_manager=db_manager,
                config=config,
            ).resolve_execution_binding(
                session_id=sid,
                agent_id=run_agent_id,
                agent_revision_id=run_revision_id,
                binding_id=binding_id,
                db_session=session,
            )
            actual_snapshot_hash = _clean(getattr(binding, "snapshot_hash", None))
            if actual_snapshot_hash != _clean(snapshot_hash):
                raise ValueError("typed AgentRun binding snapshot_hash mismatch")
            exact_revision = await session.get(AgentRevision, UUID(run_revision_id))
            if (
                exact_revision is None
                or _clean(getattr(exact_revision, "agent_id", None)) != run_agent_id
            ):
                raise ValueError("typed AgentRun AgentRevision is unavailable")
            revision_is_new_shape = revision_has_new_delegate_policy(exact_revision)
            raw_tool_ids = revision_tool_ids(exact_revision) if revision_is_new_shape else None
            effective_revision_tool_ids = (
                tuple(
                    item.strip()
                    for item in raw_tool_ids
                    if isinstance(item, str) and item.strip()
                )
                if raw_tool_ids is not None
                else None
            )
            raw_delegate_policy = (
                revision_delegate_policy(exact_revision)
                if revision_is_new_shape
                else None
            )
            effective_revision_delegate_policy = (
                dict(raw_delegate_policy)
                if raw_delegate_policy is not None
                else None
            )
            try:
                agent_key = UUID(run_agent_id)
            except ValueError:
                agent_key = run_agent_id
            current_agent = await session.get(Agent, agent_key, populate_existing=True)
            if current_agent is None or str(getattr(current_agent, "state", "")) != "active":
                raise ValueError("conversation Agent is no longer active")
            from .agent_private_provisioning import is_default_chat_agent

            if default_chat_agent is None:
                session_row = await session.get(ConversationSession, UUID(sid))
                p2_is_default_chat_agent = is_default_chat_agent(
                    current_agent, getattr(session_row, "user_id", None)
                )
            else:
                p2_is_default_chat_agent = default_chat_agent
            persisted_manifest = _read(run, "resolved_execution_manifest") or _read(
                run, "execution_manifest"
            )
            if isinstance(persisted_manifest, Mapping):
                manifest_route = persisted_manifest.get("route_snapshot")
                if isinstance(manifest_route, Mapping) and _manifest_has_route_fields(
                    manifest_route
                ):
                    binding_route = binding.routing_pins().route_snapshot
                    matches = _route_snapshot_matches(binding_route, manifest_route)
                    if not matches:
                        raise ValueError("typed AgentRun route snapshot mismatch")
        if binding is None:
            return None
        pins = binding.routing_pins()
        route = None
        route_errors: list[str] = []
        if p2_is_default_chat_agent:
            # The persisted turn binding captures the session model and the
            # resolved Agent route. Do not re-read mutable configuration here.
            route = resolve_agent_role_route(config, pins, "operator").with_role("chat")
            if route.route_source == "session_main_route":
                for note in ("session_selection_disabled", "session_selection_model_disabled",
                             "session_selection_paid_not_allowed", "session_selection_unavailable"):
                    if note in route.notes:
                        error = AgentModelRouteError(f"agent_route_{note}")
                        error.explicit_session_route = {"provider": route.provider, "model": route.model}
                        raise error
            # Persisted runs must use their immutable binding on every attempt.
            selected_session_route = (
                _session_route_mapping(session_route_override) if not run_id else None
            )
            if selected_session_route is not None and route.route_source != "deployment":
                if selected_session_route["provider"] == "routing-profile":
                    raise AgentModelRouteError("agent_route_session_selection_required")
                from .team_chat_policy import chat_route_rejection
                rejection = chat_route_rejection(config, selected_session_route)
                if rejection is not None:
                    error = AgentModelRouteError(f"agent_route_session_selection_{rejection}")
                    error.explicit_session_route = {"provider": selected_session_route.get("provider"), "model": selected_session_route.get("model")}
                    raise error
                route = _chat_route_from_mapping(
                    selected_session_route, pins=pins, source="response_model"
                )
                if route is None:
                    error = AgentModelRouteError("agent_route_session_selection_unavailable")
                    error.explicit_session_route = {"provider": selected_session_route.get("provider"), "model": selected_session_route.get("model")}
                    raise error
        route_roles = ("operator",)
        if route is None:
            for role in route_roles:
                try:
                    route = resolve_agent_role_route(config, pins, role)
                    break
                except AgentModelRouteError as exc:
                    route_errors.append(exc.code)
        if route is None:
            raise AgentModelRouteError(
                route_errors[-1] if route_errors else "agent_route_role_unavailable"
            )
        from .agent_model_routing import effective_run_permission_controls
        try:
            live_owner = await session.get(User, UUID(_clean(_read(run, "user_id"))))
        except Exception:
            live_owner = None

        try:
            persisted_run = await session.get(AgentRun, UUID(_clean(_read(run, "id"))), populate_existing=True)
        except Exception:
            persisted_run = None
        run_matches = (persisted_run is not None
            and _clean(getattr(persisted_run, "session_id", None)) == sid
            and _clean(getattr(persisted_run, "user_id", None)) == _clean(_read(run, "user_id"))
            and _clean(getattr(persisted_run, "agent_id", None)) == run_agent_id
            and _clean(getattr(persisted_run, "agent_revision_id", None)) == run_revision_id)
        controls_enabled = (
            effective_run_permission_controls(persisted_run, current_agent, exact_revision, _read(run, "user_id"))
            if run_matches and live_owner is not None and getattr(live_owner, "is_active", None) is True else True
        )
        technical_caps = technical_subagents = None
        if controls_enabled is False:
            from .agent_authority import resolve_execution_authority
            authority = await resolve_execution_authority(
                session, agent=current_agent, revision=exact_revision,
                actor_user_id=_read(run, "user_id"), project_id=_read(run, "project_id"),
                permission_controls_snapshot=False, config=config,
            )
            if authority.permission_controls_enabled is False:
                technical_caps = tuple(sorted(authority.capabilities))
                technical_subagents = authority.allowed_subagent_ids
            else:
                controls_enabled = True

        run_metadata = _read(run, "run_metadata") or _read(run, "metadata") or {}
        base_prompt = (str(getattr(binding, "operational_instructions", "") or "").strip()
                       if p2_is_default_chat_agent else _system_prompt(binding))
        if run_metadata.get("companion_r18") is True:
            base_prompt = (base_prompt + "\n\n" + R18_SYSTEM_PROMPT).strip()
        return ChatAgentExecution(
            permission_controls_enabled=controls_enabled,
            technical_capabilities=technical_caps,
            technical_allowed_subagent_ids=technical_subagents,
            binding=binding,
            route=route,
            system_prompt=base_prompt,
            default_chat_agent=p2_is_default_chat_agent,
            tool_ids=(binding.tool_ids if p2_is_default_chat_agent else effective_revision_tool_ids),
            delegate_policy=(binding.delegate_policy if p2_is_default_chat_agent else effective_revision_delegate_policy),
            required_tool_name=required_tool_name,
            required_tool_graph_context=required_tool_graph_context,
            model_overrides=binding.model_overrides if p2_is_default_chat_agent else None,
            companion=run_metadata.get("companion") is True,
            companion_r18=run_metadata.get("companion_r18") is True,
        )
    finally:
        if own:
            await session.close()


async def preflight_chat_agent_native_provider(
    provider_id: str,
    *,
    allow_host_probe: bool,
) -> None:
    """Check Claude readiness after admission and before native scope issue.

    The caller must derive allow_host_probe from the original, unshadowed
    run scope. to_thread preserves the current ContextVars as an additional
    fence; the backend never probes while any run scope is still bound.
    Only the existing version/help probe runs here, without auth/generation.
    """

    if str(provider_id or "").strip().casefold() not in {
        "claude", "claude-code", "claude-cli",
    }:
        return
    from ..llm.cli_backends.claude import ClaudeCLIBackend

    supported = await asyncio.to_thread(
        ClaudeCLIBackend.formal_mcp_configuration_supported,
        allow_probe=bool(allow_host_probe),
    )
    if not supported:
        raise RuntimeError(
            "Claude strict MCP configuration preflight is unavailable"
        )


def build_agent_chat_turn_client(
    source_client: Any,
    config: Any,
    execution: ChatAgentExecution,
    *,
    session_id: str | None = None,
    project_id: str | None = None,
    run_id: str | None = None,
    tool_generation_max_tokens: int | None = None,
) -> Any:
    """Create a provider client isolated from the long-lived Character client.

    ``tool_generation_max_tokens`` is a per-task explicit opt-in (persisted
    with the admitted task); it is projected only onto this request-local
    target config and never read from global settings.
    """

    from ..llm.manager import create_llm_client_for_target
    ambient_turn = get_turn_context()
    # edition:personal begin personal
    _clear_personal_deadline_caller_route_proof(
        execution,
        source_client=source_client,
    )
    # edition:personal end personal


    def configured_route_output_cap() -> int | None:
        """Read an existing per-call cap only for the exact selected route."""

        source_provider = str(getattr(source_client, "provider_label", "") or "").strip().casefold()
        source_model = str(getattr(source_client, "model_name", "") or "").strip()
        route_provider = str(execution.route.provider or "").strip().casefold()
        route_model = str(execution.route.model or "").strip()
        if (
            not source_provider
            or not source_model
            or source_provider != route_provider
            or source_model != route_model
        ):
            return None
        for candidate in (
            config,
            getattr(source_client, "config", None),
        ):
            getter = getattr(candidate, "get", None)
            if not callable(getter):
                continue
            try:
                raw = getter("runtime.target_max_output_tokens", None)
                value = int(raw) if raw not in (None, "") else None
            except (TypeError, ValueError, OverflowError):
                continue
            if value is not None and value > 0:
                return value
        return None

    configured_output_cap = configured_route_output_cap()
    target_output_cap = configured_output_cap
    tool_generation_optin = (
        int(tool_generation_max_tokens)
        if tool_generation_max_tokens is not None and int(tool_generation_max_tokens) > 0
        else None
    )

    from ..llm.route_billing import apply_route_billing
    from .agent_model_routing import chat_client_model
    target_model = chat_client_model(execution.route)
    billing_route = {"provider": execution.route.provider, "model": target_model,
                     "billing": execution.route.billing, "effort": execution.route.effort}
    if execution.route.campaign is not None:
        billing_route["campaign"] = execution.route.campaign
    client = create_llm_client_for_target(
        apply_route_billing(config, billing_route),
        provider=execution.route.provider,
        model=target_model,
        effort=execution.client_effort,
        **(
            {"allow_construction_fallback": False}
            if execution.route.candidate_routes is not None
            else {}
        ),
        provider_options={
            "ephemeral_session_client": True,
            **(
                {"pool_id": _route_pool_id(execution.route)}
                if str(execution.route.provider or "").strip().casefold()
                == "routing-profile"
                and _route_pool_id(execution.route)
                else {}
            ),
            **(
                {"max_output_tokens": target_output_cap}
                if target_output_cap is not None
                and target_output_cap > 0
                else {}
            ),
            **(
                {"tool_generation_max_tokens": tool_generation_optin}
                if tool_generation_optin is not None
                else {}
            ),
        },
    )
    # edition:personal begin personal
    # Capture reuse before this factory overwrites the exact binding and route
    # markers below. Reused targets remain usable for ordinary Chat, but cannot
    # receive a fresh personal caller proof.
    client_reused_for_personal_proof = client is source_client or any(
        hasattr(client, marker)
        for marker in ("_agent_execution_binding", "_agent_route")
    )
    # A test/embedding factory may reuse a request-local object.  Never carry
    # that object's previous proof into this construction attempt.
    _clear_private_marker(client, _PERSONAL_DEADLINE_PROOF_ATTRIBUTE)
    # edition:personal end personal
    for attr in (
        "current_session_id",
        "session_user_id",
        "current_project_id",
        "current_include_project_context",
        "current_command_capabilities",
        "current_tool_required",
        "current_edit_message_id",
        "planning_policy",
        "external_persistence_enabled",
        "_privacy_session_context",
        "_privacy_project_metadata",
        "_native_tools_enabled",
    ):
        if hasattr(source_client, attr):
            value = getattr(source_client, attr)
            try:
                setattr(client, attr, copy.deepcopy(value))
            except Exception:
                setattr(client, attr, value)
    # Session/project privacy snapshots are request-scoped and may belong to a
    # different Character turn on the long-lived source client.  The normal
    # turn setup will populate the current authenticated scope below.
    client._privacy_session_context = {}
    client._privacy_project_metadata = {}
    # The revision route is authoritative.  A response-model picker or session
    # Main route must never override it on this client.
    client.current_response_model = None
    client.permission_controls_enabled = getattr(execution, "permission_controls_enabled", True) is not False
    client._agent_execution_binding = execution.binding
    client._agent_route = execution.route.provenance()
    # Seed the Run-id keyed budget before the first provider call. The
    # current character client may be reused by concurrent Runs, so the
    # provider adapters share this ledger by trusted Run id rather than by
    # client instance.
    if run_id is not None:
        from ..llm.agent_run_budget import get_agent_run_budget

        get_agent_run_budget(
            client,
            run_id=str(run_id),
            config=getattr(client, "config", config),
            require_typed_agent=False,
        )
    # The CLI/native boundary uses this marker together with the trusted
    # TurnContext binding.  It must never infer a repository scope from the
    # request/project payload; an already-issued AgentRunScope is required for
    # native filesystem/shell execution, otherwise the provider is reduced to
    # an attested tool-free conversation lane (or denied before subprocess).
    client._agent_native_scope_required = True
    client._consulting_chat = execution.consulting_chat
    # P2 ``tool_ids`` is an exposure restriction layered on top of the
    # existing capability ceiling and authority guard.  ``None`` is kept for
    # pre-P2 revisions so the old provider catalog remains unchanged.
    client._agent_tool_ids = list(execution.tool_ids) if execution.tool_ids is not None else None
    client._agent_required_tool_name = execution.required_tool_name
    client._agent_required_tool_graph_context = (
        dict(execution.required_tool_graph_context)
        if execution.required_tool_graph_context is not None else None
    )
    client.agent_id = execution.agent_id
    client.agent_revision_id = execution.agent_revision_id
    registry = getattr(client, "_tool_registry", None)
    if registry is not None:
        try:
            from ..tools.agent_activity import build_agent_activity_tool

            registry.register(build_agent_activity_tool())
        except Exception:
            # The central Agent guard still fails closed when the explicit
            # activity entry cannot be installed on a lightweight provider.
            pass
    # Provider adapters with request-local effective-prompt builders must use
    # their isolated override entrypoint.  Calling the legacy
    # ``set_system_prompt`` on a configured Gemini/Ollama/local client
    # intentionally rebuilds the Character prompt and would leave the Agent's
    # mission only in a mutable display attribute.  CLI/legacy clients keep
    # the regular setter fallback for compatibility.
    from ..llm.harness_instructions import with_common_harness_instructions

    composed_prompt = with_common_harness_instructions(consulting_chat_prompt(execution, execution.system_prompt))
    isolated_setter = getattr(client, "set_isolated_system_prompt", None)
    if not execution.default_chat_agent:
        if callable(isolated_setter):
            isolated_setter(composed_prompt)
        else:
            setter = getattr(client, "set_system_prompt", None)
            if callable(setter):
                setter(composed_prompt)
            elif hasattr(client, "system_prompt"):
                client.system_prompt = composed_prompt
    # Never share provider history/continuation state with the Character
    # client.  The terminal layer primes this client's history from the
    # session transcript for the current turn.
    if hasattr(client, "history_manager"):
        history = getattr(client, "history_manager", None)
        if history is not None and hasattr(history, "clear"):
            history.clear()
    if hasattr(client, "_provider_state"):
        client._provider_state = {}
    # edition:personal begin personal
    if not client_reused_for_personal_proof:
        try:
            candidate = _personal_deadline_route_ready(
                ambient_turn=ambient_turn,
                execution=execution,
                client=client,
                config=config,
                session_id=session_id,
                project_id=project_id,
                require_client_scope=False,
            )
            if candidate is not None:
                # The factory's target is fresh and the full trusted current
                # context has already matched the exact personal route. Bind
                # these request markers before the proof issuer rechecks the
                # live client, while leaving all other Chat routes untouched.
                client.session_user_id = str(ambient_turn.user_id)
                client.current_session_id = str(ambient_turn.session_id)
                client.current_project_id = None
                _issue_personal_deadline_caller_route_proof(
                    ambient_turn=ambient_turn,
                    execution=execution,
                    client=client,
                    config=config,
                    session_id=session_id,
                    project_id=project_id,
                )
        except Exception:
            # The proof is an optional capability marker.  A malformed optional
            # route/config/client projection must never change normal Chat setup.
            _clear_personal_deadline_caller_route_proof(
                execution,
                source_client=client,
            )
    # edition:personal end personal
    if execution.route.candidate_routes is not None:
        client._frozen_candidate_execution = execution
        client._frozen_candidate_source = source_client
        client._frozen_candidate_factory_kwargs = {
            "session_id": session_id,
            "project_id": project_id,
            "run_id": run_id,
            "tool_generation_max_tokens": tool_generation_max_tokens,
        }
    return client








def execution_technical_scope_kwargs(execution: Any) -> dict[str, Any]:
    """Expose only a complete server-verified technical projection."""
    caps = getattr(execution, "technical_capabilities", None)
    members = getattr(execution, "technical_allowed_subagent_ids", None)
    if (getattr(execution, "permission_controls_enabled", True) is False
            and caps is not None and members is not None):
        return {"technical_capabilities": caps, "technical_tool_ids": None,
                "technical_allowed_subagent_ids": members}
    return {}


@asynccontextmanager
async def bind_chat_agent_execution(
    execution: ChatAgentExecution,
    *,
    user_id: str | None,
    session_id: str | None,
    project_id: str | None,
    message_id: str | None = None,
    client_message_id: str | None = None,
    config: Any | None = None,
):
    """Bind Agent identity, prompt authority, and capability ceiling locally."""

    current = get_turn_context()
    bound_config = config if config is not None else current.agent_execution_config
    context_token = set_turn_context(
        user_id=current.user_id or user_id,
        project_id=current.project_id or project_id,
        include_project_context=current.include_project_context,
        session_id=current.session_id or session_id,
        message_id=current.message_id or message_id,
        client_message_id=current.client_message_id or client_message_id,
        task_id=current.task_id,
        docs_reference_ids=current.docs_reference_ids,
        explicit_references=current.explicit_references,
        verified_project_attachment=current.verified_project_attachment,
        suppress_automatic_context=current.suppress_automatic_context,
        strict_project_scope=current.strict_project_scope,
        cloud_advisor_origin=current.cloud_advisor_origin,
        cloud_advisor_assessment=current.cloud_advisor_assessment,
        agent_id=execution.agent_id,
        agent_revision_id=execution.agent_revision_id,
        agent_execution_binding=execution.binding,
        default_chat_agent=execution.default_chat_agent,
        human_turn=current.human_turn,
        job_id=current.job_id,
        step_id=current.step_id,
        attempt_id=current.attempt_id,
        agent_role=execution.route.role or "operator",
        agent_execution_config=(
            bound_config
        ),
    )
    from .agent_authority_guard import guard_agent_tool_call_sync

    def _revalidate(tool_name: str, tool_args: Mapping[str, Any], tool_definition: Any) -> bool:
        return guard_agent_tool_call_sync(
            tool_name,
            tool_args,
            tool_definition=tool_definition,
            config=config,
        ).allowed

    tool_scope_kwargs: dict[str, Any] = {
        "revalidate": _revalidate,
        "permission_controls_enabled": getattr(execution, "permission_controls_enabled", True),
        "consulting_chat": execution.consulting_chat,
        "default_chat_agent": execution.default_chat_agent,
    }
    tool_scope_kwargs.update(execution_technical_scope_kwargs(execution))
    if execution.tool_ids is not None:
        tool_scope_kwargs["tool_ids"] = execution.tool_ids
    tool_scope_token = set_current_agent_tool_scope(
        execution.binding.capability_ceiling,
        **tool_scope_kwargs,
        delegate_policy=execution.delegate_policy,
    )
    try:
        from .agent_authority_guard import refresh_agent_tool_scope_denials_async

        # Tools that live authority already refuses must not be offered.
        await refresh_agent_tool_scope_denials_async(config=bound_config)
        yield execution
    finally:
        reset_current_agent_tool_scope(tool_scope_token)
        reset_turn_context(context_token)


__all__ = [
    "CanonicalSessionAgent",
    "ChatAgentExecution",
    "InteractiveNativeRunRoutePersistenceError",
    "bind_chat_agent_execution",
    "build_agent_chat_turn_client",
    "persist_interactive_native_run_route",
    "resolve_canonical_session_agent_binding",
    "resolve_chat_agent_execution",
]
