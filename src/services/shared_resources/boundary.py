"""Internal execution boundary for the shared resource ledger.

Only a section in the same asyncio task may reuse an active section.  An
operation identifier identifies one execution, including retries while queued.
"""

import asyncio
import contextvars
import hashlib
import json
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

from .capacity import model_key, number
from .runtime import SharedResourceRuntime

_context = contextvars.ContextVar("resource_boundary_context", default=None)
_owner_loop = contextvars.ContextVar("resource_owner_loop", default=None)
_active = contextvars.ContextVar("resource_boundary_active", default=())
_inflight = {}


def section_ids(values, operation_id, resource_id, needs):
    logical = (
        {k: values.get(k) for k in ("job_id", "step_id", "plan_generation")}
        if "job_id" in values
        else {k: v for k, v in values.items() if k != "attempt_id"}
    )
    key = json.dumps(
        [logical, str(operation_id), resource_id, sorted(needs, key=lambda n: n["resource_id"])],
        sort_keys=True, separators=(",", ":"),
    )
    logical_id = hashlib.sha256(key.encode()).hexdigest()
    execution_key = json.dumps([logical_id, values.get("attempt_id")], separators=(",", ":"))
    return logical_id, "internal:" + hashlib.sha256(execution_key.encode()).hexdigest()


@dataclass(frozen=True)
class ResourceSection:
    runtime: SharedResourceRuntime
    request_id: str
    owner: str
    resource_id: str

    async def begin_operation(self, *, adapter, identity):
        from .evidence import begin_operation
        return await begin_operation(self, adapter=adapter, identity=identity)

    async def finish_operation(self, *, adapter, identity, confirmed, guard=None):
        from .evidence import finish_operation
        return await finish_operation(self, adapter=adapter, identity=identity, confirmed=confirmed, guard=guard)

    async def progress(self):
        return await self.runtime.service.heartbeat(
            self.request_id, self.owner, progress=True
        )

    async def record_process(self, pid, create_time):
        await self.runtime.record_process(
            self.request_id, self.resource_id, pid, create_time
        )

    async def finish_process_tracking(self):
        await self.runtime.finish_process_tracking(self.request_id, self.resource_id)


@contextmanager
def bind_resource_context(
    *,
    owner_user_id,
    session_factory=None,
    agent_id=None,
    subagent=False,
    job_id=None,
    step_id=None,
    attempt_id=None,
    runtime=None,
    plan_generation=0,
):
    if not owner_user_id:
        raise ValueError("owner_user_id is required")
    if runtime is None:
        if session_factory is None:
            from src.memory.database import get_database_manager

            session_factory = get_database_manager().get_session
        runtime = SharedResourceRuntime(session_factory)
    values = dict(
        owner_user_id=str(owner_user_id),
        agent_id=agent_id,
        job_id=job_id,
        step_id=step_id,
        attempt_id=attempt_id,
        plan_generation=plan_generation if job_id is not None else None,
    )
    values = {k: str(v) for k, v in values.items() if v is not None}
    if subagent:
        values["subagent"] = True
    token = _context.set((values, runtime))
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = _owner_loop.get()
    loop_token = _owner_loop.set(loop)
    try:
        yield
    finally:
        _owner_loop.reset(loop_token)
        _context.reset(token)


def _job_resource_context(attempt):
    """Capture only the boundary of this attempt."""
    context = _context.get()
    if context is None:
        return None
    values, runtime = context
    if any(values.get(key) != str(getattr(attempt, key)) for key in
           ("owner_user_id", "job_id", "step_id", "attempt_id")):
        return None
    return (dict(values), runtime, _owner_loop.get())


def _isolated_job_context(attempt):
    isolated = contextvars.Context()
    captured = _job_resource_context(attempt)
    if captured is not None:
        values, runtime, loop = captured
        isolated.run(_context.set, (values, runtime))
        isolated.run(_owner_loop.set, loop)
    return isolated


