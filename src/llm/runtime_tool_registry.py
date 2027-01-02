"""Runtime tool registry helpers for LLM clients."""

from __future__ import annotations

import asyncio
import base64
import copy
import contextvars
import hashlib
import inspect
import json
import os
import re
import shlex
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Callable, Optional
from contextlib import ExitStack
from uuid import UUID

from .. import feature_modules
from ..services.project_context import (
    get_runtime_project_context,
    project_context_enabled_for_client,
    runtime_project_context_is_bound,
)
from ..services.agent_run_scope_service import (
    REQUIRE_RUN_SCOPE_KEY,
    RUN_SCOPE_CONTEXT_KEY,
    TRUSTED_PARENT_CONTEXT_KEY,
    TrustedParentRunContext,
    inject_trusted_parent_scope,
    resolve_trusted_parent_run_context,
)
from ..services.turn_context import get_turn_context
from ..features import Features
from ..persona_slot import current as persona
from ..skills.executor import invoke_skill
from ..tools.apps import build_app_tool_definitions
from ..tools.core import ToolDefinition, ToolParam, ensure_tool_definitions, tool as tool_decorator
from ..tools.registry import ToolRegistry
from ..services.agent_run_service import (
    AgentRunService,
    get_current_agent_run_id,
    reset_current_agent_run_id,
    set_current_agent_run_id,
)
from ..services.runtime_policy_utils import (
    ToolFailureCircuitBreaker,
    parse_structured_tool_failure,
    cancelled_tool_terminal_event,
    AgentContinuationState,
    set_current_continuation_state,
    tool_failure_family,
)
from .tool_packs import CHARACTER_TOOL_OWNER
from .tool_policy import (
    FILESYSTEM_MUTATION_TOOL_NAMES,
    FILESYSTEM_READ_TOOL_NAMES,
    PROJECT_MANAGEMENT_MUTATION_TOOL_NAMES,
    check_tool_call_allowed,
    format_blocked_tool_result,
    get_current_user_input,
    is_knowledge_search_enabled,
    is_memory_search_enabled,
    # edition:personal begin personal
    _PERSONAL_DEADLINE_DRAFT_AVAILABILITY_KEY,
    # edition:personal end personal
    _policy_config_bool,
)
# edition:personal begin media
from .specialist_delegate import MediaDelegationRunner
# edition:personal end media

from .generation_cancellation import (
    GenerationInterrupted,
    get_current_generation_cancellation,
    raise_if_generation_interrupted,
    set_current_generation_mutation_gate,
    GenerationMutationGate,
)


#: 担当のアシスタント経由では登録しない道具名。
_RETIRED_CHARACTER_BRIDGES: frozenset[str] = frozenset()
# edition:personal begin media
_RETIRED_CHARACTER_BRIDGES = frozenset({"spotify_assistant"})
# edition:personal end media


_DOCS_ROOT_DELEGATION_COMPLETED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "aoitalk_docs_root_delegation_completed", default=False
)
_ROOT_TOOL_FAILURE_BREAKERS: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "aoitalk_root_tool_failure_breakers", default={}
)


def _discard_child_run_budget_after_settlement(
    child_run_id: str | None,
    settlement_result: Any,
) -> bool:
    """Drop a child ledger only after its terminal status was persisted."""

    normalized_run_id = str(child_run_id or "").strip()
    if not normalized_run_id or settlement_result is None:
        return False
    from .agent_run_budget import discard_agent_run_budget

    discard_agent_run_budget(normalized_run_id)
    return True


