"""The AoiTalk tools lent to one CLI attempt, as an MCP server of that attempt.

It knows nothing of AoiTalk: the broker of the running server lists the tools and runs them, and its
lease ends with the attempt.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
import uuid

if __name__ == "__main__":
    from src.mcp_logging import configure_logging
    configure_logging("lent-tools")

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .executors.result_submission import JOB_BROKER_PORT, LENT_TOKEN_ENV

_TIMEOUT = 120
#: Nearly every turn uses them.
_ALWAYS = ("chat", "chats")


def ask(port: int, token: str, **payload: Any) -> dict[str, Any]:
    body = json.dumps({"token": token, **payload}, ensure_ascii=False, allow_nan=False).encode("utf-8")
    request = Request(f"http://127.0.0.1:{port}/job", body, {"Content-Type": "application/json"}, method="POST")
    try:
        # The token must never be routed via a proxy.
        with build_opener(ProxyHandler({})).open(request, timeout=_TIMEOUT) as response:
            return json.loads(response.read())
    except HTTPError as exc:
        return {"success": False, "executed": False, "error": f"AoiTalk refused the request ({exc.code})"}
    except (URLError, OSError, ValueError):
        return {"success": False, "executed": None, "error": "AoiTalk did not answer. Check the state before repeating the operation."}


def build_server(port: int, token: str) -> Server:
    server = Server("aoitalk")

    @server.list_tools()
    async def tools() -> list[types.Tool]:
        found = await asyncio.to_thread(ask, port, token, action="list")
        # Claude Code reads the description of any other tool only when it needs that tool.
        return [types.Tool(name=tool["name"], description=tool.get("description") or "", inputSchema=tool["inputSchema"],
                           **({"_meta": {"anthropic/alwaysLoad": True}} if tool["name"] in _ALWAYS else {}))
                for tool in found.get("tools", ())]

    @server.call_tool(validate_input=False)
    async def call(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        # One call of the CLI is one operation. It is never sent twice from here.
        result = await asyncio.to_thread(ask, port, token, action="call", name=name, arguments=arguments or {},
                                         request_id=uuid.uuid4().hex)
        return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]

    return server


async def serve(port: int, token: str) -> None:
    server = build_server(port, token)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=JOB_BROKER_PORT)
    asyncio.run(serve(parser.parse_args().port, os.environ.get(LENT_TOKEN_ENV, "")))
