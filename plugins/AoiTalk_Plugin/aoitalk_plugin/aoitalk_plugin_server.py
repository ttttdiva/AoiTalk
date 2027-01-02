"""MCP surface for the AoiTalk plugin; deliberately independent of server.py."""
from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import Sequence
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import aoitalk, aoitalk_auth, aoitalk_chats, aoitalk_cli_sessions, aoitalk_manage
from .aoitalk_cli_session_schema import structured_cli_session_tool
from .telemetry import ToolTelemetryMiddleware, instrument_tool
from .runtime import prepare_runtime


class AoiTalkServer(MCPServer):
    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError:
            # Preserve validation and execution errors for registered tools.
            if any(tool.name == name for tool in await self.list_tools()):
                raise
            if name.startswith("aoitalk_clip_"):
                raise ToolError(aoitalk.CLIP_MIGRATION) from None
            raise ToolError("指定したツールはありません。tools/list で現在のツール名を確認してください。") from None


@asynccontextmanager
async def lifespan(server):
    await aoitalk_auth.activate()
    try:
        yield {}
    finally:
        await aoitalk_auth.deactivate()


def build_mcp_server(*, auth_server_provider: Any = None, token_verifier: Any = None,
                     auth: Any = None, extensions: Sequence[Any] = (),
                     middleware: Sequence[Any] = (), include_openai_attachment: bool = True) -> MCPServer:
    """Build an AoiTalk server with the established catalog and wrappers.

    The canonical module-level server calls this with no auth or extensions,
    preserving the stdio/Tunnel surface. Optional HTTP compositions call the
    same builder with their explicitly injected verifier and extension so a
    second server can be constructed without mutating the canonical one.
    """
    server = AoiTalkServer(
        "AoiTalk Plugin",
        title="AoiTalk management and Agent tools",
        description="Dedicated MCP tools for AoiTalk clips, tasks, Docs, Knowledge, API Agents and CLI sessions.",
        instructions=(
            "Use aoitalk_intake_targets to inspect clip destinations and aoitalk_intake_submit to save clips. "
            "Use AoiTalk-specific tools for AoiTalk records. Task and work chat mutations require a caller-held operation_id. "
            "After an uncertain write, inspect its status and retry only with the same identifier and identical arguments."
        ),
        auth_server_provider=auth_server_provider,
        token_verifier=token_verifier,
        auth=auth,
        extensions=extensions,
        lifespan=lifespan,
        middleware=[ToolTelemetryMiddleware(), *middleware],
    )

    # Personal Clip Intake single-entry tools (replaces legacy Docs ClipIngest v5).
    for function in aoitalk.TOOLS:
        read_only = function in aoitalk.READ_ONLY_TOOLS
        _register_on(server, function, read_only=read_only, destructive=not read_only,
                     idempotent=True)

    for function in aoitalk_chats.TOOLS:
        read_only = function in aoitalk_chats.READ_ONLY_TOOLS
        _register_on(server, function, read_only=read_only, destructive=not read_only,
                     idempotent=function not in aoitalk_chats.NON_IDEMPOTENT_TOOLS, open_world=not read_only)

    for function in aoitalk_cli_sessions.TOOLS:
        read_only = function in aoitalk_cli_sessions.READ_ONLY_TOOLS
        # reconnect is a real read-only observation and retains its established annotation.
        _register_on(server, function, read_only=read_only, destructive=not read_only,
                     open_world=not read_only,
                     wrapper=structured_cli_session_tool)

    for function in aoitalk_manage.TOOLS:
        read_only = function in aoitalk_manage.READ_ONLY_TOOLS
        is_prepare = function is aoitalk_manage.aoitalk_docs_prepare_edit
        _register_on(server, function, read_only=read_only and not is_prepare,
                     destructive=function is aoitalk_manage.aoitalk_docs_mutate
                     or function in {aoitalk_manage.aoitalk_task_create,
                                     aoitalk_manage.aoitalk_task_update,
                                     aoitalk_manage.aoitalk_task_delete,
                                     aoitalk_manage.aoitalk_task_restore},
                     idempotent=True)
    return server


def _register_on(server: MCPServer, function: Any, *, read_only: bool, destructive: bool = False,
                 idempotent: bool = True, open_world: bool = True, wrapper=None, meta=None) -> None:
    target = instrument_tool(function)
    if wrapper is not None:
        target = wrapper(target)
    server.tool(meta=meta, annotations=ToolAnnotations(
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    ))(target)


mcp = build_mcp_server()


def main() -> None:
    # Defense in depth for direct console/module entry as well as stdio entry.
    prepare_runtime()
    mcp.run()


if __name__ == "__main__":
    main()
