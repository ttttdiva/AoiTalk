"""Central per-invocation authority guard for Agent-backed tool calls.

The guard is deliberately placed below provider/native/unified adapters.  A
tool can therefore be exposed by any provider, but it cannot execute while the
current AgentRevision, Team intersection, resource scope, or Agent grant is no
longer valid.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import inspect
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Mapping
from uuid import UUID

from .agent_authority import AgentAuthorityResolver
from .turn_context import get_turn_context, is_explicit_reference_in_turn, is_owner_chat_turn
from .turn_task_visibility import task_seen

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobToolTarget:
    """One ACL-checked invocation, never a change to the owning Job or its Run."""

    project_id: str | None
    task_id: str | None = None
    node_id: str | None = None


@dataclass(frozen=True)
class AgentToolAuthorityDecision:
    allowed: bool
    reason: str = ""
    capability: str | None = None
    required_capabilities: tuple[str, ...] = ()
    reason_code: str = ""
    tool_name: str = ""
    decision_layer: str = ""
    #: Arguments the guard resolved and the tool must run with (a Project name -> the Project id it authorized).
    #: ``ToolDefinition.execute`` replaces those arguments, so the tool never resolves the name a second time.
    resolved_arguments: tuple[tuple[str, str], ...] = ()
    job_target: JobToolTarget | None = None


@contextmanager
def authorized_tool_turn(decision: AgentToolAuthorityDecision):
    """Give the mutation lease and the concrete tool the same authorized Project."""
    from .turn_context import ResourceReference, override_turn_context, reset_turn_context

    target = getattr(decision, "job_target", None)
    if target is None:
        yield
        return
    references = tuple(ResourceReference(kind, value) for kind, value in (
        ("task", target.task_id), ("docs", target.node_id),
    ) if value)
    token = override_turn_context(
        project_id=target.project_id, include_project_context=bool(target.project_id),
        task_id=target.task_id, explicit_references=references,
    )
    try:
        yield
    finally:
        reset_turn_context(token)


def _canonical_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return str(UUID(text))
    except (TypeError, ValueError, AttributeError):
        return text.casefold()


_AGENT_MEMORY_READ_TOOLS = frozenset(
    {"memory_search", "memory_get", "memory_explain"}
)
_AGENT_MEMORY_WRITE_TOOLS = frozenset(
    {
        "memory_upsert",
        "memory_update",
        "memory_forget",
        "memory_move_scope",
        "memory_promote_to_project_information",
    }
)
_AGENT_MEMORY_TOOLS = _AGENT_MEMORY_READ_TOOLS | _AGENT_MEMORY_WRITE_TOOLS
_AGENT_MEMORY_SCOPES = frozenset({"project", "task", "session"})
_AUTHORITY_TOOL_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


def _authority_reason_code(reason: str, *, fallback: str = "authority_scope_denied") -> str:
    """Map guard diagnostics to fixed audit codes without persisting free text."""

    lowered = str(reason or "").casefold()
    if "unknown agent capability" in lowered or "unknown agent capability/resource" in lowered:
        return "capability_unresolved"
    if "tool pack" in lowered and "unknown" in lowered:
        return "pack_unknown"
    if "tool pack" in lowered or "tool pack" in lowered.replace("agent ", ""):
        return "pack_not_allowed"
    if "work lease" in lowered:
        return "work_lease_invalid"
    if "human" in lowered and ("anchor" in lowered or "authority" in lowered):
        return "human_anchor_mismatch"
    if "scope marker" in lowered:
        return "run_scope_missing"
    if "marker mismatch" in lowered or "marker is not canonical" in lowered:
        return "run_scope_mismatch"
    if "agentrun" in lowered and ("required" in lowered or "is required" in lowered):
        return "run_missing"
    if "agentrun" in lowered or "binding" in lowered:
        return "run_scope_invalid"
    if "capability" in lowered and any(
        marker in lowered for marker in ("ceiling", "intersection", "outside")
    ):
        return "capability_not_in_ceiling"
    if "grant" in lowered or "permission" in lowered:
        return "capability_grant_invalid"
    if "could not be revalidated" in lowered or "could not be loaded" in lowered:
        return "authority_revalidation_failed"
    if "memory" in lowered:
        return "memory_scope_denied"
    if "project" in lowered or "task" in lowered or "session" in lowered:
        return "project_scope_denied"
    if "resource" in lowered or "docs" in lowered:
        return "resource_scope_denied"
    return fallback


def _authority_decision_layer(reason_code: str, fallback: str) -> str:
    if reason_code.startswith("run_"):
        return "run_scope"
    if reason_code == "work_lease_invalid":
        return "work_lease"
    if reason_code == "human_anchor_mismatch":
        return "human_anchor"
    if reason_code.startswith("capability_") or reason_code == "tool_owner_unknown":
        return "capability_resolver"
    if reason_code.startswith("pack_"):
        return "tool_pack"
    if reason_code == "memory_scope_denied":
        return "memory_scope"
    if reason_code in {"project_scope_denied", "project_reference_unresolved"}:
        return "project_scope"
    if reason_code == "resource_scope_denied":
        return "resource_scope"
    if reason_code == "authority_revalidation_failed":
        return fallback
    return fallback


def _annotate_authority_denial(
    decision: AgentToolAuthorityDecision,
    *,
    tool_name: str,
    tool_definition: Any,
    layer: str,
    required_capabilities: tuple[str, ...] = (),
    reason_code: str = "",
    arguments: Mapping[str, Any] | None = None,
) -> AgentToolAuthorityDecision:
    if decision.allowed:
        return decision
    canonical_tool = str(getattr(tool_definition, "name", "") or "").strip().casefold()
    if not _AUTHORITY_TOOL_NAME_RE.fullmatch(canonical_tool):
        canonical_tool = "unknown_tool"
    selected_code = reason_code or decision.reason_code or _authority_reason_code(
        decision.reason
    )
    if arguments is not None:
        # Say which tool a scope check refused and why (fixed strings and argument names only).
        logger.warning(
            "Agent authority denied: tool=%s layer=%s code=%s reason=%s arguments=%s",
            canonical_tool,
            _authority_decision_layer(selected_code, layer),
            selected_code,
            decision.reason,
            ",".join(sorted(str(key) for key in arguments)[:12]) or "-",
        )
    return replace(
        decision,
        reason_code=selected_code,
        tool_name=canonical_tool,
        decision_layer=_authority_decision_layer(selected_code, layer),
        required_capabilities=(
            decision.required_capabilities
            or required_capabilities
        ),
    )


def _scope_id_matches_current_or_explicit(
    context: Any,
    *,
    kind: str,
    value: Any,
) -> bool:
    candidate = _canonical_id(value)
    if not candidate:
        return False
    current = _canonical_id(getattr(context, f"{kind}_id", None))
    if current and candidate == current:
        return True
    return is_explicit_reference_in_turn(kind, str(value), context=context)


async def _memory_row_scope_decision(
    context: Any,
    db: Any,
    row: Any,
) -> AgentToolAuthorityDecision | None:
    """Validate a persisted memory row against canonical Agent turn scope.

    The row is the authority for its scope metadata.  Model arguments never
    override it, and project/task/session parents are re-read before the
    Agent capability resolver runs.
    """

    from .turn_context import is_owner_root_memory_turn

    scope_type = str(getattr(row, "scope_type", "") or "").strip().casefold()
    if scope_type in {"user", "global"} and is_owner_root_memory_turn(context):
        if _canonical_id(getattr(row, "user_id", None)) == _canonical_id(getattr(context, "user_id", None)):
            return None
        return AgentToolAuthorityDecision(False, "memory belongs to a different owner")
    if scope_type not in _AGENT_MEMORY_SCOPES:
        return AgentToolAuthorityDecision(
            False,
            "Agent memory access is limited to project/task/current session scope",
        )
    current_project = _canonical_id(getattr(context, "project_id", None))
    projectless = not current_project
    persisted_scope_id = _canonical_id(getattr(row, "scope_id", None))
    if scope_type == "project":
        if projectless:
            return AgentToolAuthorityDecision(False, "projectless Agent memory is session-only")
        if (
            persisted_scope_id != current_project
            or _canonical_id(getattr(row, "project_id", None)) != current_project
        ):
            return AgentToolAuthorityDecision(False, "memory row is outside the current Agent Project scope")
        return None

    if scope_type == "task":
        if projectless:
            return AgentToolAuthorityDecision(False, "projectless Agent memory is session-only")
        task_id = _canonical_id(getattr(row, "task_id", None))
        if not task_id or persisted_scope_id != task_id:
            return AgentToolAuthorityDecision(False, "memory row has invalid canonical Task scope")
        if not _scope_id_matches_current_or_explicit(context, kind="task", value=task_id):
            return AgentToolAuthorityDecision(False, "memory row is outside the current Agent Task scope")
        try:
            from ..memory.models import Task

            task = await db.get(Task, UUID(task_id))
        except Exception:
            task = None
        if (
            task is None
            or getattr(task, "deleted_at", None) is not None
            or _canonical_id(getattr(task, "project_id", None)) != current_project
        ):
            return AgentToolAuthorityDecision(False, "memory Task parent is unavailable or outside the Agent Project")
        if getattr(row, "project_id", None) not in (None, "") and _canonical_id(getattr(row, "project_id", None)) != current_project:
            return AgentToolAuthorityDecision(False, "memory row Project metadata is inconsistent")
        return None

    session_id = _canonical_id(getattr(row, "session_id", None))
    current_session = _canonical_id(getattr(context, "session_id", None))
    if not session_id or persisted_scope_id != session_id or not current_session or session_id != current_session:
        return AgentToolAuthorityDecision(False, "memory row is outside the current Agent session scope")
    try:
        from ..memory.models import ConversationSession

        conversation = await db.get(ConversationSession, UUID(session_id))
    except Exception:
        conversation = None
    conversation_project = _canonical_id(getattr(conversation, "project_id", None)) if conversation is not None else None
    project_matches = (
        conversation_project == current_project
        if current_project
        else projectless and conversation_project is None
    )
    if (
        conversation is None
        or getattr(conversation, "deleted_at", None) is not None
        or not project_matches
        or _canonical_id(getattr(conversation, "user_id", None))
        != _canonical_id(getattr(context, "user_id", None))
    ):
        return AgentToolAuthorityDecision(False, "memory session parent is unavailable or outside the current human scope")
    if current_project and getattr(row, "project_id", None) not in (None, "") and _canonical_id(getattr(row, "project_id", None)) != current_project:
        return AgentToolAuthorityDecision(False, "memory row Project metadata is inconsistent")
    if projectless and getattr(row, "project_id", None) not in (None, ""):
        return AgentToolAuthorityDecision(False, "projectless Agent memory row cannot carry a Project")
    return None


async def _memory_scope_decision(
    context: Any,
    tool_name: str,
    args: Mapping[str, Any],
) -> AgentToolAuthorityDecision | None:
    """Check Agent memory scope before any memory service/ACL body access."""

    if tool_name not in _AGENT_MEMORY_TOOLS:
        return None
    current_project = _canonical_id(getattr(context, "project_id", None))
    projectless = not current_project

    def optional_id_matches(kind: str, value: Any) -> bool:
        if value in (None, ""):
            return True
        if projectless and kind != "session":
            return False
        return _scope_id_matches_current_or_explicit(
            context,
            kind=kind,
            value=value,
        )

    if tool_name in {"memory_search", "memory_upsert"}:
        scope = str(args.get("scope") or "").strip().casefold()
        from .turn_context import is_owner_root_memory_turn
        if scope in {"user", "global"} and is_owner_root_memory_turn(context):
            if args.get("project_id") or args.get("task_id"):
                return AgentToolAuthorityDecision(False, "personal memory cannot target a Project or Task")
            expected = getattr(context, "user_id", None) if scope == "user" else "global"
            if args.get("scope_id") and _canonical_id(args["scope_id"]) != _canonical_id(expected):
                return AgentToolAuthorityDecision(False, "personal memory scope is not the current owner")
            return None
        if scope not in _AGENT_MEMORY_SCOPES:
            return AgentToolAuthorityDecision(False, "Agent memory scope must be project, task, or session")
        if projectless and scope != "session":
            return AgentToolAuthorityDecision(False, "projectless Agent memory is session-only")
        if not optional_id_matches("project", args.get("project_id")):
            return AgentToolAuthorityDecision(False, "memory Project target is outside the current Agent scope")
        if not optional_id_matches("task", args.get("task_id")):
            return AgentToolAuthorityDecision(False, "memory Task target is outside the current Agent scope")
        if tool_name == "memory_upsert":
            target = args.get("scope_id")
            kind = scope
            if target in (None, ""):
                target = getattr(context, f"{kind}_id", None)
            if not _scope_id_matches_current_or_explicit(context, kind=kind, value=target):
                return AgentToolAuthorityDecision(False, "memory write target is outside the current canonical scope")
        elif scope == "project":
            target = args.get("project_id") or getattr(context, "project_id", None)
            if _canonical_id(target) != current_project:
                return AgentToolAuthorityDecision(False, "memory search Project target is outside the current Agent scope")
        elif scope == "task":
            target = args.get("task_id") or getattr(context, "task_id", None)
            if not _scope_id_matches_current_or_explicit(context, kind="task", value=target):
                return AgentToolAuthorityDecision(False, "memory search Task target is outside the current Agent scope")
        else:
            if not _canonical_id(getattr(context, "session_id", None)):
                return AgentToolAuthorityDecision(False, "memory search requires the current session")
        return None

    # ID-only reads/mutations resolve the persisted row first.  This prevents
    # a model-supplied scope_id/project from widening an otherwise valid ID.
    memory_id = args.get("memory_id")
    if memory_id not in (None, ""):
        try:
            memory_uuid = UUID(str(memory_id))
        except (TypeError, ValueError, AttributeError):
            return AgentToolAuthorityDecision(False, "memory identifier is invalid")
        try:
            from ..memory.database import get_database_manager
            from ..memory.models import ContextMemory

            manager = get_database_manager()
            raw_session = manager.get_session()
            db = await raw_session if inspect.isawaitable(raw_session) else raw_session
        except Exception:
            return AgentToolAuthorityDecision(False, "memory scope could not be resolved")
        try:
            row = await db.get(ContextMemory, memory_uuid)
            if row is None:
                return AgentToolAuthorityDecision(False, "memory row is unavailable")
            decision = await _memory_row_scope_decision(context, db, row)
            if decision is not None:
                return decision
            if tool_name == "memory_promote_to_project_information" and str(getattr(row, "scope_type", "")).casefold() != "project":
                return AgentToolAuthorityDecision(False, "only Project memory may be promoted")
            if tool_name == "memory_move_scope":
                target_scope = str(args.get("target_scope") or "").strip().casefold()
                target_id = args.get("target_scope_id") or getattr(context, f"{target_scope}_id", None)
                if target_scope not in _AGENT_MEMORY_SCOPES or not _scope_id_matches_current_or_explicit(context, kind=target_scope, value=target_id):
                    return AgentToolAuthorityDecision(False, "memory move target is outside the current canonical scope")
            return None
        finally:
            await db.close()
    return AgentToolAuthorityDecision(False, "memory identifier is required")


#: Arguments of the Task / Project tools that name a Project by id, slug or name (one resolver for all of
#: them: ``src/agents/project_management/common._resolve_project``).
_PROJECT_NAME_ARGUMENT_KEYS = ("project", "project_id")
_PROJECT_NAME_TOOL_MODULE_PREFIX = "src.agents.project_management."

_DIRECT_PROJECT_READ = frozenset({
    "list_projects", "list_tasks", "search_task_candidates", "get_task",
    "list_project_information", "docs_read", "docs_search", "docs_query", "docs_overview",
})
_DIRECT_TASK_WRITE = frozenset({"update_task", "schedule_task", "assign_task"})
_DIRECT_PROJECT_WRITE = _DIRECT_TASK_WRITE | frozenset({
    "create_task", "docs_update_node", "docs_mutate", "docs_archive_node", "docs_delete_node", "patch_project_information_doc",
})


def _direct_human_turn(context: Any) -> bool:
    """Require positive chat identity; unknown/background origins remain restricted."""
    return bool(
        getattr(context, "human_turn", False)
        and getattr(context, "user_id", None)
        and getattr(context, "session_id", None)
        and (getattr(context, "message_id", None) or getattr(context, "client_message_id", None))
        and not getattr(context, "step_id", None)
        and is_owner_chat_turn(context)
    )


async def _direct_chat_scope(
    context: Any, tool_name: str, args: Mapping[str, Any],
) -> tuple[Mapping[str, Any], frozenset[str], frozenset[str], AgentToolAuthorityDecision | None]:
    """Revalidate human ACL and return only server-backed scope exceptions."""
    if not _direct_human_turn(context) or tool_name not in _DIRECT_PROJECT_READ | _DIRECT_PROJECT_WRITE:
        return args, frozenset(), frozenset(), None
    from ..agents.project_management.common import _assert_project_permission, _resolve_project
    from ..memory.database import get_database_manager
    from ..memory.models import Task, KnowledgeNode
    from .turn_task_visibility import task_seen_in_turn, project_seen_in_turn
    from .turn_docs_visibility import docs_seen, resolve_seen_docs_id
    from .docs_acl import can_read_node, can_write_node
    from .task_rule_intent import user_named_project
    from .agent_run_service import get_current_agent_run_id

    project_keys: set[str] = set()
    resource_keys: set[str] = set()
    adjusted = dict(args)
    write = tool_name in _DIRECT_PROJECT_WRITE
    db = None
    try:
        user_id = UUID(str(context.user_id))
        raw_session = get_database_manager().get_session()
        db = await raw_session if inspect.isawaitable(raw_session) else raw_session
        for key in ("project_id", "project", "project_ref", "target_project_id"):
            raw = args.get(key)
            if raw in (None, ""):
                continue
            project = await _resolve_project(db, str(raw), user_id=user_id, permission="write" if write else "read")
            if project is None:
                raise PermissionError("project unavailable")
            if write and _canonical_id(project.id) != _canonical_id(getattr(context, "project_id", None)):
                named = await user_named_project(db, turn=context, agent_run_id=get_current_agent_run_id(), project=project, refs=[str(raw)])
                if not named and not project_seen_in_turn(project.id, turn=context):
                    raise PermissionError("project not named or seen")
            adjusted[key] = str(project.id)
            project_keys.add(key)
        task_id = args.get("task_id")
        if task_id and (tool_name == "get_task" or tool_name in _DIRECT_TASK_WRITE):
            row = await db.get(Task, UUID(str(task_id)))
            if row is None or getattr(row, "deleted_at", None) is not None or not getattr(row, "project_id", None):
                raise PermissionError("task unavailable")
            if tool_name in _DIRECT_TASK_WRITE and not (
                task_seen_in_turn(task_id, turn=context)
                or is_explicit_reference_in_turn("task", str(task_id), context=context)
            ):
                return args, frozenset(), frozenset(), AgentToolAuthorityDecision(
                    False, "tool target task was not server-authorized for this turn; find the task with list_tasks or search_task_candidates first", reason_code="resource_discovery_required")
            await _assert_project_permission(db, row.project_id, user_id, "write" if write else "read")
            resource_keys.add("task_id")
        for key in ("node_id", "knowledge_node_id", "docs_node_id"):
            node_id = args.get(key)
            if not node_id or tool_name not in {"docs_read", "docs_update_node", "docs_archive_node", "docs_delete_node"}:
                continue
            try:
                node_uuid = UUID(str(node_id))
            except (TypeError, ValueError, AttributeError):
                canonical = resolve_seen_docs_id(node_id, turn=context)
                if not canonical:
                    raise PermissionError("node reference unavailable")
                node_uuid = UUID(canonical)
            node = await db.get(KnowledgeNode, node_uuid)
            if node is None:
                raise PermissionError("node unavailable")
            if write and not (docs_seen(node_uuid, turn=context) or any(
                is_explicit_reference_in_turn(kind, str(node_uuid), context=context)
                for kind in ("docs", "node", "knowledge")
            )):
                return args, frozenset(), frozenset(), AgentToolAuthorityDecision(
                    False, "resource target was not server-authorized for this Agent turn; read the node with docs_read or docs_search first")
            allowed = await (can_write_node(db, node, user_id) if write else can_read_node(db, node, user_id))
            if not allowed:
                raise PermissionError("node permission denied")
            adjusted[key] = str(node_uuid)
            resource_keys.add(key)
        return adjusted, frozenset(project_keys), frozenset(resource_keys), None
    except asyncio.CancelledError:
        raise
    except Exception:
        return args, frozenset(), frozenset(), AgentToolAuthorityDecision(False, "human resource permission could not be verified", reason_code="resource_scope_denied")
    finally:
        if db is not None:
            await db.close()


async def _owner_job_target(resolver, context, name, args, *, write):
    """Pin a named Project or a concrete Task/Docs row to its current owner scope.

    The caller checks the Run first and revalidates *both* the source and
    target authority before returning the decision. The caller never gets a
    wildcard grant, and the tool itself still performs its ordinary ACL check.
    """
    from ..agents.project_management.common import _assert_project_permission, _resolve_project
    from ..memory.models import KnowledgeNode, Task
    from .docs_acl import can_read_node
    from .kanban_attempts import active_attempt

    actor = UUID(str(context.user_id))
    permission = "write" if write else "read"
    projects: set[str | None] = set()
    canonical: dict[str, str] = {}
    task_id = node_id = None
    db = await resolver._session()
    try:
        # Only the card's current attempt may select another Project.
        active = await active_attempt(
            db, card_id=context.job_id, attempt_id=context.attempt_id,
            agent_id=context.agent_id, revision_id=context.agent_revision_id, owner_id=actor,
        )
        if active is None or _canonical_id(active.card.project_id) != _canonical_id(context.project_id):
            raise PermissionError("Job Attempt expired or superseded")
        for key in _PROJECT_NAME_ARGUMENT_KEYS:
            ref = str(args.get(key) or "").strip()
            if not ref:
                continue
            if ref == "*":
                raise PermissionError("a concrete Project is required")
            project = await _resolve_project(db, ref, user_id=actor, permission=permission)
            if project is None:
                raise PermissionError("Project unavailable")
            projects.add(str(project.id))
            canonical[key] = str(project.id)
        if args.get("task_id"):
            task = await db.get(Task, UUID(str(args["task_id"])))
            if task is None or task.deleted_at is not None or not task.project_id:
                raise PermissionError("Task unavailable")
            await _assert_project_permission(db, task.project_id, actor, permission)
            projects.add(str(task.project_id))
            canonical["task_id"] = task_id = str(task.id)
        # docs_read and docs_mutate use target, legacy node tools use node_id.
        node_key = "target" if name in {"docs_read", "docs_mutate"} else "node_id"
        raw_node = args.get(node_key)
        if name.startswith("docs_") and _is_uuid_text(raw_node):
            node = await db.get(KnowledgeNode, UUID(str(raw_node)))
            if node is None or not await can_read_node(db, node, actor, required=permission):
                raise PermissionError("Docs node unavailable")
            if node.project_id is not None:
                projects.add(str(node.project_id))
            elif not projects and (write or args.get("view") == "edit"):
                # An edit token must be issued and consumed under the same
                # Personal scope, even if the originating Job has a Project.
                projects.add(None)
            canonical[node_key] = node_id = str(node.id)
        if len(projects) > 1:
            raise PermissionError("conflicting Projects")
        if not projects:
            return None, {}
        return JobToolTarget(projects.pop(), task_id, node_id), canonical
    finally:
        await db.close()


def _resolves_project_names(tool_definition: Any) -> bool:
    """True for a tool of ``agents/project_management``: its ``project`` argument is an id, slug or name."""

    module = str(getattr(getattr(tool_definition, "function", None), "__module__", "") or "")
    # The Docs and work-rule tools also take a Project id/reference in owner-delegated runs; without this,
    # a project-scoped call from a project-less CLI conversation is refused by the Agent Project scope check.
    return module.startswith(_PROJECT_NAME_TOOL_MODULE_PREFIX) or module in {
        "src.tools.docs_direct",
        "src.tools.memory.work_rule_tools",
    }


def _is_uuid_text(value: Any) -> bool:
    try:
        UUID(str(value or "").strip())
    except (TypeError, ValueError, AttributeError):
        return False
    return True


async def _project_ids_for_reference(user_id: UUID, reference: str) -> dict[str, str | None]:
    """The Project id ``reference`` names for ``user_id``, as the Task tools resolve it for a read and for a write.

    The same resolver the tools use, over the Projects the user can see.  ``None``: not found, ambiguous or
    not permitted.
    """

    from ..agents.project_management.common import _resolve_project
    from ..memory.database import get_database_manager

    manager = get_database_manager()
    raw_session = manager.get_session()
    db = await raw_session if inspect.isawaitable(raw_session) else raw_session
    try:
        resolved: dict[str, str | None] = {}
        for permission in ("read", "write"):
            try:
                project = await _resolve_project(db, reference, user_id=user_id, permission=permission)
            except (ValueError, PermissionError):
                resolved[permission] = None
            else:
                resolved[permission] = str(project.id) if project is not None else None
        return resolved
    finally:
        await db.close()


async def _resolve_project_name_arguments(
    context: Any,
    args: Mapping[str, Any],
    tool_definition: Any,
) -> tuple[Mapping[str, Any], AgentToolAuthorityDecision | None, frozenset[str]]:
    """Turn a Project name in ``project`` / ``project_id`` into the Project's id before the scope comparison.

    The comparison below is against the server-derived Project (the Job's / the conversation's), by id.  A Task tool
    may be given the Project by name ("Sigoto"); compared as text it never equals the id, so even the very same
    Project was refused.  The name is resolved over the Projects the user can see, with the resolver the tool itself
    uses (for a read and for a write: if those differ, nothing is allowed), and only the resulting id is compared:
    the same Project is allowed; another Project, or a name that is not found / ambiguous / not visible, is denied
    (``project_scope_denied`` / ``project_reference_unresolved``).  Without a Project in the context nothing is
    resolved (every explicit Project is refused, as before) with one exception: in the user's own Project-less
    chat a Project the user named in their message is the Task's target (the third return value lists those
    arguments; the scope comparison skips them).  The model choosing a Project itself never qualifies, and Jobs /
    other Agents are untouched.
    """

    if not _resolves_project_names(tool_definition):
        return args, None, frozenset()
    current = _canonical_id(getattr(context, "project_id", None))
    if not _is_uuid_text(getattr(context, "user_id", None)):
        return args, None, frozenset()
    if not _is_uuid_text(current):
        from .task_rule_intent import chat_may_target_named_project, user_named_project_id

        if not chat_may_target_named_project(context):
            return args, None, frozenset()
        user_id = UUID(str(context.user_id).strip())
        named_args = dict(args)
        user_named: set[str] = set()
        for key in _PROJECT_NAME_ARGUMENT_KEYS:
            raw = args.get(key)
            text = str(raw).strip() if raw not in (None, "") else ""
            if not text:
                continue
            try:
                project_id = await user_named_project_id(context, user_id, text)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("User-named Project check failed", exc_info=True)
                continue  # falls through to the unchanged refusal below
            if project_id is not None:
                named_args[key] = project_id
                user_named.add(key)
        return named_args, None, frozenset(user_named)
    user_id = UUID(str(context.user_id).strip())
    resolved_args = dict(args)
    cache: dict[str, dict[str, str | None]] = {}
    for key in _PROJECT_NAME_ARGUMENT_KEYS:
        raw = args.get(key)
        text = str(raw).strip() if raw not in (None, "") else ""
        if not text or _is_uuid_text(text) or _canonical_id(text) == current:
            continue
        try:
            ids = cache.get(text) or await _project_ids_for_reference(user_id, text)
        except asyncio.CancelledError:
            raise
        except Exception:
            return args, AgentToolAuthorityDecision(
                False, "Project reference could not be revalidated", reason_code="authority_revalidation_failed"
            ), frozenset()
        cache[text] = ids
        found = {value for value in ids.values() if value}
        if not found:
            return args, AgentToolAuthorityDecision(
                False,
                "Project reference does not name exactly one Project visible to the user",
                reason_code="project_reference_unresolved",
            ), frozenset()
        if found != {current}:
            return args, AgentToolAuthorityDecision(
                False,
                "tool target is outside the server-derived Agent Project scope",
                reason_code="project_scope_denied",
            ), frozenset()
        resolved_args[key] = current
    return resolved_args, None, frozenset()


def _project_scope_decision(
    context: Any,
    args: Mapping[str, Any],
    *,
    memory_tool: bool = False,
    user_named: frozenset[str] = frozenset(),
    task_read_ok: bool = False,
    direct_project_keys: frozenset[str] = frozenset(),
    direct_resource_keys: frozenset[str] = frozenset(),
    recoverable_task: bool = False,
    recoverable_docs: bool = False,
) -> AgentToolAuthorityDecision | None:
    canonical_project = _canonical_id(getattr(context, "project_id", None))
    for key in ("project_id", "project", "project_ref", "target_project_id"):
        raw = args.get(key)
        if raw in (None, "") or key in user_named or key in direct_project_keys:
            continue
        if not canonical_project or _canonical_id(raw) != canonical_project:
            return AgentToolAuthorityDecision(
                False,
                "tool target is outside the server-derived Agent Project scope",
            )
    for key, kind in (
        ("space_id", "space"),
        ("persona_id", "persona"),
        ("task_id", "task"),
    ):
        if memory_tool and kind == "task":
            # Memory scope validation already compares the requested Task to
            # the canonical current/explicit Task and persisted parent row.
            continue
        raw = args.get(key)
        if raw in (None, ""):
            continue
        if key in direct_resource_keys:
            continue
        if kind == "task" and task_read_ok and task_seen(raw, turn=context):
            continue  # a read of a Task the user's own search / list returned (see turn_task_visibility)
        if not is_explicit_reference_in_turn(kind, str(raw), context=context):
            return AgentToolAuthorityDecision(
                False,
                f"tool target {kind} was not server-authorized for this turn"
                + (
                    "; find the task with search_task_candidates or list_tasks first, or ask the user which one"
                    if kind == "task" and (task_read_ok or recoverable_task) else ""
                ),
                reason_code="resource_discovery_required" if kind == "task" else "",
            )
    # Resource IDs are not authority by themselves.  A model-produced Docs
    # node/file/media/artifact ID must either be a server-authorized explicit
    # reference on this turn or be rejected before the concrete human ACL
    # service runs.  This prevents a Project-A Agent from using a human user's
    # valid ACL to reach a Project-B resource.
    resource_keys = {
        "node_id": "docs",
        "knowledge_node_id": "docs",
        "docs_node_id": "docs",
        "document_id": "docs_document",
        "file_id": "file",
        "attachment_id": "attachment",
        "asset_id": "media_asset",
        "media_id": "media_asset",
        "artifact_id": "artifact",
        "resource_id": "resource",
        "work_item_id": "work_item",
        "agent_run_id": "agent_run",
        "docs_library_id": "docs_library",
        "library_id": "docs_library",
        "workspace_id": "workspace",
        "persona_ref": "persona",
        "character_id": "persona",
        "content_item_id": "media_content",
        "generation_plan_id": "media_plan",
        "action_id": "action",
        "delegation_id": "delegation",
    }
    for key, kind in resource_keys.items():
        raw = args.get(key)
        if raw in (None, ""):
            continue
        if key in direct_resource_keys:
            continue
        values = raw if isinstance(raw, (list, tuple, set, frozenset)) else (raw,)
        for value in values:
            text = str(value or "").strip()
            if not text:
                continue
            if is_explicit_reference_in_turn(kind, text, context=context):
                continue
            # Explicit @ references are normalized to a small set of canonical
            # resource kinds. Keep a narrow alias set for older mention rows.
            aliases = {
                "docs": ("docs", "node", "knowledge"),
                "docs_document": ("docs_document", "docs", "node", "knowledge"),
                "file": ("file", "workspace_file"),
                "attachment": ("attachment", "file"),
                "media_asset": ("media_asset", "media"),
                "artifact": ("artifact", "agent_artifact"),
                "work_item": ("work_item", "agent_work"),
                "agent_run": ("agent_run",),
                "resource": ("resource",),
            }.get(kind, (kind,))
            if any(is_explicit_reference_in_turn(alias, text, context=context) for alias in aliases):
                continue
            return AgentToolAuthorityDecision(
                False,
                "resource target was not server-authorized for this Agent turn"
                + ("; read the node with docs_read or docs_search first" if kind == "docs" and recoverable_docs else ""),
            )
    return None


async def _resource_scope_decision(
    context: Any,
    args: Mapping[str, Any],
    *,
    task_read_ok: bool = False,
    direct_resource_keys: frozenset[str] = frozenset(),
) -> AgentToolAuthorityDecision | None:
    """Resolve common resource targets to their canonical Project owner.

    The guard does not infer ownership from names or prompt text.  For a known
    UUID resource it asks the canonical ORM row for ``project_id`` (including
    the Docs node/attachment parent) and compares it to the server-derived
    turn Project. Unknown/missing rows fail closed for Agent turns.
    """

    targets: list[tuple[str, str, Any]] = []
    for key, kind in (
        ("task_id", "task"),
        ("node_id", "node"),
        ("knowledge_node_id", "node"),
        ("docs_node_id", "node"),
        ("attachment_id", "attachment"),
        ("file_id", "file"),
        ("asset_id", "asset"),
        ("media_id", "asset"),
        ("artifact_id", "artifact"),
    ):
        raw = args.get(key)
        if raw in (None, "") or key in direct_resource_keys:
            continue
        values = raw if isinstance(raw, (list, tuple, set, frozenset)) else (raw,)
        for value in values:
            if str(value or "").strip():
                targets.append((key, kind, value))
    if not targets:
        return None
    try:
        from ..memory.database import get_database_manager
        from ..memory.models import (
            ArtifactVersion,
            KnowledgeAttachment,
            KnowledgeNode,
            # edition:personal begin sns
            MediaAssetRevision,
            # edition:personal end sns
            Task,
        )

        manager = get_database_manager()
        raw_session = manager.get_session()
        db = await raw_session if inspect.isawaitable(raw_session) else raw_session
    except Exception:
        return AgentToolAuthorityDecision(False, "resource owner could not be resolved")
    try:
        project_id = _canonical_id(getattr(context, "project_id", None))
        for key, kind, raw in targets:
            try:
                resource_id = UUID(str(raw))
            except (TypeError, ValueError, AttributeError):
                return AgentToolAuthorityDecision(False, "resource target identifier is invalid")
            model = {
                "task": Task,
                "node": KnowledgeNode,
                "attachment": KnowledgeAttachment,
                "file": KnowledgeAttachment,
                # edition:personal begin sns
                "asset": MediaAssetRevision,
                # edition:personal end sns
                "artifact": ArtifactVersion,
            }.get(kind)
            row = await db.get(model, resource_id) if model is not None else None
            if row is None:
                return AgentToolAuthorityDecision(False, "resource target is unavailable")
            if kind == "task" and task_read_ok and task_seen(raw, turn=context):
                continue  # the user's own search returned it: readable from any of their chats
            if kind in {"attachment", "file"}:
                node_id = getattr(row, "node_id", None)
                node = await db.get(KnowledgeNode, node_id) if node_id is not None else None
                owner_project = getattr(node, "project_id", None) if node is not None else None
            else:
                owner_project = getattr(row, "project_id", None)
            if owner_project is None or not project_id or _canonical_id(owner_project) != project_id:
                return AgentToolAuthorityDecision(False, "resource target is outside the server-derived Agent Project scope")
        return None
    finally:
        await db.close()


async def _verified_run_authority(
    resolver: AgentAuthorityResolver,
    context: Any,
    *,
    agent_id: str,
    revision_id: str,
    scope: Any,
) -> tuple[bool, str | None, bool]:
    """Resolve the permission-controls snapshot and actor for this Agent turn.

    Returns ``(permission_controls_snapshot, actor_user_id, evidence_verified)``.
    When the turn scope has Agent permission controls disabled, neither the
    client projection nor a ContextVar by itself can grant authority, so the
    immutable Run evidence is re-read.  ``evidence_verified`` is False when that
    evidence could not be confirmed; the snapshot then stays restrictive.
    """

    verified_snapshot = True
    actor_id = None
    if not (isinstance(scope, Mapping) and scope.get("permission_controls_enabled") is False):
        return verified_snapshot, actor_id, True
    evidence_verified = False
    # Re-read immutable Run evidence at each tool invocation. Neither the
    # client projection nor a ContextVar by itself can grant authority.
    try:
        from ..memory.models import AgentRun
        from .agent_authority import run_permission_controls_snapshot
        from .agent_run_service import get_current_agent_run_id
        run_uuid = UUID(str(get_current_agent_run_id()))
        db = await resolver._session()
        try:
            run = await db.get(AgentRun, run_uuid)
            owner = _canonical_id(getattr(context, "user_id", None))
            # Job attempts have a separate live-lease and generation check.
            if (run is not None and owner
                    and _canonical_id(getattr(run, "user_id", None)) == owner
                    and _canonical_id(getattr(run, "agent_id", None)) == _canonical_id(agent_id)
                    and _canonical_id(getattr(run, "agent_revision_id", None)) == _canonical_id(revision_id)
                    and getattr(run, "job_id", None) is None
                    and _canonical_id(getattr(run, "session_id", None)) == _canonical_id(getattr(context, "session_id", None))
                    and _canonical_id(getattr(run, "project_id", None)) == _canonical_id(getattr(context, "project_id", None))):
                verified_snapshot = run_permission_controls_snapshot(run)
                actor_id = owner
                evidence_verified = True
        finally:
            await db.close()
    except asyncio.CancelledError:
        raise
    except Exception:
        verified_snapshot = True
        evidence_verified = False
    return verified_snapshot, actor_id, evidence_verified


async def _execution_authority(resolver, context, *, agent_id, revision_id, scope):
    """Resolve the running card separately from Chat manifest policy."""
    if getattr(context, "job_id", None):
        from .agent_run_service import get_current_agent_run_id
        from .kanban_attempts import active_attempt

        if _canonical_id(get_current_agent_run_id()) == _canonical_id(getattr(context, "attempt_id", None)):
            try:
                db = await resolver._session()
                try:
                    active = await active_attempt(
                        db, card_id=context.job_id, attempt_id=context.attempt_id,
                        agent_id=agent_id, revision_id=revision_id, owner_id=context.user_id,
                    )
                    if active and _canonical_id(active.card.project_id) == _canonical_id(context.project_id):
                        return None, str(active.owner_id), True, True
                finally:
                    await db.close()
            except Exception:
                logger.debug("Job attempt could not be verified", exc_info=True)
        return True, None, False, False
    snapshot, actor, verified = await _verified_run_authority(
        resolver, context, agent_id=agent_id, revision_id=revision_id, scope=scope,
    )
    return snapshot, actor, verified, False


async def guard_agent_tool_call_async(
    tool_name: str,
    tool_args: Mapping[str, Any] | None = None,
    *,
    tool_definition: Any = None,
    config: Any = None,
) -> AgentToolAuthorityDecision:
    """Revalidate current Agent authority before one concrete invocation.

    An allowed decision carries ``resolved_arguments``: the Project ids the guard authorized for arguments given as a
    Project name.  The caller runs the tool with those ids, so the Project that was authorized is the Project that is
    written (the tool would otherwise resolve the same name again, later, and could land on another Project).
    """

    resolved: dict[str, str] = {}
    decision = await _guard_agent_tool_call(
        tool_name, tool_args, tool_definition=tool_definition, config=config, resolved=resolved)
    if decision.allowed and resolved:
        decision = replace(decision, resolved_arguments=tuple(sorted(resolved.items())))
    return decision


async def _guard_agent_tool_call(
    tool_name: str,
    tool_args: Mapping[str, Any] | None = None,
    *,
    tool_definition: Any = None,
    config: Any = None,
    resolved: dict[str, str],
) -> AgentToolAuthorityDecision:
    context = get_turn_context()
    binding = getattr(context, "agent_execution_binding", None)
    if binding is None:
        return AgentToolAuthorityDecision(True)
    user_id = str(getattr(context, "user_id", None) or "").strip()
    agent_id = str(getattr(context, "agent_id", None) or getattr(binding, "agent_id", "") or "").strip()
    normalized_tool = str(tool_name or "").rsplit(".", 1)[-1].strip().lower()
    from ..llm.tool_policy import agent_capability_ids_for_tool

    tool_capabilities = agent_capability_ids_for_tool(
        normalized_tool,
        tool_definition,
    )
    revision_id = str(
        getattr(context, "agent_revision_id", None)
        or getattr(binding, "agent_revision_id", "")
        or ""
    ).strip()
    if not user_id or not agent_id or not revision_id:
        return _annotate_authority_denial(
            AgentToolAuthorityDecision(False, "Agent execution identity is incomplete"),
            tool_name=tool_name,
            tool_definition=tool_definition,
            layer="execution_identity",
            required_capabilities=tuple(sorted(tool_capabilities)),
            reason_code="execution_identity_missing",
        )
    args = dict(tool_args or {})
    if normalized_tool == "load_tool_pack":
        from ..llm.tool_packs import agent_tool_pack_denial_code

        denial_code = agent_tool_pack_denial_code(
            args.get("pack"),
            tool_definition,
        )
        if denial_code == "pack_unknown":
            return _annotate_authority_denial(
                AgentToolAuthorityDecision(False, "Unknown Agent tool pack"),
                tool_name=tool_name,
                tool_definition=tool_definition,
                layer="tool_pack",
                reason_code="pack_unknown",
            )
        if denial_code == "pack_not_allowed":
            return _annotate_authority_denial(
                AgentToolAuthorityDecision(False, "Agent tool pack is not available for this turn"),
                tool_name=tool_name,
                tool_definition=tool_definition,
                layer="tool_pack",
                reason_code="pack_not_allowed",
            )
        # Loading a pack changes only the session's presented schema. Every
        # concrete tool from that pack still passes this guard independently.
        return AgentToolAuthorityDecision(True)
    memory_scope_decision = await _memory_scope_decision(context, normalized_tool, args)
    if memory_scope_decision is not None and not memory_scope_decision.allowed:
        return _annotate_authority_denial(
            memory_scope_decision,
            tool_name=tool_name,
            tool_definition=tool_definition,
            layer="memory_scope",
            required_capabilities=tuple(sorted(tool_capabilities)),
        )
    scope_args: Mapping[str, Any] = (
        {} if normalized_tool == "delegate" else args
    )
    named_args = scope_args
    from ..llm.tool_policy import get_current_agent_tool_scope

    resolver = AgentAuthorityResolver(config=config)
    verified_snapshot, actor_id, evidence_verified, delegated = await _execution_authority(
        resolver, context, agent_id=agent_id, revision_id=revision_id, scope=get_current_agent_tool_scope(),
    )
    if getattr(context, "job_id", None) and not delegated:
        from ..tools.external_llm_permission import in_owner_delegated_job

        if not evidence_verified or in_owner_delegated_job():
            return _annotate_authority_denial(
                AgentToolAuthorityDecision(False, "Job Attempt is no longer active"),
                tool_name=tool_name, tool_definition=tool_definition, layer="execution_identity",
                required_capabilities=tuple(sorted(tool_capabilities)), reason_code="execution_identity_missing",
            )
    job_target = None
    # The kanban makes a Task in the Project it is given, so the owner must be able to write there.
    kanban = normalized_tool == "chats" and getattr(tool_definition, "owner", None) == "aoidots"
    if (getattr(context, "job_id", None) and evidence_verified and (delegated or verified_snapshot is False)
            and (kanban or tool_capabilities and _resolves_project_names(tool_definition)
                 and set(tool_capabilities) <= {"project_read", "project_write", "docs_read", "docs_write"})
            and (any(scope_args.get(key) for key in (*_PROJECT_NAME_ARGUMENT_KEYS, "task_id", "node_id"))
                 or (normalized_tool in {"docs_read", "docs_mutate"} and _is_uuid_text(scope_args.get("target"))))):
        try:
            job_target, canonical = await _owner_job_target(
                resolver, context, normalized_tool, scope_args,
                write=kanban or bool(set(tool_capabilities) & {"project_write", "docs_write"}),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return _annotate_authority_denial(
                AgentToolAuthorityDecision(False, "Job resource access could not be verified"),
                tool_name=tool_name, tool_definition=tool_definition, layer="resource_scope",
                required_capabilities=tuple(sorted(tool_capabilities)), reason_code="resource_scope_denied",
            )
        if job_target:
            scope_args = {**scope_args, **canonical}
            resolved.update(canonical)
    scope_args, direct_project_keys, direct_resource_keys, direct_denial = await _direct_chat_scope(
        context, normalized_tool, scope_args,
    )
    if direct_denial is not None:
        return _annotate_authority_denial(
            direct_denial, tool_name=tool_name, tool_definition=tool_definition,
            layer="project_scope", required_capabilities=tuple(sorted(tool_capabilities)), arguments=args,
        )
    if job_target:
        direct_project_keys = frozenset(canonical).intersection(_PROJECT_NAME_ARGUMENT_KEYS)
        direct_resource_keys = frozenset(canonical).intersection({"task_id", "node_id"})
    if direct_project_keys:
        name_denial, user_named = None, frozenset()
    else:
        scope_args, name_denial, user_named = await _resolve_project_name_arguments(context, scope_args, tool_definition)
    resolved.update({key: str(value) for key, value in scope_args.items()
                     if key in (*_PROJECT_NAME_ARGUMENT_KEYS, *direct_resource_keys)
                     and named_args.get(key) != value})
    # A read-only Project tool (``project_read`` and nothing else) in the user's own chat may read a Task that the
    # user's own search / list returned.  Writes, Jobs, other Agents and ``strict_project_scope`` do not qualify.
    task_read_ok = (
        bool(tool_capabilities)
        and set(tool_capabilities) <= {"project_read"}
        and is_owner_chat_turn(context)
    )
    if name_denial is not None:
        return _annotate_authority_denial(
            name_denial,
            tool_name=tool_name,
            tool_definition=tool_definition,
            layer="project_scope",
            required_capabilities=tuple(sorted(tool_capabilities)),
            arguments=args,
        )
    scope_decision = _project_scope_decision(
        context,
        scope_args,
        memory_tool=normalized_tool in _AGENT_MEMORY_TOOLS,
        user_named=user_named,
        task_read_ok=task_read_ok,
        direct_project_keys=direct_project_keys,
        direct_resource_keys=direct_resource_keys,
        recoverable_task=_direct_human_turn(context) and normalized_tool in _DIRECT_TASK_WRITE,
        recoverable_docs=_direct_human_turn(context) and normalized_tool in {"docs_update_node", "docs_archive_node", "docs_delete_node"},
    )
    if scope_decision is not None:
        return _annotate_authority_denial(
            scope_decision,
            tool_name=tool_name,
            tool_definition=tool_definition,
            layer="project_scope",
            required_capabilities=tuple(sorted(tool_capabilities)),
            arguments=args,
        )
    resource_decision = await _resource_scope_decision(
        context,
        (
            {}
            if normalized_tool == "delegate"
            else args
        ),
        task_read_ok=task_read_ok,
        direct_resource_keys=direct_resource_keys,
    )
    if resource_decision is not None:
        return _annotate_authority_denial(
            resource_decision,
            tool_name=tool_name,
            tool_definition=tool_definition,
            layer="resource_scope",
            required_capabilities=tuple(sorted(tool_capabilities)),
            arguments=args,
        )
    if normalized_tool == "ask_user_question":
        return AgentToolAuthorityDecision(True)
    capabilities = agent_capability_ids_for_tool(normalized_tool, tool_definition)
    if delegated and not capabilities:
        from .agent_authority import JOB_COMMAND_GROUPS, JOB_WORKSPACE_GROUPS

        capabilities = frozenset(group.removeprefix("job_")
                                 for catalog in (JOB_WORKSPACE_GROUPS, JOB_COMMAND_GROUPS)
                                 for group, members in catalog.items() if normalized_tool in members)
    if not capabilities:
        from ..features import Features

        if evidence_verified and (delegated or verified_snapshot is False) and not Features.is_enterprise():
            try:
                decision = await resolver.resolve(
                    agent_id=agent_id, revision_id=revision_id, actor_user_id=actor_id,
                    permission_controls_snapshot=verified_snapshot, _owner_job=delegated,
                    project_id=getattr(context, "project_id", None),
                )
                if decision.allowed and decision.permission_controls_enabled is False:
                    return AgentToolAuthorityDecision(True, job_target=job_target)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # Preserve the existing denial if authority cannot be checked.
        owner = str(getattr(tool_definition, "owner", "") or "").strip().casefold()
        reason_code = "tool_owner_unknown" if owner and owner not in {
            "core",
            "aoi_tools",
            "tool_packs",
        } else "capability_unresolved"
        return _annotate_authority_denial(
            AgentToolAuthorityDecision(False, "Unknown Agent capability/resource; execution is blocked"),
            tool_name=tool_name,
            tool_definition=tool_definition,
            layer="capability_resolver",
            reason_code=reason_code,
        )
    authority_projects = [getattr(context, "project_id", None)]
    if job_target and _canonical_id(job_target.project_id) != _canonical_id(authority_projects[0]):
        authority_projects.append(job_target.project_id)
    reasons: list[str] = []
    allowed_capabilities: list[str] = []
    for capability in sorted(capabilities):
        try:
            decisions = [
                await resolver.resolve(
                    agent_id=agent_id,
                    revision_id=revision_id,
                    actor_user_id=actor_id,
                    permission_controls_snapshot=verified_snapshot, _owner_job=delegated,
                    project_id=project_id,
                    required_capability=capability,
                )
                for project_id in authority_projects
            ]
        except asyncio.CancelledError:
            raise
        except Exception:
            return _annotate_authority_denial(
                AgentToolAuthorityDecision(
                    False,
                    "Agent authority could not be revalidated",
                    capability,
                    tuple(sorted(capabilities)),
                ),
                tool_name=tool_name,
                tool_definition=tool_definition,
                layer="capability_resolver",
                reason_code="capability_revalidation_failed",
            )
        if job_target and decisions[0].permission_controls_enabled is not False:
            reasons.append("project_scope_denied")
            continue
        if all(decision.allowed for decision in decisions):
            allowed_capabilities.append(capability)
            continue
        reasons.extend(str(item) for decision in decisions for item in decision.deny_reasons if str(item))
    # A tool may belong to more than one authority family (for example an
    # arbitrary command is both workspace_write and command_execute).  The
    # Agent/human intersection is valid only when every family is still
    # granted.  Returning on the first allowed family would turn a revoked
    # capability into a fail-open native/provider execution.
    if len(allowed_capabilities) == len(capabilities):
        return AgentToolAuthorityDecision(
            True,
            capability=allowed_capabilities[0] if allowed_capabilities else None,
            job_target=job_target,
        )
    reason = reasons[0] if reasons else "Agent authority intersection denied this tool"
    return _annotate_authority_denial(
        AgentToolAuthorityDecision(
            False,
            reason,
            sorted(capabilities)[0],
            tuple(sorted(capabilities)),
        ),
        tool_name=tool_name,
        tool_definition=tool_definition,
        layer="capability_resolver",
        reason_code=_authority_reason_code(
            reason,
            fallback="capability_not_in_ceiling",
        ),
    )


async def probe_denied_agent_capabilities_async(*, config: Any = None) -> frozenset[str]:
    """Return the ceiling capability families the live authority already denies.

    The static AgentRevision ceiling says which tools *could* run.  Project
    grants, Space assignments and organization policy are only known at
    execution time, so a tool inside the ceiling can still be refused for every
    call (for example an Agent without a grant on a Space project).  Probing
    each family once per turn lets the provider schemas leave those tools out
    instead of offering a tool whose every call is blocked.

    The probe answers with the same resolver and Run evidence as
    :func:`guard_agent_tool_call_async`.  Whenever the answer cannot be proven
    (no Agent scope, unverifiable Run evidence, resolver failure) it returns an
    empty set: exposure then stays at the static ceiling and execution remains
    guarded by the per-invocation check.
    """

    context = get_turn_context()
    binding = getattr(context, "agent_execution_binding", None)
    if binding is None:
        return frozenset()
    from ..llm.tool_policy import get_current_agent_tool_scope

    scope = get_current_agent_tool_scope()
    if not isinstance(scope, Mapping):
        return frozenset()
    ceiling = scope.get("capabilities")
    if not isinstance(ceiling, (set, frozenset, tuple, list)):
        return frozenset()
    from .agent_capabilities import AGENT_CAPABILITY_CATALOG

    families = sorted(
        {str(item).strip() for item in ceiling if str(item).strip()}
        & set(AGENT_CAPABILITY_CATALOG)
    )
    user_id = str(getattr(context, "user_id", None) or "").strip()
    agent_id = str(getattr(context, "agent_id", None) or getattr(binding, "agent_id", "") or "").strip()
    revision_id = str(
        getattr(context, "agent_revision_id", None)
        or getattr(binding, "agent_revision_id", "")
        or ""
    ).strip()
    if not families or not user_id or not agent_id or not revision_id:
        return frozenset()
    resolver = AgentAuthorityResolver(config=config)
    verified_snapshot, actor_id, evidence_verified, delegated = await _execution_authority(
        resolver,
        context,
        agent_id=agent_id,
        revision_id=revision_id,
        scope=scope,
    )
    if not evidence_verified:
        return frozenset()
    denied: set[str] = set()
    denial_reasons: dict[str, tuple[str, ...]] = {}
    try:
        session = await resolver._session()
        try:
            for capability in families:
                decision = await resolver.resolve(
                    session=session,
                    agent_id=agent_id,
                    revision_id=revision_id,
                    actor_user_id=actor_id,
                    permission_controls_snapshot=verified_snapshot, _owner_job=delegated,
                    project_id=getattr(context, "project_id", None),
                    required_capability=capability,
                )
                if not decision.allowed:
                    denied.add(capability)
                    denial_reasons[capability] = tuple(
                        reason for reason in decision.deny_reasons
                        if isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason)
                    ) or ("authority_denied",)
        finally:
            await session.close()
    except asyncio.CancelledError:
        raise
    except Exception:
        return frozenset()
    if denied:
        scope["authority_preflight_denials"] = denial_reasons
        scope["authority_preflight_all_denied"] = len(denied) == len(families)
    return frozenset(denied)


def log_agent_preflight_exclusions(tool_count: int) -> None:
    """Log the probe once when the effective provider tool list is known."""
    from ..llm.tool_policy import get_current_agent_tool_scope
    from .agent_run_service import get_current_agent_run_id

    scope = get_current_agent_tool_scope()
    if not isinstance(scope, dict) or scope.get("authority_denials_logged"):
        return
    reasons = scope.get("authority_preflight_denials")
    if not reasons:
        return
    context = get_turn_context()
    binding = getattr(context, "agent_execution_binding", None)
    agent_id = getattr(context, "agent_id", None) or getattr(binding, "agent_id", None)
    scope["authority_denials_logged"] = True
    log = logger.warning if scope.get("authority_preflight_all_denied") else logger.info
    log(
        "Agent capability preflight exclusions run_id=%s agent_id=%s denied=%s tool_count=%d",
        get_current_agent_run_id() or "unknown", agent_id or "unknown", reasons, tool_count,
    )


async def refresh_agent_tool_scope_denials_async(*, config: Any = None) -> frozenset[str]:
    """Record the probed denials on the active Agent tool scope.

    Best effort by design: a failed probe leaves the static exposure in place.
    """

    try:
        denied = await probe_denied_agent_capabilities_async(config=config)
    except asyncio.CancelledError:
        raise
    except Exception:
        return frozenset()
    from ..llm.tool_policy import record_current_agent_tool_scope_denials

    record_current_agent_tool_scope_denials(denied)
    return denied


async def guard_agent_native_capabilities_async(
    capabilities: set[str] | tuple[str, ...] | list[str] | frozenset[str],
    *,
    config: Any = None,
) -> AgentToolAuthorityDecision:
    """Revalidate the authority families exposed by a native CLI invocation.

    Native shell/apply-patch/MCP surfaces do not pass through an AoiTalk
    ``ToolDefinition``.  Map the finite provider surface to the same central
    guard so native capability checks use the exact AgentRevision and current
    grants as managed tools.
    """

    native_tool_by_capability = {
        "workspace_read": "read_file",
        "workspace_write": "edit_file",
        "command_execute": "execute_command",
    }
    for capability in sorted({str(item).strip() for item in capabilities if str(item).strip()}):
        tool_name = native_tool_by_capability.get(capability)
        if tool_name is None:
            return AgentToolAuthorityDecision(
                False,
                "Unknown native Agent capability; execution is blocked",
                capability,
            )
        decision = await guard_agent_tool_call_async(
            tool_name,
            {},
            config=config,
        )
        if not decision.allowed:
            return decision
    return AgentToolAuthorityDecision(True)


def guard_agent_native_capabilities_sync(
    capabilities: set[str] | tuple[str, ...] | list[str] | frozenset[str],
    *,
    config: Any = None,
) -> AgentToolAuthorityDecision:
    """Synchronous bridge for the provider/native CLI pre-execution gate."""

    coroutine = guard_agent_native_capabilities_async(capabilities, config=config)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    context = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(context.run, asyncio.run, coroutine).result()


def guard_agent_tool_call_sync(
    tool_name: str,
    tool_args: Mapping[str, Any] | None = None,
    *,
    tool_definition: Any = None,
    config: Any = None,
) -> AgentToolAuthorityDecision:
    """Synchronous bridge used by native/CLI tool lanes.

    When called from an event loop, the existing context is copied into a
    short-lived worker thread so the async DB resolver can run without nesting
    event loops or treating a coroutine object as an allow decision.
    """

    coroutine = guard_agent_tool_call_async(
        tool_name,
        tool_args,
        tool_definition=tool_definition,
        config=config,
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    context = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(context.run, asyncio.run, coroutine).result()


__all__ = [
    "AgentToolAuthorityDecision",
    "guard_agent_native_capabilities_async",
    "guard_agent_native_capabilities_sync",
    "guard_agent_tool_call_async",
    "guard_agent_tool_call_sync",
    "probe_denied_agent_capabilities_async",
    "refresh_agent_tool_scope_denials_async",
]
