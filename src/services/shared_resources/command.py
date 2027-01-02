"""Resource planning and the foreground command thread bridge."""

import asyncio
import contextvars
import ntpath
import shlex
import uuid
import threading
import time
from contextlib import contextmanager
import subprocess
import re
from datetime import datetime

from .boundary import _context, bind_resource_context, resource_section

_bridge = contextvars.ContextVar("command_resource_bridge", default=None)
_call_id = contextvars.ContextVar("command_resource_call_id", default=None)


@contextmanager
def bind_command_call(call_id):
    token = _call_id.set(str(call_id))
    try:
        yield
    finally:
        _call_id.reset(token)


def plan_command(command, run_in_background=False):
    if not isinstance(command, str):
        return None
    try:
        args = shlex.split(command, posix=False)
    except ValueError:
        return None
    args = [arg.strip("\"'") for arg in args]
    if not args:
        return None
    name = (
        ntpath.basename(args[0])
        .lower()
        .removesuffix(".exe")
        .removesuffix(".cmd")
        .removesuffix(".bat")
    )
    if (
        name == "adb"
        and len(args) >= 4
        and args[1] == "-s"
        and args[2]
        and not args[2].startswith("-")
    ):
        return ("device", args[2])
    lower = [arg.lower() for arg in args[1:]]
    informational = {"-h", "--help", "-help", "help", "-version", "--version"}
    if name == "pytest":
        return ("cpu", "local")
    if name in {"gradle", "gradlew"} and any(
        x.split(":")[-1].startswith(("assemble", "build", "test", "check"))
        for x in lower if not x.startswith("-")
    ):
        return ("cpu", "local")
    if name in {"npm", "pnpm", "yarn"} and lower:
        task = lower[1] if len(lower) > 1 and lower[0] == "run" else lower[0]
        if task in {"build", "test"}:
            return ("cpu", "local")
    if name in {"tsc", "jest"} and not any(x in informational or x == "-v" for x in lower):
        return ("cpu", "local")
    if name == "vitest" and lower and lower[0] == "run" and not any(x in informational for x in lower):
        return ("cpu", "local")
    if name == "ffmpeg" and "-i" in lower:
        # A single frame is the common inexpensive thumbnail path.  No file
        # or executable is opened to decide whether a command needs a hold.
        one_frame = any(lower[i] in {"-frames:v", "-vframes", "-frames"}
                        and i + 1 < len(lower) and lower[i + 1] == "1"
                        for i in range(len(lower)))
        if not one_frame and not any(x in informational for x in lower):
            return ("cpu", "local")
    if (
        name in {"python", "python3", "py"}
        and len(lower) >= 2
        and lower[:2] == ["-m", "pytest"]
    ):
        return ("cpu", "local")
    return None


def is_adb_device_command(command):
    if not isinstance(command, str):
        return False
    try:
        args = shlex.split(command, posix=False)
    except ValueError:
        return False
    if not args:
        return False
    executable = ntpath.basename(args[0].strip("\"'")).lower()
    executable = (
        executable.removesuffix(".exe").removesuffix(".cmd").removesuffix(".bat")
    )
    return executable == "adb" and (len(args) < 2 or args[1].lower() != "devices")


