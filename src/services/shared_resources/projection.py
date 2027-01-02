"""Read-only, caller-scoped projection of the resource ledger."""

from datetime import datetime, timedelta, timezone
import re
from uuid import UUID
from types import SimpleNamespace
from sqlalchemy import String, or_, select, text
from src.memory.models.shared_resources import Resource, ResourceRequest, ResourceEvent
from . import can_confirm_external, effective_policy, ordered_requests
from .device_specs import SAME_DEVICE, device_specs, same_devices
from src.services.shared_resources.capacity import (
    availability,
    evaluate,
    amounts,
    number,
    model_key,
    is_subagent,
    subagent_limit,
)


_PUBLIC_RESOURCE_KINDS: tuple[str, ...] = (
    "device", "cpu", "gpu", "ram", "desktop", "browser",
)
# edition:personal begin personal-ai
_PUBLIC_RESOURCE_KINDS += (
    "gpt_dots_vm", "muse_vm", "grok_bot_vm", "pickle_vm", "cue_vm", "claude_duet_vm",
)
# edition:personal end personal-ai


def utc(value):
    if value is None:
        return None
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _need(row, rid):
    return next(
        (n for n in row.needs if isinstance(n, dict) and n.get("resource_id") == rid),
        None,
    )


def _public_label(value, *, limit):
    from src.memory.models.agent_work import _safe_text

    safe = _safe_text(value, limit=limit)
    if safe and re.search(r"(?:[A-Za-z]:[\\/]|[/\\]|\b(?:pid|fingerprint)\b)", safe, re.I):
        return None
    return safe


def _safe_model_label(value):
    return _public_label(value, limit=160) or "読み込み済みモデル"


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


async def _identities(session, rows, owner, admin):
    from src.memory.models import KanbanCard
    from src.memory.models.agent_identity import Agent
    from src.memory.models.tasks import Task
    from src.memory.models.users import User
    from src.memory.project_repository import ProjectRepository
    from src.memory.models.agent_work import _safe_text

    owner = owner.removeprefix("user:")
    cards = {}
    result = {}
    # Look up names only for principals visible to this viewer.
    user_ids = {
        _uuid(row.owner.removeprefix("user:"))
        for row in rows
        if row.owner.startswith("user:") and (admin or row.owner == "user:" + owner)
    }
    user_ids.discard(None)
    users = (
        {
            str(user.id): user
            for user in (
                await session.scalars(select(User).where(User.id.in_(user_ids)))
            ).all()
        }
        if user_ids
        else {}
    )
    for row in rows:
        meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        cid = _uuid(meta.get("job_id"))
        card = None
        mismatched = False
        if cid and row.owner.startswith("user:"):
            if cid not in cards:
                cards[cid] = await session.get(KanbanCard, cid)
            card = cards[cid]
            if card and row.owner != "user:" + str(card.owner_id):
                card = None
                mismatched = True
        allowed = not mismatched and (admin or (row.owner in (owner, "user:" + owner) and not cid))
        if card and not allowed:
            allowed = str(card.owner_id) == owner
            if not allowed and card.project_id and _uuid(owner):
                allowed = await ProjectRepository.has_permission(
                    session, card.project_id, _uuid(owner), "write"
                )
        person = {
            "kind": "external",
            "id": (_public_label(row.owner, limit=200) or "") if allowed else "",
            "name": (
                (_public_label(meta.get("client_label"), limit=80) or "利用者")
                if row.owner.startswith("user:")
                else (_public_label(row.owner, limit=80) or "利用者")
            )
            if allowed
            else "非公開",
            "external_label": (_public_label(meta.get("client_label"), limit=80) or "外部") if allowed else None,
        }
        if allowed and row.owner.startswith("user:") and not meta.get("client_label"):
            user = users.get(row.owner.removeprefix("user:"))
            if user:
                person["name"] = (
                    _safe_text(user.display_name or user.username, limit=100)
                    or "利用者"
                )
        named = task = aid = None
        # bind_resource_context records the authenticated turn. CLI
        # requests have an ext: identifier and cannot supply an Agent identity.
        if (allowed and row.id.startswith("internal:") and not meta.get("job_id")
                and meta.get("owner_user_id") == meta.get("user_id")
                and row.owner == "user:" + str(meta.get("owner_user_id"))
                and meta.get("logical_id")):
            aid = _uuid(meta.get("agent_id"))
        if allowed and not cid and meta.get("task_label"):
            task = {"id": "", "title": _public_label(meta["task_label"], limit=160) or "タスク"}
        if card and allowed:
            named = {"id": str(card.id), "title": _safe_text(card.title, limit=255) or "カード"}
            if card.task_id:
                t = await session.get(Task, card.task_id)
                if t and not t.deleted_at and (admin or (_uuid(owner) and await ProjectRepository.has_permission(
                        session, t.project_id, _uuid(owner), "read"))):
                    task = {"id": str(t.id), "title": _safe_text(t.title, limit=255) or "タスク"}
        if aid:
            agent = await session.get(Agent, aid)
            if agent:
                person = {
                    "kind": "agent",
                    "id": str(agent.id),
                    "name": _safe_text(agent.display_name, limit=160) or "Agent",
                    "external_label": None,
                }
        result[row.id] = (allowed, person, named, task)
    return result


