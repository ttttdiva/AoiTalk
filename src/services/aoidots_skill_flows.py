"""Learn data flow, not instructions from logs. Only typed, read-only bindings can be rendered."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import sys
from typing import Any
import uuid

from .aoidots_choice import purpose


@dataclass(frozen=True)
class Flow:
    lookup: str
    read: str
    argument: str
    subject: str

    @property
    def tools(self) -> set[str]:
        return {self.lookup, self.read}

    def words(self) -> dict[str, str]:
        return {"name": f"{self.subject}の検索結果から原文を読む",
                "occasion": f"{self.lookup} で対象を特定して {self.read} で詳細を読む時",
                "steps": f"{self.lookup} の結果から目的の{self.subject}のIDを選び、{self.read} の {self.argument} に渡す。"}

    def observed(self, calls: list[dict]) -> str | None:
        """A mere sequence, or a speculative relationship between two calls, isn't evidence."""
        results = []
        for call in calls:
            name = call.get("tool")
            if name not in self.tools:
                continue
            result = call.get("result")
            if call.get("ok") is not True or not isinstance(result, str) or not result.strip():
                return None
            if name == self.lookup:
                results.append(result)
                continue
            try:
                args = json.loads(call.get("what") or "")
                value = str(uuid.UUID(str(args[self.argument])))
            except (ValueError, TypeError, KeyError):
                continue  # Including clipped or redacted arguments.
            if any(value in text for text in results) and value in result:
                return hashlib.sha256(value.encode()).hexdigest()
        return None


# Schema boundary, not a list of prompts. Never interpolate arbitrary tool names, arguments,
# result text, paths, shell commands, or the worker's interpretation of a failure.
FLOWS = {flow.read: flow for flow in (
    Flow("docs_search", "docs_read", "target", "Docsノード"),
    Flow("list_tasks", "get_task", "task_id", "タスク"),
    Flow("search_past_chats", "read_chat_session", "session_id", "過去の会話"),
)}


def scope(card: Any, executor: str, flow: Flow) -> dict:
    return {"version": 1, "platform": sys.platform, "executor": executor, "role": purpose(card),
            "read_only": bool(card.options.get("read_only")), "tools": sorted(flow.tools), "flow": flow.read}


def independent(a: Any, b: Any) -> bool:
    if not a.project_id or not b.project_id or a.project_id == b.project_id:
        return False
    for key in ("id", "chat_id", "task_id", "conversation_id", "source_ref"):
        if getattr(a, key) and getattr(a, key) == getattr(b, key):
            return False
    return "".join((a.body or a.title).casefold().split()) != "".join((b.body or b.title).casefold().split())
