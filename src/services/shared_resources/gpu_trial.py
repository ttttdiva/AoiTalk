"""Bridge the trusted GPU trial state machine to the shared resource ledger."""

import asyncio
import hashlib
import json
import socket

from . import now

from sqlalchemy import select
from src.memory.models.shared_resources import Resource, ResourceRequest, ResourceEvent
from src.services.gpu_admission import Conflict


async def gpu_ledger_status(runtime):
    """Observe the same durable holds for drain and administrator status."""
    ledger = {state: {"sections": 0, "embedding": 0}
              for state in ("held", "confirming")}
    async with runtime._session() as session:
        gpu_ids = set((await session.scalars(select(Resource.id).where(Resource.kind == "gpu"))).all())
        rows = (await session.scalars(select(ResourceRequest).where(
            ResourceRequest.state.in_(("held", "confirming"))
        ))).all()
    for row in rows:
        targets = {need.get("resource_id") for need in row.needs} & gpu_ids
        if not targets or (row.metadata_json or {}).get("kind") == "gpu_trial":
            continue
        ledger[row.state]["sections"] += 1
        operations = (row.evidence or {}).get("operations") or {}
        if any(
            (entry := operations.get(rid) or {}).get("kind") == "gpu"
            and entry.get("adapter") == "embedding" for rid in targets
        ):
            ledger[row.state]["embedding"] += 1
    return {
        "jobs": sum(counts["sections"] for counts in ledger.values()),
        "requests": sum(counts["embedding"] for counts in ledger.values()),
        "ledger": ledger,
    }


async def active_gpu_sections(runtime):
    """Count actual GPU holds and confirmations, excluding the trial reservation itself."""
    return (await gpu_ledger_status(runtime))["jobs"]


async def active_gpu_ipc(runtime):
    """Count active embedding GPU sections in the shared resource ledger."""
    return (await gpu_ledger_status(runtime))["requests"]