def prepare_device_commands(commands, serials, *, single=False):
    """Resolve defaults using trusted ledger serials; never launch discovery here."""
    resolved, plans = [], []
    for command in commands:
        if not isinstance(command, str) or (
            not single and any(c in command for c in "\n\r;&|`<>$")
        ):
            raise ValueError("device session requires structured adb commands")
        if single:
            # Shell composition must not hide a second resource operation. Quoted
            # shell arguments remain untouched; pipes to ordinary filters are valid.
            unquoted = re.sub(r"\"[^\"]*\"|'[^']*'", "", command)
            if (any(c in unquoted for c in "\n\r;&`$")
                    or re.search(r"\|\s*(?:[^\s|]*[/\\])?adb(?:\.exe|\.cmd|\.bat)?(?:\s|$)", unquoted, re.I)):
                raise ValueError("multiple device operations require a structured session")
        args = [arg.strip("\"'") for arg in shlex.split(command, posix=False)]
        if (
            not args
            or ntpath.basename(args[0])
            .lower()
            .removesuffix(".exe")
            .removesuffix(".cmd")
            .removesuffix(".bat")
            != "adb"
        ):
            raise ValueError("device session requires adb commands")
        if len(args) < 2 or args[1].lower() in (
            "devices",
            "start-server",
            "kill-server",
            "connect",
            "disconnect",
        ):
            raise ValueError("device session requires a device operation")
        if args[1] == "-s":
            if len(args) < 4 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", args[2]):
                raise ValueError("invalid adb serial")
            serial = args[2]
        else:
            if args[1].startswith("-") or len(serials) != 1:
                raise ValueError(
                    "adb device is ambiguous or unavailable; specify an authorized serial"
                )
            serial = serials[0]
            if not re.fullmatch(r"[A-Za-z0-9_.:-]+", serial):
                raise ValueError("invalid observed adb serial")
            # Preserve the user's original quoting and shell syntax exactly.
            match = re.match(r"\s*(?:\"[^\"]*\"|'[^']*'|[^\s]+)", command)
            if not match:
                raise ValueError("invalid adb command")
            command = command[: match.end()] + " -s " + serial + command[match.end() :]
        resolved.append(command)
        plans.append(("device", serial))
    if not resolved:
        raise ValueError("device session must contain commands")
    return resolved, plans


async def resolve_device_commands(commands, *, single=False, turn=None):
    """Read the same runtime ledger used for the subsequent resource hold."""
    from sqlalchemy import select
    from src.memory.models.shared_resources import Resource

    context = _context.get()
    if context is None:
        user_id = getattr(turn, "user_id", None)
        if not user_id:
            raise RuntimeError("device command requires a resource owner")
        with bind_resource_context(owner_user_id=user_id):
            return await resolve_device_commands(commands, single=single, turn=turn)
    runtime = context[1]
    async with runtime._session() as db:
        rows = (
            await db.scalars(select(Resource).where(Resource.kind == "device"))
        ).all()
        now = datetime.utcnow()
        serials = []
        registered = set()
        for row in rows:
            snapshot = row.snapshot if isinstance(row.snapshot, dict) else {}
            serial = row.id.removeprefix("device:") if row.id.startswith("device:") else None
            if (serial and snapshot.get("adb_state") != "unauthorized"
                    and not (snapshot.get("online") is True and snapshot.get("authorized") is False)):
                registered.add(serial)
            if (
                row.snapshot_at
                and 0 <= (now - row.snapshot_at).total_seconds() <= 60
                and snapshot.get("online") is True
                and snapshot.get("authorized") is True
                and isinstance(serial, str)
                and snapshot.get("serial") == serial
            ):
                serials.append(serial)
    resolved, plans = prepare_device_commands(commands, serials, single=single)
    if any(serial not in registered for _, serial in plans):
        raise ValueError("adb device is offline, unauthorized or observation is stale")
    return resolved, plans


