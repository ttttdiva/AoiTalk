"""Bridge job tool ids to native MCP and the CLI text protocol."""
from __future__ import annotations

import re

import json
import inspect
import asyncio
import contextvars
import os
import sys
from dataclasses import dataclass
from pathlib import Path
import tempfile
from contextlib import contextmanager
from typing import Any, Mapping

from src.runtime_paths import SOURCE_ROOT
from src.services.agent_capabilities import AGENT_CAPABILITY_CATALOG
from src.tools.adapters import CLIAdapter
from src.tools.core import AgentAuthorityDeniedError, ToolArgumentValidationError, ToolPolicyDeniedError
from src.jobs import tool_evidence
from src.services.outbound_privacy_service import redact_secret_for_local_display


class ToolDenied(ValueError):
    pass


@dataclass(frozen=True)
class ToolCallOutcome:
    success: bool
    value: Any = None
    error: str | None = None
    # None means the handler may have run before the exception was raised.
    executed: bool | None = True
    side_effects: str = "none"
    denial: dict | None = None
    exception_class: str | None = None

    @classmethod
    def rejected(cls, message: str) -> ToolCallOutcome:
        return cls(False, error=redact_secret_for_local_display(message)[:2000], executed=False)

    def feedback(self) -> dict[str, Any]:
        payload = {"success": self.success, "executed": self.executed, "side_effects": self.side_effects}
        if self.error is None:
            payload["result"] = self.value
        else:
            payload["error"] = self.error
        if self.side_effects == "unknown":
            payload["note"] = "副作用の有無は不明です。再送する前に実行結果を確認してください。"
        return payload

    def record(self, seq: int, name: str, args: Any) -> dict[str, Any]:
        record = tool_evidence.make_record(
            seq, name, args, ok=self.success, result=self.value,
            error=self.error if self.error is not None else self.value,
            executed=self.executed, side_effects=self.side_effects,
        )
        if not self.success:
            record.update(tool_evidence.browser_stop_facts(name, self.value, executed=self.executed))
        return record


def tool_may_have_effects(side_effect: str | None) -> bool:
    return side_effect is None or side_effect.lower() not in {"none", "read", "read_only"}


async def invoke_job_tool(invoke: Any, *, side_effect: str | None = None,
                          attempt: Any = None, context: Any = None, tool_name: str | None = None,
                          arguments: Any = None, operation_id: str | None = None) -> ToolCallOutcome:
    """Run one tool and return its outcome."""
    may_write = tool_may_have_effects(side_effect)
    try:
        value = await invoke()
    except (ToolDenied, AgentAuthorityDeniedError, ToolPolicyDeniedError, ToolArgumentValidationError) as exc:
        # Argument errors name the offending argument and the accepted schema
        # so the model can correct itself; the exception text stays log-safe.
        text = exc.model_message() if isinstance(exc, ToolArgumentValidationError) else str(exc)
        outcome = ToolCallOutcome.rejected(text)
        if isinstance(exc, AgentAuthorityDeniedError):
            return ToolCallOutcome(False, error=outcome.error, executed=False, denial=exc.to_record(),
                                   exception_class=type(exc).__name__)
        return ToolCallOutcome(False, error=outcome.error, executed=False, exception_class=type(exc).__name__)
    except Exception as exc:
        message = redact_secret_for_local_display(f"{type(exc).__name__}: {exc}")[:2000]
        return ToolCallOutcome(False, error=message, executed=None, side_effects="unknown" if may_write else "none",
                               exception_class=type(exc).__name__)
    effects = "possible" if may_write else "none"
    try:
        # Convert ordinary non-JSON leaves (paths, dates) before a provider serializes
        # the whole batch. Broken/circular payloads are a failure of this result only.
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str, allow_nan=False)
        serialized = serialized.encode("utf-8", "backslashreplace").decode("utf-8")
        value = json.loads(serialized)
        success = tool_evidence.result_succeeded(value)
    except Exception:
        return ToolCallOutcome(
            False, error="ツールは応答しましたが、結果を伝送できませんでした。再実行の前に操作の結果を確認してください。",
            side_effects=effects,
        )
    return ToolCallOutcome(success, value=value, side_effects=effects)


COMMAND_RUNNERS = frozenset({'execute_command', 'shell_command', 'run_command'})


def _personal_host_owner(config: Any, owner_user_id: str) -> bool:
    from src.features import Features
    from src.jobs.team_composition import setting

    owner = str(setting(config, "agent_jobs.native_windows_owner_user_id", "") or "").strip()
    return bool(Features.profile_name() == "personal"
                and owner and owner == str(owner_user_id or "").strip())


def native_windows_owner_allowed(config: Any, owner_user_id: str) -> bool:
    """The host owner explicitly trusts commands under the Windows account."""
    return os.name == "nt" and _personal_host_owner(config, owner_user_id)


