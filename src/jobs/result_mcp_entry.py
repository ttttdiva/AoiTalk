"""A native MCP adapter for the attempt-local result submission endpoint."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from typing import Any
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError, URLError

if __name__ == "__main__":
    from src.mcp_logging import configure_logging
    configure_logging("result")

from mcp.server.fastmcp import FastMCP

from .executors.result_submission import JOB_BROKER_PORT, TOKEN_ENV, TOOL_NAME

# Keep the stdio server independent of the host's tool registry, services
# and model clients. Connecting must not require importing the application.
_PORT = JOB_BROKER_PORT


def submit_result(token: str, result: dict[str, Any]) -> dict:
    if not token:
        return {"success": False, "error": "Result submission is not authorized"}
    body = json.dumps({"token": token, "action": "submit_result", "result": result},
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    request = Request(f"http://127.0.0.1:{_PORT}/job", body, {"Content-Type": "application/json"}, method="POST")
    try:
        # The token must never be routed via a proxy.
        with build_opener(ProxyHandler({})).open(request, timeout=15) as response:
            return json.loads(response.read(8192))
    except (HTTPError, URLError, OSError, ValueError):
        return {"success": False, "error": "Result submission endpoint did not accept the request"}


def build_server(token: str) -> FastMCP:
    server = FastMCP("aoitalk-result")

    async def submit_job_result(result: dict[str, Any]) -> dict:
        return await asyncio.to_thread(submit_result, token, result)

    server.add_tool(submit_job_result, name=TOOL_NAME,
                    description="Submit the assigned structured result for controller validation, not a domain write.")
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=JOB_BROKER_PORT)
    _PORT = parser.parse_args().port
    build_server(os.environ.get(TOKEN_ENV, "")).run(transport="stdio")
