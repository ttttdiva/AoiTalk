"""Validate workspace and Project mutation targets against the current turn."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import hashlib
import inspect
import logging
import os
import re
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)


# These names are kept here as a narrow, dependency-free fallback for tools
# created outside ``src.llm.tool_policy``.  The policy module remains the
# source of the complete mutation classification when it is importable.
_PROJECT_MUTATION_NAMES = frozenset(
    {
        "organize_project_information_from_folder",
        "patch_project_information_doc",
        "attach_project_information_reference",
        "upsert_project_qa_entry",
        "archive_project_qa_entry",
        "configure_project_management_files",
        "create_record_table",
        "append_record_rows",
        "update_record_row",
        "delete_record_rows",
        "delete_record_table",
        "create_task",
        "update_task",
        "delete_task",
        "assign_task",
        "schedule_task",
        "start_timer",
        "stop_timer",
        "log_time",
        "sync_issue_table",
        "sync_wbs_tasks",
    }
)
_DOCS_MUTATION_NAMES = frozenset(
    {
        # edition:personal begin personal
        "docs_ingest_personal_document",
        # edition:personal end personal
        "docs_attach_workspace_file",
        "docs_place_workspace_file",
        "docs_create_nodes",
        "docs_update_node",
        "docs_mutate",
        "inbox_update_item",
        "docs_move_node",
        "docs_archive_node",
        "docs_delete_node",
    }
)
_FILESYSTEM_MUTATION_NAMES = frozenset(
    {
        "execute_command",
        "create_workspace_directory",
        "upload_workspace_file",
        "delete_workspace_item",
        "move_workspace_item",
        "copy_workspace_item",
        "upload_user_file",
        "delete_user_file",
        "create_file",
        "write_file",
        "delete_file",
        "append_to_file",
        "edit_file",
        "insert_to_file",
        "undo_edit",
    }
)
_WORKSPACE_MUTATION_NAMES = (
    _PROJECT_MUTATION_NAMES | _DOCS_MUTATION_NAMES | _FILESYSTEM_MUTATION_NAMES
)

_EXTERNAL_TOOL_NAMES = frozenset(
    {
        "propose_external_action",
        "execute_external_action",
        "send_message",
        "send_email",
        "send_sms",
    }
)
_RAW_RESOURCE_ARGUMENTS = frozenset(
    {
        "resource_key",
        "workspace_resource_key",
        "resource_hash",
        "workspace_hash",
        "lease_token",
    }
)
_PROJECT_ARGUMENTS = (
    "project_id",
    "project",
    "project_ref",
    "target_project_id",
)
_TASK_ARGUMENTS = ("task_id", "task", "target_task_id")
_RESOURCE_ID_ARGUMENTS = (
    "doc_id",
    "document_id",
    "node_id",
    "knowledge_node_id",
    "docs_node_id",
    "attachment_id",
    "file_id",
    "asset_id",
    "media_id",
    "artifact_id",
)
_PATH_ARGUMENTS = (
    "path",
    "file_path",
    "workspace_path",
    "working_directory",
    "cwd",
    "src",
    "dest",
    "source",
    "destination",
    "target_path",
)

_sync_lease_context: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "tool_mutation_resource_guard_sync_lease_context",
    default=False,
)


_PROJECT_NOT_NAMED_HINT = (
    "この Project はこの会話でユーザーが指定していないため、ここでは使えません。同じ引数で再試行せず、"
    "ユーザーに対象の Project を確認するか、project を省略してください。"
)
_PROJECT_OUTSIDE_HINT = (
    "この会話・実行の Project の外にある Project は指定できません。同じ引数で再試行せず、"
    "project を省略するか、ユーザーに確認してください。"
)
_PROJECT_CONFLICT_HINT = "project と project_id が食い違っています。片方だけを指定して再実行してください。"


class ToolMutationResourceDenied(PermissionError):
    """The concrete mutation has no server-authorized canonical resource.

    ``resource`` / ``target`` say which resource was refused (logged, never model text).  ``safe_code`` and
    ``safe_hint`` are fixed strings the tool runtime may show the model so it can correct itself instead of
    retrying the same arguments; they never carry user or tool content.
    """

    safe_code = "mutation_resource_denied"
    safe_hint: str | None = None

    def __init__(
        self,
        message: str = "",
        *,
        resource: str | None = None,
        target: Any = None,
        code: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.resource = resource
        self.target = None if target is None else str(target)[:120]
        if code:
            self.safe_code = code
        if hint:
            self.safe_hint = hint


def _project_denied(message: str, *, code: str, hint: str, target: Any = None) -> ToolMutationResourceDenied:
    return ToolMutationResourceDenied(message, resource="project", target=target, code=code, hint=hint)


class ToolMutationResourceBusy(ToolMutationResourceDenied):
    """The canonical resource is currently leased by another turn."""


@dataclass(frozen=True, slots=True)
class CanonicalMutationResource:
    """One server-resolved shared resource identity."""

    key: str
    kind: str
    project_id: str | None = None
    workspace_root: Path | None = None


def _tool_name(tool_definition: Any) -> str:
    value = tool_definition.get("name") if isinstance(tool_definition, Mapping) else getattr(tool_definition, "name", "")
    return str(value or "").rsplit(".", 1)[-1].strip().casefold()


def _metadata(tool_definition: Any, name: str, default: Any = None) -> Any:
    if isinstance(tool_definition, Mapping):
        return tool_definition.get(name, default)
    return getattr(tool_definition, name, default)


def _uuid(value: Any) -> str | None:
    if value in (None, ""):
        return None
    try:
        return str(UUID(str(value).strip()))
    except (TypeError, ValueError, AttributeError):
        return None


def _id(value: Any) -> str:
    return str(value or "").strip().casefold()


def _read_only_command_capability_proof(
    tool_definition: Any,
    context: Any,
) -> bool:
    """Accept only server-owned metadata for a read-only shell exception.

    Command text is deliberately absent from this decision.  The registry may
    attach the marker to a retained definition, or a trusted Agent execution
    config may carry it; neither value can be supplied through model tool
    arguments.
    """

    availability = _metadata(tool_definition, "availability")
    if isinstance(availability, Mapping) and availability.get(
        "read_only_command_capability"
    ) is True:
        return True
    config = getattr(context, "agent_execution_config", None)
    return isinstance(config, Mapping) and config.get(
        "read_only_command_capability"
    ) is True


def _is_workspace_mutation(
    tool_definition: Any,
    arguments: Mapping[str, Any] | None = None,
) -> bool:
    """Classify only mutations that share Project/workspace state."""

    name = _tool_name(tool_definition)
    if name in _EXTERNAL_TOOL_NAMES:
        return False
    side_effect = str(_metadata(tool_definition, "side_effect", "") or "").strip().casefold()
    owner = str(_metadata(tool_definition, "owner", "") or "").strip().casefold()
    if side_effect in {
        "message",
        "external",
        "external_action",
        "network",
        "approval",
    }:
        return False
    if owner in {
        "external_action",
        "operations",
        "media",
        # edition:personal begin media
        "spotify",
        # edition:personal end media
        "browser_agent",
        "computer_use",
        "cloud_advisor",
        "search",
        "mcp",
        # Personal deadline drafts are owner/session/message-bound database
        # candidates. Their PersonalAgentTools authority and atomic draft
        # service own the resource boundary; they do not mutate a Project or
        # Agent workspace and must not borrow a shared-workspace lease.
        "personal_deadline_draft",
    }:
        return False
    if name == "execute_command":
        # Shell redirection, interpreter snippets, and provider-specific
        # command syntax cannot be classified safely from raw text.  Every
        # command therefore uses the mutation resource fence; a server-owned
        # read-only command proof is checked later with the full turn context.
        return True
    if name in _WORKSPACE_MUTATION_NAMES:
        return True
    if owner in {"filesystem", "docs", "project_management"} and side_effect not in {
        "",
        "none",
        "read",
        "readonly",
        "read_only",
        "observe",
        "query",
    }:
        return True
    side_effect_tokens = {
        part.strip()
        for part in re.split(r"[,/\s]+", side_effect)
        if part.strip()
    }
    if side_effect_tokens.intersection(
        {
            "write",
            "writes",
            "mutation",
            "mutating",
            "database",
            "db",
            "project",
            "docs",
            "filesystem",
            "state",
            "process",
            "delete",
        }
    ):
        try:
            from ..llm.tool_policy import tool_definition_is_mutating

            return bool(tool_definition_is_mutating(name, tool_definition=tool_definition))
        except Exception:
            return True
    return False


def is_workspace_mutation(
    tool_definition: Any,
    arguments: Mapping[str, Any] | None = None,
) -> bool:
    """Public classification used by ``ToolDefinition`` and focused tests."""

    return _is_workspace_mutation(tool_definition, arguments)


def _is_filesystem_mutation(tool_definition: Any) -> bool:
    name = _tool_name(tool_definition)
    return name in _FILESYSTEM_MUTATION_NAMES


def _resource_key_for_workspace_root(root: Path) -> str:
    canonical = Path(root).resolve()
    material = os.path.normcase(os.path.normpath(str(canonical)))
    return f"workspace:{hashlib.sha256(material.encode('utf-8', 'surrogatepass')).hexdigest()}"


def _resource_key_for_user_namespace(user_id: str) -> str:
    """Return a canonical lease key for projectless owner-scoped mutations."""

    material = f"aoitalk-user-namespace:{str(user_id).casefold()}"
    return f"workspace:{hashlib.sha256(material.encode('utf-8')).hexdigest()}"


def _current_workspace_scope() -> Mapping[str, Any] | None:
    try:
        from ..llm.tool_policy import get_current_agent_workspace_scope

        value = get_current_agent_workspace_scope()
        return value if isinstance(value, Mapping) else None
    except Exception:
        return None


def _current_turn() -> Any:
    try:
        from .turn_context import get_turn_context

        return get_turn_context()
    except Exception:
        return None


def require_docs_target_in_turn(node_id: Any, *, structural: bool = False, context: Any = None) -> None:
    """Require trusted turn evidence for an existing Docs mutation target.

    The concrete Docs service remains responsible for the user's write ACL.
    Newly created local references are resolved by that service, not treated as
    evidence for existing nodes here.
    """
    turn = context or _current_turn()
    from .agent_authority_guard import _direct_human_turn
    if not getattr(turn, "agent_execution_binding", None) or not _direct_human_turn(turn):
        return
    from .turn_context import is_explicit_reference_in_turn
    if any(is_explicit_reference_in_turn(kind, str(node_id), context=turn)
           for kind in ("docs", "doc", "node", "knowledge")):
        return
    if not structural:
        from .turn_docs_visibility import docs_seen
        if docs_seen(node_id, turn=turn):
            return
    raise ToolMutationResourceDenied(
        "Docs target was not authorized for this turn; read the node with docs_read or docs_search first",
        resource="docs", hint="docs_read か docs_search で対象のノードを読んでから、もう一度呼んでください。",
    )


def validate_docs_changeset_targets(root_id: Any, payload: Mapping[str, Any], *, context: Any = None) -> None:
    require_docs_target_in_turn(root_id, context=context)
    for operation in payload.get("operations", []):
        if not isinstance(operation, dict):
            continue  # the changeset parser reports malformed operations
        kind = operation.get("op")
        for key in ("node_id", "parent_id"):
            value = str(operation.get(key) or "")
            if value and not value.startswith("local:"):
                require_docs_target_in_turn(value, structural=kind in {"move", "archive"}, context=context)


def _owners_card(context: Any) -> bool:
    """A card works for the owner who asked for it, on whatever of the owner's records it needs. The services' own ACL stays."""
    from src.features import Features

    return bool(getattr(context, "card_id", None)) and Features.profile_name() == "personal"


def _validate_target_ids(arguments: Mapping[str, Any], context: Any, tool_name: str = "") -> None:
    """Reject model-supplied aliases that escape the current turn scope."""

    current_task = _id(getattr(context, "task_id", None))
    for key in _TASK_ARGUMENTS:
        supplied = arguments.get(key)
        if supplied in (None, ""):
            continue
        seen_task = False
        if tool_name in {"update_task", "schedule_task", "assign_task"}:
            from .agent_authority_guard import _direct_human_turn
            from .turn_task_visibility import task_seen_in_turn
            from .turn_context import is_explicit_reference_in_turn
            seen_task = _direct_human_turn(context) and (
                task_seen_in_turn(supplied, turn=context)
                or is_explicit_reference_in_turn("task", str(supplied), context=context)
            )
        if current_task and _id(supplied) != current_task and not seen_task and not _owners_card(context):
            raise ToolMutationResourceDenied("tool Task target is outside the current turn scope")

    # A resource/document UUID is still checked by the concrete service ACL.
    # When the turn has an explicit server-validated mention, however, do not
    # let a different model-provided ID replace that reference.
    try:
        from .turn_context import is_explicit_reference_in_turn
    except Exception:
        is_explicit_reference_in_turn = None
    for key in _RESOURCE_ID_ARGUMENTS:
        supplied = arguments.get(key)
        if supplied in (None, "") or not callable(is_explicit_reference_in_turn):
            continue
        aliases = {
            "doc_id": ("docs", "doc", "node"),
            "document_id": ("docs_document", "docs", "node"),
            "node_id": ("docs", "node", "knowledge"),
            "knowledge_node_id": ("docs", "node", "knowledge"),
            "docs_node_id": ("docs", "node", "knowledge"),
            "file_id": ("file", "workspace_file"),
            "attachment_id": ("attachment", "file"),
            "asset_id": ("asset", "media_asset", "media"),
            "media_id": ("asset", "media_asset", "media"),
            "artifact_id": ("artifact", "agent_artifact"),
        }[key]
        values = supplied if isinstance(supplied, (list, tuple, set, frozenset)) else (supplied,)
        for value in values:
            if tool_name == "docs_update_node" and key in {"node_id", "knowledge_node_id", "docs_node_id"}:
                from .agent_authority_guard import _direct_human_turn
                from .turn_docs_visibility import docs_seen
                if _direct_human_turn(context) and docs_seen(value, turn=context):
                    continue
            if not any(is_explicit_reference_in_turn(alias, str(value), context=context) for alias in aliases):
                # No explicit reference list means the service's own ACL is
                # still the canonical resolver.  A populated list is a hard
                # server boundary and must match it exactly.
                refs = getattr(context, "explicit_references", ()) or ()
                if refs:
                    raise ToolMutationResourceDenied("tool resource target was not authorized for this turn")


def _validate_scope_paths(tool_definition: Any, arguments: Mapping[str, Any], scope: Any) -> None:
    """Check every supplied filesystem target against the issued run scope."""

    paths = [(key, arguments.get(key)) for key in _PATH_ARGUMENTS if arguments.get(key) not in (None, "")]
    if not paths:
        return
    name = _tool_name(tool_definition)
    for key, raw in paths:
        # Path lists are not an authority; each element is checked individually
        # if a tool exposes one as a convenience.
        values = raw if isinstance(raw, (list, tuple, set, frozenset)) else (raw,)
        for value in values:
            if not isinstance(value, (str, os.PathLike)):
                raise ToolMutationResourceDenied("filesystem mutation path is invalid")
            if name == "execute_command" and key in {"working_directory", "cwd"}:
                decision = scope.check_command_cwd(value)
            elif name in {"move_workspace_item", "copy_workspace_item"} and key == "src":
                decision = scope.check_delete(value) if name == "move_workspace_item" else scope.check_read(value)
            else:
                decision = scope.check_mutation(value)
            if not bool(getattr(decision, "allowed", False)):
                raise ToolMutationResourceDenied("filesystem target is outside the current run scope")


def _canonical_project_from_turn(
    context: Any,
    arguments: Mapping[str, Any],
    shared: Mapping[str, Any] | None,
    *,
    bound_project_id: str | None = None,
    user_named: Mapping[str, str] | None = None,
) -> str | None:
    current = _uuid(getattr(context, "project_id", None))
    shared_project = _uuid(shared.get("project_id")) if shared else None
    if shared and shared.get("project_id") not in (None, "") and shared_project is None:
        raise ToolMutationResourceDenied("shared Project scope is invalid")
    supplied_values = [arguments.get(key) for key in _PROJECT_ARGUMENTS if arguments.get(key) not in (None, "")]
    supplied = None
    for value in supplied_values:
        parsed = _uuid(value)
        if parsed is None and user_named:
            # A name or slug the user's own words named (the Agent authority guard normally hands over its id).
            parsed = user_named.get(_id(value))
        if parsed is None:
            raise _project_denied(
                "tool Project target is not canonical",
                code="project_not_named_in_request", hint=_PROJECT_NOT_NAMED_HINT, target=value,
            )
        if supplied is not None and parsed != supplied:
            raise _project_denied(
                "tool Project targets conflict",
                code="project_targets_conflict", hint=_PROJECT_CONFLICT_HINT, target=value,
            )
        supplied = parsed
    if supplied is not None:
        directly_authorized = supplied in set((user_named or {}).values()) or _owners_card(context)
        if current is not None and supplied != current and not directly_authorized:
            raise _project_denied(
                "tool Project target is outside the current turn scope",
                code="project_outside_turn_scope", hint=_PROJECT_OUTSIDE_HINT, target=supplied,
            )
        if shared_project is not None and supplied != shared_project:
            raise _project_denied(
                "tool Project target is outside the active shared lease",
                code="project_outside_turn_scope", hint=_PROJECT_OUTSIDE_HINT, target=supplied,
            )
        if bound_project_id is not None and supplied != bound_project_id:
            raise _project_denied(
                "tool Project target is outside the active Agent workspace",
                code="project_outside_turn_scope", hint=_PROJECT_OUTSIDE_HINT, target=supplied,
            )
        if current is None and shared_project is None and bound_project_id is None:
            # A model argument may select a row, but it cannot create the server authority that would make that
            # row a writable resource.  The one authority a Project-less chat has is the user's own words: a
            # Project they named (judged by ``user_named_project_id``, the same judgement as the authority guard).
            if not directly_authorized:
                raise _project_denied(
                    "tool Project target lacks a server-bound scope",
                    code="project_not_named_in_request", hint=_PROJECT_NOT_NAMED_HINT, target=supplied,
                )
        return supplied
    if current is not None:
        if shared_project is not None and shared_project != current:
            raise ToolMutationResourceDenied("current Project differs from active shared lease")
        if bound_project_id is not None and bound_project_id != current:
            raise ToolMutationResourceDenied("current Project differs from active Agent workspace")
        return current
    if shared_project is not None:
        if bound_project_id is not None and bound_project_id != shared_project:
            raise ToolMutationResourceDenied("shared Project differs from active Agent workspace")
        return shared_project
    return bound_project_id


def canonical_resource_for_tool(
    tool_definition: Any,
    arguments: Mapping[str, Any] | None = None,
    *,
    context: Any | None = None,
    user_named_projects: Mapping[str, str] | None = None,
) -> CanonicalMutationResource | None:
    """Resolve the canonical Project/workspace resource for one mutation.

    ``user_named_projects`` maps a Project argument the user's own words named (a UUID, slug or name, casefolded)
    to its canonical id; ``mutation_resource_lease`` fills it from the shared judgement.

    ``None`` means that this is a read-only/non-workspace mutation or a
    legacy unscoped direct call.  An authenticated scoped mutation without a
    canonical resource raises ``ToolMutationResourceDenied``.
    """

    if not _is_workspace_mutation(tool_definition, arguments):
        return None
    args = dict(arguments or {})
    context = context or _current_turn()
    if context is None:
        return None
    if _tool_name(tool_definition) == "execute_command" and _read_only_command_capability_proof(
        tool_definition,
        context,
    ):
        return None

    for key in _RAW_RESOURCE_ARGUMENTS:
        if args.get(key) not in (None, ""):
            raise ToolMutationResourceDenied("raw resource lease arguments are not authority")

    _validate_target_ids(args, context, _tool_name(tool_definition))
    workspace_scope = _current_workspace_scope()
    if workspace_scope is not None and bool(workspace_scope.get("readonly")):
        raise ToolMutationResourceDenied("Agent workspace is read-only")
    # Docs write tools resolve project names, slugs and UUIDs through their
    # own Project service and perform the write ACL check there.  Their
    # model-supplied reference is not yet a canonical UUID at this layer.
    project_args = args
    if _tool_name(tool_definition) in {
        "docs_create_nodes", "docs_attach_workspace_file", "docs_place_workspace_file",
    }:
        selected_project = _uuid(getattr(context, "project_id", None)) if getattr(context, "strict_project_scope", False) else None
        project_args = {
            key: value for key, value in args.items()
            if key not in _PROJECT_ARGUMENTS
            or (selected_project is not None and _uuid(value) is not None)
        }
    project_id = _canonical_project_from_turn(context, project_args, None, user_named=user_named_projects)
    workspace_root = None
    run_scope = None
    try:
        from ..security.agent_run_scope import get_current_run_scope
        run_scope = get_current_run_scope()
    except Exception:
        pass
    if run_scope is not None and _is_filesystem_mutation(tool_definition):
        _validate_scope_paths(tool_definition, args, run_scope)
        workspace_root = Path(run_scope.canonical_root)
        selected = _resource_key_for_workspace_root(workspace_root)
    elif project_id is not None:
        selected = f"project:{project_id}"
    else:
        return None
    if selected.startswith("project:"):
        return CanonicalMutationResource(selected, "project", project_id=selected.split(":", 1)[1])
    return CanonicalMutationResource(selected, "workspace", workspace_root=workspace_root)


def sync_lease_context_active() -> bool:
    """Whether a sync ``ToolDefinition`` is executing on the lease loop."""

    return bool(_sync_lease_context.get())


@asynccontextmanager
async def mutation_resource_lease(
    tool_definition: Any,
    arguments: Mapping[str, Any] | None = None,
    *,
    context: Any | None = None,
) -> AsyncIterator[CanonicalMutationResource | None]:
    """Validate the target for one concrete tool invocation."""

    turn = context or _current_turn()
    try:
        named = await _user_named_projects(tool_definition, arguments, turn)
        resource = canonical_resource_for_tool(
            tool_definition, arguments, context=context, user_named_projects=named
        )
    except ToolMutationResourceDenied as exc:
        logger.warning(
            "Tool mutation resource denied: tool=%s resource=%s target=%s code=%s reason=%s turn_project=%s",
            _tool_name(tool_definition),
            exc.resource or "-",
            exc.target or "-",
            exc.safe_code,
            exc,
            _uuid(getattr(turn, "project_id", None)) or "-",
        )
        raise
    yield resource


async def _user_named_projects(
    tool_definition: Any, arguments: Mapping[str, Any] | None, context: Any
) -> dict[str, str]:
    """Project arguments the user named in their own Project-less chat, as ``{casefolded argument: id}``.

    Uses the one shared judgement, ``task_rule_intent.user_named_project_id`` (also used by the Agent authority
    guard), so the two guards can never disagree about which Project the user named.
    """

    if context is None or not arguments:
        return {}
    values = [arguments[key] for key in _PROJECT_ARGUMENTS if arguments.get(key) not in (None, "")]
    user_id = _uuid(getattr(context, "user_id", None))
    if not values or user_id is None or not _is_workspace_mutation(tool_definition, arguments):
        return {}
    from .agent_authority_guard import _direct_human_turn
    from .task_rule_intent import user_named_project_id

    if _direct_human_turn(context):
        values = [value for value in values if _uuid(value) != _uuid(getattr(context, "project_id", None)) or _uuid(value) is None]
        if not values:
            return {}
        from ..agents.project_management.common import _resolve_project
        from ..memory.database import get_database_manager
        from .agent_run_service import get_current_agent_run_id
        from .task_rule_intent import user_named_project
        from .turn_task_visibility import project_seen_in_turn

        raw_session = get_database_manager().get_session()
        db = await raw_session if inspect.isawaitable(raw_session) else raw_session
        try:
            named = {}
            for value in values:
                try:
                    project = await _resolve_project(db, str(value), user_id=UUID(user_id), permission="write")
                    if project and (project_seen_in_turn(project.id, turn=context) or await user_named_project(
                        db, turn=context, agent_run_id=get_current_agent_run_id(), project=project, refs=[str(value)]
                    )):
                        named[_id(value)] = str(project.id)
                except (ValueError, PermissionError):
                    continue
            return named
        finally:
            await db.close()
    if _uuid(getattr(context, "project_id", None)) is not None:
        return {}

    named: dict[str, str] = {}
    for value in values:
        try:
            project_id = await user_named_project_id(context, UUID(user_id), str(value).strip())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("User-named Project check failed", exc_info=True)
            continue
        if project_id:
            named[_id(value)] = project_id
    return named


async def execute_with_mutation_resource_lease(
    tool_definition: Any,
    arguments: Mapping[str, Any],
    invoke: Callable[[], Any],
    *,
    context: Any | None = None,
) -> Any:
    """Async common entry used by ``ToolDefinition.execute_async``."""

    async with mutation_resource_lease(tool_definition, arguments, context=context):
        return await _maybe_await(invoke())


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _run_async_in_sync_context(coroutine: Any) -> Any:
    """Drive one lease-aware coroutine while retaining ContextVars."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    captured = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(captured.run, asyncio.run, coroutine).result()


