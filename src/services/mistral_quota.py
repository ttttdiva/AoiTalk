"""Mistral Studio read-only subscription / catalog observation.

Do not equate a successful /models response with a paid subscription or
an included inference allowance. The official MCP tool get_usage_limits
is the source of provider-side plan/allowance evidence.
"""
from __future__ import annotations

import json
from collections.abc import Mapping

import httpx

BASE_URL = "https://api.mistral.ai/v1"
MCP_URL = "https://api.mistral.ai/mcp"
SOURCE = "Mistral Studio MCP get_usage_limits"


def usage_request():
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "get_usage_limits", "arguments": {}}}


def decode_rpc(raw: bytes, content_type: str) -> dict:
    text = raw.decode("utf-8")
    if "text/event-stream" not in content_type.casefold():
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
        raise ValueError("Invalid JSON-RPC response")
    for block in text.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip(" ") for line in block.splitlines()
                         if line.startswith("data:"))
        if not data:
            continue
        obj = json.loads(data)
        if isinstance(obj, dict) and ("result" in obj or "error" in obj):
            return obj
    raise ValueError("Missing MCP result")


def extract_usage(rpc: Mapping) -> dict:
    result = rpc.get("result")
    if rpc.get("error") or not isinstance(result, Mapping) or result.get("isError"):
        raise ValueError("Mistral billing observation unavailable")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for part in result.get("content", []):
        if isinstance(part, Mapping) and part.get("type") == "text":
            try:
                obj = json.loads(part.get("text", ""))
            except (ValueError, TypeError):
                continue
            if isinstance(obj, dict):
                return obj
    raise ValueError("Mistral billing result is not structured JSON")


async def fetch_usage(api_key: str, *, transport=None) -> dict:
    """Only a documented read-only MCP call, no generation or billing writes."""
    if not api_key:
        raise ValueError("Mistral API key is not configured")
    async with httpx.AsyncClient(
        transport=transport, follow_redirects=False, timeout=15.0,
    ) as client:
        response = await client.post(
            MCP_URL, json=usage_request(),
            headers={"Authorization": "Bearer " + api_key,
                     "Accept": "application/json, text/event-stream"},
        )
        response.raise_for_status()
        return extract_usage(decode_rpc(response.content, response.headers.get("Content-Type", "")))


def included_api_budget(observation: Mapping) -> dict | None:
    """Recognize only explicit plan + API balance + exhaustion policy.

    The live response shape still has to be verified on a subscribed account.
    An unknown or ambiguous payload never enables generation.
    No allowance amount, period, plan or PAYG state is inferred.
    """
    plan = observation.get("plan")
    if isinstance(plan, Mapping):
        plan = plan.get("name")
    if not isinstance(plan, str) or plan.strip().casefold() not in {"pro", "education", "team"}:
        return None
    containers = [observation]
    for key in ("included_monthly_usage", "included_monthly_budgets", "budgets", "included_usage"):
        value = observation.get(key)
        if isinstance(value, Mapping):
            containers.append(value)
    matches = [container[key] for container in containers for key in ("api", "api_budget")
               if isinstance(container.get(key), Mapping)]
    if len(matches) != 1:
        return None
    api = matches[0]
    policy = api.get("when_exhausted")
    if policy not in {"stop", "blocked", "stop_until_reset", "stop_until_next_billing_period"}:
        return None
    amount = api.get("remaining_usd")
    if type(amount) not in (int, float):
        return None
    import math
    if not math.isfinite(amount) or amount <= 0:
        return None
    return {"plan": plan, "remaining_usd": amount, "when_exhausted": policy}


def usage_window(observation: Mapping, pool: str) -> dict | None:
    """Map explicit monetary fields; never infer an advertised allowance."""
    import math
    keys = ("api", "api_budget") if pool == "api" else ("vibe_code", "vibe", "vibe_budget")
    containers = [observation] + [observation[k] for k in (
        "included_monthly_usage", "included_monthly_budgets", "budgets", "included_usage"
    ) if isinstance(observation.get(k), Mapping)]
    rows = [c[k] for c in containers for k in keys if isinstance(c.get(k), Mapping)]
    if len(rows) != 1:
        return None
    row = rows[0]
    def number(key):
        v = row.get(key)
        return float(v) if type(v) in (int, float) and math.isfinite(v) and v >= 0 else None
    remaining = number("remaining_usd")
    limit = number("limit_usd")
    used = number("used_usd")
    if remaining is None:
        return None
    if limit is not None and used is None and remaining <= limit:
        used = limit - remaining
    percent = 100 * used / limit if used is not None and limit and used <= limit else None
    return {"key": pool + "-monthly", "label": "Vibe monthly" if pool == "vibe" else "API monthly",
            "unit": "usd", "remaining": remaining, "limit": limit, "used": used,
            "used_percent": percent, "resets_at": row.get("resets_at") if isinstance(row.get("resets_at"), str) else None,
            "note": "when_exhausted=" + str(row.get("when_exhausted") or "unknown")}