async def execute_command_resource(plan, invoke, turn, *, plans=None, session=False):
    if plan is None:
        return await invoke()
    context = _context.get()
    if context is None:
        user_id = getattr(turn, "user_id", None)
        if not user_id:
            if session or plan[0] == "device":
                raise RuntimeError("device command requires a resource owner")
            return await invoke()
        with bind_resource_context(owner_user_id=user_id):
            return await execute_command_resource(
                plan, invoke, turn, plans=plans, session=session
            )
    operation_id = "execute_command:" + (_call_id.get() or str(uuid.uuid4()))
    resource_ids = sorted(
        {f"{kind}:{physical}" for kind, physical in (plans or [plan])}
    )
    needs = [{"resource_id": rid, "slots": 1} for rid in resource_ids]
    async with resource_section(
        *plan, operation_id=operation_id, needs=needs, session=session
    ) as section:
        bridge = {
            "section": section,
            "loop": asyncio.get_running_loop(),
            "session": str(uuid.uuid4()),
            "attempted": False,
            "attempted_resources": set(),
            "resource_id": section.resource_id,
        }
        token = _bridge.set(bridge)
        try:
            return await invoke()
        finally:
            try:
                for resource_id in resource_ids:
                    if resource_id not in bridge["attempted_resources"]:
                        await section.runtime.record_command_not_started(
                            section.request_id, section.owner, resource_id
                        )
            finally:
                _bridge.reset(token)


def process_started(process):
    if getattr(process, "_aoitalk_owned_resource_tree", False):
        return None
    bridge = _bridge.get()
    if bridge is None:
        return None
    import psutil

    section = bridge["section"]
    identity = {
        "pid": process.pid,
        "create_time": psutil.Process(process.pid).create_time(),
    }
    operation = (
        identity
        if section.resource_id.startswith("cpu:")
        else {"session": bridge["session"]}
    )

    async def record():
        await section.record_process(**identity)
        await section.begin_operation(adapter="foreground_command", identity=operation)

    asyncio.run_coroutine_threadsafe(record(), bridge["loop"]).result()
    return (bridge, operation)


def spawn_command_process(argv, *, owned_verification=False, **kwargs):
    """Spawn inside the resource-owned OS tree when a command hold exists.

    Isolated Windows verification commands also own their whole foreground
    tree without a resource hold. A shell that exits after Start-Process
    must not leave an untracked GUI running.
    """
    bridge = _bridge.get()
    if bridge is None:
        if owned_verification:
            from .process_tree import spawn_owned

            async def record(_identity):
                # The private handle stays with this synchronous command.
                # Kill-on-close also covers a host shutdown.
                pass

            tree = asyncio.run(spawn_owned(argv, record=record, **kwargs))
            tree.process._aoitalk_verification_tree = tree
            return tree.process
        return subprocess.Popen(argv, **kwargs)
    bridge["attempted"] = True
    bridge["attempted_resources"].add(bridge["resource_id"])
    section = bridge["section"]
    tree = asyncio.run_coroutine_threadsafe(
        section.runtime.spawn_owned_process(
            section.request_id, bridge["resource_id"], argv, **kwargs
        ),
        bridge["loop"],
    ).result()

    def retain_until_empty():
        from .process_tree import observe_job

        while observe_job(tree.identity) is not True:
            time.sleep(0.2)
        tree.close()

    if owned_verification:
        tree.process._aoitalk_verification_tree = tree
    elif tree.identity.get("kind") != "linux-subreaper":
        threading.Thread(target=retain_until_empty, daemon=True).start()
    else:
        tree.close()
    tree.process._aoitalk_owned_resource_tree = True
    return tree.process


def mark_unowned_command_attempt():
    """Fence a backend whose process ownership is not yet integrated."""
    bridge = _bridge.get()
    if bridge is not None:
        bridge["attempted"] = True
        bridge["attempted_resources"].add(bridge["resource_id"])


def process_finished(tracking):
    if tracking is None:
        return
    bridge, operation = tracking
    section = bridge["section"]

    async def record():
        await section.finish_process_tracking()
        await section.finish_operation(
            adapter="foreground_command", identity=operation, confirmed=True
        )

    asyncio.run_coroutine_threadsafe(record(), bridge["loop"]).result()


def select_command_resource(plan):
    bridge = _bridge.get()
    if bridge is not None:
        bridge["resource_id"] = f"{plan[0]}:{plan[1]}"


async def command_progress():
    bridge = _bridge.get()
    if bridge is not None:
        await bridge["section"].progress()


