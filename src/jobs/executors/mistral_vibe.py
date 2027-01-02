from __future__ import annotations

from src.llm.cli_backends.mistral_vibe import MistralVibeCLIBackend, available
from src.jobs.types import AttemptResult, FailureClass, SideEffects, Usage
from .cli_base import CLIExecutor


class MistralVibeExecutor(CLIExecutor):
    id = "mistral_vibe"
    backend_class = MistralVibeCLIBackend
    tools = "text_loop"
    quota_scope = "mistral:vibe_subscription"
    supports_resume = False
    supports_sandbox = False
    isolated_cli = True  # Vibe has no tools, only the Job text loop does.

    def _native_shell_enabled(self, attempt):
        # Vibe runs with --disabled-tools "*" even on a command-capable workspace.
        return False

    async def _run(self, handle, attempt, on_progress, resume):
        if not available(getattr(self.context, 'config', None)):
            return AttemptResult("failed", "", None, (), Usage.known_zero(provider=self.id),
                                 SideEffects.NONE, FailureClass.UNAVAILABLE,
                                 "Vibe account sign-in / included usage enablement required")
        return await super()._run(handle, attempt, on_progress, resume)
