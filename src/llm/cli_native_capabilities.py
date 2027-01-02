"""Native-first capability classification for CLI coding-agent backends.

Claude Code / Codex CLI already own repository coding primitives (file search,
read, edit and shell) inside their working directory.  AoiTalk must not show a
second, equivalent copy of those primitives to the same model, but it must keep
its high-level bridges for data the CLI cannot reach by itself (Docs,
Projects/Tasks, Calendar, Record Tables, BM25 with AoiTalk authorization,
managed workspace tree/placement, Media/Story/App tools, ...).

The generic AoiTalk file tools are only *equivalent* to the provider-native
ones when both act on the same root.  That is the case while a trusted
``AgentRunScope`` is bound: the CLI runs with ``cwd`` = scope root (inside
WSL+bwrap when available) and the AoiTalk tools resolve paths through the same
scope.  Outside a repository scope the AoiTalk tools address the user's
managed workspace with AoiTalk ACL/conversion semantics, so they remain a
high-level bridge and are not removed.
"""

from __future__ import annotations

import logging
import inspect
import os
import platform
import sys
import uuid
from contextvars import ContextVar
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.runtime_paths import HOME_ROOT
from ..tools.registry import ToolRegistry
from ..features import Features

logger = logging.getLogger(__name__)


class _NativeControlBranch(Enum):
    WORKSPACE_BINDING_MISSING = "workspace_binding_missing"
    NATIVE_NOT_ALLOWED = "native_not_allowed"
    RUN_SCOPE_MISSING = "run_scope_missing"
    NATIVE_AUTHORITY_DENIED = "native_authority_denied"
    PHASE_PROOF_UNAVAILABLE = "phase_proof_unavailable"
    PHASE_BACKEND_MISMATCH = "phase_backend_mismatch"
    PHASE_ARGS_UNAVAILABLE = "phase_args_unavailable"
    PHASE_CONTROLS_MISMATCH = "phase_controls_mismatch"
    STRICT_MCP_UNSUPPORTED = "strict_mcp_unsupported"
    DIALOGUE_BINDING_MISSING = "dialogue_binding_missing"
    DIALOGUE_BINDING_MISMATCH = "dialogue_binding_mismatch"
    DIALOGUE_WORKSPACE_MISSING = "dialogue_workspace_missing"
    DIALOGUE_WORKSPACE_INVALID = "dialogue_workspace_invalid"
    SCOPE_PROOF_MISSING = "scope_proof_missing"
    SCOPE_PROOF_LEASE_REJECTED = "scope_proof_lease_rejected"
    SCOPE_PROOF_LEASE_EXPIRED = "scope_proof_lease_expired"
    SCOPE_PROOF_LEASE_INCOMPLETE = "scope_proof_lease_incomplete"
    SCOPE_PROOF_RUN_REJECTED = "scope_proof_run_rejected"
    NATIVE_AUTHORITY_ERROR = "native_authority_error"
    CODEX_ROOT_MARKER_MISSING = "codex_root_marker_missing"
    CODEX_DIALOGUE_POLICY_REJECTED = "codex_dialogue_policy_rejected"
    CODEX_SCOPE_PROOF_UNAVAILABLE = "codex_scope_proof_unavailable"
    MCP_DISABLE_UNAVAILABLE = "mcp_disable_unavailable"
    ALLOWLIST_BUILDER_MISSING = "allowlist_builder_missing"
    ALLOWLIST_ERROR = "allowlist_error"
    ALLOWLIST_UNAVAILABLE = "allowlist_unavailable"
    FORMAL_MCP_BUILDER_MISSING = "formal_mcp_builder_missing"
    FORMAL_MCP_ERROR = "formal_mcp_error"
    FORMAL_RUN_MISMATCH = "formal_run_mismatch"


class _NativeGuardStage(Enum):
    PREFLIGHT = "preflight"
    INITIAL_CONTROLS = "initial_controls"
    STRICT_CONTROLS = "strict_controls"


_native_guard_stage = ContextVar("native_guard_stage", default=_NativeGuardStage.PREFLIGHT)


@contextmanager
def _native_guard_stage_scope(stage: _NativeGuardStage):
    token = _native_guard_stage.set(stage)
    try:
        yield
    finally:
        _native_guard_stage.reset(token)


def _native_guard_run_id() -> str:
    try:
        from ..services.agent_run_service import get_current_agent_run_id
        value = get_current_agent_run_id()
        if type(value) is str and len(value) == 36 and str(uuid.UUID(value)) == value:
            return value
    except Exception:
        pass
    return "unavailable"


def _log_native_control_branch(reason: _NativeControlBranch) -> None:
    if type(reason) is _NativeControlBranch:
        run_id = _native_guard_run_id()
        stage = _native_guard_stage.get().value
        logger.warning("CLI native control branch: %s run_id=%s stage=%s", reason.value, run_id, stage,
                       extra={"native_guard_run_id": run_id, "native_guard_stage": stage})

