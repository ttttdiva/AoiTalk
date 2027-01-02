"""Fixed read-only commands for a single file in the Pickle Job workspace."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from src.security.agent_run_scope import get_current_run_scope
from src.security.sensitive_files import is_sensitive_relative_path
from src.services.pinned_storage import open_asset
from src.services.storage_io import StorageError
from src.services.storage_roots import StorageRoot, relative_parts
from src.services.turn_context import get_turn_context
from src.tools.core import ToolDefinition, ToolParam


CHECK_TOOL = "check_workspace_file"
CHECKS = ("python_syntax", "json_validate", "sha256")
MAX_INPUT_BYTES = 1024 * 1024

# The child only receives a fixed operation and bounded stdin. No project
# module is imported. Diagnostics omit source text, file names and values.
_CHECK_PROGRAM = """
import hashlib
import json
import sys

check = sys.argv[1]
data = sys.stdin.buffer.read()
try:
    if check == 'python_syntax':
        compile(data, '<input>', 'exec', dont_inherit=True)
    elif check == 'json_validate':
        def invalid_constant(value):
            raise ValueError('non-standard JSON constant')
        json.loads(data, parse_int=str, parse_float=str, parse_constant=invalid_constant)
    elif check == 'sha256':
        print(json.dumps({'sha256': hashlib.sha256(data).hexdigest()}))
except (SyntaxError, ValueError, RecursionError, OverflowError) as exc:
    print(json.dumps({'error': type(exc).__name__, 'line': getattr(exc, 'lineno', None)}))
    sys.exit(1)
"""


def check_workspace_file(check: str, path: str) -> dict:
    if check not in CHECKS:
        raise ValueError("Unknown workspace check")
    scope = get_current_run_scope()
    if scope is None:
        raise ValueError("Workspace check requires an active Job scope")
    root = StorageRoot("job", "Job workspace", str(scope.canonical_root), read_only=True, external=False)
    try:
        parts = relative_parts(path)
        if not parts or is_sensitive_relative_path(path) or any(part.casefold() == ".aoitalk" for part in parts):
            raise ValueError("Workspace check cannot inspect this path")
        scope.assert_read_allowed(root.path.joinpath(*parts))
        # Hold parent and file handles throughout the read, including on Windows.
        with open_asset(root, path) as (source, info):
            if info.st_nlink != 1 or info.st_size > MAX_INPUT_BYTES:
                raise ValueError("Workspace check requires one regular file of at most 1 MiB")
            data = source.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("Workspace check requires a file of at most 1 MiB")
    except (StorageError, OSError) as exc:
        raise ValueError("Workspace file is unavailable or outside the allowed scope") from exc

    from .cli_base import job_temp_dir, release_job_temp_dir

    # Run in the granted workspace, but keep scratch outside its read-only
    # contents. A unique slot also isolates concurrent checks of one Attempt.
    interpreter = Path(sys._base_executable or sys.executable).resolve()
    directory = scope.assert_read_allowed(scope.canonical_root)
    job_id = str(get_turn_context().job_id or scope.run_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        raise ValueError("Invalid workspace check owner")
    slot = uuid4().hex
    scratch = job_temp_dir(job_id, slot)
    scratch.mkdir(parents=True, exist_ok=False)
    try:
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
        env.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
        result = subprocess.run(
            [str(interpreter), "-I", "-S", "-B", "-W", "ignore", "-c", _CHECK_PROGRAM, check],
            cwd=directory, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
    except subprocess.TimeoutExpired:
        return {"success": False, "check": check, "error": "Check timed out"}
    finally:
        release_job_temp_dir(job_id, slot)
    details = json.loads(result.stdout) if result.stdout else {}
    if result.returncode and "error" not in details:
        details["error"] = "Check process failed"
    return {"success": result.returncode == 0, "check": check, "exit_code": result.returncode, **details}


async def _authorized_check(check: str, path: str) -> dict:
    from src.services.agent_authority_guard import guard_agent_tool_call_async
    from src.tools.core import AgentAuthorityDeniedError

    decision = await guard_agent_tool_call_async(
        "read_file", {"path": path}, config=get_turn_context().agent_execution_config,
    )
    if not decision.allowed:
        raise AgentAuthorityDeniedError("read_file", decision)
    return await asyncio.to_thread(check_workspace_file, check, path)


def definition() -> ToolDefinition:
    return ToolDefinition(
        name=CHECK_TOOL, description="Run a fixed local Python syntax check, JSON validation, or SHA-256 on a Job file.",
        parameters=[
            ToolParam("check", "string", "Fixed check to run", enum=list(CHECKS)),
            ToolParam("path", "string", "File relative to the assigned workspace; use / between components (max 1 MiB)."),
        ],
        function=_authorized_check, is_async=True, owner="command_execute",
    )
