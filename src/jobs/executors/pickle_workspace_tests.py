"""Run selected Python scripts and tests on authorized snapshots in an offline guest."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import threading
import time
from uuid import uuid4

from src.runtime_paths import HOME_ROOT, SOURCE_ROOT
from src.security.agent_run_scope import AgentRunScope, get_current_run_scope
from src.security.sensitive_files import is_sensitive_relative_path
from src.security.wsl_bwrap_backend import get_wsl_bwrap_backend
from src.services.pinned_storage import open_asset
from src.services.storage_roots import StorageRoot, relative_parts
from src.services.turn_context import get_turn_context
from src.tools.core import ToolDefinition, ToolParam

from .cli_base import job_temp_dir, release_job_temp_dir

TEST_TOOL = "run_workspace_tests"
SCRIPT_TOOL = "run_workspace_script"
_MAX_FILES = 32
_MAX_FILE = 1024 * 1024
_MAX_TOTAL = 8 * _MAX_FILE
_WHEEL_DIR = ".aoitalk-test-runtime"
_WHEEL_MANIFEST = SOURCE_ROOT / "resources" / "pickle-test-wheels.json"
_READY_LOCK = threading.Lock()
_READY: dict[tuple[str, str], tuple[float, bool]] = {}

# Load the framework from the guest installation before importing project code.
# unittest's default exit code is zero for an empty suite; report that separately.
_UNITTEST = """
import importlib.util, os, sys, unittest
target = sys.argv[1]
sys.path[:0] = [os.getcwd(), os.path.abspath(os.path.dirname(target))]
name = os.path.splitext(target)[0].replace("/", ".")
spec = importlib.util.spec_from_file_location(name, target)
module = importlib.util.module_from_spec(spec)
sys.modules[name] = module
spec.loader.exec_module(module)
suite = unittest.defaultTestLoader.loadTestsFromModule(module)
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(5 if not result.testsRun else int(not result.wasSuccessful()))
"""
_PYTEST = """
import glob, os, sys
sys.path[:0] = sorted(glob.glob("/workspace/.aoitalk-test-runtime/*.whl"))
try:
    import pytest
except ModuleNotFoundError as error:
    if error.name != "pytest":
        raise
    sys.exit(69)
os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
sys.path.insert(0, os.getcwd())
sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--", sys.argv[1]]))
"""
_PROGRAMS = {"unittest": _UNITTEST, "pytest": _PYTEST}
_SCRIPT = """
import os, runpy, sys
del sys.argv[0]
sys.path[:0] = [os.path.abspath(os.path.dirname(sys.argv[0])), os.getcwd()]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def test_runner_ready() -> bool:
    backend = get_wsl_bwrap_backend(isolate_network=True)
    key = backend.distribution, backend.bwrap_executable
    with _READY_LOCK:
        now = time.monotonic()
        previous = _READY.get(key)
        if previous and now < previous[0]:
            return previous[1]
        ready = backend.is_runtime_ready()
        _READY.clear()
        _READY[key] = (time.monotonic() + 30, ready)
        return ready


def _inputs(entry_file: str, support_files: list[str] | None) -> list[str]:
    if support_files is None:
        support_files = []
    if not isinstance(support_files, list) or len(support_files) >= _MAX_FILES:
        raise ValueError("At most 31 support files may accompany one Python file")
    names: list[str] = []
    seen: set[str] = set()
    for name in (entry_file, *support_files):
        if not isinstance(name, str) or len(name) > 512:
            raise ValueError("Expected a relative workspace file name")
        parts = relative_parts(name)
        if (not parts or is_sensitive_relative_path(name)
                or parts[0].casefold() == _WHEEL_DIR
                or any(p.casefold() in {".git", ".aoitalk"} for p in parts)):
            raise ValueError("A selected workspace input is not available")
        normalized = "/".join(parts)
        if normalized.casefold() in seen:
            raise ValueError("Duplicate workspace input")
        seen.add(normalized.casefold())
        names.append(normalized)
    if not names[0].endswith(".py"):
        raise ValueError("Select a Python file")
    return names


