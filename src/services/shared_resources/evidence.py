"""Trusted executor observations, stored separately from request metadata.

Adapters call begin before the side effect and finish only after observing its
correlated completion. These functions are internal, not HTTP input handlers.
"""

from datetime import datetime
from src.memory.models.shared_resources import Resource, ResourceEvent, ResourceRequest
from .proofs import process_status

_REQUIRED = {
    "device": ("session",),
    "workspace": ("execution",),
    "desktop": ("session",),
    "browser": ("session",),
    "vm": ("execution",),
    "conversation": ("execution",),
    "gpu": ("epoch", "generation", "vram_baseline"),
    "cpu": ("pid", "create_time"),
}


def _identity(kind, identity):
    if not isinstance(identity, dict) or kind not in _REQUIRED:
        raise ValueError("invalid execution identity")
    for key in _REQUIRED[kind]:
        value = identity.get(key)
        if value is None or isinstance(value, bool) or value == "":
            raise ValueError("incomplete execution identity")
    if kind == "cpu" and (
        not isinstance(identity["pid"], int)
        or identity["pid"] <= 0
        or not isinstance(identity["create_time"], (int, float))
        or identity["create_time"] <= 0
    ):
        raise ValueError("invalid process identity")
    return dict(identity)


async def _row(section, db, *, starting=False):
    await section.runtime.service._lock(db)
    row = await db.get(ResourceRequest, section.request_id)
    if row is None:
        raise KeyError(section.request_id)
    if row.owner != section.owner:
        raise PermissionError("owner mismatch")
    if row.state not in (("held",) if starting else ("held", "confirming")) or (
        starting and row.expires_at is not None and row.expires_at <= datetime.utcnow()
    ):
        raise ValueError("request is not active")
    if section.resource_id not in [n["resource_id"] for n in row.needs]:
        raise ValueError("resource is not held")
    resource = await db.get(Resource, section.resource_id)
    if resource is None:
        raise ValueError("unknown resource")
    return row, resource


async def begin_operation(section, *, adapter, identity):
    if not isinstance(adapter, str) or not adapter:
        raise ValueError("adapter is required")
    async with section.runtime._session() as db:
        row, resource = await _row(section, db, starting=True)
        identity = _identity(resource.kind, identity)
        evidence = dict(row.evidence or {})
        operations = dict(evidence.get("operations", {}))
        if section.resource_id in operations:
            raise ValueError("operation already started")
        operations[section.resource_id] = {
            "kind": resource.kind,
            "adapter": adapter,
            "identity": identity,
            "finished": False,
        }
        evidence["operations"] = operations
        row.evidence = evidence
        db.add(
            ResourceEvent(
                request_id=row.id,
                event="operation_started",
                data={
                    "resource_id": section.resource_id,
                    "adapter": adapter,
                    "identity": identity,
                },
            )
        )
        await db.commit()


async def finish_operation(section, *, adapter, identity, confirmed, guard=None):
    if confirmed is not True:
        raise ValueError("positive completion required")
    async with section.runtime._session() as db:
        row, resource = await _row(section, db)
        if guard is not None:
            await guard(db, row)
        identity = _identity(resource.kind, identity)
        evidence = dict(row.evidence or {})
        operations = dict(evidence.get("operations", {}))
        entry = dict(operations.get(section.resource_id) or {})
        if (
            entry.get("adapter") != adapter
            or entry.get("identity") != identity
            or entry.get("kind") != resource.kind
        ):
            raise ValueError("execution identity mismatch")
        if resource.kind == "cpu":
            complete, _ = process_status({"processes": [identity]})
            if not complete:
                raise ValueError("process remains active or unknown")
        if not entry.get("finished"):
            entry["finished"] = True
            operations[section.resource_id] = entry
            evidence["operations"] = operations
            row.evidence = evidence
            db.add(
                ResourceEvent(
                    request_id=row.id,
                    event="operation_finished",
                    data={
                        "resource_id": section.resource_id,
                        "adapter": adapter,
                        "identity": identity,
                    },
                )
            )
        await db.commit()


async def probe_operation(runtime, request, need):
    """Check durable evidence or consult a registered read-only resolver."""
    entry = (
        (request.get("evidence") or {}).get("operations", {}).get(need["resource_id"])
    )
    if not entry:
        return False
    tracked = (
        (request.get("evidence") or {})
        .get("resources", {})
        .get(need["resource_id"], {})
    )
    if tracked.get("processes"):
        complete, _ = process_status(tracked)
        if not complete or tracked.get("tree_reaped") is not True:
            return False
    if entry.get("finished") is True:
        if entry.get("kind") == "cpu":
            return process_status({"processes": [entry["identity"]]})[0]
        return True
    resolver = runtime.resolvers.get((entry.get("kind"), entry.get("adapter")))
    if resolver is None:
        return False
    import inspect

    result = resolver(dict(entry), dict(need))
    if inspect.isawaitable(result):
        result = await result
    if result is not True:
        return False
    from .boundary import ResourceSection

    section = ResourceSection(
        runtime, request["id"], request["owner"], need["resource_id"]
    )
    await finish_operation(
        section, adapter=entry["adapter"], identity=entry["identity"], confirmed=True
    )
    return True