class GpuTrialGate:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = asyncio.Lock()
        self.pending = False
        self.active = None
        self.recovery_proof = None

    async def reserve(self, payload, driver):
        boot = driver.coordinator.boot_id
        identity = json.dumps(
            [boot, payload.owner, payload.operation_id],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        request_id = "gpu-trial:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        metadata = {
            "kind": "gpu_trial",
            "exclusive_gpu": True,
            "boot": boot,
            "host": socket.gethostname(),
            "operation_id": payload.operation_id,
            "ttl_seconds": payload.ttl_seconds,
        }
        service = self.runtime.service
        try:
            previous = await service.get(request_id)
        except KeyError:
            previous = None
        if previous is not None:
            if previous["metadata"] != metadata or previous["owner"] != payload.owner:
                raise Conflict("operation payload changed")
            needs = previous["needs"]
        else:
            indices = getattr(
                getattr(driver.backend, "capacity", None), "indices", None
            )
            async with self.runtime._session() as session:
                rows = (
                    await session.scalars(
                        select(Resource).where(Resource.kind == "gpu")
                    )
                ).all()
                available = {
                    r.id: r
                    for r in rows
                    if r.id.startswith("gpu:")
                    and r.id[4:].isdigit()
                    and r.snapshot_at
                    and r.snapshot
                    and not r.snapshot.get("offline", False)
                }
                ids = (
                    sorted({f"gpu:{index}" for index in indices})
                    if indices is not None
                    else sorted(available)
                )
                if not ids or any(rid not in available for rid in ids):
                    raise RuntimeError("gpu_resources_unavailable")
                needs = [
                    {"resource_id": rid, "slots": available[rid].slots} for rid in ids
                ]
        result = await service.acquire(
            request_id, payload.owner, needs, metadata=metadata
        )
        return result

    async def discard_unstarted(self, request):
        await self.runtime.service.release(
            request["id"],
            request["owner"],
            probe=lambda _: True,
            reason="trial_not_started",
        )

    def startup_recovered(self, driver):
        """Called only after the startup manifest and physical cleanup are proven."""
        self.recovery_proof = (driver.coordinator.boot_id, dict(driver.last_observation or {}))

    async def _recover_ledger(self, driver):
        proof = self.recovery_proof
        if not proof or self.pending or driver.settling:
            return
        status = driver.coordinator.status()
        if status["boot"] != proof[0] or status["phase"] != "OPEN" or status["spawns"]:
            return
        indices = getattr(getattr(driver.backend, "capacity", None), "indices", None)
        async with self.runtime._session() as session:
            await self.runtime.service._lock(session)
            resources = (await session.scalars(select(Resource).where(Resource.kind == "gpu"))).all()
            gpu_ids = {r.id for r in resources if r.id.startswith("gpu:") and r.id[4:].isdigit()}
            if indices is not None:
                gpu_ids &= {f"gpu:{index}" for index in indices}
            rows = (await session.scalars(select(ResourceRequest).where(
                ResourceRequest.state.in_(("waiting", "held", "confirming"))))).all()
            changed = False
            for row in rows:
                meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
                needs = row.needs if isinstance(row.needs, list) else []
                if (set(meta) not in ({"kind", "boot", "host", "operation_id", "ttl_seconds"}, {"kind", "boot", "host", "operation_id", "ttl_seconds", "exclusive_gpu"})
                        or meta.get("kind") != "gpu_trial" or not meta.get("boot")
                        or meta["boot"] == proof[0] or meta.get("host") != socket.gethostname()
                        or not needs or any(not isinstance(n, dict) or n.get("resource_id") not in gpu_ids for n in needs)
                        or row.evidence):
                    continue
                identity = json.dumps([meta["boot"], row.owner, meta.get("operation_id")], ensure_ascii=False, separators=(",", ":"))
                if row.id != "gpu-trial:" + hashlib.sha256(identity.encode("utf-8")).hexdigest():
                    continue
                events = (await session.scalars(select(ResourceEvent).where(ResourceEvent.request_id == row.id))).all()
                allowed = {"queued"} if row.state == "waiting" else {"queued", "granted", "confirming"}
                if not events or any(event.event not in allowed for event in events):
                    continue
                row.state = "cancelled" if row.state == "waiting" else "released"
                row.released_at = now()
                row.end_reason = "gpu_trial_startup_recovery"
                row.evidence = {"gpu_trial_recovery": {"boot": proof[0], "host": socket.gethostname(), "driver": proof[1]}}
                session.add(ResourceEvent(request_id=row.id, event="gpu_trial_recovered", data=row.evidence["gpu_trial_recovery"]))
                session.add(ResourceEvent(request_id=row.id, event=row.state, data={"reason": row.end_reason}))
                changed = True
            if changed:
                await session.flush()
                await self.runtime.service._schedule(session)
            await session.commit()
        self.recovery_proof = None

    async def post_step(self, driver):
        async with self.lock:
            await self._recover_ledger(driver)
        active = self.active
        if not active or self.pending or driver.settling:
            return
        state = driver.coordinator.status()
        if (
            state["boot"] != active["boot"]
            or state["phase"] != "OPEN"
            or state["spawns"]
        ):
            return

        def observed(_):
            status = driver.coordinator.status()
            return (
                not self.pending
                and not driver.settling
                and status["boot"] == active["boot"]
                and status["phase"] == "OPEN"
                and not status["spawns"]
            )

        async with self.runtime._session() as session:
            await self.runtime.service._lock(session)
            row = await session.get(ResourceRequest, active["id"])
            if (
                row is None
                or row.state not in ("held", "confirming")
                or not observed(None)
            ):
                return
            observation = {
                "boot": state["boot"],
                "phase": state["phase"],
                "spawns": state["spawns"],
                "driver": driver.last_observation,
            }
            row.evidence = {**(row.evidence or {}), "gpu_trial": observation}
            session.add(
                ResourceEvent(
                    request_id=row.id, event="gpu_trial_observed", data=observation
                )
            )
            await session.commit()
        result = await self.runtime.service.release(
            active["id"], active["owner"], probe=observed, reason="gpu_trial_finished"
        )
        if result["state"] == "released" and self.active is active:
            self.active = None