def _stage_pytest_runtime(snapshot: Path) -> None:
    """Copy a complete pinned wheel set if deployed. Otherwise use the guest system pytest."""
    cache_value = os.environ.get("AOITALK_PICKLE_PYTEST_WHEEL_DIR")
    cache = Path(cache_value) if cache_value else HOME_ROOT / "cache/pickle-test-wheels/v1"
    if not cache.exists():
        return
    manifest = json.loads(_WHEEL_MANIFEST.read_text(encoding="utf-8"))
    wheels = manifest["wheels"]
    if manifest.get("version") != 1 or not isinstance(wheels, dict) or not 1 <= len(wheels) <= 16:
        raise ValueError("Invalid trusted Python test runtime manifest")
    runtime = snapshot / _WHEEL_DIR
    runtime.mkdir()
    for name, digest in wheels.items():
        if (not re.fullmatch(r"[A-Za-z0-9_.+\-]+\.whl", name)
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError("Invalid trusted Python test runtime manifest")
        with (cache / name).open("rb") as wheel:
            data = wheel.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Python test runtime wheel failed integrity verification")
        (runtime / name).write_bytes(data)


def _measure(scope: AgentRunScope, job_id: str, framework: str, names: list[str],
             arguments: list[str]) -> dict:
    from src.services.storage_io import StorageError

    slot = uuid4().hex
    scratch = job_temp_dir(job_id, slot)
    scratch.mkdir(parents=True, exist_ok=False)
    try:
        source_root = StorageRoot("job", "Job workspace", str(scope.canonical_root), read_only=True, external=False)
        snapshot = scratch / "inputs"
        snapshot.mkdir()
        total = 0
        for name in names:
            scope.assert_read_allowed(source_root.path / name)
            # Hold the source and ancestor handles; never follow an alias into another tree.
            with open_asset(source_root, name) as (stream, info):
                if info.st_nlink != 1 or info.st_size > _MAX_FILE:
                    raise ValueError("Workspace inputs must be single regular files of at most 1 MiB")
                data = stream.read(_MAX_FILE + 1)
            total += len(data)
            if len(data) > _MAX_FILE or total > _MAX_TOTAL:
                raise ValueError("Workspace inputs exceed their byte limit")
            destination = snapshot / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as output:
                output.write(data)

        if framework == "pytest":
            _stage_pytest_runtime(snapshot)
        guest_scope = AgentRunScope.for_repository(
            snapshot, run_id=scope.run_id, workspace_access_level="read", backend_kind="wsl_bwrap"
        )
        program = _SCRIPT if framework == "python" else _PROGRAMS[framework]
        command = ("ulimit -t 25 && ulimit -v 786432 && ulimit -u 64 && ulimit -f 8192 && exec "
                   + shlex.join(["/usr/bin/python3", "-I", "-B", "-c", program, names[0], *arguments]))
        result = get_wsl_bwrap_backend(isolate_network=True).run(guest_scope, command, cwd=snapshot, timeout=30)
        if framework == "python":
            # Keep both streams in the response. Reserve enough space for JSON
            # escaping and for the surrounding external-agent feedback envelope.
            limit = 1500
            stdout, stderr = result.stdout[-limit:], result.stderr[-limit:]
            while len(json.dumps([stdout, stderr], ensure_ascii=False)) > 4500:
                stdout, stderr = stdout[len(stdout) // 3:], stderr[len(stderr) // 3:]
            response = {"success": result.success and not result.timed_out,
                        "exit_code": result.return_code, "stdout": stdout, "stderr": stderr,
                        "stdout_truncated": len(stdout) < len(result.stdout),
                        "stderr_truncated": len(stderr) < len(result.stderr)}
            if result.timed_out:
                response.update(error="Script timed out", timed_out=True)
            elif not result.success and result.return_code == 0:
                response.update(error="Isolated script process could not start or finish", exit_code=None)
            return response
        if result.timed_out:
            return {"success": False, "framework": framework, "error": "Test timed out"}
        if not result.success and result.return_code == 0:
            return {"success": False, "framework": framework, "error": "Isolated test process could not start"}
        if result.return_code in {5, 69}:
            error = "No tests collected" if result.return_code == 5 else "Guest test framework is unavailable"
            return {"success": False, "framework": framework, "exit_code": result.return_code, "error": error}
        output = (result.stdout + "\n" + result.stderr).strip()
        return {"success": result.success, "framework": framework, "exit_code": result.return_code,
                "output": output[-3000:], "output_truncated": len(output) > 3000}
    except (StorageError, OSError) as exc:
        raise ValueError("Selected workspace inputs or isolated runner are unavailable") from exc
    finally:
        release_job_temp_dir(job_id, slot)


async def _run_selected(framework: str, entry: str, support_files: list[str] | None,
                        arguments: list[str]) -> dict:
    from src.services.agent_authority_guard import guard_agent_tool_call_async

    scope = get_current_run_scope()
    turn = get_turn_context()
    if (scope is None or scope.backend_kind != "wsl_bwrap" or not turn.agent_execution_binding or not turn.job_id
            or not turn.attempt_id or scope.run_id != str(turn.attempt_id)):
        raise ValueError("An authorized scoped Job attempt is required")
    names = _inputs(entry, support_files)
    for name in names:
        path = scope.assert_read_allowed(scope.canonical_root / name)
        decision = await guard_agent_tool_call_async("read_file", {"path": str(path)}, config=turn.agent_execution_config)
        if not decision.allowed:
            raise ValueError("A selected input is outside the Job read grant")
    if not await asyncio.to_thread(test_runner_ready):
        return {"success": False, "framework": framework, "error": "Offline WSL Python runner unavailable"}
    return await asyncio.to_thread(_measure, scope, str(turn.job_id), framework, names, arguments)


async def run_workspace_tests(framework: str, test_file: str, support_files: list[str] | None = None) -> dict:
    if framework not in _PROGRAMS:
        raise ValueError("Unknown Python test framework")
    return await _run_selected(framework, test_file, support_files, [])


async def run_workspace_script(script_file: str, arguments: list[str] | None = None,
                               support_files: list[str] | None = None) -> dict:
    argv = [] if arguments is None else arguments
    if (not isinstance(argv, list) or len(argv) > 32
            or any(not isinstance(arg, str) or len(arg) > 1024 or "\x00" in arg for arg in argv)
            or sum(map(len, argv)) > 4096):
        raise ValueError("Expected up to 32 literal arguments of at most 1024 characters each and 4096 in total")
    return await _run_selected("python", script_file, support_files, list(argv))


def script_definition() -> ToolDefinition:
    return ToolDefinition(
        name=SCRIPT_TOOL, owner="command_execute", is_async=True,
        description="Run an existing workspace Python script in the offline, read-only guest; return stdout, stderr and exit code.",
        parameters=[
            ToolParam("script_file", "string", "Relative path to the .py script to run"),
            ToolParam("arguments", "array", "Literal command-line arguments for the script, in order.",
                      required=False, schema={"type": "array", "items": {"type": "string"}, "maxItems": 32}),
            ToolParam("support_files", "array", "Relative paths to inputs or imported source files to copy into the guest.",
                      required=False, schema={"type": "array", "items": {"type": "string"}, "maxItems": 31}),
        ],
        function=run_workspace_script,
    )


def definition() -> ToolDefinition:
    return ToolDefinition(
        name=TEST_TOOL, owner="command_execute", is_async=True,
        description="Run one Python test file with explicitly selected workspace inputs in a read-only offline Linux guest.",
        parameters=[
            ToolParam("framework", "string", "Installed guest Python test framework", enum=["unittest", "pytest"]),
            ToolParam("test_file", "string", "Relative path to one Python test file"),
            ToolParam("support_files", "array", "Additional relative file paths needed for imports or fixtures (up to 31).",
                      required=False, schema={"type": "array", "items": {"type": "string"}}),
        ],
        function=run_workspace_tests,
    )
