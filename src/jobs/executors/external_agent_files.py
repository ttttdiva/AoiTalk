"""File operations for remote workers through the existing Job permission boundary."""
from __future__ import annotations

import json
import re

# edition:personal begin personal-ai
from .pickle_workspace_check import CHECK_TOOL, definition as workspace_check_definition
# edition:personal end personal-ai
# edition:personal begin personal-ai
from .pickle_workspace_tests import SCRIPT_TOOL, TEST_TOOL
# edition:personal end personal-ai
from .tool_bridge import ToolCallOutcome, ToolDenied, build_job_registry, execute_text_call, exposed_tool_names, job_command_backend

READ = frozenset({"read_file", "list_directory"})
WRITE = frozenset({"create_file", "edit_file", "append_to_file"})
FILE_TOOLS = READ | WRITE
WORKSPACE_CHECK_TOOLS: frozenset[str] = frozenset()
SCOPED_WORKERS: frozenset[str] = frozenset()
# edition:personal begin personal-ai
WORKSPACE_CHECK_TOOLS = frozenset({CHECK_TOOL, TEST_TOOL, SCRIPT_TOOL})
SCOPED_WORKERS = frozenset({
    "cue",
    "pickle",
    "gemini_web",
    "muse",
    "claude_duet",
})
# edition:personal end personal-ai


def _allows_workspace_checks(attempt):
    return (
        attempt.route.executor in SCOPED_WORKERS
        and attempt.workspace is not None
        and (attempt.workspace.commands or attempt.workspace.write)
    )


def offered_filesystem_tools(attempt, context):
    if attempt.workspace is None or not attempt.tool_ids:
        return None, []
    registry = build_job_registry(attempt, context)
    allowed = READ | (WRITE if attempt.workspace.write else frozenset())
    grants = exposed_tool_names(attempt.tool_ids)
    # edition:personal begin personal-ai
    if (_allows_workspace_checks(attempt) and "read_file" in grants
            and ({"command_execute", CHECK_TOOL, TEST_TOOL, SCRIPT_TOOL} & set(attempt.tool_ids))):
        registry.register(workspace_check_definition())
        allowed = allowed | {CHECK_TOOL}
        from .pickle_workspace_tests import definition, script_definition, test_runner_ready
        definitions = [factory for name, factory in ((TEST_TOOL, definition), (SCRIPT_TOOL, script_definition))
                       if {"command_execute", name} & set(attempt.tool_ids) and "deny:" + name not in attempt.tool_ids]
        # These fixed helpers deliberately execute in a WSL snapshot. Native
        # Windows workers use execute_command with the host's real dependencies.
        if definitions and job_command_backend(attempt, context) != "native_windows" and test_runner_ready():
            for factory in definitions:
                tool = factory()
                registry.register(tool)
                allowed = allowed | {tool.name}
    # edition:personal end personal-ai
    exposed = set(exposed_tool_names(attempt.tool_ids, registry))
    return registry, [registry.get(n) for n in sorted(allowed & exposed) if registry.get(n)]


def file_request(text: str):
    fence = chr(96) * 3
    text = text.strip().removeprefix(fence + "json").removeprefix(fence).removesuffix(fence).strip()
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        if re.match(r'^\{\s*"file_tool"\s*:', text):
            raise ValueError("Invalid filesystem request") from None
        return None
    if isinstance(value, dict) and "file_tool" in value and set(value) <= {"file_tool", "arguments"}:
        if isinstance(value["file_tool"], str) and isinstance(value.get("arguments"), dict):
            return {"name": value["file_tool"], "args": value["arguments"]}
        raise ValueError("Invalid filesystem request")
    return None


def remote_tool_value(value):
    """Preserve structured tool replies for remote clients."""
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
        if isinstance(decoded, dict):
            return decoded
    return value


def withheld_tool_feedback(outcome: ToolCallOutcome) -> dict:
    """Report a withheld result without hiding whether the tool may have run."""
    return ToolCallOutcome(
        False, error="Outbound policy withheld the tool result",
        executed=outcome.executed, side_effects=outcome.side_effects,
    ).feedback()


async def perform_file_request(registry, tools, attempt, context, call):
    """Resolve remote paths against the same Job scope as other executors."""
    name = call.get("name")
    if name not in {t.name for t in tools}:
        raise ToolDenied("Filesystem tool not granted")
    if name in WORKSPACE_CHECK_TOOLS:
        if not _allows_workspace_checks(attempt):
            raise ToolDenied("Workspace check not granted")
        return await execute_text_call(registry, attempt, call, context)
    if name not in FILE_TOOLS:
        raise ToolDenied("Filesystem tool not granted")
    if name in WRITE and not attempt.workspace.write:
        raise ToolDenied("Workspace is read-only")
    args = dict(call.get("args", {}))
    value = args.get("path", "")
    if not isinstance(value, str) or len(value) > 2048:
        raise ToolDenied("Invalid workspace path")
    from src.security.agent_run_scope import get_current_run_scope
    from .tool_bridge import attempt_workspace_scope

    with attempt_workspace_scope(attempt, context):
        scope = get_current_run_scope()
        try:
            resolved = scope.assert_write_allowed(value or ".") if name in WRITE else scope.assert_read_allowed(value or ".")
        except (PermissionError, ValueError) as exc:
            raise ToolDenied(str(exc)) from exc
    args["path"] = str(resolved)
    return await execute_text_call(registry, attempt, {"name": name, "args": args}, context)
