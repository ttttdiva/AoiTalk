"""First-party Agent MCP receiver for an active Chat Run."""

from __future__ import annotations

import inspect
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from typing import Any, AsyncIterator, Mapping
from uuid import UUID

from src.runtime_paths import HOME_ROOT

logger = logging.getLogger(__name__)


def _write_schema_diagnostic(record: dict[str, Any]) -> None:
    """Persist only the pre-sanitized list-tools footprint in application logs."""
    try:
        log_dir = HOME_ROOT / "logs" / "app"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "formal_mcp_schema.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
    except OSError:
        # Diagnostics must never prevent a formal MCP response.
        logger.warning("formal_mcp_list_tools diagnostic persistence unavailable")


FORMAL_AGENT_MCP_SERVERS = frozenset({"agent_activity"})
FORMAL_AGENT_ACTIVITY_TOOLS = frozenset({"agent_activity"})
_ACTIVE_RUN_STATES = frozenset(
    {"queued", "running", "waiting", "active", "awaiting_approval", "uncertain"}
)
_FORMAL_ENV = {
    "run_id": "AOITALK_AGENT_RUN_ID",
    "session_id": "AOITALK_AGENT_SESSION_ID",
    "agent_id": "AOITALK_AGENT_ID",
    "agent_revision_id": "AOITALK_AGENT_REVISION_ID",
}
_REQUIRED_DB_ENV = (
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
)


class AgentMcpReceiverDenied(PermissionError):
    """The formal MCP call has no current server-side authority."""

    code = "agent_mcp_receiver_denied"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.code = code or self.code
        super().__init__(message)