NATIVE_READ = "read"
NATIVE_EDIT = "edit"
NATIVE_SHELL = "shell"

# Generic repository primitives, grouped by the native capability that makes
# them redundant.  Managed-workspace / Docs placement / user-file tools and
# ``bm25_search`` are intentionally absent: they carry AoiTalk authorization.
# ``get_repo_map`` is an AoiTalk analysis (not a native primitive) and stays a
# bridge, matching the Agent CLI capability mapping.
CLI_NATIVE_READ_TOOL_NAMES: frozenset[str] = frozenset(
    {"read_file", "list_directory", "search_files"}
)
CLI_NATIVE_EDIT_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "create_file",
        "delete_file",
        "append_to_file",
        "edit_file",
        "insert_to_file",
        "undo_edit",
    }
)
CLI_NATIVE_SHELL_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "execute_command",
        "read_command_output",
        "write_command_input",
        "stop_command",
        "list_commands",
    }
)
CLI_NATIVE_REPOSITORY_TOOL_NAMES: frozenset[str] = (
    CLI_NATIVE_READ_TOOL_NAMES | CLI_NATIVE_EDIT_TOOL_NAMES | CLI_NATIVE_SHELL_TOOL_NAMES
)
_TOOLS_BY_CAPABILITY: dict[str, frozenset[str]] = {
    NATIVE_READ: CLI_NATIVE_READ_TOOL_NAMES,
    NATIVE_EDIT: CLI_NATIVE_EDIT_TOOL_NAMES,
    NATIVE_SHELL: CLI_NATIVE_SHELL_TOOL_NAMES,
}

# Bundled AoiTalk MCP servers (``python -m src.mcp_server_entry <key>``) whose
# whole surface is generic filesystem/shell.  Only these are skipped for a CLI
# with native repository tools; every other bundled server and every
# user-added external MCP server is passed through unchanged.
BUNDLED_MCP_NATIVE_DUPLICATE_SERVER_KEYS: frozenset[str] = frozenset({"os_operations"})
_BUNDLED_MCP_ENTRY_MODULE = "src.mcp_server_entry"

# Only these server identities are eligible for a native Agent turn.  The
# server configuration must additionally opt into the formal work-context
# contract below; a display name alone never grants MCP access.
FORMAL_AGENT_MCP_SERVER_KEYS: frozenset[str] = frozenset(
    {"agent_activity"}
)
_FORMAL_AGENT_ENTRY_MODULE = "src.mcp_server_entry"
_FORMAL_AGENT_SERVER_SETTING_KEYS = frozenset(
    {
        "command",
        "args",
        "env",
        "formal_agent_work_context",
        "agent_work_context",
    }
)
_FORMAL_AGENT_ENV_SHADOW_KEYS = frozenset(
    {
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONEXECUTABLE",
        "AOITALK_PYTHON",
    }
)


def backend_has_native_repository_tools(backend: Any) -> bool:
    return bool(getattr(backend, "native_repository_tools", False))


def _current_run_scope() -> Any | None:
    try:
        from ..security.agent_run_scope import get_current_run_scope

        return get_current_run_scope()
    except Exception:
        return None


def _agent_execution_active(client: Any | None = None) -> bool:
    """Return whether this invocation belongs to a pinned Chat Agent turn."""

    try:
        from ..services.turn_context import get_turn_context

        context = get_turn_context()
        return bool(
            getattr(context, "agent_execution_binding", None) is not None
            or getattr(client, "_agent_native_scope_required", False)
        )
    except Exception:
        # An ephemeral Agent client is an authoritative marker even when a
        # worker thread lost TurnContext propagation. Legacy clients have no
        # marker and retain their ordinary path.
        return bool(getattr(client, "_agent_native_scope_required", False))


def _agent_run_policy(client: Any | None) -> tuple[bool, bool, bool] | None:
    """Project the active run scope to CLI native capabilities."""
    if client is None or not bool(getattr(client, "_agent_native_scope_required", False)):
        return None
    scope = _current_run_scope()
    if scope is None:
        return (False, False, False)
    access = scope.workspace_access_level
    return (True, access != "write", access != "none")


def _formal_agent_work_context(client: Any | None) -> dict[str, str] | None:
    """Carry the current Chat Run identity to the first-party MCP server."""
    try:
        from ..services.agent_run_service import get_current_agent_run_id
        from ..services.turn_context import get_turn_context
        turn = get_turn_context()
        values = {
            "run_id": str(get_current_agent_run_id() or "").strip(),
            "session_id": str(turn.session_id or "").strip(),
            "agent_id": str(turn.agent_id or "").strip(),
            "agent_revision_id": str(turn.agent_revision_id or "").strip(),
        }
    except Exception:
        return None
    binding = getattr(client, "_agent_execution_binding", None)
    return values if binding is not None and all(values.values()) else None


