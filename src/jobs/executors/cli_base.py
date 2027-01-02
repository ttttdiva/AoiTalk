from __future__ import annotations

import asyncio
import codecs
from dataclasses import replace
import json
import logging
import os
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path
import re
from typing import Any, Mapping

from src.jobs.types import (AttemptHandle, AttemptInput, AttemptProgress, AttemptResult,
    ExecutorCapabilities, FailureClass, RouteEntry, SideEffects, ToolMode, Usage, WorkspaceSpec)
from src.jobs import tool_evidence
from src.jobs.response_timeout import response_timeout_seconds
from src.llm.cli_backends.base import CLIInvocationOptions
from .job_context import fingerprint
from .base import NextTurn, Receipt
from .live_input import LiveTurn
from .process_tree import spawn_cli
from .git_snapshot import workspace_snapshot
from .failure import classify_failure, cli_terminal_diagnostic
from .. import transcript
from src.services import process_guard, trash
from src.services.app_storage import get_workspaces_root
from .tool_bridge import (ToolDenied, read_only_chat, prepare_cli, cleanup_cli, build_job_registry,
    has_unparsed_tool_markup, parse_text_calls, execute_text_call, normalize_text_call,
    invoke_job_tool, tool_may_have_effects, ToolCallOutcome, cli_text_tool_context)

_CLI_PROGRESS_TAIL_CHARS = 65536
_CLI_PROGRESS_INTERVAL = 1.0


def host_is_windows() -> bool:
    """Whether this host is Windows (a seam for tests; the Codex sandbox cannot be relied on there, see ``_sandbox``)."""
    return os.name == 'nt'


#: How long a CLI waits for the MCP servers of its attempt to start.
MCP_START_SECONDS = 180
#: Names of the environment variables that point a child's temporary files.
_TEMP_ENV_NAMES = ('TEMP', 'TMP', 'TMPDIR')
_COMMAND_LINE = 32_000  #: Windows starts a program with at most 32,767 characters.


def _with_prompt(cmd: list[str], note: str, prompt: str) -> list[str]:
    """The prompt itself in place of the note where to read it, if it fits: reading costs a request, about ten seconds."""
    direct = [prompt if part == note else part for part in cmd]
    fits = cmd[0].lower().endswith('.exe') and len(subprocess.list2cmdline(direct).encode('utf-16-le')) < 2 * _COMMAND_LINE
    return direct if fits else cmd


def job_temp_dir(job_id: str, attempt_id: str) -> Path:
    """The owned temporary directory of one CLI Attempt: ``<data>/agents/jobs/_tmp/<job>/<attempt>``.

    Outside the Job's repository (so nothing the CLI leaves there shows up in a diff), under the Job workspace root
    (so whose it is, and when it may go, is clear).  Removed when the Attempt ends.
    """
    from src.services.agent_storage import agent_path

    return agent_path("jobs", "_tmp", str(job_id), str(attempt_id)[:12])


def _remove_scratch(path: Path) -> None:
    """Reclaim attempt-owned scratch, including Windows read-only fixture Git objects."""
    def retry(remove, target, error):
        if isinstance(error, FileNotFoundError):
            return
        item = Path(target)
        if not isinstance(error, PermissionError) or item.is_symlink() or item.is_junction():
            raise error
        item.chmod(item.stat().st_mode | stat.S_IWRITE)
        remove(target)

    try:
        shutil.rmtree(path, onexc=retry)
    except FileNotFoundError:
        pass
    except OSError:
        logging.getLogger(__name__).warning("一時作業フォルダーを削除できませんでした: %s", path, exc_info=True)


def release_job_temp_dir(job_id: str, attempt_id: str) -> None:
    """Remove the Attempt's temporary directory, and its Job / root directories once they are empty."""
    path = job_temp_dir(job_id, attempt_id)
    _remove_scratch(path)
    for parent in (path.parent, path.parent.parent):
        try:
            parent.rmdir()
        except OSError:
            break


def _error_text(value: object) -> str:
    return (str(value) or type(value).__name__)[:5000]


#: How to sign in again, per CLI executor (shown to the person; the engine never signs in by itself).
_SIGN_IN_COMMANDS = {'claude_code': 'claude auth login', 'grok': 'grok login'}


def _claude_terminal_server_failure(raw: str) -> FailureClass | None:
    """Prefer Claude's terminal provider status to unrelated transcript text.

    A stream may include auth/quota messages quoted by tools or the model.
    Only a native result event can establish the final API failure here.
    In particular a 529 overload after successful tool calls is not an
    expired login. Preserve the existing classifier for other failures.
    """
    terminal = None
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            terminal = event
    if terminal is None or terminal.get("is_error") is not True:
        return None
    status = terminal.get("api_error_status")
    if status == 429:
        return classify_failure(terminal.get("result", ""), status_code=429)
    if type(status) is int and 500 <= status <= 599:
        return FailureClass.UNAVAILABLE
    return None


def cli_failure_message(failure: FailureClass, returncode: Any = None, executor: str | None = None) -> str:
    """A human-readable reason for a CLI that exited with an error (never the CLI's raw output)."""
    code = f'（終了コード {returncode}）' if type(returncode) is int and returncode else ''
    if failure == FailureClass.AUTHENTICATION:
        names = {'claude_code': 'Claude CLI', 'codex': 'Codex CLI', 'grok': 'Grok CLI', 'antigravity': 'Antigravity CLI'}
        command = _SIGN_IN_COMMANDS.get(str(executor))
        how = f'端末で {command} を実行してから続行してください' if command else '端末でこの CLI にログインし直してから続行してください'
        return f"{names.get(str(executor), 'CLI')} の認証が切れています。{how}{code}"
    reasons = {
        FailureClass.QUOTA_EXHAUSTED: 'CLI の利用枠を使い切りました',
        FailureClass.RATE_LIMITED: 'CLI の利用回数の制限に達しました',
        FailureClass.UNAVAILABLE: 'CLI を利用できませんでした',
        FailureClass.TIMEOUT: 'CLI の応答がタイムアウトしました',
        FailureClass.TIMEOUT_PRE_EFFECT: 'CLI の応答がタイムアウトしました',
    }
    reason = reasons.get(failure, 'CLI の実行に失敗しました')
    return reason + code