def _clean(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 512 or "\x00" in text:
        raise AgentMcpReceiverDenied(f"{label} is missing or invalid")
    return text


def _same(left: Any, right: Any) -> bool:
    return str(left or "").strip().casefold() == str(right or "").strip().casefold()


def _uuid_key(value: Any) -> UUID | str:
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return str(value)


def _required_formal_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for field, env_name in _FORMAL_ENV.items():
        values[field] = _clean(os.environ.get(env_name), env_name)
    # DatabaseManager defaults POSTGRES_PORT to 5432. A formal child must
    # receive an explicit database connection envelope; it may never silently
    # connect using that default or a guessed URL.
    missing_db = [name for name in _REQUIRED_DB_ENV if name not in os.environ]
    if missing_db:
        raise AgentMcpReceiverDenied(
            "formal Agent MCP database connection envelope is incomplete",
            code="agent_mcp_database_env_missing",
        )
    return values


@dataclass(frozen=True, slots=True)
class AgentMcpReceiverContext:
    server_name: str
    tool_name: str
    run_id: str
    session_id: str
    owner_id: str
    agent_id: str
    agent_revision_id: str
    binding_snapshot: Mapping[str, Any]
    execution_config: Mapping[str, Any]
    revision_capabilities: tuple[str, ...] = ()
    revision_tool_ids: tuple[str, ...] | None = None
    project_id: str | None = None

    def safe_dict(self) -> dict[str, Any]:
        return {"server_name": self.server_name, "tool_name": self.tool_name,
                "run_id": self.run_id, "session_id": self.session_id,
                "owner_id": self.owner_id, "agent_id": self.agent_id,
                "agent_revision_id": self.agent_revision_id}


def _allowed_tool(server_name: str, tool_name: str, role: str | None) -> bool:
    server = str(server_name or "").strip().casefold()
    tool = str(tool_name or "").strip().casefold()
    return server == "agent_activity" and tool in FORMAL_AGENT_ACTIVITY_TOOLS


async def verify_formal_agent_mcp_call(
    server_name: str,
    tool_name: str,
    *,
    db_manager: Any | None = None,
    db_session: Any | None = None,
    authority_resolver: Any | None = None,
    now: datetime | None = None,
) -> AgentMcpReceiverContext:
    """Re-read all durable authority for one formal MCP tool call."""

    normalized_server = str(server_name or "").strip().casefold()
    normalized_tool = str(tool_name or "").strip().casefold()
    if normalized_server not in FORMAL_AGENT_MCP_SERVERS:
        raise AgentMcpReceiverDenied("unapproved formal MCP server", code="agent_mcp_server_denied")
    values = _required_formal_env()

    own_db = db_session is None
    db = db_session
    if db is None:
        from ..memory.database import get_database_manager
        manager = db_manager or get_database_manager()
        raw = manager.get_session()
        db = await raw if inspect.isawaitable(raw) else raw

    async def get(model: Any, value: str) -> Any:
        result = db.get(model, _uuid_key(value))
        return await result if inspect.isawaitable(result) else result

    try:
        from ..memory.models import Agent, AgentRevision, AgentRun, ConversationSession
        from .agent_revision_v2 import revision_tool_ids
        from ..llm.tool_policy import agent_revision_tool_id_permits
        run = await get(AgentRun, values["run_id"])
        session = await get(ConversationSession, values["session_id"])
        agent = await get(Agent, values["agent_id"])
        revision = await get(AgentRevision, values["agent_revision_id"])
        if any(row is None for row in (run, session, agent, revision)):
            raise AgentMcpReceiverDenied("Agent Run context is unavailable")
        for observed, expected in (
            (run.id, values["run_id"]), (run.session_id, values["session_id"]),
            (run.agent_id, values["agent_id"]), (run.agent_revision_id, values["agent_revision_id"]),
            (session.id, values["session_id"]), (session.agent_id, values["agent_id"]),
            (revision.agent_id, values["agent_id"]), (session.user_id, run.user_id),
        ):
            if not _same(observed, expected):
                raise AgentMcpReceiverDenied("Agent Run context mismatch")
        if getattr(session, "deleted_at", None) is not None:
            raise AgentMcpReceiverDenied("conversation session is deleted")
        if str(getattr(run, "status", "") or "").casefold() not in _ACTIVE_RUN_STATES:
            raise AgentMcpReceiverDenied("Agent Run is not active")
        if str(getattr(agent, "state", "") or "").casefold() != "active":
            raise AgentMcpReceiverDenied("Agent is not active")
        if not _allowed_tool(normalized_server, normalized_tool, None):
            raise AgentMcpReceiverDenied("unknown Agent MCP tool")
        tool_ids = revision_tool_ids(revision)
        if agent_revision_tool_id_permits(normalized_tool, tool_ids=tool_ids) is False:
            raise AgentMcpReceiverDenied("Agent revision does not permit this tool")
        capabilities = tuple(str(x) for x in (getattr(revision, "capability_ceiling_json", None) or []))
        project_id = getattr(run, "project_id", None)
        return AgentMcpReceiverContext(
            server_name=normalized_server, tool_name=normalized_tool, run_id=values["run_id"],
            session_id=values["session_id"], owner_id=_clean(run.user_id, "run owner"),
            agent_id=values["agent_id"], agent_revision_id=values["agent_revision_id"],
            project_id=str(project_id) if project_id else None,
            binding_snapshot={"agent_id": values["agent_id"], "agent_revision_id": values["agent_revision_id"],
                              "capability_ceiling": list(capabilities), "tool_ids": tool_ids},
            execution_config={"run_id": values["run_id"], "agent_run_id": values["run_id"]},
            revision_capabilities=capabilities,
            revision_tool_ids=tuple(tool_ids) if tool_ids is not None else None,
        )
    finally:
        if own_db and db is not None:
            result = db.close()
            if inspect.isawaitable(result):
                await result


@asynccontextmanager
async def formal_agent_mcp_call_context(
    server_name: str,
    tool_name: str,
    *,
    db_manager: Any | None = None,
    db_session: Any | None = None,
    authority_resolver: Any | None = None,
) -> AsyncIterator[AgentMcpReceiverContext]:
    """Verify one call, bind exact ContextVars, and always reset them."""

    context = await verify_formal_agent_mcp_call(
        server_name,
        tool_name,
        db_manager=db_manager,
        db_session=db_session,
        authority_resolver=authority_resolver,
    )
    from .agent_run_service import reset_current_agent_run_id, set_current_agent_run_id
    from .turn_context import reset_turn_context, set_turn_context

    run_token = set_current_agent_run_id(context.run_id)
    turn_token = set_turn_context(
        user_id=context.owner_id,
        session_id=context.session_id,
        project_id=context.project_id,
        agent_id=context.agent_id,
        agent_revision_id=context.agent_revision_id,
        agent_execution_binding=context.binding_snapshot,
        agent_role="operator",
        agent_execution_config=context.execution_config,
    )
    from ..llm.tool_policy import set_current_agent_tool_scope
    scope_token = set_current_agent_tool_scope(
        context.revision_capabilities, tool_ids=context.revision_tool_ids,
    )
    try:
        yield context
    finally:
        if scope_token is not None:
            from ..llm.tool_policy import reset_current_agent_tool_scope
            reset_current_agent_tool_scope(scope_token)
        reset_turn_context(turn_token)
        reset_current_agent_run_id(run_token)


def build_formal_agent_mcp_server(server_name: str) -> Any:
    """Build one bundled FastMCP server with guarded first-party tools."""

    from mcp.server.fastmcp import FastMCP

    normalized_server = str(server_name or "").strip().casefold()
    if normalized_server != "agent_activity":
        raise ValueError("unknown formal Agent MCP server")

    class DiagnosticFastMCP(FastMCP):
        async def list_tools(self) -> list[Any]:
            tools = await super().list_tools()
            # Only fixed first-party names and byte counts enter diagnostics;
            # schema contents and request/context values never do.
            allowed = FORMAL_AGENT_ACTIVITY_TOOLS
            sizes = {
                tool.name: len(
                    json.dumps(tool.inputSchema, ensure_ascii=False, separators=(",", ":"))
                    .encode("utf-8")
                )
                for tool in tools
                if tool.name in allowed
            }
            raw_run_id = os.environ.get("AOITALK_AGENT_RUN_ID")
            try:
                run_id = str(UUID(raw_run_id)) if raw_run_id is not None else None
            except ValueError:
                run_id = None
            _write_schema_diagnostic(
                {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "server": normalized_server,
                    "count": len(tools),
                    "run_id": run_id,
                    "pid": os.getpid(),
                    "input_schema_json_bytes": sizes,
                }
            )
            logger.warning(
                "formal_mcp_list_tools server=%s count=%d input_schema_json_bytes=%s",
                normalized_server,
                len(tools),
                json.dumps(sizes, sort_keys=True, separators=(",", ":")),
            )
            return tools

    mcp = DiagnosticFastMCP(f"aoitalk-{normalized_server}")
    from ..tools.agent_activity import build_agent_activity_tool
    definitions = [build_agent_activity_tool()]
    for definition in definitions:
        function = definition.function

        def _factory(tool_name: str, target: Any, description: str):
            @wraps(target)
            async def guarded(*args: Any, **kwargs: Any) -> Any:
                async with formal_agent_mcp_call_context(normalized_server, tool_name) as context:
                    success = False
                    try:
                        from ..llm.tool_policy import check_tool_call_allowed
                        decision = check_tool_call_allowed(tool_name, tool_args=kwargs, tool_definition=definition)
                        if not decision.allowed:
                            raise AgentMcpReceiverDenied(decision.reason)
                        result = target(*args, **kwargs)
                        result = await result if inspect.isawaitable(result) else result
                        success = True
                        return result
                    finally:
                        try:
                            from .agent_run_service import AgentRunService
                            await AgentRunService().record_tool_call(
                                context.run_id, tool_name=tool_name, success=success,
                                metadata={"source": "native_mcp_usage"},
                            )
                        except Exception:
                            logger.warning("Could not record MCP tool usage", exc_info=True)

            mcp.tool(name=tool_name, description=description)(guarded)

        _factory(definition.name, function, definition.description)
    return mcp


def main(server_name: str | None = None) -> None:
    selected = str(server_name or os.environ.get("AOITALK_AGENT_MCP_SERVER") or "").strip().casefold()
    if not selected:
        raise SystemExit("formal Agent MCP server name is required")
    build_formal_agent_mcp_server(selected).run()


__all__ = [
    "AgentMcpReceiverContext",
    "AgentMcpReceiverDenied",
    "FORMAL_AGENT_MCP_SERVERS",
    "build_formal_agent_mcp_server",
    "formal_agent_mcp_call_context",
    "main",
    "verify_formal_agent_mcp_call",
]