def _agent_tool_free_invocation_controls(
    backend: Any,
) -> dict | None:
    """Return a provider-attested text-only invocation, or refuse to start."""

    tool_free_args = getattr(backend, "tool_free_args", None)
    try:
        supports_disable = "disable_native_tools" in inspect.signature(
            backend.execute_prompt
        ).parameters
    except (AttributeError, TypeError, ValueError):
        supports_disable = False
    provider_attested = getattr(backend, "supports_tool_free_capability_gates", None) is True
    if supports_disable and provider_attested:
        return {
            "disable_native_tools": True,
            # Caller-supplied args can contain a native MCP/configuration
            # override.  Tool-free mode owns the complete argument surface.
            "extra_args": [],
        }
    if tool_free_args is not None and provider_attested:
        return {
            "extra_args": list(tool_free_args),
        }
    return None


def _backend_supports_isolated_chat_lane(backend: Any) -> bool:
    """Return whether ``backend`` provides an isolated chat lane via ``disable_native_tools``."""

    if getattr(backend, "supports_isolated_chat_lane", None) is not True:
        return False
    try:
        return "disable_native_tools" in inspect.signature(
            backend.execute_prompt
        ).parameters
    except (AttributeError, TypeError, ValueError):
        return False


def _agent_native_mcp_disable_args(
    backend: Any,
    *,
    allowed_mcp_servers: Iterable[str] = (),
) -> list[str] | None:
    """Return a provider gate that blocks every native MCP schema.

    A configured AoiTalk MCP list is not the complete provider MCP surface:
    resumed/native sessions may also see host-level servers.  Agent turns
    therefore require a provider-wide MCP deny rule before native execution.
    """

    allowed = {str(item).strip() for item in allowed_mcp_servers if str(item).strip()}
    if allowed:
        # Claude's strict ``--tools`` allowlist below is the provider-wide
        # boundary for the approved formal servers.  Adding ``mcp__*`` here
        # would deny those same tools. Providers without this explicit
        # allowlist contract are rejected by the caller.
        if not bool(getattr(backend, "supports_formal_agent_mcp", False)):
            return None
        return []
    gate = getattr(backend, "native_feature_gate_args", None)
    if not callable(gate):
        return None
    try:
        args = gate({"mcp"})
    except Exception:
        logger.error("native MCP gate resolution failed", exc_info=True)
        return None
    if args is None:
        return None
    return [str(item) for item in args]


def _remove_mcp_wildcard_deny(
    args: Iterable[Any],
    *,
    allowed_mcp_servers: Iterable[str] = (),
) -> list[str]:
    """Drop only MCP denies for formal servers already allowlisted.

    The ordinary feature gate runs before the request-scoped Agent context is
    available and can therefore emit a server-specific deny. Remove only the
    exact formal server patterns proven by the current receiver context;
    every other MCP/root deny remains in place.
    """

    values = [str(item) for item in (args or ())]
    if not values:
        return []
    removable = {"mcp__*"}
    removable.update(
        f"mcp__{str(name).strip()}__*"
        for name in allowed_mcp_servers
        if str(name).strip()
    )
    result: list[str] = []
    index = 0
    while index < len(values):
        value = values[index]
        if value != "--disallowedTools":
            result.append(value)
            index += 1
            continue
        result.append(value)
        index += 1
        while index < len(values) and not values[index].startswith("--"):
            if values[index] not in removable:
                result.append(values[index])
            index += 1
    return result


def native_repository_capabilities(backend: Any) -> frozenset[str]:
    """Return the native capabilities that duplicate AoiTalk tools right now.

    Empty unless the backend declares native repository tools and a trusted
    repository scope is bound (the only case where both act on one root).
    """

    if not backend_has_native_repository_tools(backend):
        return frozenset()
    scope = _current_run_scope()
    if scope is None:
        return frozenset()
    resolver = getattr(backend, "native_repository_capabilities_for_scope", None)
    if not callable(resolver):
        capabilities = frozenset({NATIVE_READ})
        return (
            capabilities & frozenset({NATIVE_READ})
            if bool(getattr(backend, "_agent_task_native_read_only", False))
            else capabilities
        )
    try:
        capabilities = resolver(scope)
    except Exception:
        logger.debug("native repository capability resolution failed", exc_info=True)
        return frozenset()
    capabilities = frozenset(
        str(item) for item in (capabilities or ()) if str(item) in _TOOLS_BY_CAPABILITY
    )
    # Generic Agent Chat may use provider-native read/edit/shell tools when
    # its issued scope and authority allow them. Agent Tasks deliberately use
    # a narrower provider-native lane: writes and commands must go through
    # the managed AoiTalk ToolRegistry, where edit_scope and command policy
    # are enforced. The marker is task-local and attached to the backend only
    # for the lifetime of one task client.
    if bool(getattr(backend, "_agent_task_native_read_only", False)):
        capabilities &= frozenset({NATIVE_READ})
    return capabilities