def job_native_shell_allowed(attempt: Any, context: Any = None) -> bool:
    """Check the effective command grant independently of the host transport."""
    workspace = getattr(attempt, "workspace", None)
    return bool(workspace is not None and (workspace.commands or workspace.write)
                and not (getattr(attempt, "metadata", None) or {}).get("retain_command_isolation")
                and native_windows_owner_allowed(getattr(context, "config", None), getattr(attempt, "owner_user_id", ""))
                and can_run_commands(getattr(attempt, "tool_ids", ())))


def job_command_backend(attempt: Any, context: Any = None) -> str:
    """Never fall back to WSL for an explicitly trusted Windows AoiDots owner."""
    metadata = getattr(attempt, "metadata", None) or {}
    if (metadata.get("aoidots_native_host") and getattr(attempt, "workspace", None) is not None
            and native_windows_owner_allowed(getattr(context, "config", None), getattr(attempt, "owner_user_id", ""))):
        return "native_windows"
    if job_native_shell_allowed(attempt, context):
        return "native_windows"
    return "wsl_bwrap"


def job_command_args(attempt: Any, context: Any, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """Use PowerShell unless an authorized host command explicitly selects a shell."""
    result = dict(args)
    if name in COMMAND_RUNNERS and job_command_backend(attempt, context) == "native_windows":
        if not job_native_shell_allowed(attempt, context):
            raise ToolDenied("この工程にコマンド実行権限はありません")
        if name == "execute_command" and not result.get("shell"):
            result["shell"] = "powershell"
    return result


def job_command_environment_note(attempt: Any, context: Any, *, text_loop: bool = False) -> str:
    """About ``execute_command``, for those without a shell of their own. ``text_loop``: they write the call as text."""
    if not job_native_shell_allowed(attempt, context):
        return ""
    note = ("コマンドは Windows の PC で動きます。execute_command の既定は PowerShell、python は AoiTalk の Python です。"
            "結果の分からない操作は繰り返さず、状態を確かめてください。")
    if (getattr(attempt, "metadata", None) or {}).get("owned_verification_commands"):
        note += ("前景のコマンドは終わると子プロセスも止まります。起動から計測、終了までを1つのコマンドにまとめるか、"
                 "バックグラウンドで始めて stop_command で止めてください。")
    if text_loop:
        from src.services.fastsh_runtime import find_fastsh_binary

        if find_fastsh_binary(getattr(context, "config", None)):
            note += ('execute_command は、単独の行に [TOOL_CALL: execute_command(command="git status", shell="fastsh")] と書いて呼びます。'
                     'shell="fastsh" は POSIX 構文です。')
    return note


@contextmanager
def attempt_workspace_scope(attempt: Any, context: Any = None):
    """Bind the engine-provided workspace to the existing filesystem guard.

    This grants no resource lease. Agent mutations require a separately
    issued active workspace lease, which the engine must supply.
    """
    from src.security.agent_run_scope import AgentRunScope, bind_run_scope, reset_run_scope

    workspace = getattr(attempt, 'workspace', None)
    scope = None
    if workspace is not None:
        metadata = getattr(attempt, 'metadata', {}) or {}
        scope = AgentRunScope.for_repository(
            workspace.path, run_id=str(attempt.attempt_id),
            workspace_access_level='write' if workspace.write else 'read',
            read_roots=workspace.allowed_paths,
            scratch_roots=workspace.write_paths if workspace.write else (),
            backend_kind=job_command_backend(attempt, context),
            baseline_git_state={
                'workspace_mode': metadata.get('workspace_mode'),
                'owned_verification_commands': metadata.get('owned_verification_commands') is True,
                'work': str(getattr(attempt, 'job_id', '') or ''),
            },
        )
    token = bind_run_scope(scope)
    try:
        yield
    finally:
        reset_run_scope(token)


def attempt_session_id(attempt: Any) -> str:
    """Return a canonical durable conversation ID when the engine supplies one."""
    from uuid import UUID

    metadata = getattr(attempt, 'metadata', {}) or {}
    value = metadata.get('conversation_session_id')
    if not value:
        return ''
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError('Invalid conversation session ID') from exc


async def load_agent_binding(attempt: Any, context: Any) -> Any:
    """Resolve the exact persisted Agent revision, without inventing a conversation."""
    from uuid import UUID
    from src.memory.models import User
    from src.services.conversation_agent_service import AgentExecutionBindingSnapshot, ConversationAgentService

    factory = context.session_factory
    if factory is None:
        raise RuntimeError("Agent authority requires a session factory")
    session = factory()
    if inspect.isawaitable(session):
        session = await session
    try:
        owner_id = UUID(str(attempt.owner_user_id))
        owner = await session.get(User, owner_id)
        if owner is None:
            raise ValueError("Attempt owner does not exist")
        agent, revision = await ConversationAgentService(config=context.config)._agent_for_selection(
            session, agent_id=UUID(str(attempt.agent_id)), actor_id=owner_id,
            actor_role=owner.role,
            project_id=UUID(str(attempt.project_id)) if attempt.project_id else None,
            revision_id=UUID(str(attempt.agent_revision_id)),
        )
        return AgentExecutionBindingSnapshot.from_revision(
            session_id=attempt_session_id(attempt), agent=agent, revision=revision,
            config=context.config, created_by=attempt.owner_user_id,
        )
    finally:
        await session.close()


async def _job_permission_context(attempt: Any, context: Any) -> tuple[bool, str, bool]:
    """Whether this is the owner of this PC, the conversation that can confirm, and whether the card is still live."""
    from uuid import UUID
    from src.memory.models import ConversationSession
    from src.services.kanban_attempts import active_attempt

    factory = getattr(context, "session_factory", None)
    if factory is None:
        return False, "", False
    session = factory()
    if inspect.isawaitable(session):
        session = await session
    try:
        live = await active_attempt(
            session, card_id=attempt.job_id, attempt_id=attempt.attempt_id, agent_id=attempt.agent_id,
            revision_id=attempt.agent_revision_id, owner_id=attempt.owner_user_id,
        )
        if not live or str(live.card.project_id or "") != str(getattr(attempt, "project_id", None) or ""):
            return False, "", False
        session_id = attempt_session_id(attempt)
        conversation = await session.get(ConversationSession, UUID(session_id)) if session_id else None
        if (conversation is None or conversation.deleted_at is not None
                or str(conversation.user_id) != str(attempt.owner_user_id)):
            session_id = ""
        return _personal_host_owner(context.config, attempt.owner_user_id), session_id, True
    except (ValueError, TypeError, AttributeError):
        return False, "", False
    finally:
        await session.close()


async def _owner_authority(attempt: Any, context: Any) -> Any:
    """Recheck owner identity and project access before binding the Job tool scope."""
    from uuid import UUID
    from src.memory.models import Agent, AgentRevision
    from src.services.agent_authority import resolve_job_authority

    factory = getattr(context, "session_factory", None)
    if factory is None:
        return None
    session = factory()
    if inspect.isawaitable(session):
        session = await session
    try:
        agent = await session.get(Agent, UUID(str(attempt.agent_id)))
        revision = await session.get(AgentRevision, UUID(str(attempt.agent_revision_id)))
        if agent is None or revision is None or revision.agent_id != agent.id:
            return None
        authority = await resolve_job_authority(
            session, agent=agent, revision=revision, actor_user_id=attempt.owner_user_id,
            project_id=getattr(attempt, "project_id", None) or None,
            config=getattr(context, "config", None),
        )
        return authority if authority.permission_controls_enabled is False else None
    except (ValueError, TypeError, AttributeError):
        return None
    finally:
        await session.close()


async def bind_job_tool_authority(attempt: Any, context: Any, binding: Any) -> Any:
    """Install the Agent tool scope and exact AgentRun of a Job Attempt.

    The central guard re-reads this run for every tool call. Delegation comes
    from the stored card, never the tool payload or an external document.
    """
    from src.llm.tool_policy import reset_current_agent_tool_scope, set_current_agent_tool_scope
    from src.services.agent_run_service import reset_current_agent_run_id, set_current_agent_run_id
    from src.tools.external_llm_permission import (
        reset_job_confirmation_scope, reset_permission_session_key,
        set_job_confirmation_scope, set_permission_session_key,
    )

    if binding is None:
        return lambda: None
    personal_owner, session_id, delegated = await _job_permission_context(attempt, context)
    authority = None
    if delegated:
        authority = await _owner_authority(attempt, context)
    confirmation_token = set_job_confirmation_scope(
        profile="assisted_work", personal_owner=personal_owner, interactive_session=bool(session_id),
        owner_delegated=delegated and authority is not None,
    )
    permission_token = set_permission_session_key(f"{attempt.owner_user_id}|{session_id}")
    run_token = set_current_agent_run_id(str(attempt.attempt_id))
    if authority is not None:
        scope_token = set_current_agent_tool_scope(
            authority.capabilities, tool_ids=None, delegate_policy=None, permission_controls_enabled=False,
            technical_capabilities=authority.capabilities, technical_tool_ids=None,
            technical_allowed_subagent_ids=())
    else:
        scope_token = set_current_agent_tool_scope(
            getattr(binding, "capability_ceiling", ()), tool_ids=getattr(binding, "tool_ids", None),
            delegate_policy=getattr(binding, "delegate_policy", None), permission_controls_enabled=True)

    def reset() -> None:
        reset_current_agent_tool_scope(scope_token)
        reset_current_agent_run_id(run_token)
        reset_permission_session_key(permission_token)
        reset_job_confirmation_scope(confirmation_token)
    return reset


def _tool_groups(name: str) -> frozenset[str] | None:
    from src.llm.tool_policy import _AGENT_REVISION_TOOL_GROUPS, _AGENT_TOOL_CAPABILITY_FAMILIES
    from src.services.agent_authority import JOB_COMMAND_GROUPS, JOB_WORKSPACE_GROUPS
    return (_AGENT_TOOL_CAPABILITY_FAMILIES.get(name) or _AGENT_REVISION_TOOL_GROUPS.get(name)
            or JOB_WORKSPACE_GROUPS.get(name) or JOB_COMMAND_GROUPS.get(name))


def grants_capability(tool_ids: Any, capability: str) -> bool:
    """True when a revision grants a capability by its id or by a member tool name."""
    from src.llm.tool_policy import _AGENT_TOOL_CAPABILITY_FAMILIES
    ids = set(tool_ids or ())
    return capability in ids or bool(ids & _AGENT_TOOL_CAPABILITY_FAMILIES[capability])


def read_only_chat(attempt: Any) -> bool:
    """The actual workspace grant governs every chat executor, including resumed turns."""
    return bool(attempt.metadata.get("aoidots_native_host") and attempt.workspace and not attempt.workspace.write)


def can_run_commands(tool_ids: Any) -> bool:
    return 'execute_command' in exposed_tool_names(tool_ids) and grants_capability(tool_ids, 'command_execute')


#: Chat-screen tools that a Job never exposes.  ``ask_user_question`` shows a
#: question on a live chat screen and blocks the Attempt (up to ten minutes)
#: until someone answers there.  The ``aoi_tools`` group lists it as a member, so
#: a group grant must not expose it either.
JOB_EXCLUDED_TOOL_NAMES = frozenset({'ask_user_question'})


#: Prefix of a deny entry in an Attempt's ``tool_ids``: ``deny:read_file`` removes that tool from what the
#: grants expose (a group still exposes its other members).
DENY_PREFIX = 'deny:'

def exposed_tool_names(tool_ids: Any, registry: Any = None) -> list[str]:
    """Map revision grants to callable runtime tool names.

    Agent revisions store catalog capability ids (``workspace_read``) and tool
    groups next to explicit tool names.  A capability or group exposes the
    member tools the runtime registry actually provides; an explicit name is
    kept as-is so a missing explicit tool is still reported. The chat-default
    presentation marker grants no additional tools to a Job, and the
    chat-screen question tool (``JOB_EXCLUDED_TOOL_NAMES``) is never exposed.
    """
    from src.llm.tool_policy import AGENT_REVISION_CHAT_DEFAULT_TOOL_ID

    names: list[str] = []
    denied: set[str] = set()
    for name in tool_ids or ():
        if name.startswith(DENY_PREFIX):
            denied.add(name[len(DENY_PREFIX):])
            continue
        if name == AGENT_REVISION_CHAT_DEFAULT_TOOL_ID:
            continue
        group = _tool_groups(name)
        if group is not None:
            names.extend(member for member in sorted(group) if registry is None or registry.get(member) is not None)
            # This Job-local specialization inherits its definition owner's grant.
            # Holding just the narrower tool must never imply general command rights.
            if name == 'command_execute' and registry is not None:
                names.extend(tool for tool in ('check_workspace_file', 'run_workspace_tests', 'run_workspace_script') if registry.get(tool) is not None)
            continue
        if name in AGENT_CAPABILITY_CATALOG:
            # A capability id that has no tool family (``memory_write``, ``remote_agent_delegate``,
            # ``personal_*``) is an authority marker, not a tool: the system acts on it itself (the
            # librarian's Docs / memory writes are applied after the step) and nothing is callable
            # under that name.  Exposed as a tool name it was reported missing, and every
            # tool-calling executor (API, each CLI) failed the Attempt with ``tool_denied``
            # (production 2026-11-24: ``利用できないツール: memory_write`` on a librarian step).
            continue
        names.append(name)
    return [name for name in dict.fromkeys(names) if name not in JOB_EXCLUDED_TOOL_NAMES and name not in denied]


def callable_tool_names(exposed: Any, registry: Any = None) -> list[str]:
    """The tool names an Attempt can really call: exposed names the registry provides."""
    names = []
    for name in dict.fromkeys(str(item) for item in (exposed or ())):
        if registry is not None and registry.get(name) is None:
            continue
        names.append(name)
    return names


JOB_READ_FILE_MAX_LINES = 2_000
JOB_READ_FILE_MAX_CHARS = 50_000
_JOB_READ_FILE_DESCRIPTION = (
    "Read one file by workspace-relative or absolute path. Without arguments other than path, "
    "returns up to 2,000 numbered lines from line 1 (at most 50,000 characters); when cut short, "
    "truncated is true and next_start_line is the line to pass as start_line next. "
    "start_line/end_line select a line window (end_line -1 = end of file). "
    "offset/max_chars read a character window instead (max_chars default 50,000). "
    "Office/PDF/mail files are converted to text."
)


def _cap_numbered_window(result: Any, max_chars: int) -> Any:
    """Shorten a line-numbered text window to ``max_chars``, keeping whole lines."""
    if not (isinstance(result, dict) and result.get('success') and result.get('type') == 'text'
            and isinstance(result.get('content'), str) and isinstance(result.get('start_line'), int)
            and len(result['content']) > max_chars):
        return result
    header, _, body = result['content'].partition('\n')
    lines = body.split('\n')
    if result.get('truncated'):
        lines = lines[:-1]
    kept, used = [], len(header) + 1
    for line in lines:
        if kept and used + len(line) + 1 > max_chars:
            break
        kept.append(line)
        used += len(line) + 1
    if len(kept) == len(lines):
        return result
    end_line = result['start_line'] + len(kept) - 1
    return {**result, 'content': f"{header}\n" + '\n'.join(kept) + f"\n... (truncated, showing first {len(kept)} lines)",
            'end_line': end_line, 'truncated': True, 'next_start_line': end_line + 1}


def job_read_file_definition(reader: Any) -> Any:
    """``read_file`` for Job Attempts: 2,000 lines / 50,000 characters per call by default."""
    from dataclasses import replace

    from src.tools.os_operations.tools import read_file_window

    def read_file(path: str, start_line: int | None = None, end_line: int | None = None,
                  offset: int = 0, max_chars: int | None = None) -> Any:
        if start_line is None and end_line is None and not offset and max_chars is None:
            start_line = 1
        limit = max_chars or JOB_READ_FILE_MAX_CHARS
        result = read_file_window(path, start_line, end_line, offset, limit, max_lines=JOB_READ_FILE_MAX_LINES)
        return _cap_numbered_window(result, limit) if start_line is not None or end_line is not None else result

    parameters = [replace(param, default=JOB_READ_FILE_MAX_CHARS,
                          description='Maximum characters of text to return (default 50000).')
                  if param.name == 'max_chars' else param for param in reader.parameters]
    return replace(reader, function=read_file, description=_JOB_READ_FILE_DESCRIPTION, parameters=parameters)


def build_job_registry(attempt: Any, context: Any) -> Any:
    """Add the conversation action only for this participating Job step."""
    from src.llm.runtime_tool_registry import build_runtime_tool_registry

    registry = build_runtime_tool_registry(context.config)
    from src.tools.core import ToolDefinition

    reader = registry.get('read_file')
    if isinstance(reader, ToolDefinition):
        registry.register(job_read_file_definition(reader))
    # edition:personal begin free-team
    from src.features import Features
    if Features.autonomous_agent_runtime():
        metadata = getattr(attempt, 'metadata', None) or {}
        if 'chat' in (attempt.tool_ids or ()):
            from src.services.chats.tools import chat_tool
            registry.register(chat_tool(attempt.owner_user_id, attempt.job_id, attempt.attempt_id))
        if 'chats' in (attempt.tool_ids or ()) and metadata.get("aoidots_conversation"):
            from src.services.chats.desk_tool import talk_tool
            registry.register(talk_tool(attempt.owner_user_id, metadata["aoidots_conversation"]))
        if metadata.get('aoidots_native_host'):
            from src.services import aoidots_pc_tools
            from src.services.shared_resources import workspaces

            if workspaces.TOOL in (attempt.tool_ids or ()) and metadata.get('workspace_actions'):
                registry.register(workspaces.definition(attempt.owner_user_id, attempt.job_id,
                    attempt.attempt_id, metadata['workspace_actions']))

            for definition in aoidots_pc_tools.definitions(attempt.tool_ids or (), attempt.owner_user_id, attempt.job_id):
                registry.register(definition)
    # edition:personal end free-team
    if 'cannot_complete_as_specified' in (attempt.tool_ids or ()):
        # Ordinary step on a designated model: the same declaration tool,
        # bound to this Attempt.
        from src.jobs import ethics_filter as _ethics

        async def _declare(scope=None, specified_part=None, completed_summary=None, **_kw):
            try:
                declaration = _ethics.normalize_declaration(scope, specified_part, completed_summary)
            except ValueError as exc:
                return {"success": False, "executed": False,
                        "error": {"code": "invalid_argument", "message": str(exc), "detail": {}}}
            metadata = getattr(attempt, 'metadata', None)
            if isinstance(metadata, dict):
                metadata['ethics_filter_decline'] = declaration
            return dict(_ethics.ACK)

        registry.register(_ethics.definition(_declare))
    return registry


# Local models often answer the text tool table with their chat template's
# native call markup instead of ``[TOOL_CALL: ...]``.  These wrappers are
# never user-facing prose, so the text loop executes them as tool calls:
#   LFM2 / LFM2.5: <|tool_call_start|>[name(a=1), other(b="x")]<|tool_call_end|>
#   Gemma 4:       <|tool_call>call: name(a=1)<tool_call|>
_NATIVE_CALL_BLOCKS = (
    re.compile(r'<\|tool_call_start\|>(.*?)<\|tool_call_end\|>', re.DOTALL),
    re.compile(r'<\|tool_call>(?:\s*call\s*:)?(.*?)<tool_call\|>', re.DOTALL),
)


def _colon_keywords(text: str) -> str:
    """Rewrite ``name(key: value)`` (a common local-model variant) to ``key=value``."""
    output, quote, escaped, depth = [], '', False, 0
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            output.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = ''
            index += 1
            continue
        if char in '"\'':
            quote = char
        elif char in '([{':
            depth += 1
        elif char in ')]}':
            depth -= 1
        elif char == ':' and depth == 1 and re.search(r'[(,]\s*\w+\s*$', ''.join(output)):
            output.append('=')
            index += 1
            continue
        output.append(char)
        index += 1
    return ''.join(output)


def _python_calls(source: str) -> list[dict[str, Any]]:
    """Parse ``name(k=v)`` / ``[name(k=v), ...]`` call expressions with literal arguments."""
    import ast

    text = source.strip()
    try:
        tree = ast.parse(text, mode='eval').body
    except SyntaxError:
        try:
            tree = ast.parse(_colon_keywords(text), mode='eval').body
        except SyntaxError:
            return []
    nodes = tree.elts if isinstance(tree, (ast.List, ast.Tuple)) else [tree]
    calls: list[dict[str, Any]] = []
    for node in nodes:
        name = node.func.id if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) else "tool_call"
        try:
            if (name == "tool_call" or node.args or
                    any(keyword.arg is None for keyword in node.keywords) or
                    len({keyword.arg for keyword in node.keywords}) != len(node.keywords)):
                raise ValueError("invalid tool arguments")
            args = {keyword.arg: CLIAdapter._ast_value_to_python(keyword.value) for keyword in node.keywords}
        except (ValueError, SyntaxError, TypeError):
            calls.append({"name": name, "argument_error": "引数は重複しない名前付きの値で指定してください。"})
        else:
            calls.append({"name": name, "args": args})
    return calls