def _budget_failure_tool_call(budget_failure: Mapping[str, Any]) -> dict[str, Any]:
    """Project a content-free Run budget failure as a synthetic tool receipt."""

    failure = dict(budget_failure)
    code = str(failure.get("code") or "run_budget_exceeded")
    kind = str(failure.get("kind") or "unknown")
    usage_unavailable = kind == "usage_unavailable"
    failure_field = "run_budget_failure" if usage_unavailable else "budget_exceeded"
    tool_name = (
        "run_budget_usage_unavailable"
        if usage_unavailable
        else "run_budget_exceeded"
    )
    receipt_id = (
        "run_budget_usage_unavailable_tokens"
        if usage_unavailable
        else f"run_budget_exceeded_{kind}"
    )
    return {
        "tool": tool_name,
        "arguments": {},
        "result": json.dumps(
            {
                "success": False,
                "error_code": code,
                failure_field: failure,
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        "successful": False,
        "error": code,
        "tool_call_id": receipt_id,
        "executed": False,
        "synthetic": True,
        failure_field: failure,
        "metadata": {
            "error_code": code,
            failure_field: failure,
            "executed": False,
            "synthetic": True,
        },
    }






class _BoundedManagedToolExecutionAdapter:
    """Route managed scripts through the bounded ``execute_command`` tool.

    ``ManagedToolService`` deliberately has no Enterprise host-subprocess
    fallback.  This adapter keeps execution on the same command/scope
    boundary used by ordinary tools and passes JSON input only as a base64
    stdin stream, never by interpolating raw JSON into shell text.
    """

    _MAX_INPUT_BYTES = 1_048_576

    def __init__(self, *, config: Any | None = None) -> None:
        # Keep the registry's server-resolved configuration so the Enterprise
        # scope factory observes the same policy that enabled managed tools.
        # The value is never accepted from managed-tool/model arguments.
        self._config = config

    @staticmethod
    def _interpreter(runtime: str, *, enterprise: bool) -> str:
        runtime_name = str(runtime or "").strip().casefold()
        if runtime_name == "python":
            return "python3" if enterprise else "python"
        if runtime_name == "shell":
            return "bash" if enterprise else ("bash" if os.name != "nt" else "sh")
        if runtime_name == "node":
            return "node"
        if runtime_name == "powershell":
            # Enterprise commands still stay inside WSL+bubblewrap; invoke
            # the Linux PowerShell binary rather than host powershell.exe.
            return (
                "pwsh -NoProfile -NonInteractive -File"
                if enterprise
                else "powershell"
            )
        raise ValueError(f"unsupported managed runtime: {runtime_name}")

    @classmethod
    def _encode_input(cls, input_json: Mapping[str, Any] | None) -> str | None:
        if input_json is None:
            return None
        if not isinstance(input_json, Mapping):
            raise ValueError("input_json must be a JSON object")
        try:
            payload = json.dumps(
                dict(input_json),
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("input_json must contain only JSON-compatible values") from exc
        if len(payload) > cls._MAX_INPUT_BYTES:
            raise ValueError("input_json exceeds the maximum size")
        return base64.b64encode(payload).decode("ascii")

    async def execute(
        self,
        *,
        path: Any,
        runtime: str,
        content: bytes | None = None,
        input_json: Mapping[str, Any] | None = None,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        snapshot_path: str | None = None
        try:
            enterprise = bool(Features.is_enterprise())
        except Exception:
            enterprise = True
        try:
            encoded = self._encode_input(input_json)
            interpreter = self._interpreter(runtime, enterprise=enterprise)
            execution_path = os.fspath(path)
            if content is not None:
                parent = os.path.dirname(execution_path)
                suffix = os.path.splitext(execution_path)[1]
                fd, snapshot_path = tempfile.mkstemp(
                    prefix=".managed-exec-",
                    suffix=suffix,
                    dir=parent,
                )
                with os.fdopen(fd, "wb") as handle:
                    handle.write(bytes(content))
                    handle.flush()
                    os.fsync(handle.fileno())
                execution_path = snapshot_path
            script = shlex.quote(os.path.basename(execution_path))
            command = f"{interpreter} {script}"
            if encoded:
                # Base64's alphabet is shell-safe; quoting remains explicit so
                # this command cannot be altered by arbitrary JSON content.
                if os.name == "nt" and not enterprise:
                    command = (
                        "[Text.Encoding]::UTF8.GetString("
                        f"[Convert]::FromBase64String('{encoded}')) | & "
                        f"{command}"
                    )
                else:
                    command = f"printf %s {shlex.quote(encoded)} | base64 -d | {command}"
            from ..tools.os_operations import execute_command

            timeout = max(0.1, float(timeout_seconds or 30.0))
            shell = (
                "bash"
                if enterprise
                else ("powershell" if encoded and os.name == "nt" else None)
            )
            with ExitStack() as stack:
                if enterprise:
                    from ..security.agent_run_scope import (
                        AgentRunScope, get_current_run_scope, run_scope_context,
                    )

                    if get_current_run_scope() is None:
                        scope = AgentRunScope.for_repository(
                            os.path.dirname(execution_path),
                        )
                        stack.enter_context(run_scope_context(scope))
                executor = getattr(execute_command, "execute_async", None)
                if callable(executor):
                    raw = await executor(
                        command=command,
                        working_directory=os.path.dirname(execution_path),
                        timeout=timeout,
                        shell=shell,
                    )
                else:  # pragma: no cover - compatibility for test doubles
                    raw = execute_command(
                        command=command,
                        working_directory=os.path.dirname(execution_path),
                        timeout=timeout,
                        shell=shell,
                    )
                    if inspect.isawaitable(raw):
                        raw = await raw
            if not isinstance(raw, Mapping):
                raise RuntimeError("bounded command adapter returned an invalid result")
            success = raw.get("success") is True
            stdout = str(raw.get("stdout") or "")
            stderr = str(raw.get("stderr") or "")
            if not success and not stderr:
                stderr = str(raw.get("error") or "")
            return {
                "success": success,
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": raw.get("return_code"),
                "duration_ms": int(float(raw.get("duration_seconds") or 0.0) * 1000),
                "timed_out": raw.get("timed_out") is True,
            }
        except Exception as exc:
            return {
                "success": False,
                "stdout": "",
                "stderr": str(exc),
                "exit_code": None,
                "duration_ms": 0,
                "timed_out": False,
            }
        finally:
            if snapshot_path is not None:
                try:
                    os.unlink(snapshot_path)
                except FileNotFoundError:
                    pass








def _model_visible_project_context(
    project_context: dict[str, Any] | None,
    *,
    client: Any = None,
) -> dict[str, Any] | None:
    """Keep internal selected-project state out of the model-facing registry."""

    if not project_context:
        return None
    turn = get_turn_context()
    if client is not None and project_context_enabled_for_client(client):
        return project_context
    selected_project_id = turn.project_id or getattr(client, "current_project_id", None)
    if (
        (turn.include_project_context is False or client is not None)
        and str(project_context.get("id") or "").strip()
        == str(selected_project_id or "").strip()
    ):
        return None
    return project_context


def _trusted_runtime_project_context(
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the request-local server context with trusted identity filled in.

    Agent-Team child execution needs the full internal context for App ACL and
    approval checks, while prompt formatting applies the separate
    ``include_project_context`` visibility policy.  This helper deliberately
    prefers a bound ContextVar (including an explicitly bound empty mapping)
    and only uses a construction-time fallback outside a request.  Identity
    mismatches are rejected rather than silently widening scope.
    """

    fallback_capability: Any = None
    try:
        from ..security.qa_browser_transport import QABrowserCapability

        if isinstance(fallback, dict):
            for key in ("qa_browser_capability", "_qa_browser_capability"):
                candidate = fallback.get(key)
                if candidate is None:
                    continue
                if not isinstance(candidate, QABrowserCapability):
                    # Model/project JSON may contain a look-alike value.  It
                    # is simply dropped below; only an explicit parent API
                    # argument (``qa_browser_capability=``) raises.
                    continue
                fallback_capability = candidate
                break
    except Exception:
        fallback_capability = None

    if runtime_project_context_is_bound():
        current = get_runtime_project_context()
        runtime_context: dict[str, Any] = (
            dict(current) if isinstance(current, dict) else {}
        )
    else:
        runtime_context = dict(fallback) if isinstance(fallback, dict) else {}
    if fallback_capability is not None:
        existing_capability = runtime_context.get("qa_browser_capability") or runtime_context.get(
            "_qa_browser_capability"
        )
        if existing_capability is not None and not isinstance(
            existing_capability, QABrowserCapability
        ):
            runtime_context.pop("qa_browser_capability", None)
            runtime_context.pop("_qa_browser_capability", None)
            existing_capability = None
        if existing_capability is not None and existing_capability is not fallback_capability:
            raise ValueError("runtime context contains a different QA browser capability")
        runtime_context["qa_browser_capability"] = fallback_capability
        runtime_context["_qa_browser_capability"] = fallback_capability

    try:
        turn = get_turn_context()
    except Exception:
        turn = None

    turn_user_id = str(getattr(turn, "user_id", None) or "").strip()
    context_user_id = str(
        runtime_context.get("user_id")
        or runtime_context.get("authenticated_user_id")
        or ""
    ).strip()
    if (
        turn_user_id
        and context_user_id
        and turn_user_id.casefold() != context_user_id.casefold()
    ):
        raise PermissionError("Job runtime user identity mismatch")

    turn_project_id = str(getattr(turn, "project_id", None) or "").strip()
    context_project_value = runtime_context.get("project_id")
    if context_project_value is None and not (
        runtime_context.get("app_id") or runtime_context.get("active_app_id")
    ):
        context_project_value = runtime_context.get("id")
    if context_project_value is None and isinstance(
        runtime_context.get("project"), dict
    ):
        context_project_value = runtime_context["project"].get("id")
    context_project_id = str(context_project_value or "").strip()
    if turn is not None and (
        turn_project_id
        and context_project_id
        and turn_project_id.casefold() != context_project_id.casefold()
    ):
        raise PermissionError("Job runtime Project identity mismatch")

    if turn_user_id and not context_user_id:
        runtime_context["user_id"] = turn_user_id
    if turn_project_id and not context_project_id:
        runtime_context["project_id"] = turn_project_id
    # QA browser handles are parent-issued opaque capability facades.  A
    # model/project payload may contain a look-alike object with ``navigate``
    # methods, but it must never cross into the SpecialistDelegationRunner.
    # Keep only the security module's concrete facade and drop all untrusted
    # aliases before a child registry is built.
    try:
        from ..security.qa_browser_transport import QABrowserCapability

        for key in ("qa_browser_capability", "_qa_browser_capability"):
            value = runtime_context.get(key)
            if value is not None and not isinstance(value, QABrowserCapability):
                runtime_context.pop(key, None)
    except Exception:
        runtime_context.pop("qa_browser_capability", None)
        runtime_context.pop("_qa_browser_capability", None)
    return runtime_context


def _inject_qa_browser_capability(
    project_context: Mapping[str, Any] | None,
    capability: Any,
) -> dict[str, Any]:
    """Attach a parent-issued QA facade to trusted runtime context only.

    The worker bridge consumes this context through
    ``SpecialistDelegationRunner``.  Requiring the concrete
    :class:`QABrowserCapability` prevents raw Playwright drivers, pages,
    contexts, profile paths, or arbitrary test doubles from becoming tools.
    """

    from ..security.qa_browser_transport import QABrowserCapability

    if not isinstance(capability, QABrowserCapability):
        raise TypeError("qa_browser_capability must be a QABrowserCapability")
    context = dict(project_context or {})
    for key in ("qa_browser_capability", "_qa_browser_capability"):
        existing = context.get(key)
        if existing is not None and existing is not capability:
            raise ValueError("project context contains a different QA browser capability")
    context["qa_browser_capability"] = capability
    context["_qa_browser_capability"] = capability
    return context


# Public aliases used by parent/controller integrations.  Keep the concrete
# implementation private so raw capability objects are never accepted by
# accident from model-facing tool arguments.
attach_qa_browser_capability = _inject_qa_browser_capability
bind_qa_browser_capability = _inject_qa_browser_capability
inject_qa_browser_capability = _inject_qa_browser_capability


def _remove_untrusted_run_scope_fields(
    project_context: dict[str, Any] | None,
) -> dict[str, Any]:
    """Remove scope-looking values that did not come from the parent factory.

    ``project_context`` is server-bound for normal turns, but extensions and
    model-facing adapters may still carry arbitrary JSON fields.  A raw
    ``run_scope`` dict/path, ``require_run_scope`` flag, or forged metadata
    must never become an execution authority.  A validated
    :class:`TrustedParentRunContext` is injected separately below.
    """

    context = dict(project_context or {})
    for key in (
        RUN_SCOPE_CONTEXT_KEY,
        REQUIRE_RUN_SCOPE_KEY,
        "agent_run_scope",
        "trusted_parent_scope",
        TRUSTED_PARENT_CONTEXT_KEY,
        "_trusted_agent_run_capability",
    ):
        context.pop(key, None)
    metadata = context.get("metadata")
    if isinstance(metadata, Mapping):
        safe_metadata = dict(metadata)
        for key in (
            RUN_SCOPE_CONTEXT_KEY,
            REQUIRE_RUN_SCOPE_KEY,
            "agent_run_scope",
            "trusted_parent_scope",
            "parent_run_id",
            "canonical_repository_root",
            "repository_identity",
        ):
            safe_metadata.pop(key, None)
        context["metadata"] = safe_metadata
    return context


def _agent_enabled(config: Any, domain_key: str, default: bool = True) -> bool:
    if Features.is_enterprise() and domain_key == "media":
        # The Enterprise publisher removes these specialist modules.  Do not
        # trust a stale persisted config row to reintroduce their lazy imports.
        return False
    if not config:
        return default
    return _policy_config_bool(_config_get(config, f"agents.{domain_key}.enabled", default), default=default)


def _apps_enabled(config: Any, default: bool = True) -> bool:
    if not config:
        return default
    if isinstance(config, dict):
        return _policy_config_bool(
            (config.get("apps") or {}).get("enabled", default),
            default=default,
        )
    getter = getattr(config, "get", None)
    if callable(getter):
        return _policy_config_bool(
            getter("apps.enabled", default),
            default=default,
        )
    return default


def _managed_tool_promotion_settings(config: Any) -> dict[str, Any] | None:
    """Return the server config for managed-tool promotion when enabled."""

    if not _apps_enabled(config, False):
        return None
    raw = _config_get(config, "apps.managed_tool_promotion", None)
    # A partially migrated/hand-written config must not expose write/process
    # tools accidentally.  Fresh installs receive this branch from the seed.
    if not isinstance(raw, Mapping) or not _policy_config_bool(
        raw.get("enabled", False),
        default=False,
    ):
        return None
    return dict(raw)


def _register_managed_tool_direct_tools(
    registry: ToolRegistry,
    *,
    config: Any,
    context: dict[str, Any] | None,
    workspace_root: str | os.PathLike[str] | None,
) -> bool:
    """Register server-controlled managed script lifecycle tools.

    Execution is injected with the bounded command adapter so Enterprise can
    never reach ``ManagedToolService``'s Personal subprocess fallback.
    """

    settings = _managed_tool_promotion_settings(config)
    if settings is None:
        return False
    try:
        from ..services.managed_tool_service import ManagedToolService
        from ..tools.managed_tools import build_managed_tool_definitions

        service = ManagedToolService(
            workspace_root=workspace_root,
            policy=settings,
            executor=_BoundedManagedToolExecutionAdapter(config=config),
        )
        definitions = build_managed_tool_definitions(
            context,
            workspace_root=str(workspace_root) if workspace_root is not None else None,
            policy=settings,
            config=config,
            service=service,
        )
    except Exception:
        # Managed tools are optional during migration.  Do not prevent the
        # rest of the runtime registry from coming up when their persistence
        # or service dependencies are unavailable.
        import logging

        logging.getLogger(__name__).warning(
            "Managed-tool runtime definitions could not be loaded", exc_info=True
        )
        return False

    registered = False
    for definition in ensure_tool_definitions(definitions):
        # Routine managed create/update/execute/promotion calls are handled by
        # the generation policy (AUTONOMOUS_WORK is AUTO_APPROVE).  Existing
        # destructive filesystem/command tools retain their own approval gate.
        risk = "low" if definition.name == "list_managed_tools" else "medium"
        side_effect = "none" if definition.name == "list_managed_tools" else definition.side_effect
        registered = (
            _register_tool_definition(
                registry,
                definition,
                owner="managed_tools",
                side_effect=side_effect,
                risk=risk,
                requires_approval=False,
                supports_parallel=definition.name == "list_managed_tools",
            )
            or registered
        )
    return registered


def _project_management_direct_tools_enabled(config: Any, default: bool = True) -> bool:
    if not config:
        return default
    agents = config.get("agents", {}) if hasattr(config, "get") else {}
    project_config = agents.get("project_management", {}) if isinstance(agents, dict) else {}
    if isinstance(project_config, dict) and "direct_tools_enabled" in project_config:
        return _policy_config_bool(project_config.get("direct_tools_enabled"), default=default)
    return default


def _configured_model(config: Any, default: str = "gpt-5.6-luna") -> str:
    if not config or not hasattr(config, "get"):
        return default
    return str(config.get("llm_model", default) or default)


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if hasattr(config, "get"):
        value = config.get(key, default)
        if value is not default or "." not in key:
            return value
    if isinstance(config, dict):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value
    return default


# edition:personal begin media
def _spotify_integration_enabled(config: Any) -> bool:
    """Return the canonical Spotify Integration availability flag.

    Spotify is a shared integration, not a Job assignee Agent.  The nested
    ``integrations.spotify.enabled`` value is therefore the only runtime
    availability switch.  The old ``spotify.enabled``/``agents.spotify``
    settings are intentionally *not* used as a fallback: migration projects
    those values into the canonical location once, and a stale legacy value
    must not make Spotify visible to the model again.
    """

    if config is None:
        return False
    value = _config_get(config, "integrations.spotify.enabled", None)
    if value is None:
        # Config objects expose dotted ``get`` in normal runtime.  Plain dicts
        # are handled by _config_get above; missing canonical state is treated
        # as disabled so fresh/partially migrated installs fail closed.
        return False
    return _policy_config_bool(value, default=False)


def _register_spotify_direct_tools(registry: ToolRegistry) -> bool:
    """Register Spotify's high-level direct tools as a shared integration.

    No LLM/agent is created here.  The functions are the existing Spotify
    implementation (auth, search, playback, queue, playlist, and activity)
    wrapped in AoiTalk ``ToolDefinition`` objects and owned by ``spotify`` so
    the optional Spotify tool pack can lazy-load them for the current session.
    """

    try:
        from ..tools.entertainment.spotify import (
            add_playlist_to_queue,
            add_queue_to_playlist,
            add_tracks_to_playlist,
            clear_spotify_queue,
            create_playlist,
            create_playlist_from_queue,
            get_spotify_status,
            get_spotify_user_playlists,
            pause_spotify,
            play_playlist,
            play_song_now,
            play_spotify_track,
            previous_track,
            queue_song,
            remove_from_queue,
            remove_tracks_from_playlist,
            search_spotify_music,
            set_spotify_auth_code,
            setup_spotify_auth,
            show_queue,
            skip_spotify_track,
        )
        from ..tools.memory.spotify_memory_tools import (
            get_recent_spotify_activity,
            get_spotify_activity_stats,
            get_spotify_listening_patterns,
            search_spotify_activity,
        )
    except Exception:
        # Spotify credentials/dependencies are optional.  Do not publish a
        # partially populated pack if imports fail.
        return False

    definitions = ensure_tool_definitions(
        [
            setup_spotify_auth,
            set_spotify_auth_code,
            search_spotify_activity,
            get_spotify_activity_stats,
            get_recent_spotify_activity,
            get_spotify_listening_patterns,
            search_spotify_music,
            play_spotify_track,
            play_song_now,
            queue_song,
            pause_spotify,
            skip_spotify_track,
            previous_track,
            get_spotify_status,
            show_queue,
            clear_spotify_queue,
            remove_from_queue,
            get_spotify_user_playlists,
            create_playlist,
            create_playlist_from_queue,
            add_tracks_to_playlist,
            add_queue_to_playlist,
            add_playlist_to_queue,
            remove_tracks_from_playlist,
            play_playlist,
        ]
    )
    registered = False
    for definition in definitions:
        registered = (
            _register_tool_definition(
                registry,
                definition,
                owner="spotify",
                risk="medium" if definition.name in {
                    "play_spotify_track",
                    "play_song_now",
                    "pause_spotify",
                    "skip_spotify_track",
                    "previous_track",
                    "queue_song",
                    "add_tracks_to_playlist",
                    "add_queue_to_playlist",
                    "add_playlist_to_queue",
                    "remove_tracks_from_playlist",
                } else "low",
                supports_parallel=False,
            )
            or registered
        )
    return registered


# edition:personal end media
def _webex_configured() -> bool:
    return all(
        str(os.getenv(key, "") or "").strip()
        for key in ("WEBEX_CLIENT_ID", "WEBEX_CLIENT_SECRET", "WEBEX_REDIRECT_URI")
    )


def _register_tool_definition(
    registry: ToolRegistry,
    tool_def: ToolDefinition,
    *,
    owner: str,
    side_effect: str = "none",
    risk: str = "low",
    requires_approval: bool = False,
    supports_parallel: bool = True,
) -> bool:
    if tool_def.name in registry:
        return False
    registry.register(
        replace(
            tool_def,
            owner=owner,
            side_effect=side_effect,
            risk=risk,
            requires_approval=requires_approval,
            supports_parallel=supports_parallel,
        )
    )
    return True


# edition:personal begin personal
def register_personal_deadline_current_turn_tool(
    client: Any,
    *,
    handler: Callable[[], Any],
    activation_enabled: Any,
    availability_check: Callable[[], str | None],
) -> bool:
    """Register the private current-turn personal deadline draft tool.

    The tool is intentionally injected into an already-built provider
    registry by the private Chat adapter.  It is not part of ordinary runtime
    registry construction and accepts no model-controlled arguments.
    """

    if activation_enabled is not True:
        return False

    registry = getattr(client, "_tool_registry", None)
    register = getattr(registry, "register", None)
    if not callable(register) or not callable(handler) or not callable(availability_check):
        return False

    try:
        handler_signature = inspect.signature(handler)
        handler_signature.bind()
    except (TypeError, ValueError):
        return False
    if not (
        inspect.iscoroutinefunction(handler)
        or inspect.iscoroutinefunction(getattr(handler, "__call__", None))
    ):
        return False

    try:
        availability = availability_check()
    except Exception:
        return False
    if inspect.isawaitable(availability):
        close = getattr(availability, "close", None)
        if callable(close):
            close()
        return False
    if availability is not None:
        return False

    register(
        ToolDefinition(
            name="create_personal_deadline_candidate",
            description="Create a personal deadline candidate from the current turn.",
            function=handler,
            parameters=[],
            is_async=True,
            risk="medium",
            side_effect="writes",
            requires_approval=False,
            supports_parallel=False,
            owner="personal_deadline_draft",
            availability={
                _PERSONAL_DEADLINE_DRAFT_AVAILABILITY_KEY: availability_check,
            },
        )
    )
    return True

# edition:personal end personal

def _register_search_direct_tools(
    registry: ToolRegistry,
    *,
    config: Any,
    client: Any = None,
    structured: bool = False,
) -> bool:
    """Expose search primitives directly to the root turn runtime."""

    from ..tools.basic.web_search import web_search_with_config_async
    from ..tools.basic.web_acquisition import (
        web_crawl_async,
        web_fetch_async,
        web_follow_links_async,
        web_map_async,
    )

    options = {"structured": True} if structured else {}

    # 個人版だけの検索の道具。web_search より先に登録する。
    registered = feature_modules.register_search_tools(registry, config=config, client=client, options=options)

    @tool_decorator
    async def web_search(query: str) -> str | dict:
        """Search configured web sources and check the returned coverage before citing current facts."""
        client_config = getattr(client, "config", None)
        active_config = client_config if client_config is not None else config
        if (routed := feature_modules.web_search_route(query, config=active_config, options=options)) is not None:
            return await routed
        return await web_search_with_config_async(query, config=active_config, **options)

    registered = (
        _register_tool_definition(
            registry,
            web_search,
            owner="search",
            risk="medium",
            supports_parallel=False,
        )
        or registered
    )

    @tool_decorator
    async def web_fetch(
        url: str,
        mode: str = "auto",
        query: str = "",
        main_content_only: bool = True,
        max_chars: int = 8000,
    ) -> str | dict:
        """公開WebページやPDFの本文を取得します。ファイルは保存しません。
        公開ファイルの直リンクからの保存は、許可された既存のHTTPダウンロード手段を優先します。
        mode: auto/static/dynamic/document/scrapling/http/firecrawl。
        """
        client_config = getattr(client, "config", None)
        active_config = client_config if client_config is not None else config
        return await web_fetch_async(
            url,
            config=active_config,
            mode=mode,
            query=query,
            main_content_only=main_content_only,
            max_chars=max_chars,
            **options,
        )

    @tool_decorator
    async def web_map(
        url: str,
        limit: int = 50,
        search: str = "",
        include_subdomains: bool = False,
    ) -> str:
        """指定サイトの公開URL構造（サイトマップ・内部リンク）を探索します。"""
        client_config = getattr(client, "config", None)
        active_config = client_config if client_config is not None else config
        return await web_map_async(
            url,
            config=active_config,
            limit=limit,
            search=search or None,
            include_subdomains=include_subdomains,
        )

    @tool_decorator
    async def web_crawl(
        url: str,
        limit: int = 5,
        max_depth: int = 2,
        query: str = "",
        max_chars: int = 10000,
    ) -> str:
        """指定サイト配下の複数ページを上限付きで巡回し、本文抜粋と出典情報を収集します。"""
        client_config = getattr(client, "config", None)
        active_config = client_config if client_config is not None else config
        return await web_crawl_async(
            url,
            config=active_config,
            limit=limit,
            max_depth=max_depth,
            query=query,
            max_chars=max_chars,
        )

    @tool_decorator
    async def web_follow_links(
        url: str,
        query: str = "",
        max_pages: int = 6,
        max_hops: int = 1,
        max_chars: int = 10000,
    ) -> str:
        """起点URLから関連リンクや引用文献を追跡し、一次情報の根拠を収集します。"""
        client_config = getattr(client, "config", None)
        active_config = client_config if client_config is not None else config
        return await web_follow_links_async(
            url,
            config=active_config,
            query=query,
            max_pages=max_pages,
            max_hops=max_hops,
            max_chars=max_chars,
        )

    for acq_tool in (web_fetch, web_map, web_crawl, web_follow_links):
        registered = (
            _register_tool_definition(
                registry,
                acq_tool,
                owner="search",
                risk="medium",
                supports_parallel=False,
            )
            or registered
        )

    registered = feature_modules.register_search_aliases(
        registry, config=config, client=client, options=options) or registered

    current_client_config = getattr(client, "config", None)
    active_config = current_client_config if current_client_config is not None else config
    if is_knowledge_search_enabled(active_config):
        from ..tools import knowledge as knowledge_tools

        # ``knowledge_query`` is introduced alongside the structured-query
        # lane.  Keep this lookup optional during rolling upgrades so a
        # provider can still start while the tool package is being updated.
        knowledge_definitions = [
            getattr(knowledge_tools, name, None)
            for name in (
                "knowledge_search",
                "knowledge_query",
                "knowledge_read",
                "knowledge_status",
            )
        ]

        for tool_def in ensure_tool_definitions(
            [tool for tool in knowledge_definitions if tool is not None]
        ):
            registered = (
                _register_tool_definition(
                    registry,
                    tool_def,
                    owner="search",
                    risk="low",
                )
                or registered
            )

    # Main conversation search is independent of the optional Knowledge flag.
    # Per-turn registry filtering and live source ACLs still apply.
    from ..tools.knowledge import media_search, media_read, chat_search_sources
    for definition in (media_search, media_read, chat_search_sources):
        registered = _register_tool_definition(registry, definition, owner="search", risk="low") or registered

    if _webex_configured():
        from ..tools.webex import (
            webex_get_thread,
            webex_list_selected_spaces,
            webex_search_messages,
        )

        for tool_def in ensure_tool_definitions(
            [
                webex_list_selected_spaces,
                webex_search_messages,
                webex_get_thread,
            ]
        ):
            registered = (
                _register_tool_definition(
                    registry,
                    tool_def,
                    owner="search",
                    risk="low",
                    supports_parallel=False,
                )
                or registered
            )

    return registered


def _register_planning_tools(registry: ToolRegistry) -> bool:
    from ..services.planning_runtime import (
        ASK_USER_QUESTION_TOOL,
        SUBMIT_PLAN_FOR_APPROVAL_TOOL,
    )

    registered = False
    for tool_def in (ASK_USER_QUESTION_TOOL, SUBMIT_PLAN_FOR_APPROVAL_TOOL):
        registered = (
            _register_tool_definition(registry, tool_def, owner="planning")
            or registered
        )
    return registered


def _register_utility_direct_tools(registry: ToolRegistry) -> bool:
    """Expose time/weather/calculation as root tools outside Job Steps.

    Utility lookups are deterministic/basic integrations and should not pay
    for a nested specialist LLM turn.  The former utility-specialist bridge
    is intentionally not registered: utility capabilities
    are shared tools and must remain outside the Job topology.
    """

    try:
        from ..tools.basic import calculate, get_current_time, get_weather_info
    except Exception:
        return False
    registered = False
    for tool_def in ensure_tool_definitions(
        [get_current_time, get_weather_info, calculate]
    ):
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="utility",
                risk="medium" if tool_def.name == "get_weather_info" else "low",
                supports_parallel=tool_def.name != "get_weather_info",
            )
            or registered
        )
    return registered


def _register_operations_direct_tools(registry: ToolRegistry) -> bool:
    """Expose the narrow, ACL-backed Engagement Operations facade.

    The Operations tool definitions resolve their authenticated principal from
    ``TurnContext`` and delegate every access/mutation to ``OperationsService``.
    Keep the definitions in the root registry (rather than a nested specialist
    hop) so providers that retain a fixed registry can invoke them directly.
    Human approval is still required for mutation-capable definitions through
    the same generic runtime gate used by project-management tools.
    """

    try:
        from ..tools.operations_direct import (
            OPERATIONS_MUTATION_TOOL_NAMES,
            OPERATIONS_READ_TOOL_NAMES,
            ALL_OPERATIONS_TOOL_DEFINITIONS,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "Operations tools could not be loaded",
            exc_info=True,
        )
        return False

    registered = False
    mutation_names = OPERATIONS_MUTATION_TOOL_NAMES | feature_modules.names("operations_mutation")
    read_names = OPERATIONS_READ_TOOL_NAMES | feature_modules.names("operations_read")
    for tool_def in (*ALL_OPERATIONS_TOOL_DEFINITIONS, *feature_modules.tool_definitions("operations")):
        is_mutation = tool_def.name in mutation_names
        is_read = tool_def.name in read_names
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="operations",
                side_effect="mutation" if is_mutation else "none",
                risk="medium" if is_mutation else "low",
                requires_approval=is_mutation,
                supports_parallel=bool(is_read),
            )
            or registered
        )
    return registered


def _register_session_tools(
    registry: ToolRegistry,
    *,
    config: Any,
    search_enabled: bool = True,
) -> bool:
    """Expose cross-session chat history tools to the root turn runtime.

    search_past_chats は意味検索と語句検索の断片しか返せないため、
    セッション一覧と session_id 指定の本文読み出しも読み取り専用ツールとして
    合わせて公開する。
    """
    from ..tools.sessions import (
        build_explicit_read_chat_session_tool,
        list_chat_sessions,
        read_chat_session,
        search_past_chats,
    )

    memory_search_enabled = is_memory_search_enabled(config)
    if not memory_search_enabled:
        # An explicit @chat_session is a narrow read capability and must not
        # disappear merely because the broader Search agent toggle is OFF.
        # (The wrapper still requires the validated TurnContext binding.)
        session_tools = [build_explicit_read_chat_session_tool()]
    elif not search_enabled:
        return False
    else:
        session_tools = [list_chat_sessions, read_chat_session, search_past_chats]
    # Memory Search controls cross-session discovery, not an explicitly
    # mentioned session read.  In the OFF case expose only a guarded reader;
    # its wrapper requires the current TurnContext to contain the
    # server-validated ``chat_session`` reference, then delegates to the same
    # repository/ACL implementation as the normal reader.
    registered = False
    for tool_def in ensure_tool_definitions(session_tools):
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="sessions",
                side_effect="none",
                risk="low",
                supports_parallel=False,
            )
            or registered
        )
    return registered


def _register_scoped_memory_tools(registry: ToolRegistry) -> bool:
    from ..tools.memory.scoped_memory_tools import SCOPED_MEMORY_TOOLS

    registered = False
    read_only = {"memory_search", "memory_get", "memory_explain"}
    for tool_def in ensure_tool_definitions(SCOPED_MEMORY_TOOLS):
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="sessions",
                side_effect="none" if tool_def.name in read_only else "writes",
                risk="low" if tool_def.name in read_only else "medium",
                supports_parallel=False,
            )
            or registered
        )
    return registered


def _register_work_rule_tools(
    registry: ToolRegistry,
    *,
    config: Any = None,
    client: Any = None,
) -> bool:
    from ..services.work_rule_service import is_character_mode_blocked
    from ..tools.memory.work_rule_tools import WORK_RULE_TOOLS

    character_name = getattr(client, "character_name", None) if client is not None else None
    if is_character_mode_blocked(config=config, character_name=character_name):
        return False

    registered = False
    read_only = {"list_work_rules"}
    for tool_def in ensure_tool_definitions(WORK_RULE_TOOLS):
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="sessions",
                side_effect="none" if tool_def.name in read_only else "writes",
                risk="low" if tool_def.name in read_only else "medium",
                supports_parallel=False,
            )
            or registered
        )
    return registered


def _register_filesystem_direct_tools(registry: ToolRegistry) -> bool:
    """Expose file, workspace, repository, and command tools at root level."""

    from ..tools.file_explorer.file_explorer_tools import (
        create_workspace_directory,
        copy_workspace_item,
        delete_workspace_item,
        get_workspace_file_info,
        move_workspace_item,
        list_workspace_tree,
        upload_workspace_file,
    )
    from ..tools.os_operations import (
        append_to_file,
        create_file,
        delete_file,
        edit_file,
        execute_command,
        insert_to_file,
        list_commands,
        list_directory,
        read_command_output,
        read_file,
        search_files,
        stop_command,
        undo_edit,
        write_command_input,
    )
    from ..tools.repo_map.tools import get_repo_map
    legacy_user_file_tools = []
    if not Features.is_enterprise():
        # These legacy tools operate on the shared workspace root and have no
        # project row-lock/quota transaction.  Enterprise uses the scoped
        # project/user file APIs instead, so do not even expose the old
        # entrypoints to the model.
        from ..tools.workspaces.file_tools import (
            delete_user_file,
            download_user_file,
            get_user_file_info,
            list_user_files,
            upload_user_file,
        )

        legacy_user_file_tools = [
            upload_user_file,
            download_user_file,
            list_user_files,
            delete_user_file,
            get_user_file_info,
        ]

    registered = False
    for tool_def in ensure_tool_definitions(
        [
            create_workspace_directory,
            upload_workspace_file,
            delete_workspace_item,
            move_workspace_item,
            copy_workspace_item,
            get_workspace_file_info,
            list_workspace_tree,
            execute_command,
            read_command_output,
            write_command_input,
            stop_command,
            list_commands,
            read_file,
            create_file,
            delete_file,
            append_to_file,
            edit_file,
            insert_to_file,
            undo_edit,
            list_directory,
            search_files,
            get_repo_map,
            *legacy_user_file_tools,
        ]
    ):
        is_mutation = tool_def.name in FILESYSTEM_MUTATION_TOOL_NAMES
        is_command = tool_def.name == "execute_command"
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="filesystem",
                side_effect="mutation" if is_mutation or is_command else "none",
                risk="high" if is_command else ("medium" if is_mutation else "low"),
                requires_approval=is_mutation or is_command,
                supports_parallel=tool_def.name in FILESYSTEM_READ_TOOL_NAMES
                and tool_def.name != "execute_command",
            )
            or registered
        )
    return registered


def _register_bm25_direct_tools(
    registry: ToolRegistry,
    *,
    project_context: dict[str, Any] | None = None,
    workspace_root: str | os.PathLike[str] | None = None,
) -> bool:
    """Expose the authorized, read-only BM25 candidate search.

    BM25 is a high-level workspace read capability rather than a replacement
    for ``search_files``/``read_file``/RepoMap.  The scope adapter owns path
    resolution and authorization; this registry only supplies the full
    server-bound runtime context and applies the common filesystem metadata.
    ``project_context`` may be hidden from the model, but must remain available
    to the adapter so an ``include_project_context=False`` turn cannot widen or
    lose its authorization boundary.
    """
    try:
        from ..services.bm25_scope import Bm25ScopeService, Bm25PermissionDenied
        from ..tools.bm25_search import build_bm25_search_tool_definition
    except Exception:
        # BM25 is optional during rolling upgrades and for minimal installs.
        import logging

        logging.getLogger(__name__).debug(
            "BM25 runtime tool is unavailable", exc_info=True
        )
        return False

    # Keep an explicit context as a construction-time fallback (for callers
    # that execute a registry outside a request), but resolve the active
    # ContextVars again for every invocation below.  CLI clients construct one
    # registry and reuse it across turns/projects; capturing the first turn's
    # service here would otherwise leak its project/App visibility into the
    # next turn.  ``get_runtime_project_context`` is server-bound and never
    # inferred from cwd.
    base_context: dict[str, Any] = (
        dict(project_context) if isinstance(project_context, dict) else {}
    )

    def _context_for_turn() -> dict[str, Any]:
        current_context = get_runtime_project_context()
        if isinstance(current_context, dict):
            # An explicitly bound empty mapping must stay empty: falling back
            # to a prior constructor context could widen a request boundary.
            runtime_context: dict[str, Any] = dict(current_context)
        else:
            runtime_context = dict(base_context)

        # A registry can be built by a provider constructor before a Project
        # context is resolved.  TurnContext values are trusted request-bound
        # identity inputs; only fill missing values so a richer server-resolved
        # runtime context (including App/release metadata) remains authoritative.
        try:
            turn = get_turn_context()
        except Exception:
            return runtime_context

        turn_user_id = str(getattr(turn, "user_id", None) or "").strip()
        context_user_id = str(
            runtime_context.get("user_id")
            or runtime_context.get("authenticated_user_id")
            or ""
        ).strip()
        if (
            turn_user_id
            and context_user_id
            and turn_user_id.casefold() != context_user_id.casefold()
        ):
            raise Bm25PermissionDenied("BM25 runtime user identity mismatch", "bm25_runtime_user_mismatch")

        turn_project_id = str(getattr(turn, "project_id", None) or "").strip()
        context_project_value = runtime_context.get("project_id")
        if context_project_value is None and not (
            runtime_context.get("app_id") or runtime_context.get("active_app_id")
        ):
            context_project_value = runtime_context.get("id")
        if context_project_value is None and isinstance(
            runtime_context.get("project"), dict
        ):
            context_project_value = runtime_context["project"].get("id")
        context_project_id = str(context_project_value or "").strip()
        if (
            turn_project_id
            and context_project_id
            and turn_project_id.casefold() != context_project_id.casefold()
        ):
            raise Bm25PermissionDenied("BM25 runtime Project identity mismatch", "bm25_runtime_project_mismatch")

        if turn_user_id and not context_user_id:
            runtime_context["user_id"] = turn_user_id
        if turn_project_id and not context_project_id:
            runtime_context["project_id"] = turn_project_id
        return runtime_context

    runtime_context = _context_for_turn()

    try:
        service = Bm25ScopeService(
            context=runtime_context,
            workspace_root=workspace_root,
        )
        tool_def = build_bm25_search_tool_definition(
            service=service,
            context=runtime_context,
            workspace_root=workspace_root,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "BM25 runtime tool could not be initialized", exc_info=True
        )
        return False

    def _bm25_search(
        query: str,
        scope: str = "auto",
        path: str = "",
        max_results: int = 10,
    ) -> dict[str, Any]:
        """Execute BM25 against the current request's fresh authorization context.

        The high-level tool is intentionally registered once for CLI clients,
        while its service is request-scoped.  Rebuilding the adapter at call
        time also forces the Project/App ACL and pinned release checks to run
        against the current identity instead of a stale constructor snapshot.
        """
        current_service = Bm25ScopeService(
            context=_context_for_turn(),
            workspace_root=workspace_root,
        )
        return current_service.search(
            query,
            scope=scope,
            path=path,
            max_results=max_results,
        )

    # Preserve the builder's frozen schema/metadata while replacing only its
    # captured service callback with the request-scoped implementation above.
    tool_def = replace(tool_def, function=_bm25_search, is_async=False)

    return _register_tool_definition(
        registry,
        tool_def,
        owner="filesystem",
        side_effect="none",
        risk="low",
        requires_approval=False,
        supports_parallel=True,
    )


def _register_project_management_direct_tools(
    registry: ToolRegistry,
    *,
    config: Any,
) -> bool:
    """Expose project-management tools directly to the root turn runtime.

    Direct tools let the parent model perform normal multi-step work itself:
    inspect project state, read configured project files, update the project DB,
    and continue after tool results without depending on another internal loop.
    """
    if not _project_management_direct_tools_enabled(config, True):
        return False

    try:
        from ..agents.project_management_agent import ProjectManagementAgent
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "ProjectManagementAgent tools could not be loaded",
            exc_info=True,
        )
        return False

    agent = ProjectManagementAgent(model=_configured_model(config)).agent
    direct_tool_available = False
    for tool_def in agent.tools:
        if tool_def.name in registry:
            direct_tool_available = True
            continue
        is_mutation = tool_def.name in PROJECT_MANAGEMENT_MUTATION_TOOL_NAMES
        registry.register(
            replace(
                tool_def,
                owner="project_management",
                side_effect="mutation" if is_mutation else "none",
                risk="medium" if is_mutation else "low",
                requires_approval=is_mutation,
                supports_parallel=False,
            )
        )
        direct_tool_available = True
    return direct_tool_available


def _register_docs_direct_tools(registry: ToolRegistry) -> bool:
    """Expose AoiTalk Docs read/write tools directly to the root turn runtime."""

    try:
        from ..tools.docs_direct import (
            DOCS_MUTATION_TOOL_NAMES,
            build_docs_direct_tools,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "Docs direct tools could not be loaded",
            exc_info=True,
        )
        return False

    registered = False
    for tool_def in ensure_tool_definitions(build_docs_direct_tools()):
        is_mutation = tool_def.name in DOCS_MUTATION_TOOL_NAMES
        registered = (
            _register_tool_definition(
                registry,
                tool_def,
                owner="docs",
                side_effect="mutation" if is_mutation else "none",
                risk="medium" if is_mutation else "low",
                requires_approval=is_mutation,
                supports_parallel=not is_mutation,
            )
            or registered
        )
    return registered


def _register_delegation_tool(
    registry: ToolRegistry,
    *,
    tool_name: str,
    description: str,
    runner: Any,
    config: Any | None = None,
    client: Any = None,
    owner: str = "core",
) -> None:
    if tool_name in registry:
        return

    async def _delegate(request: str) -> str:
        decision = check_tool_call_allowed(
            tool_name,
            user_input=get_current_user_input(),
            tool_args={"request": request},
            config=config,
        )
        if not decision.allowed:
            print(f"[ToolPolicy] blocked {tool_name}: {decision.reason}")
            return format_blocked_tool_result(tool_name, decision)

        runtime_project_context = get_runtime_project_context()
        project_context = _model_visible_project_context(
            runtime_project_context,
            client=client,
        )
        # ``None`` means “use the ambient runtime context” to specialist
        # runners.  Pass an explicit empty model context when only the
        # selected Project was hidden, so direct client-flag OFF cannot
        # reintroduce rich context through that fallback.
        if runtime_project_context and project_context is None:
            project_context = {}
        return await runner.run_async(
            request,
            project_context=project_context,
        )

    _delegate.__name__ = tool_name
    _delegate.__doc__ = description
    registry.register(replace(tool_decorator(_delegate), owner=owner))
















def _register_project_workspace_tools(
    registry: ToolRegistry,
    project_context: dict[str, Any] | None,
    *,
    client: Any = None,
) -> None:
    # Project-provided subprocess tools have no Enterprise ACL/quota
    # transaction boundary and are intentionally removed from the published
    # Enterprise surface.
    if Features.is_enterprise():
        return
    context = _model_visible_project_context(
        project_context or get_runtime_project_context(),
        client=client,
    ) or {}
    project_id = str(context.get("id") or "")
    if not project_id:
        return
    metadata = context.get("metadata") if isinstance(context.get("metadata"), dict) else {}
    enabled = _policy_config_bool(context.get("workspace_tools_enabled", metadata.get("workspace_tools_enabled", False)), default=False)
    if not enabled:
        return
    from ..services.workspace_tool_runner import load_workspace_tool_manifests, manifest_to_tool
    from ..services.project_workspace_cleanup import get_project_workspace_path
    workspace = get_project_workspace_path(UUID(project_id))
    for manifest in load_workspace_tool_manifests(workspace):
        definition = manifest_to_tool(manifest)
        # Persist only bounded provenance needed for request-time
        # revalidation.  The registry may outlive this Project/manifest, so a
        # ``ws_*`` name alone is never an authority to execute the old script.
        try:
            manifest_path = (
                workspace / "tools" / manifest.name / "manifest.yaml"
            ).resolve()
            manifest_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            entrypoint = manifest.entrypoint.resolve()
            entrypoint_hash = hashlib.sha256(entrypoint.read_bytes()).hexdigest()
            availability = {
                "project_id": project_id,
                "manifest_name": manifest.name,
                "manifest_sha256": manifest_hash,
                "entrypoint": str(entrypoint),
                "entrypoint_sha256": entrypoint_hash,
            }
        except (OSError, ValueError):
            # A definition without an integrity snapshot is not executable;
            # it remains absent from the registry rather than widening to an
            # unproven project script.
            continue
        registry.register(replace(definition, availability=availability))


def _register_cloud_advisor_tool(
    registry: ToolRegistry,
    *,
    config: Any,
) -> None:
    """Register the canonical root-owned Cloud Advisor entrypoint.

    Only the advisory query crosses the model tool schema. Trigger origin and
    automatic-escalation assessment are trusted runtime ContextVars and cannot
    be forged through tool arguments.
    """

    from ..services.cloud_advisor_service import (
        CloudAdvisorCoordinator,
        CloudAdvisorRequest,
        assessment_for_parent_tool_invocation,
        get_cloud_advisor_invocation_context,
    )
    from ..services.cloud_work_service import build_work_brief

    coordinator = CloudAdvisorCoordinator(config)

    async def consult_cloud_advisor(query: str) -> str:
        """Consult the parent-owned read-only Cloud Advisor.

        Args:
            query: The bounded text question or task for external advisory
                analysis. The returned advisory has no execution authority.
        """

        invocation = get_cloud_advisor_invocation_context()
        # A root Main-Agent tool selection is the automatic parent decision.
        # Resolve it to a trusted semantic assessment here, outside the model
        # arguments.  Explicit controller assessments remain authoritative.
        assessment = assessment_for_parent_tool_invocation(invocation)
        result = await coordinator.consult(
            CloudAdvisorRequest(
                query=str(query or ""),
                trigger_origin=invocation.origin,
                assessment=assessment,
            )
        )
        return json.dumps(result.to_dict(), ensure_ascii=False)

    async def request_cloud_work(
        purpose: str,
        output_format: str,
        conditions: str = "",
        materials: str = "",
    ) -> str:
        """クラウドのモデルに、単独で読める依頼書で作業を1件頼む。

        クラウド側は会話履歴・社内の道具・ファイル・DBを一切読めない。会話全文を
        貼らず、必要な事実と抜粋だけを依頼書に書く。戻った成果物はそのまま出さず、
        内容を確かめて回答に組み込む。

        Args:
            purpose: 何を作ってほしいか。何のためのものか。
            output_format: 成果物の形式・分量・言語。
            conditions: 守る条件、前提、してはいけないこと。
            materials: 作業に必要な資料の抜粋。
        """

        try:
            brief = build_work_brief(purpose, output_format, conditions, materials)
        except ValueError as exc:
            return json.dumps(
                {"status": "invalid_request", "detail": str(exc)}, ensure_ascii=False
            )
        invocation = get_cloud_advisor_invocation_context()
        result = await coordinator.consult(
            CloudAdvisorRequest(
                query=brief,
                trigger_origin=invocation.origin,
                assessment=assessment_for_parent_tool_invocation(invocation),
                work=True,
            )
        )
        return json.dumps(result.to_dict(), ensure_ascii=False)

    def register(definition) -> None:
        registry.register(
            replace(
                definition,
                owner="cloud_advisor",
                risk="medium",
                side_effect="external_egress",
                # Privacy review is owned by OutboundPrivacyGateway policy, not
                # generic tool approval (avoiding a duplicate approval dialog).
                requires_approval=False,
                supports_parallel=False,
            )
        )

    # 版の公開面の監査は、関数名を直接包む呼び出しから道具名を読む。
    register(tool_decorator(consult_cloud_advisor))
    register(tool_decorator(request_cloud_work))




def _build_runtime_tool_registry(
    config: Any,
    project_context: dict[str, Any] | None = None,
    *,
    workspace_root: str | os.PathLike[str] | None = None,
    client: Any = None,
    trusted_parent_context: TrustedParentRunContext | None = None,
    qa_browser_capability: Any = None,
    qa_browser_coordinator: Any = None,
) -> ToolRegistry:
    """Build the root runtime registry with direct tools and high-level delegates.

    レジストリはコアと deferred pack のツールを両方保持する。モデルへ実際に
    公開する実効集合は `tool_exposure.filter_tools_for_client()` が
    ロード済み pack にもとづいて絞り込む。`load_tool_pack` メタツールは
    セッション状態を持つクライアント側で `ensure_load_tool_pack_tool()` により登録する。

    ``workspace_root`` は App ツールが使う workspace root。``None`` なら
    ``AOITALK_WORKSPACES_DIR`` 由来の既定 root をここで 1 度だけ解決して渡す。
    解決済みの絶対 path を渡すことで、Tool 経由の App 操作が API 側と別 root の
    ロックを取る（= 排他が壊れる）ことを防ぐ。
    """
    registry = ToolRegistry()
    # Keep the server-resolved object for authorization/contextual gates even
    # when ``include_project_context`` hides it from the model prompt.
    server_project_context = (
        project_context
        if isinstance(project_context, dict)
        else get_runtime_project_context()
    )
    if qa_browser_capability is not None:
        # Parent integrations may pass the capability separately so a fixed
        # provider registry can be rebuilt without storing raw browser state
        # on the LLM client.  Validate and copy only the opaque facade.
        server_project_context = _inject_qa_browser_capability(
            server_project_context,
            qa_browser_capability,
        )
    elif qa_browser_coordinator is not None:
        capability = getattr(qa_browser_coordinator, "capability", None)
        server_project_context = _inject_qa_browser_capability(
            server_project_context,
            capability,
        )
    model_project_context = _model_visible_project_context(
        project_context,
        client=client,
    )

    if config and not _policy_config_bool(_config_get(config, "use_tools", True), default=True):
        return registry

    if config and _policy_config_bool(_config_get(config, "skills.enabled", True), default=True) and invoke_skill is not None:
        registry.register(invoke_skill)

    # Engagement Operations is a direct, ACL-backed root capability.  Register
    # it before the legacy ``not config`` return so providers using the default
    # config still receive the same safe tool surface.
    _register_operations_direct_tools(registry)
    feature_modules.register_tools(registry)
    from ..tools.automation_direct import AUTOMATION_TOOL_DEFINITIONS
    for automation_tool in AUTOMATION_TOOL_DEFINITIONS:
        read_only = automation_tool.name in {"automation_list", "automation_history", "automation_procedures"}
        _register_tool_definition(registry, automation_tool, owner="automation",
                                  side_effect="none" if read_only else "external",
                                  risk="low" if read_only else "medium")

    # edition:personal begin integrations
    from ..tools.event_monitor_roster import build_roster_tools, roster_enabled
    if roster_enabled():
        for roster_tool in build_roster_tools():
            registry.register(roster_tool)
    from ..tools.contact_media_tools import build_contact_media_tools
    for contact_media_tool in build_contact_media_tools():
        registry.register(contact_media_tool)
    # edition:personal end integrations
    # edition:personal begin personal
    from ..tools.personal_health_tools import build_personal_health_tools, personal_health_tools_enabled
    if personal_health_tools_enabled():
        for health_tool in build_personal_health_tools():
            registry.register(health_tool)
    from ..tools.personal_intake_tools import build_personal_intake_tools, personal_intake_tools_enabled
    if personal_intake_tools_enabled():
        for intake_tool in build_personal_intake_tools():
            registry.register(intake_tool)
    # edition:personal end personal

    # Keep deferred App definitions in the provider registry (as other optional
    # packs do), but let the contextual pack gate below decide whether
    # they reach a model payload.  This is required for providers that retain
    # one fixed registry across turns: App context can become active later
    # without rebuilding the provider object.
    if _apps_enabled(config, True):
        from ..services.app_storage import get_workspaces_root

        app_workspace_root = str(get_workspaces_root(workspace_root))
        for app_tool in build_app_tool_definitions(
            server_project_context,
            workspace_root=app_workspace_root,
            deployment_config=config if isinstance(config, dict) else getattr(config, "config", None),
        ):
            registry.register(app_tool)
        _register_managed_tool_direct_tools(
            registry,
            config=config,
            context=server_project_context,
            workspace_root=app_workspace_root,
        )

    if Features.is_enterprise():
        # Project storage remains read-only inside the generic shell.  These
        # dedicated tools are the only runtime bridge that can publish a
        # structured diff, and the service rechecks Project ACL/row lock,
        # quota, managed references and durable idempotency before mutation.
        from ..services.app_storage import get_workspaces_root
        from ..tools.project_storage import build_project_storage_tool_definitions

        project_workspace_root = str(get_workspaces_root(workspace_root))
        for definition in build_project_storage_tool_definitions(
            server_project_context,
            workspace_root=project_workspace_root,
        ):
            registry.register(definition)

    if not config:
        _register_project_workspace_tools(
            registry,
            model_project_context,
            client=client,
        )
        return registry

    # Independent parent-owned capability. It is not a Team/Subagent and is
    # deliberately not added to the Agent capability topology (AgentRevision tool_ids).
    _register_cloud_advisor_tool(
        registry,
        config=config,
    )

    # The retired Team tools are no longer registered. P3-owned delegate
    # registration remains in its neutral path above.

    # Utility lookups are Shared Tools and do not depend on Job Step
    # delegation being enabled.
    _register_utility_direct_tools(registry)
    _register_planning_tools(registry)

    search_enabled = _agent_enabled(config, "search", True)
    if search_enabled:
        _register_search_direct_tools(registry, config=config, client=client)
    _register_session_tools(
        registry,
        config=config,
        search_enabled=search_enabled,
    )
    _register_scoped_memory_tools(registry)
    _register_work_rule_tools(registry, config=config, client=client)

    from ..tools.browser_agent import build_browser_agent_tool, build_dedicated_browser_agent_tool
    registry.register(build_browser_agent_tool(config, client=client))
    from ..services.browser_agent_models import BrowserAgentSettings
    browser_settings = BrowserAgentSettings.from_config(config)
    if browser_settings.enabled and browser_settings.dedicated_enabled:
        registry.register(build_dedicated_browser_agent_tool(config, client=client))
    from ..tools.computer_use import build_computer_observe_tool, build_computer_use_tool
    registry.register(build_computer_observe_tool(config, client=client))
    registry.register(build_computer_use_tool(config, client=client))

    # edition:personal begin media
    # Spotify is a disabled-by-default Shared Integration.  When enabled,
    # expose its direct high-level tools lazily through the ``spotify`` pack;
    # never create an extra Spotify LLM hop.
    if _spotify_integration_enabled(config):
        _register_spotify_direct_tools(registry)
    # edition:personal end media

    if _agent_enabled(config, "filesystem", True):
        _register_filesystem_direct_tools(registry)
        _register_bm25_direct_tools(
            registry,
            # Keep the full server-bound context for authorization even when
            # the model-facing Project Context is intentionally hidden.
            project_context=project_context,
            workspace_root=workspace_root,
        )

    # edition:personal begin media
    if _agent_enabled(config, "media", True):
        _register_delegation_tool(
            registry,
            tool_name="media_assistant",
            description="Delegate image and streaming media work to the media specialist agent.",
            runner=MediaDelegationRunner(config),
            config=config,
            client=client,
            owner="media",
        )
    # edition:personal end media

    if _agent_enabled(config, "project_management", True):
        _register_project_management_direct_tools(
            registry,
            config=config,
        )

    if _agent_enabled(config, "docs", True):
        _register_docs_direct_tools(registry)

    # Block duplicate low-level entrypoints so direct root tools stay the only
    # entrypoint for search, filesystem, and project-management work.
    try:
        blocked_duplicate_tool_names = {
            "filesystem_assistant",
            "project_management_assistant",
            "search_assistant",
        }
        # The persona service already applies the assistant-only public
        # boundary.  Repeat the boundary at registration so a future/custom
        # builder cannot accidentally publish scenario/TRPG/GM bridges to the
        # ordinary Main runtime.  ``allowed_tools`` is intentionally not read
        # here: it belongs to the Character's internal execution policy.
        for tool_def in persona().agent_tools(config):
            availability = getattr(tool_def, "availability", None)
            # Fail closed when a custom/legacy builder does not attach the
            # service's character_type marker.  A missing marker cannot prove
            # that the ToolDefinition belongs to an assistant Character, so it
            # must not cross the ordinary Main runtime boundary.
            if not isinstance(availability, dict):
                continue
            character_type = str(availability.get("character_type") or "").strip().lower()
            if character_type != "assistant":
                continue
            if tool_def.name in blocked_duplicate_tool_names:
                continue
            # Persisted Character allowed_tools values are migrated to logical
            # integration groups.  The old assistant bridge must never
            # reintroduce a hidden LLM path.
            if tool_def.name in _RETIRED_CHARACTER_BRIDGES:
                continue
            if tool_def.name not in registry:
                # `characters` pack から識別できるよう owner を明示する。
                registry.register(replace(tool_def, owner=CHARACTER_TOOL_OWNER))
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "担当エージェントツールの登録に失敗しました", exc_info=True
        )

    _register_project_workspace_tools(
        registry,
        model_project_context,
        client=client,
    )
    return registry


def build_runtime_tool_registry(config: Any, project_context: dict[str, Any] | None = None, **kwargs: Any) -> ToolRegistry:
    """Build a registry whose schemas and retained definitions honor live gates.

    Optional definitions are regenerated on a configuration change, including
    OFF -> ON on the next turn. Project authorization remains request-local in
    tool_exposure; Project metadata never supplies application feature flags.
    """
    client = kwargs.get("client")

    def current_config():
        value = getattr(client, "config", None)
        return config if value is None else value

    def current_project_context():
        from .tool_exposure import _current_project_scope_for_tool
        current = _current_project_scope_for_tool(client)
        # An explicitly empty request must not inherit a constructor Project.
        if current is not None or runtime_project_context_is_bound():
            return current or {}
        return project_context

    def fingerprint():
        value = current_config()
        keys = ("use_tools", "runtime.target_enable_tools", "agents", "skills", "apps", "integrations", "search", "memory", "browser_agent", "cloud_advisor", "mcp_enabled")
        snapshot = [_config_get(value, key) for key in keys]
        snapshot.extend((Features.is_enterprise(), Features.entertainment()))
        context = _model_visible_project_context(current_project_context(), client=client) or {}
        metadata = context.get("metadata") if isinstance(context.get("metadata"), Mapping) else {}
        enabled = _policy_config_bool(context.get("workspace_tools_enabled", metadata.get("workspace_tools_enabled")), default=False)
        snapshot.append((str(context.get("id") or ""), enabled))
        if enabled and not Features.is_enterprise():
            # Recreate schemas after Project option/manifest/entrypoint changes.
            # Paths come only from the canonical workspace and validated loader.
            try:
                from ..services.project_workspace_cleanup import get_project_workspace_path
                from ..services.workspace_tool_runner import load_workspace_tool_manifests

                workspace = get_project_workspace_path(UUID(str(context.get("id") or "")))
                snapshot.append([
                    (item.name,
                     hashlib.sha256((workspace / "tools" / item.name / "manifest.yaml").read_bytes()).hexdigest(),
                     hashlib.sha256(item.entrypoint.read_bytes()).hexdigest())
                    for item in load_workspace_tool_manifests(workspace)
                ])
            except (OSError, ValueError):
                snapshot.append("workspace tools unavailable")
        return hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest()

    def capability_check(definition):
        from .tool_exposure import runtime_tool_capability_status

        return runtime_tool_capability_status(definition, client=client, config=current_config())

    registry = _build_runtime_tool_registry(current_config(), current_project_context(), **kwargs)
    built_names = set(registry.get_names())
    revision = fingerprint()

    def refresh(target):
        nonlocal revision, built_names
        current_revision = fingerprint()
        if current_revision == revision:
            return
        rebuilt = _build_runtime_tool_registry(current_config(), current_project_context(), **kwargs)
        # Provider/plugin additions belong to their own lifecycle. Retain
        # those definitions and gate them using the same current settings.
        extras = [item for name, item in target._tools.items() if name not in built_names and name != "load_tool_pack"]
        definitions = rebuilt.get_all()
        built_names = {item.name for item in definitions}
        replacement = ToolRegistry(capability_check=capability_check)
        for item in (*definitions, *extras):
            replacement.register(item)
        target._tools = replacement._tools
        revision = current_revision
        if client is not None:
            from .tool_packs import ensure_load_tool_pack_tool

            ensure_load_tool_pack_tool(target, client)

    registry.configure_runtime(capability_check=capability_check, refresh=refresh)
    return registry


def build_runtime_tool_registry_for_client(
    builder: Callable[..., ToolRegistry],
    config: Any,
    *,
    client: Any,
) -> ToolRegistry:
    """Invoke a provider's registry builder with its client when supported.

    Provider constructors are occasionally wrapped by integrations/tests with
    a legacy ``builder(config)`` callable.  Keep that compatibility while
    ensuring the real registry builder receives ``client=self`` so direct
    provider calls can honor ``current_include_project_context``.
    """
    try:
        parameters = inspect.signature(builder).parameters.values()
        accepts_client = any(
            parameter.name == "client"
            or parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    except (TypeError, ValueError):
        # C-extension/callable instances may not expose a signature.  Prefer
        # the modern keyword and let a genuine invocation error propagate.
        accepts_client = True
    if accepts_client:
        return builder(config, client=client)
    return builder(config)


# Parent/controller integrations import the lifecycle facade from the runtime
# module alongside ``build_runtime_tool_registry``.  The service itself only
# imports security primitives, so this alias does not create an LLM/runtime
# import cycle; its registry-building method performs a lazy import back here.
from ..services.qa_browser_coordinator import (  # noqa: E402  (late public API)
    QABrowserCoordinator,
    create_qa_browser_coordinator,
    create_qa_browser_runtime,
    open_qa_browser_coordinator,
    start_qa_browser_coordinator,
)