def cli_native_duplicate_tool_names(backend: Any) -> frozenset[str]:
    names: set[str] = set()
    for capability in native_repository_capabilities(backend):
        names |= _TOOLS_BY_CAPABILITY[capability]
    return frozenset(names)


def registry_without_names(registry: ToolRegistry, names: Iterable[str]) -> ToolRegistry:
    hidden = frozenset(names)
    if not hidden:
        return registry
    view = ToolRegistry()
    for tool in registry.get_all():
        if tool.name not in hidden:
            view.register(tool)
    return view


def bundled_aoitalk_mcp_server_key(server_config: Any) -> str | None:
    """Identify a bundled AoiTalk MCP server by its launch command, not name."""

    if not isinstance(server_config, Mapping):
        return None
    candidates: list[Any] = [server_config]
    for platform_key in ("windows", "linux"):
        value = server_config.get(platform_key)
        if isinstance(value, Mapping):
            candidates.append(value)
    for candidate in candidates:
        args = candidate.get("args")
        if not isinstance(args, (list, tuple)):
            continue
        values = [str(item).strip() for item in args]
        if _BUNDLED_MCP_ENTRY_MODULE not in values:
            continue
        index = values.index(_BUNDLED_MCP_ENTRY_MODULE)
        if index + 1 < len(values):
            return values[index + 1]
    return None


def mcp_servers_for_cli_backend(
    mcp_servers: Mapping[str, Any] | None,
    backend: Any,
) -> tuple[dict[str, Any], list[str]]:
    """Drop bundled filesystem/shell MCP servers for native-tool CLIs.

    This filter is intentionally independent of ``AgentRunScope``.  The
    bundled ``os_operations`` MCP process is a generic filesystem/shell
    server without AoiTalk's managed-workspace ACL/conversion boundary, so it
    must not be handed to a native CLI even on an unscoped chat.  Unscoped
    chats keep the AoiTalk registry's managed-workspace bridge; this function
    only controls MCP servers passed into the provider process.  A bundled
    server is removed only when its launch command proves it is AoiTalk's own
    server; an external server with the same display key is retained.

    Returns ``(kept_servers, skipped_names)``.  External servers are never
    removed, even if their name happens to match a bundled key.
    """

    servers = dict(mcp_servers or {})
    if not servers or not backend_has_native_repository_tools(backend):
        return servers, []
    kept: dict[str, Any] = {}
    skipped: list[str] = []
    for name, config in servers.items():
        if bundled_aoitalk_mcp_server_key(config) in BUNDLED_MCP_NATIVE_DUPLICATE_SERVER_KEYS:
            skipped.append(str(name))
            continue
        kept[name] = config
    return kept, skipped


def _formal_agent_platform_settings(settings: Mapping[str, Any]) -> dict[str, Any] | None:
    """Select one platform config without accepting wrapper/plugin fields."""

    if not isinstance(settings, Mapping):
        return None
    allowed_top = {
        "windows",
        "linux",
        "command",
        "args",
        "env",
        "formal_agent_work_context",
        "agent_work_context",
    }
    if any(str(key) not in allowed_top for key in settings):
        return None
    selected: dict[str, Any] = {
        key: value
        for key, value in settings.items()
        if key not in {"windows", "linux"}
    }
    platform_key = "windows" if platform.system() == "Windows" else "linux"
    platform_value = settings.get(platform_key)
    if not isinstance(platform_value, Mapping):
        return selected
    if any(str(key) not in _FORMAL_AGENT_SERVER_SETTING_KEYS for key in platform_value):
        return None
    selected.update(dict(platform_value))
    return selected


def _trusted_formal_agent_mcp_launch(
    name: Any,
    settings: Any,
) -> bool:
    """Accept only the canonical first-party Python module invocation.

    A marker or server display name is never sufficient. The actual command
    must be the repository/runtime Python launcher with exactly
    ``-m src.mcp_server_entry <canonical-key>`` and no shadowing Python env.
    """

    canonical_name = str(name or "")
    if canonical_name not in FORMAL_AGENT_MCP_SERVER_KEYS:
        return False
    selected = _formal_agent_platform_settings(settings)
    if selected is None:
        return False
    command = str(selected.get("command") or "").strip()
    args = selected.get("args")
    if not command or not isinstance(args, (list, tuple)):
        return False
    if [str(item) for item in args] != ["-m", _FORMAL_AGENT_ENTRY_MODULE, canonical_name]:
        return False
    env = selected.get("env")
    if env is not None:
        if not isinstance(env, Mapping):
            return False
        if any(str(key).upper() in _FORMAL_AGENT_ENV_SHADOW_KEYS for key in env):
            return False

    repo_root = HOME_ROOT
    trusted_python_paths = {
        os.path.normcase(os.path.normpath(str(Path(sys.executable).resolve()))),
        os.path.normcase(os.path.normpath(str(repo_root / "venv" / "Scripts" / "python.exe"))),
        os.path.normcase(os.path.normpath(str(repo_root / "venv" / "bin" / "python"))),
    }
    if os.path.isabs(command):
        try:
            command_key = os.path.normcase(os.path.normpath(str(Path(command).resolve())))
        except (OSError, RuntimeError, ValueError):
            return False
        return command_key in trusted_python_paths
    relative_command = os.path.normcase(os.path.normpath(command.replace("/", os.sep)))
    trusted_relative = {
        os.path.normcase(os.path.normpath(os.path.join("venv", "Scripts", "python.exe"))),
        os.path.normcase(os.path.normpath(os.path.join("venv", "bin", "python"))),
    }
    return relative_command in trusted_relative