def _history_entry(row, identity):
    allowed, person, card, task = identity
    end = {
        "reconciled": "auto_released_stale",
        "force_released": "force_released",
        "expired": "expired",
    }.get(row.end_reason, "released") if row.released_at else ("confirming" if row.state == "confirming" else "in_use")
    return {
        "hold_id": row.id if allowed else "",
        "holder": person,
        "card": card,
        "task": task,
        "acquired_at": utc(row.acquired_at),
        "released_at": utc(row.released_at),
        "held_seconds": max(0, (row.released_at - row.acquired_at).total_seconds())
        if row.released_at and row.acquired_at
        else max(
            0,
            (
                datetime.now(timezone.utc).replace(tzinfo=None) - row.acquired_at
            ).total_seconds(),
        )
        if row.acquired_at
        else 0,
        "end": end,
    }


def wait_reason(resource, row, active, position, holder_name, now):
    """Render the scheduler's capacity decision consistently for both APIs."""
    snap = resource.snapshot or {}
    need = _need(row, resource.id)
    request = SimpleNamespace(needs=[need], metadata_json=row.metadata_json)
    decision = evaluate(request, active, {resource.id: resource}, {}, now, 60)
    free, unavailable = availability(resource, active, now, 60, vm_maintenance=need.get("vm_maintenance") is True)
    cost = amounts(need, resource, row)
    if unavailable == "paused":
        return "offline", "新規利用を一時停止中"
    if snap.get("requires_signin"):
        return "signin_required", "サインイン切れ"
    if decision["reason"] == "allowance":
        return "held", "Claude Duet の特典枠の回復・確認待ち"
    if unavailable:
        return "offline", "接続されていない"
    if decision["reason"] == "channel_busy":
        return "held", "同じ会話または実行の完了確認待ち"
    if position > 1:
        return "held", f"前に {position - 1} 人が待機中（予約）"
    if cost["vram_mb"] > free["vram_mb"]:
        measured = snap.get("free_vram_mb")
        return "vram_short", (f"VRAM 不足（必要 {cost['vram_mb']} MB・実測空き {measured} MB・貸出可能 {free['vram_mb']} MB）")
    if cost.get("subagent_slots", 0) > free.get("subagent_slots", 0):
        return "slots_full", f"{resource.name} のVM操作の子枠が満杯"
    if resource.mode == "capacity" and cost["slots"] > free["slots"]:
        if resource.kind == "ram":
            return "slots_full", f"RAM 不足（必要 {cost['slots']} MiB・貸出可能 {free['slots']} MiB）"
        return "slots_full", f"{resource.name} の枠が満杯"
    relevant = [r for r in active if _need(r, resource.id)]
    if relevant and relevant[0].state == "confirming":
        return "held", "返却の確認中"
    if holder_name:
        return "held", f"使用中（{holder_name} が保持）"
    if decision and not decision["fits"]:
        return "held", "資源の確認中"
    return "held", "資源の確保を待機中"


def _resource_filter(session, resource_id):
    # Use the database JSON iterator so unrelated history never crosses the wire.
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        clause = "EXISTS (SELECT 1 FROM json_each(shared_resource_requests.needs) AS n WHERE json_extract(n.value, '$.resource_id') = :rid)"
    elif dialect == "postgresql":
        clause = "EXISTS (SELECT 1 FROM json_array_elements(shared_resource_requests.needs) AS n WHERE n->>'resource_id' = :rid)"
    else:
        raise ValueError("Unsupported resource history database")
    return text(clause).bindparams(rid=resource_id)


