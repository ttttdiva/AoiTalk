"""Resolve a command backend for an existing run scope."""
from __future__ import annotations

from pathlib import Path
from typing import Any

def resolve_scoped_backend(scope: Any, cwd: Path) -> tuple[Any, Path] | str:
    """Validate the server-selected scoped process backend before spawning.

    ``AgentRunScope`` is a context authority, not a hint.  Once present, a
    runner must use its selected backend or deny execution; it must never
    fall back from WSL2/bubblewrap to a host process.
    """

    try:
        from .agent_run_scope import AgentRunScope
    except Exception as exc:  # pragma: no cover - defensive stripped builds
        return f"scoped execution denied: sandbox backend unavailable ({exc})"

    if not isinstance(scope, AgentRunScope):
        return "scoped execution denied: invalid AgentRunScope"

    try:
        safe_cwd = scope.assert_command_cwd_allowed(cwd)
        backend_kind = scope.backend_kind
        if backend_kind == "native_windows":
            return "native_windows", Path(safe_cwd)
        if backend_kind != "wsl_bwrap":
            raise RuntimeError("scoped command backend is unavailable")
        from .wsl_bwrap_backend import (
            WslBwrapError,
            get_wsl_bwrap_backend,
        )

        backend = get_wsl_bwrap_backend()
        if not bool(getattr(backend, "file_scoped", False)):
            raise WslBwrapError("configured backend is not file-scoped")
        is_available = getattr(backend, "is_available", None)
        if not callable(is_available) or not bool(is_available()):
            raise WslBwrapError(
                "file-scoped WSL2/bubblewrap backend is unavailable"
            )
        is_runtime_ready = getattr(backend, "is_runtime_ready", None)
        if not callable(is_runtime_ready) or not bool(is_runtime_ready()):
            raise WslBwrapError(
                "file-scoped WSL2/bubblewrap runtime smoke is unavailable"
            )
        spawn = getattr(backend, "spawn", None)
        if not callable(spawn):
            raise WslBwrapError("configured backend cannot spawn scoped processes")
        return backend, Path(safe_cwd)
    except Exception as exc:
        return f"scoped execution denied: {exc}"


