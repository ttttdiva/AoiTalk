"""ComfyUI prompt execution evidence on the shared GPU ledger."""

import hashlib
import json
import uuid
from contextlib import contextmanager
from sqlalchemy import select
from src.memory.models.shared_resources import Resource, ResourceRequest
from .boundary import _context, bind_resource_context, resource_section


def local_target(url):
    import ipaddress
    from urllib.parse import urlsplit

    host = (urlsplit(url).hostname or "").lower()
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@contextmanager
def ensure_context():
    if _context.get() is not None:
        yield
    else:
        from src.services.turn_context import get_turn_context

        turn = get_turn_context()
        with bind_resource_context(
            owner_user_id=turn.user_id or "system", agent_id=turn.agent_id
        ):
            yield


async def submit(service, payload, timeout_seconds):
    config = service.config.get("comfyui", {}) if service.config is not None else {}
    config = config if isinstance(config, dict) else {}
    configured_index = config.get("gpu_index")
    values, runtime = _context.get()
    async with runtime._session() as db:
        resources = (await db.scalars(select(Resource).where(Resource.kind == "gpu"))).all()
        resources = sorted((r for r in resources if r.id.startswith("gpu:") and r.id[4:].isdigit()), key=lambda r: r.id)
        if configured_index is not None:
            resources = [r for r in resources if r.id == f"gpu:{int(configured_index)}"]
        if not resources:
            raise RuntimeError("ComfyUI GPU resource is unavailable")
        gpu = resources[0]
        rid = gpu.id
        vram = config.get("vram_mb")
        resident = None
        if not isinstance(vram, (int, float)) or isinstance(vram, bool) or vram <= 0:
            from .capacity import model_key

            residents = (gpu.snapshot or {}).get("resident_models", [])
            candidates = [
                r
                for r in residents
                if isinstance(r, dict)
                and r.get("profile") == "comfyui"
                and model_key(r)
            ]
            if len(candidates) == 1:
                resident = {k: candidates[0][k] for k in ("profile", "mb")}
                identity_key = (
                    "instance_id" if candidates[0].get("instance_id") else "fingerprint"
                )
                resident[identity_key] = candidates[0][identity_key]
                vram = resident["mb"]
            else:
                vram = None
        slots = gpu.slots
        need = {"resource_id": rid, "slots": slots}
        if resident:
            need["resident_model"] = resident
        elif vram is not None:
            need["vram_mb"] = vram
        needs = [need]
        if configured_index is None and len(resources) > 1:
            # Without placement evidence, protect every potentially used GPU.
            needs = [{"resource_id": r.id, "slots": r.slots} for r in resources]
            vram = None
            resident = None
        baseline = (gpu.snapshot or {}).get("free_vram_mb")
        if not isinstance(baseline, (int, float)) or isinstance(baseline, bool):
            raise RuntimeError("ComfyUI GPU measurement is unavailable")
    # The job's logical identity fences a retry before it can submit again.
    digest = hashlib.sha256(
        json.dumps(
            [service.base_url, payload["prompt"]], sort_keys=True, ensure_ascii=False
        ).encode()
    ).hexdigest()
    from src.services.turn_context import get_turn_context

    turn = get_turn_context()
    operation_key = getattr(turn, "tool_call_id", None)
    op = (
        "comfyui:"
        + ("unknown:" if vram is None else "known:")
        + (
            hashlib.sha256(str(operation_key).encode()).hexdigest()
            if operation_key
            else (digest if "job_id" in values else uuid.uuid4().hex)
        )
    )
    if operation_key or "job_id" in values:
        async with runtime._session() as db:
            rows = (
                await db.scalars(
                    select(ResourceRequest).where(
                        ResourceRequest.owner == "user:" + values["owner_user_id"],
                        ResourceRequest.state != "waiting",
                    )
                )
            ).all()
            for row in rows:
                metadata = row.metadata_json or {}
                if metadata.get("operation_id") != op or not all(
                    str(metadata.get(k)) == str(values.get(k))
                    for k in ("job_id", "step_id", "plan_generation")
                ):
                    continue
                entry = ((row.evidence or {}).get("operations") or {}).get(rid, {})
                identity = entry.get("identity") or {}
                if operation_key and identity.get("server_prompt_id"):
                    if identity.get("prompt_digest") != digest:
                        raise RuntimeError(
                            "ComfyUI operation identity conflicts with prompt"
                        )
                    return identity["server_prompt_id"]
                raise RuntimeError("ComfyUI operation requires recovery before retry")
    prompt_id = str(uuid.uuid4())
    payload["prompt_id"] = prompt_id
    identity = {
        "epoch": service.base_url,
        "generation": prompt_id,
        "vram_baseline": baseline,
        "demand_known": vram is not None,
        "prompt_digest": digest,
    }
    async with resource_section(rid, operation_id=op, needs=needs,
                                exclusive_gpu=vram is None,
                                vram_demand_known=vram is not None) as section:
        await section.begin_operation(adapter="comfyui", identity=identity)
        result = await service._request_json(
            "POST", "/prompt", payload=payload, timeout_seconds=timeout_seconds
        )
        if result.get("error"):
            await section.finish_operation(
                adapter="comfyui", identity=identity, confirmed=True
            )
            from src.services.comfyui_service import ComfyUIError

            raise ComfyUIError(f"ComfyUI prompt validation失敗: {result['error']}")
        server_id = str(result.get("prompt_id") or "").strip()
        if not server_id:
            raise RuntimeError("ComfyUI prompt_id is missing")
        async with runtime._session() as db:
            await runtime.service._lock(db)
            row = await db.get(ResourceRequest, section.request_id)
            evidence = dict(row.evidence or {})
            operations = dict(evidence.get("operations") or {})
            entry = dict(operations[rid])
            identity = {**identity, "server_prompt_id": server_id}
            entry["identity"] = identity
            operations[rid] = entry
            evidence["operations"] = operations
            row.evidence = evidence
            await db.commit()
    return server_id


async def complete(service, prompt_id):
    context = _context.get()
    if context is None:
        return
    _, runtime = context
    async with runtime._session() as db:
        rows = (
            await db.scalars(
                select(ResourceRequest).where(
                    ResourceRequest.state.in_(["held", "confirming"])
                )
            )
        ).all()
        matches = []
        for row in rows:
            for rid, entry in ((row.evidence or {}).get("operations") or {}).items():
                identity = entry.get("identity") or {}
                if (
                    entry.get("adapter") == "comfyui"
                    and identity.get("epoch") == service.base_url
                    and (identity.get("server_prompt_id") or identity.get("generation"))
                    == prompt_id
                ):
                    matches.append((row.id, row.owner, rid, identity))
    from .boundary import ResourceSection

    for request_id, owner, rid, identity in matches:
        section = ResourceSection(runtime, request_id, owner, rid)
        await section.finish_operation(
            adapter="comfyui", identity=identity, confirmed=True
        )
        await runtime.release(request_id, owner)


async def resolve_operation(entry, need):
    """Read-only reconciliation for a persisted, locally submitted prompt."""
    from src.services.comfyui_service import ComfyUIService

    identity = entry.get("identity") or {}
    target = identity.get("epoch")
    prompt_id = identity.get("server_prompt_id") or identity.get("generation")
    if not isinstance(target, str) or not local_target(target) or not prompt_id:
        return False
    service = ComfyUIService(base_url=target)
    history = await service.history(str(prompt_id))
    record = history.get(str(prompt_id))
    status = record.get("status") if isinstance(record, dict) else None
    return isinstance(status, dict) and status.get("completed") is True
