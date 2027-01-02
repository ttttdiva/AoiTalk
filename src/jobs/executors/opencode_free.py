from __future__ import annotations

from dataclasses import replace

from src.llm.cli_backends.opencode_free import OpenCodeFreeCLIBackend, available, MODELS
from src.jobs.types import AttemptResult, FailureClass, SideEffects, Usage
from .cli_base import CLIExecutor

#: What the CLI's own tools do in a folder it may only read.
_OWN_LOOK = frozenset({"workspace_read", "web_read", "read_file", "list_directory", "search_files"})


class OpenCodeFreeExecutor(CLIExecutor):
    """The official CLI in the card's folder, with its own files, shell and web, and its own conversation."""

    id = "opencode_free"
    backend_class = OpenCodeFreeCLIBackend
    tools = "text_loop"
    quota_scope = "opencode:free"
    supports_sandbox = True  # Without permission to write, the runner lets it only look.

    def capabilities(self, route):
        return replace(super().capabilities(route), billing="free")

    def isolated_decision_command(self, backend, attempt, prompt, cwd):
        return backend.get_cli_command(prompt)

    def _command(self, backend, attempt, prompt, session_id, resume, extra_args):
        backend._active_invocation_options = self._options(attempt, session_id, resume)  # With the owner's own profile folders.
        return [*backend.get_cli_command(prompt), "--here", *(["--work"] if self._native_shell_enabled(attempt) else []),
                *(["--session", session_id] if resume and session_id else [])]

    async def _run_loop(self, handle, attempt, on_progress, resume):
        if attempt.workspace and not attempt.workspace.write:
            attempt = replace(attempt, tool_ids=tuple(name for name in attempt.tool_ids if name not in _OWN_LOOK))
        return await super()._run_loop(handle, attempt, on_progress, resume)

    async def _run(self, handle, attempt, on_progress, resume):
        if attempt.route.model not in MODELS or not available(getattr(self.context, "config", None)):
            return AttemptResult("failed", "", None, (), Usage.known_zero(provider=self.id),
                                 SideEffects.NONE, FailureClass.UNAVAILABLE, "OpenCode free model is unavailable")
        return await super()._run(handle, attempt, on_progress, resume)