@asynccontextmanager
async def resource_section(
    kind, physical_id=None, *, operation_id, needs=None, session=False,
    ttl_seconds=300, max_hold_seconds=None, exclusive_gpu=False, vram_demand_known=True,
    release_guard=None, vm_channel=None,
    # edition:personal begin personal-ai
    legacy_muse_target=None,
    # edition:personal end personal-ai
):
    context = _context.get()
    if context is None:
        raise RuntimeError("resource context is required")
    values, runtime = context
    if not kind or not operation_id:
        raise ValueError("kind and operation_id are required")
    if max_hold_seconds is not None and (not number(max_hold_seconds) or max_hold_seconds <= 0):
        raise ValueError("invalid max_hold_seconds")
    resource_id = f"{kind}:{physical_id}" if physical_id is not None else kind
    task = asyncio.current_task()
    needs = needs if needs is not None else [{"resource_id": resource_id, "slots": 1}]
    for (active_task, active_id, active_operation, active_needs,
         active_values, active_session, section) in reversed(_active.get()):
        if active_task is not task:
            continue
        held = {need["resource_id"]: need for need in active_needs}
        requested = {need["resource_id"]: need for need in needs}
        subset = bool(needs) and len(requested) == len(needs) and all(
            set(need) <= {"resource_id", "slots", "vram_mb", "resident_model"}
            and all(number(need.get(key, 0)) for key in ("slots", "vram_mb"))
            and (need.get("slots", 0) or need.get("vram_mb", 0) or need.get("resident_model"))
            and ("resident_model" not in need or model_key(need["resident_model"]))
            for need in needs
        ) and all(
            rid in held
            and all(need.get(key, 0) <= held[rid].get(key, 0)
                    for key in ("slots", "vram_mb"))
            and ("resident_model" not in need or (
                model_key(need["resident_model"]) == model_key(held[rid].get("resident_model"))
                and need["resident_model"]["mb"] <= held[rid]["resident_model"]["mb"]
            ))
            for rid, need in requested.items()
        )
        same_context = active_values == values and section.runtime is runtime
        if (same_context and active_id == resource_id
                and ((active_session and subset)
                     or (active_operation == str(operation_id) and active_needs == needs))):
            yield section
            return
        if held.keys() & requested.keys() and not subset:
            raise RuntimeError(
                "nested resource request extends an active hold; acquire all resources together first"
            )
    metadata = {
        **values,
        "user_id": values["owner_user_id"],
        "operation_id": str(operation_id),
        "span": "session" if session else "step",
        **({"max_hold_seconds": max_hold_seconds} if max_hold_seconds is not None else {}),
    }
    if exclusive_gpu:
        metadata["exclusive_gpu"] = True
    # edition:personal begin personal-ai
    if legacy_muse_target:
        metadata["legacy_muse_target"] = legacy_muse_target
    # edition:personal end personal-ai
    if vm_channel is not None:
        metadata["vm_channel"] = vm_channel
    if not vram_demand_known:
        metadata["vram_demand_known"] = False
    metadata["logical_id"], request_id = section_ids(values, operation_id, resource_id, needs)
    owner = "user:" + values["owner_user_id"]
    job = "job_id" in values
    # A copied context does not grant another task access to an existing hold.
    if request_id in _inflight or _inflight.setdefault(request_id, task) is not task:
        raise RuntimeError("resource operation is already executing")
    try:
        async with runtime.section(
            request_id,
            owner,
            needs,
            metadata=metadata,
            ttl_seconds=None if job else ttl_seconds,
            **({"release_guard": release_guard} if release_guard is not None else {}),
        ):
            section = ResourceSection(runtime, request_id, owner, resource_id)
            token = _active.set((*_active.get(), (task, resource_id, str(operation_id), needs, values, session, section)))
            try:
                yield section
            finally:
                _active.reset(token)
    finally:
        _inflight.pop(request_id, None)
