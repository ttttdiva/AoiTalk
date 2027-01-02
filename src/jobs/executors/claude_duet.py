"""Claude Duet adapter using the owner's dedicated channel."""
from dataclasses import replace

from src.services.claude_duet_transport import owner, owner_allowed, target, transport_ready
from src.services.outbound_privacy_service import redact_secret_for_local_display
from ..types import FailureClass
from .external_agent import ExternalAgentExecutor


class ClaudeDuetExecutor(ExternalAgentExecutor):
    id = "claude_duet"
    direct_gateway_required = True
    default_timeout_seconds = 1800

    def _gateway_tools(self, tools):
        from .worker_native_tools import NATIVE_TOOL_NAMES
        return [tool for tool in tools if tool.name in NATIVE_TOOL_NAMES]

    def capabilities(self, route):
        # The connector exposes a fixed native catalog, without Task or Docs tools.
        return replace(super().capabilities(route), tools="mcp", command_evidence=True, job_tools="workspace",
                       scoped_workspace_write=True, billing="subscription", resumable=True)

    def _target(self):
        return target(self.context.config) if transport_ready(self.context.config) else ""

    def _channel(self, target):
        from src.services.claude_duet_browser_transport import BrowserDuetChannel
        return BrowserDuetChannel(target, observation_owner=owner(self.context.config),
                                  config=self.context.config)

    def _prepare_channel(self, channel, attempt, direct):
        super()._prepare_channel(channel, attempt, direct)
        from src.services.claude_duet_model import normalize
        channel.expected_model = normalize((attempt.route.options.get("ledger") or {}).get("duet_observed_model"))

    async def _run(self, handle, attempt, on_progress, recovering=False):
        if not owner_allowed(self.context.config, attempt.owner_user_id):
            return self._failed(FailureClass.TOOL_DENIED, "Claude Duet is not bound to this Job owner", dict(handle.state))
        return await super()._run(handle, attempt, on_progress, recovering=recovering)

    def _prompt(self, attempt, marker, tools=(), feedback=None, *, direct=False, delivery_suffix=""):
        base=super()._prompt(attempt,marker,tools,feedback,direct=direct,delivery_suffix=delivery_suffix)
        if feedback is not None:
            return base
        documents=[f"[{d.kind}: {d.title}]\n{d.text}" for d in attempt.documents if d.kind!="human_image"]
        if attempt.interrupted_summary:
            documents.append("中断前の状況:\n"+attempt.interrupted_summary)
        if documents:
            base += "\n\n"+redact_secret_for_local_display("\n\n".join(documents))
        return base