def parse_text_calls(text: str) -> list[dict[str, Any]]:
    # A JSON answer may quote the textual protocol as data.
    try:
        json.loads(text)
    except (ValueError, TypeError):
        pass
    else:
        return []
    calls = CLIAdapter.parse_tool_calls(text, validate_arguments=True)
    if calls:
        return calls
    for pattern in _NATIVE_CALL_BLOCKS:
        for match in pattern.finditer(text or ''):
            calls.extend(_python_calls(match.group(1)))
    return calls


# 文書化していない書式（`[CALL: name(...)]`、並列呼び出しの `<PARALLEL>` 囲み）で道具を呼んだつもりの返事。
# どの解析器も実行しないので、本物の呼び出しとして扱わず、最終の回答にもしない。
_FOREIGN_CALL_MARKUP = re.compile(r'^[ \t]*(?:\[CALL\s*:|</?PARALLEL\s*>)', re.IGNORECASE | re.MULTILINE)


_ENVELOPE_KEYS = frozenset({"tool", "name", "args", "arguments", "id", "type", "function"})


def is_tool_call_envelope(value: Any) -> bool:
    """A JSON value that only lists tool invocations (never a report)."""
    if isinstance(value, Mapping) and set(value) == {"tool_calls"}:
        value = value["tool_calls"]
    items = value if isinstance(value, list) else [value]
    if not items:
        return False
    for item in items:
        if not isinstance(item, Mapping) or not set(item) <= _ENVELOPE_KEYS:
            return False
        function = item.get("function")
        named = isinstance(item.get("tool") or item.get("name"), str) or (
            isinstance(function, Mapping) and isinstance(function.get("name"), str))
        argued = "args" in item or "arguments" in item or (
            isinstance(function, Mapping) and "arguments" in function)
        if not (named and argued):
            return False
    return True