def cli_command_records(raw: str, executor: str) -> list[dict[str, Any]]:
    """Extract native tool outcomes from paired events and completed calls."""
    pending: dict[str, tuple[str, Any]] = {}
    records: list[dict[str, Any]] = []
    pending_items: dict[str, dict[str, Any]] = {}

    def record(name, args, value, *, ok, executed=True, side_effects=None):
        records.append(tool_evidence.make_record(
            len(records) + 1, name, args, ok=ok, result=value, error=value if not ok else None,
            executed=executed, side_effects=side_effects,
        ))

    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        if executor == 'opencode_free' and event.get('type') == 'tool_use':
            from src.llm.cli_backends.opencode_free import LOOKS, tool_call
            if isinstance(event.get('part'), dict):
                name, args, ok, said, code = tool_call(event['part'])
                shell = name in {'shell', 'bash'}
                # The event stands for a call that is over. One that failed can have done a part of its work.
                record('command' if shell else name, {'command': args.get('command') or ''} if shell else args,
                       {'exit_code': code, 'output': said} if shell else said, ok=ok and code in (None, 0),
                       side_effects='none' if name in LOOKS else 'possible')
            continue
        item = event.get('item') or {}
        if (event.get('type') in {'item.started', 'item.updated'} and isinstance(item, dict)
                and item.get('type') in {'command_execution', 'mcp_tool_call'} and item.get('id')):
            pending_items[str(item["id"])] = item
        if event.get('type') == 'item.completed' and isinstance(item, dict):
            pending_items.pop(str(item.get('id')), None)
            status = item.get('status')
            error = item.get('error')
            if item.get('type') == 'command_execution':
                code = item.get('exit_code')
                record('command', {'command': item.get('command') or ''},
                       {'exit_code': code, 'output': item.get('aggregated_output', '')},
                       ok=code == 0 and status != 'failed', executed=True if type(code) is int else None,
                       side_effects='possible' if type(code) is int else 'unknown')
            elif item.get('type') == 'mcp_tool_call':
                name = f"mcp__{item.get('server') or 'unknown'}__{item.get('tool') or 'unknown'}"
                result = item.get('result')
                body = (result.get("structured_content") or result.get("structuredContent")) if isinstance(result, Mapping) else None
                ok = not error and status != 'failed' and not (
                    isinstance(result, Mapping) and (result.get('isError') is True or result.get('is_error') is True))
                if isinstance(body, Mapping) and "executed" in body:
                    executed, effects = body.get("executed"), body.get("side_effects")
                elif isinstance(error, Mapping) and (
                    error.get('code') in {'approval_required', 'tool_denied'}
                    or error.get('message') == 'MCP tool call requires approval, but approval policy is never'
                ):
                    executed, effects = False, 'none'
                else:
                    executed, effects = (True, 'possible') if ok else (None, 'unknown')
                record(name, item.get('arguments') or {}, body or error or result, ok=ok,
                       executed=executed, side_effects=effects)
        message = event.get('message') or {}
        content = message.get('content', []) if isinstance(message, dict) else []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_use':
                name = str(block.get('name') or '')
                if name in {'Bash', 'PowerShell'} or name.startswith('mcp__'):
                    pending[str(block.get('id'))] = ('command' if name in {'Bash', 'PowerShell'} else name, block.get('input') or {})
            elif block.get('type') == 'tool_result' and str(block.get('tool_use_id')) in pending:
                name, args = pending.pop(str(block['tool_use_id']))
                ok = not block.get('is_error')
                result = block.get('content')
                if name == 'command':
                    result = {'output': result, 'exit_code': None, 'is_error': not ok}
                record(name, args, result, ok=ok, executed=True if ok else None,
                       side_effects="possible" if ok else "unknown")
    for item in pending_items.values():
        if item['type'] == 'command_execution':
            name, args = 'command', {'command': item.get('command') or ''}
        else:
            name = f"mcp__{item.get('server') or 'unknown'}__{item.get('tool') or 'unknown'}"
            args = item.get('arguments') or {}
        record(name, args, "結果を確認できませんでした。", ok=False, executed=None, side_effects='unknown')
    for name, args in pending.values():
        record(name, args, "結果を確認できませんでした。", ok=False, executed=None, side_effects='unknown')

    backend = None
    if executor == 'antigravity':
        from src.llm.cli_backends.antigravity import AntigravityCLIBackend
        backend = AntigravityCLIBackend
    elif executor == 'grok':
        from src.llm.cli_backends.grok import GrokCLIBackend
        backend = GrokCLIBackend
    if backend is not None:
        for name, args, ok, detail, executed in backend.job_tool_actions(raw):
            effects = 'none' if executed is False else 'possible' if executed is True else 'unknown'
            if name == 'run_command':
                command = next((v for k, v in args.items()
                                if str(k).casefold().replace("_", "") in {"command", "commandline"} and isinstance(v, str)), "")
                code_match = re.search(r"(?:exited with code|exit code)\s*[:=]?\s*(-?\d+)", detail, re.I)
                code = int(code_match.group(1)) if code_match else None
                record('command', {'command': command}, {'exit_code': code, 'output': detail},
                       ok=ok and code in (None, 0), executed=executed, side_effects=effects)
            else:
                record(name or executor + "_tool", args, detail, ok=ok,
                       executed=executed, side_effects=effects)
    limit = tool_evidence.MAX_ATTEMPT_RECORDS
    if len(records) > limit:
        omitted = len(records) - (limit - 1)
        records = records[:(limit - 1) // 2] + [tool_evidence.make_record(0, '省略', {}, ok=True, result=f'{omitted} 件を省略')] + records[-(limit // 2):]
    if not records and executor in {'antigravity', 'grok'}:
        label = {'antigravity': 'Antigravity CLI', 'grok': 'Grok Build CLI'}[executor]
        records = [tool_evidence.make_record(1, 'command_evidence', {}, ok=True,
                   result=f'この実行手段（{label}）は、実行したコマンドの記録を出力しない。コマンドが実行されなかったという意味ではない。')]
        records[0]['record_kind'] = 'command_records_unavailable'
    return records


_CLI_SUCCESS_VALIDATED = frozenset({'antigravity', 'grok', 'mistral_vibe', 'opencode_free'})
_OUTPUT_GAP_REASONS = {
    'empty_stdout': '終了コード 0 ですが標準出力が空です。',
    'parse_failed': '生出力はありますが本文を解析できません。',
    'empty_terminal_response': '最終結果は解析できましたが本文が空です。',
}


def _backend_error_code(backend: Any) -> str:
    getter = getattr(backend, 'get_last_cli_diagnostics', None)
    if not callable(getter):
        return ''
    data = getter() or {}
    return str(data.get('error_code') or '') if isinstance(data, dict) else ''


def _cli_output_gap(executor_id: str, backend: Any, raw: str) -> str | None:
    if not str(raw or '').strip():
        return 'empty_stdout'
    if executor_id == 'antigravity':
        saw_result = False
        empty_response = False
        for line in str(raw).splitlines():
            try:
                event = json.loads(line)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(event, dict) or str(event.get('event') or '').lower() != 'result':
                continue
            saw_result = True
            result = event.get('result') if isinstance(event.get('result'), dict) else event
            response = result.get('response') if isinstance(result, dict) else None
            empty_response = not str(response or '').strip()
        if saw_result:
            return 'empty_terminal_response' if empty_response else None
        return 'parse_failed'
    if executor_id == 'grok':
        events_fn = getattr(backend, '_events', None)
        events = list(events_fn(raw)) if callable(events_fn) else []
        terminal_fn = getattr(backend, '_terminal_assistant_output', None)
        terminal = terminal_fn(events) if callable(terminal_fn) else ''
        if str(terminal or '').strip():
            return None
        return 'parse_failed'
    return None


def _cli_success_diagnostic(gap: str | None, error_code: str, *,
                            message: str = '') -> str:
    parts = []
    if gap:
        parts.append(f'output_gap={gap}')
    if error_code:
        parts.append(f'error_code={error_code}')
    reason = _OUTPUT_GAP_REASONS.get(gap or '', '')
    if not reason:
        reason = str(message or '本文を成果として採用できません。').strip()[:500]
    if reason:
        parts.append(reason)
    return ' '.join(parts)


def parse_cli_output(raw: str) -> tuple[str, dict[str, Any], str | None]:
    """Extract final text, usage and native session identifier from CLI JSON/JSONL."""
    messages: list[str] = []
    turns: list[str] = []
    usage: dict[str, Any] = {}
    session = None
    parsed = False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        if not any(key in event for key in ('type', 'session_id', 'thread_id', 'conversation_id', 'usage')):
            continue
        parsed = True
        session = event.get('session_id') or event.get('thread_id') or event.get('conversation_id') or session
        if isinstance(event.get('usage'), dict):
            usage = event['usage']
        kind = event.get('type')
        item = event.get('item') or {}
        if kind == 'item.completed' and isinstance(item, dict) and item.get('type') == 'agent_message':
            messages.append(str(item.get('text') or ''))
        elif kind == 'result' and isinstance(event.get('result'), str):
            messages.append(event['result'])
            if event['result'].strip() and event['result'] not in turns:
                turns.append(event['result'])
        elif kind == 'assistant' and isinstance(event.get('message'), dict):
            content = event['message'].get('content', [])
            text = ''.join(str(x.get('text', '')) for x in content if isinstance(x, dict) and x.get('type') == 'text') if isinstance(content, list) else ''
            if text:
                messages.append(text)
    if len(turns) > 1:
        # One run can close several turns (a background task reports after
        # the report was written). Every closing message is part of the
        # report; the last one alone can be a mere postscript.
        return '\n\n'.join(turns), usage, str(session) if session else None
    return (messages[-1] if messages else ('' if parsed else raw)), usage, str(session) if session else None


def _usage_from_parsed_usage(parsed_usage: Any, *, provider: str, model: str | None) -> Usage:
    """Convert one CLI report while retaining partial measured lower bounds.

    Match the shared normalizer's alias order and cache folding, but do not
    infer knownness from a missing, null or invalid component.
    """
    raw = parsed_usage if isinstance(parsed_usage, dict) else {}

    def count(*keys: str) -> tuple[int, bool]:
        for key in keys:
            value = raw.get(key)
            if value is None:
                continue
            try:
                return max(0, int(value)), True
            except (TypeError, ValueError, OverflowError):
                continue
        return 0, False

    input_tokens, input_known = count("input_tokens", "prompt_tokens")
    output_tokens, output_known = count("output_tokens", "completion_tokens")
    cache_read, cache_known = count("cache_read_input_tokens", "cached_input_tokens", "cached_tokens")
    cache_creation, creation_known = count("cache_creation_input_tokens")
    if not cache_known:
        details = raw.get("input_tokens_details") or raw.get("prompt_tokens_details")
        if isinstance(details, dict) and type(details.get("cached_tokens")) is int:
            cache_read, cache_known = max(0, details["cached_tokens"]), True
    if (raw.get("prompt_tokens") is None and raw.get("cached_input_tokens") is None
            and ("cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw)):
        input_tokens += cache_read + cache_creation
        if "cache_read_input_tokens" in raw:
            input_known = input_known and cache_known
        if "cache_creation_input_tokens" in raw:
            input_known = input_known and creation_known

    return Usage(
        input_tokens=input_tokens, output_tokens=output_tokens,
        cached_input_tokens=cache_read, requests=1, provider=provider, model=model,
        input_known=input_known, output_known=output_known, cached_known=cache_known,
        requests_known=True,
    )


#: Codex の機能のうち、サインイン中のアカウントのコネクタ・ブラウザ・コンピューター操作など、Job の作業場所の外で動くもの。
_CODEX_HOST_FEATURES = ('apps', 'plugins', 'remote_plugin', 'computer_use', 'browser_use', 'browser_use_external',
                        'browser_use_full_cdp_access', 'in_app_browser')


def _child_activity(pid: int):
    """Measured CPU/IO of actual descendants; an alive but idle child is not progress."""
    try:
        import psutil
        children = psutil.Process(pid).children(recursive=True)
    except Exception:
        return ()
    observed = []
    for child in children:
        try:
            cpu = child.cpu_times()
            io = child.io_counters()
            observed.append((child.pid, child.create_time(), cpu.user, cpu.system,
                             io.read_bytes, io.write_bytes))
        except (psutil.Error, OSError):
            continue
    return tuple(sorted(observed))


async def _read_diagnostic_tail(stream: asyncio.StreamReader) -> str:
    """Drain warnings concurrently, retaining only a bounded failure diagnostic."""
    tail = bytearray()
    while chunk := await stream.read(65536):
        tail.extend(chunk)
        del tail[:-32768]
    return tail.decode("utf-8", "replace")


class StreamUsage:
    """One process. Message snapshots replace, distinct completed turns add."""

    def __init__(self, provider, model, prior_ids=()):
        self.provider, self.model = provider, model
        self.prior_ids: set[str] = set(prior_ids)
        self.ids = set(self.prior_ids)
        self.messages = {}
        self.summary = None
        self.peak = 0
        self.latest_input = 0

    def feed(self, event):
        message = event.get("message")
        if not isinstance(message, dict):
            message = {}
        raw = message.get("usage") or event.get("usage")
        if not isinstance(raw, dict) or not raw:
            return
        measured = _usage_from_parsed_usage(raw, provider=self.provider, model=self.model)
        kind = event.get("type")
        if kind == "assistant" and message.get("id"):
            import hashlib
            ident = hashlib.sha256(str(message["id"]).encode()).hexdigest()[:32]
            if ident in self.prior_ids:
                return
            self.ids.add(ident)
            key = ("message", ident)
            self.latest_input = measured.input_tokens
            self.peak = max(self.peak, measured.input_tokens)
        elif kind == "turn.completed" or event.get("usage_delta") is True:
            key = ("turn", event.get("turn_id") or event.get("id") or len(self.messages))
        else:
            self.summary = measured
            return
        self.messages[key] = measured

    def snapshot(self, fallback=None):
        summary = self.summary or fallback
        if not self.messages:
            return summary
        total = Usage.known_zero(provider=self.provider, model=self.model)
        for part in self.messages.values():
            total = total.merged(part)
        if summary is None:
            return total
        # The CLI result covers the same work and may include child usage.
        return replace(summary, **{k: max(getattr(summary, k), getattr(total, k))
                                   for k in ("input_tokens", "output_tokens", "cached_input_tokens", "requests")})


class CLIExecutor(NextTurn):
    resume_starts_inference = True
    id = ''
    backend_class: type[Any]
    tools: ToolMode = 'native'
    quota_scope = ''
    supports_resume = True
    supports_sandbox = True
    supports_write = True
    # The CLI has no native access to the checkout. Only the Job bridge
    # (text calls or attempt-local MCP) can operate on the original files.
    isolated_cli = False
    # Stateless command with no native tools or access to the checkout.
    isolated_decision_command = None

    def __init__(self, context: Any):
        self.context = context
        self._attempts: dict[str, AttemptInput] = {}
        self._live: dict[str, LiveTurn] = {}
        self._running: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled: set[str] = set()
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        # Usage accumulated by completed rounds of the attempt currently
        # running in _run_loop, so an outer timeout/cancel can still report
        # the known lower bound instead of discarding it.
        self._inflight_usage: dict[str, Usage] = {}
        # A resumed handle can carry another turn's ID. Each Attempt must
        # checkpoint its own first confirmation, even when that ID is reused.
        self._reported_sessions: dict[str, str] = {}

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities:
        return ExecutorCapabilities(live_input=self.id in {"codex", "claude_code"}, tools=self.tools, resumable=self.supports_resume,
            sandbox=self.supports_sandbox, workspace_write=True,
            usage_reporting=True, structured_output=True, command_evidence=self.id in {'codex', 'claude_code'}, billing='subscription', quota_scope=self.quota_scope,
            scoped_parallel_read=self.supports_sandbox or self.isolated_cli,
            native_workspace=not self.isolated_cli, scoped_workspace_write=self.isolated_cli,
            isolated_decision=self.isolated_decision_command is not None)

    def can_resume_handle(self, handle: Any) -> bool:
        """A process placeholder is not a resumable native CLI session."""
        return (self.supports_resume and isinstance(handle, Mapping)
                and isinstance(handle.get("native_session_id"), str)
                and bool(handle["native_session_id"].strip()))

    async def start(self, attempt: AttemptInput) -> AttemptHandle:
        self._attempts[attempt.attempt_id] = attempt
        return AttemptHandle(attempt.attempt_id, self.id, {'cwd': attempt.workspace.path if attempt.workspace else None,
            'native_session_id': None, 'pid': None, 'started_at': time.time()})

    async def wait(self, handle: AttemptHandle, *, on_progress: Any) -> AttemptResult:
        attempt = self._attempts.get(handle.attempt_id)
        if attempt is None:
            raise ValueError('attempt input is unavailable')
        try:
            return await self._run_with_result_submission(handle, attempt, on_progress, False)
        finally:
            self._attempts.pop(handle.attempt_id, None)

    async def resume(self, handle: AttemptHandle, attempt: AttemptInput, *, on_progress: Any) -> AttemptResult:
        if not self.supports_resume:
            raise NotImplementedError
        return await self._run_with_result_submission(handle, attempt, on_progress, True)

    async def _run_with_result_submission(self, handle, attempt, on_progress, resume):
        from .result_submission import (broker_unavailable, complete_direct, direct_submission,
                                        protected_progress, submission_schema)

        http_tools = bool(attempt.workspace and self.tools == "text_loop" and attempt.tool_ids
                          and self._native_shell_enabled(attempt))
        if http_tools:
            return await self._run(handle, replace(attempt, metadata={**attempt.metadata, "job_http_tools": True}),
                                   on_progress, resume)
        if submission_schema(attempt) is None or attempt.workspace is None:
            result = await self._run(handle, attempt, on_progress, resume)
            from .tool_bridge import unexecuted_native_call
            if self.tools == "native" and result.succeeded and unexecuted_native_call(result.output_text):
                return replace(result, status="failed", failure_class=FailureClass.INVALID_OUTPUT,
                               output_json=None, error_message="本文のツール呼び出しは実行されていません。")
            return result
        # Native MCP needs no workspace shell grant. Other local CLIs can use
        # the loopback API only when their existing command authority permits.
        channel = "mcp" if self.tools == "native" else (
            "http" if self._native_shell_enabled(attempt) else None)
        if channel is None:
            return await self._run(handle, attempt, on_progress, resume)
        async with direct_submission(attempt, channel) as opened:
            if opened is None:
                return broker_unavailable(channel, "結果提出先を開始できません。依頼は送信していません。")
            prepared, slot, token = opened
            from .result_submission import codex_progress
            progress = (codex_progress(on_progress, slot, token) if self.id == "codex"
                        else protected_progress(on_progress, token))
            result = await self._run(handle, prepared, progress, resume)
            return complete_direct(slot, result, channel, token)

    async def deliver(self, handle: AttemptHandle, input_id: str, message: str) -> Receipt:
        if not isinstance(handle, AttemptHandle):
            return "unread"
        turn = self._live.get(handle.attempt_id)
        if turn is None or turn.handle is not handle or handle.attempt_id in self._cancelled:
            return "unread"
        return await turn.deliver(input_id, message)

    async def _kill(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        for turn in self._live.values():
            if turn.process is process:
                await turn.stop()
                if process.returncode is not None:
                    return
                break
        try:
            if os.name == 'nt':
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()

    async def cancel(self, handle: AttemptHandle) -> None:
        self._cancelled.add(handle.attempt_id)
        process = self._running.get(handle.attempt_id)
        task = self._tasks.get(handle.attempt_id)
        if process:
            await self._kill(process)
        # Reaping a child does not unblock a suspended progress/tool callback.
        # Cancel the wait as well, including after ownership was registered.
        if task and task is not asyncio.current_task():
            task.cancel()

    def _transcript_backend(self, attempt: AttemptInput) -> Any | None:
        """途中経過の変換に使う backend（実行に使う instance とは別。保留中の本文などの状態を混ぜない）。"""
        try:
            return self.backend_class(model=attempt.route.model)
        except Exception:
            return None

    def _final_text(self, backend: Any, raw: str) -> str:
        """最終の本文（途中経過の最後の発言として残す）。"""
        try:
            text, _, _ = parse_cli_output(raw)
            if (self.id in _CLI_SUCCESS_VALIDATED or not text) and hasattr(backend, 'parse_output'):
                text = backend.parse_output(raw)
            return str(text or '')
        except Exception:
            return ''

    def _prepare_prompt(self, attempt: AttemptInput, prompt: str) -> str:
        return prompt

    def _command(self, backend: Any, attempt: AttemptInput, prompt: str,
                 session_id: str | None, resume: bool, extra_args: list[str]) -> list[str]:
        from .tool_bridge import job_native_shell_allowed

        assert attempt.workspace is not None
        backend._active_invocation_options = self._options(attempt, session_id, resume)
        backend._active_native_session_action = 'resume' if resume else 'start'
        backend._active_native_session_id = session_id
        backend._active_native_session_ephemeral = False
        owner_native = job_native_shell_allowed(attempt, self.context)
        restricted_references = attempt.metadata.get('scoped_references') and not owner_native
        if self.id == 'antigravity':
            backend.subscription_quota_only = True
            backend._active_add_dirs = list(attempt.workspace.write_paths if restricted_references else attempt.workspace.allowed_paths)
        cmd = backend.get_cli_command(prompt)
        cmd = [x for x in cmd if x not in ('--dangerously-skip-permissions', '--yolo')]
        if self.id == 'antigravity':
            from .tool_bridge import antigravity_job_settings
            antigravity_job_settings(cmd, extra_args, own_shell=bool(owner_native and attempt.metadata.get("owner_delegated")))
            if owner_native:
                cmd.append('--dangerously-skip-permissions')
        elif self.id == 'claude_code':
            shell_enabled = self._native_shell_enabled(attempt)
            if hasattr(backend, 'native_agent_tool_allowlist_args'):
                from .tool_bridge import _server_configs, grants_capability
                native = set()
                if grants_capability(attempt.tool_ids, 'workspace_read') and (owner_native or not attempt.metadata.get('parallel_read')):
                    native.add('read')
                if attempt.workspace.write and grants_capability(attempt.tool_ids, 'workspace_write'):
                    native.add('edit')
                if shell_enabled:
                    native.add('shell')
                if grants_capability(attempt.tool_ids, 'web_read'):
                    native.add('web')
                servers = _server_configs(attempt, self.context)
                exposed = backend.native_agent_tool_allowlist_args(native, servers)
                if servers:  # What is seldom used is told by name, and read once it is needed.
                    exposed[-1] += ',ToolSearch'
                cmd.extend(exposed)
                # The owner's rule for sessions with the fastsh MCP, which a Job does not have.
                settings: dict[str, Any] = {'claudeMdExcludes': ['**/.claude/rules/fastsh.md']}
                if shell_enabled:
                    settings['hooks'] = process_guard.claude_hook(str(trash.process_guard_file()))
                cmd.extend(['--settings', json.dumps(settings)])
                # A non-interactive run cannot answer permission prompts: the
                # granted shell and the Job MCP tools must run unprompted.  The
                # boundary is --tools above plus the worktree (--add-dir).
                approved = (['Read', 'Glob', 'Grep', 'LS'] if 'read' in native else []) + (['Bash'] if 'shell' in native else []) + (['WebSearch', 'WebFetch'] if 'web' in native else []) + [
                    f'mcp__{name}' for name in servers if re.fullmatch(r'[A-Za-z0-9_-]+', str(name))]
                if approved:
                    cmd.extend(['--allowedTools', ','.join(approved)])
            # 書き込まない工程は dontAsk（事前に許した道具だけ動き、それ以外は尋ねずに拒否）。
            # plan では MCP の道具（AoiTalk の道具）を一切実行せず、計画だけ返して「成功」になっていた（本番 11/24）。
            cmd.extend(['--permission-mode', 'acceptEdits' if attempt.workspace.write or attempt.workspace.commands else 'dontAsk'])
            if not attempt.workspace.write:
                cmd.extend(['--disallowedTools', 'Edit,Write,MultiEdit,NotebookEdit' + ('' if shell_enabled else ',Bash')])
            for path in (attempt.workspace.write_paths if restricted_references else attempt.workspace.allowed_paths):
                cmd.extend(['--add-dir', str(path)])
        elif self.id == 'codex':
            cmd.extend(["-c", f"model_auto_compact_token_limit={self._context_target(attempt)}"])
            sandboxed_reader = self._codex_read_shell(attempt)
            if host_is_windows() and (sandboxed_reader or self._sandbox(attempt) == 'workspace-write'):
                cmd.extend(['-c', 'windows.sandbox="unelevated"'])
            from .tool_bridge import grants_capability
            if not sandboxed_reader and not self._native_shell_enabled(attempt):
                cmd.extend(['--disable', 'shell_tool', '--disable', 'unified_exec'])
            # Host account connectors belong to the authenticated personal
            # host owner. Other users must not inherit that account.
            if not (owner_native and attempt.metadata.get("owner_delegated")):
                for feature in _CODEX_HOST_FEATURES:
                    cmd.extend(['--disable', feature])
            if not grants_capability(attempt.tool_ids, 'web_read'):
                cmd.extend(['-c', 'web_search="disabled"'])
            cmd.extend(['--disable', 'multi_agent', '--disable', 'multi_agent_v2'])
        cmd.extend(backend.get_cwd_args(Path(attempt.workspace.path)))
        cmd.extend(extra_args)
        return cmd

    def _context_target(self, attempt) -> int:
        """Where the CLI compacts its conversation: the owner's setting, or ``COMPACT_AT``."""
        from src.aoidots.context_policy import COMPACT_AT, resolve_policy, settings
        config = getattr(self.context, "config", None)
        owner = settings(config)
        if owner.context_window_tokens is None and owner.compaction_percent is None:
            return COMPACT_AT
        policy = resolve_policy(config, owner, provider_key=attempt.route.provider or self.id, base_url="",
                                model_name=attempt.route.model)
        # A percentage of a generic API fallback, or a ceiling above the real window, sets nothing that applies.
        if policy.budget.source == "fallback" or (
                owner.compaction_percent is None and policy.budget.source != "aoidots-setting"):
            return COMPACT_AT
        return max(1, policy.budget.context_window_tokens * policy.compaction_percent // 100 - policy.budget.response_tokens)

    def _compaction_env(self, attempt) -> dict[str, str]:
        target = self._context_target(attempt)
        if self.id == "antigravity":
            return {"AGY_CLI_AUTO_COMPACT_OVERRIDE": str(target)}
        # Claude Code takes no window below 100,000 tokens. A share of that window sets a lower point.
        window = max(100_000, target)
        return {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window),
                **({"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": str(max(1, target * 100 // window))} if target < window else {})}

    async def _git_status(self, cwd: str) -> str | None:
        return await workspace_snapshot(cwd)

    async def _run(self, handle: AttemptHandle, attempt: AttemptInput, on_progress: Any, resume: bool) -> AttemptResult:
        prior = (attempt.resume_handle or {}).get("_attempt_usage") if resume else None
        base = Usage.from_persisted(prior) if prior else Usage.known_zero(provider=self.id, model=attempt.route.model)

        async def cumulative(progress):
            if progress.usage is not None:
                self._inflight_usage[handle.attempt_id] = progress.usage
                progress = replace(progress, usage=base.merged(progress.usage))
            await on_progress(progress)

        result = await self._run_segment(handle, attempt, cumulative, resume)
        if prior:
            return replace(result, usage=base.merged(result.usage),
                           evidence={**result.evidence, "usage_cumulative": True})
        return result

    async def _run_segment(self, handle, attempt, on_progress, resume):
        task = asyncio.current_task()
        if task:
            self._tasks[handle.attempt_id] = task
        side = SideEffects.NONE
        records = ()
        denials = ()

        async def track(progress: AttemptProgress) -> None:
            nonlocal side, records, denials
            records = progress.tool_records or records
            denials = progress.tool_denials or denials
            if progress.side_effects != SideEffects.NONE:
                side = progress.side_effects
            await on_progress(progress)
        # Unknown until a round completes: a timeout during the first round
        # must not report a proven zero for a process that did run.
        self._inflight_usage[handle.attempt_id] = Usage(provider=self.id, model=attempt.route.model)
        try:
            execution = self._run_loop(handle, attempt, track, resume)
            if attempt.budget.timeout_seconds:
                return await asyncio.wait_for(execution, timeout=attempt.budget.timeout_seconds)
            return await execution
        except asyncio.TimeoutError:
            # The loop may have been stopped mid-round (e.g. waiting on a
            # tool): keep the completed rounds as a known lower bound
            # instead of discarding them for a fresh unknown zero.
            usage = self._inflight_usage.get(handle.attempt_id) or Usage(provider=self.id)
            return AttemptResult('failed', '', None, (), usage, side,
                classify_failure(TimeoutError(), side_effects=side), 'CLI timed out',
                evidence={"tool_calls": records, "tool_denials": denials})
        except asyncio.CancelledError:
            usage = self._inflight_usage.get(handle.attempt_id) or Usage(provider=self.id)
            return AttemptResult('failed', '', None, (), usage, side,
                FailureClass.CANCELLED, 'cancelled',
                evidence={"tool_calls": records, "tool_denials": denials})
        finally:
            self._tasks.pop(handle.attempt_id, None)
            self._cancelled.discard(handle.attempt_id)
            self._inflight_usage.pop(handle.attempt_id, None)
            self._reported_sessions.pop(handle.attempt_id, None)

    async def _run_loop(self, handle: AttemptHandle, attempt: AttemptInput, on_progress: Any, resume: bool) -> AttemptResult:
        if self.tools == "text_loop" and attempt.metadata.get("job_http_tools"):
            from .native_job import run_direct_tools
            if not attempt.workspace or not self._native_shell_enabled(attempt):
                return AttemptResult("failed", "", None, (), Usage.known_zero(provider=self.id), SideEffects.NONE,
                                     FailureClass.TOOL_DENIED, "HTTP ツールの実行権限が変更されました。")
            return await run_direct_tools(self, handle, attempt, on_progress, resume)
        if self.tools != "text_loop" or not attempt.tool_ids:
            return await self._run_once(handle, attempt, on_progress, resume)
        registry = build_job_registry(attempt, self.context)
        side = SideEffects.NONE
        from .api_context import text_size

        history_rounds: list[tuple[str, int]] = []
        history_tokens = 0
        history_dropped = False
        history_limit = None
        fresh_reply_limit = 0
        from src.aoidots.context_policy import resolve_policy, settings
        policy = resolve_policy(self.context.config, settings(self.context.config),
                                provider_key=attempt.route.provider or self.id, base_url="",
                                model_name=attempt.route.model)
        input_limit = max(1, policy.budget.context_window_tokens * policy.compaction_percent // 100
                          - policy.budget.response_tokens)
        history_limit = min(policy.retain_history_tokens, input_limit)
        if policy.window_known:
            # Match the text adapter's actual granted catalog and source
            # prompt. Reserve room for the wrapper, notices and handoff.
            fixed = [attempt.system_prompt or "", attempt.instruction,
                     attempt.interrupted_summary or "", cli_text_tool_context(attempt, registry)]
            fixed += [f"{d.title}\n{d.text}" for d in attempt.documents]
            fresh_reply_limit = max(0, input_limit - text_size("\n\n".join(fixed))[1] - 2048)
        rounds = attempt.budget.max_tool_rounds
        result = None
        total_usage = Usage.known_zero(provider=self.id, model=attempt.route.model)
        last_resume = None
        previous_output = ''
        previous_output_chars = 0
        round_output = ''
        round_output_chars = 0
        tool_records: list[dict[str, Any]] = []
        tool_denials: list[dict[str, Any]] = []

        def finish(outcome: AttemptResult) -> AttemptResult:
            evidence = dict(outcome.evidence or {})
            if tool_records:
                evidence["tool_calls"] = tool_evidence.limit_records(tool_records, tool_evidence.MAX_ATTEMPT_RECORDS)
            if tool_denials:
                evidence["tool_denials"] = tool_evidence.limit_records(tool_denials, tool_evidence.MAX_ATTEMPT_RECORDS)
            return replace(outcome, evidence=evidence)

        async def forward(progress: AttemptProgress) -> None:
            nonlocal side, round_output, round_output_chars
            if progress.side_effects != SideEffects.NONE:
                side = progress.side_effects
            if progress.partial_output is not None:
                round_output = progress.partial_output
                round_output_chars = progress.partial_output_total_chars or len(round_output)
                joined = previous_output + round_output
                if progress.partial_output_total_chars is not None or previous_output_chars > len(previous_output):
                    progress = replace(progress, partial_output=joined[-_CLI_PROGRESS_TAIL_CHARS:],
                                       partial_output_total_chars=previous_output_chars + round_output_chars)
                else:
                    progress = replace(progress, partial_output=joined)
            if progress.tool_records:
                progress = replace(progress, tool_records=tuple(tool_evidence.limit_records(
                    [*tool_records, *progress.tool_records], tool_evidence.MAX_ATTEMPT_RECORDS)))
            if progress.usage is not None:
                progress = replace(progress, usage=total_usage.merged(progress.usage))
            await on_progress(replace(progress, side_effects=side))
        index = -1
        while True:
            index += 1
            if attempt.budget.measured_usage_exhausted(total_usage):
                return finish(AttemptResult("failed", previous_output, None, (), total_usage, side,
                                            FailureClass.BUDGET_EXCEEDED, "明示された利用予算に達しました"))
            round_output = ''
            round_output_chars = 0
            history = "".join(text for text, _ in history_rounds)
            if history_dropped:
                saved = tool_evidence.render([("同じ試行", tool_records)], limit=min(history_limit or 1024, 2048))
                omission = "\n\n古いツール往復の本文を省略しました。操作前に実行記録と状態を確認してください。"
                history = omission + "\n" + saved + history
            current = replace(attempt, instruction=attempt.instruction + history)
            try:
                result = await self._run_once(handle, current, forward, resume and index == 0)
            except asyncio.CancelledError:
                # This round did not return a usage measurement. Keep all
                # completed totals as lower bounds, including any cost.
                self._inflight_usage[handle.attempt_id] = self._inflight_usage[handle.attempt_id].merged(
                    Usage(provider=self.id, model=attempt.route.model))
                raise
            previous_output = (previous_output + round_output)[-_CLI_PROGRESS_TAIL_CHARS:]
            previous_output_chars += round_output_chars
            usage = result.usage
            # Merging keeps a field known only when both sides know it, so
            # one unmeasured round keeps the total unknown while preserving
            # the known lower bound.
            total_usage = total_usage.merged(usage)
            self._inflight_usage[handle.attempt_id] = total_usage
            last_resume = result.resume_handle or last_resume
            keep_handle = not result.evidence.get("response_timeout")
            result = replace(result, usage=total_usage, resume_handle=last_resume if keep_handle else None)
            if result.side_effects != SideEffects.NONE:
                side = result.side_effects
            tool_records.extend(result.evidence.get("tool_calls") or ())
            if not result.succeeded:
                return finish(replace(result, side_effects=side))
            calls = parse_text_calls(result.output_text)
            malformed = not calls and has_unparsed_tool_markup(result.output_text)
            if not calls and not malformed:
                return finish(replace(result, side_effects=side))
            if rounds is not None and index >= rounds:
                return finish(replace(result, status='failed', failure_class=FailureClass.BUDGET_EXCEEDED,
                    error_message='tool round limit exceeded', side_effects=side,
                    evidence={**dict(result.evidence or {}), "budget_scope": "attempt_tool_rounds"}))
            responses = []
            if malformed:
                outcome = ToolCallOutcome.rejected('ツール呼び出しを解釈できませんでした。引数を確認してください。')
                tool_records.append(outcome.record(len(tool_records) + 1, "tool_call", {}))
                responses.append(outcome.feedback())
            batch_reads = {}
            for call in calls:
                call = normalize_text_call(registry, call)
                name, args = str(call.get('name') or ''), call.get('args') or {}
                lookup = getattr(registry, "get", None)
                definition = lookup(name) if callable(lookup) else None
                effect = getattr(definition, "side_effect", "none" if callable(lookup) else None)
                # Share an identical successful read only within this single
                # model response, never across a mutation or another turn.
                reusable = (definition is not None and not tool_may_have_effects(effect)
                            and not call.get("argument_error")
                            and name in {"get_task", "docs_read", "read_file"})
                if not reusable:
                    batch_reads.clear()
                elif (key := fingerprint(name, args)) in batch_reads:
                    responses.append({"call": call, "reused_result_index": batch_reads[key],
                                      "note": "同じ要求の結果はこの応答内の指定位置（0始まり）を参照してください。"})
                    continue
                candidate_side = SideEffects.STARTED if tool_may_have_effects(effect) and side == SideEffects.NONE else side
                await on_progress(AttemptProgress(summary='ツール実行中', tool_calls=len(tool_records) + 1,
                                                  side_effects=candidate_side))
                try:
                    outcome = await invoke_job_tool(
                        lambda: execute_text_call(registry, attempt, call, self.context), side_effect=effect,
                        attempt=attempt, context=self.context, tool_name=name, arguments=args)
                except asyncio.CancelledError:
                    interrupted = ToolCallOutcome(False, error="ツール実行が中断され、結果を確認できませんでした。",
                                                  executed=None, side_effects="unknown" if tool_may_have_effects(effect) else "none")
                    tool_records.append(interrupted.record(len(tool_records) + 1, name, args))
                    await on_progress(AttemptProgress(
                        summary='ツール実行を中断', tool_calls=len(tool_records), side_effects=candidate_side,
                        tool_records=tuple(tool_evidence.limit_records(tool_records, tool_evidence.MAX_ATTEMPT_RECORDS)),
                        tool_denials=tuple(tool_denials),
                    ))
                    raise
                if outcome.side_effects != "none" and side == SideEffects.NONE:
                    side = SideEffects.STARTED
                tool_records.append(outcome.record(len(tool_records) + 1, name, args))
                if outcome.denial:
                    tool_denials.append(outcome.denial)
                if reusable and outcome.success:
                    batch_reads[key] = len(responses)
                responses.append({"call": call, **outcome.feedback()})
                await on_progress(AttemptProgress(
                    summary='ツール実行結果', tool_calls=len(tool_records), side_effects=side,
                    tool_records=tuple(tool_evidence.limit_records(tool_records, tool_evidence.MAX_ATTEMPT_RECORDS)),
                    tool_denials=tuple(tool_denials),
                ))
            prose = re.split(r'\[TOOL_CALL\s*:|<\|tool_call', result.output_text or '', maxsplit=1, flags=re.IGNORECASE)[0]
            feedback = json.dumps(responses, ensure_ascii=False, default=str, separators=(",", ":"))
            # The feedback already carries each parsed call, including its arguments.
            turn = '\n\nAssistant:\n' + prose + '\nTool results:\n' + feedback
            tokens = text_size(turn)[1] if history_limit is not None else 0
            if history_limit is not None and tokens > max(history_limit, fresh_reply_limit):
                current_records = tool_records[-len(responses):] if responses else []
                evidence = tool_evidence.compact(current_records, limit=4)
                note = "\n\n直前のツール応答の一部は文脈の上限で省略しました。既済みの操作は繰り返さないでください。\n"
                while evidence and text_size(note + json.dumps(evidence, ensure_ascii=False))[1] > history_limit:
                    evidence.pop(0)
                turn = note + json.dumps(evidence, ensure_ascii=False)
                tokens = text_size(turn)[1]
                history_dropped = True
            history_rounds.append((turn, tokens))
            history_tokens += tokens
            while history_limit is not None and history_tokens > history_limit:
                # A current result can use remaining prompt capacity without
                # granting the same exception to any older round.
                if len(history_rounds) == 1 and tokens <= fresh_reply_limit:
                    break
                _, dropped_tokens = history_rounds.pop(0)
                history_tokens -= dropped_tokens
                history_dropped = True

    def _dispatch_policy_hold(self, attempt):
        from .. import model_ledger, model_selection

        config = getattr(self.context, "config", None)
        if model_ledger.disabled_for_new_dispatch(config, attempt.route):
            return "model_disabled"
        from ..purpose_selection import match
        meta = getattr(attempt, "metadata", None) or {}
        role = meta.get("aoidots_model_policy_role")
        policy = model_selection.settings(config)
        if role or match(policy, attempt.route.executor, attempt.route.provider, attempt.route.model):
            return model_selection.dispatch_block_reason(
                attempt.route.model, role or "worker", policy,
                executor=attempt.route.executor, provider=attempt.route.provider,
                difficulty=meta.get("aoidots_model_policy_difficulty"), config=config,
                release=model_selection.NOMINATED if meta.get("owner_named") is True else None,
            )
        return None

    async def _run_once(self, handle: AttemptHandle, attempt: AttemptInput, on_progress: Any, resume: bool) -> AttemptResult:
        side = SideEffects.NONE
        def failed(kind: FailureClass, message: str, usage: Usage, *, evidence=None) -> AttemptResult:
            # No default: every failure must say whether its zero is proven
            # (pre-dispatch) or merely unmeasured (post-dispatch).
            return AttemptResult('failed', '', None, (), usage, side, kind, message, evidence=evidence or {})
        from ..team_composition import harness_paused
        if harness_paused(getattr(self.context, 'config', None), self.id, attempt.route.provider):
            return failed(FailureClass.UNAVAILABLE, 'AoiDots harness is paused',
                          Usage.known_zero(provider=self.id))
        if hold := self._dispatch_policy_hold(attempt):
            return failed(FailureClass.UNAVAILABLE, hold, Usage.known_zero(provider=self.id))
        has_workspace = attempt.workspace is not None
        reader = read_only_chat(attempt)
        decision_command = (self.isolated_decision_command
                            if not has_workspace or reader and not self.supports_sandbox else None)
        isolated = self.isolated_cli or decision_command is not None
        if reader and not (self.supports_sandbox or isolated):
            # A status check after the process exits cannot prevent a concurrent edit.
            return failed(FailureClass.UNAVAILABLE, f"{self.id} では読み取り専用で作業できません。",
                          Usage.known_zero(provider=self.id))
        if resume and decision_command is not None:
            return failed(FailureClass.UNAVAILABLE, "読み取り専用の実行では前の会話を開けません。",
                          Usage.known_zero(provider=self.id))
        if not has_workspace and not isolated:
            return failed(FailureClass.UNAVAILABLE, 'CLI requires a workspace',
                          Usage.known_zero(provider=self.id))
        stream_usage = StreamUsage(self.id, attempt.route.model,
                                   (attempt.resume_handle or {}).get("_usage_ids", ()) if resume else ())
        backend = self.backend_class(model=attempt.route.model)
        try:
            extra_args, tool_context = (([], "") if attempt.metadata.get("job_http_tools")
                                        else prepare_cli(attempt, self.context, backend, self.tools))
        except ToolDenied as exc:
            return failed(FailureClass.TOOL_DENIED, str(exc), Usage.known_zero(provider=self.id))
        # A process still needs a cwd for a decision with no workspace. Keep
        # this private to the launch, after tool preparation. The text loop
        # and MCP handlers retain the original, unmodified Attempt.
        temp_dir = job_temp_dir(attempt.job_id, attempt.attempt_id)
        if not has_workspace:
            attempt = replace(attempt, workspace=WorkspaceSpec(str(temp_dir), False))
        assert attempt.workspace is not None
        assert isinstance(handle.state, dict)
        handle_state = handle.state
        resume_data = attempt.resume_handle or handle.state.get('resume_handle') or handle.state
        session_id = resume_data.get('native_session_id') if resume else None
        if resume and (not session_id or resume_data.get('cwd') != attempt.workspace.path):
            cleanup_cli(extra_args)
            await asyncio.to_thread(release_job_temp_dir, attempt.job_id, attempt.attempt_id)
            return failed(FailureClass.UNAVAILABLE, 'native session or workspace is unavailable',
                          Usage.known_zero(provider=self.id))
        unique_documents = dict.fromkeys((d.title, d.text) for d in attempt.documents)
        documents = '\n\n'.join(f'{title}\n{text}' for title, text in unique_documents)
        instruction = attempt.instruction
        prompt = '\n\n'.join(x for x in (attempt.system_prompt, tool_context, documents, attempt.interrupted_summary, instruction) if x)
        # 渡した全文の目録（区分名とバイト数）。指示のずれを調べる時に、何がどれだけ足されたかを見る。
        prompt_sections: list[tuple[str, str]] = [('担当の役割と規則', attempt.system_prompt or ''), ('ツールの説明', tool_context or ''),
            *[(f'資料: {title}', f'{title}\n{text}') for title, text in unique_documents],
            ('中断前の経過', attempt.interrupted_summary or ''), ('指示', instruction)]
        if self.tools != 'native':
            from .tool_bridge import job_command_environment_note
            if host_note := job_command_environment_note(
                    attempt, self.context, text_loop=self.tools == 'text_loop' and not attempt.metadata.get("job_http_tools")):
                prompt += '\n\n' + host_note

        workspace = attempt.workspace
        writable = set(workspace.write_paths) if workspace.write else set()
        readonly = [str(p) for p in workspace.allowed_paths if str(p) != str(workspace.path) and str(p) not in writable]
        access = '書き込み可' if workspace.write else '読み取りだけ'
        if has_workspace:
            prompt += f'\n\n【作業できる場所】\n- 作業ディレクトリ（{access}）: {workspace.path}'
            if readonly:
                prompt += '\n- 参照する場所: ' + ', '.join(readonly)
                if attempt.metadata.get('scoped_references') and not self._native_shell_enabled(attempt):
                    prompt += '\n参照先では AoiTalk の一覧・読み取り・検索ツールを使ってください。'
            if writable:
                prompt += '\n- 書き込みもできる場所: ' + ', '.join(sorted(writable))
        if has_workspace and not resume:  # A resumed session has read these. Where it may write can have changed since.
            prompt += '\n一時ファイルは環境変数 TEMP の場所に置く（毎回消えます）。検証で起動したプロセスは止める。'
            from .tool_bridge import can_run_commands
            if self._native_shell_enabled(attempt) or ((workspace.write or workspace.commands) and can_run_commands(attempt.tool_ids)):
                prompt += '\n' + process_guard.RULE
            if workspace.write and host_is_windows() and self._native_shell_enabled(attempt):
                prompt += '\n' + trash.how_to()
            if not workspace.write:
                prompt += '\nこの工程ではファイルを作成・変更・削除しない。'
        prompt = self._prepare_prompt(attempt, prompt)
        async def workspace_status():
            # An immutable export has no Git metadata. Probing from inside it would inspect an unrelated ancestor repo.
            if not has_workspace or attempt.metadata.get("base_snapshot"):
                return None
            return await self._git_status(workspace.path)
        # Chat writers already have a durable before/after snapshot and are
        # marked STARTED on launch. Keep polling for activity during the turn.
        chat_writer = workspace.write and attempt.input_id is not None
        initial_status = None if chat_writer else await workspace_status()
        reader: asyncio.Task[None] | None = None
        stderr_reader: asyncio.Task[str] | None = None
        stderr = ""
        recorder: transcript.TranscriptRecorder | None = None
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        chunks: list[bytes] = []
        live: LiveTurn | None = None
        try:
            use_stdin = getattr(backend, 'prompt_stdin_supported', True)
            temp_dir.mkdir(parents=True, exist_ok=True)
            prompt_file: Path | None = None
            prompt_stdin: Path | None = None
            if use_stdin:
                command_prompt = ''
            else:
                prompt_file = temp_dir / 'prompt.txt'
                prompt_file.write_text(prompt, encoding='utf-8')
                command_prompt = f'次の UTF-8 ファイルの指示を読んで実行してください: {prompt_file}'
                if self.id in ('antigravity', 'grok'):
                    attempt = replace(attempt, workspace=replace(attempt.workspace,
                        allowed_paths=(*attempt.workspace.allowed_paths, str(temp_dir))))
            if decision_command is not None:
                cmd = decision_command(backend, attempt, command_prompt, temp_dir)
            else:
                cmd = self._command(backend, attempt, command_prompt, session_id, resume, extra_args)
                if self.id == 'antigravity':
                    cmd = _with_prompt(cmd, command_prompt, prompt)
            # Permit the CLI sandbox to use only this attempt's scratch area,
            # independently of the user's explicitly writable directories.
            if self.id == 'claude_code' and (workspace.write or workspace.commands):
                cmd.extend(['--add-dir', str(temp_dir)])
            live_turn = getattr(backend, "live_turn", None)
            if use_stdin and not live_turn:
                prompt_stdin = temp_dir / 'prompt.stdin.txt'
                prompt_stdin.write_bytes(prompt.encode('utf-8'))
            # Only an explicit, unambiguous CLI model matching the selected
            # direct route is evidence; defaults and pool choices are not.
            model_positions = [i for i, arg in enumerate(cmd) if arg == '--model']
            explicit_model = (cmd[model_positions[0] + 1]
                              if len(model_positions) == 1 and model_positions[0] + 1 < len(cmd) else None)
            if live_turn and self.id == "codex":
                explicit_model = attempt.route.model
            direct_providers = {'codex': 'codex-cli', 'claude_code': 'claude-cli',
                                'antigravity': 'antigravity-cli', 'grok': 'grok-cli', 'mistral_vibe': 'mistral-vibe-cli', 'opencode_free': 'opencode-free-cli'}
            dispatched = (attempt.route.provider == direct_providers.get(self.id)
                          and bool(explicit_model) and explicit_model == attempt.route.model)
            if os.name == 'nt' and cmd[0].lower().endswith(('.cmd', '.bat')):
                cmd = [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/s', '/c', subprocess.list2cmdline(cmd)]
            launch_dir = str(temp_dir) if isolated else workspace.path
            kwargs: dict[str, Any] = {'cwd': launch_dir, 'env': backend.get_subprocess_env(),
                'stdout': asyncio.subprocess.PIPE, 'stderr': asyncio.subprocess.STDOUT,
                'stdin': asyncio.subprocess.DEVNULL}
            if self.id in {"codex", "claude_code", "antigravity"}:
                for name in tuple(kwargs["env"]):
                    if name.upper() in {"OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY",
                                       "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                                       "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                                       "CLAUDE_CODE_USE_FOUNDRY", "GOOGLE_GENAI_USE_VERTEXAI"}:
                        kwargs["env"].pop(name)
            if self.id == "claude_code":
                # Its own 30 seconds end before a busy PC has started Python. The CLI then works without AoiTalk's tools.
                kwargs["env"]["MCP_TIMEOUT"] = str(MCP_START_SECONDS * 1000)
                kwargs["env"]["CLAUDE_CODE_MCP_STARTUP_WAIT_MS"] = str(MCP_START_SECONDS * 1000)
                # Its notes on the owner's own sessions. A Job gets what it needs from AoiTalk's memory.
                kwargs["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
            if self.id in ("claude_code", "antigravity"):
                kwargs["env"].update(self._compaction_env(attempt))
            if live_turn:
                kwargs["stdin"] = asyncio.subprocess.PIPE
                kwargs["stderr"] = asyncio.subprocess.PIPE
            if self.id == "grok":
                # Grok emits JSONL on stdout even when startup hooks/MCP warn on stderr.
                # Never feed diagnostics to the transcript or the text tool loop.
                kwargs["stderr"] = asyncio.subprocess.PIPE
            kwargs['env'].update({
                'AOITALK_WORKSPACES_DIR': str(get_workspaces_root()),
                'AOITALK_JOB_ID': str(attempt.job_id),
                'AOITALK_JOB_STEP_ID': str(attempt.step_id),
                'AOITALK_JOB_ATTEMPT_ID': str(attempt.attempt_id),
                'AOITALK_JOB_OWNER_USER_ID': str(attempt.owner_user_id),
                'AOITALK_JOB_AGENT_ID': str(attempt.agent_id),
                'AOITALK_JOB_AGENT_REVISION_ID': str(attempt.agent_revision_id),
                'AOITALK_JOB_TOOL_IDS': ','.join(attempt.tool_ids),
                'AOITALK_JOB_PROJECT_ID': str(attempt.project_id or ''),
                'AOITALK_JOB_CONVERSATION_SESSION_ID': str((attempt.metadata or {}).get('conversation_session_id') or ''),
            })
            if host_is_windows() and self._native_shell_enabled(attempt):
                kwargs['env'].update(trash.environment(str(attempt.job_id), [workspace.path, temp_dir]))
            if isolated:
                # The Job temp root can itself be nested in a service checkout.
                kwargs['env']['GIT_CEILING_DIRECTORIES'] = str(temp_dir.parent)
            elif attempt.metadata.get('base_snapshot'):
                kwargs['env']['GIT_CEILING_DIRECTORIES'] = str(Path(workspace.path).parent)
            # Read-only investigations also run commands and their libraries
            # may create scratch files. Keep all of them attempt-owned.
            kwargs['env'].update({name: str(temp_dir) for name in _TEMP_ENV_NAMES})
            if self.id in ('claude_code', 'antigravity'):
                # Global fastsh enforcement hooks must not deny an otherwise authorized shell.
                kwargs['env']['FASTSH_DISABLE_HOOK'] = '1'
            if os.name == 'nt':
                # Its builds give way to the screens and the browser.
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
            else:
                kwargs['start_new_session'] = True
            if handle.attempt_id in self._cancelled:
                return failed(FailureClass.CANCELLED, 'cancelled',
                              Usage.known_zero(provider=self.id))
            # Side effects can only start once the CLI process exists; a
            # missing executable is an unavailable route with no effects.
            stdin_file = open(prompt_stdin, 'rb') if prompt_stdin is not None else None
            try:
                if stdin_file is not None:
                    kwargs['stdin'] = stdin_file
                if hold := self._dispatch_policy_hold(attempt):
                    return failed(FailureClass.UNAVAILABLE, hold, Usage.known_zero(provider=self.id))
                process = await spawn_cli(*cmd, **kwargs)
            except OSError as exc:
                return failed(FailureClass.UNAVAILABLE, f'{self.id} のCLIを起動できませんでした（{type(exc).__name__}）',
                              Usage.known_zero(provider=self.id), evidence={'cli_launch_failed': type(exc).__name__})
            finally:
                if stdin_file is not None:
                    stdin_file.close()
            # Own the child before the first cancellable progress callback so
            # timeout/cancel can always find and reap the spawned process.
            self._running[handle.attempt_id] = process
            handle.state['pid'] = process.pid
            if live_turn:
                live = self._live[handle.attempt_id] = live_turn(handle, attempt, process)
            if (live or self.id == "grok") and process.stderr is not None:
                stderr_reader = asyncio.create_task(_read_diagnostic_tail(process.stderr))
            if live and self.id == "codex":
                # Only initialize here. The reader sends the task after the
                # launch record and cancellation check below.
                try:
                    live.begin(prompt)
                except (OSError, RuntimeError):
                    live.finish("Codex を初期化できませんでした。")
            if dispatched:
                await on_progress(AttemptProgress(summary='CLI 実行を開始',
                    dispatched_provider=attempt.route.provider, dispatched_model=explicit_model))
            # For unguarded read-only backends an unavailable snapshot cannot
            # establish that the child left the workspace untouched. Conservatively
            # report an uncertain effect once the child exists.
            unguarded_read = not workspace.write and not (self.supports_sandbox or isolated)
            if unguarded_read and initial_status is None:
                side = SideEffects.STARTED
                await on_progress(AttemptProgress(summary='作業ツリーの変更を検証できません', side_effects=side))
            if workspace.write or workspace.commands or (self.tools == 'native' and attempt.tool_ids):
                side = SideEffects.STARTED
                # Native tools may operate before their receipts become observable.
                await on_progress(AttemptProgress(summary='CLI プロセスを起動しました', side_effects=side))
            if handle.attempt_id in self._cancelled:
                await self._kill(process)
            known = sum(len(text.encode('utf-8')) for _, text in prompt_sections)
            rest = max(0, len(prompt.encode('utf-8')) - known)
            await on_progress(AttemptProgress(summary='担当に指示を渡しました', side_effects=side, prompt_text=prompt,
                prompt_manifest=transcript.prompt_manifest([*prompt_sections, ('実行権限・作業場所・出力形式の説明', 'x' * rest)])))
            recorder = transcript.TranscriptRecorder(self._transcript_backend(attempt))
            loop = asyncio.get_running_loop()
            last_output = loop.time()
            idle_limit = response_timeout_seconds(self.id)
            active_tools: set[str] = set()
            child_activity = None
            event_buffer = ''
            async def read_output() -> None:
                nonlocal last_output, event_buffer
                tail = ''
                total_chars = 0
                reported_chars = 0
                last_reported = float('-inf')
                session_changes: list[str] = []
                codex_turn = False

                def note_session(value: str) -> None:
                    if decision_command is not None:
                        return  # A stateless process may still report an id.
                    # Multiple IDs can arrive in one stdout read. Coalesce
                    # repeats across chunks and tool rounds, preserving order.
                    previous = session_changes[-1] if session_changes else self._reported_sessions.get(handle.attempt_id)
                    if value != previous:
                        session_changes.append(value)

                async def report(force=False):
                    nonlocal reported_chars, last_reported
                    events = recorder.take(force=force)
                    if not (force or events or session_changes or loop.time() - last_reported >= _CLI_PROGRESS_INTERVAL):
                        return
                    if total_chars != reported_chars or events:
                        await on_progress(AttemptProgress(summary='CLI 実行中', partial_output=tail, side_effects=side,
                                                          partial_output_total_chars=total_chars, transcript=events,
                                                          usage=stream_usage.snapshot(), usage_ids=tuple(stream_usage.ids)))
                        reported_chars = total_chars
                    for streaming_session in session_changes:
                        handle_state['native_session_id'] = streaming_session
                        await on_progress(AttemptProgress(summary='CLI セッション開始', side_effects=side,
                            resume_handle={'native_session_id': streaming_session, 'cwd': workspace.path}))
                        self._reported_sessions[handle.attempt_id] = streaming_session
                    session_changes.clear()
                    last_reported = loop.time()

                assert process is not None and process.stdout is not None
                stdout = process.stdout
                while True:
                    chunk = await stdout.read(65536)
                    if live:
                        if chunk:
                            last_output = loop.time()
                        previous_model = live.model
                        try:
                            chunk = live.feed(chunk or b"\n") if chunk or live.buffer else b""
                        except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError):
                            live.finish("担当からの応答を読み取れませんでした。")
                            break
                        if live.model and live.model != previous_model and live.model != attempt.route.model:
                            await on_progress(AttemptProgress("実際に応答したモデル", dispatched_provider=attempt.route.provider,
                                                              dispatched_model=live.model, side_effects=side))
                        if not chunk and not stdout.at_eof():
                            continue
                    if not chunk:
                        break
                    chunks.append(chunk)
                    decoded = decoder.decode(chunk)
                    recorder.feed(decoded)
                    tail = (tail + decoded)[-_CLI_PROGRESS_TAIL_CHARS:]
                    total_chars += len(decoded)
                    last_output = loop.time()
                    event_buffer += decoded
                    lines = event_buffer.split('\n')
                    event_buffer = lines.pop()
                    closed = False
                    for line in lines:
                        try:
                            event = json.loads(line)
                            if not isinstance(event, dict):
                                continue
                            stream_usage.feed(event)
                            if self.id == "codex":
                                if event.get("type") == "turn.started":
                                    codex_turn, closed = True, False
                                elif event.get("type") == "turn.completed" and codex_turn:
                                    codex_turn, closed = False, True
                                elif event.get("type") in {"turn.failed", "error"}:
                                    codex_turn, closed = False, False
                            native_session = (event.get('session_id') or event.get('thread_id') or event.get('conversation_id')
                                              or (event.get('sessionID') if self.id == 'opencode_free' else None))
                            if native_session:
                                note_session(str(native_session))
                            if idle_limit is not None or self.id == "codex":
                                if self.id == 'grok':
                                    from src.llm.cli_backends.grok import _event_payload
                                    payload = _event_payload(event)
                                    kind = str(event.get('type') or payload.get('type') or payload.get('sessionUpdate')
                                               or payload.get('event') or event.get('method') or '').strip().lower().replace('-', '_').replace('.', '_')
                                    tool_id = str(payload.get('id') or payload.get('call_id') or payload.get('tool_call_id')
                                                  or event.get('id') or event.get('call_id') or 'cli-tool')
                                    if kind in {'tool', 'tool_start', 'tool_started', 'tool_use', 'tool_call', 'command', 'command_execution', 'shell'}:
                                        active_tools.add(tool_id)
                                    elif kind in {'tool_end', 'tool_completed', 'tool_result', 'command_completed', 'command_execution_completed'}:
                                        active_tools.discard(tool_id)
                                        last_output = loop.time()
                                elif self.id == 'antigravity':
                                    step = event.get('step_update')
                                    if isinstance(step, dict) and str(step.get('step_type') or '').lower() == 'tool':
                                        info = step.get('tool_info') if isinstance(step.get('tool_info'), dict) else {}
                                        tool_id = str(step.get('id') or info.get('id') or 'cli-tool')
                                        state = str(info.get('status') or step.get('state') or '').strip().lower()
                                        if state in {'started', 'running', 'in_progress', 'executing', 'pending'}:
                                            active_tools.add(tool_id)
                                        elif state in {'completed', 'complete', 'success', 'succeeded', 'done', 'error', 'failed', 'denied', 'cancelled'}:
                                            active_tools.discard(tool_id)
                                            last_output = loop.time()
                                item = event.get('item') or {}
                                if isinstance(item, dict) and item.get('type') in {'command_execution', 'tool_call', 'mcp_tool_call'}:
                                    tool_id = str(item.get('id') or item.get('call_id') or 'cli-tool')
                                    if event.get('type') in {'item.started', 'item.created'}:
                                        active_tools.add(tool_id)
                                    elif event.get('type') in {'item.completed', 'item.failed'}:
                                        active_tools.discard(tool_id)
                                        last_output = loop.time()
                                message = event.get('message') or {}
                                content = message.get('content', []) if isinstance(message, dict) else []
                                for block in content if isinstance(content, list) else []:
                                    if not isinstance(block, dict):
                                        continue
                                    if block.get('type') == 'tool_use':
                                        active_tools.add(str(block.get('id') or 'cli-tool'))
                                    elif block.get('type') == 'tool_result':
                                        active_tools.discard(str(block.get('tool_use_id') or 'cli-tool'))
                                        last_output = loop.time()
                        except Exception:
                            last_output = loop.time()
                    await report(force=closed)
                    if closed and not active_tools:
                        # EOF and exit can be delayed by an inherited Windows
                        # pipe. Keep the workspace fence until normal reaping.
                        await on_progress(AttemptProgress(
                            "Codexターン終了、プロセス回収待ち", cli_turn_closed=True, side_effects=side,
                            usage=stream_usage.snapshot(), usage_ids=tuple(stream_usage.ids)))
                # EOF may arrive before the progress interval. Preserve the
                # last preview and all pending transcript events.
                decoded = decoder.decode(b'', final=True)
                if decoded:
                    recorder.feed(decoded)
                    tail = (tail + decoded)[-_CLI_PROGRESS_TAIL_CHARS:]
                    total_chars += len(decoded)
                if event_buffer:
                    try:
                        trailing = json.loads(event_buffer)
                        if isinstance(trailing, dict):
                            stream_usage.feed(trailing)
                    except ValueError:
                        pass
                    _, _, trailing_session = parse_cli_output(event_buffer)
                    if trailing_session:
                        note_session(trailing_session)
                await report(force=True)
            if live and self.id != "codex":
                try:
                    live.begin(prompt)
                except (OSError, RuntimeError):
                    live.finish("担当に指示を渡せませんでした。")
            reader = asyncio.create_task(read_output())
            deadline = time.monotonic() + attempt.budget.timeout_seconds if attempt.budget.timeout_seconds else None
            timed_out = False
            response_timed_out = False
            last_report = time.monotonic()
            last_status = initial_status
            while process.returncode is None:
                interval = min(1.0, max(0.0, deadline - time.monotonic())) if deadline else 1.0
                # Active commands receive extra silence allowance, not an
                # unlimited exemption. Lease heartbeats are not CLI output.
                silence_limit = idle_limit * 2 if active_tools and idle_limit is not None else idle_limit
                if silence_limit is not None:
                    interval = min(interval, max(0.0, silence_limit - (loop.time() - last_output)))
                try:
                    # A shielded wait survives each polling timeout and leaves
                    # a new task behind until the child exits.  Cancelling the
                    # wait does not terminate the process; it only removes this
                    # iteration's waiter.
                    await asyncio.wait_for(process.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    if deadline and time.monotonic() >= deadline:
                        timed_out = True
                        await self._kill(process)
                        break
                if process.returncode is not None:
                    # The final observation after draining output also covers
                    # the successful wait. A live poll here would be redundant.
                    break
                current = None if chat_writer and idle_limit is None else await workspace_status()
                if current is not None and last_status is not None and current != last_status:
                    last_output = loop.time()
                if current is not None:
                    last_status = current
                if initial_status is not None and current is not None and current != initial_status and side == SideEffects.NONE:
                    side = SideEffects.STARTED
                    await on_progress(AttemptProgress(summary='CLI 実行中', side_effects=side))
                if time.monotonic() - last_report >= 30:
                    await on_progress(AttemptProgress(summary='CLI 実行中', side_effects=side))
                    last_report = time.monotonic()
                if active_tools and idle_limit is not None:
                    # Actual command-process activity, not a lease heartbeat,
                    # is evidence of continued work.
                    observed = await asyncio.to_thread(_child_activity, process.pid)
                    if observed and observed != child_activity:
                        child_activity = observed
                        last_output = loop.time()
                else:
                    child_activity = None
                silence_limit = idle_limit * 2 if active_tools and idle_limit is not None else idle_limit
                if process.returncode is None and silence_limit is not None and loop.time() - last_output >= silence_limit:
                    response_timed_out = True
                    await self._kill(process)
                    break
            await reader
            if live and not live.ended:
                live.finish("担当が返事を終える前に終了しました。")
            if stderr_reader is not None:
                stderr = await stderr_reader
            raw = b''.join(chunks).decode('utf-8', 'replace')
            current = None if chat_writer else await workspace_status()
            if ((initial_status is not None and current is not None and current != initial_status)
                    or (unguarded_read and current is None)):
                # Changes can also come from another process. Never reset or clean
                # the shared worktree without a way to attribute each change.
                side = SideEffects.STARTED
            recorder.feed(decoder.decode(b'', final=True))
            recorder.add_final(self._final_text(backend, raw))
            records = cli_command_records(raw, self.id)
            if any(record.get("side_effects") == "unknown" for record in records):
                side = SideEffects.STARTED
            await on_progress(AttemptProgress(summary='CLI 実行終了', side_effects=side,
                transcript=recorder.take(force=True)))
            if handle.attempt_id in self._cancelled:
                # The child ran: report what its output actually measured.
                _, parsed_usage, _ = parse_cli_output(raw)
                return failed(FailureClass.CANCELLED, 'cancelled',
                              stream_usage.snapshot(_usage_from_parsed_usage(parsed_usage, provider=self.id, model=attempt.route.model)),
                              evidence={'tool_calls': records})
            if response_timed_out and idle_limit is not None:
                text, parsed_usage, _ = parse_cli_output(raw)
                minutes = idle_limit / 60
                return AttemptResult('failed', text, None, (),
                    stream_usage.snapshot(_usage_from_parsed_usage(parsed_usage, provider=self.id, model=attempt.route.model)), side,
                    FailureClass.UNAVAILABLE, f'{minutes:g} 分間応答が無かったため、この担当への依頼を取り下げました。',
                    None, {'response_timeout': True, 'response_timeout_minutes': minutes, 'tool_calls': records})
            if timed_out:
                _, parsed_usage, _ = parse_cli_output(raw)
                return failed(classify_failure(TimeoutError(), side_effects=side), 'CLI timed out',
                              stream_usage.snapshot(_usage_from_parsed_usage(parsed_usage, provider=self.id, model=attempt.route.model)),
                              evidence={'tool_calls': records})
        except asyncio.CancelledError:
            process = self._running.get(handle.attempt_id)
            if process:
                await self._kill(process)
            if reader:
                # The reader may itself be suspended inside on_progress.
                # Do not let that callback keep a cancelled attempt alive.
                reader.cancel()
                try:
                    await reader
                except asyncio.CancelledError:
                    pass
            # Cancellation may arrive between status polls, or while a text
            # loop is waiting for the CLI. Check after the child has stopped so
            # the caller does not mistake its last write for no side effect.
            current = await workspace_status()
            if initial_status is not None and current is not None and current != initial_status:
                side = SideEffects.STARTED
                await on_progress(AttemptProgress(summary='CLI 中断後の変更を検出', side_effects=side))
            elif (process is not None and initial_status is not None
                    and not workspace.write and not (self.supports_sandbox or isolated)
                    and current is None):
                # The child ran, but the post-cancellation snapshot is
                # unavailable, so the workspace cannot be proven untouched.
                # Match the normal-end policy: report an uncertain effect.
                side = SideEffects.STARTED
                await on_progress(AttemptProgress(summary='CLI 中断後の変更を検証できません', side_effects=side))
            if recorder is not None:
                recorder.feed(decoder.decode(b'', final=True))
                recorder.add_final(None)
                pending = recorder.take(force=True)
                records = cli_command_records(b''.join(chunks).decode('utf-8', 'replace'), self.id)
                if any(record.get("side_effects") == "unknown" for record in records):
                    side = SideEffects.STARTED
                if pending or records:
                    try:
                        await on_progress(AttemptProgress(summary='CLI 中断までの経過を保存', side_effects=side,
                                                          transcript=pending, tool_records=tuple(records)))
                    except Exception:
                        pass
            raise
        except Exception as exc:
            if recorder is not None:
                recorder.feed(decoder.decode(b'', final=True))
                recorder.add_final(None)
                pending = recorder.take(force=True)
                if pending:
                    try:
                        await on_progress(AttemptProgress(summary='CLI 失敗までの経過を保存', side_effects=side, transcript=pending))
                    except Exception:
                        pass
            # A failure before the child existed spent nothing; once the
            # child ran, its consumption is unmeasured, never a proven zero.
            usage = stream_usage.snapshot() or (
                Usage.known_zero(provider=self.id) if handle.state.get('pid') is None else Usage(provider=self.id))
            records = (cli_command_records(b''.join(chunks).decode('utf-8', 'replace'), self.id)
                       if chunks else [])
            if any(record.get("side_effects") == "unknown" for record in records):
                side = SideEffects.STARTED
            return failed(classify_failure(exc, side_effects=side), _error_text(exc), usage,
                          evidence={'tool_calls': records})
        finally:
            if live:
                if live.process.returncode is None:
                    await self._kill(live.process)
                self._live.pop(handle.attempt_id, None)
                await live.close()
            self._running.pop(handle.attempt_id, None)
            if stderr_reader is not None and not stderr_reader.done():
                stderr_reader.cancel()
                await asyncio.gather(stderr_reader, return_exceptions=True)
            cleanup_cli(extra_args)
            # Large test trees can take tens of seconds to remove. Keep
            # heartbeats running until the attempt's own cleanup completes.
            await asyncio.to_thread(release_job_temp_dir, attempt.job_id, attempt.attempt_id)
        text, parsed_usage, parsed_session = parse_cli_output(raw)
        if self.id == 'mistral_vibe':
            from src.llm.cli_backends.mistral_vibe import parse_messages
            text, parsed_usage = parse_messages(raw)
        if self.id == 'opencode_free':
            from src.llm.cli_backends.opencode_free import parse_events
            text, parsed_usage, _ = parse_events(raw)
        if self.id in _CLI_SUCCESS_VALIDATED and hasattr(backend, 'parse_output'):
            text = backend.parse_output(raw)
        elif not text and hasattr(backend, 'parse_output'):
            text = backend.parse_output(raw)
        if decision_command is None:
            session_id = backend.extract_native_session_id(raw) or parsed_session or session_id
        if session_id:
            handle_state['native_session_id'] = session_id
        resume_handle = {'native_session_id': session_id, 'cwd': workspace.path} if session_id else None
        if resume_handle and live:
            resume_handle.update(live.checkpoint)
        usage = stream_usage.snapshot(_usage_from_parsed_usage(parsed_usage, provider=self.id, model=attempt.route.model))
        if live and live.model:
            usage = replace(usage, model=live.model)
        terminal_failure = _claude_terminal_server_failure(raw) if self.id == 'claude_code' else None
        opencode_error = None
        if self.id == 'opencode_free':
            from src.llm.cli_backends.opencode_free import classify_error as opencode_classify_error
            opencode_error = opencode_classify_error(raw)
        opencode_kind = opencode_error['kind'] if opencode_error else None
        opencode_retry_ms = opencode_error['retry_ms'] if opencode_error else None
        if process.returncode != 0 or (live and live.error) or terminal_failure is not None or opencode_kind is not None:
            from datetime import datetime, timezone
            from src.jobs.quota_status import parse_quota_reset_at
            terminal_diagnostic = (cli_terminal_diagnostic(raw) or (live.error if live and not process.returncode else "")
                                   or cli_terminal_diagnostic(stderr))
            failure = terminal_failure or classify_failure(terminal_diagnostic, side_effects=side)
            if opencode_kind is not None:
                failure = {'rate_limited': FailureClass.RATE_LIMITED, 'authentication': FailureClass.AUTHENTICATION, 'unavailable': FailureClass.UNAVAILABLE}.get(opencode_kind, failure)
            if (self.id == 'grok' and hasattr(backend, 'job_auth_failure')
                    and backend.job_auth_failure(raw, stderr)):
                failure = FailureClass.AUTHENTICATION
            # A nonzero provider CLI exit is not itself a permanent task error.
            # Authentication, quota and timeout keep their
            # own classifications. An unclassified exit can hand off to another
            # eligible route; the engine still fences uncertain external effects.
            unknown_exit = failure == FailureClass.PERMANENT
            if unknown_exit:
                failure = FailureClass.UNAVAILABLE
            reset_at = parse_quota_reset_at(terminal_diagnostic, datetime.now(timezone.utc)) if failure is not None and failure.value in ("quota_exhausted", "rate_limited") else None
            if live:
                failure, reset_at = live.classify_limit(failure, reset_at)
            diagnostic_output = terminal_diagnostic if (stderr or live) and terminal_diagnostic else raw
            if len(diagnostic_output) > 5000:
                diagnostic_output = diagnostic_output[:2000] + '\n...\n' + diagnostic_output[-2800:]
            evidence: dict[str, Any] = {
                'diagnostic': _error_text(diagnostic_output),
                'tool_calls': records, 'cli_exit_code': process.returncode,
                **({'cli_unclassified_exit': True} if unknown_exit else {}),
            }
            if opencode_error:
                if opencode_error.get('route_not_found'):
                    evidence['route_not_found'] = True
                if opencode_error.get('shared_pool'):
                    if opencode_retry_ms is not None:
                        from datetime import timedelta
                        reset_at = datetime.now(timezone.utc) + timedelta(milliseconds=opencode_retry_ms)
                elif opencode_retry_ms is not None:
                    import math
                    evidence['retry_after_seconds'] = max(1, math.ceil(opencode_retry_ms / 1000))
            if reset_at is not None:
                evidence['quota_reset_at'] = reset_at.isoformat()
            # The human sees a classified reason; the CLI's raw output (JSON events, local
            # paths) stays only in the Attempt's diagnostics.
            partial = _error_text(text) if text and text.strip() != terminal_diagnostic.strip() else ''
            reason = getattr(live, "startup_error", "") if failure == FailureClass.UNAVAILABLE else ""
            if getattr(live, "resume_rejected", False):
                # The server refused thread/resume before we sent turn/start.
                side, resume_handle = SideEffects.NONE, None
            return AttemptResult('failed', partial, None, (), usage, side, failure,
                                 reason or cli_failure_message(failure, process.returncode, self.id), resume_handle, evidence)
        success_error = None
        if self.id == 'antigravity' and hasattr(backend, 'validate_job_success_output'):
            success_error = backend.validate_job_success_output(raw, '')
        elif self.id in _CLI_SUCCESS_VALIDATED and hasattr(backend, 'validate_success_output'):
            success_error = backend.validate_success_output(raw, stderr)
        if success_error:
            from datetime import datetime, timezone
            from src.jobs.quota_status import parse_quota_reset_at
            error_code = _backend_error_code(backend)
            gap = _cli_output_gap(self.id, backend, raw)
            classified_raw = classify_failure(success_error, side_effects=side)
            if classified_raw == FailureClass.AUTHENTICATION or error_code == 'grok_authentication_error' or (
                    self.id == 'grok' and hasattr(backend, 'job_auth_failure') and backend.job_auth_failure(raw, stderr)):
                failure = FailureClass.AUTHENTICATION
                message = str(success_error)
            elif (error_code in {'grok_quota_exhausted', 'grok_rate_limited'}
                  or classified_raw in {FailureClass.QUOTA_EXHAUSTED, FailureClass.RATE_LIMITED}):
                failure = (FailureClass.RATE_LIMITED
                           if error_code == 'grok_rate_limited' or classified_raw == FailureClass.RATE_LIMITED
                           else FailureClass.QUOTA_EXHAUSTED)
                message = str(success_error)
            else:
                failure = FailureClass.INVALID_OUTPUT
                message = _OUTPUT_GAP_REASONS.get(gap or '', str(success_error))
            diagnostic = _cli_success_diagnostic(gap, error_code, message=success_error)
            reset_at = None
            if failure in (FailureClass.QUOTA_EXHAUSTED, FailureClass.RATE_LIMITED):
                now = datetime.now(timezone.utc)
                reset_at = (parse_quota_reset_at(success_error, now)
                            or parse_quota_reset_at(cli_terminal_diagnostic(raw), now)
                            or (parse_quota_reset_at(stderr, now) if stderr else None))
            evidence = {'diagnostic': diagnostic, 'tool_calls': records}
            if live:
                failure, reset_at = live.classify_limit(failure, reset_at)
            if reset_at is not None:
                evidence['quota_reset_at'] = reset_at.isoformat()
            return AttemptResult('failed', text, None, (), usage, side, failure, message, resume_handle,
                                 evidence)
        if self.id in _CLI_SUCCESS_VALIDATED and not str(text or '').strip():
            error_code = _backend_error_code(backend)
            gap = _cli_output_gap(self.id, backend, raw)
            diagnostic = _cli_success_diagnostic(gap, error_code)
            return AttemptResult('failed', text, None, (), usage, side, FailureClass.INVALID_OUTPUT,
                                 _OUTPUT_GAP_REASONS.get(gap or '', '本文を取り出せませんでした。'), resume_handle,
                                 {'diagnostic': diagnostic, 'tool_calls': records})
        return AttemptResult('succeeded', text, None, (), usage, side, resume_handle=resume_handle,
                             evidence={'cli_process_completed': True, 'tool_calls': records})

    @staticmethod
    def _codex_read_shell(attempt: AttemptInput) -> bool:
        """Codex enforces read-only commands itself. Never grant the host shell or brokered commands."""
        from .tool_bridge import grants_capability
        return bool(read_only_chat(attempt) and not attempt.workspace.commands and grants_capability(attempt.tool_ids, "workspace_read"))

    def _native_shell_enabled(self, attempt: AttemptInput) -> bool:
        """Use the same host decision as brokered commands on Windows."""
        from .tool_bridge import can_run_commands, job_native_shell_allowed
        if host_is_windows():
            return job_native_shell_allowed(attempt, self.context)
        return bool(attempt.workspace and not attempt.metadata.get('scoped_references') and (attempt.workspace.write or attempt.workspace.commands)
                    and can_run_commands(attempt.tool_ids))

    def _sandbox(self, attempt: AttemptInput) -> str:
        """The sandbox a CLI runs its own tools in: read-only, or (for a writable Job workspace) workspace-write.

        A Personal owner can authorize native Windows commands for the Job.
        """
        if self.id == 'codex' and host_is_windows() and self._native_shell_enabled(attempt):
            return 'danger-full-access'
        return 'workspace-write' if attempt.workspace and attempt.workspace.write else 'read-only'

    def _options(self, attempt: AttemptInput, session_id: str | None, resume: bool) -> CLIInvocationOptions:
        assert attempt.workspace is not None
        return CLIInvocationOptions(model=attempt.route.model, effort=attempt.route.effort,
            cwd=Path(attempt.workspace.path), permission_mode='standard',
            sandbox=self._sandbox(attempt),
            native_session_action='resume' if resume else 'start', native_session_id=session_id)