def execute_with_mutation_resource_lease_sync(
    tool_definition: Any,
    arguments: Mapping[str, Any],
    invoke: Callable[[], Any],
    *,
    context: Any | None = None,
) -> Any:
    """Sync common entry used by ``ToolDefinition.execute``.

    The callable and any awaitable it returns run inside the lease.  When a
    synchronous caller is already on an event loop, the established copied
    ContextVar bridge is reused so turn identity and cancellation state do not
    disappear in the worker thread.
    """

    async def _run() -> Any:
        marker = _sync_lease_context.set(True)
        try:
            async with mutation_resource_lease(tool_definition, arguments, context=context):
                return await _maybe_await(invoke())
        finally:
            _sync_lease_context.reset(marker)

    return _run_async_in_sync_context(_run())


# Compatibility aliases used by callers/tests that describe this as a guard.
def canonical_resource_key_for_tool(
    tool_definition: Any,
    arguments: Mapping[str, Any] | None = None,
    *,
    context: Any | None = None,
) -> str | None:
    resource = canonical_resource_for_tool(tool_definition, arguments, context=context)
    return resource.key if resource is not None else None


resolve_canonical_resource = canonical_resource_for_tool
resource_key_for_tool = canonical_resource_key_for_tool
tool_mutation_resource_lease = mutation_resource_lease
per_tool_resource_lease = mutation_resource_lease
acquire_tool_mutation_lease = mutation_resource_lease
run_with_mutation_resource_lease = execute_with_mutation_resource_lease
run_with_mutation_resource_lease_sync = execute_with_mutation_resource_lease_sync


__all__ = [
    "CanonicalMutationResource",
    "ToolMutationResourceBusy",
    "ToolMutationResourceDenied",
    "acquire_tool_mutation_lease",
    "canonical_resource_key_for_tool",
    "canonical_resource_for_tool",
    "execute_with_mutation_resource_lease",
    "execute_with_mutation_resource_lease_sync",
    "is_workspace_mutation",
    "mutation_resource_lease",
    "per_tool_resource_lease",
    "resolve_canonical_resource",
    "run_with_mutation_resource_lease",
    "run_with_mutation_resource_lease_sync",
    "resource_key_for_tool",
    "sync_lease_context_active",
    "tool_mutation_resource_lease",
]