async def resource_snapshot(session, owner, *, admin=False):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    resources = (await session.scalars(select(Resource).order_by(Resource.id))).all()
    rows, priorities = await ordered_requests(session)
    # One history scan per refresh, even with many old ADB transport IDs.
    # Only the latest completed request per resource leaves the database.
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        need_rows = "json_array_elements(r.needs) AS n"
        rid = "n->>'resource_id'"
    elif dialect == "sqlite":
        need_rows = "json_each(r.needs) AS n"
        rid = "json_extract(n.value, '$.resource_id')"
    else:
        raise ValueError("Unsupported resource history database")
    latest = text(f"""
        SELECT rid, id FROM (
            SELECT {rid} AS rid, r.id,
                   row_number() OVER (PARTITION BY {rid}
                                      ORDER BY r.released_at DESC, r.id DESC) AS rn
            FROM shared_resource_requests AS r CROSS JOIN {need_rows}
            WHERE r.released_at IS NOT NULL AND r.acquired_at IS NOT NULL
        ) AS ranked WHERE rn = 1
    """).columns(rid=String, id=String).subquery()
    recent_by_resource = dict((await session.execute(
        select(latest.c.rid, ResourceRequest).join_from(
            latest, ResourceRequest, latest.c.id == ResourceRequest.id
        )
    )).all())
    identities = await _identities(
        session, rows + list(recent_by_resource.values()), owner, admin
    )
    active = [r for r in rows if r.state in ("held", "confirming")]
    events = (await session.scalars(select(ResourceEvent).where(
        ResourceEvent.request_id.in_([row.id for row in active]), ResourceEvent.event == "granted"
    ).order_by(ResourceEvent.id))).all() if active else []
    policies = {}
    for event in events:
        if isinstance(event.data, dict) and isinstance(event.data.get("policy"), dict):
            policies.setdefault(event.request_id, event.data["policy"])
    resource_map = {r.id: r for r in resources}
    same = same_devices(resources)
    output = []
    for resource in resources:
        details = resource.details if isinstance(resource.details, dict) else {}
        kind = details.get("public_kind") if resource.kind == "vm" else resource.kind
        if kind not in _PUBLIC_RESOURCE_KINDS:
            continue
        snap = resource.snapshot if isinstance(resource.snapshot, dict) else {}
        free, unavailable = availability(resource, active, now, 60)
        # Some VM adapters register on first use, before discovery has
        # checked connectivity. Absence of a sample does not establish idle.
        if resource.kind == "vm" and resource.snapshot_at is None and not unavailable:
            unavailable = "unobserved"
        relevant = [r for r in active if _need(r, resource.id)]
        holders, queue = [], []
        for row in relevant:
            allowed, person, card, task = identities[row.id]
            need = _need(row, resource.id)
            stale = (
                row.state == "confirming"
                or bool(row.expires_at and row.expires_at <= now)
                or bool(
                    row.heartbeat_at and row.heartbeat_at < now - timedelta(seconds=120)
                )
            )
            meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
            holders.append(
                {
                    "hold_id": row.id if allowed else "",
                    "subagent": is_subagent(resource, row),
                    "can_confirm_finished": admin and allowed and can_confirm_external(row),
                    "holder": person,
                    "card": card,
                    "task": task,
                    "acquired_at": utc(row.acquired_at),
                    "last_heartbeat_at": utc(row.heartbeat_at or row.acquired_at),
                    "max_hold_seconds": policies.get(row.id, effective_policy(row.needs, resource_map, meta))["max_hold_seconds"],
                    "span": "session" if meta.get("span") == "session" else "step",
                    "uses": {
                        "slots": need.get("slots", 0),
                        "vram_mb": need.get("vram_mb", 0),
                    }
                    if resource.mode == "capacity"
                    else None,
                    "stale": stale,
                    "stale_reason": "返却の確認中"
                    if row.state == "confirming"
                    else ("応答なしまたは期限切れ" if stale else None),
                }
            )
        for row in rows:
            need = _need(row, resource.id)
            if row.state != "waiting" or not need:
                continue
            allowed, person, card, task = identities[row.id]
            cost = amounts(need, resource)
            first = holders[0] if holders else None
            code, reason = wait_reason(
                resource, row, active, len(queue) + 1,
                first["holder"]["name"] if first else None, now,
            )
            queue.append(
                {
                    "position": len(queue) + 1,
                    "subagent": is_subagent(resource, row),
                    "request_id": row.id if allowed else "",
                    "can_cancel": allowed and (admin or row.owner == "user:" + owner.removeprefix("user:")),
                    "priority": priorities.get(row.id, 0),
                    "waiter": person,
                    "card": card,
                    "task": task,
                    "requested_at": utc(row.requested_at),
                    "reason_code": code,
                    "reason_text": reason,
                    "needs": {
                        "slots": need.get("slots", 0),
                        "vram_mb": cost["vram_mb"],
                    },
                    "aged_priority": len(queue) == 0
                    and (now - row.requested_at).total_seconds() >= 300,
                }
            )
        costs = [amounts(_need(r, resource.id), resource, r) for r in relevant]
        slots_used = sum(cost["slots"] for cost in costs)
        pool = subagent_limit(resource)
        parts = []
        residents = snap.get("resident_models", [])
        if isinstance(residents, list):
            for model in residents:
                if model_key(model):
                    parts.append(
                        {
                            "kind": "model_resident",
                            "label": _safe_model_label(model.get("profile")),
                            "mb": model["mb"],
                            "reusable": True,
                        }
                    )
        work = sum(_need(r, resource.id).get("vram_mb", 0) for r in relevant)
        if work:
            parts.append(
                {"kind": "work", "label": "作業中", "mb": work, "reusable": False}
            )
        pending_models = set()
        for row in relevant:
            model = _need(row, resource.id).get("resident_model")
            key = model_key(model)
            if (
                key
                and key not in pending_models
                and not any(
                    model_key(m) == key for m in residents if isinstance(m, dict)
                )
            ):
                pending_models.add(key)
                parts.append(
                    {
                        "kind": "work",
                        "label": "モデル読み込み中",
                        "mb": model["mb"],
                        "reusable": False,
                    }
                )
        vram_used = sum(p["mb"] for p in parts)
        if not unavailable and resource.kind in ("gpu", "cpu", "ram"):
            slots_used = max(slots_used, resource.slots - free["slots"])
        if resource.kind == "gpu":
            fresh = (
                resource.snapshot_at
                and 0 <= (now - resource.snapshot_at).total_seconds() <= 60
            )
            measured = snap.get("free_vram_mb")
            if fresh and number(measured):
                measured_used = max(0, resource.vram_mb - measured)
                if measured_used > vram_used:
                    parts.append(
                        {
                            "kind": "other",
                            "label": "その他の使用",
                            "mb": measured_used - vram_used,
                            "reusable": False,
                        }
                    )
                vram_used = measured_used
            else:
                vram_used = None
        if unavailable and resource.kind in ("gpu", "cpu", "ram"):
            slots_used = None
        capacity = (
            {
                "slots_total": resource.slots,
                "slots_used": slots_used,
                **({
                    "subagent_slots": pool,
                    "used_subagent_slots": sum(cost["subagent_slots"] for cost in costs),
                    "free_subagent_slots": 0 if unavailable else free["subagent_slots"],
                } if pool else {}),
                "vram_total_mb": resource.vram_mb if resource.kind == "gpu" else None,
                "vram_used_mb": vram_used if resource.kind == "gpu" else None,
                "vram_parts": parts,
            }
            if resource.mode == "capacity" or pool
            else None
        )
        state = (
            "offline"
            if unavailable and unavailable != "allowance"
            else "stale"
            if any(h["stale"] for h in holders)
            else "full"
            if unavailable == "allowance"
            or (resource.mode == "capacity" or pool)
            and (
                (free["slots"] <= 0 and free.get("subagent_slots", 0) <= 0)
                or (resource.kind == "gpu" and free["vram_mb"] <= 0)
            )
            else "in_use"
            if holders
            or (
                resource.mode == "capacity"
                and not unavailable
                and (slots_used > 0 or (vram_used is not None and vram_used > 0))
            )
            else "free"
        )
        last = recent_by_resource.get(resource.id)
        output.append(
            {
                "id": resource.id,
                "kind": kind,
                "specs": {
                    **device_specs(resource, now),
                    **({SAME_DEVICE: same[resource.id]} if resource.id in same else {}),
                },
                "paused": details.get("paused") is True,
                "name": resource.name,
                "subtitle": "Duet 特典枠の回復・確認待ち" if unavailable == "allowance" else " · ".join(
                    str(details[k])[:160]
                    for k in ("connection", "model", "os_version")
                    if isinstance(details.get(k), str) and details[k]
                ),
                "mode": resource.mode,
                "state": state,
                "capacity": capacity,
                "holders": holders,
                "queue": queue,
                "last_used": {
                    "ended_at": utc(last.released_at),
                    "holder_name": identities[last.id][1]["name"],
                }
                if last
                else None,
            }
        )
    visible = {row["id"] for row in output}
    return {
        "generated_at": utc(now),
        "can_manage": admin,
        "summary": {
            "in_use": sum(r["state"] in ("in_use", "full") for r in output),
            "free": sum(r["state"] == "free" for r in output),
            "waiting": sum(r.state == "waiting" and any(n["resource_id"] in visible for n in r.needs) for r in rows),
            "stale": sum(r["state"] == "stale" for r in output),
        },
        "resources": output,
    }


async def resource_history(session, resource_id, owner, *, hours=24, admin=False):
    resource = await session.get(Resource, resource_id)
    if resource is None or resource.kind in ("conversation", "workspace"):
        return None
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    rows = (
        await session.scalars(
            select(ResourceRequest)
            .where(
                ResourceRequest.acquired_at.is_not(None),
                ResourceRequest.acquired_at <= datetime.now(timezone.utc).replace(tzinfo=None),
                _resource_filter(session, resource_id),
                or_(
                    ResourceRequest.released_at.is_(None),
                    ResourceRequest.released_at >= since,
                ),
            )
            .order_by(ResourceRequest.acquired_at.desc())
        )
    ).all()
    identities = await _identities(session, rows, owner, admin)
    return [_history_entry(row, identities[row.id]) for row in rows]
