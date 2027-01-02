"""One app-server connection and one turn. Only normalized events enter the job transcript."""
from __future__ import annotations

import asyncio
from pathlib import Path

from .live_input import LiveTurn


def _text(message):
    return {"type": "text", "text": message}


def _failure(error):
    if not isinstance(error, dict):
        return str(error or "Codex の応答を確認できませんでした。")
    info = error.get("codexErrorInfo")
    reason = {"usageLimitExceeded": "usage limit", "unauthorized": "unauthorized"}.get(str(info), "")
    if isinstance(info, dict) and any(isinstance(v, dict) and v.get("httpStatusCode") == 429 for v in info.values()):
        reason = "rate limit"
    return f"{reason} {error.get('message') or ''} {error.get('additionalDetails') or ''}".strip()


class CodexTurn(LiveTurn):
    def __init__(self, handle, attempt, process, *, options, servers, images, writable_roots=()):
        super().__init__(handle, attempt, process)
        self.options = options
        self.servers = servers
        self.images = images
        self.writable_roots = {Path(root).resolve() for root in writable_roots}
        if options.sandbox == "workspace-write":
            self.writable_roots.add(options.cwd.resolve())
        self.startup_error = "Codex を初期化できませんでした。"
        self.resume_rejected = False
        self.thread = self.turn = None
        self.early = []
        prior = attempt.resume_handle or handle.state
        self.baseline = prior.get("codex_total") if options.native_session_id else None
        self.usage = {}
        self.done = asyncio.Event()

    def rpc(self, key, method, **params):
        self.write({"id": key, "method": method, "params": params})

    def begin(self, prompt):
        self.prompt = prompt
        self.rpc(1, "initialize", clientInfo={"name": "aoitalk", "version": "1"},
                 capabilities={"experimentalApi": True})

    def send(self, key, message):
        self.rpc(key, "turn/steer", threadId=self.thread, expectedTurnId=self.turn,
                 clientUserMessageId=key, input=[_text(message)])

    async def stop(self):
        if self.ready and not self.ended:
            self.ready = False
            try:
                self.rpc(5, "turn/interrupt", threadId=self.thread, turnId=self.turn)
                await asyncio.wait_for(self.done.wait(), 2)
            except (OSError, RuntimeError, TimeoutError):
                pass
        self.finish(self.error)

    def receive(self, frame):
        key = frame.get("id")
        method = frame.get("method")
        params = frame.get("params") or {}
        result = frame.get("result") or {}
        if method and key is not None:
            # Never grant additional permissions requested by the server.
            self.write({"id": key, "error": {"code": -32601, "message": "Unsupported request"}})
        elif method == "account/rateLimits/updated":
            limits = params.get("rateLimits") or {}
            resets = [w["resetsAt"] for w in (limits.get("primary"), limits.get("secondary"))
                      if w and w.get("usedPercent", 0) >= 100 and isinstance(w.get("resetsAt"), (int, float))]
            self.reset_at = max(resets, default=None)
        elif key in self.pending:
            # Only a rejected method or invalid request proves the input wasn't accepted.
            if (frame.get("error") or {}).get("code") in (-32600, -32601, -32602):
                self.acknowledge(key, "unread")
        elif self.ended:
            return []
        elif key in (1, 2, 3, 4):
            if frame.get("error"):
                self.resume_rejected = key == 3 and bool(self.options.native_session_id)
                self.finish(_failure(frame["error"]) or self.startup_error)
            elif key == 1:
                self.startup_error = "Codex の道具の設定を確認できませんでした。"
                self.write({"method": "initialized"})
                self.rpc(2, "config/read", cwd=str(self.options.cwd))
            elif key == 2:
                # app-server merges even nested env and tool rules. Never lend a
                # credential to an inherited entry, even if its command matches.
                ambient = result["config"].get("mcp_servers") or {}
                servers = {name: {"enabled": False} for name in ambient}
                for name, config in self.servers.items():
                    alias = name
                    suffix = 0
                    while alias in servers or (alias != name and alias in self.servers):
                        suffix += 1
                        alias = f"{name}_{suffix}"
                    servers[alias] = config
                resume = self.options.native_session_id
                self.startup_error = "Codex の会話を再開できませんでした。" if resume else "Codex の会話を開始できませんでした。"
                self.rpc(3, "thread/resume" if resume else "thread/start",
                         **({"threadId": resume} if resume else {}),
                         model=self.options.model, modelProvider="openai", cwd=str(self.options.cwd),
                         approvalPolicy="never", sandbox=self.options.sandbox,
                         config={"mcp_servers": servers})
            elif key == 3:
                self.model = result.get("model")
                self.thread = result["thread"]["id"]
                policy = result["sandbox"]
                expected = {"workspace-write": "workspaceWrite", "read-only": "readOnly",
                            "danger-full-access": "dangerFullAccess"}[self.options.sandbox]
                if (not self.thread or self.options.native_session_id not in (None, self.thread)
                        or Path(result["cwd"]) != self.options.cwd or result["approvalPolicy"] != "never"
                        or policy["type"] != expected or policy.get("networkAccess")
                        or any(Path(root).resolve() not in self.writable_roots
                               for root in policy.get("writableRoots", []))):
                    self.startup_error = "Codex の会話、作業場所または権限が一致しません。"
                    self.finish(self.startup_error)
                    return []
                inputs = [{"type": "localImage", "path": str(path)} for path in self.images]
                self.startup_error = "Codex に依頼を渡せませんでした。"
                self.rpc(4, "turn/start", threadId=self.thread, input=[*inputs, _text(self.prompt)],
                         effort=self.options.effective_effort, clientUserMessageId=self.attempt.input_id)
                return [{"type": "thread.started", "thread_id": self.thread}]
            else:
                self.turn = result["turn"]["id"]
                if not self.turn:
                    raise ValueError("missing turn")
                self.startup_error = ""
                events = [{"type": "turn.started"}]
                for event in self.early:
                    events.extend(self.receive(event))
                self.early.clear()
                self.opened()
                return events
        elif self.thread and params.get("threadId") == self.thread and method in (
                "item/started", "item/completed", "thread/tokenUsage/updated", "model/rerouted", "turn/completed"):
            if not self.turn:
                self.early.append(frame)
            elif method == "turn/completed":
                turn = params["turn"]
                if turn["id"] == self.turn:
                    self.done.set()
                    if turn["status"] != "completed":
                        self.finish(_failure(turn.get("error")) or "Codex の実行が中断されました。")
                        return [{"type": "turn.failed", "error": {"message": self.error}}]
                    self.finish()
                    return [{"type": "turn.completed", "turn_id": self.turn, "usage": self.usage}]
            elif method == "thread/tokenUsage/updated" and params.get("turnId") != self.turn:
                if self.options.native_session_id and not self.usage:
                    self.baseline = params["tokenUsage"]["total"]
            elif params.get("turnId") == self.turn:
                if method == "model/rerouted":
                    self.model = params["toModel"]
                    return []
                if method == "thread/tokenUsage/updated":
                    return self.tokens(params["tokenUsage"])
                item = params["item"]
                kind = item["type"]
                if kind == "userMessage":
                    self.acknowledge(item.get("clientId"))
                else:
                    name = {"agentMessage": "agent_message", "commandExecution": "command_execution",
                            "mcpToolCall": "mcp_tool_call", "fileChange": "file_change",
                            "webSearch": "web_search"}.get(kind, kind)
                    return [{"type": method.replace("/", "."), "item": {
                        **item, "type": name, "exit_code": item.get("exitCode"),
                        "aggregated_output": item.get("aggregatedOutput") or ""}}]
        return []

    def tokens(self, usage):
        # total spans the thread. last spans just one inference, possibly one of many in this turn.
        fields = {"input_tokens": "inputTokens", "cached_input_tokens": "cachedInputTokens",
                  "output_tokens": "outputTokens"}
        total = usage["total"]
        if self.baseline is None or (not self.usage and any(total[k] < self.baseline[k] for k in fields.values())):
            self.baseline = {k: total[k] - usage["last"][k] if self.options.native_session_id else 0
                             for k in fields.values()}
        delta = {name: total[k] - self.baseline[k] for name, k in fields.items()}
        if any(value < self.usage.get(name, 0) for name, value in delta.items()):
            return []
        self.checkpoint["codex_total"] = {k: total[k] for k in fields.values()}
        self.usage = delta
        return [{"type": "usage", "usage": delta}]