def unexecuted_native_call(text: str) -> bool:
    """Reject a bare call in place of a report without decoding any tool arguments."""
    body = (text or "").strip()
    if re.match(r"^(?:\[(?:TOOL_CALL|CALL)\s*:|<\|tool_call|<PARALLEL\s*>)", body, re.I):
        return True
    if body.startswith(("{", "[")):
        try:
            return is_tool_call_envelope(json.loads(body))
        except (ValueError, RecursionError):
            pass
    return False


def has_unparsed_tool_markup(text: str) -> bool:
    """True when the model wrote tool-call markup that no parser accepted.

    Such output is a failed tool request, never a final answer.  A valid JSON answer may quote
    the markup as data, so it is not a request.
    """
    value = text or ''
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        pass
    else:
        return is_tool_call_envelope(parsed)
    return (any(pattern.search(value) for pattern in _NATIVE_CALL_BLOCKS)
            or CLIAdapter.has_tool_call_markup(value)
            or bool(_FOREIGN_CALL_MARKUP.search(value))) and not parse_text_calls(value)


def _declared_argument_names(definition: Any) -> set[str]:
    names = {str(getattr(param, 'name', '') or '') for param in (getattr(definition, 'parameters', None) or ())}
    names.update(str(alias) for alias in (getattr(definition, 'argument_aliases', None) or {}))
    names.update(str(name) for name in (getattr(definition, 'hidden_argument_names', None) or ()))
    return names - {''}


