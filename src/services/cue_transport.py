"""Manus v2 transport for a specifically bound Cue agent.

Never selects an unrelated/default Manus task, retries a POST, or reports an
old message as this attempt's result. No credentials are stored in handles.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from src.jobs.types import FailureClass
from src.services.remote_agent_channel import RemoteAgentError, RemoteDispatchRejected, RemoteMessageTooLong
from src.jobs.team_composition import setting


def cue_key(config: Any) -> str:
    return str(os.getenv("MANUS_API_KEY") or setting(config, "manus_api_key", "") or "").strip()


def cue_task(config: Any) -> str:
    return str(os.getenv("CUE_TASK_ID") or setting(config, "cue.task_id", "") or "").strip()


def cue_ready(config: Any) -> bool:
    return bool(cue_key(config) and cue_task(config))


class CueTransport:
    def __init__(self, key: str, *, http: httpx.AsyncClient | None = None):
        self.key = key
        self.http = http

    async def call(self, method: str, endpoint: str, **kwargs: Any) -> dict:
        try:
            if self.http is not None:
                response = await self.http.request(method, "https://api.manus.ai/v2/" + endpoint,
                                                   headers={"x-manus-api-key": self.key}, **kwargs)
            else:
                async with httpx.AsyncClient(timeout=20, follow_redirects=False) as http:
                    response = await http.request(method, "https://api.manus.ai/v2/" + endpoint,
                                                  headers={"x-manus-api-key": self.key}, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError):
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Manus API communication failed") from None
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.is_success and isinstance(data, dict) and data.get("ok") is True:
            return data
        error = data.get("error", {}) if isinstance(data, dict) else {}
        code = str(error.get("code", "")) if isinstance(error, dict) else ""
        status = response.status_code
        if status in {401, 403} or code in {"unauthenticated", "permission_denied"}:
            failure = FailureClass.AUTHENTICATION
        elif status == 402 or code in {"insufficient_quota", "quota_exhausted", "insufficient_credits"}:
            failure = FailureClass.QUOTA_EXHAUSTED
        elif status == 429:
            failure = FailureClass.RATE_LIMITED
        elif status in {404, 409} or code in {"not_found", "failed_precondition"}:
            failure = FailureClass.UNAVAILABLE
        elif status >= 500:
            failure = FailureClass.UNAVAILABLE
        else:
            failure = FailureClass.PERMANENT
        detail = str(error.get("message", "")).casefold() if isinstance(error, dict) else ""
        if status == 400 and code == "invalid_argument":
            if "token" in detail or "too long" in detail:
                raise RemoteMessageTooLong(failure, f"Manus API rejected {endpoint}: message exceeds provider limit")
        rejected = endpoint == "task.sendMessage" and status in {400, 401, 402, 403, 404, 409, 413, 422, 429}
        error_type = RemoteDispatchRejected if rejected else RemoteAgentError
        raise error_type(failure, f"Manus API rejected {endpoint} (HTTP {status})")

    async def agents(self) -> list[dict]:
        result = await self.call("GET", "agent.list")
        rows = result.get("data", [])
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    async def messages(self, task_id: str, *, marker: str | None = None) -> list[dict]:
        # Cursor pagination is required for verbose agent/tool activity.
        events: list[dict] = []
        cursor = None
        seen: set[str] = set()
        for _ in range(20):
            params = {"task_id": task_id, "order": "desc", "limit": 100}
            if cursor:
                params["cursor"] = cursor
            data = await self.call("GET", "task.listMessages", params=params)
            rows = data.get("messages", [])
            if not isinstance(rows, list):
                raise RemoteAgentError(FailureClass.UNAVAILABLE, "Invalid Manus message list")
            events.extend(row for row in rows if isinstance(row, dict))
            if marker is None or any(_matching_reference(event, marker) for event in events):
                break
            cursor = data.get("next_cursor")
            if not data.get("has_more") or not cursor or cursor in seen:
                break
            seen.add(cursor)
        return events

    async def send(self, task_id: str, prompt: str, schema: dict | None = None) -> None:
        # Dedicated Cue Job task: direct HTTPS is the only PC access transport.
        # Omitting connectors would retain a previous selection in Manus.
        body: dict[str, Any] = {"task_id": task_id, "message": {"content": prompt},
                                "clear_connectors": True}
        if schema:
            body["structured_output_schema"] = schema
        result = await self.call("POST", "task.sendMessage", json=body)
        if result.get("status") != "delivered" or result.get("task_id") != task_id:
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Manus message delivery not confirmed")

    async def stop(self, task_id: str) -> None:
        await self.call("POST", "task.stop", json={"task_id": task_id})


def _user_reference(event: dict) -> str:
    if event.get("type") != "user_message":
        return ""
    body = event.get("user_message")
    content = body.get("content") if isinstance(body, dict) else None
    if not isinstance(content, str) or not content:
        return ""
    first = content.split("\n", 1)[0].removesuffix("\r")
    prefix = "AoiTalk task reference: "
    if first.startswith(prefix):
        return first.removeprefix(prefix)
    # Retain exact bare references, not arbitrary text that contains a marker.
    return first if first == content and not any(c.isspace() for c in first) else ""


def _is_continuation(reference: str, marker: str) -> bool:
    prefix = marker + "-continuation-"
    nonce = reference.removeprefix(prefix)
    return reference.startswith(prefix) and len(nonce) == 32 and all(c in "0123456789abcdef" for c in nonce)


def _matching_reference(event: dict, marker: str) -> bool:
    reference = _user_reference(event)
    return reference == marker or _is_continuation(reference, marker)


def visible_cue_continuation(events: list[dict], marker: str) -> str | None:
    for event in events:
        reference = _user_reference(event)
        if reference == marker:
            break
        if _is_continuation(reference, marker):
            return reference
    return None


def turn_result(events: list[dict], request_marker: str) -> tuple[str, str]:
    """Only events following this exact user request; never a newer user turn."""
    idx = next((i for i, event in enumerate(events) if _user_reference(event) == request_marker), None)
    if idx is None:
        return "pending", ""
    recent = events[:idx]
    if any(event.get("type") == "user_message" for event in recent):
        return "interleaved", ""
    status = next((str((e.get("status_update") or {}).get("agent_status", ""))
                   for e in recent if e.get("type") == "status_update"), "")
    if status in {"waiting", "error"}:
        return status, ""
    if status != "stopped":
        return "running", ""
    structured = next((e.get("structured_output_result") for e in recent if e.get("type") == "structured_output_result"), None)
    if isinstance(structured, dict) and structured.get("success") is True and "value" in structured:
        import json
        return "done", json.dumps(structured["value"], ensure_ascii=False)
    answers = [str((e.get("assistant_message") or {}).get("content", ""))
               for e in reversed(recent) if e.get("type") == "assistant_message"
               and (e.get("assistant_message") or {}).get("delivery_kind") == "result"]
    if not answers:
        answers = [str((e.get("assistant_message") or {}).get("content", ""))
                   for e in reversed(recent) if e.get("type") == "assistant_message"
                   and (e.get("assistant_message") or {}).get("delivery_kind") not in {"opening", "progress"}]
    return ("done", "\n\n".join(x for x in answers if x.strip())) if any(x.strip() for x in answers) else ("pending", "")
