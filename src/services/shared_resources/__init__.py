"""Shared resource ledger. Probes run outside database transactions."""

import inspect
from datetime import datetime, timedelta
from sqlalchemy import select, text
from src.memory.models.shared_resources import Resource, ResourceRequest, ResourceEvent
from .capacity import number, model_key, amounts, evaluate, availability, limit, subagent_limit


def registration_details(resource, details):
    """Discovery owns the specification, only management can lift a pause."""
    result = dict(details or {})
    result.pop("paused", None)
    if (resource.details or {}).get("paused") is True:
        result["paused"] = True
    return result


def can_confirm_external(row):
    """Only unobserved external leases can lack any machine completion proof."""
    return (
        row.state == "confirming"
        and row.id.startswith("ext:")
        and row.owner.startswith("user:")
        and row.evidence in (None, {})
        and isinstance(row.metadata_json, dict)
        and not set(row.metadata_json) - {"span", "max_hold_seconds", "client_label", "task_label"}
    )


async def ordered_requests(session):
    """Use one ordering for admission and both views, leaving request identity intact."""
    rows = (await session.scalars(
        select(ResourceRequest)
        .where(ResourceRequest.state.in_(("waiting", "held", "confirming")))
        .order_by(ResourceRequest.requested_at, ResourceRequest.id)
    )).all()
    priorities = {}
    if any(row.state == "waiting" for row in rows):
        changes = await session.execute(
            select(ResourceEvent.request_id, ResourceEvent.data)
            .where(ResourceEvent.event == "priority",
                   ResourceEvent.request_id.in_([row.id for row in rows]))
            .order_by(ResourceEvent.id)
        )
        priorities = {rid: data["priority"] for rid, data in changes}
        rows.sort(key=lambda row: -priorities.get(row.id, 0))
    return rows, priorities


def resource_is_exclusive_gpu(request, resource):
    return resource.kind == "gpu" and (request.metadata_json or {}).get("exclusive_gpu") is True


MAX_HOLD_SECONDS = 24 * 60 * 60
MAX_IDLE_SECONDS = 60 * 60
DEFAULT_CONFIRMING_TIMEOUT_SECONDS = 900
# 利用者の依頼以外(内部の保守)として会話の枠を登録できる request id の接頭辞。
_MAINTENANCE_REQUEST_PREFIXES: tuple[str, ...] = ("internal:",)
# edition:personal begin personal-ai
_MAINTENANCE_REQUEST_PREFIXES += ("muse-maintenance:",)
# edition:personal end personal-ai


DEFAULT_POLICIES = {
    "device": (1800, 300, 5), "cpu": (21600, 3600, 5),
    "gpu": (7200, 1200, 10), "vm": (3600, 900, 15), "conversation": (3600, 900, 15),
}


def effective_policy(needs, resources, metadata=None):
    metadata = metadata or {}
    limits, idle, probes = [], [], {}
    for need in needs:
        resource = resources.get(need["resource_id"])
        kind = resource.kind if resource else ""
        hold, inactivity, probe = DEFAULT_POLICIES.get(kind, (MAX_HOLD_SECONDS, MAX_IDLE_SECONDS, 5))
        limits.append(hold)
        idle.append(inactivity)
        probes[need["resource_id"]] = probe
    for key in ("max_hold_seconds", "timeout_seconds"):
        value = metadata.get(key)
        if number(value) and value > 0:
            limits.append(value)
    return {"max_hold_seconds": min(limits, default=MAX_HOLD_SECONDS),
            "idle_seconds": min(idle, default=MAX_IDLE_SECONDS),
            "confirming_timeout_seconds": DEFAULT_CONFIRMING_TIMEOUT_SECONDS,
            "heartbeat_seconds": 120, "probe_timeout_seconds": probes}


def expiration_reason(row, policy, current):
    if row.expires_at and row.expires_at <= current:
        return "expired"
    if row.acquired_at and row.acquired_at + timedelta(seconds=policy["max_hold_seconds"]) <= current:
        return "hard_limit"
    progress = row.progress_at or row.acquired_at
    if progress and progress + timedelta(seconds=policy["idle_seconds"]) <= current:
        return "stale"
    if row.heartbeat_at and row.heartbeat_at + timedelta(seconds=policy["heartbeat_seconds"]) < current:
        return "stale"
    return None