def unwrap_call_arguments(definition: Any, args: Any) -> dict[str, Any]:
    """``name(arguments={...})`` を、中身の引数で呼んだものとして受ける。

    CLI のモデルは、道具の引数を ``{"arguments": {...}}`` と包んで書くことがある（native の呼び出しの書式に引きずられる）。
    引数が ``arguments`` 1 つだけで、その値が引数の dict（または dict の JSON 文字列）で、道具が ``arguments`` という引数を
    持たないときだけ中身を取り出す。``arguments`` を本当に引数に持つ道具には、そのまま渡す。
    """
    values = dict(args) if isinstance(args, Mapping) else {}
    if set(values) != {'arguments'} or definition is None or 'arguments' in _declared_argument_names(definition):
        return values
    inner = values['arguments']
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except (ValueError, TypeError):
            return values
    if isinstance(inner, Mapping) and all(isinstance(key, str) for key in inner):
        return dict(inner)
    return values


def normalize_text_call(registry: Any, call: dict[str, Any]) -> dict[str, Any]:
    """The call with wrapped ``arguments`` unwrapped (see ``unwrap_call_arguments``)."""
    name = call.get('name')
    lookup = getattr(registry, 'get', None)
    definition = lookup(name) if callable(lookup) and name else None
    args = unwrap_call_arguments(definition, call.get('args') or {})
    return {**call, 'args': args} if args != (call.get('args') or {}) else call