def _formal_agent_mcp_server(
    name: Any,
    settings: Any,
    *,
    context: Mapping[str, str] | None,
) -> bool:
    """Check one configured server's formal AgentWorkContext declaration."""

    key = str(name or "").strip().casefold()
    if key not in FORMAL_AGENT_MCP_SERVER_KEYS or context is None:
        return False
    if not _trusted_formal_agent_mcp_launch(name, settings):
        return False
    # The declaration is retained as descriptive metadata only. The receiver
    # performs the actual durable lease/revision/authority checks per call.
    return True


def formal_agent_mcp_servers_for_cli_backend(
    mcp_servers: Mapping[str, Any] | None,
    backend: Any,
    *,
    client: Any | None = None,
) -> dict[str, Any]:
    """Return only formal Agent MCP servers for an exact Claude Agent turn."""

    if not _agent_execution_active(client):
        return {}
    if not bool(getattr(backend, "supports_formal_agent_mcp", False)):
        return {}
    context = _formal_agent_work_context(client)
    if context is None:
        return {}
    configured = dict(mcp_servers or {})
    result: dict[str, Any] = {}
    for name, settings in configured.items():
        if not _formal_agent_mcp_server(name, settings, context=context):
            continue
        if not isinstance(settings, Mapping):
            continue
        copied = dict(settings)
        copied.pop("_aoitalk_root_mcp_startup_required", None)
        copied["_aoitalk_formal_agent_context"] = dict(context)
        result[str(name)] = copied
    return result


def current_cli_mcp_servers(
    config: Any,
    backend: Any,
    fallback_servers=None,
    *,
    include_native_duplicates=False,
    client: Any | None = None,
) -> dict:
    """Project current shared gates onto configuration-owned MCP metadata."""
    from .tool_policy import _policy_config_get, _runtime_capability_for_tool

    formal_agent_context = bool(
        client is not None
        and bool(getattr(backend, "supports_formal_agent_mcp", False))
        and _formal_agent_work_context(client) is not None
    )
    if Features.is_enterprise() or (
        _runtime_capability_for_tool("call_mcp_tool", config=config) is not None
        and not formal_agent_context
    ):
        return {}
    configured = _policy_config_get(config, "mcp.servers", None)
    servers = configured if isinstance(configured, dict) else fallback_servers or {}
    if not isinstance(servers, dict):
        return {}
    if not include_native_duplicates:
        servers, _skipped = mcp_servers_for_cli_backend(servers, backend)
    if _agent_execution_active(client):
        servers = formal_agent_mcp_servers_for_cli_backend(
            servers,
            backend,
            client=client,
        )
    required = {
        "web_search": ("web_search",),
        # edition:personal begin sns
        "x_search": ("grok_x_search",),
        # edition:personal end sns
        "media": ("media_assistant",), "os_operations": ("read_file",),
        "memory_knowledge": ("memory_search", "knowledge_search"),
    }
    platform_key = "windows" if platform.system() == "Windows" else "linux"

    def available(name, settings):
        if not isinstance(settings, dict):
            return False
        if formal_agent_context and str(name) in FORMAL_AGENT_MCP_SERVER_KEYS:
            # Agent authority is checked by the first-party
            # receiver on every call; ordinary mcp_enabled=false does not
            # suppress this server-owned bridge.
            return True
        # Match MCPPlugin: platform settings override shared metadata. The
        # gate reads explicit markers, never an external name or command.
        metadata = dict(settings)
        actual = settings.get(platform_key)
        if isinstance(actual, dict):
            metadata.update(actual)
        return _runtime_capability_for_tool(
            f"mcp_{name}_server", config=config,
            tool_definition={"owner": f"mcp:{name}", "availability": metadata},
        ) is None

    return {
        name: settings for name, settings in servers.items()
        if available(name, settings)
        and all(_runtime_capability_for_tool(tool, config=config) is None
                for tool in required.get(bundled_aoitalk_mcp_server_key(settings), ()))
    }