def confirming_reclaim_reason(row, policy, current, *, confirming_timeout_seconds=None):
    if row.expires_at is not None and row.expires_at <= current:
        return "confirming_expired"
    timeout = confirming_timeout_seconds
    if not (number(timeout) and timeout > 0):
        timeout = (policy or {}).get("confirming_timeout_seconds", DEFAULT_CONFIRMING_TIMEOUT_SECONDS)
    if not (number(timeout) and timeout > 0):
        timeout = DEFAULT_CONFIRMING_TIMEOUT_SECONDS
    last_seen = row.heartbeat_at or row.acquired_at or row.requested_at
    if last_seen is not None and last_seen + timedelta(seconds=timeout) <= current:
        return "confirming_timeout"
    return None


def now():
    return datetime.utcnow()


def _request_expiration(request_id, metadata, ttl, current):
    expires = current + timedelta(seconds=ttl) if ttl else None
    return expires


class SharedResourceService:
    def __init__(self, session_factory, *, snapshot_max_age=60, config=None):
        self.factory = session_factory
        self.config = config
        self.snapshot_max_age = snapshot_max_age

    async def _lock(self, session):
        dialect = session.bind.dialect.name
        if dialect == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(716403810)"))
        elif dialect == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))
        else:
            raise RuntimeError("unsupported database for resource locking")

    async def register(
        self, resource_id, *, kind, name, mode, slots, vram_mb=0, details=None
    ):
        if (
            mode not in ("exclusive", "capacity")
            or not number(slots)
            or slots <= 0
            or not number(vram_mb)
            or (mode == "exclusive" and slots != 1)
        ):
            raise ValueError("invalid resource capacity")
        async with self.factory() as s:
            await self._lock(s)
            r = await s.get(Resource, resource_id)
            if r is None:
                r = Resource(id=resource_id)
                s.add(r)
            r.kind, r.name, r.mode, r.slots, r.vram_mb, r.details = (
                kind,
                name,
                mode,
                slots,
                vram_mb,
                registration_details(r, details),
            )
            await s.commit()

    async def snapshot(self, resource_id, values):
        if not isinstance(values, dict):
            raise ValueError("invalid snapshot")
        async with self.factory() as s:
            await self._lock(s)
            r = await s.get(Resource, resource_id)
            if r is None:
                raise KeyError(resource_id)
            r.snapshot, r.snapshot_at = values, now()
            await self._schedule(s)
            await s.commit()

    async def acquire(
        self,
        request_id,
        owner,
        needs,
        *,
        metadata=None,
        ttl_seconds=None,
        _vm_maintenance=False,
    ):
        if (
            not request_id
            or not owner
            or not isinstance(needs, list)
            or not needs
            or (
                ttl_seconds is not None
                and (not number(ttl_seconds) or ttl_seconds <= 0)
            )
        ):
            raise ValueError("invalid request")
        if any(
            not isinstance(n, dict)
            or not isinstance(n.get("resource_id"), str)
            or not n["resource_id"]
            or set(n)
            - (
                {"resource_id", "slots", "vram_mb", "resident_model", "vm_maintenance"}
                if _vm_maintenance
                else {"resource_id", "slots", "vram_mb", "resident_model"}
            )
            or ("vm_maintenance" in n and n["vm_maintenance"] is not True)
            or any(not number(n.get(d, 0)) for d in ("slots", "vram_mb"))
            or ("resident_model" in n and not model_key(n["resident_model"]))
            or not (n.get("slots", 0) or n.get("vram_mb", 0) or n.get("resident_model"))
            for n in needs
        ):
            raise ValueError("invalid needs")
        ids = [n["resource_id"] for n in needs]
        if len(set(ids)) != len(ids):
            raise ValueError("invalid needs")
        async with self.factory() as s:
            await self._lock(s)
            request = await s.get(ResourceRequest, request_id)
            if request:
                event = await s.scalar(
                    select(ResourceEvent)
                    .where(
                        ResourceEvent.request_id == request_id,
                        ResourceEvent.event == "queued",
                    )
                    .order_by(ResourceEvent.id)
                )
                original_ttl = (event.data or {}).get("ttl_seconds") if event else None
                if (
                    request.owner != owner
                    or request.needs != needs
                    or request.metadata_json != (metadata or {})
                    or original_ttl != ttl_seconds
                ):
                    raise ValueError("request id already used")
            else:
                for rid in ids:
                    resource = await s.get(Resource, rid)
                    if resource is not None and resource.kind == 'workspace' and not request_id.startswith('internal:'):
                        raise KeyError(rid)
                    if rid.startswith("conversation:"):
                        if not request_id.startswith(_MAINTENANCE_REQUEST_PREFIXES):
                            raise KeyError(rid)
                        if resource is None:
                            # Registered atomically with the first turn. The one
                            # writer is auth maintenance, readers have zero cost.
                            resource = Resource(id=rid, kind="conversation", name="Conversation",
                                                mode="capacity", slots=1, vram_mb=0)
                            s.add(resource)
                    if resource is None:
                        raise KeyError(rid)
                    need = next(n for n in needs if n["resource_id"] == rid)
                    model = need.get("resident_model")
                    subagent = subagent_limit(resource) and (metadata or {}).get("subagent") is True
                    if (
                        need.get("slots", 0) > (subagent_limit(resource) if subagent else resource.slots)
                        or ((resource.mode == "exclusive" or resource.kind in ("browser", "ram", "device", "desktop", "vm"))
                            and need.get("slots", 0) % 1 != 0)
                        or need.get("vram_mb", 0) + (model["mb"] if model else 0)
                        > resource.vram_mb
                        or (model and resource.kind != "gpu")
                        or (need.get("vram_mb", 0) and resource.kind != "gpu")
                        or (not need.get("slots", 0) and resource.kind != "gpu")
                        or (need.get("vm_maintenance") and resource.kind not in ("vm", "conversation"))
                    ):
                        raise ValueError("need exceeds capacity")
                request = ResourceRequest(
                    id=request_id,
                    owner=owner,
                    needs=needs,
                    metadata_json=metadata or {},
                    state="waiting",
                    requested_at=now(),
                    heartbeat_at=now(),
                    expires_at=_request_expiration(request_id, metadata, ttl_seconds, now()),
                )
                s.add(request)
                s.add(
                    ResourceEvent(
                        request_id=request_id,
                        event="queued",
                        data={"ttl_seconds": ttl_seconds},
                    )
                )
                await s.flush()
            if request.state == "held":
                reason = expiration_reason(request, await self.policy_for(s, request), now())
                if reason:
                    request.state, request.end_reason = "confirming", reason
                    s.add(ResourceEvent(request_id=request.id, event="confirming", data={"reason": reason}))
            await self._schedule(s)
            result = self._view(request)
            await s.commit()
            return result

    async def _schedule(self, s):
        resources = {r.id: r for r in (await s.scalars(select(Resource))).all()}
        requests, _ = await ordered_requests(s)
        rank = {row.id: index for index, row in enumerate(requests)}
        active = [r for r in requests if r.state in ("held", "confirming")]
        reservations = {}
        current = now()
        duet_ready = None
        for req in (r for r in requests if r.state == "waiting"):
            # The managed worker has one slot. An unresolved previous exit
            # cannot be repaired by enqueueing the same operation again.
            # Withdraw only this unstarted waiter, never the older hold.
            if (req.needs == [{"resource_id": "browser:local", "slots": 1}]
                    and resources["browser:local"].slots == 1
                    and (req.metadata_json or {}).get("span") == "session"
                    and str(req.metadata_json.get("operation_id")).startswith("managed_chromium:")
                    and any(
                        other.state == "confirming"
                        and any(n["resource_id"] == "browser:local" for n in other.needs)
                        for other in active
                    )):
                req.state, req.released_at, req.end_reason = "cancelled", current, "browser_lease_confirming"
                s.add(ResourceEvent(request_id=req.id, event="cancelled", data={"reason": req.end_reason}))
                continue
            if req.expires_at is not None and req.expires_at <= current:
                req.state, req.released_at, req.end_reason = (
                    "cancelled",
                    current,
                    "expired",
                )
                s.add(
                    ResourceEvent(
                        request_id=req.id, event="cancelled", data={"reason": "expired"}
                    )
                )
                continue
            # A release may run before the next discovery tick. Re-read the
            # existing passive browser observation once per scheduling pass,
            # never launch a browser or touch in-flight work for this check.
            for need in req.needs:
                resource = resources[need["resource_id"]]
                # edition:personal begin personal-ai
                if resource.kind in ("vm", "conversation") and (
                    (resource.details or {}).get("public_kind") == "claude_duet_vm"
                    or (req.metadata_json or {}).get("operation_id") == "claude_duet_turn"
                ):
                    if duet_ready is None:
                        from src.services.claude_duet_transport import ready

                        duet_ready = ready(self.config)
                    if (resource.snapshot or {}).get("duet_ready") != duet_ready:
                        resource.snapshot = {**(resource.snapshot or {}), "duet_ready": duet_ready}
                # edition:personal end personal-ai
            decision = evaluate(
                req, active, resources, reservations, current, self.snapshot_max_age
            )
            if not decision["fits"]:
                # A busy channel cannot use a second slot until its current
                # turn ends. Do not let every waiter for the same chat reserve
                # another slot and prevent unrelated conversations from running.
                if len(req.needs) == 1 and decision["reason"] == "channel_busy":
                    continue
                for rid, detail in decision["resources"].items():
                    if rid not in reservations:
                        reservations[rid] = dict.fromkeys(detail["required"], 0)
                        for held in active:
                            if rank[held.id] > rank[req.id]:
                                for need in held.needs:
                                    if need["resource_id"] == rid:
                                        for dim, amount in amounts(
                                            need, resources[rid], held
                                        ).items():
                                            key = "backfill_" + dim
                                            reservations[rid][key] = (
                                                reservations[rid].get(key, 0) + amount
                                            )
                    reserved = reservations[rid]
                    if resource_is_exclusive_gpu(req, resources[rid]):
                        reserved["exclusive_gpu"] = True
                    resource = resources[rid]
                    older = [
                        h
                        for h in active
                        if rank[h.id] < rank[req.id]
                    ]
                    free, unavailable = availability(
                        resource,
                        older,
                        current,
                        self.snapshot_max_age,
                        vm_maintenance=next(
                            n for n in req.needs if n["resource_id"] == rid
                        ).get("vm_maintenance")
                        is True,
                    )
                    holders = [
                        h
                        for h in older
                        if any(n["resource_id"] == rid for n in h.needs)
                    ]
                    for dim, amount in detail["required"].items():
                        if not amount:
                            continue
                        # Only an indivisible, unmeasured single-resource hold has
                        # a provable next release. Measurements and combinations
                        # of holds may change independently of actual releases.
                        future_free = free[dim]
                        if (
                            not unavailable
                            and len(req.needs) == 1
                            and len(holders) == 1
                            and resource.kind not in ("cpu", "gpu", "ram")
                        ):
                            held_need = next(
                                n for n in holders[0].needs if n["resource_id"] == rid
                            )
                            future_free = min(
                                limit(resource, dim),
                                future_free + amounts(held_need, resource, holders[0])[dim],
                            )
                        slack = max(0, future_free - amount)
                        reserved[dim] += max(0, limit(resource, dim) - slack)
                continue
            queued = await s.scalar(
                select(ResourceEvent)
                .where(
                    ResourceEvent.request_id == req.id, ResourceEvent.event == "queued"
                )
                .order_by(ResourceEvent.id)
            )
            ttl = (queued.data or {}).get("ttl_seconds") if queued else None
            req.expires_at = _request_expiration(req.id, req.metadata_json, ttl, current)
            req.state, req.acquired_at, req.heartbeat_at = "held", current, current
            req.progress_at = current
            policy = effective_policy(req.needs, resources, req.metadata_json)
            s.add(ResourceEvent(request_id=req.id, event="granted", data={"policy": policy}))
            active.append(req)
            for rid, detail in decision["resources"].items():
                if rid in reservations:
                    for dim, amount in detail["required"].items():
                        key = "backfill_" + dim
                        reservations[rid][key] = reservations[rid].get(key, 0) + amount

    def _fits(self, req, active, resources):
        return evaluate(req, active, resources, {}, now(), self.snapshot_max_age)[
            "fits"
        ]

    @staticmethod
    def _view(r):
        return {
            "id": r.id,
            "owner": r.owner,
            "needs": r.needs,
            "state": r.state,
            "requested_at": r.requested_at,
            "acquired_at": r.acquired_at,
            "heartbeat_at": r.heartbeat_at,
            "expires_at": r.expires_at,
            "released_at": r.released_at,
            "metadata": r.metadata_json,
            "evidence": r.evidence,
            "end_reason": r.end_reason,
        }

    async def get(self, request_id):
        async with self.factory() as s:
            r = await s.get(ResourceRequest, request_id)
            if not r:
                raise KeyError(request_id)
            return self._view(r)

    async def release(self, request_id, owner, *, probe, reason="released", guard=None):
        async with self.factory() as s:
            await self._lock(s)
            r = await s.get(ResourceRequest, request_id)
            if not r:
                raise KeyError(request_id)
            if r.owner != owner:
                raise PermissionError("owner mismatch")
            if r.state in ("released", "cancelled") or (guard is not None and not await guard(s, r)):
                result = self._view(r)
                await s.commit()
                return result
            if r.state == "waiting":
                r.state, r.released_at, r.end_reason = "cancelled", now(), reason
                s.add(ResourceEvent(request_id=r.id, event="cancelled"))
                await self._schedule(s)
                result = self._view(r)
                await s.commit()
                return result
            if r.state != "confirming" or (guard is None and reason == "withdrawn" != r.end_reason):
                r.state, r.end_reason = "confirming", reason
                s.add(
                    ResourceEvent(
                        request_id=r.id, event="confirming", data={"reason": reason}
                    )
                )
            data = self._view(r)
            await s.commit()
        try:
            confirmed = probe(data)
            if inspect.isawaitable(confirmed):
                confirmed = await confirmed
        except Exception:
            confirmed = False
        async with self.factory() as s:
            await self._lock(s)
            r = await s.get(ResourceRequest, request_id)
            if r.state == "confirming" and confirmed is True and (guard is None or await guard(s, r)):
                r.state, r.released_at = "released", now()
                r.evidence = {**(r.evidence or {}), "confirmed": True}
                s.add(
                    ResourceEvent(
                        request_id=r.id, event="released", data={"reason": r.end_reason}
                    )
                )
                await self._schedule(s)
            result = self._view(r)
            await s.commit()
            return result

    async def policy_for(self, session, row):
        event = await session.scalar(select(ResourceEvent).where(
            ResourceEvent.request_id == row.id, ResourceEvent.event == "granted"
        ).order_by(ResourceEvent.id))
        if event and isinstance(event.data, dict) and isinstance(event.data.get("policy"), dict):
            return event.data["policy"]
        resources = {r.id: r for r in (await session.scalars(select(Resource))).all()}
        return effective_policy(row.needs, resources, row.metadata_json)

    async def heartbeat(self, request_id, owner, *, ttl_seconds=None, progress=False):
        async with self.factory() as s:
            await self._lock(s)
            r = await s.get(ResourceRequest, request_id)
            if not r:
                raise KeyError(request_id)
            if r.owner != owner:
                raise PermissionError("owner mismatch")
            policy = await self.policy_for(s, r)
            current = now()
            reason = expiration_reason(r, policy, current) if r.state == "held" else None
            if reason:
                r.state, r.end_reason = "confirming", reason
                s.add(ResourceEvent(request_id=r.id, event="confirming", data={"reason": reason}))
                await s.commit()
                raise ValueError("cannot extend request")
            if (r.state not in ("waiting", "held")
                or (ttl_seconds is not None and (not number(ttl_seconds) or ttl_seconds <= 0))
                or (r.expires_at is not None and r.expires_at <= current)
                or (ttl_seconds is not None and r.state == "held" and r.acquired_at is not None
                    and current + timedelta(seconds=ttl_seconds) > r.acquired_at + timedelta(seconds=policy["max_hold_seconds"]))):
                raise ValueError("cannot extend request")
            r.heartbeat_at = now()
            if progress:
                r.progress_at = now()
            if ttl_seconds is not None:
                r.expires_at = _request_expiration(r.id, r.metadata_json, ttl_seconds, current)
            result = self._view(r)
            await s.commit()
            return result