async def execute_text_call(registry: Any, attempt: Any, call: dict[str, Any], context: Any) -> Any:
    name = call.get('name')
    if call.get('argument_error'):
        raise ToolDenied(call['argument_error'])
    if name not in exposed_tool_names(attempt.tool_ids, registry) or registry.get(name) is None:
        raise ToolDenied('許可されていないツールです: ' + str(name))
    call = normalize_text_call(registry, call)
    # A fresh Context also clears tool-policy, run-scope and resource-lease
    # ContextVars.  Setting only turn_context would retain the caller's grants.
    return await asyncio.create_task(
        _execute_text_call_isolated(registry, attempt, call, context), context=contextvars.Context())


async def _execute_text_call_isolated(registry: Any, attempt: Any, call: dict[str, Any], context: Any) -> Any:
    name = call.get('name')
    from src.services.turn_context import set_turn_context, reset_turn_context
    binding = await load_agent_binding(attempt, context)
    # A job is a separate execution boundary.  Do not inherit an enclosing
    # chat turn's references, attachment grants, billing or dialogue state.
    token = set_turn_context(
        user_id=attempt.owner_user_id, project_id=attempt.project_id,
        job_id=attempt.job_id, step_id=attempt.step_id, attempt_id=attempt.attempt_id,
        session_id=attempt_session_id(attempt) or None,
        agent_id=attempt.agent_id, agent_revision_id=attempt.agent_revision_id,
        agent_execution_binding=binding, agent_execution_config=context.config,
        suppress_automatic_context=True, strict_project_scope=True,
    )
    reset_authority = await bind_job_tool_authority(attempt, context, binding)
    try:
        with attempt_workspace_scope(attempt, context):
            return await registry.execute_async(name, **job_command_args(attempt, context, name, call.get('args', {})))
    finally:
        reset_authority()
        reset_turn_context(token)


