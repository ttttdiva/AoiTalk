"""Internal managed Chromium completion evidence. Never accept client metadata as proof."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from src.memory.models import AgentRun, AgentRunToolCall
from src.memory.models.shared_resources import ResourceEvent, ResourceRequest
from .evidence import _row

_RESOURCE = "browser:local"
_ADAPTER = "managed_chromium"


def _operation(session_id):
    return {"resource_id": _RESOURCE, "adapter": _ADAPTER, "identity": {"session": session_id}}


async def record_worker_stop(section, session_id):
    """Called only by the original native awaiter after a definitive reply."""
    async with section.runtime._session() as db:
        row, resource = await _row(section, db)
        operation = _operation(session_id)
        entry = (row.evidence or {}).get("operations", {}).get(_RESOURCE)
        if (resource.kind != "browser" or section.resource_id != _RESOURCE
                or entry != {"kind": "browser", "adapter": _ADAPTER,
                             "identity": operation["identity"], "finished": False}):
            raise ValueError("browser session mismatch")
        db.add(ResourceEvent(request_id=row.id, event="browser_worker_stopped",
                             data={**operation, "owner": row.owner,
                                   "operation_id": row.metadata_json["operation_id"],
                                   "attempt_id": row.metadata_json.get("attempt_id")}))
        await db.commit()


@dataclass(frozen=True)
class LegacyBrowserRequest:
    request_id: str
    owner: UUID
    run_id: UUID
    call_id: str

    async def reconcile(self, runtime):
        """Explicit internal repair only. Never selected by periodic expiry."""
        return await runtime._reclaim_stale_confirming(self.request_id, legacy_browser=self)


async def confirm_stopped_browser(db, row, *, legacy: LegacyBrowserRequest | None = None, barrier=None):
    """Run under the ledger lock, after the stale and in-flight checks."""
    from .boundary import section_ids

    meta = row.metadata_json or {}
    evidence = row.evidence or {}
    owner = meta.get("owner_user_id")
    operation_id = meta.get("operation_id")
    if (row.needs != [{"resource_id": _RESOURCE, "slots": 1}]
            or not owner or row.owner != f"user:{owner}" or meta.get("user_id") != owner
            or meta.get("span") != "session" or not isinstance(operation_id, str)
            or not operation_id.startswith(_ADAPTER + ":") or not operation_id.partition(":")[2]
            or set(evidence) != {"body_claimed", "operations"} or evidence["body_claimed"] is not True):
        return False
    values = {k: v for k, v in meta.items() if k not in ("operation_id", "logical_id", "span", "user_id")}
    if section_ids(values, operation_id, _RESOURCE, row.needs) != (meta.get("logical_id"), row.id):
        return False
    try:
        attempt = legacy.run_id if legacy is not None else UUID(meta["attempt_id"])
        session_id = evidence["operations"][_RESOURCE]["identity"]["session"]
        if (str(UUID(session_id)) != session_id or not UUID(session_id).int
                or str(attempt) != meta.get("attempt_id", str(attempt))):
            return False
    except (KeyError, TypeError, AttributeError, ValueError):
        return False
    operation = _operation(session_id)
    if evidence["operations"] != {_RESOURCE: {"kind": "browser", "adapter": _ADAPTER,
                                              "identity": operation["identity"], "finished": False}}:
        return False
    events = (await db.execute(select(ResourceEvent.event, ResourceEvent.data).where(
        ResourceEvent.request_id == row.id,
        ResourceEvent.event.in_(("operation_started", "browser_worker_stopped", "operation_finished",
                                 "browser_profiles_quiescent")),
    ).order_by(ResourceEvent.id))).all()
    expected = [("operation_started", operation)]
    if legacy is None:
        expected.append(("browser_worker_stopped", {**operation, "owner": row.owner,
                         "operation_id": operation_id, "attempt_id": str(attempt)}))
    if events != expected:
        return False
    run = (await db.execute(select(AgentRun.status, AgentRun.job_id, AgentRun.started_at, AgentRun.ended_at).where(
        AgentRun.id == attempt, AgentRun.user_id == owner, AgentRun.ended_at.is_not(None),
    ).with_for_update())).one_or_none()
    if (not run or run.status not in {"cancelled", "failed", "succeeded"}
            or (meta.get("job_id") and str(run.job_id) != meta["job_id"])):
        return False
    if legacy is not None:
        if (legacy.request_id != row.id or str(legacy.owner) != owner
                or operation_id != f"{_ADAPTER}:{legacy.call_id}"
                or not run.started_at or not run.started_at <= row.requested_at <= run.ended_at
                or row.end_reason == "force_released"
                or not await _hold_profiles(db, row, legacy, barrier)):
            return False
        # Exclusion proves current quiescence, not an original worker reply.
        db.add(ResourceEvent(request_id=row.id, event="browser_profiles_quiescent",
                             data={**operation, "owner": row.owner, "operation_id": operation_id,
                                   "attempt_id": str(attempt)}))
        return True
    row.evidence = {**evidence, "confirmed": True, "operations": {
        _RESOURCE: {**evidence["operations"][_RESOURCE], "finished": True},
    }}
    db.add(ResourceEvent(request_id=row.id, event="operation_finished", data=operation))
    return True


async def _hold_profiles(db, row, legacy, barrier):
    from . import boundary
    from src.services.managed_browser import recovery

    # Older sections omitted attempt_id. Require a unique, durable call binding
    # even then. Select only routing metadata, never goal, URL or result.
    from sqlalchemy import and_, cast, func, or_
    args = AgentRunToolCall.arguments
    engine = args["engine"].as_string()
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import JSONB
        obj = cast(args, JSONB)
        object_valid = func.jsonb_typeof(obj) == "object"
        engine_absent = ~obj.has_key("engine")
        start_string = func.jsonb_typeof(obj["start_url"]) == "string"
        tab_absent = or_(~obj.has_key("tab_id"), func.jsonb_typeof(obj["tab_id"]) == "null")
        device_absent = or_(~obj.has_key("device_id"), and_(
            func.jsonb_typeof(obj["device_id"]) == "string", func.trim(args["device_id"].as_string()) == ""))
    elif db.bind.dialect.name == "sqlite":
        object_valid = func.json_type(args) == "object"
        engine_absent = func.json_type(args, "$.engine").is_(None)
        start_string = func.json_type(args, "$.start_url") == "text"
        tab_absent = or_(func.json_type(args, "$.tab_id").is_(None), func.json_type(args, "$.tab_id") == "null")
        device_absent = or_(func.json_type(args, "$.device_id").is_(None), and_(
            func.json_type(args, "$.device_id") == "text", func.trim(args["device_id"].as_string()) == ""))
    else:
        return False
    # Omitted argument uses the historical browser_agent auto default. Prove
    # the managed route's exact nonempty URL and no explicit PC/tab target;
    # do not accept raw null, a missing URL, or a different route.
    implicit_auto = and_(object_valid, engine_absent, start_string,
                         func.length(func.trim(args["start_url"].as_string())) > 0,
                         tab_absent, device_absent)
    calls = (await db.execute(select(
        AgentRunToolCall.run_id, AgentRunToolCall.tool_name, engine, implicit_auto,
    ).where(AgentRunToolCall.tool_call_id == legacy.call_id).with_for_update())).all()
    if len(calls) != 1 or calls[0][:2] != (legacy.run_id, "browser_agent"):
        return False
    if calls[0][2] not in ("managed", "login", "auto") and calls[0][3] is not True:
        return False
    active = await db.scalars(select(ResourceRequest.needs).where(
        ResourceRequest.id != row.id, ResourceRequest.state.in_(("held", "confirming")),
    ))
    if any(n["resource_id"] == _RESOURCE for needs in active for n in needs):
        return False
    marker = object()
    if boundary._inflight.setdefault(row.id, marker) is not marker:
        return False
    barrier.callback(boundary._inflight.pop, row.id)
    return recovery.hold_idle_profiles(legacy.owner, barrier)