def _ordinary_chat_mcp_integration_off(config: Any) -> bool:
    """MCP OFF in Personal chat controls AoiTalk's server injection only.

    Provider-owned MCP settings remain the owner's responsibility. Enterprise
    and issued Agent scopes retain the provider-wide exclusion contract.
    This exception never applies to a global/runtime tool prohibition.
    """
    from .tool_policy import (
        _policy_config_bool,
        _policy_config_get,
        _runtime_capability_for_tool,
        get_current_agent_tool_scope,
        get_current_agent_workspace_scope,
    )

    return bool(
        not Features.is_enterprise()
        and not _agent_execution_active()
        and _current_run_scope() is None
        and get_current_agent_tool_scope() is None
        and get_current_agent_workspace_scope() is None
        and not _policy_config_bool(
            _policy_config_get(config, "mcp_enabled", True), default=True,
        )
        and _runtime_capability_for_tool("calculate", config=config) is None
    )


def disabled_cli_native_features(config: Any) -> frozenset[str]:
    from .tool_policy import _runtime_capability_for_tool

    return frozenset(
        feature for feature, tool in (("filesystem", "read_file"), ("search", "web_search"), ("mcp", "call_mcp_tool"))
        if _runtime_capability_for_tool(tool, config=config) is not None
        and not (feature == "mcp" and _ordinary_chat_mcp_integration_off(config))
    ) | (frozenset({"mcp"}) if Features.is_enterprise() else frozenset())


def native_cli_feature_gate_args(
    backend: Any,
    config: Any,
    disabled_features=None,
    fallback_servers=None,
    *,
    client: Any | None = None,
):
    from .tool_policy import _policy_config_get

    disabled = disabled_cli_native_features(config) if disabled_features is None else disabled_features
    gate = getattr(backend, "native_feature_gate_args", None)
    args = gate(disabled) if disabled and callable(gate) else ([] if not disabled else None)
    if args is None:
        return None
    configured = _policy_config_get(config, "mcp.servers", None)
    if (
        "mcp" not in disabled
        and isinstance(configured, dict)
        and not _ordinary_chat_mcp_integration_off(config)
    ):
        # Native duplicate suppression is a routing choice, not a disabled
        # capability. It must not cause an otherwise-enabled CLI to refuse.
        blocked = set(configured) - set(current_cli_mcp_servers(
            config, backend, fallback_servers, include_native_duplicates=True,
        ))
        if blocked:
            mcp_gate = getattr(backend, "native_mcp_gate_args", None)
            mcp_args = mcp_gate(blocked) if callable(mcp_gate) else None
            if mcp_args is None:
                return None
            # A repeated variadic option can replace earlier deny rules.
            if args and mcp_args and args[0] == mcp_args[0] == "--disallowedTools":
                args = ["--disallowedTools", *sorted(set(args[1:]) | set(mcp_args[1:]))]
            else:
                args = [*args, *mcp_args]
    return args