NATIVE_RECORD_READ_TOOLS = frozenset({
    "list_projects", "list_tasks", "get_task", "search_task_candidates",
    "docs_search", "docs_read", "docs_query", "docs_overview",
})

NATIVE_READ_TOOLS = frozenset({
    'read_file', 'list_directory', 'search_files', 'web_search',
    'web_fetch', 'web_map', 'web_crawl', 'web_follow_links',
})


def _server_configs(attempt: Any, context: Any) -> dict[str, Any]:
    """The result receipt and the lent AoiTalk tools, as MCP servers of this one attempt."""
    from .remote_worker_gateway import _PORT
    from .result_submission import LENT_TOKEN_ENV, LENT_TOKEN_META, TOKEN_ENV, TOKEN_META
    root = SOURCE_ROOT
    metadata = getattr(attempt, "metadata", None) or {}
    token = metadata.get(TOKEN_META)
    # A separate MCP child receives only a one-attempt receipt credential.
    # It has no general AoiTalk tools, database configuration or owner API key.
    result_server = {}
    if token:
        result_server["aoitalk_result"] = {
            "command": sys.executable,
            "args": ["-B", "-P", "-m", "src.jobs.result_mcp_entry", "--port", str(_PORT)],
            "env": {"PYTHONPATH": str(root), TOKEN_ENV: token},
        }
    lent_server = {}
    if lent := metadata.get(LENT_TOKEN_META):
        lent_server["aoitalk"] = {
            "command": sys.executable,
            "args": ["-B", "-P", "-m", "src.jobs.lent_mcp_entry", "--port", str(_PORT)],
            "env": {"PYTHONPATH": str(root), LENT_TOKEN_ENV: lent},
        }
    return {**result_server, **lent_server}


#: The folder of an attempt that only holds its MCP servers.
_LENT_PLACE = "aoitalk-mcp"


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return '[' + ', '.join(_toml_value(item) for item in value) + ']'
    if isinstance(value, dict):
        return '{' + ', '.join(_toml_string(str(k)) + ' = ' + _toml_value(v) for k, v in value.items()) + '}'
    raise TypeError('unsupported MCP configuration value')