def execute_command_sync(tool, arguments):
    """Run a synchronous callback on the captured resource loop, never block it."""
    from .boundary import _owner_loop
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    loop = _owner_loop.get()
    if running is not None:
        raise RuntimeError("synchronous command cannot block an event loop; use execute_async")
    if loop is not None:
        if not loop.is_running():
            raise RuntimeError("resource owner loop is not running")
        return asyncio.run_coroutine_threadsafe(tool.execute_async(**arguments), loop).result()
    return asyncio.run(tool.execute_async(**arguments))


async def plan_tool_command(self, normalized):
    if self.name == "execute_command":
        command, commands = normalized.get("command"), normalized.get("commands")
        if commands is None:
            if not isinstance(command, str) or not command.strip():
                raise ValueError("command must not be empty")
        elif command is not None:
            raise ValueError("command and commands cannot be specified together")
    # edition:personal begin personal-ai
    if getattr(self, "owner", None) == "muse_scoped_local":
        return None, None, False, None
    # edition:personal end personal-ai
    from src.services.agent_authority_guard import guard_agent_tool_call_async
    from src.services.turn_context import get_turn_context
    from src.tools.core import AgentAuthorityDeniedError
    device_commands = None
    plans = None
    session = self.name == "execute_command" and normalized.get("commands") is not None
    if session:
        commands = normalized["commands"]
        timeout = normalized.get("timeout")
        if (normalized.get("command") or normalized.get("run_in_background")
                or not isinstance(commands, list) or not 1 <= len(commands) <= 100
                or isinstance(timeout, bool) or not isinstance(timeout, int)
                or not 1 <= timeout <= 600):
            raise ValueError("device session requires commands and a timeout from 1 to 600 seconds")
        device_commands, plans = await resolve_device_commands(commands, turn=get_turn_context())
        authorized_commands = []
        # Authorize the exact resolved commands before acquiring any resource.
        for command in device_commands:
            arguments = {**normalized, "command": command, "commands": None}
            decision = await guard_agent_tool_call_async(
                self.name, arguments, tool_definition=self,
                config=get_turn_context().agent_execution_config,
            )
            if not decision.allowed:
                raise AgentAuthorityDeniedError(self.name, decision)
            arguments.update(dict(decision.resolved_arguments))
            if arguments.get("command") != command:
                raise ValueError("authority changed the resolved device command")
            authorized_commands.append(arguments)
        plan = plans[0]
    else:
        plan = (plan_command(normalized.get("command"), normalized.get("run_in_background", False))
                if self.name == "execute_command" else None)
        command = normalized.get("command", "")
        if self.name == "execute_command" and is_adb_device_command(command):
            resolved, plans = await resolve_device_commands([command], single=True, turn=get_turn_context())
            normalized["command"] = resolved[0]
            decision = await guard_agent_tool_call_async(
                self.name, normalized, tool_definition=self,
                config=get_turn_context().agent_execution_config,
            )
            if not decision.allowed:
                raise AgentAuthorityDeniedError(self.name, decision)
            resolved_arguments = dict(decision.resolved_arguments)
            if resolved_arguments.get("command", resolved[0]) != resolved[0]:
                raise ValueError("authority changed the resolved device command")
            normalized.update(resolved_arguments)
            plan = plans[0]

    return plan, plans, session, authorized_commands if session else None


async def run_device_session(normalized, authorized_commands, plans, invoke):
    """Keep all declared device holds until every dispatched command ends."""
    deadline = time.monotonic() + normalized["timeout"]
    results = []
    for arguments, target in zip(authorized_commands, plans):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"success": False, "timed_out": True, "results": results}
        normalized.update(arguments)
        normalized["timeout"] = max(1, int(remaining))
        select_command_resource(target)
        result = await invoke()
        results.append(result)
        await command_progress()
        if not isinstance(result, dict) or not result.get("success"):
            return {"success": False, "results": results}
    return {"success": True, "results": results}
