"""Pure capacity accounting for the shared-resource scheduler.

GPU needs use resident_model={profile, instance_id|fingerprint, mb}; vram_mb
is temporary workspace. Snapshots may identify resident_models and provide
accounted_grants mapping request IDs to measured slots/vram_mb breakdowns.
"""

import math


def number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def model_key(model):
    if not isinstance(model, dict):
        return None
    profile = model.get("profile")
    identity = model.get("instance_id") or model.get("fingerprint")
    if (
        not isinstance(profile, str)
        or not profile
        or not isinstance(identity, str)
        or not identity
        or not number(model.get("mb"))
        or not model["mb"]
    ):
        return None
    # Measured allocation fluctuates independently of the runtime identity.
    # Capacity remains a value, never part of the identity used for reuse.
    return (profile, identity)


def subagent_limit(resource):
    if resource.kind != "vm":
        return 0
    value = (getattr(resource, "details", None) or {}).get("subagent_slots")
    return value if type(value) is int and value > 0 else 0


def limit(resource, dimension):
    return subagent_limit(resource) if dimension == "subagent_slots" else getattr(resource, dimension)


def is_subagent(resource, row):
    return bool(subagent_limit(resource) and (getattr(row, "metadata_json", None) or {}).get("subagent") is True)


def amounts(need, resource, row=None):
    model = need.get("resident_model")
    residents = (resource.snapshot or {}).get("resident_models", [])
    resident = (
        model_key(model)
        and isinstance(residents, list)
        and any(
            model_key(m) == model_key(model) for m in residents if isinstance(m, dict)
        )
    )
    result = {
        "slots": need.get("slots", 0),
        "vram_mb": need.get("vram_mb", 0)
        + (0 if resident or not model else model["mb"]),
    }
    if resource.kind == "conversation" and not need.get("vm_maintenance"):
        result["slots"] = 0
    pool = subagent_limit(resource)
    if pool:
        result["subagent_slots"] = 0
        if need.get("vm_maintenance"):
            result["subagent_slots"] = pool
        elif is_subagent(resource, row):
            result["subagent_slots"] = result["slots"]
            result["slots"] = 0
    return result


def availability(resource, active, current_time, max_age, *, vm_maintenance=False):
    snap = resource.snapshot or {}
    measured = resource.kind in ("cpu", "gpu", "ram")
    details = getattr(resource, "details", None) or {}
    observed_connection = resource.kind in ("desktop", "browser") or (
        resource.kind == "vm" and resource.snapshot_at is not None
    )
    fresh = (
        resource.snapshot_at
        and 0 <= (current_time - resource.snapshot_at).total_seconds() <= max_age
    )
    used = {"slots": 0, "vram_mb": 0}
    if subagent_limit(resource):
        used["subagent_slots"] = 0
    if details.get("paused") is True:
        return used, "paused"
    if (
        (
            resource.kind == "device"
            and (
                not fresh
                or snap.get("online") is not True
                or snap.get("authorized") is not True
            )
        )
        or (
            (snap.get("offline") or snap.get("requires_signin"))
            and not (resource.kind == "vm" and vm_maintenance)
        )
        or (observed_connection and not fresh)
        or (measured and (not fresh or not number(snap.get("free_slots"))))
    ):
        return used, "offline_or_stale"
    # edition:personal begin personal-ai
    if details.get("public_kind") == "claude_duet_vm" and snap.get("duet_ready") is False:
        return used, "allowance"
    # edition:personal end personal-ai
    unobserved = dict(used)
    accounted = snap.get("accounted_grants", {}) if fresh else {}
    if not isinstance(accounted, dict):
        accounted = {}
    for request in active:
        for need in request.needs:
            if need["resource_id"] != resource.id:
                continue
            cost = amounts(need, resource, request)
            evidence = accounted.get(request.id, {})
            for dim in used:
                used[dim] += cost[dim]
                seen = evidence.get(dim, 0) if isinstance(evidence, dict) else 0
                seen = min(cost[dim], seen) if number(seen) else 0
                unobserved[dim] += cost[dim] - seen
    result = {}
    for dim in used:
        capacity = limit(resource, dim)
        available = max(0, capacity - used[dim])
        if measured and (dim == "slots" or resource.kind == "gpu"):
            free = snap.get("admission_free_slots", snap.get("free_slots")) if dim == "slots" else snap.get("free_" + dim)
            if dim == "slots" and number(snap.get("broker_generation_slots")):
                free = min(free, max(0, capacity - snap["broker_generation_slots"])) if number(free) else free
            available = (
                min(available, max(0, free - unobserved[dim])) if number(free) else 0
            )
        result[dim] = available
    return result, None