def antigravity_job_settings(cmd: list[str], extra_args: list[str], *, own_shell: bool,
                             settings_path: Path | None = None) -> None:
    """Settings of this one run: trust the folder with its MCP servers, and keep the user's own fast shell out of a Job."""
    path = settings_path or (Path.home() / '.gemini' / 'antigravity-cli' / 'settings.json')
    try:
        saved = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        saved = {}
    if not isinstance(saved, dict) or not isinstance(saved.get('permissions', {}), dict):
        raise ValueError('Antigravity permissions settings are invalid')
    changed: dict[str, Any] = {}
    permissions = dict(saved.get('permissions', {}))
    if extra_args:
        # Nobody answers a question in a Job: the lent tools are only those that this attempt was given.
        lent = json.loads((Path(extra_args[1]) / '.agents' / 'mcp_config.json').read_text(encoding='utf-8'))['mcpServers']
        allowed = permissions.get('allow')
        permissions['allow'] = list(dict.fromkeys([*(allowed if isinstance(allowed, list) else ()), *(f'mcp({name}/*)' for name in lent)]))
        changed['permissions'] = permissions
    if not own_shell:
        denied = permissions.get('deny', [])
        if not isinstance(denied, list) or not all(isinstance(item, str) for item in denied):
            raise ValueError('Antigravity deny rules are invalid')
        changed['permissions'] = {**permissions, 'deny': [*(item for item in denied if item != 'mcp(fastsh/*)'), 'mcp(fastsh/*)']}
    if extra_args:
        trusted = saved.get('trustedWorkspaces')
        changed['trustedWorkspaces'] = [*(trusted if isinstance(trusted, list) else ()), extra_args[1]]
    if not changed:
        return
    if '--settings' in cmd:
        index = cmd.index('--settings') + 1
        overrides = json.loads(cmd[index])
        if not isinstance(overrides, dict) or overrides.keys() & changed.keys():
            raise ValueError('Antigravity invocation settings conflict')
    else:
        cmd.extend(['--settings', '{}'])
        index, overrides = len(cmd) - 1, {}
    cmd[index] = json.dumps({**overrides, **changed}, ensure_ascii=False)


def cli_text_tool_context(attempt: Any, registry: Any) -> str:
    names = callable_tool_names(exposed_tool_names(attempt.tool_ids, registry), registry)
    definitions = [registry.get(name) for name in names] if registry else []
    return CLIAdapter.to_prompt_text(definitions)


def prepare_cli(attempt: Any, context: Any, backend: Any, mode: str) -> tuple[list[str], str]:
    if mode == 'native' and backend.__class__.__name__.lower().startswith('claude'):
        servers = _server_configs(attempt, context)
        from .cli_base import job_temp_dir
        root = job_temp_dir(str(getattr(attempt, 'job_id', 'job')), str(attempt.attempt_id))
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', suffix='.json', prefix='job-mcp-', dir=root, delete=False) as stream:
            json.dump({'mcpServers': servers}, stream, ensure_ascii=False)
            path = stream.name
        return ['--strict-mcp-config', '--mcp-config', path], ''
    if mode == 'native' and backend.__class__.__name__.lower().startswith('antigravity'):
        # It reads MCP servers from a workspace. A folder of this attempt is one more workspace, next to the work's own.
        servers = _server_configs(attempt, context)
        # edition:personal begin free-team
        from src.services.aoidots_cli_desk import CONVERSATION
        if 'aoitalk' in servers and CONVERSATION not in attempt.metadata:
            servers['aoitalk_chat'] = servers.pop('aoitalk')
        # edition:personal end free-team
        if not servers:
            return [], ''
        from .cli_base import job_temp_dir
        place = job_temp_dir(str(getattr(attempt, 'job_id', 'job')), str(attempt.attempt_id)) / _LENT_PLACE
        (place / '.agents').mkdir(parents=True, exist_ok=True)
        (place / '.agents' / 'mcp_config.json').write_text(
            json.dumps({'mcpServers': servers}, ensure_ascii=False), encoding='utf-8')
        return ['--add-dir', str(place)], ''
    if mode != 'native':
        registry = build_job_registry(attempt, context) if attempt.tool_ids else None
        return [], cli_text_tool_context(attempt, registry)
    servers = _server_configs(attempt, context)
    # Codex asks for approval before an MCP tool call and, under ``approval_policy="never"`` (nobody can answer in a Job),
    # refuses it ("MCP tool call requires approval, but approval policy is never").  The Job's MCP server registers only the
    # tools this Attempt was granted (``mcp_entry``), so each of them is approved; a tool that was not granted does not exist.
    from .cli_base import MCP_START_SECONDS
    approved = {name: {**config, 'default_tools_approval_mode': 'approve', 'startup_timeout_sec': MCP_START_SECONDS} for name, config in servers.items()}
    return ['-c', 'mcp_servers=' + _toml_value(approved)], ''


def cleanup_cli(extra_args: list[str]) -> None:
    if extra_args[:1] == ['--add-dir'] and Path(extra_args[1]).name == _LENT_PLACE:
        (Path(extra_args[1]) / '.agents' / 'mcp_config.json').unlink(missing_ok=True)
        return
    if '--mcp-config' not in extra_args:
        return
    index = extra_args.index('--mcp-config') + 1
    if index < len(extra_args):
        path = Path(extra_args[index])
        if path.name.startswith('job-mcp-') and path.suffix == '.json':
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