def native_cli_invocation_controls(
    backend: Any,
    config: Any,
    native_args,
    extra_args=None,
    *,
    client: Any | None = None,
) -> dict | None:
    """Return enforced controls, or refuse a backend with no safe fallback."""
    from .tool_policy import _runtime_capability_for_tool

    def tool_free(reason: str, *, allow_isolated_chat_lane: bool = False) -> dict | None:
        controls = _agent_tool_free_invocation_controls(backend)
        if (
            controls is None
            and allow_isolated_chat_lane
            and _backend_supports_isolated_chat_lane(backend)
        ):
            return {"disable_native_tools": True, "extra_args": []}
        if controls is None:
            logger.info("native controls unavailable: reason=%s backend=%s", reason, type(backend).__name__)
        return controls

    if _agent_execution_active(client):
        # A Chat Run can expose its first-party activity MCP without owning a
        # Job workspace or a WorkItem lease.  No native repository tools are
        # added when the turn has no workspace scope.
        if _formal_agent_work_context(client) and _current_run_scope() is None:
            servers = current_cli_mcp_servers(
                config, backend, getattr(client, "_mcp_servers", {}),
                include_native_duplicates=True, client=client,
            )
            builder = getattr(backend, "get_mcp_args", None)
            allowlist = getattr(backend, "native_agent_tool_allowlist_args", None)
            if servers and callable(builder) and callable(allowlist):
                mcp_args = builder(servers)
                allowed_args = allowlist(frozenset(), tuple(sorted(servers)))
                if mcp_args and allowed_args is not None:
                    return {"extra_args": [
                        *_remove_mcp_wildcard_deny(native_args or (), allowed_mcp_servers=servers),
                        *mcp_args, *allowed_args,
                    ]}
        dialogue_policy = _agent_run_policy(client)
        if dialogue_policy is not None:
            workspace_bound, readonly, native_allowed = dialogue_policy
            if not workspace_bound:
                _log_native_control_branch(_NativeControlBranch.WORKSPACE_BINDING_MISSING)
                # A real ephemeral Agent client must have an active session
                # workspace before any provider process starts.  The
                # provider may still use its attested tool-free lane or
                # isolated chat lane, but it must never receive a native
                # allowlist without that proof.
                return tool_free("workspace_binding_missing", allow_isolated_chat_lane=True)
            if not native_allowed:
                _log_native_control_branch(_NativeControlBranch.NATIVE_NOT_ALLOWED)
                # Framework-tool turns use the common AoiTalk JSON loop.  Do
                # not allow the provider's ambient filesystem/shell/MCP
                # surface even when an AgentRunScope happens to be present.
                return tool_free("native_not_allowed", allow_isolated_chat_lane=True)
        # A Chat Agent must never enter a provider process with its native
        # filesystem/shell/apply-patch surface merely because the human is
        # allowed to use that project.  Without an already-issued finite
        # AgentRunScope, keep the conversation lane available via an attested
        # tool-free lane or isolated chat lane.
        scope = _current_run_scope()
        if scope is None:
            _log_native_control_branch(_NativeControlBranch.RUN_SCOPE_MISSING)
            return tool_free("run_scope_missing", allow_isolated_chat_lane=True)

        # An issued repository scope is still subject to the current Agent
        # authority.  Native read/edit/shell calls bypass RegistryToolRouter,
        # so map the finite capability set back through the same per-call
        # AgentAuthorityResolver intersection before starting the provider.
        native_capabilities = native_repository_capabilities(backend)
        if getattr(client, "_consulting_chat", False):
            # The ordinary chat works directly: native read/edit/shell match
            # the MCP catalog (create/edit/delete_file, execute_command).
            # The capability-ceiling intersection below still applies.
            if getattr(backend, "supports_tool_free_capability_gates", None) is False:
                return tool_free("consulting_tool_free_unsupported", allow_isolated_chat_lane=True)
            native_capabilities &= frozenset({NATIVE_READ, NATIVE_EDIT, NATIVE_SHELL})
        if dialogue_policy is not None and readonly:
            # A readonly Dialogue may use provider-native read only when the
            # issued scope and provider attest that capability.  Edits/shell
            # remain disabled at this boundary.
            native_capabilities &= frozenset({NATIVE_READ})
        proof = getattr(client, "_agent_native_scope_proof", None)
        if proof is not None and getattr(proof, "work_item_id", None) == "":
            # A Chat turn has no WorkItem. Its pinned binding is the source
            # of both capability and tool exposure for native tools too.
            from .tool_policy import agent_revision_tool_id_permits

            binding = getattr(client, "_agent_execution_binding", None)
            ceiling = frozenset(getattr(binding, "capability_ceiling", ()) or ())
            tool_ids = getattr(client, "_agent_tool_ids", None)
            required = {
                NATIVE_READ: "workspace_read",
                NATIVE_EDIT: "workspace_write",
                NATIVE_SHELL: "command_execute",
            }
            advertised_capabilities = native_capabilities
            native_capabilities = frozenset(
                capability for capability in native_capabilities
                if required[capability] in ceiling
                and all(
                    agent_revision_tool_id_permits(name, tool_ids=tool_ids) is not False
                    for name in _TOOLS_BY_CAPABILITY[capability]
                )
            )
            if (
                native_capabilities != advertised_capabilities
                and getattr(backend, "supports_tool_free_capability_gates", None) is False
            ):
                return tool_free("capability_ceiling_unsupported", allow_isolated_chat_lane=True)
        elif native_capabilities:
            try:
                from ..services.agent_authority_guard import (
                    guard_agent_native_capabilities_sync,
                )

                decision = guard_agent_native_capabilities_sync(
                    {
                        {
                            NATIVE_READ: "workspace_read",
                            NATIVE_EDIT: "workspace_write",
                            NATIVE_SHELL: "command_execute",
                        }[capability]
                        for capability in native_capabilities
                    },
                    config=config,
                )
            except Exception:
                _log_native_control_branch(_NativeControlBranch.NATIVE_AUTHORITY_ERROR)
                decision = None
            if decision is None or not decision.allowed:
                _log_native_control_branch(_NativeControlBranch.NATIVE_AUTHORITY_DENIED)
                return tool_free("native_authority_denied", allow_isolated_chat_lane=True)

        # MCP is a provider-owned side effect surface.  The configured
        # AoiTalk server list is not an exhaustive host/native-session list,
        # so a finite Agent scope cannot permit it unless the provider can
        # attest a provider-wide deny rule for this invocation.
        formal_mcp_servers: dict[str, Any] = {}
        if dialogue_policy is not None:
            formal_mcp_servers = current_cli_mcp_servers(
                config,
                backend,
                getattr(client, "_mcp_servers", {}),
                include_native_duplicates=True,
                client=client,
            )
        mcp_disable_args = _agent_native_mcp_disable_args(
            backend,
            allowed_mcp_servers=formal_mcp_servers,
        )
        if mcp_disable_args is None:
            _log_native_control_branch(_NativeControlBranch.MCP_DISABLE_UNAVAILABLE)
            return tool_free("mcp_disable_unavailable", allow_isolated_chat_lane=True)
        allowlist_builder = getattr(backend, "native_agent_tool_allowlist_args", None)
        if not callable(allowlist_builder):
            _log_native_control_branch(_NativeControlBranch.ALLOWLIST_BUILDER_MISSING)
            return tool_free("allowlist_builder_missing", allow_isolated_chat_lane=True)
        try:
            try:
                allowlist_args = allowlist_builder(
                    native_capabilities,
                    tuple(sorted(formal_mcp_servers)),
                )
            except TypeError:
                # Compatibility for narrow third-party test doubles. The
                # production Claude backend implements the two-argument form.
                allowlist_args = allowlist_builder(native_capabilities)
        except Exception:
            _log_native_control_branch(_NativeControlBranch.ALLOWLIST_ERROR)
            return tool_free("allowlist_error", allow_isolated_chat_lane=True)
        if allowlist_args is None:
            _log_native_control_branch(_NativeControlBranch.ALLOWLIST_UNAVAILABLE)
            return tool_free("allowlist_unavailable", allow_isolated_chat_lane=True)
        formal_mcp_args: list[str] = []
        if formal_mcp_servers:
            mcp_builder = getattr(backend, "get_mcp_args", None)
            if not callable(mcp_builder):
                _log_native_control_branch(_NativeControlBranch.FORMAL_MCP_BUILDER_MISSING)
                return tool_free("formal_mcp_builder_missing", allow_isolated_chat_lane=True)
            try:
                formal_mcp_args = [
                    str(item) for item in (mcp_builder(formal_mcp_servers) or [])
                ]
            except Exception:
                _log_native_control_branch(_NativeControlBranch.FORMAL_MCP_ERROR)
                return tool_free("formal_mcp_error", allow_isolated_chat_lane=True)
        native_prefix = (
            _remove_mcp_wildcard_deny(
                native_args,
                allowed_mcp_servers=formal_mcp_servers,
            )
            if formal_mcp_servers
            else list(native_args or ())
        )
        return {
            "extra_args": [
                *native_prefix,
                *formal_mcp_args,
                *allowlist_args,
                *mcp_disable_args,
            ],
        }

    # AoiDots instantiates an ephemeral, explicitly tool-disabled target.
    # Some CLIs provide that boundary through their isolated chat process.
    from .tool_policy import _policy_config_get
    if (_policy_config_get(config, "runtime.aoidots_desk_text_only", False) is True
            and _policy_config_get(config, "runtime.target_enable_tools", None) is False):
        return tool_free("desk_text_only", allow_isolated_chat_lane=True)

    if _runtime_capability_for_tool("calculate", config=config) is not None or native_args is None:
        return tool_free("tool_free_unsupported")
    return {"extra_args": [*(extra_args or []), *native_args]} if native_args else {}


