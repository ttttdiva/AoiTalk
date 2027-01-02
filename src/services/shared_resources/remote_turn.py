"""One ledger hold for a Pickle, Cue or Duet conversation, including tool rounds."""

import asyncio
import hashlib
import time
from contextlib import asynccontextmanager

from src.jobs.types import FailureClass
from src.memory.models.shared_resources import ResourceRequest
from src.services.remote_agent_channel import RemoteAgentError

from . import boundary
from .targets import conversation_target, held_target


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class RemoteTurn:
    def __init__(self, section, adapter, identity, pending):
        self.section = section
        self.adapter = adapter
        self.identity = identity
        self.pending = pending

    async def sending(self, marker):
        """Fence a new POST and persist its correlation before any side effect."""
        section = self.section
        async with section.runtime._session() as db:
            await section.runtime.service._lock(db)
            row = await db.get(ResourceRequest, section.request_id)
            evidence = dict(row.evidence or {})
            operations = dict(evidence["operations"])
            entry = operations[section.resource_id]
            if (row.state != "held" or row.owner != section.owner or entry["finished"]
                    or entry["identity"] != self.identity or entry["adapter"] != self.adapter):
                raise RemoteAgentError(FailureClass.UNAVAILABLE, "Remote conversation grant ended")
            operations[section.resource_id] = {**entry, "marker": marker}
            row.evidence = {**evidence, "operations": operations}
            await db.commit()
        self.pending = True


@asynccontextmanager
async def _resume(request_id, config, adapter, target, state):
    values, runtime = boundary._context.get()
    owner = "user:" + values["owner_user_id"]
    if request_id in boundary._inflight:
        raise RemoteAgentError(FailureClass.UNAVAILABLE, "Remote conversation already executing")
    boundary._inflight[request_id] = asyncio.current_task()
    try:
        row = await runtime.service.get(request_id)
        rid = held_target(row["needs"], adapter, config)
        entry = (row["evidence"] or {}).get("operations", {}).get(rid, {})
        if (row["owner"] != owner or row["state"] not in {"held", "confirming"}
                or entry.get("adapter") != adapter or entry.get("finished")
                or entry.get("marker") != state["marker"]
                or (entry.get("identity") or {}).get("target") != _digest(target)
                or any(row["metadata"].get(k) != values.get(k)
                       for k in ("owner_user_id", "job_id", "step_id", "plan_generation"))):
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Remote conversation hold does not match")
        section = boundary.ResourceSection(runtime, request_id, owner, rid)
        try:
            yield RemoteTurn(section, adapter, entry["identity"], True)
        finally:
            await asyncio.shield(runtime.release(request_id, owner))
    finally:
        boundary._inflight.pop(request_id, None)


@asynccontextmanager
async def remote_turn(adapter, config, target, state):
    rid = conversation_target(adapter)
    if state.get("vm_request_id"):
        manager = _resume(state["vm_request_id"], config, adapter, target, state)
    else:
        manager = boundary.resource_section(rid, operation_id=adapter + "_turn", vm_channel=_digest(target))
    async with manager as held:
        if isinstance(held, RemoteTurn):
            turn = held
        else:
            identity = {"execution": state["marker"], "target": _digest(target), "new": state["phase"] == "new"}
            await held.begin_operation(adapter=adapter, identity=identity)
            state["vm_request_id"] = held.request_id
            turn = RemoteTurn(held, adapter, identity, state["phase"] != "new")
            if turn.pending:
                await turn.sending(state["marker"])
        try:
            yield turn
        finally:
            # A timeout, disconnected transport or cancellation request alone
            # cannot attest to completion. Reconcile using the exact turn.
            if not turn.pending:
                await turn.section.finish_operation(adapter=adapter, identity=turn.identity, confirmed=True)


async def resolve_remote_turn(runtime, entry, need):
    """Read-only recovery after a worker timeout, with no resend or stop."""
    if need["_request_id"] in boundary._inflight:
        return False
    adapter = entry["adapter"]
    marker = entry.get("marker")
    if not held_target([need], adapter, runtime.config):
        return False
    if not marker:
        # A new turn must commit its marker while held before it can send.
        # Once confirming, the transaction in sending() fences any later POST.
        return entry["identity"].get("new") is True
    expected = entry["identity"]["target"]
    # edition:personal begin personal-ai
    if adapter == "claude_duet":
        from src.services import claude_duet_transport as duet
        from src.services.claude_duet_browser_transport import BrowserDuetChannel

        config = runtime.config
        target = duet.target(config)
        row = await runtime.service.get(need["_request_id"])
        if (not target or _digest(target) != expected
                or not duet.owner_allowed(config, row["metadata"].get("owner_user_id"))):
            return False
        channel = BrowserDuetChannel(target, observation_owner=duet.owner(config), config=config)
        async with channel.session(time.monotonic() + 0.5):
            return bool(await channel.receive(marker))
    # edition:personal end personal-ai
    if adapter == "pickle":
        # edition:personal begin personal-ai
        from src.services.pickle_transport import PickleTransport, pickle_target
        # edition:personal end personal-ai

        target = pickle_target(runtime.config)
        if not target or _digest(target) != expected:
            return False
        match = await asyncio.to_thread(PickleTransport(target)._find, marker)
        return bool(match and str(match[1][2]).strip().lower() in {
            "done", "failed", "quota_exhausted", "cancelled",
        })
    # edition:personal begin personal-ai
    from src.services.cue_transport import CueTransport, cue_key, cue_task, turn_result
    # edition:personal end personal-ai

    target = cue_task(runtime.config)
    key = cue_key(runtime.config)
    if not key or not target or _digest(target) != expected:
        return False
    events = await CueTransport(key).messages(target, marker=marker)
    status, _ = turn_result(events, marker)
    if status in {"done", "error"}:
        return True
    if status != "pending":
        return False
    # A correlated task.stop can be acknowledged with no final answer.
    for event in events:
        if event.get("type") == "user_message":
            return False
        if event.get("type") == "status_update":
            if (event.get("status_update") or {}).get("agent_status") != "stopped":
                return False
            break
    else:
        return False
    latest = next((e for e in events if e.get("type") == "user_message"), {})
    return marker in str((latest.get("user_message") or {}).get("content", ""))
