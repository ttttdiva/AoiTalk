"""AoiTalk endpoint for a live Job.

MCP discovery is intentionally public; neither tool can operate on a PC
without a short-lived credential for an active Job. The gateway never exposes
its full administrative tools on this route, and does not retain Job tokens.
"""
from __future__ import annotations

import argparse
import json
import re
from typing import Any

import httpx
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

PREFIX = "/aoitalk-worker"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
BROKER = "http://127.0.0.1:8769/job"


async def forward(token: str, payload: dict[str, Any]) -> tuple[int, dict]:
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        return 401, {"success": False, "error": "A live Job token is required",
                     "executed": False, "side_effects": "none"}
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(100, connect=3)) as client:
            response = await client.post(BROKER, json={**payload, "token": token})
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("Invalid response")
        return response.status_code, result
    except (httpx.HTTPError, ValueError):
        return 503, {"success": False, "error": "Job broker unavailable or response lost; reuse the identical request_id to reconcile",
                     "executed": None, "side_effects": "unknown"}


def register_job_tools(mcp):
    """Reuse native Job tools in the authenticated provider connectors."""
    @mcp.tool()
    async def list_job_tools(job_token: str) -> dict[str, Any]:
        """List the actual workspace tools, arguments and current Job scope."""
        _, result = await forward(job_token, {"action": "list"})
        return result

    @mcp.tool()
    async def call_job_tool(job_token: str, name: str, arguments: dict[str, Any], request_id: str) -> dict[str, Any]:
        """Execute a granted tool on the Windows Job host. Use a unique request_id per operation; repeat the same ID and arguments only to reconcile an uncertain response."""
        _, result = await forward(job_token, {"action": "call", "name": name,
                                              "arguments": arguments, "request_id": request_id})
        return result


def build_app():
    mcp = MCPServer("AoiTalk Job Gateway", instructions=(
        "Operate only on the currently assigned AoiTalk Job using its temporary job_token. "
        "Use the native, individually named tools with the assigned scope_token. "
        "Each call must use a unique operation_id; repeat it only to reconcile a lost response. "
        "The legacy list_job_tools and call_job_tool are for older clients. Never store the token."
    ))

    register_job_tools(mcp)  # existing connector compatibility
    from .worker_native_tools import register_native_tools
    register_native_tools(mcp, forward)
    inner = mcp.streamable_http_app(
        streamable_http_path=PREFIX + "/mcp", json_response=True, stateless_http=True,
        host="127.0.0.1",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def app(scope, receive, send):
        if scope.get("type") != "http":
            return await inner(scope, receive, send)
        path = scope.get("path")
        if path == PREFIX + "/mcp":
            async def no_transform(message):
                if message.get("type") == "http.response.start":
                    headers = [(k, v) for k, v in message.get("headers", ()) if k.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-store, no-transform"))
                    message = {**message, "headers": headers}
                await send(message)
            return await inner(scope, receive, no_transform)
        status = 404
        data = {"error": "not found"}
        if path == PREFIX + "/health" and scope.get("method") == "GET":
            status, data = 200, {"service": "aoitalk-worker-gateway", "ready": True}
        elif path == PREFIX + "/api":
            if scope.get("method") != "POST":
                status, data = 405, {"error": "POST required"}
            else:
                headers = [v for k, v in scope.get("headers", ()) if k.lower() == b"authorization"]
                auth = headers[0].decode("ascii", "ignore") if len(headers) == 1 else ""
                token = auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else ""
                if not TOKEN.fullmatch(token):
                    status, data = 401, {"error": "A live Job Bearer token is required"}
                else:
                    request = Request(scope, receive)
                    try:
                        buf = bytearray()
                        async for chunk in request.stream():
                            buf.extend(chunk)
                            if len(buf) > 2 * 1024 * 1024:
                                raise ValueError("request too large")
                        payload = json.loads(buf)
                        if not isinstance(payload, dict):
                            raise ValueError("Expected object")
                    except (ValueError, TypeError):
                        status, data = 400, {"error": "Invalid request body"}
                    else:
                        status, data = await forward(token, payload)
        return await JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store, no-transform"})(scope, receive, send)

    return app


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8768)
    args = p.parse_args()
    if not 1 <= args.port <= 65535:
        p.error("invalid port")
    from src.mcp_logging import configure_logging
    configure_logging("worker", http=True)
    import uvicorn
    uvicorn.run(build_app(), host="127.0.0.1", port=args.port, access_log=False, log_config=None, log_level="warning")


if __name__ == "__main__":
    main()
