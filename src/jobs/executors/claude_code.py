from __future__ import annotations

import asyncio
import json
from functools import partial
from pathlib import Path
import re
import uuid

from src.llm.cli_backends.claude import ClaudeCLIBackend
from .live_input import LiveTurn
from .native_job import NativeJobExecutor


class ClaudeTurn(LiveTurn):
    def __init__(self, handle, attempt, process, *, session_id):
        super().__init__(handle, attempt, process)
        self.session_id = session_id

    def begin(self, prompt):
        self.send(self.attempt.input_id or str(uuid.uuid4()), prompt)

    def send(self, key, message):
        self.write({"type": "user", "uuid": key, "session_id": "", "parent_tool_use_id": None,
                    "message": {"role": "user", "content": message}})

    def receive(self, frame):
        kind = frame.get("type")
        session = frame.get("session_id")
        if kind == "system" and frame.get("subtype") == "init":
            if not session or (self.session_id and self.session_id != session):
                self.finish("Claude Code の会話を確認できませんでした。")
                return []
            self.session_id = session
            self.opened()
        if self.error or (session and self.session_id and session != self.session_id):
            return []
        if kind == "user" and frame.get("isReplay") is True:
            self.acknowledge(str(frame.get("uuid")))
            return []
        if kind == "assistant" and not frame.get("parent_tool_use_id"):
            model = (frame.get("message") or {}).get("model")
            if model and model != "<synthetic>":
                self.model = model
        if kind == "rate_limit_event":
            info = frame.get("rate_limit_info") or {}
            reset = info.get("resetsAt")
            self.reset_at = reset if info.get("status") == "rejected" and isinstance(reset, (int, float)) else None
        if kind == "result":
            # modelUsage is cumulative for this process only. Each job starts a fresh CLI,
            # even on resume. Replace snapshots instead of adding queued results twice.
            ledger = frame.get("modelUsage")
            if isinstance(ledger, dict) and ledger:
                if not self.model and len(ledger) == 1:
                    self.model = next(iter(ledger))
                fields = {"inputTokens": "input_tokens", "outputTokens": "output_tokens",
                          "cacheReadInputTokens": "cache_read_input_tokens",
                          "cacheCreationInputTokens": "cache_creation_input_tokens"}
                totals = {}
                for source, target in fields.items():
                    values = [row[source] for row in ledger.values() if isinstance(row, dict)
                              and type(row.get(source)) is int and row[source] >= 0]
                    if len(values) == len(ledger):
                        totals[target] = sum(values)
                if "input_tokens" in totals and "output_tokens" in totals:
                    frame["usage"] = {**(frame.get("usage") or {}), **totals}
            # EOF stops new work. Claude can still replay queued input and emit another result.
            self.finish()
        return [frame]


class ClaudeJobBackend(ClaudeCLIBackend):
    def get_cli_command(self, prompt):
        cmd = super().get_cli_command("")
        cmd[cmd.index("--output-format") + 1] = "stream-json"
        if "--verbose" not in cmd:
            cmd.append("--verbose")
        self.live_turn = partial(ClaudeTurn, session_id=getattr(self, "_active_native_session_id", None))
        return [*cmd, "-p", "--input-format", "stream-json", "--replay-user-messages"]


class ClaudeCodeExecutor(NativeJobExecutor):
    id = 'claude_code'
    backend_class = ClaudeJobBackend
    quota_scope = 'anthropic:subscription'

    async def seen(self, route, native_session, folder, input_ids):
        states = dict.fromkeys(input_ids, "unsure")

        def scan():
            session = native_session.get("native_session_id")
            if not session or not re.fullmatch(r"[a-zA-Z0-9_-]+", session):
                return
            if native_session.get("cwd", folder) != folder:
                return
            env = ClaudeJobBackend(model=route.model).get_subprocess_env()
            projects = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
            for path in projects.glob(f"*/{session}.jsonl"):
                if not path.resolve().is_relative_to(projects.resolve()):
                    continue
                with path.open("rb") as stream:
                    for line in stream:
                        try:
                            item = json.loads(line)
                        except ValueError:
                            continue
                        if (isinstance(item, dict) and item.get("type") == "user"
                                and item.get("sessionId") == session and item.get("uuid") in states
                                and Path(item.get("cwd") or "") == Path(folder)):
                            states[item["uuid"]] = "read"

        try:
            await asyncio.to_thread(scan)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
            pass
        return states
