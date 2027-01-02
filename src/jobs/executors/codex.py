from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
import subprocess
import json
import os
import tomllib

from src.llm.cli_backends.codex import CodexCLIBackend
from src.llm.cli_backends.base import CLIBackendBase
from src.jobs.types import AttemptInput
from .codex_turn import CodexTurn
from .process_tree import spawn_cli
from .native_job import NativeJobExecutor
from .tool_bridge import grants_capability


class CodexJobBackend(CodexCLIBackend):
    live_turn: partial[CodexTurn]

    def _handle_agent_message_item(self, item, event_callback):
        # app-server marks interim speech explicitly. It need not wait for
        # another message to disambiguate it from the final reply.
        super()._handle_agent_message_item(item, event_callback)
        if item.get("phase") == "commentary" and self._pending_agent_message:
            from src.llm.turn_stream_events import emit_assistant_text

            text, index = self._pending_agent_message
            self._pending_agent_message = None
            emit_assistant_text(event_callback, text, round_index=index)

    def get_cli_command(self, prompt):
        options = self.get_invocation_options()
        assert options is not None
        binary = os.getenv("CODEX_BIN", "codex")
        if self._active_run_scope() is not None:
            from src.security.wsl_bwrap_backend import scoped_codex_executable
            binary = scoped_codex_executable(binary)
        return [binary, "app-server", "--stdio", "--forced-login-method", "chatgpt",
                "-c", f'sandbox_mode="{options.sandbox}"', "-c", 'approval_policy="never"',
                "-c", "notify=[]", "--disable", "hooks", "-c", "sandbox_workspace_write.network_access=false",
                "-c", 'model_provider="openai"', "-c", 'openai_base_url="https://chatgpt.com/backend-api/codex"',
                "-c", 'chatgpt_base_url="https://chatgpt.com/backend-api/"']


class CodexExecutor(NativeJobExecutor):
    id = 'codex'
    backend_class = CodexJobBackend
    quota_scope = 'openai:subscription'

    def _command(self, backend: CLIBackendBase, attempt: AttemptInput, prompt: str,
                 session_id: str | None, resume: bool, extra_args: list[str]) -> list[str]:
        servers = {}
        if extra_args[:1] == ["-c"] and extra_args[1].startswith("mcp_servers="):
            servers = tomllib.loads(extra_args[1])["mcp_servers"]
            extra_args = extra_args[2:]
        cmd = super()._command(backend, attempt, prompt, session_id, resume, extra_args)
        roots = []
        if self._sandbox(attempt) == "workspace-write":
            from .cli_base import job_temp_dir
            assert attempt.workspace is not None
            roots = [*attempt.workspace.write_paths, job_temp_dir(attempt.job_id, attempt.attempt_id)]
            cmd.extend(["-c", "sandbox_workspace_write.writable_roots=" + json.dumps(list(map(str, roots)), ensure_ascii=False)])
        if isinstance(backend, CodexJobBackend):
            backend.live_turn = partial(CodexTurn, options=backend.get_invocation_options(),
                                        servers=servers, images=backend._image_paths, writable_roots=roots)
        if (attempt.metadata or {}).get("parallel_read"):
            # The shared-read lane permits the policy-gated AoiTalk MCP
            # search, not Codex's independently networked built-in search.
            cmd.extend(["-c", 'web_search="disabled"'])
        return cmd

    async def seen(self, route, native_session, folder, input_ids):
        states = dict.fromkeys(input_ids, "unsure")
        process = None
        try:
            session = native_session.get("native_session_id")
            if not session or native_session.get("cwd", folder) != folder:
                return states
            backend = CodexJobBackend(model=route.model)
            env = backend.get_subprocess_env()
            for name in list(env):
                if name.upper() in {"OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}:
                    env.pop(name)
            args = [os.getenv("CODEX_BIN", "codex"), "app-server", "--stdio",
                    "--forced-login-method", "chatgpt", "--disable", "hooks", "-c", "notify=[]"]
            process = await spawn_cli(*args, cwd=folder, env=env, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      start_new_session=os.name != "nt")
            thread = await asyncio.wait_for(_read_thread(process, session), 30)
            if thread["id"] != session or Path(thread["cwd"]) != Path(folder):
                return states
            turns = thread["turns"]
            complete = bool(turns) and all(t["status"] in ("completed", "failed", "interrupted")
                                           and t.get("itemsView", "full") == "full" for t in turns)
            found = {item.get("clientId") for turn in turns for item in turn["items"]
                     if item["type"] == "userMessage"}
            identified = bool(found) and all(isinstance(value, str) and value for value in found)
            for key in states:
                if key in found:
                    states[key] = "read"
                elif complete and identified:
                    states[key] = "unread"
        except Exception:
            pass
        finally:
            if process is not None:
                if process.stdin:
                    process.stdin.close()
                if process.returncode is None:
                    await self._kill(process)
        return states

    def _prepare_prompt(self, attempt: AttemptInput, prompt: str) -> str:
        if not (attempt.workspace and attempt.workspace.write and grants_capability(attempt.tool_ids, 'workspace_write')):
            prompt += '\n\nこの試行では apply_patch を含め、ファイルを変更しないでください。'
        if self._codex_read_shell(attempt):
            prompt += "\n\n読み取り専用のコマンドで確認できます。"
        elif attempt.tool_ids and not self._native_shell_enabled(attempt):
            prompt += "\n\nCodex自身のコマンド・外部コネクタは使用不可。付与されたaoitalk_jobのread_file、search_files、list_directoryで確認してください。"
        return prompt


async def _read_thread(process, session):
    def send(frame):
        process.stdin.write(json.dumps(frame).encode() + b"\n")

    send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "aoitalk", "version": "1"},
                                                       "capabilities": {"experimentalApi": True}}})
    buffer = bytearray()
    while chunk := await process.stdout.read(65536):
        buffer.extend(chunk)
        lines = buffer.split(b"\n")
        buffer = lines.pop()
        for line in lines:
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if frame.get("error"):
                raise ValueError("thread/read failed")
            if frame.get("id") == 1:
                send({"method": "initialized"})
                send({"id": 2, "method": "thread/read", "params": {"threadId": session, "includeTurns": True}})
            elif frame.get("id") == 2:
                return frame["result"]["thread"]
    raise EOFError
