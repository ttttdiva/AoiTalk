from __future__ import annotations

from src.llm.cli_backends.grok import GrokCLIBackend
from src.llm.cli_backends.base import CLIInvocationOptions
from .cli_base import CLIExecutor


class GrokExecutor(CLIExecutor):
    id = 'grok'
    backend_class = GrokCLIBackend
    tools = 'text_loop'
    quota_scope = 'xai:subscription'
    # Grok backend rejects per-invocation sandbox controls.
    supports_sandbox = False

    def isolated_decision_command(self, backend, attempt, prompt, cwd):
        # Reuse the chat transport's native-tool prohibition. No resumed
        # conversation, additional workspace roots, or automatic approvals.
        backend._active_invocation_options = CLIInvocationOptions(
            model=attempt.route.model, effort=attempt.route.effort, cwd=cwd, ephemeral=True)
        return [*backend.get_cli_command("", disable_native_tools=True),
                "--no-memory", *backend.get_cwd_args(cwd), "--single", *([prompt] if prompt else [])]
