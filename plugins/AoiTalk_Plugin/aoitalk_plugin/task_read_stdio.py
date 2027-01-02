"""Stdio entry exposing only AoiTalk task reads."""
from __future__ import annotations

import asyncio

from .runtime import prepare_runtime

ALLOWED_TOOLS = frozenset({"aoitalk_tasks_list", "aoitalk_task_read"})


async def restrict_tools(server) -> None:
    names = {tool.name for tool in await server.list_tools()}
    missing = ALLOWED_TOOLS - names
    if missing:
        raise RuntimeError(f"Required task-read tools missing: {', '.join(sorted(missing))}")
    for name in names - ALLOWED_TOOLS:
        server.remove_tool(name)
    if {tool.name for tool in await server.list_tools()} != ALLOWED_TOOLS:
        raise RuntimeError("Failed to restrict task-read tool catalog")


def main() -> None:
    prepare_runtime()
    from .aoitalk_plugin_server import build_mcp_server

    server = build_mcp_server()
    asyncio.run(restrict_tools(server))
    server.run()


if __name__ == "__main__":
    main()