def evaluate(request, active, resources, reservations, current_time, max_age):
    """Return projection-ready reason and per-resource costs/availability."""
    breakdown = {}
    reason = None
    for need in request.needs:
        resource = resources[need["resource_id"]]
        free, unavailable = availability(
            resource,
            active,
            current_time,
            max_age,
            vm_maintenance=need.get("vm_maintenance") is True,
        )
        cost = amounts(need, resource, request)
        reserved = reservations.get(resource.id, {})
        usable = {
            d: min(
                free[d],
                max(
                    0,
                    limit(resource, d)
                    - reserved.get(d, 0)
                    - reserved.get("backfill_" + d, 0),
                ),
            )
            for d in free
        }
        model = model_key(need.get("resident_model"))
        # An unobserved load is never assumed reusable or started twice.
        pending = (
            model
            and cost["vram_mb"] > need.get("vram_mb", 0)
            and any(
                model_key(n.get("resident_model")) == model
                for a in active
                for n in a.needs
                if n["resource_id"] == resource.id
            )
        )
        breakdown[resource.id] = {
            "free": free,
            "reserved": dict(reserved),
            "required": cost,
        }
        metadata = request.metadata_json or {}
        exclusive = resource.kind == "gpu" and metadata.get("exclusive_gpu") is True
        conflicts = [a for a in active if any(
            n.get("resource_id") == resource.id for n in a.needs
        )]
        exclusive_blocked = resource.kind == "gpu" and (
            (exclusive and (bool(conflicts) or (metadata.get("vram_demand_known") is False and usable["vram_mb"] <= 0)))
            or any((a.metadata_json or {}).get("exclusive_gpu") is True for a in conflicts)
            or reserved.get("exclusive_gpu", False)
        )
        # An administrator can map several adapters to one multi-slot VM.
        # Keep each single-conversation transport serial without occupying
        # unused physical slots or creating a second queue.
        operation = metadata.get("operation_id")
        channel_busy = False
        if resource.kind == "conversation":
            # Readers coexist. A queued writer reserves admission for the
            # next drain, so later readers cannot starve an auth update.
            if need.get("vm_maintenance"):
                exclusive_blocked = bool(conflicts)
            else:
                exclusive_blocked = usable["slots"] == 0
        if resource.kind in ("vm", "conversation"):
            # edition:personal begin personal-ai
            if operation == "claude_duet_turn" and (resource.snapshot or {}).get("duet_ready") is False:
                unavailable = unavailable or "allowance"
            # edition:personal end personal-ai
            # Never loan the same logical turn twice, including a retry with
            # a new attempt ID while the previous execution is confirming.
            logical = metadata.get("logical_id")
            single = operation in (
                "cue_turn",
                "pickle_turn",
                # edition:personal begin personal-ai
                "claude_duet_turn",
                # edition:personal end personal-ai
            )
            for holder in active:
                other = holder.metadata_json or {}
                # edition:personal begin personal-ai
                # Legacy Muse receipts and credential changes shared the VM
                # row. Only those operations participate in the auth fence.
                legacy = metadata.get("legacy_muse_target")
                if legacy and any(n["resource_id"] == legacy for n in holder.needs):
                    old_section = holder.id.startswith("muse-maintenance:")
                    old_writer = old_section and any(n.get("vm_maintenance") for n in holder.needs)
                    old_turn = old_section or str(other.get("operation_id")).startswith("muse:")
                    if old_writer or (need.get("vm_maintenance") and old_turn):
                        exclusive_blocked = True
                # edition:personal end personal-ai
                # A pre-upgrade operation was keyed by a physical ID. Match
                # the original Job step even across a change of resource ID.
                same_step = (
                    resource.kind == "conversation" and metadata.get("job_id")
                    and operation == other.get("operation_id")
                    and all(metadata.get(k) == other.get(k) for k in
                            ("owner_user_id", "job_id", "step_id", "plan_generation"))
                )
                if same_step or (logical and other.get("logical_id") == logical):
                    channel_busy = True
                    break
                legacy_channel = False
                # edition:personal begin personal-ai
                legacy_channel = (str(operation).startswith("muse:")
                                  and str(other.get("operation_id")).startswith("muse:"))
                # edition:personal end personal-ai
                if legacy_channel or (single and other.get("operation_id") == operation):
                    # Unknown/legacy channel identity cannot prove isolation.
                    # A VM alias change must not bypass an existing channel.
                    channel, held = metadata.get("vm_channel"), other.get("vm_channel")
                    if not channel or not held or channel == held:
                        channel_busy = True
                        break
        if metadata.get("vram_demand_known") is False and resource.kind == "gpu":
            breakdown[resource.id]["vram_demand_known"] = False
        if (
            unavailable
            or pending
            or exclusive_blocked
            or channel_busy
            or any(cost[d] > usable[d] for d in cost)
        ):
            reason = (
                reason or unavailable or ("channel_busy" if channel_busy else "model_loading" if pending else "capacity")
            )
    return {"fits": reason is None, "reason": reason, "resources": breakdown}