def native_cli_capability_gate_error(
    backend: Any,
    config: Any,
    *,
    client: Any | None = None,
) -> str:
    """Explain the rejected settings and a usable next step to the user."""
    from .tool_policy import _policy_config_get, _runtime_capability_for_tool

    name_getter = getattr(backend, "get_provider_name", None)
    provider = name_getter() if callable(name_getter) else type(backend).__name__
    if _agent_execution_active(client):
        return (
            f"{provider}のAgent実行を停止しました。"
            "現在のAgentRevisionに対応する有限のAgentRunScopeと、"
            "provider側で検証可能なnative tool/MCP制御が必要です。"
        )
    if _runtime_capability_for_tool("calculate", config=config) is not None:
        reasons = ["ツール全体OFF"]
    else:
        labels = {"filesystem": "Filesystem OFF", "search": "Search OFF", "mcp": "MCP全体OFF"}
        disabled = disabled_cli_native_features(config)
        reasons = [label for feature, label in labels.items() if feature in disabled]
        if "mcp" in disabled and Features.is_enterprise():
            reasons.append("EnterpriseのMCP制限")
        configured = _policy_config_get(config, "mcp.servers", None)
        if (
            "mcp" not in disabled
            and isinstance(configured, dict)
            and not _ordinary_chat_mcp_integration_off(config)
        ):
            blocked = set(configured) - set(current_cli_mcp_servers(config, backend, include_native_duplicates=True))
            if blocked:
                reasons.append("MCP server除外: " + ", ".join(sorted(blocked)))
    reason = "、".join(reasons) or "現在のツール制限"
    return (
        f"{provider}では無効設定（{reason}）に対応するツール除外を保証できないため、実行を停止しました。"
        "この設定を維持して続けるには、機能別のツール除外に対応するClaude Codeなどの別providerを選択してください。"
    )
