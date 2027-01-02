"""Direct remote-worker calls into the existing Job tool boundary.

The loopback listener is only an adapter for HomeMCPGateway. Each running
attempt grants a random, ephemeral credential. No global Gateway credential
or user account credential is sent to a remote agent.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit
from typing import Any

from .external_agent_files import (
    FILE_TOOLS, WORKSPACE_CHECK_TOOLS,
    offered_filesystem_tools, perform_file_request, remote_tool_value, withheld_tool_feedback,
)
from .tool_bridge import (
    ToolCallOutcome, build_job_registry, callable_tool_names, execute_text_call,
    exposed_tool_names, invoke_job_tool, job_native_shell_allowed, tool_may_have_effects,
)
from src.services.outbound_privacy_service import redact_secret_for_local_display
from src.services.agent_authority import JOB_COMMAND_GROUPS, JOB_WORKSPACE_GROUPS
from .result_submission import (JOB_BROKER_PORT, TOOL_NAME, ResultEnvelopeRejected, ResultSlot,
                                attempt_slot, complete_direct,
                                prepare_attempt, _redact)

COMMAND_TOOLS = frozenset({
    "execute_command", "shell_command", "run_command", "read_command_output", "list_commands", "stop_command",
}).union(*JOB_COMMAND_GROUPS.values())
DIRECT_FILE_TOOLS = FILE_TOOLS.union(*JOB_WORKSPACE_GROUPS.values()) | {
    "search_files", "write_file", "delete_file", "get_repo_map", "get_repo_tree", "repo_map",
    "bm25_search", "search_workspace",
}
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_PORT = JOB_BROKER_PORT
# The relays in front of this broker drop a response after 100 seconds and
# report its outcome as unknown. A settled tool result must leave before that.
RESPONSE_BUDGET_SECONDS = 70.0
def local_job_url() -> str:
    return f"http://127.0.0.1:{_PORT}/job"


def public_origin(provider: str | None = None) -> str:
    # Private queues and some chat providers never receive a public Job token.
    if provider == "pickle":
        return ""
    # Keep per-provider rollout independent of connector readiness.
    providers = {p.strip() for p in os.getenv("AOITALK_WORKER_GATEWAY_PROVIDERS", "cue").split(",")}
    if provider is not None and provider not in providers:
        return ""
    value = os.getenv("AOITALK_WORKER_GATEWAY_URL", "").strip().rstrip("/")
    if not value:
        return ""
    # Malformed settings disable the connector; never dispatch a credential
    # to an origin interpreted differently by the provider and our HTTP stack.
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return ""
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return ""
    if (parsed.scheme != "https" or not host or port == 0 or parsed.netloc.endswith(":")
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path != "/aoitalk-worker"
            or any(ch in value for ch in ("?", "#", "\\", "%"))):
        return ""
    return value


def lasting_token(name: str) -> str:
    """The same credential for the same turn after a restart of AoiTalk. Nothing of it is stored.

    It opens nothing by itself: a lease has to be open under it.
    """
    from src.security.field_crypto import get_data_key

    key = hmac.new(get_data_key(), b"aoitalk job broker lease", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(hmac.new(key, name.encode(), hashlib.sha256).digest()).decode().rstrip("=")


WRITE_FILE_TOOLS = JOB_WORKSPACE_GROUPS["job_workspace_write"] | frozenset({
    "write_file", "create_file", "edit_file", "append_to_file", "delete_file",
})


def offered_direct_tools(attempt, context):
    """Every AoiTalk tool this Attempt exposes, as the API and CLI text loops offer them.

    Only workspace-bound tools follow the Attempt's workspace grant; Docs,
    Task/Project, Web and Job tools are offered whenever the Attempt exposes
    them. Each call still goes through ``execute_text_call`` (central guard)
    and the Lease's outbound privacy protection.
    """
    if not attempt.tool_ids:
        return None, []
    registry, base = (offered_filesystem_tools(attempt, context)
                      if attempt.workspace is not None else (None, []))
    if registry is None:
        registry = build_job_registry(attempt, context)
    names = set(callable_tool_names(exposed_tool_names(attempt.tool_ids, registry), registry))
    if attempt.workspace is None:
        names -= DIRECT_FILE_TOOLS | COMMAND_TOOLS | WORKSPACE_CHECK_TOOLS
    else:
        if not attempt.workspace.write:
            names -= WRITE_FILE_TOOLS
        if not (attempt.workspace.commands or attempt.workspace.write):
            names -= COMMAND_TOOLS
        # Workspace checks are offered only as ``offered_filesystem_tools`` registers them.
        names -= WORKSPACE_CHECK_TOOLS - {tool.name for tool in base}
    return registry, [registry.get(name) for name in sorted(names) if registry.get(name) is not None]


@dataclass
class Lease:
    attempt: Any
    context: Any
    registry: Any
    tools: list
    deadline: float
    records: list
    progress: Any
    privacy: Any
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    receipts: dict = field(default_factory=dict)
    # A cancelled dispatch can release the lock without an outcome. Keep
    # that request pending even when a later call completes successfully.
    pending_calls: set[str] = field(default_factory=set, init=False)
    closed: bool = False
    # Whether the one who works ever asked what there is.
    reached: bool = field(default=False, init=False)
    # Calls of this turn from before AoiTalk restarted, by request_id. What came of them is not kept.
    earlier: dict[str, str] = field(default_factory=dict)
    # Long remote prompts can reference the same already-authorized input via
    # this lease rather than silently losing required Job instructions.
    context_pages: tuple[str, ...] = ()
    context_receipts: dict[str, tuple[int, dict]] = field(default_factory=dict)
    result_slot: ResultSlot | None = field(default=None, init=False)
    result_envelope_correction: str | None = field(default=None, init=False)
    # Set by a transport whose agent passes the token itself, from its prompt.
    echo_token: bool = False
    # The live credential while the broker publishes this lease.
    token: str = field(default="", init=False, repr=False)

    def prepare_result(self):
        """Advertise the receipt only on direct connections, never on a chat relay."""
        self.result_slot = attempt_slot(self.attempt)
        if self.result_slot is None:
            return self.attempt
        if not self.attempt.tool_ids:
            self.tools = []
        # The result slot is the one submit_job_result on this lease, even
        # when the registry also defines it for other transports.
        self.tools = [tool for tool in self.tools if tool.name != TOOL_NAME]
        self.tools = [*self.tools, self.result_slot.definition()]
        return prepare_attempt(self.attempt, "gateway")

    def finish_result(self, result, token):
        if self.result_slot is None:
            return result
        return complete_direct(self.result_slot, result, "gateway", token)

    def missing_context_pages(self) -> list[int]:
        received = {page for page, _ in self.context_receipts.values()}
        return [page for page in range(1, len(self.context_pages) + 1) if page not in received]

    def missing_workspace_receipt(self) -> bool:
        # A card's report goes to the one who gave it out, who judges it.
        if (self.attempt.metadata or {}).get("aoidots_native_host"):
            return False
        return self.attempt.workspace is not None and not any(r.get("ok") is True for r in self.records)

    def context_hint(self) -> str:
        missing = self.missing_context_pages()
        example = {"action": "call", "name": "read_job_context",
                   "arguments": {"page": missing[0] if missing else 1},
                   "request_id": "context-" + secrets.token_hex(8)}
        return (f"Missing pages: {missing}. Use a fresh request_id for each new call. "
                f"Example: {json.dumps(example)}")

    async def dispatch(self, payload: dict) -> dict:
        arguments = payload.get("arguments")
        if self.echo_token and self.token and payload.get("name") == TOOL_NAME and arguments is not None:
            # A repeated token pasted into the report would get the whole submission
            # rejected. Mask it here; it is still never recorded.
            payload = {**payload, "arguments": _redact(arguments, self.token)}
        response = await self._dispatch(payload)
        # A remote agent may compact away the request that carried its token.
        # Every response repeats it, so the latest result still allows submission.
        # Added after receipts and records are stored; neither keeps the token.
        return {**response, "job_token": self.token} if self.echo_token and self.token else response

    async def _dispatch(self, payload: dict) -> dict:
        async with self.lock:
            if self.closed or time.monotonic() >= self.deadline:
                raise PermissionError("Job lease is no longer active")
            self.reached = True
            if payload.get("action") == "search":
                from .job_context import context_tool, lookup

                tools = [*self.tools, context_tool()] if self.context_pages else self.tools
                return lookup(tools, payload.get("query", ""), payload.get("offset", 0))
            if payload.get("action") == "list":
                result = {"workspace": self.attempt.workspace.path if self.attempt.workspace and self.attempt.tool_ids else None, "tools": [
                    {"name": tool.name, "description": tool.description, "inputSchema": tool.to_json_schema()}
                    for tool in self.tools
                ]}
                if self.context_pages:
                    result["tools"].append({
                        "name": "read_job_context",
                        "description": f"Read the complete assigned Job instructions and documents, page 1 through {len(self.context_pages)}. Read all pages before completing the Job.",
                        "inputSchema": {"type": "object", "properties": {"page": {"type": "integer", "minimum": 1, "maximum": len(self.context_pages)}}, "required": ["page"], "additionalProperties": False},
                    })
                if self.attempt.workspace and job_native_shell_allowed(self.attempt, self.context) and any(t.name == "execute_command" for t in self.tools):
                    result["command_environment"] = {
                        "backend_kind": "native_windows", "os": "Windows",
                        "shell": "powershell", "python": "python (AoiTalk host runtime)",
                        "filesystem_isolation": False,
                    }
                return result
            if payload.get("action") != "call":
                raise ValueError("Unknown action")
            name = payload.get("name")
            args = payload.get("arguments")
            request_id = payload.get("request_id")

            async def report_error(outcome: ToolCallOutcome) -> dict:
                recorded_name = name if isinstance(name, str) and name else "call_job_tool"
                self.records.append(outcome.record(len(self.records) + 1, recorded_name, args))
                await self.progress("Gateway: tool call rejected")
                return outcome.feedback()

            if not isinstance(name, str) or not name:
                return await report_error(ToolCallOutcome.rejected("A tool name is required"))
            if name == "read_job_context" and self.context_pages:
                if (not isinstance(args, dict) or set(args) != {"page"}
                        or type(args["page"]) is not int or not 1 <= args["page"] <= len(self.context_pages)
                        or not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
                    error = "Valid context page and request_id required"
                    # edition:personal begin personal-ai
                    if self.attempt.route.executor == "muse":
                        error += ". " + self.context_hint()
                    # edition:personal end personal-ai
                    return await report_error(ToolCallOutcome.rejected(error))
                page = args["page"]
                if request_id in self.receipts:
                    return await report_error(ToolCallOutcome.rejected("request_id was already used for a workspace operation"))
                if request_id in self.context_receipts:
                    prior_page, result = self.context_receipts[request_id]
                    if prior_page != page:
                        return await report_error(ToolCallOutcome.rejected("request_id was already used for a different context page"))
                    return result
                if len(self.context_receipts) >= len(self.context_pages) * 4:
                    return await report_error(ToolCallOutcome.rejected("Context read receipt capacity reached; reuse the same request_id for retries"))
                # No file/command operation and no credit against the Job's
                # actual workspace tool budget. Apply its outbound policy.
                try:
                    protected = await self.privacy.protect(
                        {"tool_result": {"success": True, "result": {
                            "page": page, "pages": len(self.context_pages),
                            "text": redact_secret_for_local_display(self.context_pages[page-1]),
                        }}}, provider=self.attempt.route.provider or self.attempt.route.executor,
                        source_kind="external_agent_job")
                    result = json.loads(json.dumps(protected.payload["tool_result"], ensure_ascii=False, default=str))
                    if result.get("success") is True and isinstance(result.get("result", {}).get("text"), str):
                        self.context_receipts[request_id] = (page, result)
                    return result
                except Exception:
                    return await report_error(ToolCallOutcome.rejected("Outbound policy denied the Job context"))
            tool = next((tool for tool in self.tools if tool.name == name), None)
            if tool is None:
                return await report_error(ToolCallOutcome.rejected("Tool is not granted to this Job"))
            if not isinstance(args, dict) or not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
                return await report_error(ToolCallOutcome.rejected("arguments and unique request_id are required"))
            if request_id in self.context_receipts:
                return await report_error(ToolCallOutcome.rejected("request_id was already used for a context read"))
            digest = hashlib.sha256(json.dumps([name, args], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if (before := self.earlier.get(request_id)) and request_id not in self.receipts and (
                    before != digest or tool_may_have_effects(getattr(tool, "side_effect", None))):
                self.receipts[request_id] = (before, None)
            if request_id in self.receipts:
                previous_digest, previous_result = self.receipts[request_id]
                if previous_digest != digest:
                    return await report_error(ToolCallOutcome.rejected("request_id was already used for different arguments"))
                if previous_result is None:
                    return await report_error(ToolCallOutcome(
                        False, error="Previous execution outcome is unknown; verify its state before repeating the operation",
                        executed=None, side_effects="unknown",
                    ))
                return previous_result
            limit = self.attempt.budget.max_tool_rounds
            if (limit is not None and not (name == TOOL_NAME and self.result_slot and not self.attempt.tool_ids)
                    and request_id not in self.receipts
                    and len(self.receipts) >= limit):
                return await report_error(ToolCallOutcome.rejected("Job tool budget exhausted"))
            if name == TOOL_NAME and self.result_slot is not None:
                # edition:personal begin personal-ai
                if self.attempt.route.executor == "muse":
                    # A correctable precondition failure is not a submission.
                    # Leave both the slot and the operation budget untouched.
                    if self.missing_context_pages():
                        return ToolCallOutcome.rejected(
                            "Result not submitted. Read only the missing pages, then call submit_job_result "
                            "again in this attempt. Do not repeat completed work. " + self.context_hint()
                        ).feedback()
                    if self.missing_workspace_receipt():
                        return ToolCallOutcome.rejected(
                            "Result not submitted. Verify the work with a granted Job tool successfully, "
                            "then call submit_job_result again. Do not repeat completed work."
                        ).feedback()
                # edition:personal end personal-ai
                # The result slot grants no workspace operations and must not
                # count as proof of a read, edit or verification.
                rejected = "Result was not accepted. Do not resend."
                if self.result_envelope_correction == "spent":
                    result = ToolCallOutcome.rejected(rejected).feedback()
                    self.receipts[request_id] = (digest, result)
                    return result
                if self.result_envelope_correction == "offered":
                    self.result_envelope_correction = "spent"
                try:
                    value = self.result_slot.submit_arguments(self.privacy.restore(args))
                except ResultEnvelopeRejected:
                    slot = self.result_slot
                    if (self.result_envelope_correction is None and slot.digest is None
                            and not slot.closed and time.monotonic() < slot.deadline):
                        self.result_envelope_correction = "offered"
                        result = ToolCallOutcome.rejected(
                            "No result was received. Correct only this result submission once, without "
                            "repeating any work. Use a new request_id and set arguments to "
                            '{"result": <the result object>}.'
                        ).feedback()
                        result["correction_allowed"] = True
                    else:
                        result = ToolCallOutcome.rejected(rejected).feedback()
                except (TypeError, ValueError, PermissionError):
                    self.result_slot.rejected = True
                    result = ToolCallOutcome.rejected(rejected).feedback()
                else:
                    result = {"success": True, "result": value}
                self.receipts[request_id] = (digest, result)
                return result
            self.receipts[request_id] = (digest, None)
            self.pending_calls.add(request_id)
            await self.progress(f"Gateway: {name} starting")
            # Same authority, validation, live revision and workspace scope as
            # the ordinary AoiTalk tools. Never execute a model's final answer.
            try:
                args = self.privacy.restore(args)
            except Exception:
                outcome = ToolCallOutcome.rejected("Could not restore the tool arguments")
            else:
                async def invoke():
                    call = {"name": name, "args": args}
                    if name in FILE_TOOLS | WORKSPACE_CHECK_TOOLS:
                        return await perform_file_request(self.registry, self.tools, self.attempt, self.context, call)
                    return await execute_text_call(self.registry, self.attempt, call, self.context)

                outcome = await invoke_job_tool(
                    invoke, side_effect=getattr(tool, "side_effect", None), attempt=self.attempt,
                    context=self.context, tool_name=name, arguments=args, operation_id=request_id,
                )
            self.records.append(outcome.record(len(self.records) + 1, name, args))
            self.pending_calls.discard(request_id)
            await self.progress(f"Gateway: {name}")

            async def seal():
                # Apply the same outbound policy as the ordinary remote agent
                # loop, including masking. Do not leak a denied result.
                try:
                    result = outcome.feedback()
                    if "result" in result:
                        result["result"] = remote_tool_value(result["result"])
                    protected = await self.privacy.protect({"tool_result": redact_secret_for_local_display(result)},
                                                           provider=self.attempt.route.provider or self.attempt.route.executor, source_kind="external_agent_job")
                    return json.loads(json.dumps(protected.payload["tool_result"], ensure_ascii=False, default=str))
                except Exception:
                    return withheld_tool_feedback(outcome)

            # The operation is settled here. Record its receipt before the
            # response leaves, so a lost response reconciles to this
            # outcome and never to a second execution.
            result = await seal()
            if (self.attempt.route.executor == "gemini_web" and self.attempt.metadata.get("chat_member_id")
                    and len(self.records) >= 40):
                result["continuation"] = ("区切りです。残りがあれば次の操作の前に、先頭行に [[AOITALK_CONTINUE]]、"
                                          "続けて済んだ作業と次の一手を短く返してください。")
            self.receipts[request_id] = (digest, result)
            return result


class WorkerBroker:
    def __init__(self):
        self.leases: dict[str, Lease] = {}
        self.server = None
        self.task = None
        self.start_lock = asyncio.Lock()

    async def handle(self, request):
        from starlette.responses import JSONResponse
        if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
            return JSONResponse({"error": "loopback only"}, status_code=403)
        try:
            raw = bytearray()
            async for block in request.stream():
                if len(raw) + len(block) > 2 * 1024 * 1024:
                    return JSONResponse({"error": "request too large"}, status_code=413)
                raw.extend(block)
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("Expected object")
            token = body.pop("token", "")
            if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
                raise PermissionError("Invalid job token")
            lease = self.leases.get(hashlib.sha256(token.encode()).hexdigest())
            if lease is None:
                raise PermissionError("Invalid or expired job token")
            result = await lease.dispatch(body)
            return JSONResponse(result)
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def start(self):
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        from ...api.axum_host import AxumHost, HostConfig
        from ...api.operations import Application

        async with self.start_lock:
            if self.task is not None and not self.task.done() and self.server.started:
                return

            async def health(request):
                return JSONResponse({"service": "aoitalk-worker-broker", "ready": True})

            app = Application(
                openapi_url=None,
                routes=[
                    Route("/health", health),
                    Route("/job", self.handle, methods=["POST"]),
                ],
            )
            # Bind only on loopback. The main server owns the process and signals.
            self.server = AxumHost(
                HostConfig(app, "127.0.0.1", _PORT, prefix="", workspace=False)
            )
            self.task = asyncio.create_task(self.server.serve(), name="job-broker")
            try:
                async with asyncio.timeout(10):
                    while not self.server.started:
                        if self.task.done():
                            self.task.result()
                            raise RuntimeError("Worker broker exited before startup")
                        await asyncio.sleep(0.02)
            except BaseException:
                self.server.should_exit = True
                await asyncio.gather(self.task, return_exceptions=True)
                raise

    @asynccontextmanager
    async def open(self, lease: Lease | ResultSlot, token: str | None = None):
        await self.start()
        token = token or secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        self.leases[digest] = lease
        if isinstance(lease, Lease):
            lease.token = token
        try:
            yield token
        finally:
            lease.closed = True
            self.leases.pop(digest, None)
            # Wait for any already-authorized operation before the workspace
            # lease is released. No new operations can enter after closure.
            async with lease.lock:
                pass


_broker = None

def broker():
    global _broker
    # Production uses one event loop. Tests may use separate loops.
    if _broker is None or (_broker.task is not None and _broker.task.done()):
        _broker = WorkerBroker()
    return _broker


def active_job_token(token: str, *, attempt_id: str, executor: str, owner_user_id: str) -> bool:
    """Verify a server-issued, live credential before delivering it to its assigned worker."""
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        return False
    lease = broker().leases.get(hashlib.sha256(token.encode()).hexdigest())
    return bool(isinstance(lease, Lease) and not lease.closed and time.monotonic() < lease.deadline
                and lease.attempt.attempt_id == attempt_id
                and lease.attempt.owner_user_id == owner_user_id
                and lease.attempt.route.executor == executor)


def connection_instruction(provider: str, url: str, token: str, workspace: str | None, connector: bool = False,
                           *, tool_names: tuple[str, ...] = ()) -> str:
    # edition:personal begin personal-ai
    if provider == "claude_duet":
        if not connector:
            raise ValueError("This provider requires an installed native MCP connector")
        location = ("Your assigned Windows workspace: " + workspace + ". Use only the native MCP tools for this PC; "
                    "your cloud VM is not the workspace. " if workspace else
                    "Use the native MCP connector for the assigned Job context and granted tools. ")
        granted = ", ".join(tool_names)
        return (location + "Use the installed AoiTalk Job Gateway MCP connector. Call its individually named tools "
                "directly (for example read_file, list_directory, execute_command), not list_job_tools, "
                "call_job_tool, HTTP, curl, or JSON chat replies. "
                + ("Granted Job tools: " + granted + ". " if granted else "")
                + "If asked to read long context, call read_job_context directly for each requested page. "
                "Pass scope_token " + token + " to each native tool and a unique operation_id for each operation. "
                "Do not repeat a result submission after a lost response. Never store or report the token. "
                "Resolve ordinary implementation decisions using the Job context and tools; only report a genuine blocker. "
                "Complete the assignment before giving the final answer.")
    # edition:personal end personal-ai
    base = ("The assigned workspace lives on your owner's Windows PC: "
            + (workspace or "") + ". Access it ONLY through the gateway below. "
            "You may use the shell or Python in your cloud VM to send HTTPS requests to the gateway; "
            "that does not mean the workspace is in your VM. Do not use remote desktop, device authorization, "
            "or local cloud-VM filesystem tools to access the Windows workspace. "
            "The token is temporary and only authorizes this attempt. "
            "Do not save it in memory, files or your final report. Use a unique request_id for every different tool call; "
            "do not repeat a result submission if the response is lost.")
    if workspace is None:
        base = ("The Job Gateway below provides this attempt's authorized AoiTalk tools and assigned context. "
                "No Windows workspace is attached. "
                "The temporary token authorizes only this attempt. Do not save it in memory, files or your final report. "
                "Use a unique request_id for each tool call. Do not repeat a result submission if the response is lost.")
    http = ("\nUse your cloud runtime's HTTP client (curl or Python requests). "
            "POST " + url + "/api with Authorization: Bearer " + token + " and Content-Type: application/json."
            '\nDiscover tools with {"action":"search","query":"keyword","offset":0}; exact name returns its schema. '
            'Then send {"action":"call","name":"<tool name>","arguments":{...},"request_id":"unique-id"}. '
            "Use the returned result for the next operation. Do not send tool-request JSON as a chat reply. "
            "After work is finished, send your normal final answer in this conversation.")
    if provider == "cue":
        return (base + http + "\nUse HTTPS for every PC tool operation and context page. "
                "Resolve ordinary implementation decisions using the assigned Job context; "
                "return actual results and genuine blockers, and finish the assigned work before replying.")
    return base + http + "\nThe same gateway also exposes MCP at " + url + "/mcp."
