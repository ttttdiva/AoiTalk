"""Read-only Mistral Pro onboarding probe. Does not generate model output or enable routing."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.request

API_ROOT = "https://api.mistral.ai"
EXPECTED_MODELS = ("deepseek-v4-1-flash-1017", "zai-glm-5-3-flash")
MAX_BYTES = 2 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(key, path, payload=None):
    if path not in {"/v1/models", "/mcp"}:
        raise ValueError("Unexpected endpoint")
    if path == "/mcp" and (not isinstance(payload, dict) or payload.get("method") != "tools/list"):
        raise ValueError("Only read-only tools/list is supported")
    request = urllib.request.Request(
        API_ROOT + path,
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key,
                 "Accept": "application/json, text/event-stream",
                 "Content-Type": "application/json"},
    )
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Response too large")
        return decode_response(raw, response.headers.get("Content-Type", ""))


def decode_response(raw, content_type):
    body = raw.decode("utf-8")
    if "text/event-stream" not in content_type.lower():
        return json.loads(body)
    for block in body.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip(" ") for line in block.splitlines()
                         if line.startswith("data:"))
        if data:
            event = json.loads(data)
            if isinstance(event, dict) and ("result" in event or "error" in event):
                return event
    raise ValueError("No JSON-RPC result in MCP stream")


def inspect_account(key, requester=request_json):
    models = requester(key, "/v1/models")
    rpc = requester(key, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    if "error" in rpc or not isinstance(rpc.get("result"), dict):
        raise ValueError("MCP tools/list failed")
    result = rpc["result"]
    ids = {m.get("id") for m in models.get("data", []) if isinstance(m, dict)}
    tools = []
    for tool in result.get("tools", []):
        if not isinstance(tool, dict):
            continue
        name = str(tool.get("name", ""))
        description = str(tool.get("description", ""))
        if any(word in (name + " " + description).lower()
               for word in ("billing", "budget", "pay-as-you-go", "allowance", "subscription")):
            tools.append({"name": name, "description": description,
                          "inputSchema": tool.get("inputSchema", {}),
                          "annotations": tool.get("annotations", {})})
    return {"models": {m: m in ids for m in EXPECTED_MODELS},
            "billing_tools": tools, "tool_list_has_more": bool(result.get("nextCursor")),
            "routing_activated": False,
            "next": "Confirm included API/Vibe balances, reset dates and PAYG OFF in Admin > Subscription. Tool schemas alone do not prove credit."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt-key", action="store_true", help="Enter the dedicated Studio API key privately")
    parser.add_argument("--usage", action="store_true", help="Read provider-side API/Vibe allowance (no inference)")
    args = parser.parse_args()
    from pathlib import Path
    from dotenv import load_dotenv
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    load_dotenv(root / ".env", override=False)
    key = (os.getenv("MISTRAL_FREE_API_KEY") or os.getenv("MISTRAL_API_KEY", "")).strip()
    if not key and args.prompt_key:
        key = getpass.getpass("Mistral Studio API key: ").strip()
    if not key:
        print("MISTRAL_API_KEY is not configured; no requests sent.", file=sys.stderr)
        return 2
    try:
        result = inspect_account(key)
        if args.usage:
            import asyncio
            from src.services.mistral_quota import fetch_usage, included_api_budget
            observation = asyncio.run(fetch_usage(key))
            result["provider_usage"] = observation
            result["recognized_included_api"] = included_api_budget(observation)
    except urllib.error.HTTPError as exc:
        print(f"Mistral rejected the read-only probe: HTTP {exc.code}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Mistral probe failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2).replace(key, "[redacted]"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
