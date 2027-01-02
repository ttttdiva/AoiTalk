"""Private correlation between a 41 resource section and broker tickets."""

import asyncio
import contextvars
from contextlib import contextmanager

from src.memory.models.shared_resources import ResourceRequest
from src.shared_local_runtime import acquisition_digest

_current = contextvars.ContextVar("local_llm_ticket_section", default=None)


class TicketLink:
    def __init__(self, section, identity, loop):
        self.section, self.identity, self.loop = section, identity, loop
        self.started = False
        self.confirmed = False

    def run(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result()

    async def record(self, epoch, digest):
        async with self.section.runtime._session() as db:
            await self.section.runtime.service._lock(db)
            row = await db.get(ResourceRequest, self.section.request_id)
            if row is None or row.owner != self.section.owner or row.state != "held":
                raise RuntimeError("resource section is no longer held")
            evidence = dict(row.evidence or {})
            if evidence.get("broker_acquisition"):
                raise RuntimeError("broker acquisition already recorded")
            evidence["broker_acquisition"] = {"epoch": epoch, "digest": digest}
            row.evidence = evidence
            await db.commit()
        self.started = True

    async def finish(self):
        await self.section.finish_operation(
            adapter="local_llm", identity=self.identity, confirmed=True
        )
        for section in getattr(self, "_owned_sections", ())[1:]:
            await section.finish_operation(adapter="local_llm", identity=self.identity, confirmed=True)
        self.confirmed = True
        scope = getattr(self, "_owned_scope", None)
        if scope is not None:
            self._owned_scope = None
            await scope.__aexit__(None, None, None)


@contextmanager
def bind_ticket_section(section, identity):
    link = TicketLink(section, identity, asyncio.get_running_loop())
    token = _current.set(link)
    try:
        yield link
    finally:
        _current.reset(token)


@contextmanager
def carry(link):
    """Let the acquisition in this block use a section that was opened, with a bounded wait, before it."""
    token = _current.set(link)
    try:
        yield link
    finally:
        _current.reset(token)


def current_ticket_section():
    return _current.get()


def absent(status, epoch, digest):
    if not isinstance(status, dict) or status.get("broker_id") != epoch:
        return False
    if any(
        not isinstance(status.get(key), list)
        for key in ("runtimes", "pending_acquisitions", "queued_acquisitions")
    ):
        return False
    rows = [*status["pending_acquisitions"], *status["queued_acquisitions"]]
    for runtime in status["runtimes"]:
        if not isinstance(runtime, dict) or not isinstance(
            runtime.get("holders"), list
        ):
            return False
        rows.extend(runtime["holders"])
    return all(isinstance(row, dict) and row.get("acq") != digest for row in rows)

# The server composition root installs its own ledger and event loop.  The
# broker remains independent of the application's database.
GENERATION = 'local-generation:'
_generation_runtime = None
_generation_loop = None


def configure_generation_runtime(runtime, loop):
    global _generation_runtime, _generation_loop
    _generation_runtime, _generation_loop = runtime, loop


async def end_left_over_generations(runtime):
    """Free what a server that is gone had asked for or held for its answers. Nobody waits for those any more, and the
    broker drops the leases of a dead process by itself. Without this a restart keeps the GPU from everyone for minutes."""
    from datetime import datetime
    from sqlalchemy import select
    from src.memory.models.shared_resources import ResourceEvent
    async with runtime._session() as db:
        await runtime.service._lock(db)
        rows = (await db.scalars(select(ResourceRequest).where(
            ResourceRequest.id.startswith(GENERATION), ResourceRequest.state.in_(["waiting", "held", "confirming"])))).all()
        for row in rows:
            row.state, row.released_at, row.end_reason = "released", datetime.utcnow(), "server_restarted"
            db.add(ResourceEvent(request_id=row.id, event="released", data={"reason": "server_restarted"}))
        await db.commit()


async def _generation_plan(runtime, profile_id):
    from sqlalchemy import select
    from src.memory.models.shared_resources import Resource
    async with runtime._session() as db:
        resources = (await db.scalars(select(Resource).where(Resource.kind == 'gpu'))).all()
        resources = sorted((r for r in resources if r.id.startswith('gpu:') and r.id[4:].isdigit()), key=lambda r: r.id)
        if not resources:
            raise RuntimeError('GPU resource catalog is unavailable')
        from .capacity import model_key
        from datetime import datetime
        matching = []
        for r in resources:
            fresh = r.snapshot_at and 0 <= (datetime.utcnow() - r.snapshot_at).total_seconds() <= runtime.service.snapshot_max_age
            for model in (r.snapshot or {}).get('resident_models', []):
                if fresh and model_key(model) and profile_id in (model.get('profile'), model.get('model')):
                    matching.append((r, model))
        # Matching observed allocations can span multiple physical devices.
        known = bool(matching) and len({(m.get('profile'), m.get('fingerprint') or m.get('instance_id'), m.get('broker_id')) for _, m in matching}) == 1
        chosen = [r for r, _ in matching] if known else resources
        needs = [{'resource_id': r.id, 'slots': 1 if known else r.slots} for r in chosen]
        baselines = {r.id: (r.snapshot or {}).get('free_vram_mb', 0) for r in chosen}
    return needs, baselines, known, matching


async def _open_generation_section(runtime, profile_id, owner, owner_metadata):
    import uuid
    from .boundary import ResourceSection

    needs, baselines, known, _ = await _generation_plan(runtime, profile_id)
    request_id = GENERATION + uuid.uuid4().hex
    metadata = {**owner_metadata, 'operation_id': request_id,
                'vram_demand_known': known}
    if not known:
        metadata['exclusive_gpu'] = True
    scope = runtime.section(request_id, owner, needs, metadata=metadata)
    await scope.__aenter__()
    sections = [ResourceSection(runtime, request_id, owner, n['resource_id']) for n in needs]
    identity = {'epoch': 'local-generation', 'generation': request_id,
                'vram_baseline': baselines[sections[0].resource_id] or 0}
    try:
        for section in sections:
            await section.begin_operation(adapter='local_llm', identity=identity)
    except BaseException:
        await scope.__aexit__(None, None, None)
        raise
    link = TicketLink(sections[0], identity, asyncio.get_running_loop())
    link._owned_scope = scope
    link._owned_sections = sections
    return link


def generation_ticket_section(profile_id, snapshot_id):
    if _generation_runtime is None or _generation_loop is None:
        return None
    from src.shared_local_runtime import registry
    config, _ = registry.read(profile_id, snapshot_id)
    from src.llm.openai_compatible_local_profiles import managed_local_runtime_for_model
    runtime_kind = managed_local_runtime_for_model(config, profile_id)
    if runtime_kind is None:
        return None
    layers = config.get('openai_compatible_local.llama_cpp.gpu_layers')
    if runtime_kind == 'llama_cpp' and layers is not None and str(layers).strip().lower() in ('0', 'none', 'cpu'):
        return None
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is _generation_loop:
        raise RuntimeError("generation ticket bridge must run outside the owner event loop")
    from src.services.turn_context import get_turn_context
    turn = get_turn_context()
    owner = 'user:' + turn.user_id if turn.user_id else 'server:local-generation'
    metadata = {key: str(value) for key in ('user_id', 'agent_id', 'task_id', 'job_id', 'step_id', 'attempt_id')
                if (value := getattr(turn, key, None)) is not None}
    return asyncio.run_coroutine_threadsafe(
        _open_generation_section(_generation_runtime, profile_id, owner, metadata), _generation_loop
    ).result()
